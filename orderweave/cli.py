from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Any

from .config import Settings, get_settings
from .orchestrator import OrchestratorError, OrderWeaveOrchestrator


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def _print_turn(result: Any) -> None:
    if result.pending_action:
        pass
    for message in result.messages:
        print(f"\n客服> {message['content']}\n")
    if not result.messages:
        if result.stop_reason == "waiting_human":
            print("\n[系统] 人工坐席处理中，您的消息已记录，AI 暂停自动回复。\n")
        else:
            print(f"\n[系统] 无新回复（{result.stop_reason}）\n")
    if result.ticket:
        print(f"[系统] 已转人工，工单号 {result.ticket['id']}。可打开 /agent 页面以人工坐席身份接管。\n")
    if result.roles:
        print(f"[轨迹] roles={result.roles} calls={result.usage.model_calls} stop={result.stop_reason}")


async def chat(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.db:
        settings = settings.model_copy(update={"db_path": args.db})
    if args.provider:
        settings = settings.model_copy(update={"llm_provider": args.provider})
    async with OrderWeaveOrchestrator(settings) as orch:
        customer = orch.get_customer_public(args.customer)
        if not customer:
            print(f"未知客户 {args.customer}。选择：C1001 林晓、C1002 陈默、C1003 周宁。")
            return 2
        state = await orch.new_session(customer["customer_id"], args.mode)
        cfg = settings.public_summary()
        print(f"OrderWeave 演示 | 客户：{customer['name']} ({customer['customer_id']}) | 模式：{args.mode} | 模型：{cfg['model']} ({cfg['provider']})")
        print(f"会话：{state.session_id}。输入 /exit 退出；/new 重新开始。")
        print("试试：帮我查一下我的订单 / 把订单 OW20260309001 取消 / 我的耳机左耳没声音了，用了三天，我想退货 / 转人工")
        while True:
            try:
                text = await asyncio.to_thread(input, "\n您> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            text = text.strip()
            if not text:
                continue
            if text in ("/exit", "/quit", "exit", "quit"):
                break
            if text == "/new":
                state = await orch.new_session(customer["customer_id"], args.mode)
                print(f"已新建会话 {state.session_id}")
                continue
            if text == "/snapshot":
                snap = orch.snapshot(state.session_id)
                print(snap["state"])
                continue
            try:
                result = await orch.handle_user_message(state.session_id, text)
            except OrchestratorError as exc:
                print(f"[错误] {exc.message}")
                continue
            except Exception as exc:
                print(f"[错误] {type(exc).__name__}: {exc}")
                continue
            _print_turn(result)
        return 0


def serve(args: argparse.Namespace) -> int:
    import uvicorn

    os.environ["ORDERWEAVE_PORT"] = str(args.port)
    os.environ["ORDERWEAVE_HOST"] = args.host
    from .api import app

    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orderweave", description="OrderWeave stateful multi-agent retail customer service")
    sub = parser.add_subparsers(dest="command", required=True)
    chat_p = sub.add_parser("chat", help="在终端中与订单客服对话")
    chat_p.add_argument("--customer", default="C1001", help="演示客户 ID：C1001/C1002/C1003")
    chat_p.add_argument("--mode", choices=["multi", "single"], default="multi", help="multi=四角色协作；single=单 Agent 公平对照")
    chat_p.add_argument("--provider", choices=["auto", "openai", "offline"], default=None)
    chat_p.add_argument("--db", default=None)
    chat_p.set_defaults(func=lambda a: asyncio.run(chat(a)))
    serve_p = sub.add_parser("serve", help="启动 FastAPI + Web 聊天/人工坐席页面")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8000)
    serve_p.set_defaults(func=serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())

