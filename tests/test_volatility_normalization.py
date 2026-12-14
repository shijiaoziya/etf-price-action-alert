"""Tests for pure ATR volatility normalization across M/W/Triple, Rounding, and Consolidation Zones."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.price_action.lines_patterns import (
    detect_classic_patterns,
    detect_rounding_top_bottom,
)
from src.price_action.swings import SwingPoint, compute_atr
from src.price_action.zones import detect_consolidation_zones


def _make_df(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    timeframe: str = "1d",
) -> pd.DataFrame:
    n = len(closes)
    return pd.DataFrame(
        {
            "timestamp": pd.bdate_range("2025-01-02", periods=n),
            "symbol": "VOLTEST",
            "open": opens.astype(np.float64),
            "high": highs.astype(np.float64),
            "low": lows.astype(np.float64),
            "close": closes.astype(np.float64),
            "volume": np.full(n, 1_000_000.0, dtype=np.float64),
        }
    )


def _build_low_vol_m_top_series(p3_price: float) -> tuple[pd.DataFrame, pd.Series, list[SwingPoint]]:
    """Build an 80-bar 1d series around 100.0 with daily ATR ~0.60 (0.6%)."""
    n = 80
    closes = np.empty(n, dtype=np.float64)
    # 0..25: prior uptrend 95.0 -> 100.0
    closes[:26] = np.linspace(95.0, 100.0, 26)
    # 26..37: pullback 100.0 -> 97.5
    closes[26:38] = np.linspace(99.8, 97.5, 12)
    # 38..50: rally 97.5 -> p3_price (with upper wick on p3 bar so close stays <= p1 + 0.5*ATR)
    closes[38:51] = np.linspace(97.7, min(p3_price, 100.1), 13)
    # 51..79: decline below neckline
    closes[51:] = np.linspace(99.8, 95.5, n - 51)

    opens = closes.copy()
    highs = closes + 0.30
    lows = closes - 0.30
    highs[25] = 100.0
    lows[37] = 97.5
    highs[50] = p3_price

    df = _make_df(opens, highs, lows, closes)
    atr = compute_atr(df)
    ts = df["timestamp"]

    pivots = [
        SwingPoint(index=0, time=str(ts.iloc[0].date()), ts=int(ts.iloc[0].timestamp()), price=95.0, kind="low", prominence_atr=5.0),
        SwingPoint(index=25, time=str(ts.iloc[25].date()), ts=int(ts.iloc[25].timestamp()), price=100.0, kind="high", prominence_atr=5.0),
        SwingPoint(index=37, time=str(ts.iloc[37].date()), ts=int(ts.iloc[37].timestamp()), price=97.5, kind="low", prominence_atr=4.0),
        SwingPoint(index=50, time=str(ts.iloc[50].date()), ts=int(ts.iloc[50].timestamp()), price=p3_price, kind="high", prominence_atr=4.0),
    ]
    return df, atr, pivots


def test_low_vol_m_top_uses_pure_atr_not_pct() -> None:
    """Low-vol (~0.6% ATR): 1.8% (~3 ATR) top gap is rejected; 0.5% (~0.8 ATR) is detected."""
    df_wide, atr_wide, pivots_wide = _build_low_vol_m_top_series(101.8)
    assert 0.004 <= float(atr_wide.iloc[50]) / 100.0 <= 0.008
    _, patterns_wide = detect_classic_patterns(df_wide, atr_wide, pivots_wide, timeframe="1d", max_patterns=3)
    assert not any(p["pattern_type"] == "double_top" for p in patterns_wide)

    df_tight, atr_tight, pivots_tight = _build_low_vol_m_top_series(100.5)
    assert 0.004 <= float(atr_tight.iloc[50]) / 100.0 <= 0.008
    _, patterns_tight = detect_classic_patterns(df_tight, atr_tight, pivots_tight, timeframe="1d", max_patterns=3)
    assert any(p["pattern_type"] == "double_top" for p in patterns_tight)


def test_low_vol_rounding_bottom_below_4pct_detected() -> None:
    """Low-vol rounding bottom (depth ~2.6 ATR ≈ 1.8% < 4%) must be detected without 4% floor."""
    n = 90
    closes = np.empty(n, dtype=np.float64)
    # Prior downtrend: 102.5 -> 100.0
    closes[:40] = np.linspace(102.5, 100.0, 40)
    # Quadratic rounding bottom on bars 40..89 (L = 50), depth = 1.80 (1.8% < 4%)
    u = np.linspace(0.0, 1.0, 50)
    closes[40:] = 100.0 - 1.80 * 4.0 * u * (1.0 - u)

    opens = closes.copy()
    # Keep daily ATR ~0.70 so depth 1.80 is ~2.57 ATR (>= 2.2 ATR)
    highs = closes + 0.34
    lows = closes - 0.34

    df = _make_df(opens, highs, lows, closes)
    atr = compute_atr(df)
    mean_atr = float(atr.iloc[40:].mean())
    assert 0.60 <= mean_atr <= 0.78
    assert 1.80 / mean_atr >= 2.2

    ts = df["timestamp"]
    pivots = [
        SwingPoint(index=0, time=str(ts.iloc[0].date()), ts=int(ts.iloc[0].timestamp()), price=float(highs[0]), kind="high", prominence_atr=3.0),
        SwingPoint(index=64, time=str(ts.iloc[64].date()), ts=int(ts.iloc[64].timestamp()), price=float(lows[64]), kind="low", prominence_atr=2.5),
    ]
    patterns = detect_rounding_top_bottom(df, atr, pivots, timeframe="1d", max_candidates=3)
    assert any(p["pattern_type"] == "rounding_bottom" for p in patterns)


def test_high_vol_consolidation_zone_exceeds_8pct_detected() -> None:
    """High-vol consolidation box (~1.9 ATR ≈ 9.5% > 8%, <= 16% of 250-bar range) must be detected."""
    n = 250
    closes = np.empty(n, dtype=np.float64)
    opens = np.empty(n, dtype=np.float64)
    highs = np.empty(n, dtype=np.float64)
    lows = np.empty(n, dtype=np.float64)

    # Bars 0..99: rally from 60.0 to 95.0
    closes[:100] = np.linspace(60.0, 95.0, 100)
    opens[:100] = closes[:100] - 0.3
    highs[:100] = closes[:100] + 2.6
    lows[:100] = closes[:100] - 2.6

    # Bars 100..129 (w=30): horizontal consolidation between 95.25 and 104.75 (height = 9.5, ~9.5% > 8%)
    # Oscillate cleanly to create >= 3 internal reversals and >= 2 touches on both bounds
    pattern = np.array(
        [
            96.0, 98.5, 101.5, 104.0, 104.7, 102.0, 98.5, 95.3, 96.5, 100.0,
            103.5, 104.7, 101.5, 98.0, 95.3, 97.5, 101.0, 104.5, 103.0, 99.5,
            96.0, 95.3, 98.5, 102.0, 104.7, 102.5, 99.0, 96.0, 98.0, 101.5,
        ],
        dtype=np.float64,
    )
    closes[100:130] = pattern
    opens[100:130] = pattern
    # Daily bar range ~5.2 -> ATR ~5.2 inside zone so height 9.5 is ~1.83 ATR (<= 2.0 ATR)
    for idx in range(100, 130):
        highs[idx] = min(104.75, pattern[idx - 100] + 2.75)
        lows[idx] = max(95.25, pattern[idx - 100] - 2.75)
        # Ensure exact boundary touches on upper/lower edges
        if pattern[idx - 100] >= 104.5:
            highs[idx] = 104.75
        if pattern[idx - 100] <= 95.5:
            lows[idx] = 95.25

    # Bars 130..249: breakout rally from 105.0 to 140.0 (250-bar range = 80.0 -> 16% = 12.8 > 9.5)
    closes[130:] = np.linspace(105.0, 140.0, n - 130)
    opens[130:] = closes[130:] - 0.3
    highs[130:] = closes[130:] + 2.6
    lows[130:] = closes[130:] - 2.6

    df = _make_df(opens, highs, lows, closes)
    atr = compute_atr(df)
    zone_atr = float(atr.iloc[100:130].mean())
    assert 4.8 <= zone_atr <= 6.2
    assert 0.5 * zone_atr <= 9.5 <= 2.0 * zone_atr

    zones = detect_consolidation_zones(df, atr, [], [], timeframe="1d", max_zones=10)
    assert len(zones) >= 1
    assert any((z["price_high"] - z["price_low"]) / (0.5 * (z["price_high"] + z["price_low"])) > 0.08 for z in zones)
