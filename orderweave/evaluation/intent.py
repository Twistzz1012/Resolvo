from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..model import ChatModel
from ..prompts import build_triage_messages
from ..roles import INTENT_TO_ROLE
from ..schemas import SessionState, TriageResult, Usage


BUSINESS_LABELS = [
    "order_service", "product_consult", "policy_faq", "tech_support", "return_exchange", "human_service",
]
ALL_LABELS = BUSINESS_LABELS + ["other"]


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
    return rows


def write_jsonl(path: str | Path, rows: list[dict[str, Any]]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def case_state(case: dict[str, Any]) -> SessionState:
    st = case.get("state") or {}
    return SessionState(
        session_id="eval-" + case["id"],
        customer_id="C1001",
        verified=True,
        phase="active",
        mode="multi",
        last_role=st.get("last_role"),
        last_intent=st.get("last_intent"),
        turn_count=1,
    )


def predicted_route(result: TriageResult) -> str:
    primary = result.primary()
    if result.human_request or result.risk_level == "high":
        return "escalation"
    if primary is None:
        return "reception"
    return INTENT_TO_ROLE.get(primary.name, "reception")


def predicted_action(result: TriageResult) -> str:
    primary = result.primary()
    if result.human_request or result.risk_level == "high":
        return "escalate"
    if result.needs_clarification and (primary is None or primary.name == "other"):
        return "ask_clarify"
    return "route"


def compute_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Rows contain gold_sets, pred_sets, gold_primary, pred_primary, etc."""
    tp = defaultdict(int)
    fp = defaultdict(int)
    fn = defaultdict(int)
    support = defaultdict(int)
    for row in rows:
        gold = set(row["gold_intents"])
        pred = set(row["pred_intents"])
        for label in gold:
            support[label] += 1
            if label in pred:
                tp[label] += 1
            else:
                fn[label] += 1
        for label in pred - gold:
            fp[label] += 1

    per_class: dict[str, dict[str, float | int]] = {}
    for label in ALL_LABELS:
        p = tp[label] / (tp[label] + fp[label]) if tp[label] + fp[label] else 0.0
        r = tp[label] / (tp[label] + fn[label]) if tp[label] + fn[label] else 0.0
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        per_class[label] = {
            "precision": round(p, 4), "recall": round(r, 4), "f1": round(f1, 4),
            "support": support[label], "tp": tp[label], "fp": fp[label], "fn": fn[label],
        }
    macro_business = sum(per_class[x]["f1"] for x in BUSINESS_LABELS) / len(BUSINESS_LABELS)
    macro_all = sum(per_class[x]["f1"] for x in ALL_LABELS) / len(ALL_LABELS)
    n = len(rows)
    exact = sum(1 for r in rows if set(r["gold_intents"]) == set(r["pred_intents"]))
    primary_correct = sum(1 for r in rows if r["gold_primary"] == r["pred_primary"])
    route_rows = [r for r in rows if r["gold_expected_action"] == "route" and r["gold_expected_role"]]
    route_correct = sum(1 for r in route_rows if r["gold_expected_role"] == r["pred_route"])
    clarify_rows = [r for r in rows if r["gold_expected_action"] == "ask_clarify"]
    action_correct = sum(1 for r in rows if r["gold_expected_action"] == r["pred_action"])
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        confusion[r["gold_primary"] or "none"][r["pred_primary"] or "none"] += 1
    return {
        "n": n,
        "macro_f1_six_business": round(macro_business, 4),
        "macro_f1_all_labels": round(macro_all, 4),
        "micro_f1_all_labels": round(
            2 * sum(tp.values()) / (2 * sum(tp.values()) + sum(fp.values()) + sum(fn.values()))
            if (2 * sum(tp.values()) + sum(fp.values()) + sum(fn.values())) else 0.0, 4
        ),
        "exact_set_match": round(exact / n, 4) if n else 0.0,
        "primary_intent_accuracy": round(primary_correct / n, 4) if n else 0.0,
        "route_accuracy_on_route_cases": round(route_correct / len(route_rows), 4) if route_rows else 0.0,
        "route_cases": len(route_rows),
        "expected_action_accuracy": round(action_correct / n, 4) if n else 0.0,
        "clarify_cases": len(clarify_rows),
        "clarify_recall": round(
            sum(1 for r in clarify_rows if r["pred_action"] == "ask_clarify") / len(clarify_rows), 4
        ) if clarify_rows else None,
        "per_class": per_class,
        "primary_confusion": {k: dict(v) for k, v in confusion.items()},
    }


async def evaluate_intent(
    model: ChatModel,
    cases: list[dict[str, Any]],
    *,
    only_ids: set[str] | None = None,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    predictions: list[dict[str, Any]] = []
    usage = Usage()
    for case in cases:
        if only_ids and case["id"] not in only_ids:
            continue
        history = case["history"]
        state = case_state(case)
        last_user = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        messages = build_triage_messages(history, state)
        error = None
        try:
            outcome = await model.triage(messages, state=state, meta={"last_user": last_user, "state": state})
            result = outcome.result
            usage = usage.add(outcome.usage)
        except Exception as exc:  # real API failures should show up as failed cases, not silently disappear
            error = f"{type(exc).__name__}: {exc}"
            result = TriageResult(parse_error=error, intents=[])
        pred_intents = [i.name for i in result.intents]
        predicted_primary = result.primary().name if result.primary() else None
        gold_intents = [i["id"] for i in case["gold"]["intents"]]
        gold_primary = next((i.get("primary", False) for i in case["gold"]["intents"]), False)
        gold_primary_id = next((i["id"] for i in case["gold"]["intents"] if i.get("primary", False)), gold_intents[0] if gold_intents else None)
        if not any("primary" in i for i in case["gold"]["intents"]) and gold_intents:
            gold_primary_id = gold_intents[0]
        row = {
            "id": case["id"], "split": case.get("split"), "tags": case.get("tags", []),
            "last_user": last_user,
            "gold_intents": gold_intents, "pred_intents": pred_intents,
            "gold_primary": gold_primary_id, "pred_primary": predicted_primary,
            "gold_expected_role": case["gold"].get("primary_role"),
            "gold_expected_action": case["gold"].get("expected_action", "route"),
            "pred_route": predicted_route(result), "pred_action": predicted_action(result),
            "confidence": [{"name": i.name, "confidence": i.confidence} for i in result.intents],
            "slots": result.slots, "parse_error": result.parse_error or error,
        }
        rows.append(row)
        predictions.append({**row, "gold_slots": case["gold"].get("slots", {})})
    summary = compute_metrics(rows)
    summary.update({
        "usage": usage.model_dump(), "errors": sum(1 for r in rows if r["parse_error"]),
        "failures": [
            {
                "id": r["id"], "text": r["last_user"], "gold": r["gold_intents"],
                "pred": r["pred_intents"], "gold_role": r["gold_expected_role"],
                "pred_route": r["pred_route"], "tags": r["tags"],
            }
            for r in rows
            if set(r["gold_intents"]) != set(r["pred_intents"]) or r["gold_expected_role"] != r["pred_route"]
        ][:80],
    })
    return {"summary": summary, "predictions": predictions}

