"""Strict-causal cross-sectional momentum and reversal factor engine."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

EPS = 1e-12

MOMENTUM_WEIGHTS: dict[str, float] = {
    "mom_vol_adj": 0.35,
    "mom_smoothness": 0.25,
    "mom_high_prox": 0.20,
    "mom_trend_confirm": 0.20,
}

REVERSAL_WEIGHTS: dict[str, float] = {
    "rev_short_oversold": 0.35,
    "rev_dislocation": 0.25,
    "rev_rsi_stabilize": 0.20,
    "rev_drawdown_exhaust": 0.20,
}

ALL_SUBFACTORS: tuple[str, ...] = tuple(MOMENTUM_WEIGHTS) + tuple(REVERSAL_WEIGHTS)


def _finite(val: float, default: float = 0.0) -> float:
    """Return a finite Python float, replacing NaN/inf with default."""
    f = float(val)
    return f if math.isfinite(f) else float(default)


def _clean_array(series_or_arr: Any, default: float = 0.0) -> np.ndarray:
    """Convert input to a finite float64 1-D numpy array."""
    arr = np.asarray(series_or_arr, dtype=np.float64)
    return np.nan_to_num(arr, nan=default, posinf=default, neginf=default)


def _window_return(close: np.ndarray, window: int) -> tuple[float, int]:
    """Compute causal return over `window` bars with fallback to available history."""
    n = len(close)
    if n < 2:
        return 0.0, 0
    eff = min(window, n - 1)
    base = float(close[-1 - eff])
    last = float(close[-1])
    if base <= EPS:
        return 0.0, eff
    return _finite(last / base - 1.0), eff


def _compute_rsi_wilder(close: np.ndarray, period: int = 14) -> float:
    """Compute causal Wilder RSI using only history up to close[-1]."""
    if len(close) < 2:
        return 50.0
    delta = np.diff(close)
    gains = np.where(delta > 0.0, delta, 0.0)
    losses = np.where(delta < 0.0, -delta, 0.0)

    if len(delta) < period:
        avg_gain = float(np.mean(gains))
        avg_loss = float(np.mean(losses))
    else:
        avg_gain = float(np.mean(gains[:period]))
        avg_loss = float(np.mean(losses[:period]))
        for i in range(period, len(delta)):
            avg_gain = (avg_gain * (period - 1) + float(gains[i])) / period
            avg_loss = (avg_loss * (period - 1) + float(losses[i])) / period

    if avg_loss <= EPS and avg_gain <= EPS:
        return 50.0
    if avg_loss <= EPS:
        return 100.0
    rs = avg_gain / avg_loss
    return _finite(100.0 - 100.0 / (1.0 + rs), default=50.0)


def _ols_smoothness(close_window: np.ndarray) -> float:
    """Compute sign(slope) * R^2 from OLS regression on log(close_window), clamped to [-1, 1]."""
    n = len(close_window)
    if n < 3:
        return 0.0
    y = np.log(np.maximum(close_window, EPS))
    x = np.arange(n, dtype=np.float64)
    dx = x - float(np.mean(x))
    dy = y - float(np.mean(y))
    ss_xx = float(np.sum(dx * dx))
    ss_yy = float(np.sum(dy * dy))
    if ss_xx <= EPS or ss_yy <= EPS:
        return 0.0
    ss_xy = float(np.sum(dx * dy))
    slope = ss_xy / ss_xx
    r2 = (ss_xy * ss_xy) / (ss_xx * ss_yy)
    val = math.copysign(r2, slope) if slope != 0.0 else 0.0
    return _finite(float(np.clip(val, -1.0, 1.0)))


def _empty_raw_factors() -> dict[str, Any]:
    return {
        "raw": {k: 0.0 for k in ALL_SUBFACTORS},
        "has_volume": False,
        "r5": 0.0,
        "r20": 0.0,
        "r60": 0.0,
        "rsi14": 50.0,
    }


def compute_raw_factors(df_1d: pd.DataFrame) -> dict[str, Any]:
    """Compute strictly causal raw momentum and reversal sub-factors from daily OHLCV."""
    if df_1d is None or len(df_1d) < 2:
        return _empty_raw_factors()

    close = _clean_array(df_1d["close"].to_numpy())
    open_ = _clean_array(df_1d["open"].to_numpy())
    high = _clean_array(df_1d["high"].to_numpy())
    low = _clean_array(df_1d["low"].to_numpy())
    if "volume" in df_1d.columns:
        volume = np.maximum(_clean_array(df_1d["volume"].to_numpy()), 0.0)
    else:
        volume = np.zeros_like(close)

    n = len(close)
    prev_close = close[:-1]
    daily_ret = np.where(prev_close > EPS, close[1:] / np.maximum(prev_close, EPS) - 1.0, 0.0)
    daily_ret = _clean_array(daily_ret)

    r_5, w_5 = _window_return(close, 5)
    r_10, w_10 = _window_return(close, 10)
    r_20, w_20 = _window_return(close, 20)
    r_60, w_60 = _window_return(close, 60)

    sigma_20 = float(np.std(daily_ret[-20:])) if len(daily_ret) >= 1 else 0.0
    sigma_60 = float(np.std(daily_ret[-w_60:])) if len(daily_ret) >= 1 and w_60 >= 1 else sigma_20

    tr = np.empty(n, dtype=np.float64)
    tr[0] = max(0.0, high[0] - low[0])
    if n > 1:
        tr[1:] = np.maximum(
            high[1:] - low[1:],
            np.maximum(np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])),
        )
    atr_20 = float(np.mean(tr[-20:]))

    ma20 = float(np.mean(close[-20:]))
    ma60 = float(np.mean(close[-60:]))
    rsi_14 = _compute_rsi_wilder(close, period=14)
    bb_mid = ma20
    bb_std = float(np.std(close[-20:]))

    vol_20 = float(np.mean(volume[-20:]))
    vol_5 = float(np.mean(volume[-5:]))
    has_volume = bool(vol_20 > 0.0 and math.isfinite(vol_20))

    # --- Momentum sub-factors ---
    denom_20 = max(sigma_20 * math.sqrt(max(w_20, 1)), EPS)
    denom_60 = max(sigma_60 * math.sqrt(max(w_60, 1)), EPS)
    mom_vol_adj = 0.5 * (r_20 / denom_20) + 0.5 * (r_60 / denom_60)

    mom_smoothness = _ols_smoothness(close[-60:])

    high_250 = float(np.max(high[-250:]))
    mom_high_prox = float(close[-1] / high_250) if high_250 > EPS else 0.0

    atr_denom = max(atr_20, EPS)
    mom_trend_confirm = 0.5 * ((close[-1] - ma20) / atr_denom) + 0.5 * ((ma20 - ma60) / atr_denom)
    if vol_20 > 0.0 and vol_5 > 0.0:
        vol_confirm = float(np.clip(math.log(vol_5 / vol_20), -1.0, 1.0))
        sign_r20 = 1.0 if r_20 > 0.0 else (-1.0 if r_20 < 0.0 else 0.0)
        mom_trend_confirm += 0.25 * vol_confirm * sign_r20

    # --- Reversal sub-factors (higher = stronger oversold stabilization potential) ---
    denom_5 = max(sigma_20 * math.sqrt(max(w_5, 1)), EPS)
    denom_10 = max(sigma_20 * math.sqrt(max(w_10, 1)), EPS)
    rev_short_oversold = -(0.6 * (r_5 / denom_5) + 0.4 * (r_10 / denom_10))

    bb_denom = max(2.0 * bb_std, EPS)
    rev_dislocation = 0.5 * (-(close[-1] - ma20) / atr_denom) + 0.5 * (-(close[-1] - bb_mid) / bb_denom)

    k_bars = min(3, n)
    o3 = open_[-k_bars:]
    h3 = high[-k_bars:]
    l3 = low[-k_bars:]
    c3 = close[-k_bars:]
    rng3 = np.maximum(h3 - l3, EPS)
    lower_wick = (np.minimum(o3, c3) - l3) / rng3
    close_pos = (c3 - l3) / rng3
    stabilize_score = float(np.mean(0.5 * (lower_wick + close_pos))) - 0.5
    rev_rsi_stabilize = 0.65 * ((50.0 - rsi_14) / 25.0) + 0.35 * stabilize_score

    high_20 = float(np.max(high[-20:]))
    dd_20 = (close[-1] / high_20 - 1.0) if high_20 > EPS else 0.0
    rev_drawdown_exhaust = -dd_20 / denom_20
    if vol_20 > 0.0:
        vol_5_max = float(np.max(volume[-5:]))
        if vol_5_max >= 1.5 * vol_20 and volume[-1] < vol_20:
            spike_bonus = 0.25 * max(0.0, vol_5_max / vol_20 - 1.5)
            shrink_bonus = 0.25 * max(0.0, 1.0 - volume[-1] / vol_20)
            rev_drawdown_exhaust += float(np.clip(spike_bonus + shrink_bonus, 0.0, 0.5))

    raw = {
        "mom_vol_adj": _finite(mom_vol_adj),
        "mom_smoothness": _finite(mom_smoothness),
        "mom_high_prox": _finite(mom_high_prox),
        "mom_trend_confirm": _finite(mom_trend_confirm),
        "rev_short_oversold": _finite(rev_short_oversold),
        "rev_dislocation": _finite(rev_dislocation),
        "rev_rsi_stabilize": _finite(rev_rsi_stabilize),
        "rev_drawdown_exhaust": _finite(rev_drawdown_exhaust),
    }

    return {
        "raw": raw,
        "has_volume": has_volume,
        "r5": _finite(r_5),
        "r20": _finite(r_20),
        "r60": _finite(r_60),
        "rsi14": _finite(rsi_14, default=50.0),
    }


def _extract_raw_bundle(item: dict[str, Any]) -> dict[str, Any] | None:
    """Locate raw factor payload on a board item."""
    for key in ("_raw_factors", "raw_factors"):
        bundle = item.get(key)
        if isinstance(bundle, dict) and isinstance(bundle.get("raw"), dict):
            return bundle
    factors = item.get("factors")
    if isinstance(factors, dict) and isinstance(factors.get("raw"), dict):
        return factors
    return None


def _zscore_winsorized(values: list[float]) -> list[float]:
    """Cross-sectional z-score with [-3.0, +3.0] winsorization."""
    n = len(values)
    if n < 2:
        return [0.0] * n
    arr = np.asarray(values, dtype=np.float64)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    std = float(np.std(arr))
    if std < EPS:
        return [0.0] * n
    mean = float(np.mean(arr))
    z = np.clip((arr - mean) / std, -3.0, 3.0)
    return [_finite(v) for v in z]


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _calibrate_scores(composite_z: list[float]) -> list[float]:
    """Map composite z-scores smoothly to [0.0, 100.0] using z-CDF + percentile rank blend."""
    n = len(composite_z)
    if n < 2:
        return [50.0] * n

    arr = np.asarray(composite_z, dtype=np.float64)
    std = float(np.std(arr))
    if std < EPS:
        return [50.0] * n

    mean = float(np.mean(arr))
    z_std = np.clip((arr - mean) / std, -3.0, 3.0)

    # Average-rank percentile in [0, 100] so ties receive identical percentiles
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and abs(arr[order[j]] - arr[order[i]]) <= EPS:
            j += 1
        avg_rank = 0.5 * (i + j - 1)
        pct = ((avg_rank + 0.5) / n) * 100.0
        for k in range(i, j):
            ranks[order[k]] = pct
        i = j

    scores: list[float] = []
    for idx in range(n):
        cdf_score = _norm_cdf(float(z_std[idx])) * 100.0
        blended = 0.5 * cdf_score + 0.5 * float(ranks[idx])
        scores.append(round(float(np.clip(blended, 0.0, 100.0)), 1))
    return scores


def score_board_factors(items: list[dict[str, Any]]) -> None:
    """In-place cross-sectional standardization and [0, 100] scoring for a single board."""
    if not items:
        return

    valid_indices: list[int] = []
    bundles: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        bundle = _extract_raw_bundle(item)
        if bundle is not None:
            valid_indices.append(idx)
            bundles.append(bundle)
        else:
            item["momentum_score"] = 50.0
            item["reversal_score"] = 50.0
            item["factors"] = {
                "mom_z": 0.0,
                "rev_z": 0.0,
                "r5": 0.0,
                "r20": 0.0,
                "r60": 0.0,
                "rsi14": 50.0,
            }

    if not valid_indices:
        return

    z_by_factor: dict[str, list[float]] = {}
    for name in ALL_SUBFACTORS:
        raw_vals = [_finite(b["raw"].get(name, 0.0)) for b in bundles]
        z_by_factor[name] = _zscore_winsorized(raw_vals)

    mom_z_list: list[float] = []
    rev_z_list: list[float] = []
    for pos in range(len(valid_indices)):
        mz = sum(w * z_by_factor[k][pos] for k, w in MOMENTUM_WEIGHTS.items())
        rz = sum(w * z_by_factor[k][pos] for k, w in REVERSAL_WEIGHTS.items())
        mom_z_list.append(_finite(mz))
        rev_z_list.append(_finite(rz))

    mom_scores = _calibrate_scores(mom_z_list)
    rev_scores = _calibrate_scores(rev_z_list)

    for pos, item_idx in enumerate(valid_indices):
        item = items[item_idx]
        bundle = bundles[pos]
        item["momentum_score"] = mom_scores[pos]
        item["reversal_score"] = rev_scores[pos]
        item["factors"] = {
            "mom_z": round(mom_z_list[pos], 4),
            "rev_z": round(rev_z_list[pos], 4),
            "r5": round(_finite(bundle.get("r5", 0.0)), 4),
            "r20": round(_finite(bundle.get("r20", 0.0)), 4),
            "r60": round(_finite(bundle.get("r60", 0.0)), 4),
            "rsi14": round(_finite(bundle.get("rsi14", 50.0), default=50.0), 2),
        }
