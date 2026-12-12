"""Volume Profile and Point of Control (POC) calculations for full window and trend legs."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.price_action.swings import to_unix_ts


def compute_volume_profile(df: pd.DataFrame, num_bins: int = 45) -> dict:
    """Compute volume-by-price histogram over ``df`` and extract POC + 70% Value Area."""
    if df.empty:
        return {"poc_price": None, "value_area_low": None, "value_area_high": None, "bins": []}

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    vols = df["volume"].to_numpy(dtype=np.float64)

    p_min = float(np.min(lows))
    p_max = float(np.max(highs))
    if p_max <= p_min or num_bins < 2:
        poc = round(float(np.mean(closes)), 4)
        return {"poc_price": poc, "value_area_low": poc, "value_area_high": poc, "bins": []}

    edges = np.linspace(p_min, p_max, num_bins + 1)
    bin_vols = np.zeros(num_bins, dtype=np.float64)

    for lo, hi, c, v in zip(lows, highs, closes, vols):
        if v <= 0:
            continue
        if hi <= lo:
            idx = int(np.clip(np.searchsorted(edges, c, side="right") - 1, 0, num_bins - 1))
            bin_vols[idx] += v
            continue
        # Overlap of [lo, hi] with each bin [edges[b], edges[b+1]]
        b_start = int(np.clip(np.searchsorted(edges, lo, side="right") - 1, 0, num_bins - 1))
        b_end = int(np.clip(np.searchsorted(edges, hi, side="left"), 0, num_bins - 1))
        if b_start == b_end:
            bin_vols[b_start] += v
        else:
            span = hi - lo
            for b in range(b_start, b_end + 1):
                ov = max(0.0, min(hi, edges[b + 1]) - max(lo, edges[b]))
                bin_vols[b] += v * (ov / span)

    total_vol = float(np.sum(bin_vols))
    if total_vol <= 0:
        poc = round(float(np.mean(closes)), 4)
        return {"poc_price": poc, "value_area_low": poc, "value_area_high": poc, "bins": []}

    poc_idx = int(np.argmax(bin_vols))
    poc_price = round(float(0.5 * (edges[poc_idx] + edges[poc_idx + 1])), 4)

    # 70% Value Area expansion around POC
    va_vol = float(bin_vols[poc_idx])
    left = poc_idx
    right = poc_idx
    target = 0.70 * total_vol
    while va_vol < target and (left > 0 or right < num_bins - 1):
        left_v = bin_vols[left - 1] if left > 0 else -1.0
        right_v = bin_vols[right + 1] if right < num_bins - 1 else -1.0
        if right_v >= left_v:
            right += 1
            va_vol += float(bin_vols[right])
        else:
            left -= 1
            va_vol += float(bin_vols[left])

    bins_out = [
        {
            "price_low": round(float(edges[i]), 4),
            "price_high": round(float(edges[i + 1]), 4),
            "price_mid": round(float(0.5 * (edges[i] + edges[i + 1])), 4),
            "volume": round(float(bin_vols[i]), 2),
        }
        for i in range(num_bins)
    ]

    return {
        "poc_price": poc_price,
        "value_area_low": round(float(edges[left]), 4),
        "value_area_high": round(float(edges[right + 1]), 4),
        "bins": bins_out,
    }


def compute_window_vp_poc(df: pd.DataFrame, timeframe: str, num_bins: int = 45) -> dict | None:
    """Compute full-window Volume Profile POC key level for the given timeframe."""
    vp = compute_volume_profile(df, num_bins=num_bins)
    poc = vp.get("poc_price")
    if poc is None:
        return None
    return {
        "id": f"{timeframe}_vp_poc",
        "timeframe": timeframe,
        "type": "vp_poc",
        "kind": "line",
        "label": "全窗口VP POC",
        "price_ref": poc,
        "price_low": poc,
        "price_high": poc,
        "value_area_low": vp["value_area_low"],
        "value_area_high": vp["value_area_high"],
        "start_ts": to_unix_ts(df["timestamp"].iloc[0]),
        "end_ts": to_unix_ts(df["timestamp"].iloc[-1]),
    }


def compute_leg_vp_poc(df: pd.DataFrame, start_idx: int, end_idx: int, num_bins: int = 35) -> float | None:
    """Compute Volume Profile POC within a specific trend leg ``[start_idx, end_idx]``."""
    if df.empty:
        return None
    s = max(0, min(start_idx, end_idx))
    e = min(len(df) - 1, max(start_idx, end_idx))
    if e - s < 2:
        return None
    sub = df.iloc[s : e + 1]
    vp = compute_volume_profile(sub, num_bins=num_bins)
    return vp.get("poc_price")
