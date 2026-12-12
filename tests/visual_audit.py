"""Visual clarity & 1H ZigZag pixel-alignment audit (v7) on temporary port 18766."""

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
    r"C:\Users\Lenovo\.gemini\antigravity\brain\2be4550c-20cc-4a2b-9eb4-a0d11b1782f0\scratch"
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
                  if (typeof s.setData === 'function') {
                    const origSetData = s.setData.bind(s);
                    s.setData = function(bars) {
                      window.__auditBars = Array.isArray(bars) ? bars : [];
                      return origSetData(bars);
                    };
                  }
                  if (typeof s.attachPrimitive === 'function') {
                    const origAttach = s.attachPrimitive.bind(s);
                    s.attachPrimitive = function(prim) {
                      if (prim && '_zigzags' in prim) {
                        window.__auditTpPrim = prim;
                      }
                      return origAttach(prim);
                    };
                  }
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


def switch_board(page: Page, board: str) -> None:
    tab = page.locator(f'#boardTabs .board-tab[data-board="{board}"]')
    tab.wait_for(state="visible", timeout=5000)
    tab.click()
    page.wait_for_function(
        f"document.querySelector('#boardTabs .board-tab.active')?.dataset.board === '{board}'",
        timeout=5000,
    )
    page.locator("#chartLoading").wait_for(state="hidden", timeout=8000)
    page.wait_for_timeout(450)


def select_symbol_in_ui(page: Page, symbol: str) -> float:
    search = page.locator("#searchInput")
    search.fill("")
    search.fill(symbol)
    item = page.locator(f'.etf-item[data-symbol="{symbol}"]').first
    item.wait_for(state="visible", timeout=5000)
    t0 = time.perf_counter()
    item.click()
    page.wait_for_function(
        f"document.querySelector('.etf-item.active')?.dataset.symbol === '{symbol}'",
        timeout=5000,
    )
    page.locator("#chartLoading").wait_for(state="hidden", timeout=8000)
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


