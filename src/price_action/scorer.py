"""Multi-timeframe Price Action scoring, proximity detection, and 4-type interaction classifier."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.data.boards import is_overseas_or_commodity_etf, resolve_underlying_benchmark
from src.price_action.lines_patterns import (
    detect_classic_patterns,
    detect_fib_and_leg_poc,
    detect_horizontal_sr,
    detect_trendlines,
)
from src.price_action.swings import (
    compute_atr,
    compute_volume_ma,
    dataframe_to_bars,
    extract_recent_k_swings,
    find_minor_swings,
    find_zigzag_pivots,
    format_bar_time,
    to_unix_ts,
)
from src.price_action.volume_profile import compute_weekly_leg_volume_profile, compute_window_vp_poc
from src.price_action.zones import (
    detect_climax_days,
    detect_consolidation_zones,
    detect_extreme_candle_patterns,
    detect_significant_gaps,
)

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = ROOT_DIR / "config" / "settings.json"

INTERACTION_PRIORITY = {
    "fakeout": 4,
    "breakout_retest": 3,
    "breakout": 2,
    "approaching": 1,
    "none": 0,
}

INTERACTION_LABELS_CN = {
    "fakeout": "假突破",
    "breakout_retest": "突破回踩",
    "breakout": "突破",
    "approaching": "即将到达",
    "none": "无近价交互",
}


NON_SCORING_LEVEL_TYPES = {"climax_day", "pattern_origin", "candle_pattern"}

# 2026-12-12 定案: 月线(1M)仅展示、权重恒为 0，任何 1M 关键位都不进入 total_score / near_levels。
DISPLAY_ONLY_TIMEFRAMES = {"1M"}
MIN_BARS_1M = 8
HIGHER_TF_ALIGN_ORDER = ("1M", "1w")
REVERSAL_PATTERN_TYPES = {
    "double_top",
    "double_bottom",
    "triple_top",
    "triple_bottom",
    "head_shoulders_top",
    "head_shoulders_bottom",
}


def resolve_weights(settings: dict[str, Any]) -> dict[str, int]:
    """Read timeframe weights (``scoring.weights`` first, then ``analysis.weights``); force display-only TFs to 0."""
    raw = (settings.get("scoring", {}) or {}).get("weights") or settings.get("analysis", {}).get("weights")
    weights = {"1M": 0, "1w": 3, "1d": 2, "1h": 1}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                weights[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
    for tf in DISPLAY_ONLY_TIMEFRAMES:
        weights[tf] = 0
    return weights


def _is_scored_level(lv: dict[str, Any]) -> bool:
    """Return True if a key level participates in scoring; exclude fib, ma_level, climax_day, and pattern_origin."""
    lv_type = str(lv.get("type", ""))
    if lv_type.startswith("fib_"):
        return False
    if lv.get("category") == "ma_level" or lv_type.startswith("ma_"):
        return False
    if lv_type in NON_SCORING_LEVEL_TYPES:
        return False
    return True


def load_settings(settings_path: Path | str | None = None) -> dict[str, Any]:
    """Load system settings JSON."""
    path = Path(settings_path) if settings_path else DEFAULT_SETTINGS_PATH
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def analyze_timeframe(
    df: pd.DataFrame,
    timeframe: str,
    settings: dict[str, Any],
    skip_candle_patterns: bool = False,
) -> dict[str, Any]:
    """Run all 7 Price Action structure detectors on a single timeframe (last ``lookback_bars``)."""
    analysis_cfg = settings.get("analysis", {})
    lookback = int(analysis_cfg.get("lookback_bars", 250))
    atr_period = int(analysis_cfg.get("atr_period", 14))
    vol_ma_period = int(analysis_cfg.get("volume_ma_period", 20))
    vol_spike_mult = float(analysis_cfg.get("volume_spike_mult", 3.0))
    recent_k = int(analysis_cfg.get("swing", {}).get("recent_k_levels", 5))
    fib_ratios = tuple(float(r) for r in analysis_cfg.get("fibonacci_ratios", [0.382, 0.5, 0.618]))
    ma_periods = [int(p) for p in analysis_cfg.get("ma_key_periods", [5, 10, 20, 60, 100, 250])]

    if df.empty:
        return {
            "timeframe": timeframe,
            "bars": [],
            "atr_latest": 0.0,
            "latest_close": 0.0,
            "latest_time": None,
            "key_levels": [],
            "climax_bars": [],
            "candle_patterns": [],
            "patterns": [],
            "fib_leg": None,
            "zigzag": [],
            "swings": {"highs": [], "lows": [], "pivots": []},
            "_df": df,
            "_atr": pd.Series(dtype="float64"),
            "_ma_candidates": [],
        }

    # Compute full-history SMA(p) BEFORE tail(lookback) so MA100/MA250 are mathematically exact.
    full_df = df.sort_values("timestamp").reset_index(drop=True)
    df_win = full_df.tail(lookback).reset_index(drop=True)
    win_start_ts = to_unix_ts(df_win["timestamp"].iloc[0])
    win_end_ts = to_unix_ts(df_win["timestamp"].iloc[-1])
    tf_cn_map = {"1M": "月", "1w": "周", "1d": "日", "1h": "1H"}
    tf_cn = tf_cn_map.get(timeframe, timeframe)

    # 1M with < 8 monthly bars: skip all structure detection but keep bars for monthly K-line rendering.
    if timeframe == "1M" and len(df_win) < MIN_BARS_1M:
        atr_short = compute_atr(df_win, period=atr_period)
        return {
            "timeframe": timeframe,
            "bars": dataframe_to_bars(df_win, timeframe),
            "atr_latest": round(float(atr_short.iloc[-1]), 4),
            "latest_close": round(float(df_win["close"].iloc[-1]), 4),
            "latest_time": format_bar_time(df_win["timestamp"].iloc[-1], timeframe),
            "key_levels": [],
            "climax_bars": [],
            "candle_patterns": [],
            "patterns": [],
            "fib_leg": None,
            "zigzag": [],
            "swings": {"highs": [], "lows": [], "pivots": []},
            "structure_skipped": True,
            "_df": df_win,
            "_atr": atr_short,
            "_ma_candidates": [],
        }

    ma_candidates: list[dict[str, Any]] = []
    full_close = full_df["close"].astype(float)
    for p in ma_periods:
        if len(full_df) < p:
            continue
        sma_val = full_close.rolling(p).mean().iloc[-1]
        if pd.isna(sma_val):
            continue
        ma_price = round(float(sma_val), 4)
        ma_candidates.append(
            {
                "id": f"{timeframe}_ma_{p}",
                "timeframe": timeframe,
                "category": "ma_level",
                "type": f"ma_{p}",
                "kind": "ma_curve",
                "label": f"{tf_cn}MA{p}",
                "meta": {"period": p},
                "price_ref": ma_price,
                "price_low": ma_price,
                "price_high": ma_price,
                "start_ts": win_start_ts,
                "end_ts": win_end_ts,
            }
        )
    atr = compute_atr(df_win, period=atr_period)
    vol_ma20 = compute_volume_ma(df_win, period=vol_ma_period)

    swing_highs, swing_lows = find_minor_swings(df_win, timeframe=timeframe, order=3, atr=atr)
    pivots = find_zigzag_pivots(df_win, timeframe=timeframe, atr=atr, atr_mult=1.6, min_bars=3)

    zones = detect_consolidation_zones(df_win, atr, swing_highs, swing_lows, timeframe=timeframe)
    gaps = detect_significant_gaps(df_win, atr, timeframe=timeframe, min_gap_atr=0.35)
    climax_levels, climax_bars = detect_climax_days(df_win, vol_ma20, timeframe=timeframe, mult=vol_spike_mult)
    vp_poc = compute_window_vp_poc(df_win, timeframe=timeframe, num_bins=45)
    fib_levels, fib_leg = detect_fib_and_leg_poc(df_win, atr, pivots, timeframe=timeframe, ratios=fib_ratios)
    hsr = detect_horizontal_sr(
        df_win,
        atr,
        swing_highs,
        swing_lows,
        pivots,
        timeframe=timeframe,
        recent_k=recent_k,
        fib_leg=fib_leg,
    )
    trendlines = detect_trendlines(df_win, atr, swing_highs, swing_lows, pivots=pivots, timeframe=timeframe, recent_k=max(recent_k, 8))
    pattern_levels, patterns = detect_classic_patterns(df_win, atr, pivots, timeframe=timeframe)
    zones = _filter_zones_overlapping_patterns(zones, patterns)
    if skip_candle_patterns:
        candle_patterns: list[dict[str, Any]] = []
    else:
        candle_patterns = detect_extreme_candle_patterns(
            df_win,
            swings={"highs": swing_highs, "lows": swing_lows, "pivots": pivots},
            max_bars=8,
            timeframe=timeframe,
        )

    key_levels: list[dict[str, Any]] = []
    key_levels.extend(zones)
    key_levels.extend(gaps)
    key_levels.extend(climax_levels)
    if vp_poc is not None:
        key_levels.append(vp_poc)
    key_levels.extend(hsr)
    key_levels.extend(trendlines)
    key_levels.extend(pattern_levels)
    key_levels.extend(fib_levels)

    return {
        "timeframe": timeframe,
        "bars": dataframe_to_bars(df_win, timeframe),
        "atr_latest": round(float(atr.iloc[-1]), 4),
        "latest_close": round(float(df_win["close"].iloc[-1]), 4),
        "latest_time": format_bar_time(df_win["timestamp"].iloc[-1], timeframe),
        "key_levels": key_levels,
        "climax_bars": climax_bars,
        "candle_patterns": candle_patterns,
        "patterns": patterns,
        "fib_leg": fib_leg,
        "zigzag": [
            {"time": p.time, "ts": p.ts, "price": round(float(p.price), 4), "type": p.kind}
            for p in pivots
        ],
        "swings": {
            "highs": [s.to_dict() for s in extract_recent_k_swings(swing_highs, recent_k)],
            "lows": [s.to_dict() for s in extract_recent_k_swings(swing_lows, recent_k)],
            "pivots": [p.to_dict() for p in pivots[-12:]],
        },
        "_df": df_win,
        "_atr": atr,
        "_ma_candidates": ma_candidates,
    }


def _filter_zones_overlapping_patterns(zones: list[dict[str, Any]], patterns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop consolidation zones that overlap >= 50% (of the zone's duration) with a taller reversal pattern.

    2026-12-12 (#179): prevents a big M-top / W-bottom / triple / H&S from being re-boxed as a platform.
    """
    big = []
    for pat in patterns:
        if pat.get("pattern_type") not in REVERSAL_PATTERN_TYPES:
            continue
        pts = [p for p in pat.get("points", []) if "ts" in p]
        if len(pts) < 3:
            continue
        core = pts[1:]  # skip the P0 origin anchor
        p_start = min(int(p["ts"]) for p in core)
        p_end = max(int(p["ts"]) for p in core)
        height = abs(float(pat.get("top_bottom_price", 0.0)) - float(pat.get("neckline_price", 0.0)))
        big.append((p_start, p_end, height))
    if not big:
        return zones
    kept: list[dict[str, Any]] = []
    for z in zones:
        z_s, z_e = int(z["start_ts"]), int(z["end_ts"])
        z_len = max(1, z_e - z_s)
        z_h = float(z["price_high"]) - float(z["price_low"])
        drop = False
        for p_s, p_e, p_h in big:
            inter = max(0, min(z_e, p_e) - max(z_s, p_s))
            if inter / z_len >= 0.5 and p_h > z_h:
                drop = True
                break
        if not drop:
            kept.append(z)
    return kept


