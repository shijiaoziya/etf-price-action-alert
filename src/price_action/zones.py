"""Zone detectors: consolidation zones (中枢), significant gaps (跳空缺口), and 1d climax days (爆量日)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.price_action.swings import SwingPoint, format_bar_time, to_unix_ts


def detect_consolidation_zones(
    df: pd.DataFrame,
    atr: pd.Series,
    swing_highs: list[SwingPoint],
    swing_lows: list[SwingPoint],
    timeframe: str,
    max_zones: int = 2,
) -> list[dict]:
    """Identify horizontal consolidation zones (中枢结构) with high bar overlap and swing clustering."""
    n = len(df)
    if n < 15:
        return []

    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]

    candidates: list[dict] = []
    window_sizes = [15, 22, 32, 45]

    for w in window_sizes:
        if n < w:
            continue
        for start in range(0, n - w + 1, 3):
            end = start + w - 1
            win_atr = max(float(np.mean(atr_arr[start : end + 1])), 1e-6)

            win_h = highs[start : end + 1]
            win_l = lows[start : end + 1]
            win_c = closes[start : end + 1]
            win_o = opens[start : end + 1]

            # Core consolidation band using 15th/85th percentile of highs/lows
            z_low = float(np.quantile(win_l, 0.12))
            z_high = float(np.quantile(win_h, 0.88))
            height = z_high - z_low
            if height < 0.7 * win_atr or height > 4.5 * win_atr:
                continue

            # Overlap ratio: closes & bodies staying within band + tol
            tol = 0.25 * win_atr
            inside_close = np.mean((win_c >= z_low - tol) & (win_c <= z_high + tol))
            body_mid = 0.5 * (win_o + win_c)
            inside_mid = np.mean((body_mid >= z_low) & (body_mid <= z_high))
            if inside_close < 0.78 or inside_mid < 0.75:
                continue

            # Directional drift check: net move across window should be small relative to band height
            net_move = abs(closes[end] - closes[start])
            if net_move > 1.35 * height:
                continue

            # Count upper/lower boundary tests
            touch_tol = 0.40 * win_atr
            upper_touches = int(np.sum(np.abs(win_h - z_high) <= touch_tol))
            lower_touches = int(np.sum(np.abs(win_l - z_low) <= touch_tol))
            swing_in = sum(
                1
                for s in (swing_highs + swing_lows)
                if start <= s.index <= end and (z_low - touch_tol <= s.price <= z_high + touch_tol)
            )
            if upper_touches < 2 or lower_touches < 2:
                continue

            recency = 0.4 + 0.8 * (end / max(1, n - 1))
            score = w * (float(inside_close) ** 1.5) * (1.0 + 0.1 * min(upper_touches + lower_touches + swing_in, 12)) * recency
            candidates.append(
                {
                    "start_idx": start,
                    "end_idx": end,
                    "price_low": z_low,
                    "price_high": z_high,
                    "touches": upper_touches + lower_touches,
                    "overlap_ratio": float(inside_close),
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
    mult: float = 3.0,
    max_climax: int = 5,
) -> tuple[list[dict], list[dict]]:
    """Detect volume climax days (>= 3x Volume MA20) strictly on 1d timeframe.

    Returns ``(key_levels, climax_bars)``.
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