def verify_1h_zigzag_alignment(page: Page) -> dict[str, Any]:
    """Check 1h/1d/1w ZigZag visible vertices in 1h view against real 1h candle x & high/low."""
    return page.evaluate(
        """() => {
            const chart = window.__auditChart;
            const tpPrim = window.__auditTpPrim;
            const container = document.getElementById('chartContainer');
            if (!chart || !tpPrim || !tpPrim._renderData || !container) {
                return {
                    ok: false,
                    reason: 'missing chart, __auditTpPrim, _renderData, or chartContainer',
                    hasChart: Boolean(chart),
                    hasTpPrim: Boolean(tpPrim),
                    hasRenderData: Boolean(tpPrim && tpPrim._renderData),
                };
            }
            const tsApi = chart.timeScale();
            const chartWidth = container.getBoundingClientRect().width;
            const bars = Array.isArray(tpPrim._bars) && tpPrim._bars.length > 0
                ? tpPrim._bars
                : (window.__auditBars || []);
            const zigzags = tpPrim._renderData.zigzags || [];

            const candleCoords = [];
            for (const b of bars) {
                const cx = tsApi.timeToCoordinate(b.time);
                if (cx !== null && cx !== undefined && Number.isFinite(cx)) {
                    candleCoords.push({
                        time: b.time,
                        x: cx,
                        high: Number(b.high),
                        low: Number(b.low),
                    });
                }
            }

            const firstBarTs = (bars.length > 0 && typeof bars[0].time === 'number') ? bars[0].time : null;

            let maxDx = 0;
            let maxPriceErrPct = 0;
            let vertexCount = 0;
            let preRangeAnchors = 0;
            const tfsPresent = [];
            const byTf = {};
            const badVertices = [];

            for (const zz of zigzags) {
                const tf = zz.tf || 'unknown';
                if (!tfsPresent.includes(tf)) tfsPresent.push(tf);
                const tfStats = { visibleVertices: 0, preRangeAnchors: 0, maxDx: 0, maxPriceErrPct: 0 };
                for (const pt of (zz.pts || [])) {
                    if (pt.x === null || pt.x === undefined || !Number.isFinite(pt.x)) continue;
                    if (pt.x < 0 || pt.x > chartWidth) continue;
                    if (firstBarTs !== null && pt.ts !== null && pt.ts !== undefined && pt.ts < firstBarTs) {
                        preRangeAnchors += 1;
                        tfStats.preRangeAnchors += 1;
                        continue;
                    }

                    let bestCandle = null;
                    let minDx = Infinity;
                    for (const c of candleCoords) {
                        const dx = Math.abs(pt.x - c.x);
                        if (dx < minDx) {
                            minDx = dx;
                            bestCandle = c;
                        }
                    }

                    vertexCount += 1;
                    tfStats.visibleVertices += 1;

                    if (!bestCandle) {
                        badVertices.push({ tf, pt, reason: 'no candleCoords' });
                        continue;
                    }

                    const refPrice = pt.type === 'high' ? bestCandle.high : bestCandle.low;
                    const denom = Math.abs(pt.price) > 0 ? Math.abs(pt.price) : 1;
                    const priceErrPct = (Math.abs(refPrice - pt.price) / denom) * 100;

                    if (minDx > maxDx) maxDx = minDx;
                    if (priceErrPct > maxPriceErrPct) maxPriceErrPct = priceErrPct;
                    if (minDx > tfStats.maxDx) tfStats.maxDx = minDx;
                    if (priceErrPct > tfStats.maxPriceErrPct) tfStats.maxPriceErrPct = priceErrPct;

                    if (minDx > 0.5 || priceErrPct > 0.5) {
                        badVertices.push({
                            tf,
                            type: pt.type,
                            ptX: pt.x,
                            ptPrice: pt.price,
                            ptTime: pt.time,
                            candleX: bestCandle.x,
                            candleTime: bestCandle.time,
                            candleHigh: bestCandle.high,
                            candleLow: bestCandle.low,
                            dx: minDx,
                            priceErrPct,
                        });
                    }
                }
                byTf[tf] = tfStats;
            }

            return {
                ok: vertexCount > 0 && candleCoords.length > 0 && badVertices.length === 0,
                chartWidth,
                barsCount: bars.length,
                candleCoordsCount: candleCoords.length,
                tfsPresent,
                vertexCount,
                preRangeAnchors,
                max_dx: Number(maxDx.toFixed(6)),
                max_price_err_pct: Number(maxPriceErrPct.toFixed(6)),
                by_tf: byTf,
                bad_vertices: badVertices.slice(0, 10),
            };
        }"""
    )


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

            targets = [
                {"board": "etf", "symbol": "159851", "shot": "audit_v7_1h_159851.png", "desc": "ETF 159851 1H 视图"},
                {"board": "etf", "symbol": "588000", "shot": None, "desc": "ETF 588000 1H 视图"},
                {"board": "sector", "symbol": "sec_sz399438", "shot": None, "desc": "行业板块 sec_sz399438 1H 视图"},
                {"board": "index", "symbol": "idx_usGSPC", "shot": "audit_v7_1h_usGSPC.png", "desc": "主要指数 idx_usGSPC 1H 视图"},
            ]

            current_board = "etf"
            per_symbol: dict[str, Any] = {}

            for tgt in targets:
                board = tgt["board"]
                sym = tgt["symbol"]
                if board != current_board:
                    switch_board(page, board)
                    current_board = board
                select_symbol_in_ui(page, sym)
                switch_timeframe(page, "1h")
                page.wait_for_timeout(300)

                res = verify_1h_zigzag_alignment(page)
                per_symbol[sym] = res
                if not res.get("ok"):
                    failures.append(f"[1H ZigZag Align] {sym} failed: {res}")

                if tgt["shot"]:
                    screenshots.append({
                        "file": take_shot(page, tgt["shot"]),
                        "desc": tgt["desc"],
                    })

            metrics["per_symbol_1h"] = per_symbol

            # Check 1d / 1w switching and keyboard shortcuts without errors
            switch_board(page, "etf")
            select_symbol_in_ui(page, "588000")
            switch_timeframe(page, "1d")
            switch_timeframe(page, "1w")

            # Keyboard shortcuts: ArrowLeft/ArrowRight (timeframe), Ctrl+ArrowLeft/ArrowRight (board)
            page.keyboard.press("ArrowLeft")
            page.wait_for_timeout(350)
            page.keyboard.press("ArrowRight")
            page.wait_for_timeout(350)
            page.keyboard.press("Control+ArrowRight")
            page.wait_for_timeout(450)
            page.keyboard.press("Control+ArrowLeft")
            page.wait_for_timeout(450)

            metrics["keyboard_check"] = {
                "active_board": page.locator("#boardTabs .board-tab.active").get_attribute("data-board"),
                "active_tf": page.locator("#tfSwitcher .tf-btn.active").get_attribute("data-tf"),
            }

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
