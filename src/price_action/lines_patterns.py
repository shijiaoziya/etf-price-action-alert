"""Horizontal S/R, trendlines, classic chart patterns (M/W/H&S), and trend-leg Fibonacci + leg VP POC."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.price_action.swings import SwingPoint, extract_recent_k_swings, format_bar_time, to_unix_ts
from src.price_action.volume_profile import compute_leg_vp_poc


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

    # Deduplicate all swing points by bar index, keeping highest prominence
    by_idx: dict[int, SwingPoint] = {}
    for pt in swing_highs + swing_lows + pivots:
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
        for i in range(n):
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
    # Keep cleanest 2~3 multi-touch bands (deduplicated within 0.6 * mean_atr)
    dedup_tol = 0.6 * mean_atr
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
    recent_bars = 30 if timeframe == "1w" else 60
    min_idx = max(0, n - recent_bars)
    recent_high_swings = [p for p in all_swings if p.kind == "high" and p.index >= min_idx]
    recent_low_swings = [p for p in all_swings if p.kind == "low" and p.index >= min_idx]

    recent_prior_cands: list[dict] = []
    if recent_high_swings:
        rh = max(recent_high_swings, key=lambda p: (float(p.prominence_atr), float(p.price)))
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
        rl = max(recent_low_swings, key=lambda p: (float(p.prominence_atr), -float(p.price)))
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

    piv_highs = [p for p in (pivots or []) if p.kind == "high"]
    piv_lows = [p for p in (pivots or []) if p.kind == "low"]

    def _merge_swings(a: list[SwingPoint], b: list[SwingPoint]) -> list[SwingPoint]:
        by_idx: dict[int, SwingPoint] = {}
        for s in a + b:
            by_idx[s.index] = s
        return [by_idx[k] for k in sorted(by_idx.keys())]

    def _fit_side(swings_minor: list[SwingPoint], swings_major: list[SwingPoint], is_resistance: bool) -> list[dict]:
        pts = _merge_swings(extract_recent_k_swings(swings_minor, max(recent_k, 8)), swings_major[-8:])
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

                # Strict body non-penetration across ALL bars from p1.index to n - 1:
                # Zero violations allowed on [p1.index, n - 2], and at most a fresh 1-bar breakout on n - 1.
                violated = False
                for b in range(p1.index, n):
                    y_b = p1.price + slope * (b - p1.index)
                    local_atr = max(float(atr_arr[b]), 1e-6)
                    tol = (0.45 * local_atr) if b == last_idx else (0.12 * local_atr)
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

                # Count touches within 0.45 * ATR separated by >= 4 bars
                touch_points: list[tuple[int, float]] = [(p1.index, p1.price)]
                last_t = p1.index
                for b in range(p1.index + 4, n):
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


def detect_classic_patterns(
    df: pd.DataFrame,
    atr: pd.Series,
    pivots: list[SwingPoint],
    timeframe: str,
    max_patterns: int = 1,
) -> tuple[list[dict], list[dict]]:
    """Detect M-top, W-bottom, Head & Shoulders Top/Bottom from ZigZag major pivots.

    Returns ``(key_levels, patterns_geometry)`` with Chinese labels.
    """
    n = len(df)
    if n < 15 or len(pivots) < 3:
        return [], []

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

    detected: list[dict] = []

    # 1. Head & Shoulders Top / Bottom (5 consecutive pivots)
    for i in range(len(pivots) - 4):
        p1, p2, p3, p4, p5 = pivots[i : i + 5]
        if p5.index < recency_limit:
            continue
        local_atr = max(float(atr_arr[p5.index]), 1e-6)

        if p1.kind == "high" and p2.kind == "low" and p3.kind == "high" and p4.kind == "low" and p5.kind == "high":
            if p3.price > max(p1.price, p5.price) + 0.4 * local_atr and abs(p1.price - p5.price) <= 1.3 * local_atr:
                if p5.index < n - 1 and np.any(closes[p5.index + 1 :] > p3.price + 0.5 * local_atr):
                    continue
                dx = max(1, p4.index - p2.index)
                slope = (p4.price - p2.price) / dx
                neck_at_head = p2.price + slope * (p3.index - p2.index)
                height = p3.price - neck_at_head
                if height >= 1.5 * local_atr:
                    neck_proj = p2.price + slope * (last_idx - p2.index)
                    measured = neck_proj - height
                    if neck_proj > 0 and measured > 0:
                        detected.append(
                            {
                                "pattern_type": "head_shoulders_top",
                                "label": "头肩顶",
                                "bias": "bearish",
                                "start_ts": p1.ts,
                                "end_idx": p5.index,
                                "points": [p.to_dict() for p in (p1, p2, p3, p4, p5)],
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

        elif p1.kind == "low" and p2.kind == "high" and p3.kind == "low" and p4.kind == "high" and p5.kind == "low":
            if p3.price < min(p1.price, p5.price) - 0.4 * local_atr and abs(p1.price - p5.price) <= 1.3 * local_atr:
                if p5.index < n - 1 and np.any(closes[p5.index + 1 :] < p3.price - 0.5 * local_atr):
                    continue
                dx = max(1, p4.index - p2.index)
                slope = (p4.price - p2.price) / dx
                neck_at_head = p2.price + slope * (p3.index - p2.index)
                height = neck_at_head - p3.price
                if height >= 1.5 * local_atr:
                    neck_proj = p2.price + slope * (last_idx - p2.index)
                    measured = neck_proj + height
                    if neck_proj > 0:
                        detected.append(
                            {
                                "pattern_type": "head_shoulders_bottom",
                                "label": "头肩底",
                                "bias": "bullish",
                                "start_ts": p1.ts,
                                "end_idx": p5.index,
                                "points": [p.to_dict() for p in (p1, p2, p3, p4, p5)],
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

    # 2. Confirmed M-Top / W-Bottom (3 pivots + preceding P0 anchor when available)
    for i in range(len(pivots) - 2):
        p1, p2, p3 = pivots[i : i + 3]
        if p3.index < recency_limit:
            continue
        local_atr = max(float(atr_arr[p3.index]), 1e-6)
        pts_seq = (pivots[i - 1], p1, p2, p3) if i >= 1 else (p1, p2, p3)

        if p1.kind == "high" and p2.kind == "low" and p3.kind == "high":
            if abs(p1.price - p3.price) <= max(1.2 * local_atr, 0.025 * p1.price):
                if np.any(closes[p3.index :] > p1.price + 0.5 * local_atr) or (
                    p3.index < n - 1 and np.any(closes[p3.index + 1 :] > max(p1.price, p3.price) + 0.5 * local_atr)
                ):
                    continue
                top_p = 0.5 * (p1.price + p3.price)
                height = max(p1.price, p3.price) - p2.price
                if height >= 1.2 * local_atr:
                    measured = p2.price - height
                    if measured > 0:
                        detected.append(
                            {
                                "pattern_type": "double_top",
                                "label": "M顶",
                                "bias": "bearish",
                                "start_ts": pts_seq[0].ts,
                                "end_idx": p3.index,
                                "points": [p.to_dict() for p in pts_seq],
                                "neckline_points": [
                                    {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                    {"time": last_time, "ts": last_ts, "price": round(p2.price, 4)},
                                ],
                                "top_bottom_price": round(top_p, 4),
                                "neckline_price": round(p2.price, 4),
                                "measured_move_price": round(measured, 4),
                                "priority": 1,
                            }
                        )

        elif p1.kind == "low" and p2.kind == "high" and p3.kind == "low":
            if abs(p1.price - p3.price) <= max(1.2 * local_atr, 0.025 * p1.price):
                if np.any(closes[p3.index :] < p1.price - 0.5 * local_atr) or (
                    p3.index < n - 1 and np.any(closes[p3.index + 1 :] < min(p1.price, p3.price) - 0.5 * local_atr)
                ):
                    continue
                bot_p = 0.5 * (p1.price + p3.price)
                height = p2.price - min(p1.price, p3.price)
                if height >= 1.2 * local_atr:
                    measured = p2.price + height
                    detected.append(
                        {
                            "pattern_type": "double_bottom",
                            "label": "W底",
                            "bias": "bullish",
                            "start_ts": pts_seq[0].ts,
                            "end_idx": p3.index,
                            "points": [p.to_dict() for p in pts_seq],
                            "neckline_points": [
                                {"time": p2.time, "ts": p2.ts, "price": round(p2.price, 4)},
                                {"time": last_time, "ts": last_ts, "price": round(p2.price, 4)},
                            ],
                            "top_bottom_price": round(bot_p, 4),
                            "neckline_price": round(p2.price, 4),
                            "measured_move_price": round(measured, 4),
                            "priority": 1,
                        }
                    )

    # 3. Live forming M-Top / W-Bottom on the 3rd leg (P0 -> P1 -> P2 -> P3_live)
    p0, p1, p2 = pivots[-3], pivots[-2], pivots[-1]
    if p2.index < n - 1:
        if p0.kind == "low" and p1.kind == "high" and p2.kind == "low":
            rel_h2 = int(np.argmax(highs[p2.index + 1 :]))
            idx_h2 = p2.index + 1 + rel_h2
            curr_high = float(highs[idx_h2])
            local_atr = max(float(atr_arr[idx_h2]), 1e-6)
            if (
                idx_h2 >= n - 6
                and abs(curr_high - p1.price) <= max(1.0 * local_atr, 0.025 * p1.price)
                and (max(p1.price, curr_high) - p2.price) >= 1.2 * local_atr
                and latest_close <= p1.price + 0.5 * local_atr
                and (idx_h2 == n - 1 or not np.any(closes[idx_h2 + 1 :] > max(p1.price, curr_high) + 0.5 * local_atr))
            ):
                top_p = 0.5 * (p1.price + curr_high)
                height = max(p1.price, curr_high) - p2.price
                measured = p2.price - height
                if measured > 0:
                    p3_live = SwingPoint(
                        index=idx_h2,
                        time=times[idx_h2],
                        ts=ts_arr[idx_h2],
                        price=curr_high,
                        kind="high",
                        prominence_atr=height / local_atr,
                    )
                    detected.append(
                        {
                            "pattern_type": "double_top",
                            "label": "M顶",
                            "bias": "bearish",
                            "start_ts": p0.ts,
                            "end_idx": idx_h2,
                            "points": [p.to_dict() for p in (p0, p1, p2, p3_live)],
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
            if (
                idx_l2 >= n - 6
                and abs(curr_low - p1.price) <= max(1.0 * local_atr, 0.025 * p1.price)
                and (p2.price - min(p1.price, curr_low)) >= 1.2 * local_atr
                and latest_close >= p1.price - 0.5 * local_atr
                and (idx_l2 == n - 1 or not np.any(closes[idx_l2 + 1 :] < min(p1.price, curr_low) - 0.5 * local_atr))
            ):
                bot_p = 0.5 * (p1.price + curr_low)
                height = p2.price - min(p1.price, curr_low)
                measured = p2.price + height
                p3_live = SwingPoint(
                    index=idx_l2,
                    time=times[idx_l2],
                    ts=ts_arr[idx_l2],
                    price=curr_low,
                    kind="low",
                    prominence_atr=height / local_atr,
                )
                detected.append(
                    {
                        "pattern_type": "double_bottom",
                        "label": "W底",
                        "bias": "bullish",
                        "start_ts": p0.ts,
                        "end_idx": idx_l2,
                        "points": [p.to_dict() for p in (p0, p1, p2, p3_live)],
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

    if not detected:
        return [], []

    detected.sort(key=lambda d: (d["end_idx"], d["priority"]), reverse=True)
    selected: list[dict] = []
    for pat in detected:
        if any(abs(pat["end_idx"] - s["end_idx"]) < 5 and pat["bias"] == s["bias"] for s in selected):
            continue
        selected.append(pat)
        if len(selected) >= max_patterns:
            break

    key_levels: list[dict] = []
    patterns_out: list[dict] = []

    for idx, pat in enumerate(selected):
        pat_clean = {k: v for k, v in pat.items() if k not in {"end_idx", "priority"}}
        pat_clean["id"] = f"{timeframe}_pattern_{idx}"
        pat_clean["end_ts"] = last_ts
        patterns_out.append(pat_clean)

        label_prefix = pat["label"]
        tb_suffix = "顶线" if pat["bias"] == "bearish" else "底线"
        p_start_ts = pat["start_ts"]
        key_levels.append(
            {
                "id": f"{timeframe}_pat_tb_{idx}",
                "timeframe": timeframe,
                "type": "pattern_top_bottom",
                "kind": "line",
                "label": f"{label_prefix}{tb_suffix}",
                "pattern_type": pat["pattern_type"],
                "pattern_label": label_prefix,
                "price_ref": pat["top_bottom_price"],
                "price_low": pat["top_bottom_price"],
                "price_high": pat["top_bottom_price"],
                "start_ts": p_start_ts,
                "end_ts": last_ts,
            }
        )
        key_levels.append(
            {
                "id": f"{timeframe}_pat_neck_{idx}",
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
                "timeframe": timeframe,
                "type": "pattern_measured_move",
                "kind": "line",
                "label": f"{label_prefix}1倍目标",
                "pattern_type": pat["pattern_type"],
                "pattern_label": label_prefix,
                "price_ref": pat["measured_move_price"],
                "price_low": pat["measured_move_price"],
                "price_high": pat["measured_move_price"],
                "start_ts": p_start_ts,
                "end_ts": last_ts,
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
