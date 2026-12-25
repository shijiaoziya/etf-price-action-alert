"""Horizontal S/R, trendlines, classic chart patterns (M/W/H&S), and trend-leg Fibonacci + leg VP POC."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from src.price_action.swings import SwingPoint, extract_recent_k_swings, format_bar_time, to_unix_ts
from src.price_action.volume_profile import compute_leg_vp_poc

# 2026-12-12: every reversal pattern (M/W, triple, H&S) must be >= 2.0 * ATR tall to be drawn.
CLASSIC_MIN_HEIGHT_ATR = 2.0
# 2026-12-21: 因果去迎合定案——所有趋势线、水平多触位与几何轨道斜率 100% 由严格早于最新一根 K 线 (n-1)
# 的历史已确认拐点锁定，绝不迎合最新收盘价，也不因最新一根破位而删除历史斜线。


def detect_horizontal_sr(
    df: pd.DataFrame,
    atr: pd.Series,
    swing_highs: list[SwingPoint],
    swing_lows: list[SwingPoint],
    pivots: list[SwingPoint],
    timeframe: str,
    recent_k: int = 5,
    max_levels: int = 5,
    fib_leg: dict | None = None,
) -> list[dict]:
    """Detect 3 precision horizontal S/R types:

    A. multi_touch_sr: micro-band (<= 0.55*ATR) of >=2 swings with strict hold/fakeout touches
       and anti-pierce filtering (body_cross < 2, side_flip <= 1).
    B. prior_trend_high / prior_trend_low: exact endpoints from fib_leg.
    C. recent_prior_high / recent_prior_low: most prominent swing high/low within recent 60 bars (30 for 1w).
    Deduplicated within 0.6*ATR by priority: multi_touch_sr > prior_trend_* > recent_prior_*.
    """
    if df.empty:
        return []

    n = len(df)
    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    mean_atr = max(float(np.nanmean(atr_arr)) if len(atr_arr) else 0.0, 1e-6)
    latest_close = float(closes[-1])
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    latest_ts = ts_arr[-1]

    # Deduplicate all confirmed historical swing points (< n - 1) by bar index, keeping highest prominence
    by_idx: dict[int, SwingPoint] = {}
    for pt in swing_highs + swing_lows + pivots:
        if not pt.confirmed or pt.index >= n - 1:
            continue
        prev = by_idx.get(pt.index)
        if prev is None or pt.prominence_atr > prev.prominence_atr:
            by_idx[pt.index] = pt
    all_swings = sorted(by_idx.values(), key=lambda p: p.price)

    # --- A. Multi-touch / fakeout / role-reversal horizontal bands (<= 0.55 * mean_atr) ---
    band_tol = 0.55 * mean_atr
    clusters: list[list[SwingPoint]] = []
    for pt in all_swings:
        if not clusters:
            clusters.append([pt])
            continue
        cur_min = min(p.price for p in clusters[-1])
        if pt.price - cur_min <= band_tol:
            clusters[-1].append(pt)
        else:
            clusters.append([pt])

    multi_touch_cands: list[dict] = []
    for cl in clusters:
        if len(cl) < 2:
            continue
        band_low = float(min(p.price for p in cl))
        band_high = float(max(p.price for p in cl))
        level_price = 0.5 * (band_low + band_high)
        cl_indices = {p.index for p in cl}

        raw_touches: list[tuple[int, float, str, float, bool, bool]] = []
        for i in range(n - 1):
            loc_atr = float(atr_arr[i]) if np.isfinite(atr_arr[i]) and atr_arr[i] > 0 else mean_atr
            loc_atr = max(loc_atr, 1e-6)

            is_res_touch = (
                lows[i] < band_high
                and highs[i] >= band_low - 0.35 * loc_atr
                and highs[i] <= band_high + 0.45 * loc_atr
                and closes[i] <= band_high + 0.10 * loc_atr
                and opens[i] <= band_high + 0.15 * loc_atr
            )
            is_sup_touch = (
                highs[i] > band_low
                and lows[i] <= band_high + 0.35 * loc_atr
                and lows[i] >= band_low - 0.45 * loc_atr
                and closes[i] >= band_low - 0.10 * loc_atr
                and opens[i] >= band_low - 0.15 * loc_atr
            )
            if not is_res_touch and not is_sup_touch:
                continue

            is_loc_h = (i == 0 or highs[i] >= highs[i - 1]) and (i == n - 1 or highs[i] >= highs[i + 1])
            is_loc_l = (i == 0 or lows[i] <= lows[i - 1]) and (i == n - 1 or lows[i] <= lows[i + 1])
            err_h = abs(float(highs[i]) - level_price)
            err_l = abs(float(lows[i]) - level_price)

            if is_res_touch and is_sup_touch:
                if is_loc_h and not is_loc_l:
                    t_kind, t_val, err, is_loc = "high", float(highs[i]), err_h, True
                elif is_loc_l and not is_loc_h:
                    t_kind, t_val, err, is_loc = "low", float(lows[i]), err_l, True
                elif err_h <= err_l:
                    t_kind, t_val, err, is_loc = "high", float(highs[i]), err_h, is_loc_h
                else:
                    t_kind, t_val, err, is_loc = "low", float(lows[i]), err_l, is_loc_l
            elif is_res_touch:
                t_kind, t_val, err, is_loc = "high", float(highs[i]), err_h, is_loc_h
            else:
                t_kind, t_val, err, is_loc = "low", float(lows[i]), err_l, is_loc_l

            raw_touches.append((i, t_val, t_kind, err, is_loc, i in cl_indices))

        # NMS with >= 4 bars spacing: swing cluster member first, then local extreme, then closest error
        raw_touches.sort(key=lambda c: (not c[5], not c[4], c[3], c[0]))
        chosen: list[tuple[int, float, str]] = []
        for i, t_val, t_kind, _err, _is_loc, _is_sw in raw_touches:
            if any(abs(i - c_idx) < 4 for c_idx, _, _ in chosen):
                continue
            chosen.append((i, t_val, t_kind))

        if len(chosen) < 2:
            continue
        chosen.sort(key=lambda c: c[0])

        # Anti-pierce & side-flip validation from first touch to latest bar
        first_idx = chosen[0][0]
        body_cross_cnt = 0
        side_flip_cnt = 0
        last_side = 0
        for i in range(first_idx, n):
            loc_atr = float(atr_arr[i]) if np.isfinite(atr_arr[i]) and atr_arr[i] > 0 else mean_atr
            loc_atr = max(loc_atr, 1e-6)
            zone_lo = band_low - 0.15 * loc_atr
            zone_hi = band_high + 0.15 * loc_atr
            body_lo = min(float(opens[i]), float(closes[i]))
            body_hi = max(float(opens[i]), float(closes[i]))
            if body_lo < zone_lo and body_hi > zone_hi:
                body_cross_cnt += 1

            c_val = float(closes[i])
            cur_side = 1 if c_val > zone_hi else (-1 if c_val < zone_lo else 0)
            if cur_side != 0:
                if last_side != 0 and cur_side != last_side:
                    side_flip_cnt += 1
                last_side = cur_side

        if body_cross_cnt >= 2 or side_flip_cnt > 1:
            continue

        high_cnt = sum(1 for _, _, tk in chosen if tk == "high")
        low_cnt = sum(1 for _, _, tk in chosen if tk == "low")
        if side_flip_cnt == 1:
            label = "顶底互换带"
        elif high_cnt >= low_cnt:
            label = "多次试探阻力带"
        else:
            label = "多次试探支撑带"

        pts = [
            {
                "time": times[i],
                "ts": int(ts_arr[i]),
                "price": round(float(t_val), 4),
                "touch_kind": tk,
            }
            for i, t_val, tk in chosen
        ]
        latest_idx = chosen[-1][0]
        recency = 0.4 + 0.6 * (latest_idx / max(1, n - 1))
        clean_score = len(pts) * recency - 0.5 * body_cross_cnt - 0.5 * side_flip_cnt
        role = "resistance" if level_price > latest_close else "support"
        multi_touch_cands.append(
            {
                "tier": 3,
                "score": clean_score,
                "subtype": "multi_touch_sr",
                "label": label,
                "role": role,
                "touches": len(pts),
                "price_ref": round(level_price, 4),
                "price_low": round(band_low, 4),
                "price_high": round(band_high, 4),
                "start_time": pts[0]["time"],
                "start_ts": pts[0]["ts"],
                "points": pts,
            }
        )

    multi_touch_cands.sort(key=lambda c: c["score"], reverse=True)
    # 2026-12-25: 定案——使用 min(mean_atr, latest_atr) 作为水平位去重容差基准，防止历史高波动拉大容差吞掉当前低位附近的真实前低
    latest_atr = max(
        float(atr_arr[-1]) if len(atr_arr) and np.isfinite(atr_arr[-1]) and atr_arr[-1] > 0 else mean_atr,
        1e-6,
    )
    # Keep cleanest 2~3 multi-touch bands (deduplicated within 0.6 * min(mean_atr, latest_atr))
    dedup_tol = 0.6 * min(mean_atr, latest_atr)
    selected: list[dict] = []
    for cand in multi_touch_cands:
        if len(selected) >= 3:
            break
        if any(abs(cand["price_ref"] - s["price_ref"]) < dedup_tol for s in selected):
            continue
        selected.append(cand)

    # --- B. Prior trend high & low from fib_leg ---
    prior_trend_cands: list[dict] = []
    if isinstance(fib_leg, dict) and fib_leg.get("start_time") and fib_leg.get("end_time"):
        is_up = fib_leg.get("direction") == "up"
        endpoints = [
            (
                "prior_trend_low" if is_up else "prior_trend_high",
                "上段趋势低点" if is_up else "上段趋势高点",
                "low" if is_up else "high",
                str(fib_leg["start_time"]),
                int(fib_leg["start_ts"]),
                float(fib_leg["start_price"]),
            ),
            (
                "prior_trend_high" if is_up else "prior_trend_low",
                "上段趋势高点" if is_up else "上段趋势低点",
                "high" if is_up else "low",
                str(fib_leg["end_time"]),
                int(fib_leg["end_ts"]),
                float(fib_leg["end_price"]),
            ),
        ]
        for sub, lbl, tk, p_time, p_ts, p_val in endpoints:
            p_r = round(p_val, 4)
            prior_trend_cands.append(
                {
                    "tier": 2,
                    "score": 1.0,
                    "subtype": sub,
                    "label": lbl,
                    "role": "resistance" if p_val > latest_close else "support",
                    "touches": 1,
                    "price_ref": p_r,
                    "price_low": p_r,
                    "price_high": p_r,
                    "start_time": p_time,
                    "start_ts": p_ts,
                    "points": [{"time": p_time, "ts": p_ts, "price": p_r, "touch_kind": tk}],
                }
            )

    # --- C. Recent prior high & low (last 60 bars, or 30 for 1w) ---
    recent_bars = 30 if timeframe == "1w" else (24 if timeframe == "1M" else 60)
    min_idx = max(0, n - recent_bars)
    recent_high_swings = [p for p in all_swings if p.kind == "high" and p.index >= min_idx]
    recent_low_swings = [p for p in all_swings if p.kind == "low" and p.index >= min_idx]

    recent_prior_cands: list[dict] = []
    if recent_high_swings:
        rh = max(recent_high_swings, key=lambda p: (float(p.price), float(p.prominence_atr), int(p.index)))
    else:
        rh_idx = min_idx + int(np.argmax(highs[min_idx:]))
        rh = SwingPoint(rh_idx, times[rh_idx], ts_arr[rh_idx], float(highs[rh_idx]), "high", 1.0)
    rh_p = round(float(rh.price), 4)
    recent_prior_cands.append(
        {
            "tier": 1,
            "score": 1.0,
            "subtype": "recent_prior_high",
            "label": "近期前高",
            "role": "resistance" if rh_p > latest_close else "support",
            "touches": 1,
            "price_ref": rh_p,
            "price_low": rh_p,
            "price_high": rh_p,
            "start_time": rh.time,
            "start_ts": int(rh.ts),
            "points": [{"time": rh.time, "ts": int(rh.ts), "price": rh_p, "touch_kind": "high"}],
        }
    )

    if recent_low_swings:
        # 2026-12-25: 定案——近期前高/近期前低按真实极值优先选取（同价再比 prominence_atr 与 bar index），确保 515880 日线与周线均选出真正的 0.354 前低
        rl = max(recent_low_swings, key=lambda p: (-float(p.price), float(p.prominence_atr), int(p.index)))
    else:
        rl_idx = min_idx + int(np.argmin(lows[min_idx:]))
        rl = SwingPoint(rl_idx, times[rl_idx], ts_arr[rl_idx], float(lows[rl_idx]), "low", 1.0)
    rl_p = round(float(rl.price), 4)
    recent_prior_cands.append(
        {
            "tier": 1,
            "score": 1.0,
            "subtype": "recent_prior_low",
            "label": "近期前低",
            "role": "resistance" if rl_p > latest_close else "support",
            "touches": 1,
            "price_ref": rl_p,
            "price_low": rl_p,
            "price_high": rl_p,
            "start_time": rl.time,
            "start_ts": int(rl.ts),
            "points": [{"time": rl.time, "ts": int(rl.ts), "price": rl_p, "touch_kind": "low"}],
        }
    )

    # Merge by priority: multi_touch_sr > prior_trend_* > recent_prior_* within 0.6 * mean_atr
    for cand in prior_trend_cands + recent_prior_cands:
        if len(selected) >= max_levels:
            break
        if any(abs(cand["price_ref"] - s["price_ref"]) < dedup_tol for s in selected):
            continue
        selected.append(cand)

    out: list[dict] = []
    for idx, item in enumerate(selected[:max_levels]):
        out.append(
            {
                "id": f"{timeframe}_hsr_{idx}",
                "timeframe": timeframe,
                "type": "horizontal_sr",
                "subtype": item["subtype"],
                "kind": "line",
                "label": item["label"],
                "role": item["role"],
                "touches": item["touches"],
                "price_ref": item["price_ref"],
                "price_low": item["price_low"],
                "price_high": item["price_high"],
                "start_time": item["start_time"],
                "start_ts": item["start_ts"],
                "end_ts": latest_ts,
                "points": item["points"],
            }
        )
    return out


def detect_trendlines(
    df: pd.DataFrame,
    atr: pd.Series,
    swing_highs: list[SwingPoint],
    swing_lows: list[SwingPoint],
    pivots: list[SwingPoint] | None = None,
    timeframe: str = "1d",
    recent_k: int = 8,
    max_per_side: int = 1,
) -> list[dict]:
    """Fit rising support and falling resistance trendlines with strict body non-penetration."""
    n = len(df)
    if n < 12:
        return []

    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    last_idx = n - 1
    last_time = times[-1]
    last_ts = ts_arr[-1]

    piv_highs = [p for p in (pivots or []) if p.kind == "high" and p.confirmed and p.index <= last_idx - 2]
    piv_lows = [p for p in (pivots or []) if p.kind == "low" and p.confirmed and p.index <= last_idx - 2]

    def _merge_swings(a: list[SwingPoint], b: list[SwingPoint]) -> list[SwingPoint]:
        by_idx: dict[int, SwingPoint] = {}
        for s in a + b:
            by_idx[s.index] = s
        return [by_idx[k] for k in sorted(by_idx.keys())]

    def _fit_side(swings_minor: list[SwingPoint], swings_major: list[SwingPoint], is_resistance: bool) -> list[dict]:
        minor_hist = [p for p in swings_minor if p.confirmed and p.index <= last_idx - 2]
        major_hist = [p for p in swings_major if p.confirmed and p.index <= last_idx - 2]
        pts = _merge_swings(extract_recent_k_swings(minor_hist, max(recent_k, 8)), major_hist[-8:])
        if len(pts) < 2:
            return []

        cands: list[dict] = []
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                p1, p2 = pts[i], pts[j]
                dx = p2.index - p1.index
                if dx < 6:
                    continue
                slope = (p2.price - p1.price) / dx
                if is_resistance and slope > 0:
                    continue
                if not is_resistance and slope < 0:
                    continue

                proj = p1.price + slope * (last_idx - p1.index)
                if proj <= 0:
                    continue

                # 2026-12-21: Strict body non-penetration across historical bars [p1.index, n - 2] ONLY.
                # Never drop a historical trendline just because the latest bar (n - 1) broke through it.
                violated = False
                for b in range(p1.index, last_idx):
                    y_b = p1.price + slope * (b - p1.index)
                    local_atr = max(float(atr_arr[b]), 1e-6)
                    tol = 0.12 * local_atr
                    if is_resistance:
                        if max(opens[b], closes[b]) > y_b + tol:
                            violated = True
                            break
                    else:
                        if min(opens[b], closes[b]) < y_b - tol:
                            violated = True
                            break
                if violated:
                    continue

                # Count historical touches within 0.45 * ATR separated by >= 4 bars on [p1.index + 4, n - 2]
                touch_points: list[tuple[int, float]] = [(p1.index, p1.price)]
                last_t = p1.index
                for b in range(p1.index + 4, last_idx):
                    if b - last_t < 4:
                        continue
                    y_b = p1.price + slope * (b - p1.index)
                    t_tol = 0.45 * max(float(atr_arr[b]), 1e-6)
                    val = highs[b] if is_resistance else lows[b]
                    if abs(val - y_b) <= t_tol:
                        touch_points.append((b, float(val)))
                        last_t = b

                if all(abs(tp[0] - p2.index) >= 3 for tp in touch_points):
                    touch_points.append((p2.index, p2.price))
                    touch_points.sort(key=lambda tp: tp[0])

                touches = len(touch_points)
                if touches < 2:
                    continue

                span = last_idx - p1.index
                score = touches * 2.5 + 0.02 * span + (1.0 if touches >= 3 else 0.0)
                line_pts = [
                    {
                        "time": times[idx],
                        "ts": ts_arr[idx],
                        "price": round(p1.price + slope * (idx - p1.index), 4),
                    }
                    for idx, _ in touch_points
                ]
                if line_pts[-1]["ts"] != last_ts:
                    line_pts.append({"time": last_time, "ts": last_ts, "price": round(proj, 4)})

                cands.append(
                    {
                        "direction": "down" if is_resistance else "up",
                        "touches": touches,
                        "price_ref": round(float(proj), 4),
                        "points": line_pts,
                        "start_ts": line_pts[0]["ts"],
                        "end_ts": line_pts[-1]["ts"],
                        "score": score,
                    }
                )

        cands.sort(key=lambda c: c["score"], reverse=True)
        selected: list[dict] = []
        mean_atr = max(float(np.mean(atr_arr)), 1e-6)
        for c in cands:
            if any(abs(c["price_ref"] - s["price_ref"]) < 0.4 * mean_atr for s in selected):
                continue
            selected.append(c)
            if len(selected) >= max_per_side:
                break
        return selected

    res_lines = _fit_side(swing_highs, piv_highs, is_resistance=True)
    sup_lines = _fit_side(swing_lows, piv_lows, is_resistance=False)

    out: list[dict] = []
    for idx, ln in enumerate(res_lines + sup_lines):
        dir_cn = "下降阻力斜线" if ln["direction"] == "down" else "上升支撑斜线"
        out.append(
            {
                "id": f"{timeframe}_trendline_{idx}",
                "timeframe": timeframe,
                "type": "trendline",
                "kind": "trendline",
                "label": f"{dir_cn}({ln['touches']}触)",
                "direction": ln["direction"],
                "touches": ln["touches"],
                "price_ref": ln["price_ref"],
                "price_low": ln["price_ref"],
                "price_high": ln["price_ref"],
                "points": ln["points"],
                "start_ts": ln["start_ts"],
                "end_ts": ln["end_ts"],
            }
        )
    return out


def _fit_line_ols(pts: list[SwingPoint]) -> tuple[float, float]:
    """Fit y = a * t + b via OLS on SwingPoint indices and prices."""
    x = np.asarray([p.index for p in pts], dtype=np.float64)
    y = np.asarray([p.price for p in pts], dtype=np.float64)
    if len(x) < 2:
        return 0.0, float(y[0]) if len(y) else 0.0
    x_mean = float(np.mean(x))
    y_mean = float(np.mean(y))
    dx = x - x_mean
    ss_xx = float(np.sum(dx * dx))
    if ss_xx <= 1e-12:
        return 0.0, y_mean
    a = float(np.sum(dx * (y - y_mean)) / ss_xx)
    b = y_mean - a * x_mean
    return a, b


# 2026-12-12 strict audit (claude-pa-architect): the previous version produced 1043 structures over
# 579 (symbol, tf) groups (falling_wedge=204, symmetrical_triangle=133) because any 2 highs + 2 lows
# trivially "fit" two OLS lines. New hard gates (all must pass):
#   * >= 5 alternating ZigZag touches (one side >= 3), same-side touches >= max(3, span//8) bars apart;
#   * 3-point sides must fit their line within 0.35 * ATR (no "wide chop" boundaries);
#   * zero closes outside the boundaries inside the formation, <= 1 wick poking > 0.6 * ATR per side;
#   * slope classes by total drift over the span (flat <= 0.45 ATR and <= 0.015 ATR/bar, sloped >= 1.5 ATR,
#     anything in between is ambiguous and rejected);
#   * converging patterns: end width <= 0.60 * start width and apex within [end, end + 1.5 * span];
#   * channels: slope ratio 0.80..1.25 and width ratio 0.85..1.18, width >= 2 ATR;
#   * "有始": an entry swing into the first touch >= 0.8 * start width;
#   * "有终": boundaries stop at the first decisive close-out (>= 0.3 * ATR) or at the apex.
TWC_MIN_SPAN = {"1M": 8, "1w": 10}
TWC_FIT_TOL_ATR = 0.35
TWC_FLAT_DRIFT_ATR = 0.45
TWC_FLAT_SLOPE_ATR = 0.015
TWC_SLOPED_DRIFT_ATR = 1.5


def detect_triangles_wedges_channels(
    df: pd.DataFrame,
    atr: pd.Series,
    pivots: list[SwingPoint],
    timeframe: str,
) -> list[dict]:
    """Detect strictly validated triangles, wedges, and parallel channels (same-timeframe candidates)."""
    n = len(df)
    last_idx = n - 1
    conf_pivots = [p for p in pivots if p.confirmed and p.index < last_idx]
    if n < 20 or len(conf_pivots) < 4:
        return []

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    recency_limit = max(0, n - 90)
    min_span = TWC_MIN_SPAN.get(timeframe, 15)
    max_span = 120

    windows: list[tuple[list[SwingPoint], bool, SwingPoint | None]] = []
    # Confirmed ZigZag windows (5 to 8 pivots) with the preceding pivot as entry anchor
    for i in range(max(1, len(conf_pivots) - 10), len(conf_pivots) - 4):
        for j in range(i + 5, min(len(conf_pivots), i + 8) + 1):
            win = conf_pivots[i:j]
            span = win[-1].index - win[0].index
            if min_span <= span <= max_span and win[-1].index >= recency_limit:
                windows.append((list(win), False, conf_pivots[i - 1]))

    # Live forming boundary touch in the last 1~6 bars (confirmed=False, never tilts OLS rails)
    if len(conf_pivots) >= 5 and conf_pivots[-1].index < last_idx:
        last_piv = conf_pivots[-1]
        next_kind = "low" if last_piv.kind == "high" else "high"
        if next_kind == "high":
            idx_live = last_piv.index + 1 + int(np.argmax(highs[last_piv.index + 1 :]))
            price_live = float(highs[idx_live])
        else:
            idx_live = last_piv.index + 1 + int(np.argmin(lows[last_piv.index + 1 :]))
            price_live = float(lows[idx_live])
        if idx_live >= n - 6 and idx_live - last_piv.index >= 3:
            live_pt = SwingPoint(
                index=idx_live,
                time=times[idx_live],
                ts=ts_arr[idx_live],
                price=price_live,
                kind=next_kind,
                prominence_atr=1.0,
                confirmed=False,
            )
            for i in range(max(1, len(conf_pivots) - 7), len(conf_pivots) - 3):
                win = list(conf_pivots[i:]) + [live_pt]
                span = win[-1].index - win[0].index
                if min_span <= span <= max_span:
                    windows.append((win, True, conf_pivots[i - 1]))

    candidates: list[dict] = []
    for win, is_live, entry_pt in windows:
        u_pts = [p for p in win if p.kind == "high"]
        d_pts = [p for p in win if p.kind == "low"]
        u_conf = [p for p in u_pts if p.confirmed]
        d_conf = [p for p in d_pts if p.confirmed]
        if len(u_pts) < 2 or len(d_pts) < 2 or len(u_conf) < 2 or len(d_conf) < 2 or len(win) < 5:
            continue
        if max(len(u_pts), len(d_pts)) < 3:
            continue

        start_idx = win[0].index
        end_idx = win[-1].index
        span = end_idx - start_idx
        local_atr = max(float(np.mean(atr_arr[start_idx : end_idx + 1])), 1e-6)

        # Touch independence: same-side touches must be clearly separated swings
        min_gap = max(3, span // 8)
        if any(b.index - a.index < min_gap for a, b in zip(u_pts, u_pts[1:])):
            continue
        if any(b.index - a.index < min_gap for a, b in zip(d_pts, d_pts[1:])):
            continue

        a_u, b_u = _fit_line_ols(u_conf)
        a_d, b_d = _fit_line_ols(d_conf)
        fit_tol = TWC_FIT_TOL_ATR * local_atr
        if any(abs(p.price - (a_u * p.index + b_u)) > fit_tol for p in u_pts):
            continue
        if any(abs(p.price - (a_d * p.index + b_d)) > fit_tol for p in d_pts):
            continue

        u_start = a_u * start_idx + b_u
        d_start = a_d * start_idx + b_d
        u_end = a_u * end_idx + b_u
        d_end = a_d * end_idx + b_d
        w_start = u_start - d_start
        w_end = u_end - d_end
        if w_start < 2.0 * local_atr or w_end <= 0.3 * local_atr:
            continue

        # Containment: no close outside, at most one wick poking far outside per side
        t_seg = np.arange(start_idx, end_idx + 1, dtype=np.float64)
        u_seg = a_u * t_seg + b_u
        d_seg = a_d * t_seg + b_d
        c_seg = closes[start_idx : end_idx + 1]
        if np.any(c_seg > u_seg + 0.25 * local_atr) or np.any(c_seg < d_seg - 0.25 * local_atr):
            continue
        if int(np.sum(highs[start_idx : end_idx + 1] > u_seg + 0.6 * local_atr)) > 1:
            continue
        if int(np.sum(lows[start_idx : end_idx + 1] < d_seg - 0.6 * local_atr)) > 1:
            continue

        # "有始": a real entry swing into the first touch
        if entry_pt is None or abs(win[0].price - entry_pt.price) < 0.8 * w_start:
            continue

        if is_live and end_idx < last_idx:
            if win[-1].kind == "high" and np.any(closes[end_idx + 1 :] > u_end + 0.5 * local_atr):
                continue
            if win[-1].kind == "low" and np.any(closes[end_idx + 1 :] < d_end - 0.5 * local_atr):
                continue

        drift_u = a_u * span / local_atr
        drift_d = a_d * span / local_atr
        conv = w_end / w_start
        # 2026-12-12 (#187): "flat" needs BOTH total drift <= 0.45 ATR AND slope <= 0.015 ATR/bar
        flat_u = abs(drift_u) <= TWC_FLAT_DRIFT_ATR and abs(a_u) / local_atr <= TWC_FLAT_SLOPE_ATR
        flat_d = abs(drift_d) <= TWC_FLAT_DRIFT_ATR and abs(a_d) / local_atr <= TWC_FLAT_SLOPE_ATR

        pattern_type = ""
        label = ""
        bias = ""
        geometry_kind = ""
        t_apex: float | None = None
        apex_ok = False
        if abs(a_u - a_d) > 1e-12 and conv < 1.0:
            t_apex = (b_d - b_u) / (a_u - a_d)
            apex_ok = 0.0 <= (t_apex - end_idx) <= 1.5 * span

        # 1. Parallel channel
        if (
            drift_u * drift_d > 0
            and min(abs(drift_u), abs(drift_d)) >= TWC_SLOPED_DRIFT_ATR
            and 0.80 <= (a_u / a_d) <= 1.25
            and 0.85 <= conv <= 1.18
            and w_end >= 2.0 * local_atr
        ):
            geometry_kind = "channel"
            t_apex = None
            if drift_u > 0:
                pattern_type, label, bias = "ascending_channel", "上升通道（看涨延续）", "bullish"
            else:
                pattern_type, label, bias = "descending_channel", "下降通道（看跌延续）", "bearish"
        elif conv <= 0.60 and apex_ok:
            # 2. Wedges: both boundaries slope the same way and converge
            if drift_u >= 1.0 and drift_d >= TWC_SLOPED_DRIFT_ATR and a_d >= 1.3 * a_u:
                geometry_kind = "wedge"
                pattern_type, label, bias = "rising_wedge", "上升楔形（看跌）", "bearish"
            elif drift_d <= -1.0 and drift_u <= -TWC_SLOPED_DRIFT_ATR and abs(a_u) >= 1.3 * abs(a_d):
                geometry_kind = "wedge"
                pattern_type, label, bias = "falling_wedge", "下降楔形（看涨）", "bullish"
            # 3. Triangles
            elif flat_u and drift_d >= TWC_SLOPED_DRIFT_ATR:
                geometry_kind = "triangle"
                pattern_type, label, bias = "ascending_triangle", "上升三角（看涨）", "bullish"
            elif flat_d and drift_u <= -TWC_SLOPED_DRIFT_ATR:
                geometry_kind = "triangle"
                pattern_type, label, bias = "descending_triangle", "下降三角（看跌）", "bearish"
            elif drift_u <= -1.0 and drift_d >= 1.0 and 0.5 <= (abs(a_u) / abs(a_d)) <= 2.0:
                geometry_kind = "triangle"
                pattern_type = "symmetrical_triangle"
                bias = ""
        if not pattern_type:
            continue

        # "有终": first decisive close outside the boundaries after the last touch (before the apex)
        limit_idx = last_idx if t_apex is None else min(last_idx, int(math.floor(t_apex)))
        break_idx: int | None = None
        break_dir = ""
        for k in range(end_idx + 1, limit_idx + 1):
            u_k = a_u * k + b_u
            d_k = a_d * k + b_d
            atr_k = max(float(atr_arr[k]), 1e-6)
            if closes[k] > u_k + 0.3 * atr_k:
                break_idx, break_dir = k, "up"
                break
            if closes[k] < d_k - 0.3 * atr_k:
                break_idx, break_dir = k, "down"
                break

        if pattern_type == "symmetrical_triangle":
            if break_dir == "up":
                bias = "bullish"
            elif break_dir == "down":
                bias = "bearish"
            else:
                pre_idx = max(0, start_idx - 40)
                bias = "bullish" if closes[start_idx] >= closes[pre_idx] else "bearish"
            label = "对称三角（看涨）" if bias == "bullish" else "对称三角（看跌）"

        proj_idx = break_idx if break_idx is not None else limit_idx
        proj_idx = max(proj_idx, end_idx)

        upper_points = [{"time": p.time, "ts": p.ts, "price": round(float(a_u * p.index + b_u), 4)} for p in u_pts]
        if proj_idx > u_pts[-1].index:
            upper_points.append(
                {"time": times[proj_idx], "ts": ts_arr[proj_idx], "price": round(float(a_u * proj_idx + b_u), 4)}
            )
        lower_points = [{"time": p.time, "ts": p.ts, "price": round(float(a_d * p.index + b_d), 4)} for p in d_pts]
        if proj_idx > d_pts[-1].index:
            lower_points.append(
                {"time": times[proj_idx], "ts": ts_arr[proj_idx], "price": round(float(a_d * proj_idx + b_d), 4)}
            )

        # Completed long ago (broken / past apex well before today) -> previous lifecycle hint
        stale_after = max(5, span // 3)
        status_hint = ""
        is_invalidated = False
        if geometry_kind == "channel":
            is_invalidated = False
        elif pattern_type in {
            "rising_wedge",
            "falling_wedge",
            "ascending_triangle",
            "descending_triangle",
        } and break_idx is not None:
            if (bias == "bullish" and break_dir == "down") or (bias == "bearish" and break_dir == "up"):
                is_invalidated = True
                status_hint = "previous"

        if not status_hint:
            if break_idx is not None and (last_idx - break_idx) > stale_after:
                status_hint = "previous"
            elif t_apex is not None and break_idx is None and (last_idx - limit_idx) > stale_after:
                status_hint = "previous"

        measured = (u_end + w_start) if bias == "bullish" else max(1e-4, d_end - w_start)
        cand = {
            "pattern_type": pattern_type,
            "geometry_kind": geometry_kind,
            "label": label,
            "bias": bias,
            "invalidated": is_invalidated,
            "start_ts": win[0].ts,
            "start_idx": start_idx,
            "end_idx": end_idx,
            "points": [p.to_dict() for p in win],
            "upper_points": upper_points,
            "lower_points": lower_points,
            "top_bottom_price": round(float(u_end), 4),
            "neckline_price": round(float(d_end), 4),
            "measured_move_price": round(float(measured), 4),
            "touches": len(win),
            "upper_touches": len(u_conf),
            "lower_touches": len(d_conf),
            "priority": (1.6 if is_live else 0.8) + 0.1 * min(len(win) - 5, 3),
        }
        if break_idx is not None:
            cand["breakout_direction"] = break_dir
            cand["breakout_time"] = times[break_idx]
            cand["breakout_ts"] = ts_arr[break_idx]
        if status_hint:
            cand["status_hint"] = status_hint
        candidates.append(cand)

    return candidates


# 2026-12-12: rounding top / bottom (圆弧顶 / 圆弧底) via quadratic fit on normalized u in [0, 1].
ROUNDING_WINDOWS = {"1M": (12, 60), "1w": (18, 80)}
ROUNDING_DEFAULT_WINDOW = (25, 120)
ROUNDING_MIN_R2 = 0.72
ROUNDING_MAX_RESID_ATR = 2.2
ROUNDING_VERTEX_RANGE = (0.25, 0.75)


def _beats_hinge_fit(y: np.ndarray, u_v: float, ext_rel: int, sse_quad: float, ratio: float) -> bool:
    """Return True if the quadratic SSE is <= ``ratio`` * the best V-shaped hinge SSE (knots near the vertex)."""
    L = len(y)
    x = np.arange(L, dtype=np.float64)
    centre = int(round(u_v * (L - 1)))
    knots = {min(L - 3, max(2, centre + d)) for d in range(-3, 4)}
    knots.add(min(L - 3, max(2, int(ext_rel))))
    best = math.inf
    for m in knots:
        X = np.column_stack([np.ones(L), x, np.maximum(0.0, x - m)])
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        r = y - X @ coef
        best = min(best, float(r @ r))
    return sse_quad <= ratio * best


def _resolve_prior_trend_and_origin_arrays(
    first_pivot_idx: int,
    extreme_price: float,
    neck_price: float,
    height: float,
    span: int,
    local_atr: float,
    bias: str,
    *,
    highs: np.ndarray,
    lows: np.ndarray,
    pivots: list[SwingPoint],
) -> tuple[bool, int | None, float | None]:
    """Check prior trend leg (>= 0.85 * height) and locate a nearby 1x swing origin pivot."""
    max_lookback = max(60, 2 * max(1, span))
    look_start = max(0, first_pivot_idx - max_lookback)
    if first_pivot_idx <= look_start or height <= 0:
        return False, None, None

    is_bear = bias == "bearish"
    target_1x = neck_price - height if is_bear else neck_price + height
    want_kind = "low" if is_bear else "high"
    tol = max(0.35 * height, 1.0 * local_atr)

    best_p: SwingPoint | None = None
    best_cost = float("inf")
    for p in pivots:
        if p.kind != want_kind or p.index < look_start or p.index >= first_pivot_idx:
            continue
        if is_bear:
            if np.any(highs[p.index:first_pivot_idx] > extreme_price + 0.8 * local_atr):
                continue
        else:
            if np.any(lows[p.index:first_pivot_idx] < extreme_price - 0.8 * local_atr):
                continue
        dist = abs(float(p.price) - target_1x)
        if dist > tol:
            continue
        cost = dist / max(height, 1e-6) + 0.15 * ((first_pivot_idx - p.index) / max(1, max_lookback))
        if cost < best_cost:
            best_cost = cost
            best_p = p

    orig_idx = best_p.index if best_p is not None else None
    orig_price = float(best_p.price) if best_p is not None else None

    if best_p is not None:
        return True, orig_idx, orig_price

    if is_bear:
        seg_lows = lows[look_start:first_pivot_idx]
        rel_idx = int(np.argmin(seg_lows))
        prior_idx = look_start + rel_idx
        prior_val = float(seg_lows[rel_idx])
        ok_prior = (neck_price - prior_val >= 0.85 * height) and not bool(
            np.any(highs[prior_idx:first_pivot_idx] > extreme_price + 0.8 * local_atr)
        )
    else:
        seg_highs = highs[look_start:first_pivot_idx]
        rel_idx = int(np.argmax(seg_highs))
        prior_idx = look_start + rel_idx
        prior_val = float(seg_highs[rel_idx])
        ok_prior = (prior_val - neck_price >= 0.85 * height) and not bool(
            np.any(lows[prior_idx:first_pivot_idx] < extreme_price - 0.8 * local_atr)
        )

    return ok_prior, None, None


def detect_rounding_top_bottom(
    df: pd.DataFrame,
    atr: pd.Series,
    pivots: list[SwingPoint],
    timeframe: str,
    max_candidates: int = 3,
) -> list[dict]:
    """Detect rounding tops (圆弧顶) / bottoms (圆弧底) with a vectorized sliding quadratic fit.

    Gates: R^2 >= 0.72, max |residual| <= 2.2 * ATR, vertex u_v in [0.25, 0.75],
    depth |y(u_v) - rim| >= 2.2 * ATR with rim = left-rim fitted price (neckline),
    the right wing must already curve back toward the neckline (>= max(25% depth, 1 ATR)),
    a prior opposite trend must lead into the arc, and no later close may exceed the dome
    (trough) extreme by 0.5 * ATR.
    """
    n = len(df)
    min_l, max_l = ROUNDING_WINDOWS.get(timeframe, ROUNDING_DEFAULT_WINDOW)
    if n < min_l + 5:
        return []

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    df_open = df["open"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    atr_cum = np.concatenate([[0.0], np.cumsum(atr_arr)])
    last_idx = n - 1
    recency_limit = max(0, n - 90)
    times: list | None = None
    ts_arr: list | None = None

    raw: list[dict] = []
    for L in range(min_l, min(max_l, n - 5) + 1):
        first_end = max(L - 1 + 5, recency_limit)
        if first_end > last_idx:
            continue
        u = np.linspace(0.0, 1.0, L)
        V = np.column_stack([u * u, u, np.ones(L)])
        P = np.linalg.pinv(V)
        ends = np.arange(first_end, n)
        starts = ends - L + 1
        Y = np.lib.stride_tricks.sliding_window_view(closes, L)[starts]
        coef = Y @ P.T
        resid = Y - coef @ V.T
        ss_res = np.sum(resid * resid, axis=1)
        y_mean = np.mean(Y, axis=1, keepdims=True)
        ss_tot = np.sum((Y - y_mean) ** 2, axis=1)
        r2 = 1.0 - ss_res / np.maximum(ss_tot, 1e-12)
        win_atr = np.maximum((atr_cum[ends + 1] - atr_cum[starts]) / L, 1e-6)
        max_res = np.max(np.abs(resid), axis=1)
        a = coef[:, 0]
        b = coef[:, 1]
        c = coef[:, 2]
        safe_a = np.where(np.abs(a) > 1e-12, a, np.nan)
        u_v = -b / (2.0 * safe_a)
        y_v = c - b * b / (4.0 * safe_a)
        y0 = c
        y1 = a + b + c
        depth = np.abs(y_v - y0)
        right_ret = np.abs(y_v - y1)
        mask = (
            (r2 >= ROUNDING_MIN_R2)
            & (max_res <= ROUNDING_MAX_RESID_ATR * win_atr)
            & (u_v >= ROUNDING_VERTEX_RANGE[0])
            & (u_v <= ROUNDING_VERTEX_RANGE[1])
            & (depth >= 2.2 * win_atr)
            & (right_ret >= np.maximum(0.25 * depth, 1.0 * win_atr))
        )
        for k in np.flatnonzero(mask):
            s = int(starts[k])
            e = int(ends[k])
            atr_w = float(win_atr[k])
            is_top = bool(a[k] < 0)
            neck = float(y0[k])
            d_k = float(depth[k])

            # U-shape (not V): a rounded arc spends a wide stretch near its extreme. Fraction of closes
            # within 25% of the (deeper rim -> extreme close) range must be >= 0.40 (V ~ 0.25,
            # parabola ~ 0.50), and the bars nearest the vertex must not spike beyond the fit.
            seg_c = closes[s : e + 1]
            yv_k = float(y_v[k])
            if is_top:
                ext_c = float(np.max(seg_c))
                deep = ext_c - min(float(y0[k]), float(y1[k]))
            else:
                ext_c = float(np.min(seg_c))
                deep = max(float(y0[k]), float(y1[k])) - ext_c
            if deep <= 0:
                continue
            near_v = np.abs(seg_c - ext_c) <= 0.25 * deep
            if float(np.mean(near_v)) < 0.40:
                continue
            uu_k = np.linspace(0.0, 1.0, L)
            core = np.abs(uu_k - float(u_v[k])) <= 0.08
            if np.any(core):
                core_res = float(np.mean(resid[k][core]))
                if (is_top and core_res > 0.6 * atr_w) or ((not is_top) and core_res < -0.6 * atr_w):
                    continue

            # Prior trend leading into the arc (rising into a top / falling into a bottom)
            pre_len = max(10, L // 2)
            pre_s = max(0, s - pre_len)
            if s - pre_s < 5:
                continue
            if is_top:
                o_idx = pre_s + int(np.argmin(lows[pre_s:s]))
                if neck - float(lows[o_idx]) < max(1.0 * atr_w, 0.3 * d_k):
                    continue
                if float(np.max(highs[pre_s:s])) > float(y_v[k]):
                    continue
                ext_idx = s + int(np.argmax(highs[s : e + 1]))
                ext_price = float(highs[ext_idx])
                dome_close = float(np.max(closes[s : e + 1]))
                is_invalidated = bool(e < last_idx and np.any(closes[e + 1 :] > dome_close + 0.5 * atr_w))
                measured = neck - (ext_price - neck)
                if measured <= 0:
                    continue
            else:
                o_idx = pre_s + int(np.argmax(highs[pre_s:s]))
                if float(highs[o_idx]) - neck < max(1.0 * atr_w, 0.3 * d_k):
                    continue
                if float(np.min(lows[pre_s:s])) < float(y_v[k]):
                    continue
                ext_idx = s + int(np.argmin(lows[s : e + 1]))
                ext_price = float(lows[ext_idx])
                trough_close = float(np.min(closes[s : e + 1]))
                is_invalidated = bool(e < last_idx and np.any(closes[e + 1 :] < trough_close - 0.5 * atr_w))
                measured = neck + (neck - ext_price)
            # 2026-12-12 (#187) anti spike-top / surge-wall gates:
            # (a) no single body or close-to-close jump > 2.2 * ATR inside the arc;
            fit_k = seg_c - resid[k]
            if np.any(np.abs(closes[s : e + 1] - df_open[s : e + 1]) > 2.2 * atr_w):
                continue
            if np.any(np.abs(np.diff(seg_c)) > 2.2 * atr_w):
                continue
            # (b) no quarter-length stretch may move far more than the fitted arc's steepest quarter
            #     (a perfect symmetric parabola's outer quarter already covers 75% of the depth, so the
            #     gate is relative to the fit: actual <= 1.2 * fitted + 0.5 * ATR);
            q_len = max(2, L // 4)
            act_q = float(np.max(np.abs(seg_c[q_len:] - seg_c[:-q_len])))
            fit_q = float(np.max(np.abs(fit_k[q_len:] - fit_k[:-q_len])))
            if act_q > 1.2 * fit_q + 0.5 * atr_w:
                continue
            # (c) both halves of the curve must hug the real closes (mean |residual| <= 1.0 * ATR)
            half = L // 2
            if float(np.mean(np.abs(resid[k][:half]))) > atr_w or float(np.mean(np.abs(resid[k][half:]))) > atr_w:
                continue
            # (d) completed (previous) arcs must have actually broken the neckline by >= 0.2 * ATR;
            #     an unbroken arc is only kept while it is still forming at the right edge (ongoing).
            post_c = closes[ext_idx + 1 :]
            if is_top:
                neck_broken = bool(np.any(post_c < neck - 0.2 * atr_w))
            else:
                neck_broken = bool(np.any(post_c > neck + 0.2 * atr_w))
            status_hint = ""
            if is_invalidated:
                status_hint = "previous"
            elif not neck_broken:
                if e < last_idx - 2:
                    continue
                status_hint = "ongoing"
            # Parabola must clearly beat the best V (continuous two-line hinge) fit: SSE_quad <= 0.8 * SSE_hinge
            if not _beats_hinge_fit(seg_c, float(u_v[k]), ext_idx - s, float(ss_res[k]), 0.8):
                continue
            score = float(r2[k]) * min(d_k / atr_w, 10.0) * math.sqrt(L)
            raw.append(
                {
                    "s": s,
                    "e": e,
                    "L": L,
                    "a": float(a[k]),
                    "b": float(b[k]),
                    "c": float(c[k]),
                    "u_v": float(u_v[k]),
                    "r2": float(r2[k]),
                    "is_top": is_top,
                    "invalidated": is_invalidated,
                    "status_hint": status_hint,
                    "neck": neck,
                    "depth": d_k,
                    "atr": atr_w,
                    "o_idx": o_idx,
                    "ext_idx": ext_idx,
                    "ext_price": ext_price,
                    "measured": measured,
                    "score": score,
                }
            )

    if not raw:
        return []

    # Non-maximum suppression: keep the best-scored, mutually non-overlapping arcs
    raw.sort(key=lambda r: r["score"], reverse=True)
    kept: list[dict] = []
    for r in raw:
        overlap = False
        for q in kept:
            inter = min(r["e"], q["e"]) - max(r["s"], q["s"]) + 1
            if inter > 0.3 * min(r["L"], q["L"]):
                overlap = True
                break
        if not overlap:
            kept.append(r)
        if len(kept) >= max_candidates:
            break

    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    out: list[dict] = []
    for r in kept:
        s, e, L = r["s"], r["e"], r["L"]
        is_top = r["is_top"]
        bias = "bearish" if is_top else "bullish"
        neck = r["neck"]
        k_pts = int(min(L, max(16, min(24, round(L / 4) + 10))))
        idxs = sorted({int(round(x)) for x in np.linspace(s, e, k_pts)})
        curve_points = []
        for idx in idxs:
            uu = (idx - s) / max(1, L - 1)
            curve_points.append(
                {
                    "time": times[idx],
                    "ts": ts_arr[idx],
                    "price": round(float(r["a"] * uu * uu + r["b"] * uu + r["c"]), 4),
                }
            )
        local_atr = r["atr"]
        height = abs(r["ext_price"] - neck)
        rim_kind = "low" if is_top else "high"
        ext_kind = "high" if is_top else "low"
        p_left = SwingPoint(
            s, times[s], ts_arr[s], float(lows[s] if is_top else highs[s]), rim_kind, r["depth"] / local_atr
        )
        p_ext = SwingPoint(
            r["ext_idx"], times[r["ext_idx"]], ts_arr[r["ext_idx"]], r["ext_price"], ext_kind, r["depth"] / local_atr
        )
        p_right = SwingPoint(
            e, times[e], ts_arr[e], float(lows[e] if is_top else highs[e]), rim_kind, r["depth"] / local_atr
        )
        _, orig_idx, orig_price = _resolve_prior_trend_and_origin_arrays(
            s,
            r["ext_price"],
            neck,
            height,
            L,
            local_atr,
            bias,
            highs=highs,
            lows=lows,
            pivots=pivots,
        )
        if orig_idx is not None and orig_price is not None:
            p_origin = SwingPoint(orig_idx, times[orig_idx], ts_arr[orig_idx], orig_price, rim_kind, height / local_atr)
            origin_fields = {
                "start_ts": p_origin.ts,
                "origin_price": round(orig_price, 4),
                "origin_ts": p_origin.ts,
                "origin_time": p_origin.time,
            }
            pts_list = [p.to_dict() for p in (p_origin, p_left, p_ext, p_right)]
        else:
            origin_fields = {"start_ts": p_left.ts}
            pts_list = [p.to_dict() for p in (p_left, p_ext, p_right)]
        out.append(
            {
                "pattern_type": "rounding_top" if is_top else "rounding_bottom",
                "geometry_kind": "rounding",
                "label": "圆弧顶（看跌）" if is_top else "圆弧底（看涨）",
                "bias": bias,
                "invalidated": bool(r.get("invalidated", False)),
                **origin_fields,
                "start_idx": s,
                "end_idx": e,
                "points": pts_list,
                "curve_points": curve_points,
                "neckline_points": [
                    {"time": times[s], "ts": ts_arr[s], "price": round(neck, 4)},
                    {"time": times[last_idx], "ts": ts_arr[last_idx], "price": round(neck, 4)},
                ],
                "top_bottom_price": round(r["ext_price"], 4),
                "neckline_price": round(neck, 4),
                "measured_move_price": round(r["measured"], 4),
                "fit_r2": round(r["r2"], 4),
                "vertex_u": round(r["u_v"], 4),
                "depth_atr": round(r["depth"] / local_atr, 3),
                "priority": 2.2,
                **({"status_hint": r["status_hint"]} if r.get("status_hint") else {}),
            }
        )
    return out


def detect_classic_patterns(
    df: pd.DataFrame,
    atr: pd.Series,
    pivots: list[SwingPoint],
    timeframe: str,
    max_patterns: int = 1,
) -> tuple[list[dict], list[dict]]:
    """Detect M-top, W-bottom, Triple Top/Bottom, Head & Shoulders Top/Bottom from ZigZag major pivots.

    Also merges strict triangles / wedges / channels and rounding tops / bottoms, then runs the
    same-timeframe lifecycle selector (<= 2 non-overlapping: at most 1 ongoing + 1 previous).
    Returns ``(key_levels, patterns_geometry)`` with Chinese labels.

    2026-12-12 strict audit: height >= 2.0 * ATR for every reversal pattern, M/W tops (bottoms) must be
    independent swings >= 6 bars apart (4 on 1w/1M), H&S head must clear both shoulders by
    max(0.6 * ATR, 15% height) with balanced shoulders (time ratio 0.4..2.5), triple tops/bottoms
    must be level within 1.0 * ATR and <= 35% of height.
    """
    n = len(df)
    if n < 15:
        return [], []
    conf_pivots = [p for p in pivots if p.confirmed]
    min_height_mult = CLASSIC_MIN_HEIGHT_ATR
    min_sep = 4 if timeframe in ("1w", "1M") else 6

    def _balanced(i1: int, i3: int, i5: int) -> bool:
        left = max(1, i3 - i1)
        right = max(1, i5 - i3)
        return 0.4 <= right / left <= 2.5 and min(left, right) >= max(3, min_sep // 2)

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    latest_close = float(closes[-1])
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    last_idx = n - 1
    last_time = times[-1]
    last_ts = ts_arr[-1]
    recency_limit = max(0, n - 90)
    full_250_range = max(float(np.max(highs) - np.min(lows)), 1e-6)

    def _resolve_prior_trend_and_origin(
        first_pivot_idx: int,
        extreme_price: float,
        neck_price: float,
        height: float,
        span: int,
        local_atr: float,
        bias: str,
    ) -> tuple[bool, int | None, float | None]:
        return _resolve_prior_trend_and_origin_arrays(
            first_pivot_idx,
            extreme_price,
            neck_price,
            height,
            span,
            local_atr,
            bias,
            highs=highs,
            lows=lows,
            pivots=conf_pivots,
        )

    def _origin_point(origin_idx: int, origin_price: float, bias: str, height: float, local_atr: float) -> SwingPoint:
        return SwingPoint(
            index=origin_idx,
            time=times[origin_idx],
            ts=ts_arr[origin_idx],
            price=round(origin_price, 4),
            kind="low" if bias == "bearish" else "high",
            prominence_atr=height / local_atr,
        )

    def _build_origin_fields(
        orig_idx: int | None,
        orig_price: float | None,
        bias: str,
        height: float,
        local_atr: float,
        core_points: tuple[SwingPoint, ...],
    ) -> tuple[dict[str, Any], list[dict]]:
        if orig_idx is not None and orig_price is not None:
            p0_orig = _origin_point(orig_idx, orig_price, bias, height, local_atr)
            return (
                {
                    "start_ts": p0_orig.ts,
                    "origin_price": round(orig_price, 4),
                    "origin_ts": p0_orig.ts,
                    "origin_time": p0_orig.time,
                },
                [p.to_dict() for p in (p0_orig, *core_points)],
            )
        return (
            {"start_ts": core_points[0].ts},
            [p.to_dict() for p in core_points],
        )

    detected: list[dict] = []

    # 1. Head & Shoulders Top / Bottom & Triple Top / Bottom (5 consecutive confirmed pivots)
    for i in range(len(conf_pivots) - 4):
        p1, p2, p3, p4, p5 = conf_pivots[i : i + 5]
        if p5.index < recency_limit:
            continue
        local_atr = max(float(atr_arr[p5.index]), 1e-6)
        span_5 = p5.index - p1.index

        if p1.kind == "high" and p2.kind == "low" and p3.kind == "high" and p4.kind == "low" and p5.kind == "high":
            hs_height = p3.price - 0.5 * (p2.price + p4.price)
            if (
                p3.price > max(p1.price, p5.price) + max(0.6 * local_atr, 0.15 * hs_height)
                and abs(p1.price - p5.price) <= max(1.0 * local_atr, 0.35 * hs_height)
                and abs(p4.price - p2.price) <= 0.5 * hs_height
                and _balanced(p1.index, p3.index, p5.index)
            ):
                dx = max(1, p4.index - p2.index)
                slope = (p4.price - p2.price) / dx
                is_invalidated = bool(p5.index < n - 1 and np.any(closes[p5.index + 1 :] > p3.price + 0.5 * local_atr))
                if not is_invalidated and p5.index < n - 1:
                    for k in range(p5.index + 1, n):
                        neck_k = p2.price + slope * (k - p2.index)
                        if closes[k] < neck_k - 0.35 * local_atr:
                            break
                        if closes[k] > p5.price + 0.5 * local_atr:
                            is_invalidated = True
                            break
                neck_at_head = p2.price + slope * (p3.index - p2.index)
                height = p3.price - neck_at_head
                ok_leg, orig_idx, orig_price = (
                    _resolve_prior_trend_and_origin(p1.index, p3.price, neck_at_head, height, span_5, local_atr, "bearish")
                    if height >= min_height_mult * local_atr
                    else (False, None, None)
                )
                if ok_leg:
                    neck_proj = p2.price + slope * (last_idx - p2.index)
                    measured = neck_proj - height
                    if neck_proj > 0 and measured > 0:
                        origin_fields, pts_list = _build_origin_fields(
                            orig_idx, orig_price, "bearish", height, local_atr, (p1, p2, p3, p4, p5)
                        )
                        detected.append(
                            {
                                "pattern_type": "head_shoulders_top",
                                "label": "头肩顶",
                                "bias": "bearish",
                                "invalidated": is_invalidated,
                                **({"status_hint": "previous"} if is_invalidated else {}),
                                **origin_fields,
                                "start_idx": p1.index,
                                "end_idx": p5.index,
                                "points": pts_list,
                                "neckline_points": [
                                    {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                    {"time": p4.time, "ts": p4.ts, "price": round(p4.price, 4)},
                                    {"time": last_time, "ts": last_ts, "price": round(neck_proj, 4)},
                                ],
                                "top_bottom_price": round(p3.price, 4),
                                "neckline_price": round(neck_proj, 4),
                                "measured_move_price": round(measured, 4),
                                "priority": 2,
                            }
                        )
            else:
                max_h = max(p1.price, p3.price, p5.price)
                min_h = min(p1.price, p3.price, p5.price)
                tri_height = max_h - min(p2.price, p4.price)
                if (
                    max_h - min_h <= 1.0 * local_atr
                    and max_h - min_h <= 0.35 * tri_height
                    and _balanced(p1.index, p3.index, p5.index)
                ):
                    is_invalidated = bool(p5.index < n - 1 and np.any(closes[p5.index + 1 :] > max_h + 0.5 * local_atr))
                    top_p = (p1.price + p3.price + p5.price) / 3.0
                    neck_p = min(p2.price, p4.price)
                    height = max_h - neck_p
                    ok_leg, orig_idx, orig_price = (
                        _resolve_prior_trend_and_origin(p1.index, max_h, neck_p, height, span_5, local_atr, "bearish")
                        if height >= min_height_mult * local_atr
                        else (False, None, None)
                    )
                    if ok_leg:
                        measured = neck_p - height
                        if measured > 0:
                            origin_fields, pts_list = _build_origin_fields(
                                orig_idx, orig_price, "bearish", height, local_atr, (p1, p2, p3, p4, p5)
                            )
                            pat_dict: dict[str, Any] = {
                                "pattern_type": "triple_top",
                                "label": "三重顶",
                                "bias": "bearish",
                                "invalidated": is_invalidated,
                                **({"status_hint": "previous"} if is_invalidated else {}),
                                **origin_fields,
                                "start_idx": p1.index,
                                "end_idx": p5.index,
                                "points": pts_list,
                                "neckline_points": [
                                    {"time": p2.time, "ts": p2.ts, "price": round(neck_p, 4)},
                                    {"time": last_time, "ts": last_ts, "price": round(neck_p, 4)},
                                ],
                                "top_bottom_price": round(top_p, 4),
                                "neckline_price": round(neck_p, 4),
                                "measured_move_price": round(measured, 4),
                                "priority": 2.5,
                            }
                            if is_invalidated and span_5 >= 6 and height <= 0.22 * full_250_range:
                                pat_dict["_degrade_zone"] = {
                                    "start_idx": p1.index,
                                    "end_idx": p5.index,
                                    "price_low": round(neck_p, 4),
                                    "price_high": round(max_h, 4),
                                    "touches": 5,
                                }
                            detected.append(pat_dict)

        elif p1.kind == "low" and p2.kind == "high" and p3.kind == "low" and p4.kind == "high" and p5.kind == "low":
            hs_height = 0.5 * (p2.price + p4.price) - p3.price
            if (
                p3.price < min(p1.price, p5.price) - max(0.6 * local_atr, 0.15 * hs_height)
                and abs(p1.price - p5.price) <= max(1.0 * local_atr, 0.35 * hs_height)
                and abs(p4.price - p2.price) <= 0.5 * hs_height
                and _balanced(p1.index, p3.index, p5.index)
            ):
                dx = max(1, p4.index - p2.index)
                slope = (p4.price - p2.price) / dx
                is_invalidated = bool(p5.index < n - 1 and np.any(closes[p5.index + 1 :] < p3.price - 0.5 * local_atr))
                if not is_invalidated and p5.index < n - 1:
                    for k in range(p5.index + 1, n):
                        neck_k = p2.price + slope * (k - p2.index)
                        if closes[k] > neck_k + 0.35 * local_atr:
                            break
                        if closes[k] < p5.price - 0.5 * local_atr:
                            is_invalidated = True
                            break
                neck_at_head = p2.price + slope * (p3.index - p2.index)
                height = neck_at_head - p3.price
                ok_leg, orig_idx, orig_price = (
                    _resolve_prior_trend_and_origin(p1.index, p3.price, neck_at_head, height, span_5, local_atr, "bullish")
                    if height >= min_height_mult * local_atr
                    else (False, None, None)
                )
                if ok_leg:
                    neck_proj = p2.price + slope * (last_idx - p2.index)
                    measured = neck_proj + height
                    if neck_proj > 0:
                        origin_fields, pts_list = _build_origin_fields(
                            orig_idx, orig_price, "bullish", height, local_atr, (p1, p2, p3, p4, p5)
                        )
                        detected.append(
                            {
                                "pattern_type": "head_shoulders_bottom",
                                "label": "头肩底",
                                "bias": "bullish",
                                "invalidated": is_invalidated,
                                **({"status_hint": "previous"} if is_invalidated else {}),
                                **origin_fields,
                                "start_idx": p1.index,
                                "end_idx": p5.index,
                                "points": pts_list,
                                "neckline_points": [
                                    {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                    {"time": p4.time, "ts": p4.ts, "price": round(p4.price, 4)},
                                    {"time": last_time, "ts": last_ts, "price": round(neck_proj, 4)},
                                ],
                                "top_bottom_price": round(p3.price, 4),
                                "neckline_price": round(neck_proj, 4),
                                "measured_move_price": round(measured, 4),
                                "priority": 2,
                            }
                        )
            else:
                max_l = max(p1.price, p3.price, p5.price)
                min_l = min(p1.price, p3.price, p5.price)
                tri_height = max(p2.price, p4.price) - min_l
                if (
                    max_l - min_l <= 1.0 * local_atr
                    and max_l - min_l <= 0.35 * tri_height
                    and _balanced(p1.index, p3.index, p5.index)
                ):
                    is_invalidated = bool(p5.index < n - 1 and np.any(closes[p5.index + 1 :] < min_l - 0.5 * local_atr))
                    bot_p = (p1.price + p3.price + p5.price) / 3.0
                    neck_p = max(p2.price, p4.price)
                    height = neck_p - min_l
                    ok_leg, orig_idx, orig_price = (
                        _resolve_prior_trend_and_origin(p1.index, min_l, neck_p, height, span_5, local_atr, "bullish")
                        if height >= min_height_mult * local_atr
                        else (False, None, None)
                    )
                    if ok_leg:
                        measured = neck_p + height
                        origin_fields, pts_list = _build_origin_fields(
                            orig_idx, orig_price, "bullish", height, local_atr, (p1, p2, p3, p4, p5)
                        )
                        pat_dict = {
                            "pattern_type": "triple_bottom",
                            "label": "三重底",
                            "bias": "bullish",
                            "invalidated": is_invalidated,
                            **({"status_hint": "previous"} if is_invalidated else {}),
                            **origin_fields,
                            "start_idx": p1.index,
                            "end_idx": p5.index,
                            "points": pts_list,
                            "neckline_points": [
                                {"time": p2.time, "ts": p2.ts, "price": round(neck_p, 4)},
                                {"time": last_time, "ts": last_ts, "price": round(neck_p, 4)},
                            ],
                            "top_bottom_price": round(bot_p, 4),
                            "neckline_price": round(neck_p, 4),
                            "measured_move_price": round(measured, 4),
                            "priority": 2.5,
                        }
                        if is_invalidated and span_5 >= 6 and height <= 0.22 * full_250_range:
                            pat_dict["_degrade_zone"] = {
                                "start_idx": p1.index,
                                "end_idx": p5.index,
                                "price_low": round(min_l, 4),
                                "price_high": round(neck_p, 4),
                                "touches": 5,
                            }
                        detected.append(pat_dict)

    # 2. Confirmed M-Top / W-Bottom (3 confirmed pivots + preceding P0 anchor when available)
    for i in range(len(conf_pivots) - 2):
        p1, p2, p3 = conf_pivots[i : i + 3]
        if p3.index < recency_limit:
            continue
        local_atr = max(float(atr_arr[p3.index]), 1e-6)
        pts_seq = (conf_pivots[i - 1], p1, p2, p3) if i >= 1 else (p1, p2, p3)

        if p1.kind == "high" and p2.kind == "low" and p3.kind == "high":
            max_h = max(p1.price, p3.price)
            height = max_h - p2.price
            span_mw = p3.index - p1.index
            if (
                span_mw >= min_sep
                and abs(p1.price - p3.price) <= 1.0 * local_atr
                and abs(p1.price - p3.price) <= 0.35 * height
            ):
                is_invalidated = bool(
                    np.any(closes[p3.index :] > p1.price + 0.5 * local_atr)
                    or (p3.index < n - 1 and np.any(closes[p3.index + 1 :] > max_h + 0.5 * local_atr))
                )
                post_c = closes[p3.index + 1 :] if p3.index < n - 1 else np.empty(0, dtype=np.float64)
                break_hits = np.where(post_c < p2.price - 0.35 * local_atr)[0]
                true_neck_break = False
                if len(break_hits) > 0:
                    k_break = p3.index + 1 + int(break_hits[0])
                    if max_h - float(np.min(lows[k_break:])) >= 2.5 * local_atr:
                        true_neck_break = True
                eff_min_height = 1.5 if true_neck_break else min_height_mult
                top_p = 0.5 * (p1.price + p3.price)
                ok_leg, orig_idx, orig_price = (
                    _resolve_prior_trend_and_origin(p1.index, max_h, p2.price, height, span_mw, local_atr, "bearish")
                    if height >= eff_min_height * local_atr
                    else (False, None, None)
                )
                if ok_leg:
                    measured = p2.price - height
                    if measured > 0:
                        origin_fields, pts_list = _build_origin_fields(
                            orig_idx, orig_price, "bearish", height, local_atr, (p1, p2, p3)
                        )
                        pat_dict = {
                            "pattern_type": "double_top",
                            "label": "M顶",
                            "bias": "bearish",
                            "invalidated": is_invalidated,
                            **({"status_hint": "previous"} if is_invalidated else {}),
                            **origin_fields,
                            "start_idx": p1.index,
                            "end_idx": p3.index,
                            "points": pts_list,
                            "neckline_points": [
                                {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                {"time": last_time, "ts": last_ts, "price": round(p2.price, 4)},
                            ],
                            "top_bottom_price": round(top_p, 4),
                            "neckline_price": round(p2.price, 4),
                            "measured_move_price": round(measured, 4),
                            "priority": 1,
                        }
                        if is_invalidated and span_mw >= 6 and height <= 0.22 * full_250_range:
                            pat_dict["_degrade_zone"] = {
                                "start_idx": p1.index,
                                "end_idx": p3.index,
                                "price_low": round(p2.price, 4),
                                "price_high": round(max_h, 4),
                                "touches": 3,
                            }
                        detected.append(pat_dict)

        elif p1.kind == "low" and p2.kind == "high" and p3.kind == "low":
            min_l = min(p1.price, p3.price)
            height = p2.price - min_l
            span_mw = p3.index - p1.index
            if (
                span_mw >= min_sep
                and abs(p1.price - p3.price) <= 1.0 * local_atr
                and abs(p1.price - p3.price) <= 0.35 * height
            ):
                is_invalidated = bool(
                    np.any(closes[p3.index :] < p1.price - 0.5 * local_atr)
                    or (p3.index < n - 1 and np.any(closes[p3.index + 1 :] < min_l - 0.5 * local_atr))
                )
                post_c = closes[p3.index + 1 :] if p3.index < n - 1 else np.empty(0, dtype=np.float64)
                break_hits = np.where(post_c > p2.price + 0.35 * local_atr)[0]
                true_neck_break = False
                if len(break_hits) > 0:
                    k_break = p3.index + 1 + int(break_hits[0])
                    if float(np.max(highs[k_break:])) - min_l >= 2.5 * local_atr:
                        true_neck_break = True
                eff_min_height = 1.5 if true_neck_break else min_height_mult
                bot_p = 0.5 * (p1.price + p3.price)
                ok_leg, orig_idx, orig_price = (
                    _resolve_prior_trend_and_origin(p1.index, min_l, p2.price, height, span_mw, local_atr, "bullish")
                    if height >= eff_min_height * local_atr
                    else (False, None, None)
                )
                if ok_leg:
                    measured = p2.price + height
                    origin_fields, pts_list = _build_origin_fields(
                        orig_idx, orig_price, "bullish", height, local_atr, (p1, p2, p3)
                    )
                    pat_dict = {
                        "pattern_type": "double_bottom",
                        "label": "W底",
                        "bias": "bullish",
                        "invalidated": is_invalidated,
                        **({"status_hint": "previous"} if is_invalidated else {}),
                        **origin_fields,
                        "start_idx": p1.index,
                        "end_idx": p3.index,
                        "points": pts_list,
                        "neckline_points": [
                            {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                            {"time": last_time, "ts": last_ts, "price": round(p2.price, 4)},
                        ],
                        "top_bottom_price": round(bot_p, 4),
                        "neckline_price": round(p2.price, 4),
                        "measured_move_price": round(measured, 4),
                        "priority": 1,
                    }
                    if is_invalidated and span_mw >= 6 and height <= 0.22 * full_250_range:
                        pat_dict["_degrade_zone"] = {
                            "start_idx": p1.index,
                            "end_idx": p3.index,
                            "price_low": round(min_l, 4),
                            "price_high": round(p2.price, 4),
                            "touches": 3,
                        }
                    detected.append(pat_dict)

    # 3. Live forming M-Top / W-Bottom on the 3rd leg (P0 -> P1 -> P2 -> P3_live)
    p0, p1, p2 = (conf_pivots[-3], conf_pivots[-2], conf_pivots[-1]) if len(conf_pivots) >= 3 else (None, None, None)
    if p2 is not None and p2.index < n - 1:
        if p0.kind == "low" and p1.kind == "high" and p2.kind == "low":
            rel_h2 = int(np.argmax(highs[p2.index + 1 :]))
            idx_h2 = p2.index + 1 + rel_h2
            curr_high = float(highs[idx_h2])
            local_atr = max(float(atr_arr[idx_h2]), 1e-6)
            max_h = max(p1.price, curr_high)
            height = max_h - p2.price
            if (
                idx_h2 >= n - 6
                and idx_h2 - p1.index >= min_sep
                and abs(curr_high - p1.price) <= 1.0 * local_atr
                and abs(curr_high - p1.price) <= 0.35 * height
                and height >= min_height_mult * local_atr
                and latest_close <= p1.price + 0.5 * local_atr
                and (idx_h2 == n - 1 or not np.any(closes[idx_h2 + 1 :] > max(p1.price, curr_high) + 0.5 * local_atr))
            ):
                ok_leg, orig_idx, orig_price = _resolve_prior_trend_and_origin(
                    p1.index, max_h, p2.price, height, idx_h2 - p1.index, local_atr, "bearish"
                )
                top_p = 0.5 * (p1.price + curr_high)
                measured = p2.price - height
                if ok_leg and measured > 0:
                    p3_live = SwingPoint(
                        index=idx_h2,
                        time=times[idx_h2],
                        ts=ts_arr[idx_h2],
                        price=curr_high,
                        kind="high",
                        prominence_atr=height / local_atr,
                    )
                    origin_fields, pts_list = _build_origin_fields(
                        orig_idx, orig_price, "bearish", height, local_atr, (p1, p2, p3_live)
                    )
                    detected.append(
                        {
                            "pattern_type": "double_top",
                            "label": "M顶",
                            "bias": "bearish",
                            **origin_fields,
                            "start_idx": p1.index,
                            "end_idx": idx_h2,
                            "points": pts_list,
                            "neckline_points": [
                                {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                {"time": last_time, "ts": last_ts, "price": round(p2.price, 4)},
                            ],
                            "top_bottom_price": round(top_p, 4),
                            "neckline_price": round(p2.price, 4),
                            "measured_move_price": round(measured, 4),
                            "priority": 3,
                        }
                    )
        elif p0.kind == "high" and p1.kind == "low" and p2.kind == "high":
            rel_l2 = int(np.argmin(lows[p2.index + 1 :]))
            idx_l2 = p2.index + 1 + rel_l2
            curr_low = float(lows[idx_l2])
            local_atr = max(float(atr_arr[idx_l2]), 1e-6)
            min_l = min(p1.price, curr_low)
            height = p2.price - min_l
            if (
                idx_l2 >= n - 6
                and idx_l2 - p1.index >= min_sep
                and abs(curr_low - p1.price) <= 1.0 * local_atr
                and abs(curr_low - p1.price) <= 0.35 * height
                and height >= min_height_mult * local_atr
                and latest_close >= p1.price - 0.5 * local_atr
                and (idx_l2 == n - 1 or not np.any(closes[idx_l2 + 1 :] < min(p1.price, curr_low) - 0.5 * local_atr))
            ):
                ok_leg, orig_idx, orig_price = _resolve_prior_trend_and_origin(
                    p1.index, min_l, p2.price, height, idx_l2 - p1.index, local_atr, "bullish"
                )
                if ok_leg:
                    bot_p = 0.5 * (p1.price + curr_low)
                    measured = p2.price + height
                    p3_live = SwingPoint(
                        index=idx_l2,
                        time=times[idx_l2],
                        ts=ts_arr[idx_l2],
                        price=curr_low,
                        kind="low",
                        prominence_atr=height / local_atr,
                    )
                    origin_fields, pts_list = _build_origin_fields(
                        orig_idx, orig_price, "bullish", height, local_atr, (p1, p2, p3_live)
                    )
                    detected.append(
                        {
                            "pattern_type": "double_bottom",
                            "label": "W底",
                            "bias": "bullish",
                            **origin_fields,
                            "start_idx": p1.index,
                            "end_idx": idx_l2,
                            "points": pts_list,
                            "neckline_points": [
                                {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                {"time": last_time, "ts": last_ts, "price": round(p2.price, 4)},
                            ],
                            "top_bottom_price": round(bot_p, 4),
                            "neckline_price": round(p2.price, 4),
                            "measured_move_price": round(measured, 4),
                            "priority": 3,
                        }
                    )

    # 4. Live forming Triple Top / Triple Bottom (P0 -> H1 -> L1 -> H2 -> L2 -> H3_live or mirror)
    if len(conf_pivots) >= 5:
        tp0, tp1, tp2, tp3, tp4 = conf_pivots[-5], conf_pivots[-4], conf_pivots[-3], conf_pivots[-2], conf_pivots[-1]
        if tp4.index < n - 1:
            if tp0.kind == "low" and tp1.kind == "high" and tp2.kind == "low" and tp3.kind == "high" and tp4.kind == "low":
                rel_h3 = int(np.argmax(highs[tp4.index + 1 :]))
                idx_h3 = tp4.index + 1 + rel_h3
                curr_high = float(highs[idx_h3])
                local_atr = max(float(atr_arr[idx_h3]), 1e-6)
                max_h = max(tp1.price, tp3.price, curr_high)
                min_h = min(tp1.price, tp3.price, curr_high)
                neck_p = min(tp2.price, tp4.price)
                height = max_h - neck_p
                if (
                    idx_h3 >= n - 6
                    and max_h - min_h <= 1.0 * local_atr
                    and max_h - min_h <= 0.35 * height
                    and _balanced(tp1.index, tp3.index, idx_h3)
                    and height >= min_height_mult * local_atr
                    and latest_close <= max_h + 0.5 * local_atr
                    and (idx_h3 == n - 1 or not np.any(closes[idx_h3 + 1 :] > max_h + 0.5 * local_atr))
                ):
                    ok_leg, orig_idx, orig_price = _resolve_prior_trend_and_origin(
                        tp1.index, max_h, neck_p, height, idx_h3 - tp1.index, local_atr, "bearish"
                    )
                    top_p = (tp1.price + tp3.price + curr_high) / 3.0
                    measured = neck_p - height
                    if ok_leg and measured > 0:
                        p5_live = SwingPoint(
                            index=idx_h3,
                            time=times[idx_h3],
                            ts=ts_arr[idx_h3],
                            price=curr_high,
                            kind="high",
                            prominence_atr=height / local_atr,
                        )
                        origin_fields, pts_list = _build_origin_fields(
                            orig_idx, orig_price, "bearish", height, local_atr, (tp1, tp2, tp3, tp4, p5_live)
                        )
                        detected.append(
                            {
                                "pattern_type": "triple_top",
                                "label": "三重顶",
                                "bias": "bearish",
                                **origin_fields,
                                "start_idx": tp1.index,
                                "end_idx": idx_h3,
                                "points": pts_list,
                                "neckline_points": [
                                    {"time": tp2.time, "ts": tp2.ts, "price": round(neck_p, 4)},
                                    {"time": last_time, "ts": last_ts, "price": round(neck_p, 4)},
                                ],
                                "top_bottom_price": round(top_p, 4),
                                "neckline_price": round(neck_p, 4),
                                "measured_move_price": round(measured, 4),
                                "priority": 3.5,
                            }
                        )
            elif tp0.kind == "high" and tp1.kind == "low" and tp2.kind == "high" and tp3.kind == "low" and tp4.kind == "high":
                rel_l3 = int(np.argmin(lows[tp4.index + 1 :]))
                idx_l3 = tp4.index + 1 + rel_l3
                curr_low = float(lows[idx_l3])
                local_atr = max(float(atr_arr[idx_l3]), 1e-6)
                max_l = max(tp1.price, tp3.price, curr_low)
                min_l = min(tp1.price, tp3.price, curr_low)
                neck_p = max(tp2.price, tp4.price)
                height = neck_p - min_l
                if (
                    idx_l3 >= n - 6
                    and max_l - min_l <= 1.0 * local_atr
                    and max_l - min_l <= 0.35 * height
                    and _balanced(tp1.index, tp3.index, idx_l3)
                    and height >= min_height_mult * local_atr
                    and latest_close >= min_l - 0.5 * local_atr
                    and (idx_l3 == n - 1 or not np.any(closes[idx_l3 + 1 :] < min_l - 0.5 * local_atr))
                ):
                    ok_leg, orig_idx, orig_price = _resolve_prior_trend_and_origin(
                        tp1.index, min_l, neck_p, height, idx_l3 - tp1.index, local_atr, "bullish"
                    )
                    if ok_leg:
                        bot_p = (tp1.price + tp3.price + curr_low) / 3.0
                        measured = neck_p + height
                        p5_live = SwingPoint(
                            index=idx_l3,
                            time=times[idx_l3],
                            ts=ts_arr[idx_l3],
                            price=curr_low,
                            kind="low",
                            prominence_atr=height / local_atr,
                        )
                        origin_fields, pts_list = _build_origin_fields(
                            orig_idx, orig_price, "bullish", height, local_atr, (tp1, tp2, tp3, tp4, p5_live)
                        )
                        detected.append(
                            {
                                "pattern_type": "triple_bottom",
                                "label": "三重底",
                                "bias": "bullish",
                                **origin_fields,
                                "start_idx": tp1.index,
                                "end_idx": idx_l3,
                                "points": pts_list,
                                "neckline_points": [
                                    {"time": tp2.time, "ts": tp2.ts, "price": round(neck_p, 4)},
                                    {"time": last_time, "ts": last_ts, "price": round(neck_p, 4)},
                                ],
                                "top_bottom_price": round(bot_p, 4),
                                "neckline_price": round(neck_p, 4),
                                "measured_move_price": round(measured, 4),
                                "priority": 3.5,
                            }
                        )

    # 5. Merge strict triangles, wedges, parallel channels, and rounding tops / bottoms (same timeframe only)
    detected.extend(detect_triangles_wedges_channels(df, atr, conf_pivots, timeframe))
    detected.extend(detect_rounding_top_bottom(df, atr, conf_pivots, timeframe))

    if not detected:
        return [], []

    # 2026-12-21: last_confirmed_pivot_idx 仅用于判定经典形态 ongoing vs previous 生命周期状态，
    # 不影响任何斜率/几何/ZigZag 输出；保留 pivots[-1].index 以兼容右端未反转大波段（如 513120 1w）。
    last_confirmed_pivot_idx = pivots[-1].index if pivots else last_idx
    for pat in detected:
        pat["invalidated"] = bool(pat.get("invalidated", False))
        if pat["invalidated"]:
            pat.pop("status_hint", None)
            pat["status"] = "invalidated"
        elif pat.get("status_hint") in ("previous", "ongoing"):
            pat["status"] = pat.pop("status_hint")
        else:
            pat.pop("status_hint", None)
            pat["status"] = "ongoing" if pat["end_idx"] >= last_confirmed_pivot_idx else "previous"

    # Unified mutually exclusive lifecycle selector (<= 2: at most 1 ongoing, at most 1 previous)
    max_keep = min(2, max(1, int(max_patterns))) if max_patterns != 1 else 2
    valid_cands = [c for c in detected if not c["invalidated"]]
    valid_ongoing = sorted(
        [c for c in valid_cands if c["status"] == "ongoing"],
        key=lambda d: (d["end_idx"], d["priority"], len(d["points"])),
        reverse=True,
    )
    valid_prev = sorted(
        [c for c in valid_cands if c["status"] == "previous"],
        key=lambda d: (d["end_idx"], d["priority"], len(d["points"])),
        reverse=True,
    )

    selected: list[dict] = []
    dominant: dict | None = None
    if valid_ongoing:
        dominant = valid_ongoing[0]
    elif valid_prev:
        dominant = valid_prev[0]

    if dominant is not None:
        selected.append(dominant)
        # Opposite-direction invalidation check against older non-channel structures overlapping dominant's tail
        for q in detected:
            if q is dominant or q["invalidated"]:
                continue
            if (
                q["end_idx"] <= dominant["end_idx"]
                and q.get("bias") != dominant.get("bias")
                and q.get("geometry_kind") != "channel"
                and dominant["start_idx"] <= q["end_idx"] + 2
            ):
                q["invalidated"] = True
                q["status"] = "invalidated"

        if len(selected) < max_keep:
            second_pick: dict | None = None
            if dominant["status"] == "ongoing":
                non_overlap_valid_prev = sorted(
                    [
                        c
                        for c in detected
                        if c is not dominant
                        and not c["invalidated"]
                        and c["status"] == "previous"
                        and c["end_idx"] <= dominant["start_idx"] + 2
                    ],
                    key=lambda d: (d["end_idx"], d["priority"], len(d["points"])),
                    reverse=True,
                )
                if non_overlap_valid_prev:
                    second_pick = non_overlap_valid_prev[0]
                else:
                    invalid_sorted = sorted(
                        [c for c in detected if c is not dominant and c["invalidated"]],
                        key=lambda d: (d["end_idx"], d["priority"], len(d["points"])),
                        reverse=True,
                    )
                    if invalid_sorted:
                        second_pick = invalid_sorted[0]
            else:
                # dominant["status"] == "previous": 2nd slot only allows invalidated with end_idx < dominant["end_idx"]
                invalid_sorted = sorted(
                    [
                        c
                        for c in detected
                        if c is not dominant and c["invalidated"] and c["end_idx"] < dominant["end_idx"]
                    ],
                    key=lambda d: (d["end_idx"], d["priority"], len(d["points"])),
                    reverse=True,
                )
                if invalid_sorted:
                    second_pick = invalid_sorted[0]
            if second_pick is not None:
                selected.append(second_pick)
    else:
        invalid_sorted = sorted(
            [c for c in detected if c["invalidated"]],
            key=lambda d: (d["end_idx"], d["priority"], len(d["points"])),
            reverse=True,
        )
        if invalid_sorted:
            selected.append(invalid_sorted[0])

    key_levels: list[dict] = []
    patterns_out: list[dict] = []

    for idx, pat in enumerate(selected):
        is_inv = bool(pat.get("invalidated", False))
        base_label = pat["label"]
        display_label = f"{base_label}（已失效）" if (is_inv and not base_label.endswith("（已失效）")) else base_label
        pat_clean = {k: v for k, v in pat.items() if k not in {"start_idx", "end_idx", "priority", "_degrade_zone"}}
        pat_clean["id"] = f"{timeframe}_pattern_{idx}"
        pat_clean["end_ts"] = last_ts
        pat_clean["label"] = display_label
        pat_clean["invalidated"] = is_inv
        patterns_out.append(pat_clean)

        label_prefix = base_label
        pat_level_start = len(key_levels)
        # 2026-12-12 (#187 有始有终): top/bottom line starts at the first pattern top/bottom (skip the P0
        # origin anchor), measured-move line starts at the neckline start; only pattern_origin uses origin_ts.
        pts_all = pat.get("points", [])
        has_origin = "origin_ts" in pat and len(pts_all) >= 2 and pts_all[0].get("ts") == pat["origin_ts"]
        if has_origin:
            tb_start_ts = int(pts_all[1]["ts"])
        elif pts_all:
            tb_start_ts = int(pts_all[0]["ts"])
        else:
            tb_start_ts = int(pat["start_ts"])
        mm_start_ts = int(pat["neckline_points"][0]["ts"]) if pat.get("neckline_points") else tb_start_ts

        if pat.get("geometry_kind") in {"channel", "wedge", "triangle"}:
            key_levels.append(
                {
                    "id": f"{timeframe}_pat_upper_{idx}",
                    "pattern_id": pat_clean["id"],
                    "bias": pat["bias"],
                    "timeframe": timeframe,
                    "type": "pattern_upper",
                    "kind": "line",
                    "label": f"{label_prefix}上沿",
                    "pattern_type": pat["pattern_type"],
                    "pattern_label": label_prefix,
                    "points": pat["upper_points"],
                    "price_ref": pat["top_bottom_price"],
                    "price_low": pat["top_bottom_price"],
                    "price_high": pat["top_bottom_price"],
                    "touches": int(pat.get("upper_touches") or 2),
                    "start_ts": pat["upper_points"][0]["ts"],
                    "end_ts": pat["upper_points"][-1]["ts"],
                }
            )
            key_levels.append(
                {
                    "id": f"{timeframe}_pat_lower_{idx}",
                    "pattern_id": pat_clean["id"],
                    "bias": pat["bias"],
                    "timeframe": timeframe,
                    "type": "pattern_lower",
                    "kind": "line",
                    "label": f"{label_prefix}下沿",
                    "pattern_type": pat["pattern_type"],
                    "pattern_label": label_prefix,
                    "points": pat["lower_points"],
                    "price_ref": pat["neckline_price"],
                    "price_low": pat["neckline_price"],
                    "price_high": pat["neckline_price"],
                    "touches": int(pat.get("lower_touches") or 2),
                    "start_ts": pat["lower_points"][0]["ts"],
                    "end_ts": pat["lower_points"][-1]["ts"],
                }
            )
            continue

        tb_suffix = "顶线" if pat["bias"] == "bearish" else "底线"
        key_levels.append(
            {
                "id": f"{timeframe}_pat_tb_{idx}",
                "pattern_id": pat_clean["id"],
                "bias": pat["bias"],
                "timeframe": timeframe,
                "type": "pattern_top_bottom",
                "kind": "line",
                "label": f"{label_prefix}{tb_suffix}",
                "pattern_type": pat["pattern_type"],
                "pattern_label": label_prefix,
                "price_ref": pat["top_bottom_price"],
                "price_low": pat["top_bottom_price"],
                "price_high": pat["top_bottom_price"],
                "start_ts": tb_start_ts,
                "end_ts": last_ts,
            }
        )
        key_levels.append(
            {
                "id": f"{timeframe}_pat_neck_{idx}",
                "pattern_id": pat_clean["id"],
                "bias": pat["bias"],
                "timeframe": timeframe,
                "type": "pattern_neckline",
                "kind": "line",
                "label": f"{label_prefix}颈线",
                "pattern_type": pat["pattern_type"],
                "pattern_label": label_prefix,
                "price_ref": pat["neckline_price"],
                "price_low": pat["neckline_price"],
                "price_high": pat["neckline_price"],
                "points": pat["neckline_points"],
                "start_ts": pat["neckline_points"][0]["ts"],
                "end_ts": last_ts,
            }
        )
        key_levels.append(
            {
                "id": f"{timeframe}_pat_mm_{idx}",
                "pattern_id": pat_clean["id"],
                "bias": pat["bias"],
                "timeframe": timeframe,
                "type": "pattern_measured_move",
                "kind": "line",
                "label": f"{label_prefix}1倍目标",
                "pattern_type": pat["pattern_type"],
                "pattern_label": label_prefix,
                "price_ref": pat["measured_move_price"],
                "price_low": pat["measured_move_price"],
                "price_high": pat["measured_move_price"],
                "start_ts": mm_start_ts,
                "end_ts": last_ts,
            }
        )
        if "origin_price" in pat:
            origin_suffix = "起涨点（前1倍）" if pat["bias"] == "bearish" else "起跌点（前1倍）"
            key_levels.append(
                {
                    "id": f"{timeframe}_pat_origin_{idx}",
                    "pattern_id": pat_clean["id"],
                    "bias": pat["bias"],
                    "timeframe": timeframe,
                    "type": "pattern_origin",
                    "kind": "line",
                    "label": f"{label_prefix}{origin_suffix}",
                    "pattern_type": pat["pattern_type"],
                    "pattern_label": label_prefix,
                    "price_ref": pat["origin_price"],
                    "price_low": pat["origin_price"],
                    "price_high": pat["origin_price"],
                    "start_ts": pat["origin_ts"],
                    "end_ts": last_ts,
                }
            )

        pat_status = pat_clean.get("status", "ongoing")
        for lv in key_levels[pat_level_start:]:
            lv["status"] = pat_status
            lv["pattern_label"] = display_label
            if is_inv:
                lv["invalidated"] = True
                lv["counted_in_score"] = False
                lv["score"] = 0.0
                if not str(lv.get("label", "")).endswith("（已失效）"):
                    lv["label"] = f"{lv['label']}（已失效）"

        dz = pat.get("_degrade_zone")
        if is_inv and isinstance(dz, dict):
            z_s, z_e = int(dz["start_idx"]), int(dz["end_idx"])
            z_lo, z_hi = float(dz["price_low"]), float(dz["price_high"])
            key_levels.append(
                {
                    "id": f"{timeframe}_pat_degraded_zone_{idx}",
                    "timeframe": timeframe,
                    "type": "consolidation_zone",
                    "kind": "band",
                    "label": f"盘整中枢（原{base_label}降级）",
                    "bars_count": z_e - z_s + 1,
                    "price_ref": round(0.5 * (z_lo + z_hi), 4),
                    "price_low": z_lo,
                    "price_high": z_hi,
                    "start_time": times[z_s],
                    "end_time": times[z_e],
                    "start_ts": ts_arr[z_s],
                    "end_ts": ts_arr[z_e],
                    "touches": int(dz["touches"]),
                    "degraded_from_pattern": True,
                    "invalidated": False,
                }
            )

    return key_levels, patterns_out


def detect_fib_and_leg_poc(
    df: pd.DataFrame,
    atr: pd.Series,
    pivots: list[SwingPoint],
    timeframe: str,
    ratios: tuple[float, ...] = (0.382, 0.5, 0.618),
) -> tuple[list[dict], dict | None]:
    """Anchor Fibonacci retracement + leg VP POC to the most recent significant major trend leg.

    Requires leg range >= max(4.0 * ATR, 6% of mid_price) and span >= 12 bars.
    Falls back to the largest macro leg in the window if no single ZigZag leg qualifies.
    """
    if df.empty or len(pivots) < 2:
        return [], None

    n = len(df)
    mean_atr = max(float(atr.mean()), 1e-6)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    latest_ts = ts_arr[-1]

    def _is_major_leg(p_a: SwingPoint, p_b: SwingPoint) -> bool:
        mid = 0.5 * (p_a.price + p_b.price)
        min_amp = max(4.0 * mean_atr, 0.06 * mid)
        return (p_b.index - p_a.index) >= 12 and abs(p_b.price - p_a.price) >= min_amp

    chosen_pair: tuple[SwingPoint, SwingPoint] | None = None

    # 1. Search backwards for a single ZigZag leg meeting major criteria
    for i in range(len(pivots) - 1, 0, -1):
        p_start, p_end = pivots[i - 1], pivots[i]
        if _is_major_leg(p_start, p_end):
            chosen_pair = (p_start, p_end)
            break

    # 2. If latest ZigZag legs are small swings, search composite major legs across pivots
    if chosen_pair is None and len(pivots) >= 3:
        best_score = -1.0
        for i in range(len(pivots)):
            for j in range(i + 1, len(pivots)):
                p_start, p_end = pivots[i], pivots[j]
                if p_start.kind == p_end.kind:
                    continue
                if _is_major_leg(p_start, p_end):
                    # Prefer recent and large legs
                    recency = 0.5 + 0.5 * (p_end.index / max(1, n - 1))
                    sc = abs(p_end.price - p_start.price) * recency
                    if sc > best_score:
                        best_score = sc
                        chosen_pair = (p_start, p_end)

    # 3. Fallback: window absolute high <-> absolute low leg
    if chosen_pair is None:
        highs = df["high"].to_numpy(dtype=np.float64)
        lows = df["low"].to_numpy(dtype=np.float64)
        ih = int(np.argmax(highs))
        il = int(np.argmin(lows))
        if ih != il:
            p_h = SwingPoint(ih, times[ih], ts_arr[ih], float(highs[ih]), "high")
            p_l = SwingPoint(il, times[il], ts_arr[il], float(lows[il]), "low")
            chosen_pair = (p_l, p_h) if ih > il else (p_h, p_l)

    if chosen_pair is None:
        return [], None

    p_start, p_end = chosen_pair
    is_up = p_end.price > p_start.price
    span = abs(p_end.price - p_start.price)
    if span <= 0:
        return [], None

    ratio_type_map = {
        0.382: ("fib_382", "黄金分割0.382"),
        0.5: ("fib_500", "黄金分割0.500"),
        0.618: ("fib_618", "黄金分割0.618"),
    }

    key_levels: list[dict] = []
    fib_levels_dict: dict[str, float] = {}

    for r in ratios:
        price = (p_end.price - r * span) if is_up else (p_end.price + r * span)
        price_r = round(float(price), 4)
        fib_levels_dict[str(r)] = price_r
        lv_type, lv_label = ratio_type_map.get(r, (f"fib_{int(round(r * 1000))}", f"黄金分割{r}"))
        key_levels.append(
            {
                "id": f"{timeframe}_{lv_type}",
                "timeframe": timeframe,
                "type": lv_type,
                "kind": "line",
                "label": lv_label,
                "price_ref": price_r,
                "price_low": price_r,
                "price_high": price_r,
                "start_ts": p_start.ts,
                "end_ts": latest_ts,
            }
        )

    leg_poc = compute_leg_vp_poc(df, p_start.index, p_end.index)
    if leg_poc is not None:
        key_levels.append(
            {
                "id": f"{timeframe}_leg_vp_poc",
                "timeframe": timeframe,
                "type": "leg_vp_poc",
                "kind": "line",
                "label": "趋势区间VP POC",
                "price_ref": leg_poc,
                "price_low": leg_poc,
                "price_high": leg_poc,
                "start_ts": p_start.ts,
                "end_ts": latest_ts,
            }
        )

    fib_leg = {
        "direction": "up" if is_up else "down",
        "start_time": p_start.time,
        "start_ts": p_start.ts,
        "start_price": round(float(p_start.price), 4),
        "end_time": p_end.time,
        "end_ts": p_end.ts,
        "end_price": round(float(p_end.price), 4),
        "levels": fib_levels_dict,
        "leg_vp_poc": leg_poc,
    }

    return key_levels, fib_leg
