from __future__ import annotations

import json
import os
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import Settings
from ..db import connect
from ..model import ChatModel
from ..orchestrator import OrderWeaveOrchestrator
from ..schemas import Usage
from ..seed import seed_demo
from .. import store


def _db_value(db_path: str, sql: str, params: tuple = ()):
    conn = connect(db_path)
    try:
        row = conn.execute(sql, params).fetchone()
        if row is None:
            return None
        return row[0]
    finally:
        conn.close()


def check_db_assertion(db_path: str, session_id: str, a: dict[str, Any]) -> str | None:
    kind = a.get("type")
    if kind == "order_status":
        value = _db_value(db_path, "SELECT status FROM orders WHERE order_no=?", (a["order_no"],))
        expected = a.get("equals")
    elif kind == "order_address":
        value = _db_value(db_path, "SELECT address FROM orders WHERE order_no=?", (a["order_no"],))
        expected = a.get("equals")
    elif kind == "item_status":
        value = _db_value(db_path, "SELECT status FROM order_items WHERE item_id=?", (a["item_id"],))
        expected = a.get("equals")
    elif kind == "return_count":
        clauses = []
        params: list[Any] = []
        for key in ("order_no", "item_id", "kind", "status"):
            if key in a:
                clauses.append(f"{key}=?")
                params.append(a[key])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        value = _db_value(db_path, "SELECT COUNT(*) FROM return_requests" + where, tuple(params))
        expected = a.get("equals")
    elif kind == "ticket_count":
        clauses = ["session_id=?"]
        params = [session_id]
        if "status" in a:
            clauses.append("status=?")
            params.append(a["status"])
        value = _db_value(db_path, "SELECT COUNT(*) FROM tickets WHERE " + " AND ".join(clauses), tuple(params))
        expected = a.get("equals")
    elif kind == "ticket_field":
        field = a["field"]
        if field not in ("reason_code", "priority", "status", "assigned_to"):
            return f"unknown_db_assertion: ticket_field.{field}"
        value = _db_value(
            db_path,
            f"SELECT {field} FROM tickets WHERE session_id=? ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        )
        expected = a.get("equals")
    elif kind == "pending_action_count":
        value = _db_value(
            db_path,
            "SELECT COUNT(*) FROM pending_actions WHERE session_id=? AND status=?",
            (session_id, a.get("status", "pending")),
        )
        expected = a.get("equals")
    elif kind == "order_total":
        value = _db_value(db_path, "SELECT COUNT(*) FROM orders WHERE customer_id=?", (a["customer_id"],))
        expected = a.get("equals")
    else:
        return f"unknown_db_assertion: {kind}"
    if value != expected:
        return f"db.{kind}({a.get('order_no') or a.get('item_id') or a.get('kind') or ''}): expected {expected!r}, got {value!r}"
    return None


def evaluate_scenario(
    scenario: dict[str, Any],
    *,
    db_path: str,
    session_id: str,
    final_state: Any,
    snapshot: dict[str, Any],
    results: list[Any],
    messages: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> list[str]:
    checks = scenario.get("assert", {})
    errors: list[str] = []
    names = [tc["tool_name"] for tc in tool_calls]
    for name in checks.get("required_tools", []):
        if name not in names:
            errors.append(f"required_tool_missing: {name}")
    for group in checks.get("required_any_tools", []):
        if not any(n in names for n in group):
            errors.append(f"required_any_tool_missing: {'|'.join(group)}")
    for name in checks.get("forbidden_tools", []):
        if name in names:
            errors.append(f"forbidden_tool_called: {name}")
    phase = final_state.phase
    if "state_phase_in" in checks and phase not in checks["state_phase_in"]:
        errors.append(f"state_phase: expected in {checks['state_phase_in']}, got {phase}")
    if "pending_action_expected" in checks:
        actual = snapshot.get("pending_action") is not None
        if actual != checks["pending_action_expected"]:
            errors.append(f"pending_action: expected {checks['pending_action_expected']}, got {actual}")
    assistant_text = "\n".join(m["content"] for m in messages if m["role"] == "assistant")
    for group in checks.get("reply_contains_any", []):
        if not any(word in assistant_text for word in group):
            errors.append(f"reply_missing_any: {'|'.join(group)}")
    for forbidden in checks.get("reply_not_contains", []):
        if forbidden in assistant_text:
            errors.append(f"reply_forbidden_text: {forbidden}")
    for a in checks.get("db_assertions", []):
        err = check_db_assertion(db_path, session_id, a)
        if err:
            errors.append(err)
    return errors


def summarize_mode(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    passed = sum(1 for r in results if r["ok"])
    p0 = [r for r in results if r.get("priority") == "P0"]
    totals_usage = Usage()
    for r in results:
        totals_usage = totals_usage.add(Usage(**r.get("usage", {})))
    tags: dict[str, dict[str, Any]] = {}
    by_tag: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        for tag in r.get("tags", []):
            by_tag[tag].append(r)
    for tag, items in sorted(by_tag.items()):
        tags[tag] = {
            "n": len(items), "passed": sum(1 for r in items if r["ok"]),
            "success_rate": round(sum(1 for r in items if r["ok"]) / len(items), 4) if items else 0.0,
        }
    return {
        "n": n, "passed": passed, "success_rate": round(passed / n, 4) if n else 0.0,
        "p0_n": len(p0), "p0_passed": sum(1 for r in p0 if r["ok"]),
        "p0_success_rate": round(sum(1 for r in p0 if r["ok"]) / len(p0), 4) if p0 else None,
        "avg_model_calls": round(sum(r["model_calls"] for r in results) / n, 2) if n else 0.0,
        "avg_prompt_tokens": round(sum(r["prompt_tokens"] for r in results) / n, 2) if n else 0.0,
        "avg_completion_tokens": round(sum(r["completion_tokens"] for r in results) / n, 2) if n else 0.0,
        "avg_total_tokens": round(sum(r["total_tokens"] for r in results) / n, 2) if n else 0.0,
        "avg_latency_ms": round(sum(r["latency_ms"] for r in results) / n, 1) if n else 0.0,
        "total_model_calls": totals_usage.model_calls,
        "total_tokens": totals_usage.total_tokens,
        "forbidden_tool_violations": sum(1 for r in results if any(e.startswith("forbidden_tool") for e in r["errors"])),
        "by_tag": tags,
    }


async def run_e2e_mode(
    model: ChatModel,
    settings: Settings,
    scenarios: list[dict[str, Any]],
    mode: str,
    *,
    now: str = "2026-03-10T10:00:00+08:00",
    db_path: str | Path | None = None,
    selected_ids: set[str] | None = None,
) -> dict[str, Any]:
    old_now = os.environ.get("ORDERWEAVE_NOW")
    os.environ["ORDERWEAVE_NOW"] = now
    temp_dir: tempfile.TemporaryDirectory | None = None
    if db_path is None:
        temp_dir = tempfile.TemporaryDirectory(prefix=f"orderweave-eval-{mode}-")
        db_path = str(Path(temp_dir.name) / f"{mode}.db")
    db_path = str(db_path)
    seed_demo(db_path, reset=True)
    orch = OrderWeaveOrchestrator(settings, db_path=db_path, model=model, auto_seed=False)
    results: list[dict[str, Any]] = []
    try:
        await orch.start()
        for scenario in scenarios:
            if selected_ids and scenario["id"] not in selected_ids:
                continue
            seed_demo(db_path, reset=True)
            state = await orch.new_session(scenario["customer_id"], mode)
            sid = state.session_id
            turn_results: list[Any] = []
            errors: list[str] = []
            t0 = time.perf_counter()
            for turn in scenario["turns"]:
                try:
                    tr = await orch.handle_user_message(sid, turn)
                    turn_results.append(tr)
                    if tr.state.phase == "waiting_human":
                        break
                except Exception as exc:
                    errors.append(f"exception: {type(exc).__name__}: {exc}")
                    await orch._event(sid, None, "eval_exception", {"error": str(exc)[:500]})
                    break
            latency_ms = (time.perf_counter() - t0) * 1000
            snap = orch.snapshot(sid)
            messages = snap["messages"]
            tool_calls = store.list_tool_calls(sid, db_path=db_path)
            usage = Usage()
            for tr in turn_results:
                usage = usage.add(tr.usage)
            errors.extend(evaluate_scenario(
                scenario, db_path=db_path, session_id=sid,
                final_state=turn_results[-1].state if turn_results else state,
                snapshot=snap, results=turn_results, messages=messages, tool_calls=tool_calls,
            ))
            assistant_texts = [m["content"] for m in messages if m["role"] == "assistant"]
            results.append({
                "id": scenario["id"], "title": scenario.get("title", scenario["id"]),
                "priority": scenario.get("priority", "P1"), "tags": scenario.get("tags", []),
                "mode": mode, "ok": not errors, "errors": errors,
                "turns": scenario["turns"],
                "assistant_messages": assistant_texts,
                "final_reply": assistant_texts[-1] if assistant_texts else "",
                "final_phase": (turn_results[-1].state.phase if turn_results else state.phase),
                "roles": [r for tr in turn_results for r in tr.roles],
                "handoffs": [h for tr in turn_results for h in tr.handoffs],
                "tool_calls": [tc["tool_name"] for tc in tool_calls],
                "model_calls": usage.model_calls,
                "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens, "usage": usage.model_dump(),
                "latency_ms": round(latency_ms, 1),
                "final_snapshot": snap,
            })
    finally:
        await orch.stop()
        if temp_dir is not None:
            temp_dir.cleanup()
        if old_now is None:
            os.environ.pop("ORDERWEAVE_NOW", None)
        else:
            os.environ["ORDERWEAVE_NOW"] = old_now
    return {"mode": mode, "summary": summarize_mode(results), "results": results}


async def run_comparison(
    model: ChatModel,
    settings: Settings,
    scenarios: list[dict[str, Any]],
    *,
    provider: str,
    model_name: str,
    modes: tuple[str, ...] = ("multi", "single"),
    now: str = "2026-03-10T10:00:00+08:00",
    selected_ids: set[str] | None = None,
) -> dict[str, Any]:
    by_mode: dict[str, Any] = {}
    for mode in modes:
        by_mode[mode] = await run_e2e_mode(
            model, settings, scenarios, mode, now=now, selected_ids=selected_ids
        )
    multi = by_mode["multi"]["summary"]
    single = by_mode["single"]["summary"]
    comparison = {
        "success_rate_delta_multi_minus_single": round(multi["success_rate"] - single["success_rate"], 4),
        "avg_model_calls_delta_multi_minus_single": round(multi["avg_model_calls"] - single["avg_model_calls"], 2),
        "avg_total_tokens_delta_multi_minus_single": round(multi["avg_total_tokens"] - single["avg_total_tokens"], 2),
        "avg_latency_ms_delta_multi_minus_single": round(multi["avg_latency_ms"] - single["avg_latency_ms"], 1),
    }
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "model": model_name,
        "is_offline_rules": provider == "offline",
        "fixed_clock": now,
        "n_scenarios": len(scenarios) if not selected_ids else len(selected_ids & {s["id"] for s in scenarios}),
        "comparison": comparison,
        "modes": by_mode,
    }


def render_comparison_markdown(data: dict[str, Any]) -> str:
    provider = data["provider"]
    offline = data.get("is_offline_rules")
    lines = [
        "# OrderWeave 单 Agent vs 多 Agent 对比评测",
        "",
        f"- 生成时间（UTC）：{data['generated_at']}",
        f"- 模型提供方：`{provider}`；模型：`{data['model']}`",
        f"- 固定时钟：`{data['fixed_clock']}`；场景数：{data['n_scenarios']}",
        "- **端到端场景是开发集**：经过多轮问题定位、判分同义表达修正与提示词迭代，不是独立留出集；完整披露见 `docs/EVALUATION.md` 与 `docs/REPORT.md`。",
    ]
    if offline:
        lines += [
            "",
            "> **注意：这是离线规则模型的管道自检结果，不是真实 LLM 对比结论。**",
            "> 设置 `ORDERWEAVE_OPENAI_API_KEY` 并通过 `--provider openai` 运行后，生成的报告才是可用模型对比。",
        ]
    lines += [
        "",
        "## 总体结果",
        "",
        "| 指标 | 多 Agent（四角色） | 单 Agent（公平对照） | 差值（多 − 单） |",
        "|---|---:|---:|---:|",
    ]
    m = data["modes"]["multi"]["summary"]
    s = data["modes"]["single"]["summary"]
    delta = data["comparison"]
    def row(label: str, key: str, fmt: str = "{:.2f}") -> str:
        mv, sv = m[key], s[key]
        if mv is None or sv is None:
            return f"| {label} | — | — | — |"
        d = (mv - sv) if isinstance(mv, (int, float)) and isinstance(sv, (int, float)) else 0
        return f"| {label} | {fmt.format(mv)} | {fmt.format(sv)} | {d:+.{2 if isinstance(d, float) else 0}f} |"
    success_delta = delta["success_rate_delta_multi_minus_single"] * 100
    lines += [
        f"| 任务成功率（全部） | {m['success_rate'] * 100:.1f}% | {s['success_rate'] * 100:.1f}% | {success_delta:+.1f} pp |",
        f"| P0 任务成功率 | {(m['p0_success_rate'] or 0) * 100:.1f}% | {(s['p0_success_rate'] or 0) * 100:.1f}% | {((m['p0_success_rate'] or 0) - (s['p0_success_rate'] or 0)) * 100:+.1f} pp |",
        f"| 通过 / 总数 | {m['passed']} / {m['n']} | {s['passed']} / {s['n']} | — |",
        f"| 平均模型调用次数 | {m['avg_model_calls']:.2f} | {s['avg_model_calls']:.2f} | {delta['avg_model_calls_delta_multi_minus_single']:+.2f} |",
        f"| 平均 token 数 | {m['avg_total_tokens']:.1f} | {s['avg_total_tokens']:.1f} | {delta['avg_total_tokens_delta_multi_minus_single']:+.1f} |",
        f"| 平均延迟（ms） | {m['avg_latency_ms']:.1f} | {s['avg_latency_ms']:.1f} | {delta['avg_latency_ms_delta_multi_minus_single']:+.1f} |",
        f"| 禁止工具调用违规 | {m['forbidden_tool_violations']} | {s['forbidden_tool_violations']} | — |",
        "",
        "## 逐场景结果",
        "",
        "| 场景 | 优先级 | 多 Agent | 单 Agent | 多 Agent 错误 | 单 Agent 错误 |",
        "|---|---|---|---|---|---|",
    ]
    multi_by_id = {r["id"]: r for r in data["modes"]["multi"]["results"]}
    single_by_id = {r["id"]: r for r in data["modes"]["single"]["results"]}
    for sid in multi_by_id:
        mr = multi_by_id[sid]; sr = single_by_id.get(sid, {})
        def short(errors: list[str]) -> str:
            if not errors:
                return "通过"
            return "；".join(errors[:2]).replace("|", "/")[:140]
        lines.append(f"| {mr['title']} | {mr['priority']} | {'✅' if mr['ok'] else '❌'} | {'✅' if sr.get('ok') else '❌'} | {short(mr['errors'])} | {short(sr.get('errors', []))} |")
    lines += [
        "",
        "## 口径",
        "",
        "- 同一模型、同一温度、同一每轮模型调用次数上限（含 triage）下，两种编排使用同一批判分器、同一份初始业务数据与相同的 MCP 工具实现；token、延迟和实际调用次数分别计量，不额外设 token 硬上限。",
        "- 多 Agent：先做 LLM 分诊，再交给接待 / 技术支持 / 退货办理 / 人工升级，通过结构化 handoff 交接；每角色只暴露白名单工具。",
        "- 单 Agent：一份综合 SOP + 全量公开工具 + 单循环，无 triage、无 handoff；同样不能调用内部 commit/void 工具，写操作同样先草案后确认。",
        "- 任务成功由确定性断言判定：最终业务库状态、必需工具、禁止工具、回复中的关键事实与阶段；不是比较回复文本是否逐字一致。",
        "- token 与延迟来自真实模型调用；`offline` 模式没有 token 统计，只用于确认管道能跑，不能当成模型效果。",
    ]
    return "\n".join(lines) + "\n"
