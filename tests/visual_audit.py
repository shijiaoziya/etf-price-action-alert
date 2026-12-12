"""Visual clarity & interaction audit (v3) on temporary port 18766."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
SCREENSHOT_DIR = Path(
    r"C:\Users\Lenovo\.gemini\antigravity\brain\c439099e-5ad2-4219-a571-73dd04358887"
)
HOST = "127.0.0.1"
PORT = 18766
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
    page.wait_for_timeout(450)
    search.fill("")
    page.wait_for_timeout(150)
    return elapsed_ms


def switch_timeframe(page: Page, tf: str) -> None:
    btn = page.locator(f'#tfSwitcher .tf-btn[data-tf="{tf}"]')
    btn.click()
    page.wait_for_function(
        f"document.querySelector('#tfSwitcher .tf-btn.active')?.dataset.tf === '{tf}'",
        timeout=5000,
    )
    page.wait_for_timeout(500)


def take_shot(page: Page, filename: str) -> str:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = SCREENSHOT_DIR / filename
    page.screenshot(path=str(out_path), full_page=False)
    return str(out_path)


def check_forbidden_dom_text(page: Page) -> list[str]:
    """Check visible & full DOM text for forbidden legacy/debug strings."""
    data = page.evaluate(
        """() => {
            const innerText = document.body.innerText || '';
            const textContent = document.body.textContent || '';
            return { innerText, textContent };
        }"""
    )
    patterns = [
        ("EMA", r"\bEMA\b"),
        ("ATR(14)", r"ATR\s*\(\s*14\s*\)"),
        ("近价容差", r"近价容差"),
        ("W:/D:/H:", r"(?:^|\s)[WDH]:"),
        ("N触", r"\d+\s*触"),
        ("Nbar", r"\d+\s*bar\b"),
    ]
    findings: list[str] = []
    for label, pat in patterns:
        for scope_name, text in (("innerText", data["innerText"]), ("textContent", data["textContent"])):
            m = re.search(pat, text, flags=re.IGNORECASE)
            if m:
                start = max(0, m.start() - 20)
                end = min(len(text), m.end() + 20)
                snippet = text[start:end].replace("\n", " ").strip()
                findings.append(f"[{scope_name}] matched {label}: ...{snippet}...")
    return findings


def find_line_hit_point(page: Page, prefer_far: bool = True) -> dict[str, Any] | None:
    """Scan chart canvas vertically using PAHitRegistry to find a real line coordinate."""
    return page.evaluate(
        """(preferFar) => {
            const el = document.getElementById('chartContainer');
            if (!el || !window.PAHitRegistry) return null;
            const rect = el.getBoundingClientRect();
            const xs = [rect.width * 0.42, rect.width * 0.55, rect.width * 0.30];
            let fallback = null;
            for (const x of xs) {
                for (let y = 30; y < rect.height - 160; y += 3) {
                    const hits = window.PAHitRegistry.hitTest(x, y, 6);
                    if (hits && hits.length > 0) {
                        const first = hits[0];
                        const lv = first.level || {};
                        const isFar = lv.is_near === false || lv.near === false || lv.scope === 'far';
                        const candidate = {
                            pageX: rect.left + x,
                            pageY: rect.top + y,
                            localX: x,
                            localY: y,
                            id: lv.id || '',
                            label: lv.label || '',
                            timeframe: lv.timeframe || '',
                            isFar: Boolean(isFar),
                            hitCount: hits.length,
                        };
                        if (preferFar && isFar) return candidate;
                        if (!fallback) fallback = candidate;
                    }
                }
            }
            return fallback;
        }""",
        prefer_far,
    )


def find_blank_point(page: Page) -> dict[str, float] | None:
    return page.evaluate(
        """() => {
            const el = document.getElementById('chartContainer');
            if (!el || !window.PAHitRegistry) return null;
            const rect = el.getBoundingClientRect();
            for (let y = 25; y < rect.height - 180; y += 12) {
                for (let x = 40; x < rect.width - 100; x += 60) {
                    const hits = window.PAHitRegistry.hitTestCluster(x, y, 12, 10);
                    if (!hits || hits.length === 0) {
                        return { pageX: rect.left + x, pageY: rect.top + y };
                    }
                }
            }
            return { pageX: rect.left + 30, pageY: rect.top + 30 };
        }"""
    )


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
    failures: list[str] = []

    try:
        status_meta = wait_for_server(BASE_URL, timeout_sec=25.0)
        assert status_meta.get("status") == "ok", f"Unexpected /api/status: {status_meta}"

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            context = browser.new_context(viewport={"width": 1600, "height": 1000})
            page = context.new_page()

            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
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
            page.wait_for_timeout(700)

            # 1. DOM & screen ratio checks
            detail_count = page.locator("#detailPanel").count()
            if detail_count != 0:
                failures.append(f"#detailPanel still exists (count={detail_count})")

            chart_box = page.locator("#chartContainer").bounding_box()
            if not chart_box or chart_box["width"] < 1300 or chart_box["height"] < 900:
                failures.append(f"#chartContainer size too small: {chart_box}")

            forbidden_hits = check_forbidden_dom_text(page)
            if forbidden_hits:
                failures.extend([f"Forbidden DOM text: {h}" for h in forbidden_hits])

            top1_sym = page.locator(".etf-item").nth(0).get_attribute("data-symbol") or ""
            active_tf = page.locator("#tfSwitcher .tf-btn.active").get_attribute("data-tf")
            if active_tf != "1d":
                failures.append(f"Default timeframe expected 1d, got {active_tf}")

            # Verify MA关键位 layer chip is inactive by default
            ma_chip = page.locator('#layersBar .layer-chip[data-layer="ma_level"]')
            if ma_chip.count() == 0:
                failures.append("MA关键位 layer-chip[data-layer='ma_level'] not found in #layersBar")
            else:
                ma_classes = ma_chip.get_attribute("class") or ""
                if "active" in ma_classes.split():
                    failures.append(f"Expected MA关键位 layer-chip default inactive, got class='{ma_classes}'")

            # Shot 1: Default 1d (Top1)
            screenshots.append({
                "file": take_shot(page, f"v3_01_default_{top1_sym}_1d.png"),
                "desc": f"图1 默认1d ({top1_sym})",
            })

            # Shot 2: Representative symbols 510050 / 510300 / 512760 / 518880 in 1d
            for sym in ("510050", "510300", "512760", "518880"):
                if sym == top1_sym:
                    continue
                select_symbol_in_ui(page, sym)
                screenshots.append({
                    "file": take_shot(page, f"v3_02_{sym}_1d.png"),
                    "desc": f"图2 代表标的 {sym} 1d",
                })

            # Switch to 510050 for Shots 3-6
            target_sym = "510050"
            select_symbol_in_ui(page, target_sym)

            # Shot 3: Click 远端: 隐藏
            far_btn = page.locator("#farModeBtn")
            far_btn.click()
            page.wait_for_timeout(400)
            far_text = far_btn.inner_text().strip()
            if "隐藏" not in far_text:
                failures.append(f"Expected #farModeBtn text to contain '隐藏', got '{far_text}'")
            screenshots.append({
                "file": take_shot(page, f"v3_03_{target_sym}_far_hidden.png"),
                "desc": f"图3 {target_sym} 远端隐藏",
            })
            # Restore 远端: 淡化 for hover/click test
            far_btn.click()
            page.wait_for_timeout(400)

            # Shot 4: Real mouse hover on a line (prefer faded far line), verify NO popover text
            hit_pt = find_line_hit_point(page, prefer_far=True)
            if not hit_pt:
                failures.append("Could not find any hit point via PAHitRegistry")
            else:
                page.mouse.move(hit_pt["pageX"], hit_pt["pageY"])
                page.wait_for_timeout(300)
                popover_visible_on_hover = page.locator("#levelPopover").is_visible()
                if popover_visible_on_hover:
                    failures.append("#levelPopover appeared on hover (must be silent on hover)")
                screenshots.append({
                    "file": take_shot(page, f"v3_04_{target_sym}_hover_line.png"),
                    "desc": f"图4 鼠标悬停高亮线 ({hit_pt.get('label', '')})",
                })

                # Shot 5: Real mouse click on that highlighted line -> popover card
                page.mouse.click(hit_pt["pageX"], hit_pt["pageY"])
                page.wait_for_timeout(300)
                pop = page.locator("#levelPopover")
                if not pop.is_visible():
                    failures.append("#levelPopover did not appear after clicking highlighted line")
                pop_text = pop.inner_text().strip() if pop.is_visible() else ""
                if re.search(r"\d+\s*触|\d+\s*bar\b", pop_text, re.IGNORECASE):
                    failures.append(f"Popover contains forbidden intermediate stats: {pop_text}")
                screenshots.append({
                    "file": take_shot(page, f"v3_05_{target_sym}_click_popover.png"),
                    "desc": "图5 点击高亮线弹出紧凑卡片",
                })

                # Click blank area to close popover
                blank_pt = find_blank_point(page)
                if blank_pt:
                    page.mouse.click(blank_pt["pageX"], blank_pt["pageY"])
                    page.wait_for_timeout(250)
                    if pop.is_visible():
                        failures.append("#levelPopover did not close when clicking blank area")

            # Shot 6: Collapse left sidebar + 1w / 1h
            page.locator("#sidebarToggleBtn").click()
            page.wait_for_timeout(350)
            collapsed_box = page.locator("#chartContainer").bounding_box()
            if not collapsed_box or collapsed_box["width"] < 1500:
                failures.append(f"Collapsed #chartContainer width < 1500: {collapsed_box}")
            screenshots.append({
                "file": take_shot(page, f"v3_06a_{target_sym}_collapsed_1d.png"),
                "desc": "图6a 折叠左侧榜单 1d 全屏看盘",
            })

            switch_timeframe(page, "1w")
            screenshots.append({
                "file": take_shot(page, f"v3_06b_{target_sym}_collapsed_1w.png"),
                "desc": "图6b 折叠左侧榜单 1w 周线",
            })

            switch_timeframe(page, "1h")
            screenshots.append({
                "file": take_shot(page, f"v3_06c_{target_sym}_collapsed_1h.png"),
                "desc": "图6c 折叠左侧榜单 1h 小时线",
            })

            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    if console_errors:
        failures.append(f"console_errors={len(console_errors)}: {console_errors}")
    if page_errors:
        failures.append(f"page_errors={len(page_errors)}: {page_errors}")
    if request_failures:
        failures.append(f"request_failures={len(request_failures)}: {request_failures}")
    if http_errors:
        failures.append(f"http_errors={len(http_errors)}: {http_errors}")

    result = {
        "passed": len(failures) == 0,
        "top1_symbol": top1_sym if "top1_sym" in locals() else "",
        "chart_box_default": chart_box if "chart_box" in locals() else None,
        "chart_box_collapsed": collapsed_box if "collapsed_box" in locals() else None,
        "hit_point": hit_pt if "hit_pt" in locals() else None,
        "popover_text": pop_text if "pop_text" in locals() else "",
        "console_errors": len(console_errors),
        "page_errors": len(page_errors),
        "request_failures": len(request_failures),
        "http_errors": len(http_errors),
        "failures": failures,
        "screenshots": screenshots,
    }
    return result


if __name__ == "__main__":
    report = run_audit()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] else 1)
