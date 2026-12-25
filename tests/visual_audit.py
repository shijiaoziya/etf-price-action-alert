"""Independent visual & interaction audit (v9) — static server on web/, Playwright Chromium 1600x1000.

2026-12-12 v9 (claude-visual-auditor, board #184): rewritten to audit against the pure static
deployment (python -m http.server on web/), covering:
  - 月|周|日|1H switching + ArrowLeft/ArrowRight cycling
  - single-step "大周期" overlay (1h->1d, 1d->1w, 1w->1M, 1M disabled)
  - 4-key sort (关键度/涨幅/动量/反转) + asc/desc flip monotonicity
  - bundle preload: 10 ETF switches avg < 50 ms with 0 symbols/*.json requests;
    page.reload() hits IndexedDB with 0 bundle_etf.json / 0 cached symbols/*.json requests
  - extra-pool ETF search (empty search = 120 in-pool only; in_pool strictly before 库外)
  - 1d full-history lazy load (history_1d/<id>.json, seamless bar growth)
  - 1H ZigZag vertex pixel alignment max_dx <= 0.5 px
  - pattern line hover -> focusedPatternIds non-empty
  - console/page/http/request-failure error counts == 0
  - 5 structure screenshots for manual (read_file) visual review
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
DATA_DIR = WEB_DIR / "data"
SCREENSHOT_DIR = Path(
    r"C:\Users\Lenovo\.gemini\antigravity\brain\2be4550c-20cc-4a2b-9eb4-a0d11b1782f0\scratch"
)
DOCS_SCREENSHOT_DIR = ROOT_DIR / "docs" / "screenshots"
HOST = "127.0.0.1"
PORT = 18767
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
                      window.__auditSetDataCount = (window.__auditSetDataCount || 0) + 1;
                      return origSetData(bars);
                    };
                  }
                  if (typeof s.attachPrimitive === 'function') {
                    const origAttach = s.attachPrimitive.bind(s);
                    s.attachPrimitive = function(prim) {
                      if (prim && '_zigzags' in prim) {
                        window.__auditTpPrim = prim;
                      }
                      if (prim && '_binsRaw' in prim) {
                        window.__auditVpPrim = prim;
                      }
                      if (prim && '_candlePatterns' in prim) {
                        window.__auditClimaxPrim = prim;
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

JS_TWO_RAF = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))"

JS_IDB_STATE = """
() => new Promise((res) => {
  try {
    const rq = indexedDB.open('pa_alert_cache_v1');
    rq.onsuccess = () => {
      const db = rq.result;
      try {
        const tx = db.transaction(['symbols', 'meta'], 'readonly');
        const c = tx.objectStore('symbols').count();
        const k = tx.objectStore('meta').getAllKeys();
        tx.oncomplete = () => { res({ symbols: c.result, metaKeys: k.result }); db.close(); };
        tx.onerror = () => { res({ err: 'tx' }); db.close(); };
      } catch (e) { res({ err: String(e) }); db.close(); }
    };
    rq.onerror = () => res({ err: 'open' });
  } catch (e) { res({ err: String(e) }); }
})
"""

JS_IDB_META_VALUES = """
() => new Promise((res) => {
  try {
    const rq = indexedDB.open('pa_alert_cache_v1');
    rq.onsuccess = () => {
      const db = rq.result;
      try {
        const tx = db.transaction(['meta'], 'readonly');
        const store = tx.objectStore('meta');
        const rEtf = store.get('board_loaded_etf');
        const rSec = store.get('board_loaded_sector');
        const rIdx = store.get('board_loaded_index');
        tx.oncomplete = () => {
          res({
            board_loaded_etf: rEtf.result,
            board_loaded_sector: rSec.result,
            board_loaded_index: rIdx.result,
          });
          db.close();
        };
        tx.onerror = () => { res({ err: 'tx' }); db.close(); };
      } catch (e) { res({ err: String(e) }); db.close(); }
    };
    rq.onerror = () => res({ err: 'open' });
  } catch (e) { res({ err: String(e) }); }
})
"""

# ---------------------------------------------------------------------------------------------
# Offline reference data (cross-source: DOM order is checked against the JSON on disk)
# ---------------------------------------------------------------------------------------------


def load_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def sort_value(item: dict[str, Any], key: str, score_tfs: tuple[str, ...] = ("1w", "1d")) -> float | None:
    """Mirror of app.js getSortScore (cross-checked against report JSON, not the DOM)."""
    if key == "score":
        scores = item.get("scores")
        if isinstance(scores, dict):
            s = 0.0
            for tf in score_tfs:
                raw = scores.get(tf)
                if raw is None or raw == "":
                    continue
                try:
                    s += float(raw)
                except Exception:  # noqa: BLE001
                    pass
            return float(Decimal.from_float(s).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        v = item.get("total_score")
    elif key == "change_pct":
        v = item.get("change_pct")
    elif key == "momentum":
        v = item.get("momentum_score", item.get("momentum", (item.get("factors") or {}).get("momentum_score")))
    else:
        v = item.get("reversal_score", item.get("reversal", (item.get("factors") or {}).get("reversal_score")))
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def hay(item: dict[str, Any]) -> str:
    return (
        f"{item.get('symbol') or ''} {item.get('code') or ''} {item.get('id') or ''} "
        f"{item.get('name') or ''} {item.get('sub_category') or ''}"
    ).lower()


def pick_search_keyword(pool: list[dict], extras: list[dict]) -> tuple[str, list[str], list[str]]:
    """Pick a keyword hitting >=1 in-pool and >=1 extra ETF (prefer >=2 in-pool hits)."""
    tokens: list[str] = []
    for ex in extras:
        sub = str(ex.get("sub_category") or "")
        if sub:
            tokens.append(sub)
        name = str(ex.get("name") or "").replace("ETF", "")
        for i in range(len(name) - 1):
            tokens.append(name[i : i + 2])
    best: tuple[int, str, list[str], list[str]] | None = None
    for tok in dict.fromkeys(tokens):
        t = tok.lower().strip()
        if len(t) < 2 or t.isdigit():
            continue
        pin = [str(it["id"]) for it in pool if t in hay(it)]
        pex = [str(it["id"]) for it in extras if t in hay(it)]
        if pin and pex:
            score = (0 if len(pin) >= 2 else 10) + len(pin) + len(pex)
            if best is None or score < best[0]:
                best = (score, tok, pin, pex)
    if best is None:
        raise RuntimeError("no keyword hits both in-pool and extra ETFs")
    return best[1], best[2], best[3]


def check_pattern_line_starts() -> dict[str, Any]:
    """tb line must start at the first top/bottom (points[1] if a P0 origin exists), mm at neckline start."""
    checked, bad = 0, []
    for sub in ("symbols", "symbols_extra"):
        for f in sorted((DATA_DIR / sub).glob("*.json")):
            j = load_json(f)
            for tf, td in (j.get("timeframes") or {}).items():
                pats = {p.get("id"): p for p in td.get("patterns") or []}
                for lv in td.get("key_levels") or []:
                    pat = pats.get(lv.get("pattern_id"))
                    if not pat:
                        continue
                    if lv.get("type") == "pattern_top_bottom":
                        pts = pat.get("points") or []
                        exp = (pts[1] if "origin_price" in pat and len(pts) > 1 else pts[0])["ts"] if pts else None
                    elif lv.get("type") == "pattern_measured_move":
                        nk = pat.get("neckline_points") or []
                        exp = nk[0]["ts"] if nk else None
                    else:
                        continue
                    checked += 1
                    if lv.get("start_ts") != exp:
                        bad.append(f"{sub}/{f.stem} {tf} {lv.get('id')} start={lv.get('start_ts')} expected={exp}")
    return {"checked": checked, "bad_count": len(bad), "bad": bad}


# ---------------------------------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------------------------------


def wait_for_server(url: str, timeout_sec: float = 20.0) -> None:
    deadline = time.time() + timeout_sec
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with opener.open(f"{url}/index.html", timeout=2.0) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.3)
    raise RuntimeError(f"static server not ready: {last}")


def two_raf(page: Page) -> None:
    page.evaluate(JS_TWO_RAF)


def active_tf(page: Page) -> str | None:
    return page.locator("#tfSwitcher .tf-btn.active").get_attribute("data-tf")


def switch_board(page: Page, board: str) -> None:
    if page.locator("#boardTabs .board-tab.active").get_attribute("data-board") == board:
        return
    page.locator(f'#boardTabs .board-tab[data-board="{board}"]').click()
    page.wait_for_function(
        f"document.querySelector('#boardTabs .board-tab.active')?.dataset.board === '{board}'", timeout=5000
    )
    page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
    page.wait_for_timeout(400)


def clear_search(page: Page) -> None:
    s = page.locator("#searchInput")
    s.fill("")
    page.wait_for_timeout(120)


def select_symbol(page: Page, symbol: str, use_search: bool = True) -> None:
    if use_search:
        page.locator("#searchInput").fill(symbol)
    item = page.locator(f'.etf-item[data-symbol="{symbol}"]').first
    item.wait_for(state="visible", timeout=8000)
    item.click()
    page.wait_for_function(
        f"document.querySelector('.etf-item.active')?.dataset.symbol === '{symbol}'", timeout=8000
    )
    page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
    page.wait_for_timeout(450)
    if use_search:
        clear_search(page)
    page.evaluate("() => document.activeElement && document.activeElement.blur()")


def switch_timeframe(page: Page, tf: str) -> None:
    page.locator(f'#tfSwitcher .tf-btn[data-tf="{tf}"]').click()
    page.wait_for_function(
        f"document.querySelector('#tfSwitcher .tf-btn.active')?.dataset.tf === '{tf}'", timeout=5000
    )
    page.wait_for_timeout(450)


def set_viewport(page: Page, bars: str) -> None:
    # 视口范围按钮位于「图层 ▾」下拉菜单内：先展开，点击后 Esc 收起
    if page.locator("#layersMenu").get_attribute("class").find("hidden") >= 0:
        page.locator("#layersBtn").click()
        page.wait_for_timeout(150)
    page.locator(f'#viewportSwitcher .seg-btn[data-bars="{bars}"]').click()
    page.wait_for_timeout(400)
    page.keyboard.press("Escape")
    page.wait_for_timeout(150)


def park_mouse(page: Page) -> None:
    page.mouse.move(5, 995)
    page.wait_for_timeout(150)


def take_shot(page: Page, filename: str) -> str:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    out = SCREENSHOT_DIR / filename
    page.screenshot(path=str(out), full_page=False)
    return str(out)


def take_docs_shot(page: Page, filename: str) -> str:
    DOCS_SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    out = DOCS_SCREENSHOT_DIR / filename
    page.screenshot(path=str(out), full_page=False)
    return str(out)


def overlay_state(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
            const btn = document.getElementById('higherTfBtn');
            const chips = Array.from(document.querySelectorAll('#tfOverlayBar .layer-chip'))
                .filter(c => c.classList.contains('active')).map(c => c.dataset.overlay).sort();
            const prim = window.__auditTpPrim;
            const zz = prim ? Array.from(new Set((prim._zigzags || []).map(z => z.tf))).sort() : null;
            const pats = prim ? Array.from(new Set((prim._patterns || []).map(p => p.timeframe))).sort() : null;
            const lvs = prim ? Array.from(new Set((prim._keyLevels || []).map(l => l.timeframe).filter(Boolean))).sort() : null;
            return {
                tf: document.querySelector('#tfSwitcher .tf-btn.active')?.dataset.tf,
                btnDisabled: btn ? btn.disabled : null,
                btnActive: btn ? btn.classList.contains('active-higher') : null,
                activeChips: chips,
                zigzagTfs: zz,
                patternTfs: pats,
                levelTfs: lvs,
            };
        }"""
    )


