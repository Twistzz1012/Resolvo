from __future__ import annotations

import json

from orderweave.evaluation.intent import evaluate_intent, read_jsonl
from orderweave.evaluation.scenarios import render_comparison_markdown, run_comparison
from orderweave.model import parse_triage_result
from orderweave.offline import OfflineRuleModel
from orderweave.roles import INTENT_TO_ROLE


def _intent_cases(name: str):
    return read_jsonl(f"eval/intent/{name}.jsonl")


def test_eval_dataset_schema_and_label_integrity():
    dev = _intent_cases("dev")
    locked = _intent_cases("test_locked")
    assert len(dev) >= 150 and len(locked) >= 100
    ids = [r["id"] for r in dev + locked]
    assert len(ids) == len(set(ids))
    assert {r["split"] for r in dev} == {"dev"}
    assert {r["split"] for r in locked} == {"locked_test"}
    for row in dev + locked:
        assert row["history"][-1]["role"] == "user"
        if "last_role" not in row["state"]:
            # fixture state always includes routing context keys
            assert False
        names = [i["id"] for i in row["gold"]["intents"]]
        assert names and names[0] in INTENT_TO_ROLE
        assert sum(1 for i in row["gold"]["intents"] if i.get("primary")) == 1
        assert row["gold"]["intents"][0].get("primary") is True
        assert row["gold"]["primary_role"] == INTENT_TO_ROLE[names[0]]
        if len(names) > 1:
            assert "multi_intent" in row["tags"]
    scenarios = read_jsonl("eval/scenarios.jsonl")
    assert len(scenarios) == 19
    statuses = {"order_status", "order_address", "item_status", "return_count", "ticket_count", "ticket_field", "pending_action_count"}
    for sc in scenarios:
        assert sc["id"] and sc["turns"] and sc["assert"]
        for assertion in sc["assert"].get("db_assertions", []):
            assert assertion["type"] in statuses
    assert any("security" in s["tags"] for s in scenarios)
    assert any("idempotency" in s["tags"] for s in scenarios)


def test_parse_triage_result_handles_json_quirks():
    ok = parse_triage_result(
        '```json\n{"intents":[{"name":"return_exchange","subtype":"return","confidence":0.93,"evidence":"想退"}],'
        '"slots":{"reason_code":"quality_issue"},"sentiment":"frustrated","human_request":false,"risk_level":"low",'
        '"needs_clarification":false,"clarify_question":null}\n```'
    )
    assert ok.primary().name == "return_exchange" and ok.slots["reason_code"] == "quality_issue"
    assert ok.parse_error is None
    bad = parse_triage_result("not json at all")
    assert bad.parse_error and bad.needs_clarification
    odd = parse_triage_result(
        '{"intents":[{"name":"invented","confidence":0.9},{"name":"policy_faq","confidence":0.8}],'
        '"sentiment":"weird","risk_level":"high"}'
    )
    assert [i.name for i in odd.intents] == ["policy_faq"] and odd.risk_level == "high"


async def test_intent_eval_harness_runs_and_exposes_all_metrics():
    cases = _intent_cases("test_locked")
    assert len(cases) == 106
    out = await evaluate_intent(OfflineRuleModel(), cases)
    summary = out["summary"]
    assert summary["n"] == 106 and len(out["predictions"]) == 106
    for key in ("macro_f1_six_business", "exact_set_match", "route_accuracy_on_route_cases", "per_class", "primary_confusion", "usage"):
        assert key in summary
    assert all(x in summary["per_class"] for x in ("order_service", "tech_support", "return_exchange", "human_service"))
    assert summary["usage"]["model_calls"] == 106
    # The offline rules are only a pipeline fixture, not the comparison model. Their measured
    # quality is intentionally not asserted to any "good" threshold.


async def test_scenario_comparison_harness_smoke(test_env):
    scenarios = [s for s in read_jsonl("eval/scenarios.jsonl") if s["id"] in {"return_quality_happy", "return_expired_exception"}]
    data = await run_comparison(
        OfflineRuleModel(), test_env.settings, scenarios,
        provider="offline", model_name="offline-rules",
    )
    assert data["is_offline_rules"] is True and data["n_scenarios"] == 2
    assert data["modes"]["multi"]["summary"]["passed"] == 2
    assert data["modes"]["single"]["summary"]["passed"] == 2
    assert data["modes"]["multi"]["summary"]["avg_model_calls"] > data["modes"]["single"]["summary"]["avg_model_calls"]
    md = render_comparison_markdown(data)
    assert "不是真实 LLM 对比结论" in md and "任务成功率" in md
    # Scenario results must contain deterministic evidence, not only a prose answer.
    keys = {r["id"] for r in data["modes"]["multi"]["results"]}
    assert keys == {"return_quality_happy", "return_expired_exception"}