def _classify_interaction(
    df_tf: pd.DataFrame,
    atr_tf: pd.Series,
    level: dict[str, Any],
    is_near_latest: bool,
    prox: float,
) -> str:
    """Classify the interaction state of a near-latest KeyLevel over the recent 1~5 bars."""
    if not is_near_latest or df_tf.empty or len(df_tf) < 2:
        return "none"

    n = len(df_tf)
    win_len = min(5, n)
    recent = df_tf.iloc[-win_len:]
    highs = recent["high"].to_numpy(dtype=np.float64)
    lows = recent["low"].to_numpy(dtype=np.float64)
    closes = recent["close"].to_numpy(dtype=np.float64)
    local_atr = max(float(atr_tf.iloc[-1]) if not atr_tf.empty else 0.0, 1e-6)

    band_low = float(level.get("price_low", level["price_ref"]))
    band_high = float(level.get("price_high", level["price_ref"]))

    # 1. Fakeout (Spring / Upthrust) on the latest bar (or immediate prior bar)
    # Require meaningful wick penetration (> 0.22 * ATR) and decisive close back inside
    k = win_len - 1
    prev_c = closes[k - 1]
    wick_pen_up = highs[k] - band_high
    wick_pen_dn = band_low - lows[k]
    if wick_pen_up > 0.22 * local_atr and closes[k] < band_high - 0.05 * local_atr:
        if prev_c <= band_high + 0.15 * local_atr:
            return "fakeout"
    if wick_pen_dn > 0.22 * local_atr and closes[k] > band_low + 0.05 * local_atr:
        if prev_c >= band_low - 0.15 * local_atr:
            return "fakeout"

    # 2. Breakout & Retest within last 3~5 bars
    last_close = closes[-1]
    last_low = lows[-1]
    last_high = highs[-1]
    if win_len >= 3:
        # Bullish breakout earlier in window, now pulling back to test band_high
        broke_up_idx = next((idx for idx in range(1, win_len - 1) if closes[idx] > band_high and closes[idx - 1] <= band_high), None)
        if broke_up_idx is not None:
            if last_low <= band_high + 0.55 * prox and last_close >= band_high - 0.15 * local_atr:
                return "breakout_retest"

        # Bearish breakdown earlier in window, now bouncing to retest band_low
        broke_dn_idx = next((idx for idx in range(1, win_len - 1) if closes[idx] < band_low and closes[idx - 1] >= band_low), None)
        if broke_dn_idx is not None:
            if last_high >= band_low - 0.55 * prox and last_close <= band_low + 0.15 * local_atr:
                return "breakout_retest"

    # 3. Breakout in the last 1~3 bars
    look_start = max(0, win_len - 3)
    if last_close > band_high and np.any(closes[look_start:-1] <= band_high):
        return "breakout"
    if last_close < band_low and np.any(closes[look_start:-1] >= band_low):
        return "breakout"

    # 4. Approaching (default for near-latest levels)
    return "approaching"


