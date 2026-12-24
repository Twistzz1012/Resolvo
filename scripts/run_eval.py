from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from orderweave.config import get_settings  # noqa: E402
from orderweave.evaluation.intent import evaluate_intent, read_jsonl, write_jsonl  # noqa: E402
from orderweave.evaluation.scenarios import (  # noqa: E402
    render_comparison_markdown, run_comparison,
)
from orderweave.model import build_model  # noqa: E402


def _model_provider(settings, requested: str):
    if requested == "auto":
        requested = settings.effective_provider()
    if requested == "openai" and not settings.openai_api_key.strip():
        raise SystemExit(
            "未配置 ORDERWEAVE_OPENAI_API_KEY。请复制 .env.example 为 .env，填入 OpenAI 兼容的 "
            "base_url / key / model，再用 --provider openai 运行。"
        )
    tuned = settings.model_copy(update={"llm_provider": requested})
    model = build_model(tuned)
    label = "offline" if requested == "offline" else "openai"
    return tuned, model, label


async def run_intent(args, settings, model, provider: str, out_dir: Path) -> dict:
    split = args.split
    cases = read_jsonl(ROOT / "eval" / "intent" / f"{'dev' if split == 'dev' else 'test_locked'}.jsonl")
    if args.ids:
        only = set(args.ids.split(","))
        cases = [c for c in cases if c["id"] in only]
    if args.limit:
        cases = cases[: args.limit]
    result = await evaluate_intent(model, cases)
    wrapper = {
        "schema_version": 1,
        "task": "intent_triage",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "model": model.name,
        "is_offline_rules": provider == "offline",
        "split": split,
        "dataset_size": len(cases),
        "summary": result["summary"],
    }
    stem = f"intent_{split}_{provider}"
    (out_dir / f"{stem}.json").write_text(json.dumps(wrapper, ensure_ascii=False, indent=2), encoding="utf-8")
    pred_rows = []
    for p in result["predictions"]:
        row = dict(p)
        pred_rows.append(row)
    write_jsonl(out_dir / f"{stem}_predictions.jsonl", pred_rows)
    print(f"[intent:{split}] n={len(cases)} Macro-F1(6)={wrapper['summary']['macro_f1_six_business']:.4f} "
          f"route_acc={wrapper['summary']['route_accuracy_on_route_cases']:.4f} "
          f"exact={wrapper['summary']['exact_set_match']:.4f}")
    if provider == "offline":
        print("  注意：这是离线规则模型的自检；不代表真实 LLM 效果。")
    return wrapper


async def run_e2e(args, settings, model, provider: str, out_dir: Path) -> dict:
    scenarios = read_jsonl(ROOT / "eval" / "scenarios.jsonl")
    if args.ids:
        only = set(args.ids.split(","))
        scenarios = [s for s in scenarios if s["id"] in only]
    if args.limit:
        scenarios = scenarios[: args.limit]
    data = await run_comparison(
        model, settings, scenarios, provider=provider, model_name=model.name,
        selected_ids=None, modes=("multi", "single"),
    )
    stem = f"comparison_{provider}"
    (out_dir / f"{stem}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_comparison_markdown(data)
    (out_dir / f"{stem}.md").write_text(md, encoding="utf-8")
    m = data["modes"]["multi"]["summary"]; s = data["modes"]["single"]["summary"]
    print(f"[e2e:{provider}] scenarios={data['n_scenarios']} multi={m['passed']}/{m['n']} ({m['success_rate']:.1%}) "
          f"single={s['passed']}/{s['n']} ({s['success_rate']:.1%}) "
          f"avg_calls multi={m['avg_model_calls']:.2f} single={s['avg_model_calls']:.2f}")
    if provider == "offline":
        print("  注意：这是离线规则模型的管道自检，不是真实 LLM 对比结论。")
    return data


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run OrderWeave evaluations")
    p.add_argument("task", choices=["intent", "e2e", "all"])
    p.add_argument("--provider", choices=["auto", "openai", "offline"], default="auto")
    p.add_argument("--split", choices=["dev", "locked"], default="locked",
                   help="意图评测使用的数据划分；locked 为不参与调优的留出集")
    p.add_argument("--limit", type=int, default=None, help="只跑前 N 条，用于冒烟")
    p.add_argument("--ids", default=None, help="逗号分隔的用例 ID")
    p.add_argument("--out-dir", default=str(ROOT / "eval" / "results"))
    return p


async def async_main(args) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    settings, model, provider = _model_provider(get_settings(), args.provider)
    print(f"OrderWeave eval | task={args.task} provider={provider} model={model.name}")
    if provider == "offline":
        print("当前是 offline-rules（规则演示）模式，只用于验证管道与判分器。")
    if args.task in ("intent", "all"):
        await run_intent(args, settings, model, provider, out_dir)
    if args.task in ("e2e", "all"):
        await run_e2e(args, settings, model, provider, out_dir)
    return 0


def main() -> int:
    args = build_parser().parse_args()
    try:
        return asyncio.run(async_main(args))
    except SystemExit:
        raise
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

