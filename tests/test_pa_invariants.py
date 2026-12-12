"""Gate 2: Price Action mathematical invariants, synthetic ground-truth, and real-ETF checks."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.data.cleaner import load_ohlcv
from src.price_action.lines_patterns import (
    detect_classic_patterns,
    detect_fib_and_leg_poc,
    detect_horizontal_sr,
    detect_trendlines,
)
from src.price_action.scorer import (
    _classify_interaction,
    analyze_symbol,
    analyze_timeframe,
    load_settings,
    rank_universe,
)
from src.price_action.swings import (
    compute_atr,
    compute_volume_ma,
    find_minor_swings,
    find_zigzag_pivots,
)
from src.price_action.volume_profile import compute_leg_vp_poc, compute_window_vp_poc
from src.price_action.zones import (
    detect_climax_days,
    detect_consolidation_zones,
    detect_significant_gaps,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT_DIR / "data" / "cache"


def _make_ohlcv_df(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    timeframe: str = "1d",
    symbol: str = "TEST",
) -> pd.DataFrame:
    n = len(closes)
    if timeframe == "1h":
        ts = pd.date_range("2026-01-05 10:30:00", periods=n, freq="h")
    elif timeframe == "1w":
        ts = pd.date_range("2022-01-07", periods=n, freq="W-FRI")
    else:
        ts = pd.bdate_range("2025-01-02", periods=n)
    return pd.DataFrame(
        {
            "timestamp": ts,
            "symbol": symbol,
            "open": opens.astype(np.float64),
            "high": highs.astype(np.float64),
            "low": lows.astype(np.float64),
            "close": closes.astype(np.float64),
            "volume": volumes.astype(np.float64),
        }
    )


def test_synthetic_significant_gap_exact_bounds() -> None:
    """Significant upward gap (>= 0.35*ATR) must be detected with exact [low, high] bounds."""
    n = 30
    closes = np.full(n, 10.0)
    opens = np.full(n, 10.0)
    highs = np.full(n, 10.05)
    lows = np.full(n, 9.95)
    vols = np.full(n, 1_000_000.0)

    # Plant an upward gap at bar 20: prev high=10.05, bar 20..29 low=10.40, close=10.45, high=10.50
    opens[20:] = 10.42
    lows[20:] = 10.40
    closes[20:] = 10.45
    highs[20:] = 10.50

    df = _make_ohlcv_df(opens, highs, lows, closes, vols)
    atr = compute_atr(df)
    gaps = detect_significant_gaps(df, atr, timeframe="1d", min_gap_atr=0.35)

    assert len(gaps) == 1
    g = gaps[0]
    assert g["direction"] == "up"
    assert g["price_low"] == pytest.approx(10.05, abs=1e-4)
    assert g["price_high"] == pytest.approx(10.40, abs=1e-4)


def test_synthetic_consolidation_zone_bounds() -> None:
    """Trend leg -> horizontal platform -> trend leg must detect the middle zone; pure trend must emit 0 zones."""
    leg1 = np.linspace(8.5, 10.0, 15)
    plat = np.array([10.06, 10.25, 10.46, 10.24, 10.04, 10.28, 10.48, 10.22, 10.03, 10.26] * 2)
    leg2 = np.linspace(10.55, 12.5, 15)
    closes = np.concatenate([leg1, plat, leg2])
    opens = closes - 0.02
    highs = closes + 0.04
    lows = closes - 0.04
    vols = np.full(len(closes), 1_000_000.0)

    df = _make_ohlcv_df(opens, highs, lows, closes, vols)
    atr = compute_atr(df)
    sh, sl = find_minor_swings(df, "1d", order=2, atr=atr)
    zones = detect_consolidation_zones(df, atr, sh, sl, timeframe="1d")

    assert len(zones) >= 1
    z = zones[0]
    assert z["kind"] == "band"
    assert z["price_low"] == pytest.approx(10.0, abs=0.12)
    assert z["price_high"] == pytest.approx(10.5, abs=0.12)
    plat_start_ts = int(pd.Timestamp(df["timestamp"].iloc[15]).tz_localize("Asia/Shanghai").timestamp())
    plat_end_ts = int(pd.Timestamp(df["timestamp"].iloc[34]).tz_localize("Asia/Shanghai").timestamp())
    assert z["start_ts"] >= plat_start_ts - 86400 * 3
    assert z["end_ts"] <= plat_end_ts + 86400 * 3

    # Negative case: pure unilateral uptrend must detect 0 consolidation zones
    n_trend = 60
    c_trend = np.linspace(10.0, 20.0, n_trend)
    df_trend = _make_ohlcv_df(c_trend - 0.05, c_trend + 0.06, c_trend - 0.07, c_trend, np.full(n_trend, 1e6))
    atr_trend = compute_atr(df_trend)
    sh_t, sl_t = find_minor_swings(df_trend, "1d", order=2, atr=atr_trend)
    assert detect_consolidation_zones(df_trend, atr_trend, sh_t, sl_t, timeframe="1d") == []


def test_synthetic_climax_day_1d_only() -> None:
    """Climax day (>= 2.0x MA20) must trigger on 1d, return all qualifying climax_bars, and suppress 1w/1h."""
    n = 60
    closes = np.linspace(10.0, 10.6, n)
    opens = closes - 0.02
    highs = closes + 0.05
    lows = opens - 0.05
    vols = np.full(n, 1_000_000.0)
    # 1.5x must NOT trigger; 6 bars >= 2.0x MUST all appear in climax_bars while key_levels caps at 5
    vols[18] = 1_500_000.0
    climax_indices = [22, 27, 33, 39, 45, 52]
    for idx in climax_indices:
        vols[idx] = 3_200_000.0
    vols[52] = 4_200_000.0

    df_1d = _make_ohlcv_df(opens, highs, lows, closes, vols, timeframe="1d")
    ma20 = compute_volume_ma(df_1d, 20)
    lv_1d, bars_1d = detect_climax_days(df_1d, ma20, timeframe="1d", mult=2.0)
    assert len(bars_1d) == len(climax_indices)
    assert len(lv_1d) == 5
    assert all(b["volume_ratio"] >= 2.0 for b in bars_1d)
    assert any(abs(lv["price_ref"] - float(closes[52])) < 1e-4 for lv in lv_1d)

    for tf in ("1w", "1h"):
        df_tf = _make_ohlcv_df(opens, highs, lows, closes, vols, timeframe=tf)
        lv_tf, bars_tf = detect_climax_days(df_tf, compute_volume_ma(df_tf, 20), timeframe=tf, mult=2.0)
        assert lv_tf == [] and bars_tf == []


def test_synthetic_volume_profile_poc_exact_bin() -> None:
    """VP POC must land on the price bin where concentrated volume was placed."""
    n = 250
    closes = np.linspace(9.0, 11.0, n)
    opens = closes - 0.01
    highs = closes + 0.02
    lows = opens - 0.02
    vols = np.full(n, 100_000.0)

    # Concentrate massive volume around price ~10.20 (indices 148..152)
    vols[148:153] = 50_000_000.0
    target_price = float(np.mean(closes[148:153]))

    df = _make_ohlcv_df(opens, highs, lows, closes, vols)
    vp = compute_window_vp_poc(df, timeframe="1d", num_bins=45)
    assert vp is not None
    assert vp["type"] == "vp_poc"
    assert abs(vp["price_ref"] - target_price) <= 0.06


def test_synthetic_horizontal_sr_and_trendline_projection() -> None:
    """Horizontal S/R and rising support trendline must fit exact slope and project to latest bar."""
    n = 60
    # Base rising support line: y(i) = 10.0 + 0.05 * i
    # Create 3 distinct swing lows touching 10.0 + 0.05*i at i=10, 25, 40, and bounces in between
    closes = np.zeros(n)
    for i in range(n):
        base = 10.0 + 0.05 * i
        # Wave above the rising support line, touching it at i=10, 25, 40
        phase = abs(((i - 10) % 15) - 7.5)
        closes[i] = base + 0.08 * (7.5 - abs(phase - 7.5))
    # Force exact lows at i=10, 25, 40
    lows = closes - 0.03
    highs = closes + 0.03
    opens = closes - 0.01
    for idx in (10, 25, 40):
        lows[idx] = 10.0 + 0.05 * idx
        closes[idx] = lows[idx] + 0.04
        opens[idx] = lows[idx] + 0.02
        highs[idx] = closes[idx] + 0.02

    vols = np.full(n, 1_000_000.0)
    df = _make_ohlcv_df(opens, highs, lows, closes, vols)
    atr = compute_atr(df)
    sh, sl = find_minor_swings(df, "1d", order=3, atr=atr)
    pivots = find_zigzag_pivots(df, "1d", atr=atr, atr_mult=1.5, min_bars=3)

    tlines = detect_trendlines(df, atr, sh, sl, timeframe="1d")
    up_lines = [t for t in tlines if t["direction"] == "up"]
    assert len(up_lines) >= 1
    expected_proj = 10.0 + 0.05 * (n - 1)
    assert any(abs(t["price_ref"] - expected_proj) <= 0.15 for t in up_lines)

    # Also test horizontal S/R with two equal swing highs at 15.0
    closes2 = np.array([14.0, 14.3, 14.7, 15.0, 14.6, 14.2, 13.8, 14.2, 14.7, 15.0, 14.5, 14.1, 14.3, 14.6, 14.8] * 2)
    df2 = _make_ohlcv_df(closes2 - 0.02, closes2 + 0.03, closes2 - 0.04, closes2, np.full(len(closes2), 1e6))
    atr2 = compute_atr(df2)
    sh2, sl2 = find_minor_swings(df2, "1d", order=2, atr=atr2)
    piv2 = find_zigzag_pivots(df2, "1d", atr=atr2)
    hsr = detect_horizontal_sr(df2, atr2, sh2, sl2, piv2, timeframe="1d")
    assert any(abs(lv["price_ref"] - 15.03) <= 0.15 for lv in hsr)


def test_synthetic_m_top_and_measured_move() -> None:
    """M-top (double top) must emit top_bottom, neckline, and 1x measured move target."""
    # Construct clean M-top: 10.0 -> 12.0 (p1 at 10) -> 10.5 (p2 at 20) -> 12.0 (p3 at 30) -> 10.2 (end at 40)
    seg1 = np.linspace(10.0, 12.0, 11)
    seg2 = np.linspace(12.0, 10.5, 11)[1:]
    seg3 = np.linspace(10.5, 12.0, 11)[1:]
    seg4 = np.linspace(12.0, 10.2, 11)[1:]
    closes = np.concatenate([seg1, seg2, seg3, seg4])
    opens = closes - 0.01
    highs = closes + 0.03
    lows = closes - 0.03
    vols = np.full(len(closes), 1_000_000.0)

    df = _make_ohlcv_df(opens, highs, lows, closes, vols)
    atr = compute_atr(df)
    pivots = find_zigzag_pivots(df, "1d", atr=atr, atr_mult=1.5, min_bars=3)
    levels, patterns = detect_classic_patterns(df, atr, pivots, timeframe="1d")

    m_tops = [p for p in patterns if p["pattern_type"] == "double_top"]
    assert len(m_tops) >= 1
    p = m_tops[0]
    assert p["top_bottom_price"] == pytest.approx(12.03, abs=0.10)
    assert p["neckline_price"] == pytest.approx(10.47, abs=0.10)
    expected_mm = p["neckline_price"] - (p["top_bottom_price"] - p["neckline_price"])
    assert p["measured_move_price"] == pytest.approx(expected_mm, abs=1e-3)
    assert {lv["type"] for lv in levels} >= {"pattern_top_bottom", "pattern_neckline", "pattern_measured_move"}


def test_synthetic_fibonacci_and_leg_poc() -> None:
    """Continuous trend leg must produce exact 0.382/0.5/0.618 retracements and leg_vp_poc."""
    # Up leg from 10.0 (idx 5) to 20.0 (idx 25), then slight pullback to 18.0 (idx 32)
    seg0 = np.full(6, 10.0)
    seg1 = np.linspace(10.0, 20.0, 21)[1:]
    seg2 = np.linspace(20.0, 17.5, 8)[1:]
    closes = np.concatenate([seg0, seg1, seg2])
    opens = closes - 0.02
    highs = closes + 0.04
    lows = closes - 0.04
    vols = np.full(len(closes), 100_000.0)
    vols[15] = 20_000_000.0  # Concentrate volume at midpoint ~15.0 inside the up leg

    df = _make_ohlcv_df(opens, highs, lows, closes, vols)
    atr = compute_atr(df)
    pivots = find_zigzag_pivots(df, "1d", atr=atr, atr_mult=1.5, min_bars=3)
    fib_levels, fib_leg = detect_fib_and_leg_poc(df, atr, pivots, timeframe="1d")

    assert fib_leg is not None
    by_type = {lv["type"]: lv["price_ref"] for lv in fib_levels}
    span = abs(fib_leg["end_price"] - fib_leg["start_price"])
    is_up = fib_leg["direction"] == "up"
    for r, key in ((0.382, "fib_382"), (0.5, "fib_500"), (0.618, "fib_618")):
        expected = (fib_leg["end_price"] - r * span) if is_up else (fib_leg["end_price"] + r * span)
        assert by_type[key] == pytest.approx(expected, abs=1e-3)
    assert "leg_vp_poc" in by_type
    poc_direct = compute_leg_vp_poc(df, 5, 25)
    assert poc_direct is not None


def test_four_interaction_types_and_weighted_scoring() -> None:
    """Verify all 4 interaction types and strict 3*1w + 2*1d + 1*1h scoring."""
    base_lv = {"price_ref": 10.0, "price_low": 10.0, "price_high": 10.0}
    atr_s = pd.Series([0.2] * 5)
    prox = 0.3

    # 1. Approaching: price near 10.0 without crossing
    df_app = _make_ohlcv_df(
        np.array([9.7, 9.75, 9.8, 9.82, 9.85]),
        np.array([9.75, 9.8, 9.85, 9.88, 9.90]),
        np.array([9.65, 9.7, 9.75, 9.78, 9.80]),
        np.array([9.72, 9.76, 9.82, 9.84, 9.88]),
        np.full(5, 1e6),
    )
    assert _classify_interaction(df_app, atr_s, base_lv, True, prox) == "approaching"

    # 2. Breakout: close crosses decisively above 10.0
    df_bo = _make_ohlcv_df(
        np.array([9.8, 9.85, 9.9, 9.95, 9.98]),
        np.array([9.85, 9.9, 9.95, 9.99, 10.18]),
        np.array([9.75, 9.8, 9.85, 9.9, 9.95]),
        np.array([9.82, 9.86, 9.92, 9.95, 10.15]),
        np.full(5, 1e6),
    )
    assert _classify_interaction(df_bo, atr_s, base_lv, True, prox) == "breakout"

    # 3. Fakeout (Upthrust): high pierces > 10.0 + 0.22*0.2=10.044, close falls back < 10.0 - 0.05*0.2=9.99
    df_fo = _make_ohlcv_df(
        np.array([9.8, 9.85, 9.9, 9.95, 9.96]),
        np.array([9.85, 9.9, 9.95, 9.98, 10.15]),
        np.array([9.75, 9.8, 9.85, 9.9, 9.88]),
        np.array([9.82, 9.86, 9.92, 9.95, 9.90]),
        np.full(5, 1e6),
    )
    assert _classify_interaction(df_fo, atr_s, base_lv, True, prox) == "fakeout"

    # 4. Breakout & Retest: earlier bar broke above 10.0, latest bar pulls back near 10.0 and holds
    df_rt = _make_ohlcv_df(
        np.array([9.8, 9.9, 10.05, 10.2, 10.12]),
        np.array([9.85, 9.95, 10.22, 10.25, 10.15]),
        np.array([9.75, 9.85, 10.02, 10.10, 10.01]),
        np.array([9.82, 9.92, 10.18, 10.15, 10.05]),
        np.full(5, 1e6),
    )
    assert _classify_interaction(df_rt, atr_s, base_lv, True, prox) == "breakout_retest"


@pytest.mark.parametrize("symbol", ["588000", "518880", "159915", "513030", "512400"])
def test_real_etf_three_timeframe_analysis_and_weights(symbol: str) -> None:
    """Run full 3-timeframe analysis on 5 real cached ETFs and verify scoring/schema invariants."""
    settings = load_settings()
    data_by_tf = {tf: load_ohlcv(symbol, tf, cache_dir=CACHE_DIR) for tf in ("1w", "1d", "1h")}
    for tf, df in data_by_tf.items():
        assert df is not None and not df.empty, f"Missing {symbol} [{tf}]"

    res = analyze_symbol({"symbol": symbol, "name": symbol, "exchange": "sh", "category": "测试"}, data_by_tf, settings)

    s = res["scores"]
    expected_total = 3 * s["1w"] + 2 * s["1d"] + 1 * s["1h"]
    assert s["total"] == expected_total
    assert res["total_score"] == expected_total
    assert res["near_levels_count"] == s["1w"] + s["1d"] + s["1h"]

    # 1w and 1h must never emit climax_day or climax_bars
    assert res["timeframes"]["1w"]["climax_bars"] == []
    assert res["timeframes"]["1h"]["climax_bars"] == []
    assert not any(lv["type"] == "climax_day" for lv in res["timeframes"]["1w"]["key_levels"])
    assert not any(lv["type"] == "climax_day" for lv in res["timeframes"]["1h"]["key_levels"])

    # Time formatting contract: 1h -> int unix seconds, 1d/1w -> YYYY-MM-DD str
    assert isinstance(res["timeframes"]["1h"]["bars"][-1]["time"], int)
    assert isinstance(res["timeframes"]["1d"]["bars"][-1]["time"], str)
    assert isinstance(res["timeframes"]["1w"]["bars"][-1]["time"], str)

    ranked = rank_universe([res])
    assert ranked[0]["rank"] == 1

    # Verify zigzag strict alternation & monotonic timestamps across all 3 timeframes
    for tf_name, tf_obj in res["timeframes"].items():
        zz = tf_obj.get("zigzag", [])
        assert len(zz) >= 2, f"{symbol} [{tf_name}]: expected >=2 zigzag pivots"
        for a, b in zip(zz, zz[1:]):
            assert a["type"] != b["type"], f"{symbol} [{tf_name}]: non-alternating zigzag {a} -> {b}"
            assert a["ts"] < b["ts"], f"{symbol} [{tf_name}]: non-increasing zigzag ts {a} -> {b}"

        # Verify start_ts / end_ts on key_levels where applicable
        for lv in tf_obj.get("key_levels", []):
            if "start_ts" in lv and "end_ts" in lv:
                assert isinstance(lv["start_ts"], int) and isinstance(lv["end_ts"], int)
                assert lv["start_ts"] <= lv["end_ts"]

        # Verify simplification caps across all timeframes
        kls = tf_obj.get("key_levels", [])
        assert sum(1 for lv in kls if lv["type"] == "consolidation_zone") <= 2
        assert sum(1 for lv in kls if lv["type"] == "trendline") <= 2
        assert sum(1 for lv in kls if lv["type"] == "horizontal_sr") <= 5
        assert len(tf_obj.get("patterns", [])) <= 1


def test_trendline_rejects_body_penetration() -> None:
    """Trendline detector must reject lines whose interior candle bodies penetrate the line."""
    n = 40
    # Rising support line through i=8 (10.0) and i=20 (10.6), slope = 0.05
    closes = np.array([10.0 + 0.05 * i + 0.25 for i in range(n)])
    opens = closes - 0.02
    highs = closes + 0.05
    lows = closes - 0.05

    # Plant touch lows at i=8 and i=20
    for idx in (8, 20):
        lows[idx] = 10.0 + 0.05 * idx
        opens[idx] = lows[idx] + 0.02
        closes[idx] = lows[idx] + 0.04
        highs[idx] = closes[idx] + 0.03

    # Plant a massive interior body penetration at i=28 (well below y=11.40)
    opens[28] = 10.20
    closes[28] = 10.10
    lows[28] = 10.05
    highs[28] = 10.25

    df = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0))
    atr = compute_atr(df)
    sh, sl = find_minor_swings(df, "1d", order=3, atr=atr)
    tlines = detect_trendlines(df, atr, sh, sl, timeframe="1d")
    for t in tlines:
        if t["direction"] == "up" and t["points"]:
            p0_price = t["points"][0]["price"]
            p1_price = t["points"][-1]["price"]
            # No rising line anchored around 10.4 at i=8 should survive penetration at i=28 (~10.1)
            assert not (abs(p0_price - 10.4) < 0.2 and p1_price > 10.8), f"Penetrated trendline survived: {t}"


def test_full_history_export_518880_json() -> None:
    """Verify exported web/data/symbols/518880.json contains full 2020+ history and new schema fields."""
    import json

    sym_path = ROOT_DIR / "web" / "data" / "symbols" / "518880.json"
    if not sym_path.exists():
        pytest.skip("web/data/symbols/518880.json not yet generated")

    with sym_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    assert data["symbol"] == "518880"
    assert isinstance(data.get("confluence_clusters"), list)

    d1 = data["timeframes"]["1d"]
    assert len(d1["bars"]) > 1000, f"Expected full 2020+ 1d history, got {len(d1['bars'])} bars"
    assert d1["bars"][0]["time"] <= "2020-01-10"
    assert d1.get("calc_window_start_time") is not None
    assert isinstance(d1.get("calc_window_start_ts"), int)

    zz = d1.get("zigzag", [])
    assert len(zz) >= 4
    for a, b in zip(zz, zz[1:]):
        assert a["type"] != b["type"]
        assert a["ts"] < b["ts"]

    w1 = data["timeframes"]["1w"]
    assert len(w1["bars"]) > 250, f"Expected full 2020+ 1w history, got {len(w1['bars'])} bars"
    assert w1["bars"][0]["time"] <= "2020-01-10"


def test_ma_full_history_computation_before_truncation() -> None:
    """MA250 must be computed on full_df BEFORE tail(lookback_bars) truncation."""
    import copy

    n = 320
    # Gentle oscillation around 10.0 so all MAs are within proximity of latest close
    closes = 10.0 + 0.03 * np.sin(np.linspace(0, 12 * np.pi, n))
    opens = closes - 0.01
    highs = closes + 0.03
    lows = closes - 0.03
    vols = np.full(n, 1_000_000.0)

    df_1d = _make_ohlcv_df(opens, highs, lows, closes, vols, timeframe="1d")
    df_1w = _make_ohlcv_df(opens[:60], highs[:60], lows[:60], closes[:60], vols[:60], timeframe="1w")
    df_1h = _make_ohlcv_df(opens[:60], highs[:60], lows[:60], closes[:60], vols[:60], timeframe="1h")
    data_by_tf = {"1w": df_1w, "1d": df_1d, "1h": df_1h}

    expected_ma250 = round(float(df_1d["close"].rolling(250).mean().iloc[-1]), 4)

    # 1) Default lookback_bars=250 with 320 bars: MA250 must match full_df SMA(250)
    settings_default = load_settings()
    res_default = analyze_symbol(
        {"symbol": "TESTMA", "name": "TESTMA", "exchange": "sh", "category": "测试"},
        data_by_tf,
        settings_default,
    )
    ma250_default = [lv for lv in res_default["timeframes"]["1d"]["key_levels"] if lv["type"] == "ma_250"]
    assert len(ma250_default) == 1
    assert ma250_default[0]["price_ref"] == pytest.approx(expected_ma250, abs=1e-4)

    # 2) Truncated lookback_bars=200 (< 250) with 320 bars: MA250 would be NaN if computed after tail(),
    #    so its presence with exact full_df value proves computation happened before truncation.
    settings_short_win = copy.deepcopy(settings_default)
    settings_short_win["analysis"]["lookback_bars"] = 200
    res_short_win = analyze_symbol(
        {"symbol": "TESTMA", "name": "TESTMA", "exchange": "sh", "category": "测试"},
        data_by_tf,
        settings_short_win,
    )
    ma250_short_win = [lv for lv in res_short_win["timeframes"]["1d"]["key_levels"] if lv["type"] == "ma_250"]
    assert len(ma250_short_win) == 1
    assert ma250_short_win[0]["price_ref"] == pytest.approx(expected_ma250, abs=1e-4)
    assert len(res_short_win["timeframes"]["1d"]["bars"]) == 200

    # 3) When full_df itself has < 250 bars (e.g., 120 bars), MA250 must be skipped cleanly
    df_1d_short = _make_ohlcv_df(opens[-120:], highs[-120:], lows[-120:], closes[-120:], vols[-120:], timeframe="1d")
    res_under_250 = analyze_symbol(
        {"symbol": "TESTMA", "name": "TESTMA", "exchange": "sh", "category": "测试"},
        {"1w": df_1w, "1d": df_1d_short, "1h": df_1h},
        settings_default,
    )
    assert not any(lv["type"] == "ma_250" for lv in res_under_250["timeframes"]["1d"]["key_levels"])


def test_ma_near_scoring_and_far_exclusion() -> None:
    """Near MAs (<= prox) emit with interaction for display (0 score); far MAs (> prox) never appear."""
    import copy

    n = 320
    # 1d: first 220 bars at 5.0, last 100 bars at 10.0 -> MA250 = (150*5 + 100*10)/250 = 7.0 (far > prox)
    # while MA5/10/20/60/100 are all 10.0 (near <= prox).
    closes_1d = np.concatenate([np.full(220, 5.0), np.full(100, 10.0)])
    opens_1d = closes_1d - 0.01
    highs_1d = closes_1d + 0.02
    lows_1d = closes_1d - 0.02
    vols_1d = np.full(n, 1_000_000.0)
    df_1d = _make_ohlcv_df(opens_1d, highs_1d, lows_1d, closes_1d, vols_1d, timeframe="1d")

    # 1w and 1h: flat around 10.0 so all available MAs are near latest close
    closes_flat = np.full(n, 10.0)
    df_1w = _make_ohlcv_df(closes_flat - 0.01, closes_flat + 0.02, closes_flat - 0.02, closes_flat, vols_1d, timeframe="1w")
    df_1h = _make_ohlcv_df(closes_flat - 0.01, closes_flat + 0.02, closes_flat - 0.02, closes_flat, vols_1d, timeframe="1h")
    data_by_tf = {"1w": df_1w, "1d": df_1d, "1h": df_1h}

    settings_ma = load_settings()
    settings_no_ma = copy.deepcopy(settings_ma)
    settings_no_ma["analysis"]["ma_key_periods"] = []

    res_ma = analyze_symbol({"symbol": "TESTMA2", "name": "TESTMA2", "exchange": "sh", "category": "测试"}, data_by_tf, settings_ma)
    res_no_ma = analyze_symbol({"symbol": "TESTMA2", "name": "TESTMA2", "exchange": "sh", "category": "测试"}, data_by_tf, settings_no_ma)

    # Far MA250 on 1d must NEVER appear in key_levels (not even with is_near_latest=False) or near_levels
    d1_levels = res_ma["timeframes"]["1d"]["key_levels"]
    assert not any(lv["type"] == "ma_250" for lv in d1_levels)
    assert not any(lv["timeframe"] == "1d" and lv["type"] == "ma_250" for lv in res_ma["near_levels"])

    # Near MAs on 1d must still be present with valid interaction and is_near_latest=True for display,
    # but marked counted_in_score=False and excluded from near_levels
    d1_ma_types = {lv["type"]: lv for lv in d1_levels if lv.get("category") == "ma_level"}
    assert {"ma_5", "ma_10", "ma_20", "ma_60", "ma_100"} <= set(d1_ma_types.keys())
    valid_interactions = {"approaching", "breakout", "breakout_retest", "fakeout"}
    for lv in d1_ma_types.values():
        assert lv["is_near_latest"] is True
        assert lv["interaction"] in valid_interactions
        assert lv["kind"] == "ma_curve"
        assert lv["counted_in_score"] is False
    assert not any(lv.get("type", "").startswith("ma_") for lv in res_ma["near_levels"])

    # Verify MAs contribute strictly 0 points to scores[tf] and total_score
    for tf in ("1w", "1d", "1h"):
        ma_cnt = sum(1 for lv in res_ma["timeframes"][tf]["key_levels"] if lv.get("category") == "ma_level")
        assert ma_cnt >= 5
        assert res_ma["scores"][tf] == res_no_ma["scores"][tf]

    s = res_ma["scores"]
    assert res_ma["total_score"] == 3 * s["1w"] + 2 * s["1d"] + 1 * s["1h"]
    assert res_ma["total_score"] == res_no_ma["total_score"]


def test_fib_ma_climax_excluded_from_score() -> None:
    """Near fib_*, ma_*, and climax_day must remain in key_levels for display but add 0 to scores[tf] and total."""
    import copy

    # Build 1d series: 100 bars flat at 10.0, up leg 10.0 -> 14.0 (20 bars, major leg >= 12 bars),
    # pullback 14.0 -> 12.0 (4 bars) + 5 flat bars at 12.0 (9 bars total < 12 so seg1 remains the chosen major leg),
    # so MA5 == 12.0, fib_500 == 12.0, and climax_day == 12.0.
    seg0 = np.full(100, 10.0)
    seg1 = np.linspace(10.0, 14.0, 21)[1:]
    seg2 = np.linspace(14.0, 12.0, 5)[1:]
    seg3 = np.full(5, 12.0)
    closes_1d = np.concatenate([seg0, seg1, seg2, seg3])
    opens_1d = closes_1d - 0.02
    highs_1d = closes_1d + 0.06
    lows_1d = closes_1d - 0.06
    vols_1d = np.full(len(closes_1d), 1_000_000.0)
    vols_1d[-1] = 4_000_000.0  # Climax day right at latest close (12.0)

    df_1d = _make_ohlcv_df(opens_1d, highs_1d, lows_1d, closes_1d, vols_1d, timeframe="1d")
    closes_flat = np.full(120, 12.0)
    df_1w = _make_ohlcv_df(closes_flat - 0.02, closes_flat + 0.06, closes_flat - 0.06, closes_flat, np.full(120, 1e6), timeframe="1w")
    df_1h = _make_ohlcv_df(closes_flat - 0.02, closes_flat + 0.06, closes_flat - 0.06, closes_flat, np.full(120, 1e6), timeframe="1h")
    data_by_tf = {"1w": df_1w, "1d": df_1d, "1h": df_1h}

    settings_full = load_settings()
    settings_stripped = copy.deepcopy(settings_full)
    settings_stripped["analysis"]["ma_key_periods"] = []
    settings_stripped["analysis"]["fibonacci_ratios"] = []
    settings_stripped["analysis"]["volume_spike_mult"] = 999.0

    res_full = analyze_symbol({"symbol": "TESTEXCL", "name": "TESTEXCL", "exchange": "sh", "category": "测试"}, data_by_tf, settings_full)
    res_stripped = analyze_symbol({"symbol": "TESTEXCL", "name": "TESTEXCL", "exchange": "sh", "category": "测试"}, data_by_tf, settings_stripped)

    d1_levels = res_full["timeframes"]["1d"]["key_levels"]
    near_fibs = [lv for lv in d1_levels if str(lv.get("type", "")).startswith("fib_") and lv.get("is_near_latest")]
    near_mas = [lv for lv in d1_levels if (lv.get("category") == "ma_level" or str(lv.get("type", "")).startswith("ma_")) and lv.get("is_near_latest")]
    near_climax = [lv for lv in d1_levels if lv.get("type") == "climax_day" and lv.get("is_near_latest")]

    assert len(near_fibs) >= 1, "Expected at least one near fib_* level in 1d key_levels"
    assert len(near_mas) >= 1, "Expected at least one near ma_* level in 1d key_levels"
    assert len(near_climax) >= 1, "Expected at least one near climax_day level in 1d key_levels"

    for lv in near_fibs + near_mas + near_climax:
        assert lv["counted_in_score"] is False

    # None of fib_*, ma_*, climax_day may appear in near_levels
    for nl in res_full["near_levels"]:
        t = str(nl.get("type", ""))
        assert not t.startswith("fib_")
        assert not t.startswith("ma_")
        assert t != "climax_day"

    # Scores per timeframe and total must be identical with or without fib/ma/climax
    for tf in ("1w", "1d", "1h"):
        assert res_full["scores"][tf] == res_stripped["scores"][tf]
        scored_cnt = sum(1 for lv in res_full["timeframes"][tf]["key_levels"] if lv.get("counted_in_score"))
        assert res_full["scores"][tf] == scored_cnt
    assert res_full["scores"]["total"] == res_stripped["scores"]["total"]


@pytest.mark.parametrize("symbol", ["588000", "518880"])
def test_horizontal_sr_records_exact_touch_points(symbol: str) -> None:
    """Verify horizontal_sr records exact touch points, multi_touch_sr >=2 points, and 1w exact_1d_time + tight band."""
    settings = load_settings()
    data_by_tf = {tf: load_ohlcv(symbol, tf, cache_dir=CACHE_DIR) for tf in ("1w", "1d", "1h")}
    for tf, df in data_by_tf.items():
        assert df is not None and not df.empty, f"Missing {symbol} [{tf}]"

    res = analyze_symbol({"symbol": symbol, "name": symbol, "exchange": "sh", "category": "测试"}, data_by_tf, settings)

    df_1d = data_by_tf["1d"].copy()
    d1_dates = pd.to_datetime(df_1d["timestamp"]).dt.tz_localize(None).dt.normalize()

    for tf in ("1w", "1d", "1h"):
        tf_obj = res["timeframes"][tf]
        bars_by_time = {str(b["time"]): b for b in tf_obj["bars"]}
        hsr_levels = [lv for lv in tf_obj["key_levels"] if lv.get("type") == "horizontal_sr"]
        assert len(hsr_levels) >= 1, f"{symbol} [{tf}]: expected >=1 horizontal_sr"

        # Compute mean ATR on the same lookback window used by analyze_timeframe
        lookback = int(settings["analysis"].get("lookback_bars", 250))
        df_win = data_by_tf[tf].sort_values("timestamp").tail(lookback).reset_index(drop=True)
        mean_atr = max(float(compute_atr(df_win).mean()), 1e-6)
        max_band_width = 0.60 * mean_atr + 1e-3

        for lv in hsr_levels:
            pts = lv.get("points")
            assert isinstance(pts, list) and len(pts) >= 1, f"{symbol} [{tf}]: empty points on {lv}"
            assert lv["touches"] == len(pts)
            if lv.get("subtype") == "multi_touch_sr":
                assert len(pts) >= 2, f"{symbol} [{tf}]: multi_touch_sr has <2 points: {lv}"

            # Tight band check
            assert 0.0 <= float(lv["price_high"]) - float(lv["price_low"]) <= max_band_width

            for pt in pts:
                bar = bars_by_time.get(str(pt["time"]))
                assert bar is not None, f"{symbol} [{tf}]: touch point time {pt['time']} not in bars"
                expected_ohlc = bar["high"] if pt.get("touch_kind") == "high" else bar["low"]
                assert float(pt["price"]) == pytest.approx(float(expected_ohlc), abs=1e-4)

                if tf == "1w":
                    assert isinstance(pt.get("exact_1d_time"), str) and pt["exact_1d_time"]
                    assert isinstance(pt.get("exact_1d_ts"), int)
                    w_dt = pd.Timestamp(pt["time"]).tz_localize(None).normalize()
                    ex_dt = pd.Timestamp(pt["exact_1d_time"]).tz_localize(None).normalize()
                    w_start = w_dt - pd.Timedelta(days=6)
                    assert w_start <= ex_dt <= w_dt
                    assert not df_1d.loc[d1_dates == ex_dt].empty


def test_structure_simplification_caps_synthetic() -> None:
    """Verify synthetic dense structure still obeys consolidation<=2, trendline<=2, hsr<=5, patterns<=1."""
    n = 250
    t = np.arange(n, dtype=np.float64)
    # Multi-frequency wave creating many swing highs/lows, ranges, and candidate patterns
    closes = 10.0 + 0.8 * np.sin(2 * np.pi * t / 40.0) + 0.25 * np.sin(2 * np.pi * t / 11.0)
    opens = closes - 0.04
    highs = closes + 0.08
    lows = closes - 0.08
    vols = np.full(n, 1_000_000.0)

    df = _make_ohlcv_df(opens, highs, lows, closes, vols, timeframe="1d")
    settings = load_settings()
    res = analyze_symbol(
        {"symbol": "TESTCAP", "name": "TESTCAP", "exchange": "sh", "category": "测试"},
        {"1w": df, "1d": df, "1h": df},
        settings,
    )
    for tf_obj in res["timeframes"].values():
        kls = tf_obj["key_levels"]
        assert sum(1 for lv in kls if lv["type"] == "consolidation_zone") <= 2
        assert sum(1 for lv in kls if lv["type"] == "trendline") <= 2
        assert sum(1 for lv in kls if lv["type"] == "horizontal_sr") <= 5
        assert len(tf_obj["patterns"]) <= 1


@pytest.mark.parametrize("symbol", ["588000", "518880", "159915", "513030", "512400"])
def test_unified_weekly_vp_144_bins_consistency(symbol: str) -> None:
    """Verify 3-timeframe volume_profile has 144 bins, identical poc_price, and exactly 1 is_poc==True bin."""
    settings = load_settings()
    data_by_tf = {tf: load_ohlcv(symbol, tf, cache_dir=CACHE_DIR) for tf in ("1w", "1d", "1h")}
    for tf, df in data_by_tf.items():
        assert df is not None and not df.empty, f"Missing {symbol} [{tf}]"

    res = analyze_symbol({"symbol": symbol, "name": symbol, "exchange": "sh", "category": "测试"}, data_by_tf, settings)

    poc_prices: list[float] = []
    for tf in ("1w", "1d", "1h"):
        vp = res["timeframes"][tf].get("volume_profile")
        assert isinstance(vp, dict), f"{symbol} [{tf}]: missing volume_profile"
        bins = vp.get("bins", [])
        assert len(bins) == 144, f"{symbol} [{tf}]: expected 144 VP bins, got {len(bins)}"
        poc_bins = [b for b in bins if b.get("is_poc") is True]
        assert len(poc_bins) == 1, f"{symbol} [{tf}]: expected exactly 1 is_poc==True bin, got {len(poc_bins)}"
        assert vp.get("poc_price") is not None, f"{symbol} [{tf}]: poc_price must not be None"
        poc_prices.append(float(vp["poc_price"]))

    assert poc_prices[0] == poc_prices[1] == poc_prices[2], (
        f"{symbol}: poc_price mismatch across 1w/1d/1h: {poc_prices}"
    )


@pytest.mark.parametrize("symbol", ["588000", "518880", "159915", "513030", "512400"])
def test_weekly_zigzag_aligns_to_exact_1d_bar(symbol: str) -> None:
    """Verify every 1w zigzag pivot has exact_1d_time/ts inside [W-6d, W] matching weekly 1d high/low."""
    settings = load_settings()
    data_by_tf = {tf: load_ohlcv(symbol, tf, cache_dir=CACHE_DIR) for tf in ("1w", "1d", "1h")}
    for tf, df in data_by_tf.items():
        assert df is not None and not df.empty, f"Missing {symbol} [{tf}]"

    res = analyze_symbol({"symbol": symbol, "name": symbol, "exchange": "sh", "category": "测试"}, data_by_tf, settings)
    zz_1w = res["timeframes"]["1w"].get("zigzag", [])
    assert len(zz_1w) >= 2, f"{symbol}: expected >=2 1w zigzag pivots"

    df_1d = data_by_tf["1d"].copy()
    d1_dates = pd.to_datetime(df_1d["timestamp"]).dt.tz_localize(None).dt.normalize()

    for pt in zz_1w:
        assert isinstance(pt.get("exact_1d_time"), str) and pt["exact_1d_time"], (
            f"{symbol}: missing exact_1d_time on 1w zigzag pivot {pt}"
        )
        assert isinstance(pt.get("exact_1d_ts"), int), (
            f"{symbol}: missing exact_1d_ts on 1w zigzag pivot {pt}"
        )

        w_dt = pd.Timestamp(pt["time"]).tz_localize(None).normalize()
        ex_dt = pd.Timestamp(pt["exact_1d_time"]).tz_localize(None).normalize()
        w_start = w_dt - pd.Timedelta(days=6)
        assert w_start <= ex_dt <= w_dt, (
            f"{symbol}: exact_1d_time {pt['exact_1d_time']} outside [{w_start.date()}, {w_dt.date()}]"
        )

        week_mask = (d1_dates >= w_start) & (d1_dates <= w_dt)
        week_1d = df_1d.loc[week_mask]
        assert not week_1d.empty, f"{symbol}: no 1d bars in [{w_start.date()}, {w_dt.date()}]"

        day_1d = df_1d.loc[d1_dates == ex_dt]
        assert not day_1d.empty, f"{symbol}: exact_1d_time {pt['exact_1d_time']} not found in 1d bars"

        if pt["type"] == "high":
            expected_price = round(float(week_1d["high"].max()), 4)
            day_ext = round(float(day_1d["high"].max()), 4)
        else:
            expected_price = round(float(week_1d["low"].min()), 4)
            day_ext = round(float(day_1d["low"].min()), 4)

        assert day_ext == pytest.approx(expected_price, abs=1e-4), (
            f"{symbol}: 1d bar {pt['exact_1d_time']} {pt['type']}={day_ext} != week extreme {expected_price}"
        )
        assert float(pt["price"]) == pytest.approx(expected_price, abs=1e-4), (
            f"{symbol}: pivot price {pt['price']} != week 1d extreme {expected_price}"
        )


def test_588000_20260710_timely_m_top() -> None:
    """588000 truncated to <= 2026-07-10 must emit timely M-top; appending close=1.73 must cancel it."""
    df = load_ohlcv("588000", "1d", cache_dir=CACHE_DIR)
    assert df is not None and not df.empty
    df_trunc = df[pd.to_datetime(df["timestamp"]).dt.tz_localize(None) <= pd.Timestamp("2026-07-10")].reset_index(drop=True)
    assert not df_trunc.empty

    settings = load_settings()
    res = analyze_timeframe(df_trunc, "1d", settings)
    patterns = res["patterns"]
    assert len(patterns) == 1
    pat = patterns[0]
    assert pat["label"] == "M顶"
    assert len(pat["points"]) == 4
    assert pat["neckline_price"] == pytest.approx(1.411, abs=1e-3)

    pat_levels = [lv for lv in res["key_levels"] if str(lv.get("type", "")).startswith("pattern_")]
    labels = {lv["label"] for lv in pat_levels}
    assert {"M顶顶线", "M顶颈线", "M顶1倍目标"} <= labels
    assert all("顶底" not in lv["label"] for lv in pat_levels)

    # Append 1 bullish breakout bar with close=1.73 -> M-top must be automatically invalidated
    last_row = df_trunc.iloc[-1].copy()
    last_row["timestamp"] = pd.Timestamp("2026-07-13")
    last_row["open"] = 1.66
    last_row["high"] = 1.74
    last_row["low"] = 1.65
    last_row["close"] = 1.73
    df_breakout = pd.concat([df_trunc, pd.DataFrame([last_row])], ignore_index=True)

    res_after = analyze_timeframe(df_breakout, "1d", settings)
    assert res_after["patterns"] == []
    assert not any(str(lv.get("type", "")).startswith("pattern_") for lv in res_after["key_levels"])


def test_proximity_volatility_normalized() -> None:
    """Proximity must scale with ATR/realized volatility without a fixed pct floor favoring low-vol ETFs."""
    settings = load_settings()
    n = 300
    # Both ETFs end at 10.0 with MA250 ~= 10.0912 (0.91% above close, < old 1.5% fixed floor)
    base = np.concatenate([np.full(190, 10.12), np.full(110, 10.0)])

    # Low-vol ETF: tiny +-0.005 daily noise -> prox ~ 0.015 < 0.0912 -> MA250 must NOT be near
    noise_low = 0.005 * np.sin(np.arange(n))
    c_low = base + noise_low
    c_low[-1] = 10.0
    df_low = _make_ohlcv_df(c_low - 0.004, c_low + 0.006, c_low - 0.006, c_low, np.full(n, 1e6), timeframe="1d")

    # High-vol ETF: large +-0.25 daily swings -> prox ~ 0.55 > 0.0912 -> MA250 MUST be near
    noise_high = 0.25 * np.sin(np.arange(n) * 1.3)
    c_high = base + noise_high
    c_high[-1] = 10.0
    df_high = _make_ohlcv_df(c_high - 0.15, c_high + 0.25, c_high - 0.25, c_high, np.full(n, 1e6), timeframe="1d")

    df_flat = _make_ohlcv_df(np.full(60, 9.99), np.full(60, 10.01), np.full(60, 9.99), np.full(60, 10.0), np.full(60, 1e6), timeframe="1w")
    df_flat_1h = _make_ohlcv_df(np.full(60, 9.99), np.full(60, 10.01), np.full(60, 9.99), np.full(60, 10.0), np.full(60, 1e6), timeframe="1h")

    res_low = analyze_symbol({"symbol": "LOWV", "name": "LOWV", "exchange": "sh", "category": "测试"}, {"1w": df_flat, "1d": df_low, "1h": df_flat_1h}, settings)
    res_high = analyze_symbol({"symbol": "HIGHV", "name": "HIGHV", "exchange": "sh", "category": "测试"}, {"1w": df_flat, "1d": df_high, "1h": df_flat_1h}, settings)

    assert not any(lv["type"] == "ma_250" for lv in res_low["timeframes"]["1d"]["key_levels"])
    high_ma250 = [lv for lv in res_high["timeframes"]["1d"]["key_levels"] if lv["type"] == "ma_250"]
    assert len(high_ma250) == 1 and high_ma250[0]["is_near_latest"] is True


def test_zigzag_exact_candle_ohlc_match() -> None:
    """Every ZigZag pivot must strictly match its candle's exact high (for high) or low (for low)."""
    settings = load_settings()
    for sym in ("588000", "518880"):
        for tf in ("1w", "1d", "1h"):
            df = load_ohlcv(sym, tf, cache_dir=CACHE_DIR)
            assert df is not None and not df.empty
            df_win = df.sort_values("timestamp").tail(250).reset_index(drop=True)
            atr = compute_atr(df_win)
            pivots = find_zigzag_pivots(df_win, tf, atr=atr, atr_mult=1.6, min_bars=3)
            assert len(pivots) >= 2
            for p in pivots:
                col = "high" if p.kind == "high" else "low"
                assert p.price == pytest.approx(float(df_win.iloc[p.index][col]), abs=1e-8)

            res = analyze_timeframe(df, tf, settings)
            bars_by_time = {b["time"]: b for b in res["bars"]}
            for pt in res["zigzag"]:
                bar = bars_by_time[pt["time"]]
                expected = bar["high"] if pt["type"] == "high" else bar["low"]
                assert pt["price"] == pytest.approx(expected, abs=1e-4)


