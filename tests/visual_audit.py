"""Visual clarity & interaction audit (v4) on temporary port 18766."""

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
    r"C:\Users\Lenovo\.gemini\antigravity\brain\10722062-4157-4e3c-ae40-f5e0a37b4421"
)
HOST = "127.0.0.1"
PORT = 18766
BASE_URL = f"http://{HOST}:{PORT}"

AUDIT_INIT_SCRIPT = """
(() => {
  let _lwc = undefined;
  Object.defineProperty(window, 'LightweightCharts', {
    configurable: true,
    enumerable: true,
    get() { return _lwc; },
    set(val) {
      if (val && typeof val.createChart === 'function' && !val.__auditWrapped) {
        const origCreateChart = val.createChart.bind(val);
        const wrapped = Object.assign({}, val, {
          __auditWrapped: true,
          createChart(container, options) {
            const chart = origCreateChart(container, options);
            window.__auditChart = chart;
            if (typeof chart.addSeries === 'function') {
              const origAddSeries = chart.addSeries.bind(chart);
              chart.addSeries = function(...args) {
                const s = origAddSeries(...args);
                if (!window.__auditCandleSeries) {
                  window.__auditCandleSeries = s;
                }
                return s;
              };
            }
            return chart;
          }
        });
        _lwc = wrapped;
      } else {
        _lwc = val;
      }
    }
  });
})();
"""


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
    page.wait_for_timeout(550)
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
    page.wait_for_timeout(550)


def take_shot(page: Page, filename: str) -> str:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = SCREENSHOT_DIR / filename
    page.screenshot(path=str(out_path), full_page=False)
    return str(out_path)


