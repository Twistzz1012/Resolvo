"""Headless browser smoke test for the user chat + human operator console.

Starts an isolated offline server by default, drives the full golden path with
Playwright using the locally installed Microsoft Edge, and writes screenshots.

    .venv/Scripts/python scripts/ui_smoke.py
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path("/usr/bin/microsoft-edge"),
    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
]


def find_browser() -> str:
    explicit = os.environ.get("ORDERWEAVE_EDGE_PATH")
    if explicit:
        return explicit
    for path in DEFAULT_EDGE_PATHS:
        if path.exists():
            return str(path)
    raise SystemExit("未找到 Edge；可通过 ORDERWEAVE_EDGE_PATH 指定 Chromium/Edge 可执行文件。")


def wait_health(base: str, timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # server still starting
            last = exc
            time.sleep(0.3)
    raise RuntimeError(f"server did not become healthy: {last}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=None, help="使用已经启动且数据干净的服务；默认自启隔离 offline 服务")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--out-dir", default=str(ROOT / "docs" / "screenshots"))
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots = Path(args.out_dir)
    shots.mkdir(parents=True, exist_ok=True)

    server = None
    base = args.base_url
    if not base:
        base = f"http://127.0.0.1:{args.port}"
        db = ROOT / "var" / "ui-smoke.db"
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db) + suffix)
            if p.exists():
                p.unlink()
        env = os.environ.copy()
        env.update({
            "ORDERWEAVE_LLM_PROVIDER": "offline",
            "ORDERWEAVE_DB_PATH": str(db),
            "ORDERWEAVE_PORT": str(args.port),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        })
        server = subprocess.Popen(
            [sys.executable, "-m", "orderweave.cli", "serve", "--port", str(args.port)],
            cwd=str(ROOT), env=env,
        )
        try:
            wait_health(base)
            errors = _drive(base, shots, find_browser(), args.headed)
        finally:
            server.terminate()
            try:
                server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                server.kill()
    else:
        errors = _drive(base, shots, find_browser(), args.headed)
    if errors:
        print("BROWSER_ERRORS", len(errors))
        for e in errors[:20]:
            print(e)
        return 1
    print("UI smoke OK; screenshots:", shots)
    return 0


def _drive(base: str, shots: Path, executable: str, headed: bool) -> list[str]:
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=executable, headless=not headed)
        ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
        page = ctx.new_page()
        page.on("console", lambda msg: errors.append(f"console {msg.type}: {msg.text}") if msg.type == "error" else None)
        page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
        page.goto(base + "/", wait_until="networkidle")
        page.screenshot(path=str(shots / "01-login.png"), full_page=True)
        page.locator("#loginCustomer").select_option(index=0)
        page.locator("#loginMode").select_option("multi")
        page.locator("#loginBtn").click()
        expect(page.locator("#chatView")).to_be_visible(timeout=15000)
        page.wait_for_timeout(400)
        expect(page.locator("#phaseBadge")).to_contain_text("在线")
        page.screenshot(path=str(shots / "02-chat-welcome.png"), full_page=True)

        page.locator("#messageInput").fill("把订单 OW20260309001 取消")
        page.locator("#sendBtn").click()
        expect(page.locator(".pending-card")).to_be_visible(timeout=20000)
        expect(page.locator(".pending-card")).to_contain_text("取消订单")
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "03-confirm-card.png"), full_page=True)
        page.locator(".pending-card .btn-accent").click()
        expect(page.locator(".pending-card")).to_have_count(0, timeout=20000)
        expect(page.locator("#chatScroll")).to_contain_text("已取消订单", timeout=5000)
        page.wait_for_timeout(250)
        page.screenshot(path=str(shots / "04-cancelled.png"), full_page=True)

        page.locator("#messageInput").fill("我的耳机左耳没声音，用了三天，我想退货")
        page.locator("#sendBtn").click()
        expect(page.locator(".pending-card")).to_be_visible(timeout=20000)
        expect(page.locator(".pending-card")).to_contain_text("申请退货")
        page.locator(".pending-card .btn-accent").click()
        expect(page.locator("#chatScroll")).to_contain_text("退货申请已提交", timeout=20000)
        page.wait_for_timeout(250)
        page.screenshot(path=str(shots / "05-return-applied.png"), full_page=True)

        page.locator("#quickPrompts .quick-chip", has_text="转人工").click()
        expect(page.locator(".banner")).to_be_visible(timeout=20000)
        expect(page.locator("#phaseBadge")).to_contain_text("人工处理中")
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "06-waiting-human.png"), full_page=True)

        agent = ctx.new_page()
        agent.on("console", lambda msg: errors.append(f"agent console {msg.type}: {msg.text}") if msg.type == "error" else None)
        agent.on("pageerror", lambda err: errors.append(f"agent pageerror: {err}"))
        agent.on("dialog", lambda dialog: dialog.accept())
        agent.goto(base + "/agent", wait_until="networkidle")
        expect(agent.locator(".ticket-card").first).to_be_visible(timeout=15000)
        agent.wait_for_timeout(400)
        agent.screenshot(path=str(shots / "07-agent-queue.png"), full_page=True)
        expect(agent.locator("#ticketContent")).to_be_visible(timeout=15000)
        agent.locator("#replyInput").fill("您好，我是人工坐席小王，已看到您的退货申请，正在为您核实。")
        agent.locator("#replyBtn").click()
        expect(agent.locator(".op-msg.human").last).to_contain_text("人工坐席小王", timeout=15000)
        agent.wait_for_timeout(300)
        agent.screenshot(path=str(shots / "08-agent-human-reply.png"), full_page=True)

        expect(page.locator("#chatScroll")).to_contain_text("正在为您核实", timeout=15000)
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "09-user-sees-human.png"), full_page=True)
        agent.locator("#resolveBtn").click()
        expect(agent.locator("#detailActions")).to_contain_text("已结束", timeout=15000)
        agent.wait_for_timeout(700)
        agent.screenshot(path=str(shots / "10-agent-resolved.png"), full_page=True)
        expect(page.locator("#phaseBadge")).to_contain_text("在线", timeout=15000)
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "11-user-resumed.png"), full_page=True)

        page.locator("#messageInput").fill("退货运费谁出")
        page.locator("#sendBtn").click()
        expect(page.locator(".msg.assistant .bubble").last).to_contain_text("POL-RET-7", timeout=20000)
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "12-policy-after-resume.png"), full_page=True)

        page.locator("#switchAccountBtn").click()
        expect(page.locator("#loginView")).to_be_visible()
        page.locator("#loginCustomer").select_option(index=0)
        page.locator("#loginMode").select_option("single")
        page.locator("#loginBtn").click()
        expect(page.locator("#modeBadge")).to_contain_text("单 Agent")
        page.locator("#messageInput").fill("帮我查一下我的订单")
        page.locator("#sendBtn").click()
        expect(page.locator("#chatScroll")).to_contain_text("OW20260309001", timeout=20000)
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "13-single-agent.png"), full_page=True)

        page.locator("#traceToggle").click()
        expect(page.locator("#traceDrawer")).to_be_visible()
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "14-trace-drawer.png"), full_page=True)
        ctx.close()
        browser.close()
    return errors


if __name__ == "__main__":
    raise SystemExit(main())