def list_dom_items(page: Page) -> list[dict[str, Any]]:
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('#etfList .etf-item')).map(el => ({
            id: el.dataset.symbol,
            extra: Boolean(el.querySelector('.extra-badge')),
        }))"""
    )


def verify_1h_zigzag_alignment(page: Page) -> dict[str, Any]:
    """1h view: every visible ZigZag vertex must sit on a real 1h candle x (<=0.5px) and its high/low."""
    return page.evaluate(
        """() => {
            const chart = window.__auditChart;
            const tpPrim = window.__auditTpPrim;
            const container = document.getElementById('chartContainer');
            if (!chart || !tpPrim || !tpPrim._renderData || !container) {
                return { ok: false, reason: 'missing chart/__auditTpPrim/_renderData' };
            }
            const tsApi = chart.timeScale();
            const chartWidth = container.getBoundingClientRect().width;
            const bars = Array.isArray(tpPrim._bars) && tpPrim._bars.length > 0 ? tpPrim._bars : (window.__auditBars || []);
            const zigzags = tpPrim._renderData.zigzags || [];
            const candleCoords = [];
            for (const b of bars) {
                const cx = tsApi.timeToCoordinate(b.time);
                if (cx !== null && cx !== undefined && Number.isFinite(cx)) {
                    candleCoords.push({ time: b.time, x: cx, high: Number(b.high), low: Number(b.low) });
                }
            }
            const firstBarTs = (bars.length > 0 && typeof bars[0].time === 'number') ? bars[0].time : null;
            let maxDx = 0, maxPriceErrPct = 0, vertexCount = 0, preRangeAnchors = 0;
            const byTf = {};
            const badVertices = [];
            for (const zz of zigzags) {
                const tf = zz.tf || 'unknown';
                const st = byTf[tf] || (byTf[tf] = { visibleVertices: 0, maxDx: 0, maxPriceErrPct: 0 });
                for (const pt of (zz.pts || [])) {
                    if (pt.x === null || pt.x === undefined || !Number.isFinite(pt.x)) continue;
                    if (pt.x < 0 || pt.x > chartWidth) continue;
                    if (firstBarTs !== null && pt.ts !== null && pt.ts !== undefined && pt.ts < firstBarTs) {
                        preRangeAnchors += 1; continue;
                    }
                    let best = null, minDx = Infinity;
                    for (const c of candleCoords) {
                        const dx = Math.abs(pt.x - c.x);
                        if (dx < minDx) { minDx = dx; best = c; }
                    }
                    vertexCount += 1; st.visibleVertices += 1;
                    if (!best) { badVertices.push({ tf, reason: 'no candle' }); continue; }
                    const ref = pt.type === 'high' ? best.high : best.low;
                    const denom = Math.abs(pt.price) > 0 ? Math.abs(pt.price) : 1;
                    const errPct = Math.abs(ref - pt.price) / denom * 100;
                    maxDx = Math.max(maxDx, minDx); maxPriceErrPct = Math.max(maxPriceErrPct, errPct);
                    st.maxDx = Math.max(st.maxDx, minDx); st.maxPriceErrPct = Math.max(st.maxPriceErrPct, errPct);
                    if (minDx > 0.5 || errPct > 0.5) {
                        badVertices.push({ tf, type: pt.type, ptX: pt.x, ptPrice: pt.price, candleTime: best.time,
                                           candleHigh: best.high, candleLow: best.low, dx: minDx, errPct });
                    }
                }
            }
            return {
                ok: vertexCount > 0 && candleCoords.length > 0 && badVertices.length === 0,
                barsCount: bars.length, vertexCount, preRangeAnchors,
                max_dx: Number(maxDx.toFixed(6)), max_price_err_pct: Number(maxPriceErrPct.toFixed(6)),
                by_tf: byTf, bad_vertices: badVertices.slice(0, 8),
            };
        }"""
    )


JS_PATTERN_HIT_CANDIDATES = """
() => {
    const el = document.getElementById('chartContainer');
    const reg = window.PAHitRegistry;
    if (!el || !reg || !reg._sources) return [];
    const rect = el.getBoundingClientRect();
    const W = rect.width - 90, H = rect.height - 40;
    const entries = [];
    for (const [src, list] of reg._sources.entries()) for (const e of (list || [])) entries.push([src, e]);
    const catOf = (lv) => {
        const id = String(lv.id || '');
        const m = /_pat_(tb|neck|mm|origin|upper|lower)_\\d+$/.exec(id);
        if (m) return m[1];
        if (/_pattern_\\d+$/.test(id) || lv.pattern_id) return 'body';
        const t = String(lv.type || '');
        if (t.startsWith('pattern_')) return t.replace('pattern_', '');
        return null;
    };
    const pointsOf = (e) => {
        const out = [];
        if (e.kind === 'segment') {
            for (const f of [0.5, 0.35, 0.65, 0.2, 0.8]) out.push([e.x1 + (e.x2 - e.x1) * f, e.y1 + (e.y2 - e.y1) * f]);
        } else if (e.kind === 'hline') {
            const x1 = Math.max(e.x1 || 0, 60), x2 = Math.min(e.x2 || W, W);
            for (const f of [0.5, 0.3, 0.7, 0.15, 0.85]) out.push([x1 + (x2 - x1) * f, e.y]);
        } else if (e.kind === 'polyline' && Array.isArray(e.pts)) {
            for (let i = 0; i < e.pts.length - 1; i++) {
                const a = e.pts[i], b = e.pts[i + 1];
                out.push([(a.x + b.x) / 2, (a.y + b.y) / 2]);
            }
        }
        return out;
    };
    const byCat = {};
    for (const [src, e] of entries) {
        if (!e || !e.level) continue;
        const cat = catOf(e.level);
        if (!cat || byCat[cat]) continue;
        for (const [x, y] of pointsOf(e)) {
            if (!(x > 60 && x < W && y > 30 && y < H)) continue;
            const hits = reg.hitTest(x, y, 8) || [];
            if (hits.some(h => h.level && h.level.id === e.level.id)) {
                byCat[cat] = { cat, src, id: e.level.id, pattern_id: e.level.pattern_id || null,
                               pageX: rect.left + x, pageY: rect.top + y };
                break;
            }
        }
    }
    return Object.values(byCat);
}
"""

JS_FOCUSED_PATTERN_IDS = """
() => {
    // Replicates trendline_pattern.js updateAllViews() focusedPatternIds derivation on live primitive state.
    const prim = window.__auditTpPrim;
    if (!prim) return { err: 'no prim' };
    const focusedIds = prim._opts && prim._opts.focusedIds;
    const out = new Set();
    const extract = (id, explicit) => {
        if (explicit) return explicit;
        const m = /^(.+)_pat_(?:tb|neck|mm|origin|upper|lower)_(\\d+)$/.exec(String(id || ''));
        return m ? `${m[1]}_pattern_${m[2]}` : null;
    };
    if (focusedIds && focusedIds.size > 0) {
        const patIds = new Set((prim._patterns || []).map(p => p && p.id).filter(Boolean));
        const lvById = new Map();
        for (const lv of (prim._keyLevels || [])) if (lv && lv.id) lvById.set(lv.id, lv);
        for (const fid of focusedIds) {
            if (patIds.has(fid)) out.add(fid);
            const lv = lvById.get(fid);
            const k = extract(fid, lv && lv.pattern_id);
            if (k) out.add(k);
        }
    }
    const rd = prim._renderData || {};
    const focusedRendered = [...(rd.patterns || []), ...(rd.geoPatterns || []), ...(rd.roundingPatterns || []), ...(rd.hLines || [])]
        .filter(p => p && p.isFocused).length;
    return { focusedIds: focusedIds ? Array.from(focusedIds) : [], focusedPatternIds: Array.from(out), focusedRendered };
}
"""


def verify_volume_profile(page: Page) -> dict[str, Any]:
    """Verify shared_vp tuple3 unpacked into _binsRaw and rendered to canvas + hit registry."""
    return page.evaluate(
        """() => {
            const vp = window.__auditVpPrim;
            if (!vp) return { ok: false, reason: 'missing __auditVpPrim' };
            const raw = Array.isArray(vp._binsRaw) ? vp._binsRaw : [];
            const rd = vp._renderData || {};
            const rendered = Array.isArray(rd.bins) ? rd.bins : [];
            const reg = window.PAHitRegistry;
            const hitEntries = reg && reg._sources ? (reg._sources.get('vp') || []).length : 0;
            const validRaw = raw.every(b => Number.isFinite(b.pLow) && Number.isFinite(b.pHigh) && Number.isFinite(b.ratio));
            return {
                ok: raw.length > 0 && validRaw && rendered.length > 0 && hitEntries > 0,
                raw_bins: raw.length,
                rendered_bins: rendered.length,
                hit_entries: hitEntries,
                valid_raw: validRaw,
            };
        }"""
    )


def measure_board_switches(
    page: Page,
    board: str,
    by_id: dict[str, dict],
    count: int,
    max_avg_ms: float,
    net: list[str],
) -> dict[str, Any]:
    """Switch to `board` (1d), click `count` cached symbols, measure render latency & 0 symbols/*.json requests."""
    switch_board(page, board)
    switch_timeframe(page, "1d")
    cur = page.locator(".etf-item.active").get_attribute("data-symbol")
    dom_ids = [d["id"] for d in list_dom_items(page)]
    picks = [i for i in dom_ids if i != cur][:count]
    mark = len(net)
    timings = []
    for sym in picks:
        code = str(by_id[sym].get("code") or sym)
        r = page.evaluate(
            """async ([sym, code]) => {
                const el = document.querySelector(`.etf-item[data-symbol="${sym}"]`);
                el.scrollIntoView({ block: 'nearest' });
                await new Promise(r => requestAnimationFrame(() => r()));
                const n0 = window.__auditSetDataCount || 0;
                const t0 = performance.now();
                el.click();
                let ok = false;
                for (let i = 0; i < 200; i++) {
                    await new Promise(r => requestAnimationFrame(() => r()));
                    if (document.getElementById('hdrCode').textContent === code && (window.__auditSetDataCount || 0) > n0) { ok = true; break; }
                }
                return { ms: performance.now() - t0, ok, bars: (window.__auditBars || []).length };
            }""",
            [sym, code],
        )
        timings.append({"symbol": sym, **r})
        page.wait_for_timeout(120)
    rx = re.compile(r"/data/symbols/[^/]+\.json")
    sym_reqs = [u for u in net[mark:] if rx.search(u)]
    avg_ms = sum(t["ms"] for t in timings) / max(1, len(timings))
    return {
        "board": board,
        "count": len(timings),
        "avg_ms": round(avg_ms, 2),
        "max_ms": round(max(t["ms"] for t in timings), 2) if timings else 0.0,
        "threshold_ms": max_avg_ms,
        "symbols_requests": len(sym_reqs),
        "all_rendered": all(t["ok"] for t in timings),
        "passed": len(timings) == count and avg_ms < max_avg_ms and not sym_reqs and all(t["ok"] for t in timings),
        "timings": [(t["symbol"], round(t["ms"], 1)) for t in timings],
    }


def hover_pattern_lines(page: Page) -> list[dict[str, Any]]:
    results = []
    park_mouse(page)
    two_raf(page)
    cands = page.evaluate(JS_PATTERN_HIT_CANDIDATES)
    for c in cands:
        page.mouse.move(c["pageX"], c["pageY"])
        page.wait_for_timeout(120)
        two_raf(page)
        page.wait_for_timeout(60)
        st = page.evaluate(JS_FOCUSED_PATTERN_IDS)
        results.append({**c, **st, "ok": bool(st.get("focusedPatternIds"))})
        park_mouse(page)
        two_raf(page)
    return results


# ---------------------------------------------------------------------------------------------
# Main audit
# ---------------------------------------------------------------------------------------------


def run_audit() -> dict[str, Any]:
    report = load_json(DATA_DIR / "latest_report.json")
    pool_index: list[dict] = report["boards"]["index"]
    pool_sector: list[dict] = report["boards"]["sector"]
    pool_etf: list[dict] = report["boards"]["etf"]
    index_by_id = {str(it["id"]): it for it in pool_index}
    sector_by_id = {str(it["id"]): it for it in pool_sector}
    pool_by_id = {str(it["id"]): it for it in pool_etf}
    total_unique_pool = len(set(index_by_id) | set(sector_by_id) | set(pool_by_id))
    extra_raw = load_json(DATA_DIR / "etf_extra_index.json")
    extras: list[dict] = extra_raw if isinstance(extra_raw, list) else extra_raw.get("items", [])
    extra_by_id = {str(it["id"]): it for it in extras}

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "--bind", HOST, "--directory", str(WEB_DIR)],
        cwd=str(ROOT_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )

    console_errors: list[str] = []
    page_errors: list[str] = []
    request_failures: list[str] = []
    http_errors: list[str] = []
    net: list[str] = []
    failures: list[str] = []
    metrics: dict[str, Any] = {}
    screenshots: list[dict[str, str]] = []

    def fail(tag: str, msg: Any) -> None:
        failures.append(f"[{tag}] {msg}")

    def net_since(idx: int, pattern: str) -> list[str]:
        rx = re.compile(pattern)
        return [u for u in net[idx:] if rx.search(u)]

    # ---------- 0. Data invariant: pattern lines "有始有终" (2026-12-12 #186/#190) ----------
    ls = check_pattern_line_starts()
    metrics["pattern_line_starts"] = {k: v for k, v in ls.items() if k != "bad"}
    if ls["bad"]:
        fail("LineStart", ls["bad"][:5])

    try:
        wait_for_server(BASE_URL)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            context = browser.new_context(viewport={"width": 1600, "height": 1000})
            page = context.new_page()
            page.add_init_script(AUDIT_INIT_SCRIPT)
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("requestfailed", lambda r: request_failures.append(f"{r.method} {r.url}: {r.failure}"))
            page.on("response", lambda r: http_errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
            page.on("request", lambda r: net.append(r.url))

            t_load0 = time.perf_counter()
            page.goto(BASE_URL + "/", wait_until="load", timeout=30000)
            page.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            metrics["first_paint_list_s"] = round(time.perf_counter() - t_load0, 3)

            # Cold-start notice check (fresh empty IndexedDB, before 5.5s auto-hide)
            notice_loc = page.locator("#coldStartNotice")
            notice_loc.wait_for(state="visible", timeout=5000)
            two_raf(page)
            cold_notice = page.evaluate(
                """() => {
                    const el = document.getElementById('coldStartNotice');
                    const txt = document.getElementById('coldStartNoticeText')?.textContent?.trim() || '';
                    if (!el) return { exists: false };
                    const r = el.getBoundingClientRect();
                    const cs = getComputedStyle(el);
                    return {
                        exists: true,
                        hiddenClass: el.classList.contains('hidden'),
                        fadingClass: el.classList.contains('is-fading'),
                        display: cs.display,
                        opacity: Number(cs.opacity),
                        top: Math.round(r.top * 10) / 10,
                        left: Math.round(r.left * 10) / 10,
                        width: Math.round(r.width * 10) / 10,
                        centerX: Math.round((r.left + r.width / 2) * 10) / 10,
                        viewportCenterX: Math.round((window.innerWidth / 2) * 10) / 10,
                        text: txt,
                    };
                }"""
            )
            cold_notice_shot = take_docs_shot(page, "audit_v16_cold_start_notice.png")
            page.locator("#coldStartNoticeClose").click()
            notice_loc.wait_for(state="hidden", timeout=3000)
            closed_after_click = notice_loc.is_hidden()
            cold_notice["screenshot"] = cold_notice_shot
            cold_notice["closed_after_click"] = closed_after_click
            metrics["cold_start_notice"] = cold_notice
            center_diff = abs((cold_notice.get("centerX") or 0) - (cold_notice.get("viewportCenterX") or 0))
            if (
                not cold_notice.get("exists")
                or cold_notice.get("hiddenClass")
                or cold_notice.get("display") == "none"
                or not (45 <= (cold_notice.get("top") or 0) <= 95)
                or center_diff > 10
                or "首次打开正在本地缓存" not in (cold_notice.get("text") or "")
                or not closed_after_click
            ):
                fail("ColdStartNotice", cold_notice)

            # Wait for all 3 boards (index, sector, etf) preload -> IndexedDB, extra index meta, and #cacheStatusPill hidden
            idb: dict[str, Any] = {}
            pill_hidden = False
            required_board_keys = {"board_loaded_index", "board_loaded_sector", "board_loaded_etf"}
            deadline = time.time() + 90
            while time.time() < deadline:
                idb = page.evaluate(JS_IDB_STATE)
                keys = set(idb.get("metaKeys") or [])
                pill_hidden = page.locator("#cacheStatusPill").is_hidden()
                if (
                    (idb.get("symbols") or 0) >= total_unique_pool
                    and required_board_keys.issubset(keys)
                    and "etf_extra_index" in keys
                    and pill_hidden
                ):
                    break
                page.wait_for_timeout(400)
            metrics["bundle_preload_s"] = round(time.perf_counter() - t_load0, 3)
            metrics["idb_after_preload"] = idb
            metrics["cache_pill_hidden_after_preload"] = pill_hidden
            metrics["total_unique_pool"] = total_unique_pool
            missing_keys = sorted(required_board_keys - set(idb.get("metaKeys") or []))
            if missing_keys or (idb.get("symbols") or 0) < total_unique_pool or not pill_hidden:
                fail(
                    "Cache",
                    f"3-board preload incomplete: missing={missing_keys}, symbols={idb.get('symbols')}/{total_unique_pool}, pill_hidden={pill_hidden}",
                )
            metrics["bundle_requests_first_load"] = {
                b: len(net_since(0, rf"/data/bundle_{b}\.json")) for b in ("index", "sector", "etf")
            }
            page.wait_for_timeout(1000)  # let in-memory warm finish

            # ---------- 1. Timeframe switching ----------
            first_sym = page.locator(".etf-item.active").get_attribute("data-symbol")
            sym_file = load_json(DATA_DIR / "symbols" / f"{first_sym}.json")
            tf_bars: dict[str, Any] = {}
            for tf in ["1M", "1w", "1d", "1h"]:
                switch_timeframe(page, tf)
                n = page.evaluate("() => (window.__auditBars || []).length")
                exp = len((sym_file["timeframes"].get(tf) or {}).get("bars") or [])
                tf_bars[tf] = {"rendered": n, "expected": exp}
                if active_tf(page) != tf or n <= 0 or n != exp:
                    fail("TF switch", f"{first_sym} {tf}: rendered={n} expected={exp} active={active_tf(page)}")
            metrics["tf_switch"] = {"symbol": first_sym, "bars": tf_bars}

            # ---------- 2. Keyboard ArrowLeft/ArrowRight cycling ----------
            switch_timeframe(page, "1d")
            page.evaluate("() => document.activeElement && document.activeElement.blur()")
            seq_right, seq_left = [], []
            for _ in range(4):
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(250)
                seq_right.append(active_tf(page))
            for _ in range(4):
                page.keyboard.press("ArrowLeft")
                page.wait_for_timeout(250)
                seq_left.append(active_tf(page))
            metrics["keyboard"] = {"right_from_1d": seq_right, "left_from_1d": seq_left}
            if seq_right != ["1h", "1M", "1w", "1d"] or seq_left != ["1w", "1M", "1h", "1d"]:
                fail("Keyboard", metrics["keyboard"])

            # ---------- 3. Single-step 大周期 ----------
            hi: dict[str, Any] = {}
            switch_timeframe(page, "1h")
            st0 = overlay_state(page)
            if st0["btnActive"]:
                page.locator("#higherTfBtn").click()
                two_raf(page)
            page.locator("#higherTfBtn").click()
            page.wait_for_timeout(200)
            two_raf(page)
            expect = {"1h": ["1d", "1h"], "1d": ["1d", "1w"], "1w": ["1M", "1w"], "1M": ["1M"]}
            for tf in ["1h", "1d", "1w", "1M"]:
                if tf != "1h":
                    switch_timeframe(page, tf)
                    two_raf(page)
                st = overlay_state(page)
                hi[tf] = st
                allowed = set(expect[tf])
                if st["activeChips"] != expect[tf]:
                    fail("HigherTF", f"{tf}: active overlay chips {st['activeChips']} != {expect[tf]}")
                if tf == "1M":
                    if not st["btnDisabled"]:
                        fail("HigherTF", "1M: 大周期 button not disabled")
                else:
                    if not st["btnActive"]:
                        fail("HigherTF", f"{tf}: 大周期 button not active")
                    if sorted(st["zigzagTfs"] or []) != expect[tf]:
                        fail("HigherTF", f"{tf}: zigzag tfs {st['zigzagTfs']} != {expect[tf]}")
                for k in ("patternTfs", "levelTfs"):
                    extra_tfs = set(st[k] or []) - allowed
                    if extra_tfs:
                        fail("HigherTF", f"{tf}: {k} contain non-allowed {sorted(extra_tfs)}")
            switch_timeframe(page, "1d")
            page.locator("#higherTfBtn").click()  # turn off
            two_raf(page)
            hi["off_1d"] = overlay_state(page)
            if hi["off_1d"]["btnActive"] or hi["off_1d"]["activeChips"] != ["1d"]:
                fail("HigherTF", f"turn-off failed: {hi['off_1d']}")
            metrics["higher_tf"] = hi

            # ---------- 4. Default sort layout + Multi-TF score dropdown + Sorting (4 keys x 2 directions) ----------
            clear_search(page)
            sort_layout = page.evaluate(
                """() => {
                    const bar = document.getElementById('sortBar');
                    const btns = Array.from(bar ? bar.querySelectorAll('.sort-btn') : [])
                        .filter(b => b.getBoundingClientRect().height > 0);
                    const active = bar ? bar.querySelector('.sort-btn.active') : null;
                    const tops = btns.map(b => Math.round(b.getBoundingClientRect().top));
                    const overflows = btns.map(b => ({
                        sort: b.dataset.sort,
                        text: b.textContent.trim(),
                        scrollW: b.scrollWidth,
                        clientW: b.clientWidth,
                        height: Math.round(b.getBoundingClientRect().height),
                    }));
                    const checkedTfs = Array.from(document.querySelectorAll('#scoreTfMenu input[type="checkbox"]:checked'))
                        .map(cb => cb.value);
                    return {
                        activeSort: active ? active.dataset.sort : null,
                        activeId: active ? active.id : null,
                        activeText: active ? active.textContent.trim() : null,
                        checkedTfs,
                        singleRow: tops.length === 4 && (Math.max(...tops) - Math.min(...tops) <= 2),
                        barOverflowX: bar ? (bar.scrollWidth > bar.clientWidth + 1) : true,
                        buttons: overflows,
                    };
                }"""
            )
            init_ids = [d["id"] for d in list_dom_items(page)]
            init_vals = [sort_value(pool_by_id[i], "score", ("1w", "1d")) for i in init_ids if i in pool_by_id]
            init_nn = [v for v in init_vals if v is not None]
            init_mono = all(init_nn[i] >= init_nn[i + 1] for i in range(len(init_nn) - 1))
            score_btn_ok = any(
                b["sort"] == "score" and "关键度" in b["text"] and b["scrollW"] <= b["clientW"] + 1 and b["height"] <= 34
                for b in sort_layout["buttons"]
            )
            sort_layout["default_desc_monotone"] = init_mono
            sort_layout["score_btn_ok"] = score_btn_ok
            metrics["sort_default_layout"] = sort_layout
            if (
                sort_layout["activeSort"] != "score"
                or sort_layout["activeId"] != "scoreSortBtn"
                or "↓" not in (sort_layout["activeText"] or "")
                or sort_layout["checkedTfs"] != ["1w", "1d"]
                or not init_mono
                or not sort_layout["singleRow"]
                or sort_layout["barOverflowX"]
                or not score_btn_ok
            ):
                fail("SortDefault", sort_layout)

            # Multi-TF score dropdown: check 1h + 1M -> verify immediate score & order change -> restore 1w + 1d
            def read_sidebar_scores() -> list[dict[str, Any]]:
                return page.evaluate(
                    """() => Array.from(document.querySelectorAll('#etfList .etf-item')).map(el => {
                        const b = el.querySelector('.score-badge');
                        return {
                            id: el.dataset.symbol,
                            name: (el.querySelector('.etf-name')?.textContent || '').trim(),
                            code: (el.querySelector('.etf-code')?.textContent || '').trim(),
                            score: b ? parseFloat(b.textContent.trim()) : null,
                        };
                    })"""
                )

            base_sidebar = read_sidebar_scores()
            page.locator("#scoreTfDropdownBtn").click()
            page.locator("#scoreTfMenu").wait_for(state="visible", timeout=3000)
            page.locator('#scoreTfMenu input[type="checkbox"][value="1h"]').check()
            page.locator('#scoreTfMenu input[type="checkbox"][value="1M"]').check()
            page.wait_for_timeout(200)
            all_tf_sidebar = read_sidebar_scores()
            all_tf_ids = [x["id"] for x in all_tf_sidebar]
            all_tf_vals = [sort_value(pool_by_id[i], "score", ("1w", "1d", "1h", "1M")) for i in all_tf_ids if i in pool_by_id]
            all_tf_mono = all(all_tf_vals[i] >= all_tf_vals[i + 1] for i in range(len(all_tf_vals) - 1))
            scores_changed = [x["score"] for x in all_tf_sidebar] != [x["score"] for x in base_sidebar]
            order_changed = all_tf_ids != [x["id"] for x in base_sidebar]

            # Uncheck 1h + 1M to restore 周 + 日
            page.locator('#scoreTfMenu input[type="checkbox"][value="1h"]').uncheck()
            page.locator('#scoreTfMenu input[type="checkbox"][value="1M"]').uncheck()
            page.wait_for_timeout(200)
            restored_sidebar = read_sidebar_scores()
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)
            restored_ok = [x["id"] for x in restored_sidebar] == [x["id"] for x in base_sidebar] and [
                x["score"] for x in restored_sidebar
            ] == [x["score"] for x in base_sidebar]

            bundle_etf = load_json(DATA_DIR / "bundle_etf.json").get("symbols") or {}

            def count_catalog_structures(sym_id: str, tfs: tuple[str, ...] = ("1w", "1d")) -> int:
                td = bundle_etf.get(sym_id) or {}
                cat_items = td.get("catalog") or []
                if cat_items:
                    return sum(1 for it in cat_items if it.get("timeframe") in tfs)
                cnt = 0
                for tf in tfs:
                    tf_d = (td.get("timeframes") or {}).get(tf) or {}
                    cnt += len(tf_d.get("key_levels") or []) + len(tf_d.get("patterns") or [])
                return cnt

            top3_info = [
                {**it, "structures_1w_1d": count_catalog_structures(it["id"])}
                for it in restored_sidebar[:3]
            ]
            bottom1_info = {
                **restored_sidebar[-1],
                "structures_1w_1d": count_catalog_structures(restored_sidebar[-1]["id"]),
            }
            metrics["score_tf_dropdown"] = {
                "all_tf_monotone": all_tf_mono,
                "scores_changed": scores_changed,
                "order_changed": order_changed,
                "restored_ok": restored_ok,
                "top3": top3_info,
                "bottom1": bottom1_info,
            }
            if (
                not all_tf_mono
                or not scores_changed
                or not order_changed
                or not restored_ok
                or (top3_info[0]["structures_1w_1d"] < 2)
            ):
                fail("ScoreTfDropdown", metrics["score_tf_dropdown"])

            sort_res: dict[str, Any] = {}
            for key in ["score", "change_pct", "momentum", "reversal"]:
                for click_no in (1, 2):
                    page.locator(f'#sortBar .sort-btn[data-sort="{key}"]').click()
                    page.wait_for_timeout(150)
                    txt = page.locator(f'#sortBar .sort-btn[data-sort="{key}"]').inner_text()
                    direction = "asc" if "↑" in txt else "desc"
                    ids = [d["id"] for d in list_dom_items(page)]
                    vals = [sort_value(pool_by_id[i], key) if i in pool_by_id else None for i in ids]
                    nn = [v for v in vals if v is not None]
                    first_null = next((ix for ix, v in enumerate(vals) if v is None), len(vals))
                    nulls_tail = all(v is None for v in vals[first_null:])
                    if direction == "desc":
                        mono = all(nn[i] >= nn[i + 1] for i in range(len(nn) - 1))
                    else:
                        mono = all(nn[i] <= nn[i + 1] for i in range(len(nn) - 1))
                    ok = mono and nulls_tail and len(ids) == len(pool_etf) and set(ids) == set(pool_by_id)
                    sort_res[f"{key}#{click_no}"] = {
                        "dir": direction, "n": len(ids), "nulls": len(vals) - len(nn), "monotone": mono,
                        "head": nn[:3], "tail": nn[-3:],
                    }
                    if not ok:
                        fail("Sort", f"{key} click{click_no} dir={direction} mono={mono} nulls_tail={nulls_tail} n={len(ids)}")
                prev = sort_res.get(f"{key}#1", {}).get("dir")
                if prev == sort_res[f"{key}#2"]["dir"]:
                    fail("Sort", f"{key}: second click did not flip direction")
            # restore default: 关键度 desc
            page.locator('#sortBar .sort-btn[data-sort="score"]').click()
            page.wait_for_timeout(100)
            if "↑" in page.locator('#sortBar .sort-btn[data-sort="score"]').inner_text():
                page.locator('#sortBar .sort-btn[data-sort="score"]').click()
            metrics["sort"] = sort_res

            # ---------- 5. Cached switching speed (ETF 10, Index 5, Sector 5 < 50ms, 0 symbols/*.json) ----------
            etf_sw = measure_board_switches(page, "etf", pool_by_id, 10, 50.0, net)
            idx_sw = measure_board_switches(page, "index", index_by_id, 5, 50.0, net)
            sec_sw = measure_board_switches(page, "sector", sector_by_id, 5, 50.0, net)
            switch_board(page, "etf")
            metrics["cache_switch"] = {
                "etf": etf_sw,
                "index": idx_sw,
                "sector": sec_sw,
            }
            for sw in (etf_sw, idx_sw, sec_sw):
                if not sw["passed"]:
                    fail("CacheSwitch", sw)

            # ---------- 5b. US/HK index 4-timeframe real granularity ----------
            switch_board(page, "index")
            idx_gran: dict[str, Any] = {}
            for idx_sym in ("idx_usGSPC", "idx_hkHSI"):
                select_symbol(page, idx_sym)
                sym_disk = load_json(DATA_DIR / "symbols" / f"{idx_sym}.json")
                tf_res: dict[str, Any] = {}
                for tf in ("1d", "1w", "1M", "1h"):
                    switch_timeframe(page, tf)
                    bars_info = page.evaluate(
                        """() => {
                            const b = window.__auditBars || [];
                            return { n: b.length, last3: b.slice(-3).map(x => x.time) };
                        }"""
                    )
                    exp_n = len((sym_disk["timeframes"].get(tf) or {}).get("bars") or [])
                    tf_res[tf] = {"rendered": bars_info["n"], "expected": exp_n, "last3": bars_info["last3"]}
                    if bars_info["n"] <= 0 or bars_info["n"] != exp_n:
                        fail("IndexGranularity", f"{idx_sym} {tf}: rendered={bars_info['n']} expected={exp_n}")
                if idx_sym == "idx_usGSPC":
                    from datetime import date
                    last3_1d = tf_res["1d"]["last3"]
                    dates_1d = [date.fromisoformat(str(d)[:10]) for d in last3_1d]
                    gaps = [(dates_1d[i + 1] - dates_1d[i]).days for i in range(len(dates_1d) - 1)]
                    tf_res["1d_last3_gaps_days"] = gaps
                    if len(dates_1d) < 3 or any(g <= 0 or g > 4 for g in gaps):
                        fail("IndexGranularity", f"idx_usGSPC 1d last3 not consecutive daily bars: {last3_1d}, gaps={gaps}")
                idx_gran[idx_sym] = tf_res
            metrics["us_hk_index_granularity"] = idx_gran

            # ---------- 5c. bestEtfBtn jump from sector & index to ETF ----------
            switch_board(page, "etf")
            etf_btn_hidden = page.locator("#bestEtfBtn").is_hidden()
            best_etf_jumps: dict[str, Any] = {"hidden_on_etf": etf_btn_hidden}
            if not etf_btn_hidden:
                fail("BestEtf", "#bestEtfBtn should be hidden on etf board")
            sector_best_sym = next(
                str(it["id"])
                for it in pool_sector
                if (it.get("best_etf") or {}).get("id")
                and (it.get("best_etf") or {}).get("in_pool", True) is not False
                and it.get("dedup_keep", True) is not False
            )
            for src_board, src_sym, src_map in (
                ("sector", sector_best_sym, sector_by_id),
                ("index", "idx_usGSPC", index_by_id),
            ):
                switch_board(page, src_board)
                select_symbol(page, src_sym)
                btn = page.locator("#bestEtfBtn")
                btn_visible = btn.is_visible()
                btn_text = btn.inner_text().strip() if btn_visible else ""
                exp_best = src_map[src_sym].get("best_etf") or {}
                if not btn_visible or not btn_text.startswith("关联ETF · ") or not exp_best.get("id"):
                    fail("BestEtf", f"{src_board}/{src_sym}: visible={btn_visible}, text={btn_text!r}, exp={exp_best}")
                else:
                    btn.click()
                    page.wait_for_function(
                        "document.querySelector('#boardTabs .board-tab.active')?.dataset.board === 'etf'",
                        timeout=8000,
                    )
                    page.wait_for_function(
                        f"document.querySelector('.etf-item.active')?.dataset.symbol === '{exp_best['id']}'",
                        timeout=10000,
                    )
                    page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
                    page.wait_for_timeout(300)
                    hdr_code = page.locator("#hdrCode").inner_text().strip()
                    n_bars = page.evaluate("() => (window.__auditBars || []).length")
                    jump_ok = hdr_code == str(exp_best.get("code")) and n_bars > 0
                    best_etf_jumps[f"{src_board}:{src_sym}"] = {
                        "btn_text": btn_text,
                        "target_id": exp_best["id"],
                        "target_code": exp_best.get("code"),
                        "hdr_code": hdr_code,
                        "bars": n_bars,
                        "ok": jump_ok,
                    }
                    if not jump_ok:
                        fail("BestEtf", best_etf_jumps[f"{src_board}:{src_sym}"])
            switch_board(page, "etf")
            metrics["best_etf_jump"] = best_etf_jumps

            # ---------- 5f. THS 90-sector board (1H hidden, dedup 73/90, fund_flow 1d/3d/5d, acc/dist signals, bestEtfBtn) ----------
            switch_board(page, "sector")
            switch_timeframe(page, "1d")

            # 1) 1H hidden/disabled, 1d/1w/1M normal
            sec_tf_state = page.evaluate(
                """() => {
                    const out = {};
                    for (const tf of ['1M', '1w', '1d', '1h']) {
                        const btn = document.querySelector(`#tfSwitcher .tf-btn[data-tf="${tf}"]`);
                        out[tf] = btn ? {
                            hidden: btn.classList.contains('hidden') || getComputedStyle(btn).display === 'none',
                            disabled: Boolean(btn.disabled),
                        } : null;
                    }
                    return out;
                }"""
            )
            sec_tf_bars: dict[str, int] = {}
            for tf in ("1M", "1w", "1d"):
                switch_timeframe(page, tf)
                sec_tf_bars[tf] = page.evaluate("() => (window.__auditBars || []).length")
                if sec_tf_bars[tf] <= 0 or active_tf(page) != tf:
                    fail("SectorTF", f"{tf}: bars={sec_tf_bars[tf]} active={active_tf(page)}")
            if (
                not (sec_tf_state.get("1h") and sec_tf_state["1h"]["hidden"] and sec_tf_state["1h"]["disabled"])
                or any(
                    not sec_tf_state.get(tf) or sec_tf_state[tf]["hidden"] or sec_tf_state[tf]["disabled"]
                    for tf in ("1M", "1w", "1d")
                )
            ):
                fail("SectorTF", {"tf_state": sec_tf_state, "bars": sec_tf_bars})

            # 2) #sectorToolsBar removed; #sectorDedupBtn / #sectorAccBtn / #sectorDistBtn live inside #categoryFilters
            sector_tools_abs = page.locator("#sectorToolsBar").count()
            filter_children = page.evaluate(
                """() => {
                    const cf = document.getElementById('categoryFilters');
                    const d = document.getElementById('sectorDedupBtn');
                    const a = document.getElementById('sectorAccBtn');
                    const dist = document.getElementById('sectorDistBtn');
                    return {
                        dedupInCf: Boolean(cf && d && cf.contains(d)),
                        accInCf: Boolean(cf && a && cf.contains(a)),
                        distInCf: Boolean(cf && dist && cf.contains(dist)),
                    };
                }"""
            )
            if sector_tools_abs != 0 or not all(filter_children.values()):
                fail("SectorUnifiedFilters", {"sectorToolsBar_count": sector_tools_abs, **filter_children})

            # Default dedup OFF (90) -> click ON (73) -> click OFF (90)
            dedup_btn = page.locator("#sectorDedupBtn")
            dedup_init_active = "active" in (dedup_btn.get_attribute("class") or "").split()
            dedup_init_count = len(list_dom_items(page))
            dedup_btn.click()
            page.wait_for_timeout(150)
            dedup_on_active = "active" in (dedup_btn.get_attribute("class") or "").split()
            dedup_on_count = len(list_dom_items(page))
            dedup_btn.click()
            page.wait_for_timeout(150)
            dedup_off_active = "active" in (dedup_btn.get_attribute("class") or "").split()
            dedup_off_count = len(list_dom_items(page))
            if (
                dedup_init_active
                or dedup_init_count != 90
                or not dedup_on_active
                or dedup_on_count != 73
                or dedup_off_active
                or dedup_off_count != 90
            ):
                fail(
                    "SectorDedup",
                    {
                        "init": (dedup_init_active, dedup_init_count),
                        "on": (dedup_on_active, dedup_on_count),
                        "off": (dedup_off_active, dedup_off_count),
                    },
                )

            # Multi-select categories: 科技 + 消费 -> + 去重 -> 全部 resets to 90
            exp_tech_cons = sum(1 for it in pool_sector if it.get("category") in ("科技", "消费"))
            exp_tech_cons_dedup = sum(
                1 for it in pool_sector
                if it.get("category") in ("科技", "消费") and it.get("dedup_keep", True) is not False
            )
            page.locator('#categoryFilters .pill[data-cat="科技"]').click()
            page.wait_for_timeout(120)
            page.locator('#categoryFilters .pill[data-cat="消费"]').click()
            page.wait_for_timeout(150)
            cat_multi_active = page.evaluate(
                """() => ({
                    tech: Boolean(document.querySelector('#categoryFilters .pill[data-cat="科技"]')?.classList.contains('active')),
                    cons: Boolean(document.querySelector('#categoryFilters .pill[data-cat="消费"]')?.classList.contains('active')),
                })"""
            )
            cat_multi_count = len(list_dom_items(page))
            page.locator("#sectorDedupBtn").click()
            page.wait_for_timeout(150)
            cat_multi_dedup_count = len(list_dom_items(page))
            page.locator('#categoryFilters .pill[data-cat="all"]').click()
            page.wait_for_timeout(150)
            cat_reset_count = len(list_dom_items(page))
            if (
                not cat_multi_active["tech"]
                or not cat_multi_active["cons"]
                or cat_multi_count != exp_tech_cons
                or cat_multi_dedup_count != exp_tech_cons_dedup
                or cat_multi_dedup_count >= cat_multi_count
                or cat_reset_count != 90
            ):
                fail(
                    "SectorMultiCategory",
                    {
                        "active": cat_multi_active,
                        "multi": (cat_multi_count, exp_tech_cons),
                        "multi_dedup": (cat_multi_dedup_count, exp_tech_cons_dedup),
                        "reset": cat_reset_count,
                    },
                )

            # Signal multi-select: 流入背离 + 流出背离 (supports empty or non-empty) -> 全部 resets to 90
            exp_acc_cnt = sum(1 for it in pool_sector if it.get("flow_signal") == "accumulation")
            exp_dist_cnt = sum(1 for it in pool_sector if it.get("flow_signal") == "distribution")
            exp_both_cnt = sum(
                1 for it in pool_sector if it.get("flow_signal") in ("accumulation", "distribution")
            )
            acc_btn_text = (page.locator("#sectorAccBtn").text_content() or "").strip()
            dist_btn_text = (page.locator("#sectorDistBtn").text_content() or "").strip()
            if (
                f"流入背离 ({exp_acc_cnt})" not in acc_btn_text
                or f"流出背离 ({exp_dist_cnt})" not in dist_btn_text
            ):
                fail(
                    "SectorSignalLabels",
                    {
                        "acc_text": acc_btn_text,
                        "dist_text": dist_btn_text,
                        "expected_acc": exp_acc_cnt,
                        "expected_dist": exp_dist_cnt,
                    },
                )
            page.locator("#sectorAccBtn").click()
            page.wait_for_timeout(150)
            sig_acc_only = len(list_dom_items(page))
            page.locator("#sectorDistBtn").click()
            page.wait_for_timeout(150)
            sig_both = len(list_dom_items(page))
            page.locator('#categoryFilters .pill[data-cat="all"]').click()
            page.wait_for_timeout(150)
            sig_reset = len(list_dom_items(page))
            if sig_acc_only != exp_acc_cnt or sig_both != exp_both_cnt or sig_reset != len(pool_sector):
                fail(
                    "SectorMultiSignal",
                    {
                        "acc_only": (sig_acc_only, exp_acc_cnt),
                        "both": (sig_both, exp_both_cnt),
                        "reset": (sig_reset, len(pool_sector)),
                    },
                )

            # Sort bar layout: 2-row natural wrap on sector (5 buttons) & 1-row on etf (4 buttons), zero truncation/overlap
            def check_sort_bar_layout() -> dict[str, Any]:
                return page.evaluate(
                    """() => {
                        const bar = document.getElementById('sortBar');
                        const btns = Array.from(bar ? bar.querySelectorAll('.sort-btn') : [])
                            .filter(b => {
                                const r = b.getBoundingClientRect();
                                return r.width > 0 && r.height > 0 && getComputedStyle(b).display !== 'none';
                            });
                        const rects = btns.map(b => {
                            const r = b.getBoundingClientRect();
                            return {
                                id: b.id || null,
                                sort: b.dataset.sort,
                                text: b.textContent.trim(),
                                scrollW: b.scrollWidth,
                                clientW: b.clientWidth,
                                left: r.left, right: r.right, top: r.top, bottom: r.bottom,
                            };
                        });
                        let overlaps = 0;
                        for (let i = 0; i < rects.length; i++) {
                            for (let j = i + 1; j < rects.length; j++) {
                                const a = rects[i], b = rects[j];
                                const sepX = a.right <= b.left + 1 || b.right <= a.left + 1;
                                const sepY = a.bottom <= b.top + 1 || b.bottom <= a.top + 1;
                                if (!sepX && !sepY) overlaps++;
                            }
                        }
                        const rowTops = [];
                        for (const r of rects) {
                            if (!rowTops.some(t => Math.abs(t - r.top) <= 3)) rowTops.push(r.top);
                        }
                        return {
                            count: rects.length,
                            rows: rowTops.length,
                            overlaps,
                            allNoTrunc: rects.every(r => r.scrollW <= r.clientW + 1),
                            buttons: rects.map(r => ({ id: r.id, sort: r.sort, text: r.text, scrollW: r.scrollW, clientW: r.clientW })),
                        };
                    }"""
                )

            sector_sort_layout = check_sort_bar_layout()
            two_raf(page)
            park_mouse(page)
            screenshots.append({
                "file": take_docs_shot(page, "audit_v14_sector_unified_filters.png"),
                "desc": "行业板块统一多选筛选 + 默认不去重(90) + 两行排序无截断",
            })
            switch_board(page, "etf")
            etf_sort_layout = check_sort_bar_layout()
            switch_board(page, "sector")
            if (
                sector_sort_layout["count"] != 5
                or not (1 <= sector_sort_layout["rows"] <= 2)
                or sector_sort_layout["overlaps"] != 0
                or not sector_sort_layout["allNoTrunc"]
                or etf_sort_layout["count"] != 4
                or etf_sort_layout["rows"] != 1
                or etf_sort_layout["overlaps"] != 0
                or not etf_sort_layout["allNoTrunc"]
            ):
                fail("SortBarWrap", {"sector": sector_sort_layout, "etf": etf_sort_layout})

            # 3) #fundFlowSortBtn (净流入) + #fundFlowPeriodBtn (1d / 3d / 5d)
            def read_sector_flow_dom() -> list[dict[str, Any]]:
                return page.evaluate(
                    """() => Array.from(document.querySelectorAll('#etfList .etf-item')).map(el => {
                        const ff = el.querySelector('.fund-flow-badge');
                        const sig = el.querySelector('.signal-badge');
                        return {
                            id: el.dataset.symbol,
                            ffText: ff ? ff.textContent.trim() : null,
                            ffCls: ff ? Array.from(ff.classList) : [],
                            sigCls: sig ? Array.from(sig.classList) : [],
                        };
                    })"""
                )

            def check_flow_period(period_key: str) -> dict[str, Any]:
                dom_rows = read_sector_flow_dom()
                ids = [r["id"] for r in dom_rows]
                badges_ok = all(
                    r["ffText"]
                    and r["ffText"].endswith("亿")
                    and any(c in r["ffCls"] for c in ("flow-in", "flow-out", "flow-flat"))
                    for r in dom_rows
                )
                vals = [
                    float((sector_by_id[i].get("fund_flow") or {}).get(f"net_{period_key}"))
                    for i in ids
                    if (sector_by_id.get(i, {}).get("fund_flow") or {}).get(f"net_{period_key}") is not None
                ]
                mono = len(vals) == len(dom_rows) and all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))
                return {
                    "count": len(dom_rows),
                    "badges_ok": badges_ok,
                    "monotone_desc": mono,
                    "top3": [(r["id"], r["ffText"]) for r in dom_rows[:3]],
                    "ids": ids,
                    "texts": [r["ffText"] for r in dom_rows],
                }

            page.locator("#fundFlowSortBtn").click()
            page.wait_for_timeout(150)
            ff_1d = check_flow_period("1d")

            page.locator("#fundFlowPeriodBtn").click()
            page.locator('#fundFlowMenu .fund-flow-item[data-period="3d"]').click()
            page.wait_for_timeout(150)
            ff_3d = check_flow_period("3d")

            page.locator("#fundFlowPeriodBtn").click()
            page.locator('#fundFlowMenu .fund-flow-item[data-period="5d"]').click()
            page.wait_for_timeout(150)
            ff_5d = check_flow_period("5d")

            # Switch back to 1d for clean screenshot
            page.locator("#fundFlowPeriodBtn").click()
            page.locator('#fundFlowMenu .fund-flow-item[data-period="1d"]').click()
            page.wait_for_timeout(200)
            two_raf(page)
            park_mouse(page)
            screenshots.append({
                "file": take_docs_shot(page, "audit_v13_ths_sector_dedup_flow.png"),
                "desc": "同花顺90行业板块：默认去重(73) + 当日净流入排序与红绿亿徽标",
            })

            if (
                not ff_1d["badges_ok"]
                or not ff_1d["monotone_desc"]
                or not ff_3d["badges_ok"]
                or not ff_3d["monotone_desc"]
                or not ff_5d["badges_ok"]
                or not ff_5d["monotone_desc"]
                or ff_3d["ids"] == ff_1d["ids"]
                or ff_5d["ids"] == ff_3d["ids"]
                or ff_3d["texts"] == ff_1d["texts"]
                or ff_5d["texts"] == ff_3d["texts"]
            ):
                fail(
                    "SectorFundFlow",
                    {
                        "1d": {k: v for k, v in ff_1d.items() if k not in ("ids", "texts")},
                        "3d": {k: v for k, v in ff_3d.items() if k not in ("ids", "texts")},
                        "5d": {k: v for k, v in ff_5d.items() if k not in ("ids", "texts")},
                    },
                )

            # 4) #sectorAccBtn (流入背离) & #sectorDistBtn (流出背离) + combination with 去重
            exp_acc_all = sorted(str(it["id"]) for it in pool_sector if it.get("flow_signal") == "accumulation")
            exp_dist_all = sorted(str(it["id"]) for it in pool_sector if it.get("flow_signal") == "distribution")
            exp_acc_dedup = sorted(
                str(it["id"])
                for it in pool_sector
                if it.get("dedup_keep", True) is not False and it.get("flow_signal") == "accumulation"
            )
            exp_dist_dedup = sorted(
                str(it["id"])
                for it in pool_sector
                if it.get("dedup_keep", True) is not False and it.get("flow_signal") == "distribution"
            )

            # Dedup OFF + 流入背离 (supports 0 or more)
            page.locator("#sectorAccBtn").click()
            page.wait_for_timeout(150)
            dom_acc_all = sorted(d["id"] for d in list_dom_items(page))
            # Dedup OFF + 流出背离 (uncheck Acc first since signals are multi-select)
            page.locator("#sectorAccBtn").click()
            page.wait_for_timeout(120)
            page.locator("#sectorDistBtn").click()
            page.wait_for_timeout(150)
            dom_dist_all = sorted(d["id"] for d in list_dom_items(page))
            if dom_dist_all:
                page.locator("#etfList .etf-item").first.click()
                page.wait_for_timeout(250)
            two_raf(page)
            park_mouse(page)
            screenshots.append({
                "file": take_docs_shot(page, "audit_v15_flow_divergence.png"),
                "desc": f"同花顺行业双归一化信号筛选：流入背离 ({len(exp_acc_all)}) / 流出背离 ({len(exp_dist_all)})",
            })
            # Dedup ON + 流出背离
            page.locator("#sectorDedupBtn").click()
            page.wait_for_timeout(150)
            dom_dist_dedup = sorted(d["id"] for d in list_dom_items(page))
            # Dedup ON + 流入背离 (uncheck Dist first)
            page.locator("#sectorDistBtn").click()
            page.wait_for_timeout(120)
            page.locator("#sectorAccBtn").click()
            page.wait_for_timeout(150)
            dom_acc_dedup = sorted(d["id"] for d in list_dom_items(page))

            if (
                (len(exp_acc_all) + len(exp_dist_all)) == 0
                or dom_acc_dedup != exp_acc_dedup
                or dom_dist_dedup != exp_dist_dedup
                or dom_dist_all != exp_dist_all
                or dom_acc_all != exp_acc_all
            ):
                fail(
                    "SectorSignals",
                    {
                        "exp_acc_all": exp_acc_all,
                        "dom_acc_all": dom_acc_all,
                        "exp_dist_all": exp_dist_all,
                        "dom_dist_all": dom_dist_all,
                        "exp_acc_dedup": exp_acc_dedup,
                        "dom_acc_dedup": dom_acc_dedup,
                        "exp_dist_dedup": exp_dist_dedup,
                        "dom_dist_dedup": dom_dist_dedup,
                    },
                )

            # Restore: clear filters via 全部, restore score sort
            page.locator('#categoryFilters .pill[data-cat="all"]').click()
            page.wait_for_timeout(120)
            page.locator("#scoreSortBtn").click()
            page.wait_for_timeout(100)
            if "↑" in page.locator("#scoreSortBtn").inner_text():
                page.locator("#scoreSortBtn").click()
                page.wait_for_timeout(100)

            # 5) #bestEtfBtn jump from THS sector to ETF
            select_symbol(page, sector_best_sym)
            sec_best_btn = page.locator("#bestEtfBtn")
            sec_best_txt = sec_best_btn.inner_text().strip() if sec_best_btn.is_visible() else ""
            sec_exp_best = sector_by_id[sector_best_sym].get("best_etf") or {}
            sec_best_ok = False
            if sec_best_txt.startswith("关联ETF · ") and sec_best_txt.endswith("↗") and sec_exp_best.get("id"):
                sec_best_btn.click()
                page.wait_for_function(
                    "document.querySelector('#boardTabs .board-tab.active')?.dataset.board === 'etf'",
                    timeout=8000,
                )
                page.wait_for_function(
                    f"document.querySelector('.etf-item.active')?.dataset.symbol === '{sec_exp_best['id']}'",
                    timeout=10000,
                )
                page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
                page.wait_for_timeout(300)
                sec_best_hdr = page.locator("#hdrCode").inner_text().strip()
                sec_best_bars = page.evaluate("() => (window.__auditBars || []).length")
                sec_best_ok = sec_best_hdr == str(sec_exp_best.get("code")) and sec_best_bars > 0
            if not sec_best_ok:
                fail("SectorBestEtf", {"sym": sector_best_sym, "btn": sec_best_txt, "exp": sec_exp_best})

            metrics["ths_sector_board"] = {
                "tf_state": sec_tf_state,
                "tf_bars": sec_tf_bars,
                "dedup_counts": {"init": dedup_init_count, "on": dedup_on_count, "off": dedup_off_count},
                "sort_bar_wrap": {"sector": sector_sort_layout, "etf": etf_sort_layout},
                "fund_flow": {
                    "1d": {k: v for k, v in ff_1d.items() if k not in ("ids", "texts")},
                    "3d": {k: v for k, v in ff_3d.items() if k not in ("ids", "texts")},
                    "5d": {k: v for k, v in ff_5d.items() if k not in ("ids", "texts")},
                },
                "signals": {
                    "acc_all": dom_acc_all,
                    "dist_all": dom_dist_all,
                    "acc_dedup": dom_acc_dedup,
                    "dist_dedup": dom_dist_dedup,
                },
                "best_etf_jump": {"src": sector_best_sym, "btn": sec_best_txt, "target": sec_exp_best.get("id"), "ok": sec_best_ok},
            }
            switch_board(page, "etf")

            # ---------- 5d. Cross-border/commodity ETF skip candle_patterns & #underlyingBtn guide ----------
            switch_board(page, "etf")
            switch_timeframe(page, "1d")
            ub_checks: dict[str, Any] = {}
            for sym, exp_text, exp_idx in (
                ("159941", "原K线 · 纳斯达克100 (NDX)", "idx_usNDX"),
                ("518880", "原K线 · COMEX黄金 (GC=F)", "idx_cmdGC"),
            ):
                select_symbol(page, sym)
                two_raf(page)
                page.wait_for_timeout(200)
                st = page.evaluate(
                    """() => {
                        const btn = document.getElementById('underlyingBtn');
                        const climax = window.__auditClimaxPrim;
                        const cps = climax && Array.isArray(climax._candlePatterns) ? climax._candlePatterns : null;
                        return {
                            btnVisible: Boolean(btn && !btn.classList.contains('hidden')),
                            btnText: btn ? btn.textContent.trim() : '',
                            candlePatternsCount: cps ? cps.length : -1,
                        };
                    }"""
                )
                ub_checks[sym] = st
                if not st["btnVisible"] or exp_text not in st["btnText"] or st["candlePatternsCount"] != 0:
                    fail("UnderlyingGuide", f"{sym}: {st}, expected text={exp_text!r}, candlePatternsCount=0")
                if sym == "518880":
                    park_mouse(page)
                    screenshots.append({
                        "file": take_docs_shot(page, "audit_v10_gold_etf_guide.png"),
                        "desc": "518880 黄金ETF华安跳过形态与原K线导引",
                    })
                    page.locator("#underlyingBtn").click()
                    page.wait_for_function(
                        "document.querySelector('#boardTabs .board-tab.active')?.dataset.board === 'index'",
                        timeout=8000,
                    )
                    page.wait_for_function(
                        f"document.querySelector('.etf-item.active')?.dataset.symbol === '{exp_idx}'",
                        timeout=10000,
                    )
                    page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
                    two_raf(page)
                    page.wait_for_timeout(450)
                    idx_st = page.evaluate(
                        """() => {
                            const climax = window.__auditClimaxPrim;
                            const cps = climax && Array.isArray(climax._candlePatterns) ? climax._candlePatterns : [];
                            const chip = document.querySelector('.layer-chip[data-layer="candle_patterns"]');
                            return {
                                board: document.querySelector('#boardTabs .board-tab.active')?.dataset.board,
                                activeSymbol: document.querySelector('.etf-item.active')?.dataset.symbol,
                                candlePatternsCount: cps.length,
                                candlePatternChipActive: Boolean(chip && chip.classList.contains('active')),
                            };
                        }"""
                    )
                    ub_checks["518880_jump_to_idx_cmdGC"] = idx_st
                    if (
                        idx_st["board"] != "index"
                        or idx_st["activeSymbol"] != exp_idx
                        or idx_st["candlePatternsCount"] <= 0
                        or not idx_st["candlePatternChipActive"]
                    ):
                        fail("UnderlyingGuide", f"518880 -> {exp_idx}: {idx_st}")
                    park_mouse(page)
                    screenshots.append({
                        "file": take_docs_shot(page, "audit_v10_gold_native_candles.png"),
                        "desc": "idx_cmdGC COMEX黄金原生K线与极端K线形态高亮",
                    })
            metrics["underlying_guide"] = ub_checks

            # ---------- 5e. Index board 商品/海外 pill & 31 indices real 1d/1w bars ----------
            switch_board(page, "index")
            page.locator('#categoryFilters .pill[data-cat="商品/海外"]').click()
            page.wait_for_timeout(200)
            comm_items = [d["id"] for d in list_dom_items(page)]
            page.locator('#categoryFilters .pill[data-cat="all"]').click()
            page.wait_for_timeout(200)
            all_idx_items = [d["id"] for d in list_dom_items(page)]
            bundle_idx = load_json(DATA_DIR / "bundle_index.json").get("symbols") or {}
            from datetime import date as _date
            bad_idx_bars = []
            for idx_id in all_idx_items:
                sym_d = bundle_idx.get(idx_id) or {}
                tfs = sym_d.get("timeframes") or {}
                b1d = (tfs.get("1d") or {}).get("bars") or []
                b1w = (tfs.get("1w") or {}).get("bars") or []
                if len(b1d) < 50 or len(b1w) < 10:
                    bad_idx_bars.append({"id": idx_id, "1d": len(b1d), "1w": len(b1w), "reason": "too_few_bars"})
                    continue
                d1d = [_date.fromisoformat(str(x[0] if isinstance(x, list) else (x.get("time") or x.get("date")))[:10]) for x in b1d[-5:]]
                d1w = [_date.fromisoformat(str(x[0] if isinstance(x, list) else (x.get("time") or x.get("date")))[:10]) for x in b1w[-5:]]
                g1d = [(d1d[i + 1] - d1d[i]).days for i in range(len(d1d) - 1)]
                g1w = [(d1w[i + 1] - d1w[i]).days for i in range(len(d1w) - 1)]
                if any(g <= 0 or g > 6 for g in g1d) or any(g < 5 for g in g1w[:-1]) or (g1w and g1w[-1] < 1):
                    bad_idx_bars.append({"id": idx_id, "g1d": g1d, "g1w": g1w})
            metrics["index_commodity_overseas"] = {
                "commodity_overseas_count": len(comm_items),
                "commodity_overseas_ids": comm_items,
                "total_index_count": len(all_idx_items),
                "bad_idx_bars": bad_idx_bars,
            }
            if len(comm_items) != 10 or len(all_idx_items) != 31 or bad_idx_bars:
                fail("IndexCategory", metrics["index_commodity_overseas"])
            switch_board(page, "etf")

            # ---------- 6. Extra-pool ETF search ----------
            clear_search(page)
            empty = list_dom_items(page)
            metrics["search_empty"] = {"n": len(empty), "extra": sum(1 for d in empty if d["extra"])}
            expected_pool_count = len(load_json(ROOT_DIR / "config" / "etf_universe.json"))
            if len(empty) != expected_pool_count or any(d["extra"] for d in empty):
                fail("Search", f"empty search should list {expected_pool_count} in-pool only: {metrics['search_empty']}")
            kw, exp_in, exp_ex = pick_search_keyword(pool_etf, extras)
            page.locator("#searchInput").fill(kw)
            page.wait_for_timeout(300)
            items = list_dom_items(page)
            flags = [d["extra"] for d in items]
            first_extra = flags.index(True) if True in flags else len(flags)
            order_ok = all(flags[first_extra:]) and not any(flags[:first_extra])
            dom_in = [d["id"] for d in items if not d["extra"]]
            dom_ex = [d["id"] for d in items if d["extra"]]
            badge_consistent = all((d["id"] in extra_by_id) == d["extra"] for d in items)
            metrics["search_kw"] = {
                "keyword": kw, "in_pool": dom_in, "extra": dom_ex, "order_ok": order_ok,
                "expected_in": sorted(exp_in), "expected_extra": sorted(exp_ex), "badge_consistent": badge_consistent,
            }
            if not order_ok or sorted(dom_in) != sorted(exp_in) or sorted(dom_ex) != sorted(exp_ex) or not badge_consistent:
                fail("Search", metrics["search_kw"])
            if dom_ex:
                ex_id = dom_ex[0]
                mark = len(net)
                page.locator(f'.etf-item[data-symbol="{ex_id}"]').click()
                page.wait_for_function(
                    f"document.getElementById('hdrCode').textContent === '{extra_by_id[ex_id].get('code') or ex_id}'",
                    timeout=10000,
                )
                page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
                page.wait_for_timeout(700)
                nbars = page.evaluate("() => (window.__auditBars || []).length")
                ex_reqs = net_since(mark, rf"/data/symbols_extra/{ex_id}\.json")
                metrics["search_extra_click"] = {"id": ex_id, "name": extra_by_id[ex_id].get("name"), "bars": nbars,
                                                 "symbols_extra_requests": len(ex_reqs)}
                if nbars <= 0 or not ex_reqs:
                    fail("Search", f"extra ETF render failed: {metrics['search_extra_click']}")
                park_mouse(page)
                screenshots.append({"file": take_shot(page, "audit_v9_extra_search.png"),
                                    "desc": f"搜索'{kw}' 库内+库外，选中库外 {ex_id}"})
            clear_search(page)

            # ---------- 7. 1d full-history lazy load ----------
            switch_board(page, "index")
            select_symbol(page, "idx_sh000001")
            switch_timeframe(page, "1d")
            set_viewport(page, "150")
            n0 = page.evaluate("() => (window.__auditBars || []).length")
            main_1d = load_json(DATA_DIR / "symbols" / "idx_sh000001.json")["timeframes"]["1d"]
            hist = load_json(DATA_DIR / "history_1d" / "idx_sh000001.json")
            hist_bars = hist if isinstance(hist, list) else hist.get("bars", [])
            exp_total = len(main_1d["bars"]) + len(hist_bars)
            mark = len(net)
            set_viewport(page, "all")
            try:
                page.wait_for_function(f"(window.__auditBars || []).length > {n0}", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
            page.wait_for_timeout(500)
            hres = page.evaluate(
                """() => {
                    const b = window.__auditBars || [];
                    const key = (t) => typeof t === 'string' ? t : (typeof t === 'number' ? t : JSON.stringify(t));
                    let asc = true;
                    for (let i = 1; i < b.length; i++) if (!(key(b[i].time) > key(b[i - 1].time))) { asc = false; break; }
                    return { n: b.length, first: b.length ? b[0].time : null, last: b.length ? b[b.length - 1].time : null, asc };
                }"""
            )
            h_reqs = net_since(mark, r"/data/history_1d/idx_sh000001\.json")
            metrics["history_lazy"] = {"before": n0, "after": hres["n"], "expected_total": exp_total,
                                       "strict_asc": hres["asc"], "first": hres["first"], "last": hres["last"],
                                       "history_requests": len(h_reqs), "has_older_1d": main_1d.get("has_older_1d")}
            if not h_reqs or hres["n"] != exp_total or not hres["asc"] or hres["n"] <= n0 or n0 != 400 or exp_total < 8610:
                fail("History", metrics["history_lazy"])
            set_viewport(page, "150")
            switch_board(page, "etf")

            # ---------- 8. 1H ZigZag alignment ----------
            align: dict[str, Any] = {}
            for sym in ["159206", "159851", "588000", "159131"]:
                select_symbol(page, sym)
                switch_timeframe(page, "1h")
                two_raf(page)
                r = verify_1h_zigzag_alignment(page)
                align[sym] = {k: r.get(k) for k in ("ok", "vertexCount", "max_dx", "max_price_err_pct", "by_tf", "bad_vertices", "reason")}
                if not r.get("ok") or (r.get("max_dx") or 0) > 0.0:
                    fail("1H Align", f"{sym}: {align[sym]}")
            metrics["zigzag_1h"] = align
            metrics["zigzag_1h_max_dx"] = max((a.get("max_dx") or 0) for a in align.values())

            # ---------- 9. Structure screenshots + hover linkage ----------
            shots = [
                ("159309", "1M", "audit_v9_monthly.png", "159309 油气ETF汇添富 1M 月线"),
                ("159131", "1d", "audit_v9_mw_origin.png", "159131 港股通信息技术ETF华宝 1d W底+起涨点"),
                # 2026-12-12 #193: 159151/159206 结构已按审查意见被拒绝，换为新导出的代表标的
                ("159323", "1d", "audit_v9_diag.png", "159323 港股通汽车ETF华夏 1d 下降楔形"),
                ("516560", "1w", "audit_v9_rounding.png", "516560 养老ETF华宝 1w 圆弧顶"),
                ("159866", "1h", "audit_v9_rounding_1h.png", "159866 日经ETF工银 1h 圆弧顶"),
            ]
            hover_all: dict[str, Any] = {}
            vp_checks: dict[str, Any] = {}
            for sym, tf, fname, desc in shots:
                select_symbol(page, sym)
                switch_timeframe(page, tf)
                park_mouse(page)
                two_raf(page)
                page.wait_for_timeout(500)
                vp_st = verify_volume_profile(page)
                vp_checks[f"{sym}@{tf}"] = vp_st
                if not vp_st.get("ok"):
                    fail("VP", f"{sym}@{tf}: {vp_st}")
                screenshots.append({"file": take_shot(page, fname), "desc": desc})
                hv = hover_pattern_lines(page)
                hover_all[f"{sym}@{tf}"] = [
                    {"cat": h["cat"], "id": h["id"], "ok": h["ok"], "focusedPatternIds": h.get("focusedPatternIds"),
                     "focusedRendered": h.get("focusedRendered")}
                    for h in hv
                ]
                for h in hv:
                    if not h["ok"]:
                        fail("Hover", f"{sym}@{tf} {h['cat']} {h['id']}: focusedPatternIds empty ({h.get('focusedIds')})")
                if not hv:
                    fail("Hover", f"{sym}@{tf}: no hoverable pattern line found")
            metrics["volume_profile"] = vp_checks
            metrics["hover_linkage"] = hover_all

            # ---------- 9b. W底/M顶 click interaction (popover + Fib + 波段VP, no conflict) ----------
            mw_candidates = []
            for it in pool_etf:
                sid = str(it["id"])
                td1d = ((bundle_etf.get(sid) or {}).get("timeframes") or {}).get("1d") or {}
                for pat in td1d.get("patterns") or []:
                    if pat.get("pattern_type") in ("double_bottom", "double_top") and pat.get("id"):
                        mw_candidates.append((sid, pat["id"], pat.get("pattern_type")))
                        break
            mw_result: dict[str, Any] = {"checked": False}
            for mw_sym, mw_pat_id, mw_ptype in mw_candidates[:8]:
                select_symbol(page, mw_sym)
                switch_timeframe(page, "1d")
                park_mouse(page)
                two_raf(page)
                page.wait_for_timeout(300)
                cands = page.evaluate(JS_PATTERN_HIT_CANDIDATES)
                target = next(
                    (c for c in cands if c.get("pattern_id") == mw_pat_id or mw_pat_id in str(c.get("id") or "")),
                    None,
                )
                if not target:
                    continue
                page.mouse.click(target["pageX"], target["pageY"])
                page.wait_for_timeout(200)
                two_raf(page)
                page.wait_for_timeout(200)
                click_st = page.evaluate(
                    """() => {
                        const pop = document.getElementById('levelPopover');
                        const tp = window.__auditTpPrim;
                        const vp = window.__auditVpPrim;
                        const focused = tp && tp._opts && tp._opts.focusedIds ? Array.from(tp._opts.focusedIds) : [];
                        const legFibs = tp && tp._renderData && Array.isArray(tp._renderData.legFibs) ? tp._renderData.legFibs : [];
                        const selectedLeg = tp && tp._opts ? tp._opts.selectedLeg : null;
                        const pocLabel = vp && vp._pocLevel ? vp._pocLevel.label : null;
                        return {
                            popoverVisible: Boolean(pop && !pop.classList.contains('hidden') && pop.innerHTML.trim().length > 0),
                            focusedIds: focused,
                            selectedLegId: selectedLeg ? selectedLeg.id : null,
                            legFibsCount: legFibs.length,
                            pocLabel: pocLabel,
                        };
                    }"""
                )
                mw_result = {
                    "checked": True,
                    "symbol": mw_sym,
                    "pattern_id": mw_pat_id,
                    "pattern_type": mw_ptype,
                    "hit": {"cat": target["cat"], "id": target["id"]},
                    **click_st,
                }
                if (
                    not click_st["popoverVisible"]
                    or not click_st["focusedIds"]
                    or not click_st["selectedLegId"]
                    or click_st["legFibsCount"] != 3
                    or click_st["pocLabel"] != "波段VP · POC"
                ):
                    fail("MWClick", mw_result)
                # Click empty area to clear selection before reload test
                page.mouse.click(80, 80)
                page.wait_for_timeout(150)
                break
            if not mw_result["checked"]:
                fail("MWClick", "No clickable double_bottom/double_top candidate found in viewport")
            metrics["mw_click_interaction"] = mw_result

            # ---------- 9c. Right-side 「结构目录」 drawer + global dim & focus linkage ----------
            switch_board(page, "etf")
            clear_search(page)
            top1_id = top3_info[0]["id"]
            select_symbol(page, top1_id, use_search=False)
            switch_timeframe(page, "1d")
            park_mouse(page)
            two_raf(page)
            page.wait_for_timeout(250)

            def read_catalog_state() -> dict[str, Any]:
                return page.evaluate(
                    """() => {
                        const drawer = document.getElementById('catalogDrawer');
                        const toggleBtn = document.getElementById('catalogToggleBtn');
                        const tp = window.__auditTpPrim;
                        const opts = tp && tp._opts ? tp._opts : {};
                        const focusedIds = opts.focusedIds ? Array.from(opts.focusedIds) : [];
                        const fCat = opts.focusedCatalogItem || null;
                        const items = Array.from(document.querySelectorAll('#catalogList .catalog-item')).map(el => ({
                            idx: Number(el.dataset.catIdx),
                            pinned: el.classList.contains('pinned'),
                            score: parseFloat((el.querySelector('.catalog-score')?.textContent || '').replace('+', '')),
                            label: (el.querySelector('.catalog-label')?.textContent || '').trim(),
                        }));
                        return {
                            drawerVisible: Boolean(drawer && !drawer.classList.contains('hidden')),
                            toggleActive: Boolean(toggleBtn && toggleBtn.classList.contains('active-higher')),
                            catalogDimAll: Boolean(opts.catalogDimAll),
                            focusedIds,
                            focusedCatalogId: fCat ? (fCat.id || null) : null,
                            focusedCatalogPatternId: fCat ? (fCat.pattern_id || null) : null,
                            items,
                        };
                    }"""
                )

            page.locator("#catalogToggleBtn").click()
            page.locator("#catalogDrawer").wait_for(state="visible", timeout=5000)
            two_raf(page)
            page.wait_for_timeout(200)
            cat_open = read_catalog_state()
            cat_scores = [it["score"] for it in cat_open["items"]]
            cat_mono = len(cat_scores) >= 2 and all(cat_scores[i] >= cat_scores[i + 1] for i in range(len(cat_scores) - 1))
            if (
                not cat_open["drawerVisible"]
                or not cat_open["toggleActive"]
                or not cat_open["catalogDimAll"]
                or not cat_mono
            ):
                fail("CatalogOpen", {"cat_open": cat_open, "cat_mono": cat_mono})

            park_mouse(page)
            screenshots.append({
                "file": take_docs_shot(page, "audit_v11_score_ranking_top.png"),
                "desc": f"默认关键度排行 Top3 + 右侧结构目录展开 ({top1_id})",
            })

            # Hover item 0 -> focusedIds contains item 0 id/pattern_id; move out -> global dim restored
            page.locator("#catalogList .catalog-item").nth(0).hover()
            two_raf(page)
            page.wait_for_timeout(150)
            cat_hover0 = read_catalog_state()
            hover0_ok = bool(cat_hover0["focusedIds"]) and (
                (cat_hover0["focusedCatalogId"] in cat_hover0["focusedIds"])
                or (cat_hover0["focusedCatalogPatternId"] in cat_hover0["focusedIds"])
            )
            park_mouse(page)
            two_raf(page)
            page.wait_for_timeout(150)
            cat_unhover = read_catalog_state()
            unhover_ok = cat_unhover["catalogDimAll"] and not cat_unhover["focusedIds"]

            # Click item 0 -> .pinned + persists after mouse leaves
            page.locator("#catalogList .catalog-item").nth(0).click()
            two_raf(page)
            page.wait_for_timeout(150)
            park_mouse(page)
            two_raf(page)
            page.wait_for_timeout(150)
            cat_pin0 = read_catalog_state()
            pin0_ok = (
                cat_pin0["items"][0]["pinned"]
                and not cat_pin0["items"][1]["pinned"]
                and bool(cat_pin0["focusedIds"])
                and (
                    (cat_pin0["focusedCatalogId"] in cat_pin0["focusedIds"])
                    or (cat_pin0["focusedCatalogPatternId"] in cat_pin0["focusedIds"])
                )
            )
            screenshots.append({
                "file": take_docs_shot(page, "audit_v11_catalog_focus.png"),
                "desc": f"结构目录单选固定高亮 ({top1_id} 第1项 .pinned)",
            })

            # Click item 1 -> switches .pinned from item 0 to item 1
            page.locator("#catalogList .catalog-item").nth(1).click()
            two_raf(page)
            page.wait_for_timeout(150)
            park_mouse(page)
            two_raf(page)
            page.wait_for_timeout(150)
            cat_pin1 = read_catalog_state()
            pin1_ok = (
                not cat_pin1["items"][0]["pinned"]
                and cat_pin1["items"][1]["pinned"]
                and bool(cat_pin1["focusedIds"])
                and (
                    (cat_pin1["focusedCatalogId"] in cat_pin1["focusedIds"])
                    or (cat_pin1["focusedCatalogPatternId"] in cat_pin1["focusedIds"])
                )
                and cat_pin1["focusedCatalogId"] != cat_pin0["focusedCatalogId"]
            )

            # Close drawer via #catalogCloseBtn -> normal chart restored
            page.locator("#catalogCloseBtn").click()
            two_raf(page)
            page.wait_for_timeout(150)
            cat_closed = read_catalog_state()
            closed_ok = (
                not cat_closed["drawerVisible"]
                and not cat_closed["toggleActive"]
                and not cat_closed["catalogDimAll"]
                and not cat_closed["focusedIds"]
                and not any(it["pinned"] for it in cat_closed["items"])
            )

            metrics["catalog_drawer"] = {
                "symbol": top1_id,
                "item_count": len(cat_open["items"]),
                "score_desc_monotone": cat_mono,
                "hover0_ok": hover0_ok,
                "unhover_ok": unhover_ok,
                "pin0_ok": pin0_ok,
                "pin1_ok": pin1_ok,
                "closed_ok": closed_ok,
                "item0_id": cat_pin0["focusedCatalogId"],
                "item1_id": cat_pin1["focusedCatalogId"],
            }
            if not (hover0_ok and unhover_ok and pin0_ok and pin1_ok and closed_ok):
                fail("CatalogDrawer", metrics["catalog_drawer"])

            # ---------- 9d. 30-day localStorage persistence (prefs + indicator + viewport) & reset ----------
            switch_board(page, "sector")
            page.locator("#sectorDedupBtn").click()
            page.wait_for_timeout(150)
            page.locator("#fundFlowSortBtn").click()
            page.wait_for_timeout(150)
            page.locator("#fundFlowPeriodBtn").click()
            page.locator('#fundFlowMenu .fund-flow-item[data-period="3d"]').click()
            page.wait_for_timeout(150)
            page.locator("#indicatorBtn").click()
            page.locator("#indicatorMenu").wait_for(state="visible", timeout=3000)
            page.locator('#indicatorMenu input[data-ind="boll"]').check()
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)

            # Zoom/pan chart to alter visible logical range and wait >400ms for 250ms debounce to flush
            pre_range = page.evaluate(
                """() => {
                    const ts = window.__auditChart.timeScale();
                    const r = ts.getVisibleLogicalRange();
                    const next = { from: r.from + 25, to: r.to - 12 };
                    ts.setVisibleLogicalRange(next);
                    return next;
                }"""
            )
            page.wait_for_timeout(450)

            page.reload(wait_until="load", timeout=30000)
            page.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(page)
            page.wait_for_timeout(450)

            persisted = page.evaluate(
                """() => {
                    const prefsRaw = localStorage.getItem('pa_alert_user_prefs_v1');
                    const vpRaw = localStorage.getItem('pa_alert_viewports_v1');
                    const prefs = prefsRaw ? JSON.parse(prefsRaw) : null;
                    const ts = window.__auditChart ? window.__auditChart.timeScale() : null;
                    const range = ts ? ts.getVisibleLogicalRange() : null;
                    const bollCb = document.querySelector('#indicatorMenu input[data-ind="boll"]');
                    return {
                        board: document.querySelector('#boardTabs .board-tab.active')?.dataset.board || null,
                        sectorDedup: Boolean(document.getElementById('sectorDedupBtn')?.classList.contains('active')),
                        sortBy: document.querySelector('#sortBar .sort-btn.active')?.dataset.sort || null,
                        fundFlowPeriod: prefs ? prefs.fundFlowPeriod : null,
                        bollChecked: Boolean(bollCb && bollCb.checked),
                        range: range ? { from: range.from, to: range.to } : null,
                        hasPrefs: Boolean(prefsRaw),
                        hasViewports: Boolean(vpRaw),
                    };
                }"""
            )
            range_restored = bool(
                persisted["range"]
                and abs(persisted["range"]["from"] - pre_range["from"]) < 1.5
                and abs(persisted["range"]["to"] - pre_range["to"]) < 1.5
            )

            # Reset via #resetUserPrefsBtn
            if page.locator("#layersMenu").get_attribute("class").find("hidden") >= 0:
                page.locator("#layersBtn").click()
                page.wait_for_timeout(150)
            page.locator("#resetUserPrefsBtn").click()
            page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
            page.wait_for_timeout(400)
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)

            after_reset = page.evaluate(
                """() => {
                    const rawPrefs = localStorage.getItem('pa_alert_user_prefs_v1');
                    return {
                        prefsParsed: rawPrefs ? JSON.parse(rawPrefs) : null,
                        viewportsKey: localStorage.getItem('pa_alert_viewports_v1'),
                        board: document.querySelector('#boardTabs .board-tab.active')?.dataset.board || null,
                        sortBy: document.querySelector('#sortBar .sort-btn.active')?.dataset.sort || null,
                        bollChecked: Boolean(document.querySelector('#indicatorMenu input[data-ind="boll"]')?.checked),
                    };
                }"""
            )
            switch_board(page, "sector")
            sector_dedup_after_reset = "active" in (page.locator("#sectorDedupBtn").get_attribute("class") or "").split()
            switch_board(page, "etf")

            metrics["user_prefs_persistence"] = {
                "pre_range": pre_range,
                "persisted": persisted,
                "range_restored": range_restored,
                "after_reset": after_reset,
                "sector_dedup_after_reset": sector_dedup_after_reset,
            }
            prefs_reset_ok = (after_reset["prefsParsed"] is None) or (
                after_reset["prefsParsed"].get("board") == "etf"
                and after_reset["prefsParsed"].get("sortBy") == "score"
                and after_reset["prefsParsed"].get("sectorDedup") is False
                and after_reset["prefsParsed"].get("fundFlowPeriod") == "1d"
                and not (after_reset["prefsParsed"].get("activeIndicators") or {}).get("boll")
            )
            if (
                persisted["board"] != "sector"
                or not persisted["sectorDedup"]
                or persisted["sortBy"] != "fund_flow"
                or persisted["fundFlowPeriod"] != "3d"
                or not persisted["bollChecked"]
                or not range_restored
                or not prefs_reset_ok
                or after_reset["viewportsKey"] is not None
                or after_reset["board"] != "etf"
                or after_reset["sortBy"] != "score"
                or after_reset["bollChecked"]
                or sector_dedup_after_reset
            ):
                fail("UserPrefsPersistence", metrics["user_prefs_persistence"])

            # ---------- 10. Reload -> SWR + IndexedDB hit across all 3 boards ----------
            mark = len(net)
            t_reload0 = time.perf_counter()
            page.reload(wait_until="load", timeout=30000)
            page.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            reload_first_paint_s = round(time.perf_counter() - t_reload0, 3)
            reload_cold_notice_hidden = page.locator("#coldStartNotice").is_hidden()
            page.wait_for_timeout(1500)
            reload_pill_hidden = page.locator("#cacheStatusPill").is_hidden()
            reload_cold_notice_hidden = reload_cold_notice_hidden and page.locator("#coldStartNotice").is_hidden()
            for sym in ["159309", "159131", "512170"]:
                select_symbol(page, sym)
            switch_board(page, "index")
            for sym in [str(it["id"]) for it in pool_index[:2]]:
                select_symbol(page, sym)
            switch_board(page, "sector")
            for sym in [str(it["id"]) for it in pool_sector[:2]]:
                select_symbol(page, sym)
            reload_reqs = [u.split("?")[0].replace(BASE_URL, "") for u in net[mark:]]
            bundle_reqs = net_since(mark, r"/data/bundle_(?:index|sector|etf)\.json")
            sym_reqs = net_since(mark, r"/data/symbols/[^/]+\.json")
            extra_idx_reqs = net_since(mark, r"/data/etf_extra_index\.json")
            metrics["reload_idb"] = {
                "reload_first_paint_s": reload_first_paint_s,
                "cache_pill_hidden": reload_pill_hidden,
                "cold_start_notice_hidden": reload_cold_notice_hidden,
                "bundle_requests": len(bundle_reqs),
                "symbols_requests": len(sym_reqs),
                "etf_extra_index_requests": len(extra_idx_reqs),
                "data_requests": sorted({u for u in reload_reqs if u.startswith("/data/")}),
            }
            if bundle_reqs or sym_reqs or not reload_pill_hidden or not reload_cold_notice_hidden:
                fail("ReloadIDB", metrics["reload_idb"])

            def attach_error_listeners(pg: Page) -> None:
                pg.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                pg.on("pageerror", lambda e: page_errors.append(str(e)))
                pg.on("requestfailed", lambda r: request_failures.append(f"{r.url}: {r.failure}"))
                pg.on("response", lambda r: http_errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)

            # ---------- 10b. Default ETF cold-start bundle order + real IDB flush on completion notice ----------
            ctx_etf_cold = browser.new_context(viewport={"width": 1600, "height": 1000})
            p_etf_cold = ctx_etf_cold.new_page()
            p_etf_cold.add_init_script(AUDIT_INIT_SCRIPT)
            attach_error_listeners(p_etf_cold)
            etf_bundle_order: list[str] = []
            bundle_rx = re.compile(r"/data/(bundle_(?:etf|sector|index)\.json)")
            p_etf_cold.on(
                "request",
                lambda r: etf_bundle_order.append(m.group(1))
                if (m := bundle_rx.search(r.url.split("?")[0]))
                else None,
            )
            p_etf_cold.goto(BASE_URL + "/", wait_until="load", timeout=30000)
            p_etf_cold.wait_for_function(
                "() => (document.getElementById('coldStartNoticeText')?.textContent || '').includes('本地缓存已完成')",
                timeout=90000,
            )
            idb_meta_on_finish = p_etf_cold.evaluate(JS_IDB_META_VALUES)
            ctx_etf_cold.close()
            etf_cold_ok = (
                bool(etf_bundle_order)
                and etf_bundle_order[0] == "bundle_etf.json"
                and idb_meta_on_finish.get("board_loaded_etf") is True
                and idb_meta_on_finish.get("board_loaded_sector") is True
                and idb_meta_on_finish.get("board_loaded_index") is True
            )
            metrics["cold_start_etf_order_and_flush"] = {
                "bundle_order": etf_bundle_order,
                "idb_meta_on_finish": idb_meta_on_finish,
            }
            if not etf_cold_ok:
                fail("ColdStartEtfOrder", metrics["cold_start_etf_order_and_flush"])

            # ---------- 10c. Restore sector board cold-start bundle order (bundle_sector.json first) ----------
            ctx_sec_cold = browser.new_context(viewport={"width": 1600, "height": 1000})
            p_sec_cold = ctx_sec_cold.new_page()
            p_sec_cold.add_init_script(AUDIT_INIT_SCRIPT)
            p_sec_cold.add_init_script(
                """
                if (!localStorage.getItem('pa_alert_user_prefs_v1')) {
                  localStorage.setItem('pa_alert_user_prefs_v1', JSON.stringify({
                    board: 'sector',
                    updatedAt: Date.now()
                  }));
                }
                """
            )
            attach_error_listeners(p_sec_cold)
            sec_bundle_order: list[str] = []
            p_sec_cold.on(
                "request",
                lambda r: sec_bundle_order.append(m.group(1))
                if (m := bundle_rx.search(r.url.split("?")[0]))
                else None,
            )
            p_sec_cold.goto(BASE_URL + "/", wait_until="load", timeout=30000)
            p_sec_cold.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            p_sec_cold.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            p_sec_cold.wait_for_function("() => true", timeout=5000)
            # Wait briefly until at least the first bundle request is recorded
            deadline_sec = time.time() + 15.0
            while not sec_bundle_order and time.time() < deadline_sec:
                p_sec_cold.wait_for_timeout(100)
            sec_active_board = p_sec_cold.locator("#boardTabs .board-tab.active").get_attribute("data-board")
            ctx_sec_cold.close()
            metrics["cold_start_sector_order"] = {
                "active_board": sec_active_board,
                "bundle_order": sec_bundle_order,
            }
            if (
                sec_active_board != "sector"
                or not sec_bundle_order
                or sec_bundle_order[0] != "bundle_sector.json"
            ):
                fail("ColdStartSectorOrder", metrics["cold_start_sector_order"])

            # ---------- 10d. Realistic high-frequency user stress test ----------
            switch_board(page, "etf")
            switch_timeframe(page, "1d")
            stress_picks = [str(it["id"]) for it in pool_etf[:8]]
            rapid_res = page.evaluate(
                """async (syms) => {
                    const gaps = [];
                    let prev = performance.now();
                    for (let i = 0; i < syms.length; i++) {
                        const el = document.querySelector(`.etf-item[data-symbol="${syms[i]}"]`);
                        if (!el) return { ok: false, reason: 'missing item ' + syms[i] };
                        el.scrollIntoView({ block: 'nearest' });
                        const now = performance.now();
                        if (i > 0) gaps.push(Math.round((now - prev) * 10) / 10);
                        prev = now;
                        el.click();
                        if (i < syms.length - 1) {
                            await new Promise(r => setTimeout(r, 15));
                        }
                    }
                    return { ok: true, gaps, lastSym: syms[syms.length - 1] };
                }""",
                stress_picks,
            )
            page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(page)
            page.wait_for_timeout(300)
            last_sym = stress_picks[-1]
            last_meta = pool_by_id[last_sym]
            exp_code = str(last_meta.get("code") or last_sym)
            exp_name = str(last_meta.get("name") or "")
            rapid_after = page.evaluate(
                """() => {
                    const loading = document.getElementById('chartLoading');
                    const active = document.querySelector('.etf-item.active');
                    return {
                        loadingHidden: Boolean(!loading || loading.classList.contains('hidden') || getComputedStyle(loading).display === 'none'),
                        activeSym: active ? active.dataset.symbol : null,
                        hdrName: (document.getElementById('hdrName')?.textContent || '').trim(),
                        hdrCode: (document.getElementById('hdrCode')?.textContent || '').trim(),
                        barsCount: (window.__auditBars || []).length,
                    };
                }"""
            )
            rapid_ok = (
                rapid_res.get("ok") is True
                and any(g < 40 for g in (rapid_res.get("gaps") or []))
                and rapid_after["loadingHidden"]
                and rapid_after["activeSym"] == last_sym
                and rapid_after["hdrCode"] == exp_code
                and rapid_after["hdrName"] == exp_name
                and rapid_after["barsCount"] > 0
            )
            if not rapid_ok:
                fail("StressRapidClick", {"rapid_res": rapid_res, "rapid_after": rapid_after, "exp_code": exp_code, "exp_name": exp_name})

            # Rapid timeframe cycling: 1M / 1w / 1d / 1h -> 1d
            for tf in ("1M", "1w", "1d", "1h", "1d"):
                page.locator(f'#tfSwitcher .tf-btn[data-tf="{tf}"]').click()
                page.wait_for_timeout(50)
            page.wait_for_function("document.querySelector('#tfSwitcher .tf-btn.active')?.dataset.tf === '1d'", timeout=5000)
            page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)

            # Rapid board cycling: ETF -> sector -> index -> ETF
            for b in ("sector", "index", "etf"):
                page.locator(f'#boardTabs .board-tab[data-board="{b}"]').click()
                page.wait_for_timeout(80)
            page.wait_for_function("document.querySelector('#boardTabs .board-tab.active')?.dataset.board === 'etf'", timeout=5000)
            page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)

            # Toggle 大周期, 结构目录, 净流入 ▾
            page.locator("#higherTfBtn").click()
            page.wait_for_timeout(80)
            page.locator("#higherTfBtn").click()
            page.wait_for_timeout(80)

            page.locator("#catalogToggleBtn").click()
            page.locator("#catalogDrawer").wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(80)
            page.locator("#catalogCloseBtn").click()
            page.wait_for_timeout(80)

            # Sector board: toggle 净流入 ▾, 去重 & 流出背离, then restore
            switch_board(page, "sector")
            page.locator("#fundFlowPeriodBtn").click()
            page.locator('#fundFlowMenu .fund-flow-item[data-period="3d"]').click()
            page.wait_for_timeout(80)
            page.locator("#fundFlowPeriodBtn").click()
            page.locator('#fundFlowMenu .fund-flow-item[data-period="1d"]').click()
            page.wait_for_timeout(80)

            page.locator("#sectorDedupBtn").click()
            page.wait_for_timeout(80)
            page.locator("#sectorDistBtn").click()
            page.wait_for_timeout(80)
            page.locator("#sectorDistBtn").click()
            page.wait_for_timeout(80)
            page.locator("#sectorDedupBtn").click()
            page.wait_for_timeout(80)

            # Sector -> 关联ETF jump
            best_etf_sym = next((str(it["id"]) for it in pool_sector if it.get("best_etf")), None)
            if not best_etf_sym:
                fail("StressBestEtf", "no sector item with best_etf found")
            else:
                select_symbol(page, best_etf_sym, use_search=False)
                page.locator("#bestEtfBtn").wait_for(state="visible", timeout=5000)
                page.locator("#bestEtfBtn").click()
                page.wait_for_function(
                    "document.querySelector('#boardTabs .board-tab.active')?.dataset.board === 'etf'",
                    timeout=8000,
                )
                page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)

            # 518880 -> 原K线 jump
            switch_board(page, "etf")
            select_symbol(page, "518880")
            page.locator("#underlyingBtn").wait_for(state="visible", timeout=5000)
            page.locator("#underlyingBtn").click()
            page.wait_for_function(
                "document.querySelector('#boardTabs .board-tab.active')?.dataset.board === 'index'",
                timeout=8000,
            )
            page.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
            stress_final_board = page.locator("#boardTabs .board-tab.active").get_attribute("data-board")
            switch_board(page, "etf")

            metrics["stress_user_flow"] = {
                "rapid_click_8": {
                    "gaps_ms": rapid_res.get("gaps"),
                    "last_sym": last_sym,
                    "after": rapid_after,
                },
                "best_etf_jump_from": best_etf_sym,
                "518880_underlying_jumped_to_board": stress_final_board,
                "console_errors": len(console_errors),
                "page_errors": len(page_errors),
                "request_failures": len(request_failures),
                "http_errors": len(http_errors),
            }

            # ---------- 11. PWA manifest + Mobile Landscape & Portrait ----------
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"{BASE_URL}/manifest.webmanifest", timeout=5.0) as resp:
                mf_status = resp.status
                mf_json = json.loads(resp.read().decode("utf-8"))
            metrics["pwa_manifest"] = {
                "status": mf_status,
                "orientation": mf_json.get("orientation"),
                "display": mf_json.get("display"),
            }
            if (
                mf_status != 200
                or mf_json.get("orientation") != "landscape"
                or mf_json.get("display") != "standalone"
            ):
                fail("PWAManifest", metrics["pwa_manifest"])

            # 11a. Mobile Landscape (844x390, touch + mobile)
            ctx_land = browser.new_context(viewport={"width": 844, "height": 390}, has_touch=True, is_mobile=True)
            m_land = ctx_land.new_page()
            m_land.add_init_script(AUDIT_INIT_SCRIPT)
            attach_error_listeners(m_land)
            m_land.goto(BASE_URL, wait_until="load", timeout=30000)
            m_land.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            m_land.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(m_land)
            m_land.wait_for_timeout(400)

            land_layout = m_land.evaluate(
                """() => {
                    const sb = document.querySelector('.sidebar-left');
                    const cc = document.getElementById('chartContainer');
                    const tb = document.querySelector('.topbar');
                    const fsBtn = document.getElementById('landscapeFullscreenBtn');
                    const dt = document.querySelector('.drawing-toolbar');
                    const sbRect = sb ? sb.getBoundingClientRect() : null;
                    const ccRect = cc ? cc.getBoundingClientRect() : null;
                    const tbRect = tb ? tb.getBoundingClientRect() : null;
                    return {
                        sidebarVisible: Boolean(sbRect && sbRect.width > 0 && sbRect.height > 0),
                        sidebarW: sbRect ? Math.round(sbRect.width) : 0,
                        chartW: ccRect ? Math.round(ccRect.width) : 0,
                        docScrollW: document.documentElement.scrollWidth,
                        topbarH: tbRect ? Math.round(tbRect.height) : 0,
                        fsBtnVisible: Boolean(fsBtn && getComputedStyle(fsBtn).display !== 'none' && fsBtn.getBoundingClientRect().width > 0),
                        drawingToolbarHidden: Boolean(!dt || getComputedStyle(dt).display === 'none'),
                    };
                }"""
            )
            m_land.locator("#catalogToggleBtn").click()
            m_land.locator("#catalogDrawer").wait_for(state="visible", timeout=5000)
            two_raf(m_land)
            m_land.locator("#catalogList .catalog-item").nth(0).click()
            two_raf(m_land)
            m_land.wait_for_timeout(150)
            land_cat = m_land.evaluate(
                """() => {
                    const tp = window.__auditTpPrim;
                    const opts = tp && tp._opts ? tp._opts : {};
                    const item0 = document.querySelector('#catalogList .catalog-item[data-cat-idx="0"]');
                    return {
                        pinned: Boolean(item0 && item0.classList.contains('pinned')),
                        catalogDimAll: Boolean(opts.catalogDimAll),
                    };
                }"""
            )
            m_land.locator("#catalogCloseBtn").click()
            two_raf(m_land)
            m_land.wait_for_timeout(200)
            screenshots.append({
                "file": take_docs_shot(m_land, "audit_v12_mobile_landscape.png"),
                "desc": "手机横屏 (844x390) 常驻窄榜单 + 紧凑顶栏 + 大视野主图",
            })
            switch_board(m_land, "sector")
            two_raf(m_land)
            m_land.wait_for_timeout(200)
            land_sector = m_land.evaluate(
                """() => {
                    const tb = document.getElementById('sectorToolsBar');
                    const cf = document.getElementById('categoryFilters');
                    const dedup = document.getElementById('sectorDedupBtn');
                    const acc = document.getElementById('sectorAccBtn');
                    const dist = document.getElementById('sectorDistBtn');
                    const btn1h = document.querySelector('#tfSwitcher .tf-btn[data-tf="1h"]');
                    return {
                        docScrollW: document.documentElement.scrollWidth,
                        sectorToolsRemoved: !tb,
                        unifiedFiltersVisible: Boolean(
                            cf && dedup && acc && dist
                            && cf.contains(dedup) && cf.contains(acc) && cf.contains(dist)
                            && dedup.getBoundingClientRect().height > 0
                        ),
                        btn1hHidden: Boolean(btn1h && (btn1h.classList.contains('hidden') || getComputedStyle(btn1h).display === 'none')),
                    };
                }"""
            )
            ctx_land.close()
            metrics["mobile_landscape"] = {**land_layout, "catalog": land_cat, "sector": land_sector}
            if (
                not land_layout["sidebarVisible"]
                or not (150 <= land_layout["sidebarW"] <= 190)
                or land_layout["chartW"] < 580
                or land_layout["docScrollW"] > 844
                or land_layout["topbarH"] > 42
                or not land_layout["fsBtnVisible"]
                or not land_layout["drawingToolbarHidden"]
                or not land_cat["pinned"]
                or not land_cat["catalogDimAll"]
                or land_sector["docScrollW"] > 844
                or not land_sector["sectorToolsRemoved"]
                or not land_sector["unifiedFiltersVisible"]
                or not land_sector["btn1hHidden"]
            ):
                fail("MobileLandscape", metrics["mobile_landscape"])

            # 11b. Mobile Portrait (390x844, touch + mobile)
            ctx_port = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
            m_port = ctx_port.new_page()
            m_port.add_init_script(AUDIT_INIT_SCRIPT)
            attach_error_listeners(m_port)
            m_port.goto(BASE_URL, wait_until="load", timeout=30000)
            m_port.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(m_port)
            m_port.wait_for_timeout(400)

            port_init = m_port.evaluate(
                """() => {
                    const ws = document.getElementById('workspace');
                    const hint = document.getElementById('mobilePortraitHint');
                    const btn = document.getElementById('portraitEnterLandscapeBtn');
                    const cc = document.getElementById('chartContainer');
                    const active = document.querySelector('.etf-item.active');
                    return {
                        hintVisible: Boolean(hint && !hint.classList.contains('hidden') && hint.getBoundingClientRect().height > 0),
                        hintBtnText: btn ? btn.textContent.trim() : '',
                        sidebarCollapsed: Boolean(ws && ws.classList.contains('sidebar-collapsed')),
                        chartW: cc ? Math.round(cc.getBoundingClientRect().width) : 0,
                        initialSymbol: active ? active.dataset.symbol : null,
                    };
                }"""
            )
            screenshots.append({
                "file": take_docs_shot(m_port, "audit_v12_mobile_portrait.png"),
                "desc": "手机竖屏 (390x844) 默认收起榜单 + 顶部一键横屏全屏引导条",
            })
            m_port.locator("#sidebarToggleBtn").click()
            m_port.locator(".etf-item").first.wait_for(state="visible", timeout=5000)
            two_raf(m_port)
            m_port.wait_for_timeout(200)
            # Pick a different ETF from the floating drawer
            m_port.locator(".etf-item:not(.active)").first.click()
            m_port.locator("#chartLoading").wait_for(state="hidden", timeout=10000)
            two_raf(m_port)
            m_port.wait_for_timeout(300)
            port_after = m_port.evaluate(
                """() => {
                    const ws = document.getElementById('workspace');
                    const active = document.querySelector('.etf-item.active');
                    return {
                        sidebarCollapsedAfterPick: Boolean(ws && ws.classList.contains('sidebar-collapsed')),
                        newSymbol: active ? active.dataset.symbol : null,
                    };
                }"""
            )
            ctx_port.close()
            metrics["mobile_portrait"] = {**port_init, **port_after}
            if (
                not port_init["hintVisible"]
                or "一键横屏全屏" not in port_init["hintBtnText"]
                or not port_init["sidebarCollapsed"]
                or port_init["chartW"] < 350
                or not port_after["sidebarCollapsedAfterPick"]
                or not port_after["newSymbol"]
                or port_after["newSymbol"] == port_init["initialSymbol"]
            ):
                fail("MobilePortrait", metrics["mobile_portrait"])

            # ---------- 12. AI Agent Clean Mode URL (?board=etf&symbol=588000&tf=1d&higher_tf=1&clean=1) ----------
            ctx_clean = browser.new_context(viewport={"width": 1600, "height": 1000})
            clean_page = ctx_clean.new_page()
            clean_page.add_init_script(AUDIT_INIT_SCRIPT)
            attach_error_listeners(clean_page)

            # Seed sentinel localStorage user prefs on origin before opening clean URL
            clean_page.goto(f"{BASE_URL}/llms.txt", wait_until="load", timeout=15000)
            sentinel_prefs = clean_page.evaluate(
                """() => {
                    const sentinel = JSON.stringify({
                        version: 1,
                        updatedAt: Date.now(),
                        board: 'sector',
                        selectedSymbol: '881155',
                        timeframe: '1w',
                        showHigherTf: false
                    });
                    localStorage.setItem('pa_alert_user_prefs_v1', sentinel);
                    return localStorage.getItem('pa_alert_user_prefs_v1');
                }"""
            )

            err_snap = (len(console_errors), len(page_errors), len(request_failures), len(http_errors))
            clean_page.goto(
                f"{BASE_URL}/?board=etf&symbol=588000&tf=1d&higher_tf=1&clean=1",
                wait_until="load",
                timeout=30000,
            )
            clean_page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(clean_page)
            clean_page.wait_for_timeout(400)

            clean_state = clean_page.evaluate(
                """() => {
                    const sb = document.querySelector('.sidebar-left');
                    const sbRect = sb ? sb.getBoundingClientRect() : null;
                    const cc = document.getElementById('chartContainer');
                    const ccRect = cc ? cc.getBoundingClientRect() : null;
                    const codeEl = document.getElementById('hdrCode');
                    const activeTfBtn = document.querySelector('#tfSwitcher .tf-btn.active');
                    return {
                        hasCleanClass: document.body.classList.contains('agent-clean-mode'),
                        sidebarHidden: Boolean(
                            !sb || getComputedStyle(sb).display === 'none' || !sbRect || sbRect.width === 0
                        ),
                        symbolCode: codeEl ? codeEl.textContent.trim() : '',
                        activeTf: activeTfBtn ? activeTfBtn.dataset.tf : null,
                        barsCount: Array.isArray(window.__auditBars) ? window.__auditBars.length : 0,
                        chartW: ccRect ? Math.round(ccRect.width) : 0,
                        chartH: ccRect ? Math.round(ccRect.height) : 0,
                        prefsAfter: localStorage.getItem('pa_alert_user_prefs_v1'),
                    };
                }"""
            )
            ctx_clean.close()

            clean_err_delta = (
                len(console_errors) - err_snap[0],
                len(page_errors) - err_snap[1],
                len(request_failures) - err_snap[2],
                len(http_errors) - err_snap[3],
            )
            before_obj = {k: v for k, v in json.loads(sentinel_prefs).items() if k != "updatedAt"}
            after_obj = (
                {k: v for k, v in json.loads(clean_state["prefsAfter"]).items() if k != "updatedAt"}
                if clean_state["prefsAfter"]
                else None
            )
            prefs_preserved = before_obj == after_obj
            metrics["agent_clean_mode"] = {
                **clean_state,
                "sentinelPrefs": sentinel_prefs,
                "prefsPreserved": prefs_preserved,
                "errorDelta": clean_err_delta,
            }
            if (
                not clean_state["hasCleanClass"]
                or not clean_state["sidebarHidden"]
                or "588000" not in clean_state["symbolCode"]
                or clean_state["activeTf"] != "1d"
                or clean_state["barsCount"] <= 0
                or clean_state["chartW"] < 1200
                or clean_state["chartH"] < 500
                or not prefs_preserved
                or any(x > 0 for x in clean_err_delta)
            ):
                fail("AgentCleanMode", metrics["agent_clean_mode"])

            # ---------- 13. Personal Star Favorites (30-day localStorage) ----------
            ctx_fav = browser.new_context(viewport={"width": 1600, "height": 1000})
            fav_page = ctx_fav.new_page()
            fav_page.add_init_script(AUDIT_INIT_SCRIPT)
            attach_error_listeners(fav_page)
            fav_page.goto(BASE_URL, wait_until="load", timeout=30000)
            fav_page.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            fav_page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(fav_page)

            # 13a. Initial state: 收藏 (0) + tooltip mentions 30 / localStorage / 他人
            fav_init = fav_page.evaluate(
                """() => {
                    const cf = document.getElementById('categoryFilters');
                    const btn = document.getElementById('todayRecBtn');
                    const hdrStar = document.getElementById('hdrStarBtn');
                    return {
                        inCategoryFilters: Boolean(cf && btn && cf.contains(btn)),
                        btnText: btn ? btn.textContent.trim() : '',
                        btnTitle: btn ? (btn.title || '') : '',
                        hasHdrStar: Boolean(hdrStar),
                    };
                }"""
            )

            # 13a2. Click #hdrStarBtn directly twice -> 收藏 (0) -> 收藏 (1) -> 收藏 (0)
            fav_page.locator("#hdrStarBtn").click()
            two_raf(fav_page)
            fav_hdr_on = fav_page.evaluate(
                """() => {
                    const btn = document.getElementById('todayRecBtn');
                    const hdrStar = document.getElementById('hdrStarBtn');
                    return {
                        btnText: btn ? btn.textContent.trim() : '',
                        hdrText: hdrStar ? hdrStar.textContent.trim() : '',
                        hdrStarred: Boolean(hdrStar && hdrStar.classList.contains('starred')),
                    };
                }"""
            )
            fav_page.locator("#hdrStarBtn").click()
            two_raf(fav_page)
            fav_hdr_off = fav_page.evaluate(
                """() => {
                    const btn = document.getElementById('todayRecBtn');
                    const hdrStar = document.getElementById('hdrStarBtn');
                    return {
                        btnText: btn ? btn.textContent.trim() : '',
                        hdrText: hdrStar ? hdrStar.textContent.trim() : '',
                        hdrStarred: Boolean(hdrStar && hdrStar.classList.contains('starred')),
                    };
                }"""
            )

            # 13b. Click first row's star button -> should become 收藏 (1) without switching chart
            first_sym = fav_page.locator("#etfList .etf-item").first.get_attribute("data-symbol")
            fav_page.locator("#etfList .etf-item .star-btn").first.click()
            two_raf(fav_page)
            fav_after_star = fav_page.evaluate(
                """() => {
                    const btn = document.getElementById('todayRecBtn');
                    const firstStar = document.querySelector('#etfList .etf-item .star-btn');
                    const raw = window.localStorage.getItem('pa_alert_starred_v1');
                    return {
                        btnText: btn ? btn.textContent.trim() : '',
                        firstStarText: firstStar ? firstStar.textContent.trim() : '',
                        firstStarred: Boolean(firstStar && firstStar.classList.contains('starred')),
                        stored: raw ? JSON.parse(raw) : null,
                    };
                }"""
            )

            # 13c. Click 收藏 (1) filter -> shows .fav-cache-bar and only starred item
            fav_page.locator("#todayRecBtn").click()
            two_raf(fav_page)
            fav_filtered = fav_page.evaluate(
                """() => {
                    const btn = document.getElementById('todayRecBtn');
                    const bar = document.querySelector('#etfList .fav-cache-bar');
                    const rows = Array.from(document.querySelectorAll('#etfList .etf-item'));
                    return {
                        btnActive: Boolean(btn && btn.classList.contains('active')),
                        barVisible: Boolean(bar && getComputedStyle(bar).display !== 'none' && bar.getBoundingClientRect().height > 0),
                        barText: bar ? bar.textContent.trim() : '',
                        syms: rows.map(r => r.dataset.symbol),
                    };
                }"""
            )

            # 13d. Reload page -> localStorage persists 收藏 (1)
            fav_page.reload(wait_until="load", timeout=30000)
            fav_page.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            fav_page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(fav_page)
            fav_after_reload = fav_page.evaluate(
                """() => {
                    const btn = document.getElementById('todayRecBtn');
                    const bar = document.querySelector('#etfList .fav-cache-bar');
                    return {
                        btnText: btn ? btn.textContent.trim() : '',
                        btnActive: Boolean(btn && btn.classList.contains('active')),
                        barVisible: Boolean(bar && getComputedStyle(bar).display !== 'none'),
                    };
                }"""
            )

            # 13e. Click 清空 -> restores 收藏 (0) and shows empty hint
            fav_page.locator("#clearFavBoardBtn").click()
            two_raf(fav_page)
            fav_after_clear = fav_page.evaluate(
                """() => {
                    const btn = document.getElementById('todayRecBtn');
                    const rows = document.querySelectorAll('#etfList .etf-item');
                    const hint = document.querySelector('#etfList .rec-gap-hint');
                    return {
                        btnText: btn ? btn.textContent.trim() : '',
                        rowCount: rows.length,
                        hintVisible: Boolean(hint && getComputedStyle(hint).display !== 'none' && hint.getBoundingClientRect().height > 0),
                    };
                }"""
            )
            ctx_fav.close()

            metrics["star_favorites"] = {
                "init": fav_init,
                "hdr_on": fav_hdr_on,
                "hdr_off": fav_hdr_off,
                "after_star": fav_after_star,
                "filtered": fav_filtered,
                "after_reload": fav_after_reload,
                "after_clear": fav_after_clear,
            }
            if (
                not fav_init["inCategoryFilters"]
                or fav_init["btnText"] != "收藏 (0)"
                or "30" not in fav_init["btnTitle"]
                or "localStorage" not in fav_init["btnTitle"]
                or "他人" not in fav_init["btnTitle"]
                or not fav_init["hasHdrStar"]
                or fav_hdr_on["btnText"] != "收藏 (1)"
                or fav_hdr_on["hdrText"] != "★"
                or not fav_hdr_on["hdrStarred"]
                or fav_hdr_off["btnText"] != "收藏 (0)"
                or fav_hdr_off["hdrText"] != "☆"
                or fav_hdr_off["hdrStarred"]
                or fav_after_star["btnText"] != "收藏 (1)"
                or fav_after_star["firstStarText"] != "★"
                or not fav_after_star["firstStarred"]
                or not fav_filtered["btnActive"]
                or not fav_filtered["barVisible"]
                or fav_filtered["syms"] != [first_sym]
                or fav_after_reload["btnText"] != "收藏 (1)"
                or fav_after_clear["btnText"] != "收藏 (0)"
                or fav_after_clear["rowCount"] != 0
                or not fav_after_clear["hintVisible"]
            ):
                fail("StarFavorites", metrics["star_favorites"])

            # ---------- 14. Silent Auto-Refresh Poller ----------
            ctx_auto = browser.new_context(viewport={"width": 1600, "height": 1000})
            auto_page = ctx_auto.new_page()
            auto_page.add_init_script(AUDIT_INIT_SCRIPT)
            attach_error_listeners(auto_page)
            auto_page.goto(BASE_URL, wait_until="load", timeout=30000)
            auto_page.locator(".etf-item").first.wait_for(state="visible", timeout=15000)
            auto_page.locator("#chartLoading").wait_for(state="hidden", timeout=15000)
            two_raf(auto_page)

            before_badge = auto_page.locator("#snapshotStatusBadge").inner_text().strip()
            updated_report = dict(report)
            updated_report["data_version"] = f"{report.get('data_version') or 'v'}-auto-1500"
            updated_report["update_mode"] = "intraday"
            updated_report["snapshot_slot"] = "15:00"
            updated_body = json.dumps(updated_report, ensure_ascii=False)

            auto_page.route(
                "**/data/latest_report.json*",
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=updated_body,
                ),
            )
            err_snap_auto = (len(console_errors), len(page_errors), len(request_failures), len(http_errors))
            auto_triggered = auto_page.evaluate("() => window.__paCheckRemoteUpdate()")
            auto_page.wait_for_function(
                "() => (document.getElementById('snapshotStatusBadge')?.textContent || '').includes('15:00')",
                timeout=10000,
            )
            two_raf(auto_page)
            after_badge = auto_page.locator("#snapshotStatusBadge").inner_text().strip()
            toast_text = auto_page.locator("#toast").inner_text().strip()
            auto_page.unroute("**/data/latest_report.json*")
            ctx_auto.close()

            auto_err_delta = (
                len(console_errors) - err_snap_auto[0],
                len(page_errors) - err_snap_auto[1],
                len(request_failures) - err_snap_auto[2],
                len(http_errors) - err_snap_auto[3],
            )
            metrics["auto_refresh"] = {
                "triggered": bool(auto_triggered),
                "beforeBadge": before_badge,
                "afterBadge": after_badge,
                "toastText": toast_text,
                "errorDelta": auto_err_delta,
            }
            if (
                not auto_triggered
                or "15:00" not in after_badge
                or "已自动同步最新数据" not in toast_text
                or any(x > 0 for x in auto_err_delta)
            ):
                fail("AutoRefresh", metrics["auto_refresh"])

            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    if console_errors:
        fail("Errors", f"console_errors={len(console_errors)}: {console_errors[:5]}")
    if page_errors:
        fail("Errors", f"page_errors={len(page_errors)}: {page_errors[:5]}")
    if request_failures:
        fail("Errors", f"request_failures={len(request_failures)}: {request_failures[:5]}")
    if http_errors:
        fail("Errors", f"http_errors={len(http_errors)}: {http_errors[:5]}")

    return {
        "passed": not failures,
        "console_errors": len(console_errors),
        "page_errors": len(page_errors),
        "request_failures": len(request_failures),
        "http_errors": len(http_errors),
        "metrics": metrics,
        "failures": failures,
        "screenshots": screenshots,
    }


if __name__ == "__main__":
    result = run_audit()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["passed"] else 1)