def check_forbidden_dom_and_sidebar(page: Page) -> list[str]:
    """Check visible DOM & left sidebar for forbidden legacy/debug/interaction tags."""
    data = page.evaluate(
        """() => {
            const innerText = document.body.innerText || '';
            const textContent = document.body.textContent || '';
            const sidebarItems = Array.from(document.querySelectorAll('.etf-item')).map(el => ({
                symbol: el.dataset.symbol || '',
                text: (el.innerText || '').trim(),
                html: el.innerHTML || '',
            }));
            return { innerText, textContent, sidebarItems };
        }"""
    )
    patterns = [
        ("EMA", r"\bEMA\b"),
        ("ATR(14)", r"ATR\s*\(\s*14\s*\)"),
        ("近价容差", r"近价容差"),
        ("W:/D:/H:", r"(?:^|\s)[WDH]:"),
        ("N触", r"\d+\s*触"),
        ("Nbar", r"\d+\s*bar\b"),
        ("顶底", r"顶底"),
        ("假突破", r"假突破"),
        ("突破回踩", r"突破回踩"),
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

    # Verify minimal left sidebar rows: only name, code, price, pct
    for item in data["sidebarItems"][:20]:
        lines = [ln.strip() for ln in item["text"].splitlines() if ln.strip()]
        if len(lines) > 4:
            findings.append(f"Sidebar item {item['symbol']} has too many text lines ({len(lines)}): {lines}")
        for bad in ("假突破", "突破回踩", "EMA", "ATR", "W:", "D:", "H:", "评分", "共振"):
            if bad in item["text"]:
                findings.append(f"Sidebar item {item['symbol']} contains forbidden token '{bad}': {item['text']}")
    return findings


def verify_zigzag_pixel_alignment(page: Page) -> dict[str, Any]:
    """Check 1d rendered ZigZag vertices x vs timeScale.timeToCoordinate(bar.time) < 0.5px."""
    return page.evaluate(
        """() => {
            const chart = window.__auditChart;
            const reg = window.PAHitRegistry;
            if (!chart || !reg || !reg._sources) {
                return { ok: false, reason: 'missing chart or PAHitRegistry._sources' };
            }
            const tsApi = chart.timeScale();
            const tpEntries = reg._sources.get('tp') || [];
            const legs1d = tpEntries.filter(e => e && e.level && e.level.kind === 'zigzag_leg' && e.level.timeframe === '1d');
            const legs1w = tpEntries.filter(e => e && e.level && e.level.kind === 'zigzag_leg' && e.level.timeframe === '1w');

            let maxErrPx = 0;
            let checkedVertices = 0;
            const badVertices = [];

            for (const seg of legs1d) {
                const lv = seg.level;
                const pairs = [
                    { x: seg.x1, t: lv.startTime, ts: lv.startTs },
                    { x: seg.x2, t: lv.endTime, ts: lv.endTs },
                ];
                for (const p of pairs) {
                    const coordX = tsApi.timeToCoordinate(p.t !== undefined ? p.t : p.ts);
                    if (coordX === null || coordX === undefined || !Number.isFinite(coordX)) continue;
                    const err = Math.abs(p.x - coordX);
                    checkedVertices += 1;
                    if (err > maxErrPx) maxErrPx = err;
                    if (err >= 0.5) {
                        badVertices.push({ time: p.t, x: p.x, coordX, err });
                    }
                }
            }

            return {
                ok: checkedVertices > 0 && badVertices.length === 0,
                legs1dCount: legs1d.length,
                legs1wCount: legs1w.length,
                checkedVertices,
                maxErrPx,
                badVertices: badVertices.slice(0, 5),
            };
        }"""
    )


def verify_default_layers_and_higher_tf(page: Page) -> dict[str, Any]:
    """Check only zigzag is overlaid across 1w+1d by default, other 1w structures off, fib/MA off, vol on."""
    return page.evaluate(
        """() => {
            const reg = window.PAHitRegistry;
            const tpEntries = (reg && reg._sources && reg._sources.get('tp')) || [];
            const zoneEntries = (reg && reg._sources && reg._sources.get('zones')) || [];
            const higherBtn = document.getElementById('higherTfBtn');
            const fibChip = document.querySelector('#layersBar .layer-chip[data-layer="fib"]');
            const maCheck = document.querySelector('#indicatorMenu input[data-ind="ma"]');
            const volCheck = document.querySelector('#indicatorMenu input[data-ind="vol"]');

            const weeklyNonZigzag = tpEntries.filter(
                e => e && e.level && e.level.timeframe === '1w' && e.level.kind !== 'zigzag_leg'
            ).length + zoneEntries.filter(
                e => e && e.level && e.level.timeframe === '1w'
            ).length;

            const defaultFibs = tpEntries.filter(
                e => e && e.level && String(e.level.type || '').startsWith('fib')
            ).length;

            const legs1d = tpEntries.filter(e => e && e.level && e.level.kind === 'zigzag_leg' && e.level.timeframe === '1d').length;
            const legs1w = tpEntries.filter(e => e && e.level && e.level.kind === 'zigzag_leg' && e.level.timeframe === '1w').length;

            return {
                higherBtnActive: higherBtn ? higherBtn.classList.contains('active-higher') : null,
                fibChipActive: fibChip ? fibChip.classList.contains('active') : null,
                maChecked: maCheck ? maCheck.checked : null,
                volChecked: volCheck ? volCheck.checked : null,
                legs1d,
                legs1w,
                weeklyNonZigzag,
                defaultFibs,
            };
        }"""
    )


def find_visible_zigzag_leg_midpoint(page: Page) -> dict[str, Any] | None:
    """Find a visible 1d zigzag_leg midpoint inside chartContainer away from edges."""
    return page.evaluate(
        """() => {
            const el = document.getElementById('chartContainer');
            const reg = window.PAHitRegistry;
            if (!el || !reg || !reg._sources) return null;
            const rect = el.getBoundingClientRect();
            const tpEntries = reg._sources.get('tp') || [];
            const candidates = [];
            for (const e of tpEntries) {
                if (!e || !e.level || e.level.kind !== 'zigzag_leg' || e.kind !== 'segment') continue;
                const mx = (e.x1 + e.x2) / 2;
                const my = (e.y1 + e.y2) / 2;
                const len = Math.hypot(e.x2 - e.x1, e.y2 - e.y1);
                if (len < 30) continue;
                if (mx > 80 && mx < rect.width - 140 && my > 50 && my < rect.height - 180) {
                    const hits = reg.hitTestCluster(mx, my, 8, 7);
                    if (hits.length > 0 && hits[0].level && hits[0].level.kind === 'zigzag_leg') {
                        candidates.push({
                            id: e.level.id,
                            tf: e.level.timeframe,
                            len,
                            localX: mx,
                            localY: my,
                            pageX: rect.left + mx,
                            pageY: rect.top + my,
                        });
                    }
                }
            }
            candidates.sort((a, b) => b.len - a.len);
            return candidates[0] || null;
        }"""
    )


def inspect_vp_and_leg_fib(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
            const reg = window.PAHitRegistry;
            const tpEntries = (reg && reg._sources && reg._sources.get('tp')) || [];
            const vpEntries = (reg && reg._sources && reg._sources.get('vp')) || [];
            const legFibs = tpEntries
                .filter(e => e && e.level && String(e.level.id || '').startsWith('leg_fib_'))
                .map(e => ({ id: e.level.id, label: e.level.label, price: e.level.price_ref }));
            const vpInfo = vpEntries.map(e => ({
                id: e.level && e.level.id,
                label: e.level && e.level.label,
                price: e.level && e.level.price_ref,
                kind: e.kind,
            }));
            return { legFibs, vpInfo };
        }"""
    )


def inspect_climax_zones_patterns(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
            const el = document.getElementById('chartContainer');
            const rect = el ? el.getBoundingClientRect() : { width: 1400, height: 900 };
            const reg = window.PAHitRegistry;
            const tpEntries = (reg && reg._sources && reg._sources.get('tp')) || [];
            const zoneEntries = (reg && reg._sources && reg._sources.get('zones')) || [];
            const climaxEntries = (reg && reg._sources && reg._sources.get('climax')) || [];

            const labels = [];
            for (const e of [...tpEntries, ...zoneEntries, ...climaxEntries]) {
                if (e && e.level && e.level.label) labels.push(e.level.label);
            }
            const uniqueLabels = Array.from(new Set(labels));

            const climaxOut = climaxEntries.map(e => ({
                x1: e.x1, y1: e.y1, x2: e.x2, y2: e.y2,
                top: Math.min(e.y1, e.y2),
                bottom: Math.max(e.y1, e.y2),
                heightRatio: Math.abs(e.y2 - e.y1) / rect.height,
                bottomRatio: Math.max(e.y1, e.y2) / rect.height,
            }));

            const zonesOut = zoneEntries.map(e => ({
                label: e.level && e.level.label,
                widthRatio: Math.abs(e.x2 - e.x1) / rect.width,
                heightRatio: Math.abs(e.y2 - e.y1) / rect.height,
            }));

            const patternLabels = uniqueLabels.filter(
                l => l.includes('顶') || l.includes('底') || l.includes('颈线') || l.includes('目标')
            );

            return {
                chartWidth: rect.width,
                chartHeight: rect.height,
                uniqueLabels,
                patternLabels,
                climaxCount: climaxOut.length,
                climaxMaxBottomRatio: climaxOut.reduce((m, c) => Math.max(m, c.bottomRatio), 0),
                zonesCount: zonesOut.length,
                zones: zonesOut,
            };
        }"""
    )


