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
) -> list[dict]:
    """Cluster swing highs/lows within 0.8*ATR into horizontal S/R levels.

    Force-guarantees inclusion of the window's absolute highest high and absolute lowest low,
    then fills remaining slots with highest SNR multi-touch levels deduplicated within 0.8*ATR.
    """
    if df.empty:
        return []

    n = len(df)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    mean_atr = max(float(np.mean(atr_arr)), 1e-6)
    latest_close = float(df["close"].iloc[-1])
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    first_ts = ts_arr[0]
    latest_ts = ts_arr[-1]

    # 1. Mandatory structural extremes: absolute high, absolute low, and top-2 prominent highs/lows
    idx_abs_high = int(np.argmax(highs))
    idx_abs_low = int(np.argmin(lows))
    abs_high_pt = SwingPoint(
        index=idx_abs_high,
        time=times[idx_abs_high],
        ts=ts_arr[idx_abs_high],
        price=float(highs[idx_abs_high]),
        kind="high",
        prominence_atr=99.0,
    )
    abs_low_pt = SwingPoint(
        index=idx_abs_low,
        time=times[idx_abs_low],
        ts=ts_arr[idx_abs_low],
        price=float(lows[idx_abs_low]),
        kind="low",
        prominence_atr=99.0,
    )

    major_highs = sorted([p for p in (pivots + swing_highs) if p.kind == "high"], key=lambda p: p.prominence_atr, reverse=True)
    major_lows = sorted([p for p in (pivots + swing_lows) if p.kind == "low"], key=lambda p: p.prominence_atr, reverse=True)

    mandatory_anchors: list[tuple[SwingPoint, str]] = [
        (abs_high_pt, "前高(区间最高)"),
        (abs_low_pt, "前低(区间最低)"),
    ]

    # 2. Regular pool of recent swings + pivots + top major highs/lows
    pool: list[SwingPoint] = []
    pool.extend(major_highs[:3])
    pool.extend(major_lows[:3])
    pool.extend(extract_recent_k_swings(swing_highs, recent_k))
    pool.extend(extract_recent_k_swings(swing_lows, recent_k))
    pool.extend(extract_recent_k_swings(pivots, recent_k * 2))

    cluster_tol = 0.8 * mean_atr
    touch_tol = 0.40 * mean_atr

    def _count_bar_touches(level_price: float) -> int:
        last_touch_idx = -10
        cnt = 0
        for i in range(n):
            if i - last_touch_idx < 3:
                continue
            if abs(highs[i] - level_price) <= touch_tol or abs(lows[i] - level_price) <= touch_tol:
                cnt += 1
                last_touch_idx = i
        return max(1, cnt)

    selected: list[dict] = []

    # First place mandatory anchors (deduplicated within 0.6 * ATR, preserving exact extreme price)
    for pt, tag in mandatory_anchors:
        if any(abs(pt.price - s["price_ref"]) < cluster_tol for s in selected):
            continue
        touches = _count_bar_touches(pt.price)
        role = "resistance" if pt.price > latest_close else "support"
        selected.append(
            {
                "price_ref": round(float(pt.price), 4),
                "touches": int(touches),
                "role": role,
                "anchor_ts": int(pt.ts),
                "tag": tag,
                "priority": 10.0 + min(touches, 5),
            }
        )
        if len(selected) >= 2:
            # Guarantee absolute high and absolute low; fill remaining slots with strongest multi-touch clusters
            break

    # Cluster remaining pool within 0.6 * ATR
    pool_sorted = sorted(pool, key=lambda p: p.price)
    clusters: list[list[SwingPoint]] = []
    for pt in pool_sorted:
        if not clusters:
            clusters.append([pt])
            continue
        cur_mean = float(np.mean([p.price for p in clusters[-1]]))
        if abs(pt.price - cur_mean) <= cluster_tol:
            clusters[-1].append(pt)
        else:
            clusters.append([pt])

    candidates: list[dict] = []
    for cl in clusters:
        rep = max(cl, key=lambda p: (float(p.prominence_atr), int(p.index)))
        level_price = float(rep.price)
        touches = max(_count_bar_touches(level_price), len({p.index for p in cl}))
        latest_idx = max(p.index for p in cl)
        earliest_ts = min(p.ts for p in cl)
        if touches < 2 and latest_idx < max(0, n - 40):
            continue
        role = "resistance" if level_price > latest_close else "support"
        recency = 0.4 + 0.6 * (latest_idx / max(1, n - 1))
        candidates.append(
            {
                "price_ref": round(level_price, 4),
                "touches": int(touches),
                "role": role,
                "anchor_ts": int(earliest_ts),
                "tag": None,
                "priority": touches * recency,
            }
        )

    candidates.sort(key=lambda c: c["priority"], reverse=True)
    for cand in candidates:
        if len(selected) >= max_levels:
            break
        if any(abs(cand["price_ref"] - s["price_ref"]) < cluster_tol for s in selected):
            continue
        selected.append(cand)

    out: list[dict] = []
    for idx, item in enumerate(selected):
        p = item["price_ref"]
        role_cn = "阻力" if item["role"] == "resistance" else "支撑"
        label = item["tag"] if item["tag"] else f"水平{role_cn}({item['touches']}触)"
        out.append(
            {
                "id": f"{timeframe}_hsr_{idx}",
                "timeframe": timeframe,
                "type": "horizontal_sr",
                "kind": "line",
                "label": label,
                "role": item["role"],
                "touches": item["touches"],
                "price_ref": p,
                "price_low": p,
                "price_high": p,
                "start_ts": item.get("anchor_ts", first_ts),
                "end_ts": latest_ts,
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