def _align_weekly_structures_to_1d(res_1w: dict[str, Any], df_1d: pd.DataFrame) -> None:
    """Backward-compatible wrapper: align 1w structures to exact 1d bars."""
    _align_higher_tf_to_1d(res_1w, df_1d, "1w")


def _align_higher_tf_to_1d(res_htf: dict[str, Any], df_1d: pd.DataFrame, timeframe: str) -> None:
    """Attach ``exact_1d_time`` / ``exact_1d_ts`` to 1M / 1w structures.

    Each higher-timeframe bar time is mapped to the daily bars of the SAME period
    (1w: ``[W-6d, W]``; 1M: same calendar month) and snapped to the daily bar holding the
    period extreme (``high`` / ``low``), or to the period's middle daily bar for ``mid``
    (used by rounding ``curve_points`` so the arc stays evenly spaced on the 1d axis).
    Covers zigzag, trendline, horizontal_sr, pattern_upper / pattern_lower / pattern_neckline,
    patterns (points, curve_points, upper_points, lower_points, neckline_points) and fib_leg.
    """
    res_1w = res_htf
    if not res_1w:
        return
    is_month = timeframe == "1M"

    if not df_1d.empty:
        d1 = df_1d.sort_values("timestamp").reset_index(drop=True)
        d1_dates = pd.to_datetime(d1["timestamp"]).dt.tz_localize(None).dt.normalize()
        d1_strs = d1_dates.dt.strftime("%Y-%m-%d").to_numpy()
        d1_ts = [to_unix_ts(ts) for ts in d1["timestamp"]]
        d1_highs = d1["high"].to_numpy(dtype=np.float64)
        d1_lows = d1["low"].to_numpy(dtype=np.float64)
        d1_periods = d1_dates.dt.to_period("M").to_numpy() if is_month else None
    else:
        d1_periods = None
        d1_dates = pd.Series(dtype="datetime64[ns]")
        d1_strs = np.array([], dtype=object)
        d1_ts = []
        d1_highs = np.array([], dtype=np.float64)
        d1_lows = np.array([], dtype=np.float64)

    def _resolve(weekly_time: str, kind: str) -> tuple[str, int, float | None]:
        w_dt = pd.Timestamp(weekly_time).tz_localize(None).normalize()
        if len(d1_dates) == 0:
            return weekly_time, to_unix_ts(w_dt), None

        if is_month:
            idxs = np.flatnonzero(d1_periods == w_dt.to_period("M"))
        else:
            w_start = w_dt - pd.Timedelta(days=6)
            mask = (d1_dates >= w_start) & (d1_dates <= w_dt)
            idxs = np.flatnonzero(mask.to_numpy())
        if len(idxs) > 0:
            if kind == "mid":
                best_idx = int(idxs[len(idxs) // 2])
                return str(d1_strs[best_idx]), int(d1_ts[best_idx]), None
            if kind == "high":
                best_idx = int(idxs[int(np.argmax(d1_highs[idxs]))])
                best_price = float(d1_highs[best_idx])
            else:
                best_idx = int(idxs[int(np.argmin(d1_lows[idxs]))])
                best_price = float(d1_lows[best_idx])
            return str(d1_strs[best_idx]), int(d1_ts[best_idx]), best_price

        # Fallback to nearest daily bar when the week has no daily bars
        diffs = np.abs((d1_dates - w_dt).dt.total_seconds().to_numpy())
        near_idx = int(np.argmin(diffs))
        return str(d1_strs[near_idx]), int(d1_ts[near_idx]), None

    for pt in res_1w.get("zigzag", []):
        ex_time, ex_ts, ex_price = _resolve(str(pt["time"]), str(pt.get("type", "high")))
        pt["exact_1d_time"] = ex_time
        pt["exact_1d_ts"] = ex_ts
        if ex_price is not None:
            pt["price"] = round(ex_price, 4)

    for lv in res_1w.get("key_levels", []):
        if lv.get("type") == "trendline":
            kind = "high" if lv.get("direction") == "down" else "low"
            for pt in lv.get("points", []):
                ex_time, ex_ts, _ = _resolve(str(pt["time"]), kind)
                pt["exact_1d_time"] = ex_time
                pt["exact_1d_ts"] = ex_ts
        elif lv.get("type") == "horizontal_sr":
            for pt in lv.get("points", []):
                kind = "high" if pt.get("touch_kind") == "high" else "low"
                ex_time, ex_ts, _ = _resolve(str(pt["time"]), kind)
                pt["exact_1d_time"] = ex_time
                pt["exact_1d_ts"] = ex_ts
        elif lv.get("type") in ("pattern_upper", "pattern_lower", "pattern_neckline"):
            if lv.get("type") == "pattern_neckline":
                kind = "low" if lv.get("bias") == "bearish" else "high"
            else:
                kind = "high" if lv.get("type") == "pattern_upper" else "low"
            for pt in lv.get("points", []):
                ex_time, ex_ts, _ = _resolve(str(pt["time"]), kind)
                pt["exact_1d_time"] = ex_time
                pt["exact_1d_ts"] = ex_ts

    for pat in res_1w.get("patterns", []):
        for pt in pat.get("points", []):
            kind = str(pt.get("type") or pt.get("kind") or ("high" if pat.get("bias") == "bearish" else "low"))
            ex_time, ex_ts, ex_price = _resolve(str(pt["time"]), kind)
            pt["exact_1d_time"] = ex_time
            pt["exact_1d_ts"] = ex_ts
            if ex_price is not None:
                pt["price"] = round(ex_price, 4)
        n_kind = "low" if pat.get("bias") == "bearish" else "high"
        for npt in pat.get("neckline_points", []):
            ex_time, ex_ts, _ = _resolve(str(npt["time"]), n_kind)
            npt["exact_1d_time"] = ex_time
            npt["exact_1d_ts"] = ex_ts
        for upt in pat.get("upper_points", []):
            ex_time, ex_ts, _ = _resolve(str(upt["time"]), "high")
            upt["exact_1d_time"] = ex_time
            upt["exact_1d_ts"] = ex_ts
        for lpt in pat.get("lower_points", []):
            ex_time, ex_ts, _ = _resolve(str(lpt["time"]), "low")
            lpt["exact_1d_time"] = ex_time
            lpt["exact_1d_ts"] = ex_ts
        for cpt in pat.get("curve_points", []):
            ex_time, ex_ts, _ = _resolve(str(cpt["time"]), "mid")
            cpt["exact_1d_time"] = ex_time
            cpt["exact_1d_ts"] = ex_ts

    fib_leg = res_1w.get("fib_leg")
    if isinstance(fib_leg, dict) and fib_leg.get("start_time") and fib_leg.get("end_time"):
        is_up = fib_leg.get("direction") == "up"
        s_kind = "low" if is_up else "high"
        e_kind = "high" if is_up else "low"
        s_ex_time, s_ex_ts, _ = _resolve(str(fib_leg["start_time"]), s_kind)
        e_ex_time, e_ex_ts, _ = _resolve(str(fib_leg["end_time"]), e_kind)
        fib_leg["start_exact_1d_time"] = s_ex_time
        fib_leg["start_exact_1d_ts"] = s_ex_ts
        fib_leg["end_exact_1d_time"] = e_ex_time
        fib_leg["end_exact_1d_ts"] = e_ex_ts


def _apply_unified_weekly_vp(
    tf_results: dict[str, dict[str, Any]],
    data_by_tf: dict[str, pd.DataFrame],
    timeframes: list[str],
    vp_bins: int,
) -> None:
    """Compute unified 144-bin weekly-leg VP (1d+1h) and attach to all timeframes."""
    res_1w = tf_results.get("1w", {})
    fib_leg = res_1w.get("fib_leg")
    bars_1w = res_1w.get("bars", [])

    if isinstance(fib_leg, dict) and fib_leg.get("start_time") and fib_leg.get("end_time"):
        leg_start = str(fib_leg.get("start_exact_1d_time") or fib_leg["start_time"])
        leg_end = str(fib_leg.get("end_exact_1d_time") or fib_leg["end_time"])
    elif bars_1w:
        leg_start = str(bars_1w[0]["time"])
        leg_end = str(bars_1w[-1]["time"])
    else:
        leg_start = ""
        leg_end = ""

    df_1w = data_by_tf.get("1w", pd.DataFrame())
    df_1d = data_by_tf.get("1d", pd.DataFrame())
    df_1h = data_by_tf.get("1h", pd.DataFrame())

    if leg_start and leg_end:
        unified_vp = compute_weekly_leg_volume_profile(
            df_1w=df_1w,
            df_1d=df_1d,
            df_1h=df_1h,
            leg_start_date=leg_start,
            leg_end_date=leg_end,
            num_bins=vp_bins,
        )
    else:
        unified_vp = {
            "poc_price": None,
            "value_area_low": None,
            "value_area_high": None,
            "leg_start_time": None,
            "leg_end_time": None,
            "bins_count": 0,
            "source": "1d+1h",
            "bins": [],
        }

    poc_price = unified_vp.get("poc_price")
    for tf in timeframes:
        res = tf_results[tf]
        res["volume_profile"] = unified_vp
        if poc_price is None:
            continue
        kls = res.get("key_levels", [])
        vp_lv = next((lv for lv in kls if lv.get("type") == "vp_poc"), None)
        if vp_lv is not None:
            vp_lv["price_ref"] = poc_price
            vp_lv["price_low"] = poc_price
            vp_lv["price_high"] = poc_price
            vp_lv["value_area_low"] = unified_vp["value_area_low"]
            vp_lv["value_area_high"] = unified_vp["value_area_high"]
            vp_lv["label"] = "周趋势VP POC"
        else:
            df_tf = res.get("_df", pd.DataFrame())
            if not df_tf.empty:
                kls.append(
                    {
                        "id": f"{tf}_vp_poc",
                        "timeframe": tf,
                        "type": "vp_poc",
                        "kind": "line",
                        "label": "周趋势VP POC",
                        "price_ref": poc_price,
                        "price_low": poc_price,
                        "price_high": poc_price,
                        "value_area_low": unified_vp["value_area_low"],
                        "value_area_high": unified_vp["value_area_high"],
                        "start_ts": to_unix_ts(df_tf["timestamp"].iloc[0]),
                        "end_ts": to_unix_ts(df_tf["timestamp"].iloc[-1]),
                    }
                )


def analyze_symbol(
    symbol_meta: dict[str, Any],
    data_by_tf: dict[str, pd.DataFrame],
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Analyze 1M (display-only, weight 0) + 1w / 1d / 1h for one ETF, score hits, and annotate interactions."""
    analysis_cfg = settings.get("analysis", {})
    prox_cfg = analysis_cfg.get("proximity", {})
    prox_vol_mult = float(prox_cfg.get("prox_vol_mult", 1.25))
    weights = resolve_weights(settings)
    timeframes = list(analysis_cfg.get("timeframes", ["1w", "1d", "1h"]))
    # Display-only TFs (1M) are analyzed only when the caller actually supplies them.
    timeframes = [tf for tf in timeframes if tf not in DISPLAY_ONLY_TIMEFRAMES or tf in data_by_tf]
    vp_bins = int(analysis_cfg.get("vp_bins", 144))

    skip_candle_patterns = bool(is_overseas_or_commodity_etf(symbol_meta))
    underlying_benchmark = resolve_underlying_benchmark(symbol_meta)

    tf_results: dict[str, dict[str, Any]] = {}
    for tf in timeframes:
        df_tf = data_by_tf.get(tf, pd.DataFrame())
        tf_results[tf] = analyze_timeframe(
            df_tf,
            timeframe=tf,
            settings=settings,
            skip_candle_patterns=skip_candle_patterns,
        )

    for htf in HIGHER_TF_ALIGN_ORDER:
        if htf in tf_results:
            _align_higher_tf_to_1d(tf_results[htf], data_by_tf.get("1d", pd.DataFrame()), htf)
    _apply_unified_weekly_vp(tf_results, data_by_tf, timeframes, vp_bins=vp_bins)

    # Reference price, ATR & realized 1d historical volatility (no fixed pct floor)
    ref_tf = tf_results.get("1d")
    if not ref_tf or not ref_tf.get("bars"):
        ref_tf = next((r for r in tf_results.values() if r.get("bars")), ref_tf or {})
    latest_close = float(ref_tf.get("latest_close", 0.0))
    atr_1d = max(float(ref_tf.get("atr_latest", 0.0)), 1e-6)
    ref_df = ref_tf.get("_df", pd.DataFrame())
    hist_vol_1d = atr_1d
    if latest_close > 0 and not ref_df.empty and "close" in ref_df.columns:
        close_s = ref_df["close"].astype(float)
        close_s = close_s[close_s > 0]
        log_ret = np.log(close_s / close_s.shift(1)).replace([np.inf, -np.inf], np.nan).dropna()
        if len(log_ret) >= 20:
            std_val = float(log_ret.std(ddof=1))
            if np.isfinite(std_val) and std_val > 0:
                hist_vol_1d = std_val * latest_close
    vol_unit = 0.5 * atr_1d + 0.5 * hist_vol_1d
    prox = prox_vol_mult * vol_unit if latest_close > 0 else 0.0

    scores_by_tf: dict[str, int] = {}
    near_levels_summary: list[dict[str, Any]] = []
    min_dist_pct = 1.0

    best_inter_rank = (-1, -1)
    primary_interaction = "none"

    for tf in timeframes:
        res = tf_results[tf]
        df_tf = res.pop("_df")
        atr_tf = res.pop("_atr")
        ma_cands = res.pop("_ma_candidates", [])
        if latest_close > 0:
            for cand in ma_cands:
                if abs(latest_close - float(cand["price_ref"])) <= prox:
                    res["key_levels"].append(cand)
        w = 0 if tf in DISPLAY_ONLY_TIMEFRAMES else int(weights.get(tf, 1))
        hit_count = 0

        for lv in res["key_levels"]:
            if latest_close <= 0:
                dist = 0.0
                dist_pct = 0.0
                dist_atr = 0.0
                is_near = False
            else:
                if lv.get("kind") == "band":
                    lo = float(lv["price_low"])
                    hi = float(lv["price_high"])
                    dist = 0.0 if lo <= latest_close <= hi else min(abs(latest_close - lo), abs(latest_close - hi))
                else:
                    dist = abs(latest_close - float(lv["price_ref"]))
                dist_pct = dist / latest_close
                dist_atr = dist / atr_1d
                is_near = bool(dist <= prox)

            interaction = _classify_interaction(df_tf, atr_tf, lv, is_near, prox)
            lv["distance_pct"] = round(float(dist_pct), 6)
            lv["distance_atr"] = round(float(dist_atr), 4)
            lv["is_near_latest"] = is_near
            lv["interaction"] = interaction
            lv["interaction_label"] = INTERACTION_LABELS_CN.get(interaction, interaction)
            # Weight-0 (display-only) timeframes never score and never enter near_levels.
            scored = bool(is_near and _is_scored_level(lv) and w > 0)
            lv["counted_in_score"] = scored

            if scored:
                hit_count += 1
                min_dist_pct = min(min_dist_pct, dist_pct)
                near_levels_summary.append(
                    {
                        "id": lv["id"],
                        "timeframe": tf,
                        "type": lv["type"],
                        "kind": lv["kind"],
                        "label": lv["label"],
                        "price_ref": lv["price_ref"],
                        "price_low": lv.get("price_low", lv["price_ref"]),
                        "price_high": lv.get("price_high", lv["price_ref"]),
                        "distance_pct": lv["distance_pct"],
                        "distance_atr": lv["distance_atr"],
                        "interaction": interaction,
                        "interaction_label": lv["interaction_label"],
                    }
                )
                rank_tuple = (w, INTERACTION_PRIORITY.get(interaction, 0))
                if rank_tuple > best_inter_rank:
                    best_inter_rank = rank_tuple
                    primary_interaction = interaction

        scores_by_tf[tf] = hit_count if w > 0 else 0

    total_score = sum(
        (0 if tf in DISPLAY_ONLY_TIMEFRAMES else int(weights.get(tf, 1))) * scores_by_tf.get(tf, 0) for tf in timeframes
    )
    sorted_near = sorted(near_levels_summary, key=lambda x: (-int(weights.get(x["timeframe"], 1)), x["distance_pct"]))
    confluence_clusters = _build_confluence_clusters(sorted_near, atr_1d, latest_close, weights)

    return {
        "symbol": symbol_meta["symbol"],
        "name": symbol_meta.get("name", ""),
        "exchange": symbol_meta.get("exchange", ""),
        "category": symbol_meta.get("category", ""),
        "sub_category": symbol_meta.get("sub_category", ""),
        "latest_close": round(latest_close, 4),
        "latest_date": ref_tf.get("latest_time"),
        "atr_1d": round(atr_1d, 4),
        "proximity_threshold": round(prox, 4),
        "scores": {
            "1M": 0,
            "1w": scores_by_tf.get("1w", 0),
            "1d": scores_by_tf.get("1d", 0),
            "1h": scores_by_tf.get("1h", 0),
            "total": int(total_score),
        },
        "total_score": int(total_score),
        "near_levels_count": len(near_levels_summary),
        "min_distance_pct": round(float(min_dist_pct), 6) if near_levels_summary else None,
        "primary_interaction": primary_interaction,
        "primary_interaction_label": INTERACTION_LABELS_CN.get(primary_interaction, primary_interaction),
        "near_levels": sorted_near,
        "confluence_clusters": confluence_clusters,
        "underlying_benchmark": underlying_benchmark,
        "skip_candle_patterns": skip_candle_patterns,
        "timeframes": tf_results,
    }


def _build_confluence_clusters(
    near_levels: list[dict[str, Any]],
    atr_1d: float,
    latest_close: float,
    weights: dict[str, Any],
) -> list[dict[str, Any]]:
    """Cluster near-latest key levels within <= 0.6 * ATR_1d into price confluence clusters."""
    if not near_levels:
        return []

    tol = max(0.6 * atr_1d, 1e-6)
    ordered = sorted(near_levels, key=lambda lv: float(lv["price_ref"]))
    groups: list[list[dict[str, Any]]] = []
    for lv in ordered:
        p = float(lv["price_ref"])
        if not groups:
            groups.append([lv])
            continue
        cur_mid = float(np.mean([float(x["price_ref"]) for x in groups[-1]]))
        if abs(p - cur_mid) <= tol:
            groups[-1].append(lv)
        else:
            groups.append([lv])

    clusters: list[dict[str, Any]] = []
    for idx, grp in enumerate(groups):
        prices = [float(x["price_ref"]) for x in grp]
        p_low = round(min(prices), 4)
        p_high = round(max(prices), 4)
        p_mid = round(float(np.mean(prices)), 4)
        tf_counts = {"1M": 0, "1w": 0, "1d": 0, "1h": 0}
        total_w = 0
        inter_set: list[str] = []
        best_inter = "approaching"
        best_rank = (-1, -1)
        for x in grp:
            tf = x["timeframe"]
            tf_counts[tf] = tf_counts.get(tf, 0) + 1
            w = int(weights.get(tf, 1))
            total_w += w
            inter = x["interaction"]
            if inter not in inter_set:
                inter_set.append(inter)
            rk = (w, INTERACTION_PRIORITY.get(inter, 0))
            if rk > best_rank:
                best_rank = rk
                best_inter = inter

        parts = []
        if tf_counts.get("1M", 0) > 0:
            parts.append(f"月×{tf_counts['1M']}")
        if tf_counts["1w"] > 0:
            parts.append(f"周×{tf_counts['1w']}")
        if tf_counts["1d"] > 0:
            parts.append(f"日×{tf_counts['1d']}")
        if tf_counts["1h"] > 0:
            parts.append(f"1H×{tf_counts['1h']}")
        prefix = " ".join(parts)
        label = f"[{prefix}] 共振 {p_mid:.4f}" if len(grp) > 1 else f"[{prefix}] {grp[0]['label']} {p_mid:.4f}"

        clusters.append(
            {
                "cluster_id": f"cluster_{idx}",
                "price_low": p_low,
                "price_high": p_high,
                "price_mid": p_mid,
                "total_weight": int(total_w),
                "level_count": len(grp),
                "level_ids": [x["id"] for x in grp],
                "timeframes": tf_counts,
                "interactions": inter_set,
                "primary_interaction": best_inter,
                "primary_interaction_label": INTERACTION_LABELS_CN.get(best_inter, best_inter),
                "distance_pct": round(abs(latest_close - p_mid) / latest_close, 6) if latest_close > 0 else 0.0,
                "label": label,
            }
        )

    clusters.sort(key=lambda c: (-c["total_weight"], c["distance_pct"]))
    return clusters


def rank_universe(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort analyzed ETFs from highest total_score to lowest and assign 1-based rank."""
    ranked = sorted(
        results,
        key=lambda r: (
            -int(r.get("total_score", 0)),
            -int(r.get("scores", {}).get("1w", 0)),
            -int(r.get("scores", {}).get("1d", 0)),
            float(r["min_distance_pct"]) if r.get("min_distance_pct") is not None else 999.0,
            str(r.get("symbol", "")),
        ),
    )
    for idx, item in enumerate(ranked, start=1):
        item["rank"] = idx
    return ranked
