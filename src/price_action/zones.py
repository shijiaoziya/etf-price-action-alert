"""Zone detectors: consolidation zones (中枢), significant gaps (跳空缺口), and 1d climax days (爆量日)."""

from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from src.price_action.swings import SwingPoint, compute_atr, format_bar_time, to_unix_ts

# 2026-12-12 (#179): max consolidation box height / mid price per timeframe.
ZONE_MAX_HEIGHT_PCT = {"1h": 0.05, "1d": 0.08, "1w": 0.14, "1M": 0.20}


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
    max_zones: int = 10,
) -> list[dict]:
    """Identify ALL compact horizontal consolidation platforms (中枢平台) between two trend legs.

    2026-12-12 老板硬要求 (#179): platforms must be NARROW relative to the big move
    (0.5..2.0 ATR trimmed box, <= 3.0 ATR full envelope, <= 16% / 22% of the 250-bar range,
    height / mid capped per timeframe), no single bar range > 2.2 ATR or close jump > 1.8 ATR inside,
    and every time-disjoint qualifying platform is kept (dedup by time overlap only, up to 10).
    """
    n = len(df)
    if timeframe == "1M":
        min_w, max_w = (5, 18)
    elif timeframe == "1w":
        min_w, max_w = (6, 28)
    else:
        min_w, max_w = (8, 60)
    max_height_pct = ZONE_MAX_HEIGHT_PCT.get(timeframe, 0.08)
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
    max_height_full = 0.16 * full_250_range
    max_span_full = 0.22 * full_250_range

    candidates: list[dict] = []

    widths = [w for w in range(min_w, min(max_w, n - 3) + 1) if w <= 24 or (w - 24) % 2 == 0]
    for w in widths:
        x_centered = np.arange(w, dtype=np.float64) - 0.5 * (w - 1)
        denom = w * (w * w - 1) / 12.0
        if denom <= 0:
            continue

        last_start = n - w
        if last_start < 3:
            continue
        # Vectorized pre-filter over every start in [3, n - w] (identical math to the scalar checks)
        H = sliding_window_view(highs, w)[3 : last_start + 1]
        Lw = sliding_window_view(lows, w)[3 : last_start + 1]
        C = sliding_window_view(closes, w)[3 : last_start + 1]
        A_mean = np.maximum(np.mean(sliding_window_view(atr_arr, w)[3 : last_start + 1], axis=1), 1e-6)
        ZL = np.quantile(Lw, 0.10, axis=1)
        ZH = np.quantile(H, 0.90, axis=1)
        HT = ZH - ZL
        FS = np.max(H, axis=1) - np.min(Lw, axis=1)
        MID = 0.5 * (ZH + ZL)
        INS = np.mean((C >= ZL[:, None]) & (C <= ZH[:, None]), axis=1)
        DRIFT = np.abs((C @ x_centered) / denom * (w - 1))
        pre = (
            (HT >= 0.5 * A_mean)
            & (HT <= 2.0 * A_mean)
            & (HT <= max_height_full)
            & (FS <= 3.0 * A_mean)
            & (FS <= max_span_full)
            & (MID > 0)
            & (HT <= max_height_pct * np.maximum(MID, 1e-12))
            # No big candles / jumps inside a platform
            & ~np.any((H - Lw) > 2.2 * A_mean[:, None], axis=1)
            & ~np.any(np.abs(np.diff(C, axis=1)) > 1.8 * A_mean[:, None], axis=1)
            & (INS >= 0.82)
            & (DRIFT <= 0.40 * HT)
        )

        for k in np.flatnonzero(pre):
            start = 3 + int(k)
            end = start + w - 1
            win_atr = float(A_mean[k])
            win_h = highs[start : end + 1]
            win_l = lows[start : end + 1]
            z_low = float(ZL[k])
            z_high = float(ZH[k])
            height = z_high - z_low
            inside_close = float(INS[k])
            net_drift = float(DRIFT[k])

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

    # Sort by score descending; deduplicate by TIME overlap only (same price band at different times is kept)
    candidates.sort(key=lambda c: c["score"], reverse=True)
    selected: list[dict] = []
    for cand in candidates:
        overlaps = False
        w_c = cand["end_idx"] - cand["start_idx"] + 1
        for sel in selected:
            t_inter = max(0, min(cand["end_idx"], sel["end_idx"]) - max(cand["start_idx"], sel["start_idx"]) + 1)
            w_s = sel["end_idx"] - sel["start_idx"] + 1
            if t_inter / max(1, min(w_c, w_s)) > 0.20:
                overlaps = True
                break
        if not overlaps:
            selected.append(cand)
            if len(selected) >= max_zones:
                break
    selected.sort(key=lambda c: c["start_idx"])

    zones: list[dict] = []
    for idx, z in enumerate(selected):
        p_low = round(float(z["price_low"]), 4)
        p_high = round(float(z["price_high"]), 4)
        p_mid = round(0.5 * (p_low + p_high), 4)
        bars_count = int(z["end_idx"] - z["start_idx"] + 1)
        zones.append(
            {
                "id": f"{timeframe}_zone_{idx}",
                "timeframe": timeframe,
                "type": "consolidation_zone",
                "kind": "band",
                "label": f"中枢区间({bars_count}bar)",
                "bars_count": bars_count,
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
            vol_ratio = round(float(ratio), 2)
            bar_info = {
                "time": times[i],
                "ts": ts_arr[i],
                "open": round(float(opens[i]), 4),
                "high": round(float(highs[i]), 4),
                "low": round(float(lows[i]), 4),
                "close": c_price,
                "volume": round(float(vols[i]), 2),
                "volume_ratio": vol_ratio,
                "vol_ratio": float(vol_ratio),
                "bars_ago": int(n - 1 - i),
                "is_latest_bar": bool(i == n - 1),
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


def _infer_timeframe_from_df(df: pd.DataFrame) -> str:
    """Infer '1h' vs '1d' when timeframe is not explicitly passed."""
    if len(df) >= 2:
        ts_s = pd.to_datetime(df["timestamp"])
        diffs = ts_s.diff().dropna()
        if not diffs.empty and diffs.median() < pd.Timedelta(hours=12):
            return "1h"
        if any(t.hour != 0 or t.minute != 0 for t in ts_s.iloc[: min(10, len(ts_s))]):
            return "1h"
    return "1d"


def detect_extreme_candle_patterns(
    df: pd.DataFrame,
    swings: dict | list | None = None,
    max_bars: int = 8,
    timeframe: str | None = None,
) -> list[dict]:
    """Detect extreme Price Action candlestick patterns over the recent 250 bars.

    Recognizes Pin Bar (bull/bear), Extreme Engulfing (bull/bear),
    Outside Reversal (bull/bear), and Extreme Doji. At most one highest-strength
    pattern is kept per bar, returning up to ``max_bars`` most recent matches.
    """
    if df is None or df.empty or len(df) < 2 or max_bars <= 0:
        return []

    work_df = df.tail(250).reset_index(drop=True)
    tf = timeframe if timeframe is not None else _infer_timeframe_from_df(work_df)

    atr_series = compute_atr(work_df, period=14)
    opens = work_df["open"].to_numpy(dtype=np.float64)
    highs = work_df["high"].to_numpy(dtype=np.float64)
    lows = work_df["low"].to_numpy(dtype=np.float64)
    closes = work_df["close"].to_numpy(dtype=np.float64)
    atr_arr = atr_series.to_numpy(dtype=np.float64)
    rng_series = pd.Series(highs - lows, dtype="float64")
    med_rng_arr = rng_series.rolling(window=20, min_periods=1).median().to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, tf) for ts in work_df["timestamp"]]

    results: list[tuple[int, dict]] = []
    n = len(work_df)

    for i in range(1, n):
        o = float(opens[i])
        h = float(highs[i])
        l = float(lows[i])
        c = float(closes[i])
        rng = h - l
        atr14 = float(atr_arr[i])
        med_rng = float(med_rng_arr[i])

        if rng <= 1e-12 or atr14 <= 1e-12:
            continue
        # Noise filter: ignore bars with range smaller than 0.7 * max(atr14, med_rng)
        if rng < 0.7 * max(atr14, med_rng):
            continue

        body_high = max(o, c)
        body_low = min(o, c)
        body = body_high - body_low
        upper_wick = max(0.0, h - body_high)
        lower_wick = max(0.0, body_low - l)
        close_pos = (c - l) / rng
        is_bull = c > o
        is_bear = c < o

        po = float(opens[i - 1])
        ph = float(highs[i - 1])
        pl = float(lows[i - 1])
        pc = float(closes[i - 1])
        p_body_high = max(po, pc)
        p_body_low = min(po, pc)
        p_body = p_body_high - p_body_low
        prev_is_bull = pc > po
        prev_is_bear = pc < po

        candidates: list[dict] = []

        # 1. Pin Bar (锤子 / 流星)
        if rng >= 1.15 * atr14:
            if lower_wick >= 2.2 * body and lower_wick >= 0.62 * rng and upper_wick <= 0.18 * rng:
                wick_ratio = lower_wick / max(body, 0.05 * rng)
                strength = (rng / atr14) * (lower_wick / rng) * 1.5
                candidates.append(
                    {
                        "pattern": "pin_bar_bull",
                        "label": "看涨PinBar",
                        "direction": "bull",
                        "strength": strength,
                        "wick_ratio": wick_ratio,
                        "desc": f"下影占全幅{lower_wick / rng * 100:.0f}%，影线/实体{wick_ratio:.1f}x，振幅{rng / atr14:.2f}×ATR",
                    }
                )
            elif upper_wick >= 2.2 * body and upper_wick >= 0.62 * rng and lower_wick <= 0.18 * rng:
                wick_ratio = upper_wick / max(body, 0.05 * rng)
                strength = (rng / atr14) * (upper_wick / rng) * 1.5
                candidates.append(
                    {
                        "pattern": "pin_bar_bear",
                        "label": "看跌PinBar",
                        "direction": "bear",
                        "strength": strength,
                        "wick_ratio": wick_ratio,
                        "desc": f"上影占全幅{upper_wick / rng * 100:.0f}%，影线/实体{wick_ratio:.1f}x，振幅{rng / atr14:.2f}×ATR",
                    }
                )

        # 2. Extreme Engulfing (极端吞没)
        if body >= 1.25 * atr14 and body_high >= p_body_high and body_low <= p_body_low and body >= 1.5 * p_body:
            if is_bull and prev_is_bear:
                body_mult = body / max(p_body, 1e-9)
                strength = (body / atr14) * 1.55
                candidates.append(
                    {
                        "pattern": "engulfing_bull",
                        "label": "看涨吞没",
                        "direction": "bull",
                        "strength": strength,
                        "wick_ratio": body / rng,
                        "desc": f"阳实体{body / atr14:.2f}×ATR，完全吞没前阴实体{body_mult:.1f}x",
                    }
                )
            elif is_bear and prev_is_bull:
                body_mult = body / max(p_body, 1e-9)
                strength = (body / atr14) * 1.55
                candidates.append(
                    {
                        "pattern": "engulfing_bear",
                        "label": "看跌吞没",
                        "direction": "bear",
                        "strength": strength,
                        "wick_ratio": body / rng,
                        "desc": f"阴实体{body / atr14:.2f}×ATR，完全吞没前阳实体{body_mult:.1f}x",
                    }
                )

        # 3. Outside Reversal (外包反转)
        if h > ph and l < pl and rng >= 1.35 * atr14:
            if close_pos >= 0.75 and (prev_is_bear or lower_wick >= 0.30 * rng):
                strength = (rng / atr14) * 1.35
                candidates.append(
                    {
                        "pattern": "outside_bull",
                        "label": "看涨外包反转",
                        "direction": "bull",
                        "strength": strength,
                        "wick_ratio": max(lower_wick, body) / rng,
                        "desc": f"外包前高前低，振幅{rng / atr14:.2f}×ATR，收于全幅上{100 - close_pos * 100:.0f}%",
                    }
                )
            elif close_pos <= 0.25 and (prev_is_bull or upper_wick >= 0.30 * rng):
                strength = (rng / atr14) * 1.35
                candidates.append(
                    {
                        "pattern": "outside_bear",
                        "label": "看跌外包反转",
                        "direction": "bear",
                        "strength": strength,
                        "wick_ratio": max(upper_wick, body) / rng,
                        "desc": f"外包前高前低，振幅{rng / atr14:.2f}×ATR，收于全幅下{close_pos * 100:.0f}%",
                    }
                )

        # 4. Extreme Doji (极端十字星)
        if rng >= 1.45 * atr14 and body <= 0.12 * rng and upper_wick >= 0.25 * rng and lower_wick >= 0.25 * rng:
            wick_ratio = (upper_wick + lower_wick) / max(body, 0.05 * rng)
            strength = (rng / atr14) * (1.0 - body / rng) * 1.25
            candidates.append(
                {
                    "pattern": "extreme_doji",
                    "label": "极端十字星",
                    "direction": "neutral",
                    "strength": strength,
                    "wick_ratio": wick_ratio,
                    "desc": f"长上下影十字星，振幅{rng / atr14:.2f}×ATR，实体仅占{body / rng * 100:.0f}%",
                }
            )

        if candidates:
            best = max(candidates, key=lambda x: x["strength"])
            results.append(
                (
                    i,
                    {
                        "time": times[i],
                        "pattern": best["pattern"],
                        "label": best["label"],
                        "direction": best["direction"],
                        "strength": round(float(best["strength"]), 3),
                        "wick_ratio": round(float(best["wick_ratio"]), 2),
                        "high": round(h, 4),
                        "low": round(l, 4),
                        "open": round(o, 4),
                        "close": round(c, 4),
                        "desc": best["desc"],
                    },
                )
            )

    results.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in results[:max_bars]]
