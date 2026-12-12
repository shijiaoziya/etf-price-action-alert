"""Multi-timeframe Price Action scoring, proximity detection, and 4-type interaction classifier."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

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
from src.price_action.volume_profile import compute_window_vp_poc
from src.price_action.zones import (
    detect_climax_days,
    detect_consolidation_zones,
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


def load_settings(settings_path: Path | str | None = None) -> dict[str, Any]:
    """Load system settings JSON."""
    path = Path(settings_path) if settings_path else DEFAULT_SETTINGS_PATH
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def analyze_timeframe(df: pd.DataFrame, timeframe: str, settings: dict[str, Any]) -> dict[str, Any]:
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
    tf_cn_map = {"1w": "周", "1d": "日", "1h": "1H"}
    tf_cn = tf_cn_map.get(timeframe, timeframe)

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
    hsr = detect_horizontal_sr(df_win, atr, swing_highs, swing_lows, pivots, timeframe=timeframe, recent_k=recent_k)
    trendlines = detect_trendlines(df_win, atr, swing_highs, swing_lows, pivots=pivots, timeframe=timeframe, recent_k=max(recent_k, 8))
    pattern_levels, patterns = detect_classic_patterns(df_win, atr, pivots, timeframe=timeframe)
    fib_levels, fib_leg = detect_fib_and_leg_poc(df_win, atr, pivots, timeframe=timeframe, ratios=fib_ratios)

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


def analyze_symbol(
    symbol_meta: dict[str, Any],
    data_by_tf: dict[str, pd.DataFrame],
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Analyze all 3 timeframes (1w, 1d, 1h) for one ETF, score hits, and annotate interactions."""
    analysis_cfg = settings.get("analysis", {})
    prox_cfg = analysis_cfg.get("proximity", {})
    prox_atr_mult = float(prox_cfg.get("prox_atr_mult", 1.5))
    prox_pct_min = float(prox_cfg.get("prox_pct_min", 0.025))
    weights = analysis_cfg.get("weights", {"1w": 3, "1d": 2, "1h": 1})
    timeframes = analysis_cfg.get("timeframes", ["1w", "1d", "1h"])

    tf_results: dict[str, dict[str, Any]] = {}
    for tf in timeframes:
        df_tf = data_by_tf.get(tf, pd.DataFrame())
        tf_results[tf] = analyze_timeframe(df_tf, timeframe=tf, settings=settings)

    # Reference price & ATR from 1d (fallback to 1h/1w if 1d somehow empty)
    ref_tf = tf_results.get("1d") or next(iter(tf_results.values()))
    latest_close = float(ref_tf.get("latest_close", 0.0))
    atr_1d = max(float(ref_tf.get("atr_latest", 0.0)), 1e-6)
    prox = max(prox_atr_mult * atr_1d, prox_pct_min * latest_close) if latest_close > 0 else 0.0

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
        w = int(weights.get(tf, 1))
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

            if is_near:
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

        scores_by_tf[tf] = hit_count

    total_score = sum(int(weights.get(tf, 1)) * scores_by_tf.get(tf, 0) for tf in timeframes)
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
        tf_counts = {"1w": 0, "1d": 0, "1h": 0}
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