def test_horizontal_sr_hold_fakeout_and_rejects_sliced() -> None:
    """detect_horizontal_sr must keep multi-touch hold/fakeout bands and reject >=2 body-cross / >1 side-flip bands."""
    # 1. Hold + fakeout resistance band at 10.0, with prior trend leg 8.0 -> 10.0 and a distinct recent low at 8.6
    n = 120
    closes = np.linspace(9.1, 9.4, n)
    for i in range(25):
        closes[i] = 8.0 + (2.0 * i / 24.0)  # up leg 8.0 -> 10.0
    # Create 3 clean touches around 10.0 at i=40 (hold), i=65 (fakeout wick), i=90 (hold)
    for center in (40, 65, 90):
        for k in range(-6, 7):
            idx = center + k
            frac = 1.0 - abs(k) / 6.0
            closes[idx] = 9.35 + 0.60 * frac
        closes[center] = 9.94
    # Single distinct V-bottom at i=105 (recent 60 bars) -> recent_prior_low (not multi-touch)
    for k in range(-4, 5):
        closes[105 + k] = 8.60 + 0.20 * abs(k)

    opens = closes - 0.02
    highs = closes + 0.04
    lows = closes - 0.04
    # Set exact touch highs & non-piercing closes at the 3 swing tops
    highs[40] = 10.00
    highs[65] = 10.06  # fakeout wick above 10.0, close=9.94 holds below
    highs[90] = 9.99

    df_hold = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0), timeframe="1d")
    atr_hold = compute_atr(df_hold)
    sh_h, sl_h = find_minor_swings(df_hold, "1d", order=3, atr=atr_hold)
    piv_h = find_zigzag_pivots(df_hold, "1d", atr=atr_hold, atr_mult=1.5, min_bars=3)
    _, fib_leg_h = detect_fib_and_leg_poc(df_hold, atr_hold, piv_h, timeframe="1d")
    hsr_hold = detect_horizontal_sr(df_hold, atr_hold, sh_h, sl_h, piv_h, timeframe="1d", fib_leg=fib_leg_h)

    multi_10 = [lv for lv in hsr_hold if lv["subtype"] == "multi_touch_sr" and abs(lv["price_ref"] - 10.0) <= 0.25]
    assert len(multi_10) >= 1, f"Expected multi_touch_sr near 10.0, got {hsr_hold}"
    assert len(multi_10[0]["points"]) >= 2
    for pt in multi_10[0]["points"]:
        assert {"time", "ts", "price", "touch_kind"} <= set(pt.keys())
    subtypes = {lv["subtype"] for lv in hsr_hold}
    assert any(s.startswith("prior_trend_") or s.startswith("recent_prior_") for s in subtypes), (
        f"Expected prior_trend_* or recent_prior_* in {subtypes}"
    )

    # 2. Sliced band at 10.0: 2 swing highs at 10.0 (i=20, i=50) but candle bodies slice through >=2 times
    n2 = 100
    c2 = np.full(n2, 9.4)
    for center in (20, 50):
        for k in range(-5, 6):
            c2[center + k] = 9.4 + 0.56 * (1.0 - abs(k) / 5.0)
    o2 = c2 - 0.02
    h2 = c2 + 0.04
    l2 = c2 - 0.04
    h2[20] = 10.0
    h2[50] = 10.0

    # Plant 2 full-body slices across [band_low - 0.15*atr, band_high + 0.15*atr] and >1 side flip
    # Slice 1 (bullish) at i=32: 9.2 -> 10.8, stay above at i=33..35, then Slice 2 (bearish) at i=36: 10.8 -> 9.2
    o2[32], c2[32], l2[32], h2[32] = 9.20, 10.80, 9.15, 10.85
    o2[33:36], c2[33:36], l2[33:36], h2[33:36] = 10.70, 10.75, 10.65, 10.80
    o2[36], c2[36], l2[36], h2[36] = 10.80, 9.20, 9.15, 10.85
    # Slice 3 (bullish) at i=70: 9.2 -> 10.8
    o2[70], c2[70], l2[70], h2[70] = 9.20, 10.80, 9.15, 10.85

    df_sliced = _make_ohlcv_df(o2, h2, l2, c2, np.full(n2, 1_000_000.0), timeframe="1d")
    atr_s = compute_atr(df_sliced)
    sh_s, sl_s = find_minor_swings(df_sliced, "1d", order=3, atr=atr_s)
    piv_s = find_zigzag_pivots(df_sliced, "1d", atr=atr_s, atr_mult=1.5, min_bars=3)
    hsr_sliced = detect_horizontal_sr(df_sliced, atr_s, sh_s, sl_s, piv_s, timeframe="1d")

    sliced_multi = [lv for lv in hsr_sliced if lv["subtype"] == "multi_touch_sr" and abs(lv["price_ref"] - 10.0) <= 0.25]
    assert sliced_multi == [], f"Sliced horizontal band near 10.0 should have been rejected, got {sliced_multi}"



