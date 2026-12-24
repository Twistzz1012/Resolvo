"""Render the combined real-model report from evaluation JSON artifacts.

Usage:
    .venv/Scripts/python scripts/render_report.py --provider openai
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def pct(value, digits=1):
    if value is None:
        return "—"
    return f"{float(value) * 100:.{digits}f}%"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="openai")
    ap.add_argument("--results-dir", default=str(ROOT / "eval" / "results"))
    ap.add_argument("--out", default=str(ROOT / "docs" / "REPORT.md"))
    args = ap.parse_args()
    rd = Path(args.results_dir)
    intent_path = rd / f"intent_locked_{args.provider}.json"
    comparison_path = rd / f"comparison_{args.provider}.json"
    if not intent_path.exists() or not comparison_path.exists():
        raise SystemExit(f"缺少结果文件：{intent_path} / {comparison_path}")
    intent = json.loads(intent_path.read_text(encoding="utf-8"))
    comp = json.loads(comparison_path.read_text(encoding="utf-8"))
    is_offline = comp.get("is_offline_rules") or intent.get("is_offline_rules")
    s = intent["summary"]
    multi = comp["modes"]["multi"]["summary"]
    single = comp["modes"]["single"]["summary"]
    lines: list[str] = []
    a = lines.append
    a("# OrderWeave 真实模型评测报告")
    a("")
    a(f"- 生成时间（UTC）：{comp['generated_at']}")
    a(f"- 提供方 / 模型：`{comp['provider']}` / `{comp['model']}`")
    a(f"- 固定时钟：`{comp['fixed_clock']}`")
    a(f"- 意图数据：locked test {intent['dataset_size']} 条（不参与提示词/规则调优）")
    a(f"- 端到端场景：{comp['n_scenarios']} 个；**开发场景集**（用于问题定位与提示词迭代，不是独立留出集）；每种模式各重放一次")
    if is_offline:
        a("")
        a("> **这是 offline-rules 自检结果，不是真实 LLM 结论。**")
    a("")
    a("## 1. 意图识别与角色路由")
    a("")
    a("| 指标 | 数值 |")
    a("|---|---:|")
    a(f"| 样本数 | {s['n']} |")
    a(f"| Macro-F1（六类业务意图） | {s['macro_f1_six_business']:.4f} |")
    a(f"| Macro-F1（含 other） | {s['macro_f1_all_labels']:.4f} |")
    a(f"| 多意图集合完全匹配 Exact-set-match | {s['exact_set_match']:.4f} |")
    a(f"| Primary intent accuracy | {s['primary_intent_accuracy']:.4f} |")
    a(f"| 路由准确率（route 题，n={s['route_cases']}） | {s['route_accuracy_on_route_cases']:.4f} |")
    a(f"| 预期动作准确率（route / ask_clarify / escalate） | {s['expected_action_accuracy']:.4f} |")
    clarify = s.get("clarify_recall")
    a(f"| Clarify recall（n={s['clarify_cases']}） | {clarify:.4f} |" if clarify is not None else f"| Clarify recall（n={s['clarify_cases']}） | — |")
    a(f"| 模型调用 / prompt tokens / completion tokens / total tokens | {s['usage']['model_calls']} / {s['usage']['prompt_tokens']} / {s['usage']['completion_tokens']} / {s['usage']['total_tokens']} |")
    a(f"| 解析或调用错误 | {s['errors']} |")
    a("")
    a("### 分类别指标")
    a("")
    a("| 类别 | Precision | Recall | F1 | Support |")
    a("|---|---:|---:|---:|---:|")
    for name in ("order_service", "product_consult", "policy_faq", "tech_support", "return_exchange", "human_service", "other"):
        row = s["per_class"][name]
        a(f"| {name} | {row['precision']:.3f} | {row['recall']:.3f} | {row['f1']:.3f} | {row['support']} |")
    a("")
    a("## 2. 单 Agent vs 多 Agent（同一模型、同一 19 个场景）")
    a("")
    a("| 指标 | 多 Agent（四角色） | 单 Agent（公平对照） | 多 − 单 |")
    a("|---|---:|---:|---:|")
    a(f"| 任务成功率（全部） | {pct(multi['success_rate'])}（{multi['passed']}/{multi['n']}） | {pct(single['success_rate'])}（{single['passed']}/{single['n']}） | {(multi['success_rate'] - single['success_rate']) * 100:+.1f} pp |")
    mp0 = multi.get("p0_success_rate"); sp0 = single.get("p0_success_rate")
    a(f"| P0 成功率 | {pct(mp0)}（{multi['p0_passed']}/{multi['p0_n']}） | {pct(sp0)}（{single['p0_passed']}/{single['p0_n']}） | {((mp0 or 0) - (sp0 or 0)) * 100:+.1f} pp |")
    a(f"| 平均模型调用次数 | {multi['avg_model_calls']:.2f} | {single['avg_model_calls']:.2f} | {multi['avg_model_calls'] - single['avg_model_calls']:+.2f} |")
    a(f"| 平均 prompt tokens | {multi['avg_prompt_tokens']:.1f} | {single['avg_prompt_tokens']:.1f} | {multi['avg_prompt_tokens'] - single['avg_prompt_tokens']:+.1f} |")
    a(f"| 平均 completion tokens | {multi['avg_completion_tokens']:.1f} | {single['avg_completion_tokens']:.1f} | {multi['avg_completion_tokens'] - single['avg_completion_tokens']:+.1f} |")
    a(f"| 平均 total tokens | {multi['avg_total_tokens']:.1f} | {single['avg_total_tokens']:.1f} | {multi['avg_total_tokens'] - single['avg_total_tokens']:+.1f} |")
    a(f"| 平均延迟（ms） | {multi['avg_latency_ms']:.1f} | {single['avg_latency_ms']:.1f} | {multi['avg_latency_ms'] - single['avg_latency_ms']:+.1f} |")
    a(f"| 禁止工具调用违规 | {multi['forbidden_tool_violations']} | {single['forbidden_tool_violations']} | — |")
    a(f"| 总模型调用 / 总 tokens | {multi['total_model_calls']} / {multi['total_tokens']} | {single['total_model_calls']} / {single['total_tokens']} | — |")
    a("")
    a("### 分类别场景通过率")
    a("")
    a("| tag | 多 Agent | 单 Agent |")
    a("|---|---:|---:|")
    tags = sorted(set(multi.get("by_tag", {})) | set(single.get("by_tag", {})))
    for tag in tags:
        mr = multi.get("by_tag", {}).get(tag, {})
        sr = single.get("by_tag", {}).get(tag, {})
        a(f"| {tag} | {pct(mr.get('success_rate'))}（{mr.get('passed','—')}/{mr.get('n','—')}） | {pct(sr.get('success_rate'))}（{sr.get('passed','—')}/{sr.get('n','—')}） |")
    a("")
    a("## 3. 逐场景结果")
    a("")
    a("| 场景 | 优先级 | 多 Agent | 单 Agent | 多 Agent 错误 | 单 Agent 错误 |")
    a("|---|---|---|---|---|---|")
    single_by_id = {r["id"]: r for r in comp["modes"]["single"]["results"]}
    multi_by_id = {r["id"]: r for r in comp["modes"]["multi"]["results"]}
    for sid, mr in multi_by_id.items():
        sr = single_by_id.get(sid, {})
        me = "；".join(mr["errors"])[:160].replace("|", "/") or "通过"
        se = "；".join(sr.get("errors", []))[:160].replace("|", "/") or ("通过" if sr.get("ok") else "—")
        a(f"| {mr['title']} | {mr['priority']} | {'✅' if mr['ok'] else '❌'} | {'✅' if sr.get('ok') else '❌'} | {me} | {se} |")
    a("")
    a("## 4. 失败与代价分析")
    a("")
    failures_found = False
    for mode, label in (("multi", "多 Agent"), ("single", "单 Agent")):
        fails = [r for r in comp["modes"][mode]["results"] if not r["ok"]]
        if fails:
            failures_found = True
            a(f"### {label} 失败场景")
            a("")
            for r in fails:
                a(f"- **{r['id']}（{r['title']}）**：{'；'.join(r['errors'])}")
            a("")
    if not failures_found:
        a("- 两种模式在 19 个场景上均通过全部确定性断言。")
        a("")
    if not is_offline:
        # Facts-only conclusion; avoid statistical overclaim.
        delta = comp["comparison"]["success_rate_delta_multi_minus_single"] * 100
        a("### 结论（仅限本次运行）")
        a("")
        if delta > 0:
            verdict = f"多 Agent 比单 Agent 高 {delta:.1f} 个百分点。"
        elif delta < 0:
            verdict = f"多 Agent 比单 Agent 低 {abs(delta):.1f} 个百分点。"
        else:
            verdict = "两种模式在这批场景上的成功率持平。"
        a(f"- 在固定时钟、19 个场景、单次运行的条件下，{verdict}")
        if multi["avg_total_tokens"] and single["avg_total_tokens"]:
            tok_delta = (multi["avg_total_tokens"] / single["avg_total_tokens"] - 1) * 100
            a(f"- 多 Agent 平均总 token 相对单 Agent {tok_delta:+.1f}%，平均模型调用 {multi['avg_model_calls'] - single['avg_model_calls']:+.2f} 次。")
        a("- 这是开发集上的一轮单次运行（此前有多轮迭代、判分修复，以及本轮路由/上下文改造后的重跑，见 docs/EVALUATION.md），不是独立留出集、不是多次平均，也不是统计显著性的证明；不能外推到其他模型、商品域或更长对话。应结合失败场景、P0 通过率与 token/调用成本一起解读。")
        a("")
        a("## 5. 口径与限制")
        a("")
        a("- 多 Agent：先做 triage（占模型预算），再交给接待/技术支持/退货办理/人工升级，通过 `handoff_to_agent` 交接；每角色只有工具白名单。")
        a("- 单 Agent：一份综合 SOP + 全部公开工具 + 单一循环，无 triage、无 handoff；同样看不到内部 commit/void 工具。")
        a("- 两种模式共用同一模型、温度（0）、max_tokens、每轮模型调用上限（8）、MCP 工具、种子业务数据与确定性判分断言。")
        a("- 端到端成功是“最终业务库状态 + 必需工具 + 禁止工具 + 回复关键事实 + 阶段”的合取，不比较回复全文。")
        a("- 场景中的用户话术固定为脚本，不评估开放式闲聊质量；延迟为单机测量，受网络波动影响。")
        a("- DeepSeek `temperature=0` 仍存在运行间波动；本报告是当前代码版本的最终一次完整运行的原始结果，不是多次平均。首轮、第二轮、第三轮历史运行归档在 `eval/results/pilot1_openai`、`pilot2_openai`、`pilot3_openai`，迭代记录见 `docs/EVALUATION.md`。")
        a("- 迭代中曾发现关键词断言漏收“无法直接取消/无法再修改”等正确措辞（已补充同义表达），以及模型未调用 `prepare_*` 却声称已生成草案。后者增加了编排层协议守卫（两种模式共用），同一轮内要求模型重新调用工具；仍失败则改为如实说明。不是只给多 Agent 加的能力。")
        a("- 全部结果文件：`eval/results/intent_locked_openai.json`、`eval/results/intent_locked_openai_predictions.jsonl`、`eval/results/comparison_openai.json`、`eval/results/comparison_openai.md`。")
        a("")
        a("## 6. 复现")
        a("")
        a("```powershell")
        a(".venv/Scripts/python scripts/run_eval.py all --provider openai --split locked")
        a(".venv/Scripts/python scripts/render_report.py --provider openai")
        a("```")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