def find_blank_point(page: Page) -> dict[str, float]:
    return page.evaluate(
        """() => {
            const el = document.getElementById('chartContainer');
            const rect = el.getBoundingClientRect();
            const reg = window.PAHitRegistry;
            for (let y = 30; y < rect.height - 200; y += 16) {
                for (let x = 50; x < rect.width - 140; x += 60) {
                    const hits = reg ? reg.hitTestCluster(x, y, 14, 10) : [];
                    if (!hits || hits.length === 0) {
                        return { pageX: rect.left + x, pageY: rect.top + y };
                    }
                }
            }
            return { pageX: rect.left + 40, pageY: rect.top + 40 };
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
    metrics: dict[str, Any] = {}

    try:
        status_meta = wait_for_server(BASE_URL, timeout_sec=25.0)
        assert status_meta.get("status") == "ok", f"Unexpected /api/status: {status_meta}"

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            context = browser.new_context(viewport={"width": 1600, "height": 1000})
            page = context.new_page()
            page.add_init_script(AUDIT_INIT_SCRIPT)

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

            # Check 9: Forbidden DOM text & minimal left sidebar
            forbidden = check_forbidden_dom_and_sidebar(page)
            if forbidden:
                failures.extend([f"[Check 9] {f}" for f in forbidden])

            # Check 2 & 8 on default load
            default_state = verify_default_layers_and_higher_tf(page)
            metrics["default_state"] = default_state
            if default_state["legs1d"] == 0 or default_state["legs1w"] == 0:
                failures.append(f"[Check 2] Expected both 1d and 1w zigzag legs by default, got {default_state}")
            if default_state["higherBtnActive"]:
                failures.append("[Check 2] #higherTfBtn should be inactive by default")
            if default_state["weeklyNonZigzag"] != 0:
                failures.append(f"[Check 2] Weekly non-zigzag structures should be off by default, got {default_state['weeklyNonZigzag']}")
            if default_state["fibChipActive"]:
                failures.append("[Check 8] Fib layer chip should be inactive by default")
            if default_state["defaultFibs"] != 0:
                failures.append(f"[Check 8] Expected 0 default fib lines, got {default_state['defaultFibs']}")
            if default_state["maChecked"]:
                failures.append("[Check 8] MA indicator should be unchecked by default")
            if not default_state["volChecked"]:
                failures.append("[Check 8] Volume indicator should be checked by default")

            # Shot 1: Default top1
            top1_sym = page.locator(".etf-item").nth(0).get_attribute("data-symbol") or ""
            screenshots.append({
                "file": take_shot(page, f"v4_01_default_{top1_sym}_1d.png"),
                "desc": f"默认1d视图 ({top1_sym})",
            })

            # Switch to 588000 (M顶 + 爆量日 + 中枢)
            select_symbol_in_ui(page, "588000")

            # Check 1: ZigZag pixel alignment (< 0.5px)
            zz_align_588000 = verify_zigzag_pixel_alignment(page)
            metrics["zigzag_align_588000"] = zz_align_588000
            if not zz_align_588000.get("ok"):
                failures.append(f"[Check 1] 588000 ZigZag alignment failed: {zz_align_588000}")

            # Check 5, 6, 7 on 588000
            czp_588000 = inspect_climax_zones_patterns(page)
            metrics["czp_588000"] = czp_588000
            if czp_588000["climaxCount"] == 0:
                failures.append("[Check 6] Expected climax bars on 588000 1d")
            elif czp_588000["climaxMaxBottomRatio"] >= 0.85:
                failures.append(
                    f"[Check 6] Climax rect extends into volume area: bottomRatio={czp_588000['climaxMaxBottomRatio']:.3f}"
                )
            if any("爆量收盘" in lbl for lbl in czp_588000["uniqueLabels"]):
                failures.append("[Check 6] Found forbidden 爆量收盘 horizontal line")
            if any("顶底" in lbl for lbl in czp_588000["uniqueLabels"]):
                failures.append(f"[Check 5] Found forbidden '顶底' label: {czp_588000['uniqueLabels']}")
            if not any("M顶顶线" in lbl for lbl in czp_588000["patternLabels"]):
                failures.append(f"[Check 5] Expected 'M顶顶线' in 588000 pattern labels, got {czp_588000['patternLabels']}")
            for z in czp_588000["zones"]:
                if z["widthRatio"] > 0.48 or z["heightRatio"] > 0.35:
                    failures.append(f"[Check 7] Zone too large on 588000: {z}")

            screenshots.append({
                "file": take_shot(page, "v4_02_588000_1d_m_top.png"),
                "desc": "588000 1d (ZigZag落点 + M顶 + 爆量K线 + 中枢)",
            })

            # Check 2b: Click #higherTfBtn -> higher TF structures enabled
            page.locator("#higherTfBtn").click()
            page.wait_for_timeout(500)
            higher_on_state = verify_default_layers_and_higher_tf(page)
            metrics["higher_tf_on_588000"] = higher_on_state
            if not higher_on_state["higherBtnActive"]:
                failures.append("[Check 2] #higherTfBtn did not become active-higher after click")
            screenshots.append({
                "file": take_shot(page, "v4_03_588000_higher_tf_on.png"),
                "desc": "588000 开启大周期叠加",
            })
            # Turn off higher TF again
            page.locator("#higherTfBtn").click()
            page.wait_for_timeout(450)

            # Check 3: Hover & click a ZigZag leg -> 144-bin VP + Fib (0.382/0.500/0.618) -> blank click restores
            leg_pt = find_visible_zigzag_leg_midpoint(page)
            metrics["zigzag_leg_point"] = leg_pt
            if not leg_pt:
                failures.append("[Check 3] Could not find a visible zigzag_leg midpoint")
            else:
                vp_before = inspect_vp_and_leg_fib(page)
                page.mouse.move(leg_pt["pageX"], leg_pt["pageY"])
                page.wait_for_timeout(300)
                if page.locator("#levelPopover").is_visible():
                    failures.append("[Check 3] #levelPopover must stay hidden on zigzag_leg hover")
                screenshots.append({
                    "file": take_shot(page, "v4_04a_588000_hover_zigzag.png"),
                    "desc": "鼠标悬停摆动连线高亮（无文字）",
                })

                page.mouse.click(leg_pt["pageX"], leg_pt["pageY"])
                page.wait_for_timeout(400)
                vp_after = inspect_vp_and_leg_fib(page)
                metrics["vp_before"] = vp_before
                metrics["vp_after"] = vp_after

                fib_labels = [f["label"] for f in vp_after["legFibs"]]
                for ratio in ("0.382", "0.500", "0.618"):
                    if not any(ratio in lbl for lbl in fib_labels):
                        failures.append(f"[Check 3] Missing leg Fib {ratio} after clicking zigzag_leg: {fib_labels}")
                if len(vp_after["vpInfo"]) == 0:
                    failures.append("[Check 3] VP info missing after clicking zigzag_leg")
                screenshots.append({
                    "file": take_shot(page, "v4_04b_588000_click_zigzag_vp_fib.png"),
                    "desc": "点击摆动连线弹出波段144分箱VP与黄金分割",
                })

                # Click blank area to restore
                blank = find_blank_point(page)
                page.mouse.click(blank["pageX"], blank["pageY"])
                page.wait_for_timeout(350)
                vp_restored = inspect_vp_and_leg_fib(page)
                if len(vp_restored["legFibs"]) != 0:
                    failures.append(f"[Check 3] Leg Fibs did not clear on blank click: {vp_restored['legFibs']}")

            # Check 4: Cursor on historical candlestick -> 1-line OHLC + dist% HUD; leave -> hidden
            chart_box = page.locator("#chartContainer").bounding_box()
            assert chart_box is not None
            hist_x = chart_box["x"] + chart_box["width"] * 0.45
            hist_y = chart_box["y"] + chart_box["height"] * 0.42
            page.mouse.move(hist_x, hist_y)
            page.wait_for_timeout(300)
            hud = page.locator("#ohlcHud")
            if not hud.is_visible():
                failures.append("[Check 4] #ohlcHud did not appear when hovering historical bar")
            else:
                hud_text = hud.inner_text().strip()
                metrics["ohlc_hud_text"] = hud_text
                for token in ("开", "高", "低", "收", "距今"):
                    if token not in hud_text:
                        failures.append(f"[Check 4] #ohlcHud missing '{token}': {hud_text}")
                if "\n" in hud_text:
                    failures.append(f"[Check 4] #ohlcHud should be 1 line, got: {hud_text!r}")
            screenshots.append({
                "file": take_shot(page, "v4_05_588000_ohlc_hud.png"),
                "desc": "光标悬停历史K线显示单行OHLC与距今涨幅",
            })

            # Move mouse outside chartContainer -> #ohlcHud hidden
            page.mouse.move(20, 20)
            page.wait_for_timeout(250)
            if hud.is_visible():
                failures.append("[Check 4] #ohlcHud did not hide after mouse left chart")

            # Check 5b & 7b: Symbol with W底 + zones + climax (159151)
            select_symbol_in_ui(page, "159151")
            zz_align_159151 = verify_zigzag_pixel_alignment(page)
            metrics["zigzag_align_159151"] = zz_align_159151
            if not zz_align_159151.get("ok"):
                failures.append(f"[Check 1] 159151 ZigZag alignment failed: {zz_align_159151}")

            czp_159151 = inspect_climax_zones_patterns(page)
            metrics["czp_159151"] = czp_159151
            if any("顶底" in lbl for lbl in czp_159151["uniqueLabels"]):
                failures.append(f"[Check 5] Found forbidden '顶底' on 159151: {czp_159151['uniqueLabels']}")
            if not any("W底底线" in lbl for lbl in czp_159151["patternLabels"]):
                failures.append(f"[Check 5] Expected 'W底底线' on 159151, got {czp_159151['patternLabels']}")
            for z in czp_159151["zones"]:
                if z["widthRatio"] > 0.48 or z["heightRatio"] > 0.35:
                    failures.append(f"[Check 7] Zone too large on 159151: {z}")
            screenshots.append({
                "file": take_shot(page, "v4_06_159151_1d_w_bottom_zones.png"),
                "desc": "159151 1d (W底底线/颈线/1倍目标 + 中枢紫色框 + 爆量K线)",
            })

            # Check 1w & 1h switching on 588000
            select_symbol_in_ui(page, "588000")
            switch_timeframe(page, "1w")
            screenshots.append({
                "file": take_shot(page, "v4_07a_588000_1w.png"),
                "desc": "588000 周线 1w",
            })
            switch_timeframe(page, "1h")
            screenshots.append({
                "file": take_shot(page, "v4_07b_588000_1h.png"),
                "desc": "588000 小时线 1h",
            })

            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    if console_errors:
        failures.append(f"[Check 10] console_errors={len(console_errors)}: {console_errors}")
    if page_errors:
        failures.append(f"[Check 10] page_errors={len(page_errors)}: {page_errors}")
    if request_failures:
        failures.append(f"[Check 10] request_failures={len(request_failures)}: {request_failures}")
    if http_errors:
        failures.append(f"[Check 10] http_errors={len(http_errors)}: {http_errors}")

    return {
        "passed": len(failures) == 0,
        "console_errors": len(console_errors),
        "page_errors": len(page_errors),
        "request_failures": len(request_failures),
        "http_errors": len(http_errors),
        "metrics": metrics,
        "failures": failures,
        "screenshots": screenshots,
    }


if __name__ == "__main__":
    report = run_audit()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] else 1)
