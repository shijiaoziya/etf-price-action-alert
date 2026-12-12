"""Stage 4 Round 2: End-to-end Playwright visual & price-action audit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
SCREENSHOT_DIR = Path(
    r"C:\Users\Lenovo\.gemini\antigravity\brain\02eab89c-865f-49b7-adb8-3865789a6886"
)
HOST = "127.0.0.1"
PORT = 18765
BASE_URL = f"http://{HOST}:{PORT}"


def wait_for_server(url: str, timeout_sec: float = 25.0) -> dict[str, Any]:
    deadline = time.time() + timeout_sec
    last_err: Exception | None = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.time() < deadline:
        try:
            with opener.open(f"{url}/api/status", timeout=2.0) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(0.3)
    raise RuntimeError(f"Server did not become ready within {timeout_sec}s: {last_err}")


def select_symbol_in_ui(page: Page, symbol: str) -> float:
    search = page.locator("#searchInput")
    search.fill("")
    search.fill(symbol)
    item = page.locator(f'.etf-item[data-symbol="{symbol}"]').first
    item.wait_for(state="visible", timeout=5000)
    t0 = time.perf_counter()
    item.click()
    page.wait_for_function(
        f"document.getElementById('hdrCode').textContent.trim().startsWith('{symbol}')",
        timeout=5000,
    )
    page.locator("#chartLoading").wait_for(state="hidden", timeout=5000)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    page.wait_for_timeout(400)
    search.fill("")
    page.wait_for_timeout(120)
    return elapsed_ms


def switch_timeframe(page: Page, tf: str) -> None:
    btn = page.locator(f'#tfSwitcher .tf-btn[data-tf="{tf}"]')
    btn.click()
    page.wait_for_function(
        f"document.querySelector('#tfSwitcher .tf-btn.active')?.dataset.tf === '{tf}'",
        timeout=5000,
    )
    page.wait_for_timeout(450)


def switch_viewport_bars(page: Page, bars_val: str) -> None:
    btn = page.locator(f'#viewportSwitcher .tf-btn[data-bars="{bars_val}"]')
    btn.click()
    page.wait_for_function(
        f"document.querySelector('#viewportSwitcher .tf-btn.active')?.dataset.bars === '{bars_val}'",
        timeout=5000,
    )
    page.wait_for_timeout(450)


def take_shot(page: Page, filename: str) -> str:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = SCREENSHOT_DIR / filename
    page.screenshot(path=str(out_path), full_page=False)
    return str(out_path)


def run_audit() -> dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)

    proc = subprocess.Popen(
        [sys.executable, "-m", "src.pipeline.server", "--host", HOST, "--port", str(PORT)],
        cwd=str(ROOT_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )

    console_errors: list[str] = []
    page_errors: list[str] = []
    request_failures: list[str] = []
    http_errors: list[str] = []
    screenshots: list[dict[str, str]] = []

    try:
        status_meta = wait_for_server(BASE_URL, timeout_sec=25.0)
        assert status_meta.get("status") == "ok", f"Unexpected /api/status: {status_meta}"
        assert status_meta.get("report_exists") is True, "latest_report.json missing"

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            context = browser.new_context(viewport={"width": 1600, "height": 1000})
            page = context.new_page()

            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "requestfailed",
                lambda req: request_failures.append(f"{req.method} {req.url}: {req.failure}"),
            )
            page.on(
                "response",
                lambda resp: http_errors.append(f"{resp.status} {resp.url}")
                if resp.status >= 400
                else None,
            )

            page.goto(BASE_URL, wait_until="networkidle", timeout=20000)
            page.locator(".etf-item").first.wait_for(state="visible", timeout=10000)
            page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
            page.wait_for_timeout(600)

            # 1. Verify 120 ETFs & strict descending score sort
            count = page.locator(".etf-item").count()
            assert count == 120, f"Expected 120 ETF items, got {count}"
            scores_text = page.locator(".etf-item .score-badge").all_inner_texts()
            scores = [int(s.replace("分", "").strip()) for s in scores_text]
            assert scores == sorted(scores, reverse=True), "Not sorted descending"
            top1_sym = page.locator(".etf-item").nth(0).get_attribute("data-symbol") or ""

            # 2. Default 1d & focus mode
            assert page.locator("#tfSwitcher .tf-btn.active").get_attribute("data-tf") == "1d"
            assert page.locator("#viewModeSwitcher .tf-btn.active").get_attribute("data-mode") == "focus"

            # Shot 1: Top-1 1d default focus (150 bars)
            screenshots.append({
                "file": take_shot(page, f"r2_01_top1_{top1_sym}_1d_focus.png"),
                "desc": f"Top1 {top1_sym} 1d聚焦",
            })

            # Shot 2: Top-1 1d Full History (2020~now)
            switch_viewport_bars(page, "all")
            screenshots.append({
                "file": take_shot(page, f"r2_02_top1_{top1_sym}_1d_all_history.png"),
                "desc": f"Top1 {top1_sym} 1d全历史",
            })
            switch_viewport_bars(page, "150")

            # Shot 3: Top-1 1w
            switch_timeframe(page, "1w")
            screenshots.append({
                "file": take_shot(page, f"r2_03_top1_{top1_sym}_1w.png"),
                "desc": f"Top1 {top1_sym} 1w周线",
            })

            # Shot 4: Top-1 1h (with 1w thick + 1d medium + 1h thin overlay)
            switch_timeframe(page, "1h")
            screenshots.append({
                "file": take_shot(page, f"r2_04_top1_{top1_sym}_1h.png"),
                "desc": f"Top1 {top1_sym} 1h叠加",
            })
            switch_timeframe(page, "1d")

            # Shot 5: Confluence cluster click focus
            cluster_item = page.locator("#clustersList .level-row").first
            assert cluster_item.count() > 0, "Expected at least 1 cluster row in #clustersList"
            cluster_item.click()
            page.wait_for_timeout(350)
            clear_btn = page.locator("#clearFocusBtn")
            assert clear_btn.is_visible(), "Expected #clearFocusBtn visible after cluster click"
            screenshots.append({
                "file": take_shot(page, f"r3_05_top1_{top1_sym}_cluster_focus.png"),
                "desc": "共振簇单结构聚焦",
            })
            clear_btn.click()
            page.wait_for_timeout(200)

            # 3. Test pan/zoom smoothness & LRU cache switching speed
            chart_box = page.locator("#chartContainer").bounding_box()
            assert chart_box and chart_box["width"] > 400 and chart_box["height"] > 300
            cx = chart_box["x"] + chart_box["width"] * 0.5
            cy = chart_box["y"] + chart_box["height"] * 0.45

            t_pan0 = time.perf_counter()
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx + 180, cy, steps=12)
            page.mouse.up()
            page.mouse.wheel(0, -240)
            page.mouse.wheel(0, 240)
            pan_ms = (time.perf_counter() - t_pan0) * 1000.0
            switch_viewport_bars(page, "150")

            # Cache switch test: Top-1 -> 515080 -> Top-1
            _ = select_symbol_in_ui(page, "515080")
            cached_switch_ms = select_symbol_in_ui(page, top1_sym)

            # 4. Test TV Drawing Toolbar (trendline, rect, fib, undo, localStorage) + Offline Indicators (BOLL, MACD, RSI)
            x1, y1 = chart_box["x"] + chart_box["width"] * 0.25, chart_box["y"] + chart_box["height"] * 0.55
            x2, y2 = chart_box["x"] + chart_box["width"] * 0.55, chart_box["y"] + chart_box["height"] * 0.30

            # Trendline
            page.locator('#drawingToolbar .draw-btn[data-tool="trendline"]').click()
            page.mouse.click(x1, y1)
            page.mouse.move(x2, y2, steps=5)
            page.mouse.click(x2, y2)
            page.wait_for_timeout(150)

            # Rect
            page.locator('#drawingToolbar .draw-btn[data-tool="rect"]').click()
            page.mouse.click(x1 + 40, y1 - 30)
            page.mouse.move(x2 - 40, y2 + 30, steps=5)
            page.mouse.click(x2 - 40, y2 + 30)
            page.wait_for_timeout(150)

            # Fib
            page.locator('#drawingToolbar .draw-btn[data-tool="fib"]').click()
            page.mouse.click(x1 + 80, y1 + 20)
            page.mouse.move(x2 + 20, y2 - 20, steps=5)
            page.mouse.click(x2 + 20, y2 - 20)
            page.wait_for_timeout(150)

            ls_before_undo = page.evaluate(
                "() => Object.entries(localStorage).filter(([k]) => k.includes('drawings') || k.includes('pa_draw')).map(([k,v]) => [k, JSON.parse(v).length])"
            )
            page.locator('#drawingToolbar .draw-btn[data-action="undo"]').click()
            page.wait_for_timeout(150)
            ls_after_undo = page.evaluate(
                "() => Object.entries(localStorage).filter(([k]) => k.includes('drawings') || k.includes('pa_draw')).map(([k,v]) => [k, JSON.parse(v).length])"
            )

            # Enable BOLL, MACD, RSI
            page.locator("#indicatorBtn").click()
            page.wait_for_timeout(150)
            for ind in ("boll", "macd", "rsi"):
                cb = page.locator(f'#indicatorMenu input[data-ind="{ind}"]')
                if not cb.is_checked():
                    cb.check()
                    page.wait_for_timeout(120)
            page.locator("#indicatorBtn").click()
            page.wait_for_timeout(450)

            # Shot 6: Drawings + Indicators
            screenshots.append({
                "file": take_shot(page, "r2_06_draw_and_indicators.png"),
                "desc": "自主画图与离线指标",
            })

            # Clear drawings & turn off extra indicators before representative symbol shots
            page.locator('#drawingToolbar .draw-btn[data-action="clear"]').click()
            page.locator("#indicatorBtn").click()
            for ind in ("boll", "macd", "rsi"):
                cb = page.locator(f'#indicatorMenu input[data-ind="{ind}"]')
                if cb.is_checked():
                    cb.uncheck()
                    page.wait_for_timeout(80)
            page.locator("#indicatorBtn").click()
            page.wait_for_timeout(200)

            # 5. Representative symbols in 250-bar viewport (to inspect full 250-bar recall)
            switch_viewport_bars(page, "250")
            reps = [
                ("515080", "中证红利"),
                ("510880", "红利ETF"),
                ("510300", "沪深300"),
                ("512760", "半导体ETF"),
                ("513130", "恒生科技"),
                ("518880", "黄金ETF"),
            ]
            for idx, (sym, label) in enumerate(reps, start=7):
                select_symbol_in_ui(page, sym)
                switch_timeframe(page, "1d")
                screenshots.append({
                    "file": take_shot(page, f"r2_{idx:02d}_rep_{sym}_1d.png"),
                    "desc": f"{label}{sym}日线",
                })

            context.close()
            browser.close()

        assert not console_errors, f"Console errors: {console_errors}"
        assert not page_errors, f"Page errors: {page_errors}"
        assert not request_failures, f"Request failures: {request_failures}"
        assert not http_errors, f"HTTP >= 400 errors: {http_errors}"

        return {
            "ok": True,
            "universe_count": count,
            "top1_symbol": top1_sym,
            "pan_zoom_ms": round(pan_ms, 1),
            "cached_switch_ms": round(cached_switch_ms, 1),
            "ls_before_undo": ls_before_undo,
            "ls_after_undo": ls_after_undo,
            "console_errors": console_errors,
            "page_errors": page_errors,
            "request_failures": request_failures,
            "http_errors": http_errors,
            "screenshots": screenshots,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


if __name__ == "__main__":
    print(json.dumps(run_audit(), ensure_ascii=False, indent=2))
