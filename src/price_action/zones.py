"""Zone detectors: consolidation zones (中枢), significant gaps (跳空缺口), and 1d climax days (爆量日)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.price_action.swings import SwingPoint, format_bar_time, to_unix_ts


def _count_internal_reversals(
    win_h: np.ndarray,
    win_l: np.ndarray,
    rev_thr: float,
) -> int:
    """Count alternating internal swing reversals of size >= ``rev_thr`` inside a window."""
    w = len(win_h)
    if w < 4:
        return 0
    direction = 0
    ext_hi = float(win_h[0])
    ext_lo = float(win_l[0])
    reversals = 0
    for k in range(1, w):
        h_k = float(win_h[k])
        l_k = float(win_l[k])
        if direction == 0:
            if h_k > ext_hi:
                ext_hi = h_k
            if l_k < ext_lo:
                ext_lo = l_k
            if h_k - ext_lo >= rev_thr:
                direction = 1
                ext_hi = h_k
            elif ext_hi - l_k >= rev_thr:
                direction = -1
                ext_lo = l_k
        elif direction == 1:
            if h_k > ext_hi:
                ext_hi = h_k
            elif ext_hi - l_k >= rev_thr:
                reversals += 1
                direction = -1
                ext_lo = l_k
        else:
            if l_k < ext_lo:
                ext_lo = l_k
            elif h_k - ext_lo >= rev_thr:
                reversals += 1
                direction = 1
                ext_hi = h_k
    return reversals


def detect_consolidation_zones(
    df: pd.DataFrame,
    atr: pd.Series,
    swing_highs: list[SwingPoint],
    swing_lows: list[SwingPoint],
    timeframe: str,
    max_zones: int = 2,
) -> list[dict]:
    """Identify compact horizontal consolidation platforms between two trend legs (中枢平台)."""
    n = len(df)
    min_w, max_w = (6, 18) if timeframe == "1w" else (8, 35)
    if n < min_w + 3:
        return []

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]

    full_250_range = float(np.max(highs) - np.min(lows))
    if full_250_range <= 1e-8:
        return []
    max_height_full = 0.30 * full_250_range

    candidates: list[dict] = []

    for w in range(min_w, min(max_w, n - 3) + 1):
        x_centered = np.arange(w, dtype=np.float64) - 0.5 * (w - 1)
        denom = w * (w * w - 1) / 12.0
        if denom <= 0:
            continue

        for start in range(3, n - w + 1):
            end = start + w - 1
            win_atr = max(float(np.mean(atr_arr[start : end + 1])), 1e-6)

            win_h = highs[start : end + 1]
            win_l = lows[start : end + 1]
            win_c = closes[start : end + 1]

            z_low = float(np.quantile(win_l, 0.10))
            z_high = float(np.quantile(win_h, 0.90))
            height = z_high - z_low
            if height < 0.6 * win_atr or height > 2.8 * win_atr or height > max_height_full:
                continue

            inside_close = float(np.mean((win_c >= z_low) & (win_c <= z_high)))
            if inside_close < 0.80:
                continue

            slope = float(np.dot(x_centered, win_c - float(np.mean(win_c)))) / denom
            net_drift = abs(slope * (w - 1))
            if net_drift > 0.45 * height:
                continue

            rev_thr = max(0.32 * height, 0.25 * win_atr)
            reversals = _count_internal_reversals(win_h, win_l, rev_thr)
            if reversals < 3:
                continue

            touch_tol = 0.35 * win_atr
            upper_touches = int(np.sum(np.abs(win_h - z_high) <= touch_tol))
            lower_touches = int(np.sum(np.abs(win_l - z_low) <= touch_tol))
            if upper_touches < 2 or lower_touches < 2:
                continue

            # Entry trend leg: [max(0, start - 35) .. start - 1] must enter from >= 1.8 * win_atr outside
            pre_start = max(0, start - 35)
            pre_h = highs[pre_start:start]
            pre_l = lows[pre_start:start]
            pre_c = closes[pre_start:start]
            pre_min = float(np.min(pre_l))
            pre_max = float(np.max(pre_h))
            entry_up = (z_low - pre_min >= 1.8 * win_atr) and (float(pre_c[-1]) - pre_min >= 1.5 * win_atr)
            entry_dn = (pre_max - z_high >= 1.8 * win_atr) and (pre_max - float(pre_c[-1]) >= 1.5 * win_atr)
            if not (entry_up or entry_dn):
                continue

            # Exit trend leg: [end + 1 .. min(n - 1, end + 35)] breakout >= 1.5 * win_atr, OR ongoing (end >= n - 5)
            if end < n - 5:
                post_end = min(n - 1, end + 35)
                post_h = highs[end + 1 : post_end + 1]
                post_l = lows[end + 1 : post_end + 1]
                post_c = closes[end + 1 : post_end + 1]
                exit_up = (float(np.max(post_h)) - z_high >= 1.5 * win_atr) and (float(np.max(post_c)) > z_high)
                exit_dn = (z_low - float(np.min(post_l)) >= 1.5 * win_atr) and (float(np.min(post_c)) < z_low)
                if not (exit_up or exit_dn):
                    continue

            # Trim leading/trailing bars outside [z_low, z_high] so indices hug the platform
            t_start = start
            t_end = end
            while (t_end - t_start + 1) > min_w and (closes[t_start] < z_low or closes[t_start] > z_high):
                t_start += 1
            while (t_end - t_start + 1) > min_w and (closes[t_end] < z_low or closes[t_end] > z_high):
                t_end -= 1

            drift_ratio = net_drift / max(height, 1e-6)
            flatness = max(0.2, 1.0 - drift_ratio)
            recency = 0.6 + 0.6 * (t_end / max(1, n - 1))
            score = (
                (t_end - t_start + 1)
                * (inside_close ** 2)
                * flatness
                * (1.0 + 0.12 * min(reversals, 8))
                * (1.0 + 0.08 * min(upper_touches + lower_touches, 10))
                * recency
            )
            candidates.append(
                {
                    "start_idx": t_start,
                    "end_idx": t_end,
                    "price_low": z_low,
                    "price_high": z_high,
                    "touches": upper_touches + lower_touches,
                    "overlap_ratio": inside_close,
                    "score": score,
                }
            )

    if not candidates:
        return []

    # Sort by score descending and merge/deduplicate overlapping zones
    candidates.sort(key=lambda c: c["score"], reverse=True)
    selected: list[dict] = []
    for cand in candidates:
        overlaps = False
        for sel in selected:
            # Check both time and price overlap
            t_inter = max(0, min(cand["end_idx"], sel["end_idx"]) - max(cand["start_idx"], sel["start_idx"]) + 1)
            t_union = max(cand["end_idx"], sel["end_idx"]) - min(cand["start_idx"], sel["start_idx"]) + 1
            p_inter = max(0.0, min(cand["price_high"], sel["price_high"]) - max(cand["price_low"], sel["price_low"]))
            p_union = max(cand["price_high"], sel["price_high"]) - min(cand["price_low"], sel["price_low"])
            if p_union > 0 and (p_inter / p_union) > 0.35:
                overlaps = True
                break
            if p_union > 0 and t_inter > 0 and (p_inter / p_union) > 0.15 and (t_inter / max(1, t_union)) > 0.25:
                overlaps = True
                break
        if not overlaps:
            selected.append(cand)
            if len(selected) >= max_zones:
                break

    zones: list[dict] = []
    for idx, z in enumerate(selected):
        p_low = round(float(z["price_low"]), 4)
        p_high = round(float(z["price_high"]), 4)
        p_mid = round(0.5 * (p_low + p_high), 4)
        zones.append(
            {
                "id": f"{timeframe}_zone_{idx}",
                "timeframe": timeframe,
                "type": "consolidation_zone",
                "kind": "band",
                "label": f"中枢区间({z['end_idx'] - z['start_idx'] + 1}bar)",
                "price_ref": p_mid,
                "price_low": p_low,
                "price_high": p_high,
                "start_time": times[z["start_idx"]],
                "end_time": times[z["end_idx"]],
                "start_ts": ts_arr[z["start_idx"]],
                "end_ts": ts_arr[z["end_idx"]],
                "touches": int(z["touches"]),
                "overlap_ratio": round(float(z["overlap_ratio"]), 3),
            }
        )
    return zones


def detect_significant_gaps(
    df: pd.DataFrame,
    atr: pd.Series,
    timeframe: str,
    min_gap_atr: float = 0.35,
    max_gaps: int = 4,
) -> list[dict]:
    """Detect unfilled or recently tested significant price gaps (>= 0.35 * ATR)."""
    n = len(df)
    if n < 3:
        return []

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    latest_time = times[-1]
    latest_ts = ts_arr[-1]
    recent_cutoff = max(0, n - 5)

    gaps: list[dict] = []
    for i in range(1, n):
        ref_atr = max(float(atr_arr[i - 1]), 1e-6)
        direction: str | None = None
        g_low = 0.0
        g_high = 0.0

        if lows[i] > highs[i - 1] and (lows[i] - highs[i - 1]) >= min_gap_atr * ref_atr:
            direction = "up"
            g_low = float(highs[i - 1])
            g_high = float(lows[i])
        elif highs[i] < lows[i - 1] and (lows[i - 1] - highs[i]) >= min_gap_atr * ref_atr:
            direction = "down"
            g_low = float(highs[i])
            g_high = float(lows[i - 1])

        if direction is None:
            continue

        # Check subsequent fill status
        if i + 1 < n:
            sub_lows = lows[i + 1 :]
            sub_highs = highs[i + 1 :]
            if direction == "up":
                filled_completely = bool(np.min(sub_lows) <= g_low)
                if filled_completely:
                    # Keep only if filled/tested within the last 5 bars
                    recent_tested = bool(np.min(lows[max(i + 1, recent_cutoff) :]) <= g_high and np.min(lows[i + 1 : max(i + 1, recent_cutoff)]) > g_low) if max(i + 1, recent_cutoff) > i + 1 else True
                    if not recent_tested:
                        continue
                else:
                    # Trim upper edge if partially filled earlier (keep unfilled portion)
                    min_after = float(np.min(sub_lows))
                    if min_after < g_high:
                        g_high = max(g_low + 1e-5, min_after)
            else:
                filled_completely = bool(np.max(sub_highs) >= g_high)
                if filled_completely:
                    recent_tested = bool(np.max(highs[max(i + 1, recent_cutoff) :]) >= g_low and np.max(highs[i + 1 : max(i + 1, recent_cutoff)]) < g_high) if max(i + 1, recent_cutoff) > i + 1 else True
                    if not recent_tested:
                        continue
                else:
                    max_after = float(np.max(sub_highs))
                    if max_after > g_low:
                        g_low = min(g_high - 1e-5, max_after)

        if (g_high - g_low) < 0.15 * ref_atr:
            continue

        gaps.append(
            {
                "id": f"{timeframe}_gap_{i}",
                "timeframe": timeframe,
                "type": "gap",
                "kind": "band",
                "label": "向上跳空缺口" if direction == "up" else "向下跳空缺口",
                "direction": direction,
                "price_ref": round(0.5 * (g_low + g_high), 4),
                "price_low": round(g_low, 4),
                "price_high": round(g_high, 4),
                "start_time": times[i - 1],
                "end_time": latest_time,
                "start_ts": ts_arr[i - 1],
                "end_ts": latest_ts,
                "gap_atr": round((g_high - g_low) / ref_atr, 2),
                "_bar_idx": i,
            }
        )

    # Keep most recent significant gaps
    gaps.sort(key=lambda x: x["_bar_idx"], reverse=True)
    result = gaps[:max_gaps]
    for g in result:
        g.pop("_bar_idx", None)
    return result


def detect_climax_days(
    df: pd.DataFrame,
    vol_ma20: pd.Series,
    timeframe: str,
    mult: float = 2.0,
    max_climax: int = 5,
) -> tuple[list[dict], list[dict]]:
    """Detect volume climax days (>= 2x Volume MA20) strictly on 1d timeframe.

    Returns ``(key_levels, climax_bars)`` with all qualifying bars in the window in ``climax_bars``.
    """
    if timeframe != "1d" or df.empty:
        return [], []

    n = len(df)
    vols = df["volume"].to_numpy(dtype=np.float64)
    ma20 = vol_ma20.to_numpy(dtype=np.float64)
    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]

    climax_bars: list[dict] = []
    levels: list[dict] = []

    for i in range(5, n):
        if ma20[i] <= 0:
            continue
        ratio = vols[i] / ma20[i]
        if ratio >= mult:
            c_price = round(float(closes[i]), 4)
            bar_info = {
                "time": times[i],
                "ts": ts_arr[i],
                "open": round(float(opens[i]), 4),
                "high": round(float(highs[i]), 4),
                "low": round(float(lows[i]), 4),
                "close": c_price,
                "volume": round(float(vols[i]), 2),
                "volume_ratio": round(float(ratio), 2),
            }
            climax_bars.append(bar_info)
            levels.append(
                {
                    "id": f"1d_climax_{i}",
                    "timeframe": "1d",
                    "type": "climax_day",
                    "kind": "climax",
                    "label": f"爆量日收盘({ratio:.1f}x)",
                    "price_ref": c_price,
                    "price_low": c_price,
                    "price_high": c_price,
                    "bar_time": times[i],
                    "bar_ts": ts_arr[i],
                    "start_ts": ts_arr[i],
                    "end_ts": ts_arr[-1],
                    "volume_ratio": round(float(ratio), 2),
                    "_bar_idx": i,
                }
            )

    # Keep most recent max_climax levels for scoring/display
    levels.sort(key=lambda x: x["_bar_idx"], reverse=True)
    levels = levels[:max_climax]
    for lv in levels:
        lv.pop("_bar_idx", None)

    return levels, climax_bars
