"""Gate 2: Price Action mathematical invariants, synthetic ground-truth, and real-ETF checks."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.data.cleaner import load_ohlcv, resample_monthly, validate_ohlcv
from src.price_action.factors import compute_raw_factors, score_board_factors
from src.price_action.lines_patterns import (
    detect_classic_patterns,
    detect_fib_and_leg_poc,
    detect_horizontal_sr,
    detect_rounding_top_bottom,
    detect_trendlines,
    detect_triangles_wedges_channels,
)
from src.price_action.scorer import (
    _classify_interaction,
    _score_key_level,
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
    assert z["price_low"] == pytest.approx(10.0, abs=0.15)
    assert z["price_high"] == pytest.approx(10.36, abs=0.15)
    assert z["price_high"] - z["price_low"] <= 2.0 * float(atr.mean()) + 0.05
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
    """M-top (double top) must emit top_bottom, neckline, 1x measured move, and pattern_origin."""
    # Construct clean M-top with >= 1x prior uptrend leg:
    # 8.0 -> 12.0 (p1 at 10) -> 10.5 (p2 at 20) -> 12.0 (p3 at 30) -> 10.2 (end at 40)
    seg1 = np.linspace(8.0, 12.0, 11)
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
    # Bar-0 start at 8.0 is neither a zigzag pivot nor within target_1x (~8.91) tolerance,
    # so the 1x proximity rule must NOT falsely emit a far-end pattern_origin.
    assert "origin_price" not in p
    assert {lv["type"] for lv in levels} >= {
        "pattern_top_bottom",
        "pattern_neckline",
        "pattern_measured_move",
    }
    assert not any(lv["type"] == "pattern_origin" for lv in levels)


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

    # 5. Interaction multipliers: only fakeout=1.50, all others=1.00
    from src.price_action.scorer import INTERACTION_MULT
    assert INTERACTION_MULT == {
        "fakeout": 1.50,
        "breakout_retest": 1.00,
        "breakout": 1.00,
        "approaching": 1.00,
        "none": 1.00,
    }


@pytest.mark.parametrize("symbol", ["588000", "518880", "159915", "513030", "512400"])
def test_real_etf_three_timeframe_analysis_and_weights(symbol: str) -> None:
    """Run full 3-timeframe analysis on 5 real cached ETFs and verify 6-tier scoring/schema invariants."""
    settings = load_settings()
    data_by_tf = {tf: load_ohlcv(symbol, tf, cache_dir=CACHE_DIR) for tf in ("1w", "1d", "1h")}
    for tf, df in data_by_tf.items():
        assert df is not None and not df.empty, f"Missing {symbol} [{tf}]"

    res = analyze_symbol({"symbol": symbol, "name": symbol, "exchange": "sh", "category": "测试"}, data_by_tf, settings)

    s = res["scores"]
    assert set(s.keys()) == {"1M", "1w", "1d", "1h", "total"}
    for tf_k, val in s.items():
        assert isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0.0, f"Invalid score {tf_k}={val!r}"
    expected_total = round(float(s["1w"]) + float(s["1d"]), 2)
    assert s["total"] == pytest.approx(expected_total, abs=1e-6)
    assert res["total_score"] == pytest.approx(expected_total, abs=1e-6)

    counted_levels = sum(
        1
        for tf_obj in res["timeframes"].values()
        for lv in tf_obj.get("key_levels", [])
        if lv.get("counted_in_score")
    )
    assert res["near_levels_count"] == len(res["near_levels"]) == counted_levels

    trig = res["triggered_structures"]
    assert all(a["score"] >= b["score"] for a, b in zip(trig, trig[1:]))
    for item in trig:
        assert item["id"] and item["timeframe"] and item["label"] and item["reason"]
        assert item["score"] > 0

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

    # Verify zigzag strict alternation & monotonic timestamps across all 3 loaded timeframes
    for tf_name in ("1w", "1d", "1h"):
        tf_obj = res["timeframes"][tf_name]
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
        assert sum(1 for lv in kls if lv["type"] == "consolidation_zone") <= 10
        assert sum(1 for lv in kls if lv["type"] == "trendline") <= 2
        assert sum(1 for lv in kls if lv["type"] == "horizontal_sr") <= 5
        pats = tf_obj.get("patterns", [])
        assert len(pats) <= 2
        assert sum(1 for p in pats if p.get("status") == "ongoing") <= 1
        assert sum(1 for p in pats if p.get("status") == "previous") <= 1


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
    """Verify exported web/data/symbols/518880.json + history_1d/518880.json preserve full 2020+ history."""
    import json

    sym_path = ROOT_DIR / "web" / "data" / "symbols" / "518880.json"
    assert sym_path.exists(), f"Missing {sym_path}"

    with sym_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    assert data["symbol"] == "518880"
    assert data.get("format") == "compact_v1"
    assert "confluence_clusters" not in data
    assert isinstance(data.get("near_levels"), list)

    shared_vp = data.get("shared_vp")
    assert isinstance(shared_vp, dict)
    assert shared_vp.get("bins_format") == "tuple3"
    assert len(shared_vp.get("bins", [])) > 0
    for low, high, pct in shared_vp["bins"]:
        assert np.isfinite(low) and np.isfinite(high) and np.isfinite(pct)
        assert low <= high
        assert 0.0 <= pct <= 1.0

    d1 = data["timeframes"]["1d"]
    assert "swings" not in d1
    assert len(d1["bars"]) == 400, f"Expected 400 recent 1d bars, got {len(d1['bars'])}"
    assert isinstance(d1["bars"][0], list) and len(d1["bars"][0]) == 6
    assert d1.get("has_older_1d") is True
    assert d1.get("total_1d_bars", 0) > 400
    assert d1.get("calc_window_start_time") is not None
    assert isinstance(d1.get("calc_window_start_ts"), int)

    hist_path = ROOT_DIR / "web" / "data" / "history_1d" / "518880.json"
    assert hist_path.exists(), f"Missing {hist_path}"
    with hist_path.open("r", encoding="utf-8") as f:
        hist_bars = json.load(f)
    assert len(hist_bars) + len(d1["bars"]) == d1["total_1d_bars"]
    assert hist_bars[0][0] <= "2020-01-10"
    assert hist_bars[-1][0] < d1["bars"][0][0]

    zz = d1.get("zigzag", [])
    assert len(zz) >= 4
    for a, b in zip(zz, zz[1:]):
        assert a["type"] != b["type"]
        assert a["ts"] < b["ts"]

    w1 = data["timeframes"]["1w"]
    assert "swings" not in w1
    assert len(w1["bars"]) > 250, f"Expected full 2020+ 1w history, got {len(w1['bars'])} bars"
    assert isinstance(w1["bars"][0], list) and len(w1["bars"][0]) == 6
    assert w1["bars"][0][0] <= "2020-01-10"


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
    """Near MAs (<= prox) emit with interaction and obey <=2 per TF & <=2.0 score cap; far MAs (> prox) never appear."""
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

    # Near MAs on 1d must be present with valid interaction and is_near_latest=True,
    # and obey anti-spam cap: at most 2 counted MAs per TF with total MA score <= 2.0.
    d1_ma_types = {lv["type"]: lv for lv in d1_levels if lv.get("category") == "ma_level"}
    assert {"ma_5", "ma_10", "ma_20", "ma_60", "ma_100"} <= set(d1_ma_types.keys())
    valid_interactions = {"approaching", "breakout", "breakout_retest", "fakeout"}
    for lv in d1_ma_types.values():
        assert lv["is_near_latest"] is True
        assert lv["interaction"] in valid_interactions
        assert lv["kind"] == "ma_curve"

    for tf in ("1w", "1d", "1h"):
        ma_levels = [lv for lv in res_ma["timeframes"][tf]["key_levels"] if lv.get("category") == "ma_level"]
        assert len(ma_levels) >= 5
        counted_mas = [lv for lv in ma_levels if lv.get("counted_in_score")]
        assert 1 <= len(counted_mas) <= 2, f"{tf}: expected 1..2 counted MAs, got {len(counted_mas)}"
        assert sum(float(lv["score"]) for lv in counted_mas) <= 2.0 + 1e-9
        assert res_ma["scores"][tf] > res_no_ma["scores"][tf]

    s = res_ma["scores"]
    assert res_ma["total_score"] == pytest.approx(round(s["1w"] + s["1d"], 2), abs=1e-6)
    assert res_ma["total_score"] > res_no_ma["total_score"]


def test_fib_ma_climax_scoring_and_anti_spam_caps() -> None:
    """Verify climax_day remains display-only while climax_latest, fib_* (<=1/TF), and ma_* (<=2/TF, <=2.0) score."""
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

    # climax_day key_level remains display-only (non-scoring); climax_bars emits climax_latest in triggered_structures
    for lv in near_climax:
        assert lv["counted_in_score"] is False
        assert lv["score"] == 0.0
    assert not any(nl.get("type") == "climax_day" for nl in res_full["near_levels"])
    climax_trig = [t for t in res_full["triggered_structures"] if t["type"] == "climax_latest"]
    assert len(climax_trig) == 1 and climax_trig[0]["score"] >= 3.5

    # Anti-spam caps on 1d: <=1 fib_*, <=2 ma_* with sum <= 2.0
    assert sum(1 for lv in near_fibs if lv.get("counted_in_score")) <= 1
    counted_ma_1d = [lv for lv in near_mas if lv.get("counted_in_score")]
    assert len(counted_ma_1d) <= 2
    assert sum(float(lv["score"]) for lv in counted_ma_1d) <= 2.0 + 1e-9

    # Full scoring strictly exceeds stripped scoring on 1d and total
    assert res_full["scores"]["1d"] > res_stripped["scores"]["1d"]
    assert res_full["scores"]["total"] > res_stripped["scores"]["total"]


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
        assert sum(1 for lv in kls if lv["type"] == "consolidation_zone") <= 10
        assert sum(1 for lv in kls if lv["type"] == "trendline") <= 2
        assert sum(1 for lv in kls if lv["type"] == "horizontal_sr") <= 5
        assert len(tf_obj["patterns"]) <= 2
        assert sum(1 for p in tf_obj["patterns"] if p.get("status") == "ongoing") <= 1
        assert sum(1 for p in tf_obj["patterns"] if p.get("status") == "previous") <= 1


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
    assert 1 <= len(patterns) <= 2
    assert sum(1 for p in patterns if p.get("status") == "ongoing") <= 1
    assert sum(1 for p in patterns if p.get("status") == "previous") <= 1
    m_tops = [p for p in patterns if p["label"] == "M顶"]
    assert len(m_tops) == 1
    pat = m_tops[0]
    assert pat.get("status") == "ongoing"
    assert len(pat["points"]) >= 4
    assert pat["neckline_price"] == pytest.approx(1.411, abs=1e-3)

    pat_levels = [
        lv
        for lv in res["key_levels"]
        if str(lv.get("type", "")).startswith("pattern_") and lv.get("pattern_id") == pat["id"]
    ]
    labels = {lv["label"] for lv in pat_levels}
    assert {"M顶顶线", "M顶颈线", "M顶1倍目标"} <= labels
    assert all("顶底" not in lv["label"] for lv in pat_levels)

    # Append 1 bullish breakout bar with close=1.73 -> ongoing M-top must be automatically invalidated
    last_row = df_trunc.iloc[-1].copy()
    last_row["timestamp"] = pd.Timestamp("2026-07-13")
    last_row["open"] = 1.66
    last_row["high"] = 1.74
    last_row["low"] = 1.65
    last_row["close"] = 1.73
    df_breakout = pd.concat([df_trunc, pd.DataFrame([last_row])], ignore_index=True)

    res_after = analyze_timeframe(df_breakout, "1d", settings)
    assert not any(p.get("label") == "M顶" for p in res_after["patterns"])
    assert not any(
        str(lv.get("type", "")).startswith("pattern_") and lv.get("pattern_label") == "M顶"
        for lv in res_after["key_levels"]
    )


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


def _build_piecewise_df(
    waypoints: list[tuple[int, float]],
    timeframe: str = "1d",
    spread: float = 0.03,
) -> pd.DataFrame:
    """Build smooth OHLCV DataFrame linearly interpolated through (bar_index, price) waypoints."""
    total_bars = waypoints[-1][0] + 1
    closes = np.zeros(total_bars, dtype=np.float64)
    for (i0, p0), (i1, p1) in zip(waypoints, waypoints[1:]):
        closes[i0 : i1 + 1] = np.linspace(p0, p1, i1 - i0 + 1)
    opens = closes - 0.01
    highs = closes + spread
    lows = closes - spread
    vols = np.full(total_bars, 1_000_000.0)
    return _make_ohlcv_df(opens, highs, lows, closes, vols, timeframe=timeframe)


def test_monthly_resample_and_independent_scoring() -> None:
    """1M must resample accurately from 1d, skip structure if < 8 bars, score independently, and not alter 1w+1d total_score."""
    import copy

    # 1. Resample accuracy across 3 full months + 1 partial month
    dates = pd.bdate_range("2025-01-02", "2025-04-15")
    n = len(dates)
    closes = 10.0 + 0.02 * np.arange(n)
    df_1d = pd.DataFrame(
        {
            "timestamp": dates,
            "symbol": "TEST1M",
            "open": closes - 0.05,
            "high": closes + 0.10,
            "low": closes - 0.10,
            "close": closes,
            "volume": np.full(n, 1000.0),
        }
    )
    df_1m = resample_monthly(df_1d)
    validate_ohlcv(df_1m, "TEST1M", "1M")
    assert len(df_1m) == 4
    jan_1d = df_1d[df_1d["timestamp"].dt.month == 1]
    assert df_1m.iloc[0]["open"] == pytest.approx(float(jan_1d.iloc[0]["open"]), abs=1e-6)
    assert df_1m.iloc[0]["high"] == pytest.approx(float(jan_1d["high"].max()), abs=1e-6)
    assert df_1m.iloc[0]["low"] == pytest.approx(float(jan_1d["low"].min()), abs=1e-6)
    assert df_1m.iloc[0]["close"] == pytest.approx(float(jan_1d.iloc[-1]["close"]), abs=1e-6)
    assert df_1m.iloc[0]["volume"] == pytest.approx(float(jan_1d["volume"].sum()), abs=1e-6)
    assert pd.Timestamp(df_1m.iloc[0]["timestamp"]).normalize() == pd.Timestamp(jan_1d.iloc[-1]["timestamp"]).normalize()

    # 2. < 8 monthly bars: graceful structure skip
    settings = load_settings()
    res_short = analyze_timeframe(df_1m, "1M", settings)
    assert res_short.get("structure_skipped") is True
    assert len(res_short["bars"]) == 4
    assert res_short["key_levels"] == []
    assert res_short["patterns"] == []
    assert res_short["zigzag"] == []

    # 3. >= 8 monthly bars in analyze_symbol: 1M scores independently as float >= 0, while total_score == round(1w + 1d, 2)
    df_real_1d = load_ohlcv("588000", "1d", cache_dir=CACHE_DIR)
    df_real_1w = load_ohlcv("588000", "1w", cache_dir=CACHE_DIR)
    df_real_1h = load_ohlcv("588000", "1h", cache_dir=CACHE_DIR)
    assert df_real_1d is not None and df_real_1w is not None and df_real_1h is not None
    df_real_1m = resample_monthly(df_real_1d)
    assert len(df_real_1m) >= 8

    s_with_1m = copy.deepcopy(settings)
    s_with_1m["analysis"]["timeframes"] = ["1M", "1w", "1d", "1h"]
    s_no_1m = copy.deepcopy(settings)
    s_no_1m["analysis"]["timeframes"] = ["1w", "1d", "1h"]

    res_with = analyze_symbol(
        {"symbol": "588000", "name": "588000", "exchange": "sh", "category": "测试"},
        {"1M": df_real_1m, "1w": df_real_1w, "1d": df_real_1d, "1h": df_real_1h},
        s_with_1m,
    )
    res_without = analyze_symbol(
        {"symbol": "588000", "name": "588000", "exchange": "sh", "category": "测试"},
        {"1w": df_real_1w, "1d": df_real_1d, "1h": df_real_1h},
        s_no_1m,
    )
    assert isinstance(res_with["scores"]["1M"], (int, float)) and res_with["scores"]["1M"] >= 0.0
    assert res_with["total_score"] == pytest.approx(res_without["total_score"], abs=1e-6)
    assert res_with["total_score"] == pytest.approx(
        round(res_with["scores"]["1w"] + res_with["scores"]["1d"], 2),
        abs=1e-6,
    )


def test_consolidation_zone_amplitude_cap_and_multi_platform() -> None:
    """Large-amplitude M-tops/crashes must not become zones; >=3 same-price disjoint narrow platforms must all be kept."""
    # 1. Negative case: large-amplitude M-top / crash-surge (> 3.0 ATR swings)
    df_wild = _build_piecewise_df(
        [(0, 8.0), (15, 13.0), (28, 9.5), (42, 13.0), (55, 9.0), (65, 12.5)],
        spread=0.10,
    )
    atr_wild = compute_atr(df_wild)
    sh_w, sl_w = find_minor_swings(df_wild, "1d", order=2, atr=atr_wild)
    assert detect_consolidation_zones(df_wild, atr_wild, sh_w, sl_w, timeframe="1d") == []

    # 2. Positive case: 3 time-disjoint narrow platforms at ~10.0 within 250 bars
    plat = np.array([10.04, 10.12, 10.20, 10.10, 10.02, 10.14, 10.22, 10.10] * 2)  # 16 bars, height ~0.20
    c_parts = [
        np.linspace(8.2, 10.0, 20),
        plat,  # 20..35
        np.linspace(10.3, 12.0, 15),
        np.linspace(12.0, 10.0, 15),
        plat,  # 66..81
        np.linspace(9.8, 8.2, 15),
        np.linspace(8.2, 10.0, 15),
        plat,  # 112..127
        np.linspace(10.3, 12.5, 25),
    ]
    closes = np.concatenate(c_parts)
    df_multi = _make_ohlcv_df(closes - 0.02, closes + 0.04, closes - 0.04, closes, np.full(len(closes), 1e6))
    atr_m = compute_atr(df_multi)
    sh_m, sl_m = find_minor_swings(df_multi, "1d", order=2, atr=atr_m)
    zones = detect_consolidation_zones(df_multi, atr_m, sh_m, sl_m, timeframe="1d")

    assert 3 <= len(zones) <= 10, f"Expected >= 3 disjoint platforms, got {len(zones)}"
    zones_sorted = sorted(zones, key=lambda z: z["start_ts"])
    for a, b in zip(zones_sorted, zones_sorted[1:]):
        assert a["end_ts"] <= b["start_ts"], f"Overlapping zones returned: {a} vs {b}"
    for z in zones_sorted:
        assert z["price_low"] == pytest.approx(10.0, abs=0.25)
        assert z["price_high"] - z["price_low"] <= 2.0 * float(atr_m.mean()) + 0.15


def test_synthetic_rounding_top_and_bottom() -> None:
    """Smooth parabolas with prior trends must emit rounding_top/bottom; V-shapes and pure slopes must be rejected."""
    # 1. Rounding Top: prior uptrend 8.0 -> 10.0 (20 bars), then dome 10.0 -> 12.0 -> 10.0 (30 bars)
    u = np.linspace(0.0, 1.0, 30)
    dome = 10.0 + 2.0 * (1.0 - (2.0 * u - 1.0) ** 2)
    c_top = np.concatenate([np.linspace(8.0, 9.95, 20), dome])
    df_top = _make_ohlcv_df(c_top - 0.02, c_top + 0.04, c_top - 0.04, c_top, np.full(len(c_top), 1e6))
    atr_top = compute_atr(df_top)
    piv_top = find_zigzag_pivots(df_top, "1d", atr=atr_top, atr_mult=1.5, min_bars=3)
    res_top = detect_rounding_top_bottom(df_top, atr_top, piv_top, timeframe="1d")
    assert any(p["pattern_type"] == "rounding_top" for p in res_top), f"Expected rounding_top, got {res_top}"

    # 2. Rounding Bottom: prior downtrend 12.0 -> 10.0 (20 bars), then bowl 10.0 -> 8.0 -> 10.0 (30 bars)
    bowl = 10.0 - 2.0 * (1.0 - (2.0 * u - 1.0) ** 2)
    c_bot = np.concatenate([np.linspace(12.0, 10.05, 20), bowl])
    df_bot = _make_ohlcv_df(c_bot - 0.02, c_bot + 0.04, c_bot - 0.04, c_bot, np.full(len(c_bot), 1e6))
    atr_bot = compute_atr(df_bot)
    piv_bot = find_zigzag_pivots(df_bot, "1d", atr=atr_bot, atr_mult=1.5, min_bars=3)
    res_bot = detect_rounding_top_bottom(df_bot, atr_bot, piv_bot, timeframe="1d")
    assert any(p["pattern_type"] == "rounding_bottom" for p in res_bot), f"Expected rounding_bottom, got {res_bot}"

    # 3. Negative: sharp V-reversal must be rejected
    c_vee = np.concatenate([np.linspace(12.0, 10.05, 20), np.linspace(10.0, 8.0, 15), np.linspace(8.1, 10.0, 15)])
    df_vee = _make_ohlcv_df(c_vee - 0.02, c_vee + 0.04, c_vee - 0.04, c_vee, np.full(len(c_vee), 1e6))
    atr_vee = compute_atr(df_vee)
    piv_vee = find_zigzag_pivots(df_vee, "1d", atr=atr_vee, atr_mult=1.5, min_bars=3)
    assert detect_rounding_top_bottom(df_vee, atr_vee, piv_vee, timeframe="1d") == []

    # 4. Negative: pure monotonic ramp must be rejected
    c_ramp = np.linspace(8.0, 14.0, 55)
    df_ramp = _make_ohlcv_df(c_ramp - 0.02, c_ramp + 0.04, c_ramp - 0.04, c_ramp, np.full(len(c_ramp), 1e6))
    atr_ramp = compute_atr(df_ramp)
    piv_ramp = find_zigzag_pivots(df_ramp, "1d", atr=atr_ramp, atr_mult=1.5, min_bars=3)
    assert detect_rounding_top_bottom(df_ramp, atr_ramp, piv_ramp, timeframe="1d") == []


def test_slant_structures_and_triple_top_bottom() -> None:
    """All 7 slant structures + triple_top/bottom must be mutually-exclusively detected with 1x prior trend gate."""
    slant_cases: dict[str, list[tuple[int, float]]] = {
        "ascending_channel": [(0, 8.0), (10, 11.0), (18, 9.6), (26, 11.8), (34, 10.4), (42, 12.6), (50, 11.2)],
        "descending_channel": [(0, 14.0), (10, 11.0), (18, 12.4), (26, 10.2), (34, 11.6), (42, 9.4), (50, 10.8)],
        "rising_wedge": [(0, 8.0), (10, 10.8), (18, 9.4), (26, 11.2), (34, 10.3), (42, 11.6), (50, 11.2)],
        "falling_wedge": [(0, 14.0), (10, 10.2), (18, 11.6), (26, 9.8), (34, 10.7), (42, 9.4), (50, 9.8)],
        "ascending_triangle": [(0, 8.0), (10, 11.5), (18, 9.5), (26, 11.5), (34, 10.3), (42, 11.5), (50, 11.1)],
        "descending_triangle": [(0, 14.0), (10, 10.0), (18, 12.0), (26, 10.0), (34, 11.2), (42, 10.0), (50, 10.4)],
        "symmetrical_triangle": [(0, 8.0), (10, 12.0), (18, 9.5), (26, 11.4), (34, 10.1), (42, 10.8), (50, 10.6)],
    }
    for expected_type, waypoints in slant_cases.items():
        df_s = _build_piecewise_df(waypoints, timeframe="1d", spread=0.03)
        atr_s = compute_atr(df_s)
        piv_s = find_zigzag_pivots(df_s, "1d", atr=atr_s, atr_mult=1.5, min_bars=3)
        cands = detect_triangles_wedges_channels(df_s, atr_s, piv_s, timeframe="1d")
        types_found = {c["pattern_type"] for c in cands}
        assert types_found == {expected_type}, f"{expected_type}: expected {{{expected_type}}}, got {types_found}"

    # Triple Top WITH 1x prior uptrend -> detected; bar-0 start (8.0) is outside target_1x (~9.0) tol, so no false pattern_origin
    df_tt_ok = _build_piecewise_df(
        [(0, 8.0), (12, 12.0), (20, 10.5), (28, 12.0), (36, 10.5), (44, 12.0), (50, 10.6)],
        timeframe="1d",
    )
    atr_tt = compute_atr(df_tt_ok)
    piv_tt = find_zigzag_pivots(df_tt_ok, "1d", atr=atr_tt, atr_mult=1.5, min_bars=3)
    lv_tt, pat_tt = detect_classic_patterns(df_tt_ok, atr_tt, piv_tt, timeframe="1d")
    tt_hits = [p for p in pat_tt if p["pattern_type"] == "triple_top"]
    assert tt_hits, f"Expected triple_top, got {pat_tt}"
    assert "origin_price" not in tt_hits[0]
    assert not any(lv["type"] == "pattern_origin" for lv in lv_tt)

    # Triple Top WITHOUT 1x prior uptrend -> rejected by 1x prior trend gate
    df_tt_no = _build_piecewise_df(
        [(0, 10.2), (12, 12.0), (20, 10.5), (28, 12.0), (36, 10.5), (44, 12.0), (50, 10.6)],
        timeframe="1d",
    )
    atr_tt_no = compute_atr(df_tt_no)
    piv_tt_no = find_zigzag_pivots(df_tt_no, "1d", atr=atr_tt_no, atr_mult=1.5, min_bars=3)
    _, pat_tt_no = detect_classic_patterns(df_tt_no, atr_tt_no, piv_tt_no, timeframe="1d")
    assert not any(p["pattern_type"] == "triple_top" for p in pat_tt_no)

    # Triple Bottom WITH 1x prior downtrend -> detected; bar-0 start (14.0) is outside target_1x (~13.0) tol, so no false pattern_origin
    df_tb_ok = _build_piecewise_df(
        [(0, 14.0), (12, 10.0), (20, 11.5), (28, 10.0), (36, 11.5), (44, 10.0), (50, 11.4)],
        timeframe="1d",
    )
    atr_tb = compute_atr(df_tb_ok)
    piv_tb = find_zigzag_pivots(df_tb_ok, "1d", atr=atr_tb, atr_mult=1.5, min_bars=3)
    lv_tb, pat_tb = detect_classic_patterns(df_tb_ok, atr_tb, piv_tb, timeframe="1d")
    tb_hits = [p for p in pat_tb if p["pattern_type"] == "triple_bottom"]
    assert tb_hits, f"Expected triple_bottom, got {pat_tb}"
    assert "origin_price" not in tb_hits[0]
    assert not any(lv["type"] == "pattern_origin" for lv in lv_tb)


def test_exported_symbols_pattern_lifecycle_and_tf_independence() -> None:
    """Every web/data/symbols/*.json must obey <=2 non-overlapping patterns (<=1 ongoing + <=1 previous) per TF."""
    import json

    symbols_dir = ROOT_DIR / "web" / "data" / "symbols"
    sym_files = sorted(symbols_dir.glob("*.json"))
    expected_etf_count = len(json.loads((ROOT_DIR / "config" / "etf_universe.json").read_text(encoding="utf-8")))
    expected_total_count = expected_etf_count + 90 + 31
    assert len(sym_files) == expected_total_count, f"Expected {expected_total_count} exported symbol JSONs, got {len(sym_files)}"

    def _pat_ts_range(p: dict) -> tuple[int, int]:
        ts_vals: list[int] = []
        pts = p.get("points") or []
        if pts and "origin_ts" in p and pts[0].get("ts") == p["origin_ts"]:
            pts = pts[1:]
        for pt in pts:
            if isinstance(pt, dict) and isinstance(pt.get("ts"), int):
                ts_vals.append(pt["ts"])
        for key in ("curve_points", "upper_points", "lower_points"):
            for pt in p.get(key) or []:
                if isinstance(pt, dict) and isinstance(pt.get("ts"), int):
                    ts_vals.append(pt["ts"])
        if ts_vals:
            return min(ts_vals), max(ts_vals)
        return int(p.get("start_ts", 0)), int(p.get("end_ts", 0))

    def _check_compact_vp(vp: object, ctx: str) -> None:
        assert isinstance(vp, dict), f"{ctx}: vp must be dict"
        assert vp.get("bins_format") == "tuple3", f"{ctx}: bins_format != 'tuple3'"
        bins = vp.get("bins")
        assert isinstance(bins, list), f"{ctx}: bins must be list"
        for idx, b in enumerate(bins):
            assert isinstance(b, list) and len(b) == 3, f"{ctx}: bin[{idx}] not 3-tuple"
            low, high, pct = b
            assert (
                isinstance(low, (int, float))
                and not isinstance(low, bool)
                and isinstance(high, (int, float))
                and not isinstance(high, bool)
                and isinstance(pct, (int, float))
                and not isinstance(pct, bool)
                and np.isfinite(low)
                and np.isfinite(high)
                and np.isfinite(pct)
            ), f"{ctx}: bin[{idx}] invalid numeric values {b!r}"
            assert low <= high, f"{ctx}: bin[{idx}] low > high"
            assert 0.0 <= pct <= 1.0, f"{ctx}: bin[{idx}] pct out of [0, 1]: {pct}"

    multi_tf_active = 0
    for fpath in sym_files:
        with fpath.open("r", encoding="utf-8") as f:
            data = json.load(f)
        assert data.get("format") == "compact_v1", f"{fpath.name}: format != compact_v1"
        assert "confluence_clusters" not in data, f"{fpath.name}: still has confluence_clusters"
        if data.get("shared_vp") is not None:
            _check_compact_vp(data["shared_vp"], f"{fpath.name}.shared_vp")
        tfs_with_pats = 0
        for tf_name, tf_obj in data.get("timeframes", {}).items():
            assert "swings" not in tf_obj, f"{fpath.name} [{tf_name}]: still has swings"
            if tf_obj.get("volume_profile") is not None:
                _check_compact_vp(tf_obj["volume_profile"], f"{fpath.name}[{tf_name}].volume_profile")
            bars = tf_obj.get("bars", [])
            if bars:
                assert isinstance(bars[0], list) and len(bars[0]) == 6, (
                    f"{fpath.name} [{tf_name}]: bars not compact_v1 6-tuple"
                )
            pats = tf_obj.get("patterns", [])
            assert len(pats) <= 2, f"{fpath.name} [{tf_name}]: {len(pats)} patterns (> 2)"
            ongoing = [p for p in pats if p.get("status") == "ongoing"]
            previous = [p for p in pats if p.get("status") == "previous"]
            invalidated = [p for p in pats if p.get("status") == "invalidated"]
            assert len(ongoing) <= 1, f"{fpath.name} [{tf_name}]: >1 ongoing patterns"
            assert len(previous) <= 1, f"{fpath.name} [{tf_name}]: >1 previous patterns"
            assert len(ongoing) + len(previous) + len(invalidated) == len(pats), (
                f"{fpath.name} [{tf_name}]: unexpected pattern status"
            )
            if pats:
                tfs_with_pats += 1
            if ongoing and previous:
                prev_s, prev_e = _pat_ts_range(previous[0])
                ong_s, ong_e = _pat_ts_range(ongoing[0])
                assert prev_e <= ong_s + 2 * 86400 * 31 or prev_s < ong_s, (
                    f"{fpath.name} [{tf_name}]: previous {prev_s}..{prev_e} overlaps ongoing {ong_s}..{ong_e}"
                )
        if tfs_with_pats >= 2:
            multi_tf_active += 1
    assert multi_tf_active >= 1, "Expected at least one symbol with patterns across multiple timeframes independently"


def test_factors_causal_truncation_volume_zero_and_bounds() -> None:
    """factors.py must be strictly causal, handle volume=0 cleanly, and keep scores in [0, 100]."""
    df_1d = load_ohlcv("588000", "1d", cache_dir=CACHE_DIR)
    assert df_1d is not None and len(df_1d) > 150

    cutoff = 120
    df_a = df_1d.iloc[:cutoff].copy()
    df_b = df_1d.iloc[: cutoff + 30].copy()
    df_b.iloc[cutoff:, df_b.columns.get_loc("close")] *= 2.5
    df_b.iloc[cutoff:, df_b.columns.get_loc("high")] *= 2.5

    f_a = compute_raw_factors(df_a)
    f_b = compute_raw_factors(df_b.iloc[:cutoff])
    assert f_a == f_b

    # volume=0 compatibility
    df_novol = df_a.copy()
    df_novol["volume"] = 0.0
    f_novol = compute_raw_factors(df_novol)
    assert f_novol["has_volume"] is False
    for val in f_novol["raw"].values():
        assert np.isfinite(val)

    # Cross-sectional [0, 100] bounds including short/missing edge cases
    items = []
    for i, sym in enumerate(["588000", "518880", "159915", "513030", "512400"]):
        d = load_ohlcv(sym, "1d", cache_dir=CACHE_DIR)
        assert d is not None
        items.append({"symbol": sym, "_raw_factors": compute_raw_factors(d.tail(250))})
    items.append({"symbol": "EMPTY", "_raw_factors": compute_raw_factors(pd.DataFrame())})
    items.append({"symbol": "MISSING"})

    score_board_factors(items)
    for it in items:
        ms = it["momentum_score"]
        rs = it["reversal_score"]
        assert np.isfinite(ms) and 0.0 <= ms <= 100.0
        assert np.isfinite(rs) and 0.0 <= rs <= 100.0


def test_extreme_candle_patterns_and_overseas_commodity_skip() -> None:
    """Verify overseas/commodity ETFs skip candle_patterns with benchmark, A-share ETFs/indices detect them, and candle_pattern is non-scoring."""
    import json
    from src.price_action.scorer import NON_SCORING_LEVEL_TYPES, _is_scored_level

    assert "candle_pattern" in NON_SCORING_LEVEL_TYPES
    assert _is_scored_level({"type": "candle_pattern"}) is False

    symbols_dir = ROOT_DIR / "web" / "data" / "symbols"

    # 1. Overseas/commodity ETFs: skip_candle_patterns=True, candle_patterns=[], valid underlying_benchmark
    expected_benchmarks = {
        "518880": "idx_cmdGC",
        "159941": "idx_usNDX",
    }
    for sym, expected_bench_id in expected_benchmarks.items():
        fpath = symbols_dir / f"{sym}.json"
        assert fpath.exists(), f"Missing {fpath}"
        data = json.loads(fpath.read_text(encoding="utf-8"))
        assert data.get("skip_candle_patterns") is True, f"{sym}: expected skip_candle_patterns=True"
        bench = data.get("underlying_benchmark")
        assert isinstance(bench, dict) and bench.get("id") == expected_bench_id, (
            f"{sym}: expected underlying_benchmark.id={expected_bench_id}, got {bench}"
        )
        for tf_name, tf_obj in data.get("timeframes", {}).items():
            assert tf_obj.get("candle_patterns") == [], (
                f"{sym} [{tf_name}]: expected empty candle_patterns when skipped"
            )

    # 2. A-share ETF (562060 标普A股红利) must NOT be skipped
    p_562060 = symbols_dir / "562060.json"
    assert p_562060.exists()
    d_562060 = json.loads(p_562060.read_text(encoding="utf-8"))
    assert d_562060.get("skip_candle_patterns") is False
    assert d_562060.get("underlying_benchmark") is None
    assert any(
        len(tf_obj.get("candle_patterns", [])) > 0
        for tf_obj in d_562060.get("timeframes", {}).values()
    ), "562060 should detect extreme candle_patterns"

    # 3. Native benchmark & A-share broad ETF (idx_cmdGC, 588000) detect extreme PA candle patterns normally
    for sym in ("idx_cmdGC", "588000"):
        fpath = symbols_dir / f"{sym}.json"
        assert fpath.exists(), f"Missing {fpath}"
        data = json.loads(fpath.read_text(encoding="utf-8"))
        assert data.get("skip_candle_patterns") is False
        total_cp = 0
        for tf_name, tf_obj in data.get("timeframes", {}).items():
            cps = tf_obj.get("candle_patterns", [])
            total_cp += len(cps)
            for cp in cps:
                assert {"time", "pattern", "direction", "strength"} <= set(cp.keys())
                assert cp["direction"] in {"bull", "bear", "neutral"}
        assert total_cp > 0, f"{sym}: expected >0 extreme candle_patterns"

    # 4. Also verify live analyze_symbol respects skip_candle_patterns & NON_SCORING_LEVEL_TYPES
    settings = load_settings()
    data_518880 = {tf: load_ohlcv("518880", tf, cache_dir=CACHE_DIR) for tf in ("1w", "1d", "1h")}
    res_skip = analyze_symbol(
        {"symbol": "518880", "name": "黄金ETF", "category": "商品", "board": "etf"},
        data_518880,
        settings,
    )
    assert res_skip["skip_candle_patterns"] is True
    assert res_skip["underlying_benchmark"]["id"] == "idx_cmdGC"
    for tf_obj in res_skip["timeframes"].values():
        assert tf_obj["candle_patterns"] == []


def test_pattern_origin_near_1x_swing_pivot() -> None:
    """pattern_origin must anchor to a real swing pivot near target_1x, never grabbing a far extreme."""
    import json

    # 1. Synthetic M-top: far extreme at 6.0 (bar 0), real swing low pivot at 8.90 (bar 14) near target_1x (~8.91)
    df_m = _build_piecewise_df(
        [(0, 6.0), (7, 9.6), (14, 8.90), (24, 12.0), (32, 10.45), (40, 12.0), (48, 10.2)],
        timeframe="1d",
    )
    atr_m = compute_atr(df_m)
    piv_m = find_zigzag_pivots(df_m, "1d", atr=atr_m, atr_mult=1.5, min_bars=3)
    lv_m, pat_m = detect_classic_patterns(df_m, atr_m, piv_m, timeframe="1d")
    m_tops = [p for p in pat_m if p["pattern_type"] == "double_top"]
    assert len(m_tops) >= 1, f"Expected double_top, got {pat_m}"
    pm = m_tops[0]
    assert "origin_price" in pm, f"Expected origin_price near 8.90, got {pm}"
    h_m = pm["top_bottom_price"] - pm["neckline_price"]
    t1x_m = pm["neckline_price"] - h_m
    assert pm["origin_price"] == pytest.approx(8.87, abs=0.25)
    assert abs(pm["origin_price"] - t1x_m) <= max(0.35 * h_m, float(atr_m.mean())) + 1e-4
    assert pm["origin_price"] > 7.5, "Must not grab far bar-0 extreme 6.0"
    assert any(lv["type"] == "pattern_origin" and lv["price_ref"] == pytest.approx(pm["origin_price"], abs=1e-4) for lv in lv_m)

    # 2. Synthetic W-bottom: far extreme at 16.0 (bar 0), real swing high pivot at 13.10 (bar 14) near target_1x (~13.09)
    df_w = _build_piecewise_df(
        [(0, 16.0), (7, 12.4), (14, 13.10), (24, 10.0), (32, 11.55), (40, 10.0), (48, 11.8)],
        timeframe="1d",
    )
    atr_w = compute_atr(df_w)
    piv_w = find_zigzag_pivots(df_w, "1d", atr=atr_w, atr_mult=1.5, min_bars=3)
    lv_w, pat_w = detect_classic_patterns(df_w, atr_w, piv_w, timeframe="1d")
    w_bots = [p for p in pat_w if p["pattern_type"] == "double_bottom"]
    assert len(w_bots) >= 1, f"Expected double_bottom, got {pat_w}"
    pw = w_bots[0]
    assert "origin_price" in pw, f"Expected origin_price near 13.10, got {pw}"
    h_w = pw["neckline_price"] - pw["top_bottom_price"]
    t1x_w = pw["neckline_price"] + h_w
    assert pw["origin_price"] == pytest.approx(13.13, abs=0.25)
    assert abs(pw["origin_price"] - t1x_w) <= max(0.35 * h_w, float(atr_w.mean())) + 1e-4
    assert pw["origin_price"] < 14.5, "Must not grab far bar-0 extreme 16.0"
    assert any(lv["type"] == "pattern_origin" and lv["price_ref"] == pytest.approx(pw["origin_price"], abs=1e-4) for lv in lv_w)

    # 3. Exported symbols/*.json invariant: every pattern_origin must match a swing pivot near neck ∓ height
    symbols_dir = ROOT_DIR / "web" / "data" / "symbols"
    sym_files = sorted(symbols_dir.glob("*.json"))
    expected_etf_count = len(json.loads((ROOT_DIR / "config" / "etf_universe.json").read_text(encoding="utf-8")))
    assert len(sym_files) == expected_etf_count + 90 + 31
    checked_origins = 0
    for fpath in sym_files:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        for tf_name, tf_obj in data.get("timeframes", {}).items():
            bars = tf_obj.get("bars", [])
            if len(bars) >= 2:
                trs = [bars[0][2] - bars[0][3]] + [
                    max(b[2] - b[3], abs(b[2] - bars[i - 1][4]), abs(b[3] - bars[i - 1][4]))
                    for i, b in enumerate(bars)
                    if i > 0
                ]
                max_tr = float(np.max(trs))
            else:
                max_tr = 0.0
            origin_levels = {
                lv.get("pattern_id"): lv
                for lv in tf_obj.get("key_levels", [])
                if lv.get("type") == "pattern_origin"
            }
            for pat in tf_obj.get("patterns", []):
                if "origin_price" not in pat:
                    continue
                checked_origins += 1
                orig_p = float(pat["origin_price"])
                pts = pat.get("points", [])
                assert pts and pts[0].get("ts") == pat.get("origin_ts")
                assert pts[0].get("price") == pytest.approx(orig_p, abs=1e-4)
                lv = origin_levels.get(pat.get("id"))
                assert lv is not None and lv.get("price_ref") == pytest.approx(orig_p, abs=1e-4)
                if pat.get("pattern_type") in {"double_top", "double_bottom", "triple_top", "triple_bottom"}:
                    h = abs(float(pat["top_bottom_price"]) - float(pat["neckline_price"]))
                    t1x = (
                        float(pat["neckline_price"]) - h
                        if pat.get("bias") == "bearish"
                        else float(pat["neckline_price"]) + h
                    )
                    tol = max(0.35 * h, 1.0 * max_tr) + 1e-4
                    assert abs(orig_p - t1x) <= tol, (
                        f"{fpath.name} [{tf_name}] {pat['pattern_type']}: origin={orig_p} too far from target_1x={t1x:.4f} (tol={tol:.4f})"
                    )
    assert checked_origins > 0, "Expected at least one exported pattern with pattern_origin"


def test_six_tier_scoring_core_rules() -> None:
    """Verify 6-tier scoring core rules: 0.5-step touch_mult, fakeout=1.5x only, consolidation_zone excluded, climax_latest > anchor (<=2), vp_poc 1w-only."""
    common_kw = dict(
        pattern_map={},
        tf_ts_list=[],
        weekly_poc=10.0,
        weekly_va_low=9.5,
        weekly_va_high=10.5,
        latest_close=10.0,
        atr_1d=0.2,
        prox=0.3,
        interaction="approaching",
        dist=0.0,
    )

    # 1. Multi-touch horizontal_sr, trendline, pattern_upper/lower: exact 0.5-step touch_mult
    hsr_1 = _score_key_level({"type": "horizontal_sr", "touches": 1, "price_ref": 10.0}, "1d", **common_kw)
    hsr_2 = _score_key_level({"type": "horizontal_sr", "touches": 2, "price_ref": 10.0}, "1d", **common_kw)
    hsr_3 = _score_key_level({"type": "horizontal_sr", "touches": 3, "price_ref": 10.0}, "1d", **common_kw)
    hsr_4 = _score_key_level({"type": "horizontal_sr", "touches": 4, "price_ref": 10.0}, "1d", **common_kw)
    assert hsr_1 is not None and hsr_2 is not None and hsr_3 is not None and hsr_4 is not None
    assert hsr_1[0] == pytest.approx(1.5, abs=1e-6)
    assert hsr_2[0] == pytest.approx(2.0, abs=1e-6)
    assert hsr_3[0] == pytest.approx(3.0, abs=1e-6)
    assert hsr_4[0] == pytest.approx(4.0, abs=1e-6)
    assert "3触×1.50" in hsr_3[1] and "4触×2.00" in hsr_4[1]

    tl_2 = _score_key_level({"type": "trendline", "touches": 2, "bars_span": 15, "price_ref": 10.0}, "1d", **common_kw)
    tl_3 = _score_key_level({"type": "trendline", "touches": 3, "bars_span": 15, "price_ref": 10.0}, "1d", **common_kw)
    tl_4_long = _score_key_level({"type": "trendline", "touches": 4, "bars_span": 35, "price_ref": 10.0}, "1d", **common_kw)
    assert tl_2 is not None and tl_3 is not None and tl_4_long is not None
    assert tl_2[0] == pytest.approx(2.0, abs=1e-6)
    assert tl_3[0] == pytest.approx(3.0, abs=1e-6)
    assert tl_4_long[0] == pytest.approx(5.0, abs=1e-6)  # (2.0 + 0.5) * 2.0
    assert "4触×2.00" in tl_4_long[1]

    pu_2 = _score_key_level({"type": "pattern_upper", "touches": 2, "status": "ongoing", "price_ref": 10.0}, "1d", **common_kw)
    pu_3 = _score_key_level({"type": "pattern_upper", "touches": 3, "status": "ongoing", "price_ref": 10.0}, "1d", **common_kw)
    pl_4 = _score_key_level({"type": "pattern_lower", "touches": 4, "status": "ongoing", "price_ref": 10.0}, "1d", **common_kw)
    assert pu_2 is not None and pu_3 is not None and pl_4 is not None
    assert pu_2[0] == pytest.approx(3.3, abs=1e-6)
    assert pu_3[0] == pytest.approx(4.95, abs=1e-6)
    assert pl_4[0] == pytest.approx(6.6, abs=1e-6)
    assert "3触×1.50" in pu_3[1] and "4触×2.00" in pl_4[1]

    # 1b. Interaction multiplier: only fakeout=1.50, others=1.00
    fo_kw = dict(common_kw, interaction="fakeout")
    br_kw = dict(common_kw, interaction="breakout_retest")
    bo_kw = dict(common_kw, interaction="breakout")
    hsr_fo = _score_key_level({"type": "horizontal_sr", "touches": 2, "price_ref": 10.0}, "1d", **fo_kw)
    hsr_br = _score_key_level({"type": "horizontal_sr", "touches": 2, "price_ref": 10.0}, "1d", **br_kw)
    hsr_bo = _score_key_level({"type": "horizontal_sr", "touches": 2, "price_ref": 10.0}, "1d", **bo_kw)
    assert hsr_fo is not None and hsr_br is not None and hsr_bo is not None
    assert hsr_fo[0] == pytest.approx(3.0, abs=1e-6)
    assert hsr_br[0] == pytest.approx(2.0, abs=1e-6)
    assert hsr_bo[0] == pytest.approx(2.0, abs=1e-6)

    # 2. consolidation_zone is display-only and must return None from _score_key_level
    assert _score_key_level({"type": "consolidation_zone", "bars_count": 35, "touches": 4, "price_ref": 10.0}, "1d", **common_kw) is None

    # 3. vp_poc only scores on 1w (never 1M/1d/1h)
    vp_lv = {"type": "vp_poc", "price_ref": 10.0}
    assert _score_key_level(vp_lv, "1w", **common_kw) is not None
    for other_tf in ("1M", "1d", "1h"):
        assert _score_key_level(vp_lv, other_tf, **common_kw) is None

    # 4. climax_latest > climax_anchor, and at most 2 climax_anchor per symbol
    n = 80
    closes = np.full(n, 10.0)
    opens = np.full(n, 9.98)
    highs = np.full(n, 10.05)
    lows = np.full(n, 9.95)
    vols = np.full(n, 1_000_000.0)
    # 3 historical climax bars within 60 bars + 1 latest climax bar
    for idx in (30, 45, 65):
        vols[idx] = 2_800_000.0
    vols[-1] = 4_000_000.0
    df_1d = _make_ohlcv_df(opens, highs, lows, closes, vols, timeframe="1d")
    df_1w = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0), timeframe="1w")
    df_1h = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0), timeframe="1h")

    settings = load_settings()
    res = analyze_symbol(
        {"symbol": "TESTCLX", "name": "TESTCLX", "exchange": "sh", "category": "测试"},
        {"1w": df_1w, "1d": df_1d, "1h": df_1h},
        settings,
    )
    trig = res["triggered_structures"]
    latest_clx = [t for t in trig if t["type"] == "climax_latest"]
    anchor_clx = [t for t in trig if t["type"] == "climax_anchor"]
    assert len(latest_clx) == 1
    assert 1 <= len(anchor_clx) <= 2
    assert latest_clx[0]["score"] > max(a["score"] for a in anchor_clx)


def test_trendline_never_uses_latest_bar_as_anchor() -> None:
    """With only 1 historical swing low and a low on the latest bar (n - 1), emit 0 rising support trendlines."""
    n = 45
    closes = np.full(n, 11.5)
    opens = np.full(n, 11.48)
    highs = np.full(n, 11.55)
    lows = np.full(n, 11.40)

    # Single historical V-bottom at idx=15 (price 10.0)
    for k in range(10, 21):
        dist = abs(k - 15)
        base = 10.0 + 0.30 * dist
        closes[k] = base + 0.05
        opens[k] = base + 0.02
        lows[k] = base
        highs[k] = base + 0.10

    # Latest bar (n - 1) makes a higher low at 10.60 — must NOT be used as a 2nd anchor
    opens[-1] = 10.75
    closes[-1] = 10.70
    lows[-1] = 10.60
    highs[-1] = 10.80

    df = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0), timeframe="1d")
    atr = compute_atr(df)
    sh, sl = find_minor_swings(df, "1d", order=3, atr=atr)
    pivots = find_zigzag_pivots(df, "1d", atr=atr, atr_mult=1.5, min_bars=3)

    tlines = detect_trendlines(df, atr, sh, sl, pivots=pivots, timeframe="1d")
    up_lines = [t for t in tlines if t["direction"] == "up"]
    assert len(up_lines) == 0, f"Latest bar must never serve as 2nd anchor, got {up_lines}"


def test_trendline_slope_invariant_to_latest_bar_and_keeps_breakdown() -> None:
    """Historical rising support slope/price_ref must be 100% invariant to latest bar (far above / retest / -2.5*ATR breakdown)."""
    n = 60

    def _build_df(last_open: float, last_high: float, last_low: float, last_close: float) -> pd.DataFrame:
        closes = np.zeros(n)
        for i in range(n):
            base = 10.0 + 0.05 * i
            phase = abs(((i - 10) % 15) - 7.5)
            closes[i] = base + 0.08 * (7.5 - abs(phase - 7.5))
        lows = closes - 0.03
        highs = closes + 0.03
        opens = closes - 0.01
        for idx in (10, 25, 40):
            lows[idx] = 10.0 + 0.05 * idx
            closes[idx] = lows[idx] + 0.04
            opens[idx] = lows[idx] + 0.02
            highs[idx] = closes[idx] + 0.02
        opens[-1] = last_open
        highs[-1] = last_high
        lows[-1] = last_low
        closes[-1] = last_close
        return _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0), timeframe="1d")

    expected_proj = 10.0 + 0.05 * (n - 1)  # 12.95
    # 3 paths for bar n-1: far above, exact retest, big breakdown (-2.5 * ATR)
    df_base = _build_df(expected_proj + 0.8, expected_proj + 0.9, expected_proj + 0.7, expected_proj + 0.85)
    atr_val = float(compute_atr(df_base).iloc[-1])

    paths = {
        "above": df_base,
        "retest": _build_df(expected_proj + 0.08, expected_proj + 0.12, expected_proj - 0.01, expected_proj + 0.04),
        "breakdown": _build_df(
            expected_proj - 0.2 * atr_val,
            expected_proj - 0.1 * atr_val,
            expected_proj - 2.6 * atr_val,
            expected_proj - 2.5 * atr_val,
        ),
    }

    results: dict[str, dict] = {}
    for name, df_p in paths.items():
        atr_p = compute_atr(df_p)
        sh_p, sl_p = find_minor_swings(df_p, "1d", order=3, atr=atr_p)
        piv_p = find_zigzag_pivots(df_p, "1d", atr=atr_p, atr_mult=1.5, min_bars=3)
        tlines = detect_trendlines(df_p, atr_p, sh_p, sl_p, pivots=piv_p, timeframe="1d")
        up_lines = [t for t in tlines if t["direction"] == "up"]
        assert len(up_lines) >= 1, f"{name}: expected rising support trendline to be preserved"
        results[name] = up_lines[0]

    def _slope_of(tl: dict) -> float:
        pts = tl["points"]
        return (pts[-1]["price"] - pts[0]["price"]) / max(1, pts[-1]["ts"] - pts[0]["ts"])

    ref_price = results["above"]["price_ref"]
    ref_slope = _slope_of(results["above"])
    for name in ("retest", "breakdown"):
        assert results[name]["price_ref"] == pytest.approx(ref_price, abs=1e-9), f"{name} price_ref drifted"
        assert _slope_of(results[name]) == pytest.approx(ref_slope, abs=1e-12), f"{name} slope drifted"
        assert results[name]["points"][:-1] == results["above"]["points"][:-1], f"{name} historical anchors drifted"

    # Also verify _classify_interaction detects breakout on a fresh close below rising support
    proj_line = float(results["above"]["price_ref"])
    df_brk_near = _build_df(
        proj_line + 0.05,
        proj_line + 0.06,
        proj_line - 0.15 * atr_val,
        proj_line - 0.12 * atr_val,
    )
    atr_near = compute_atr(df_brk_near)
    inter = _classify_interaction(df_brk_near, atr_near, results["above"], True, prox=max(0.3, atr_val))
    assert inter == "breakout"


def test_zigzag_never_marks_latest_bar_as_confirmed_pivot() -> None:
    """Sharp rally or drop on the latest bar (n - 1) must never produce a confirmed ZigZag pivot at n - 1."""
    n = 40
    # Up-down-up base, then a huge rally on n-1; and mirror with a huge drop on n-1
    t = np.arange(n, dtype=np.float64)
    base_c = 10.0 + 0.6 * np.sin(t / 4.0)

    for sign in (1.0, -1.0):
        closes = base_c.copy()
        opens = closes - 0.02
        highs = closes + 0.05
        lows = closes - 0.05
        if sign > 0:
            opens[-1] = closes[-2]
            lows[-1] = closes[-2] - 0.02
            closes[-1] = closes[-2] + 3.0
            highs[-1] = closes[-1] + 0.1
        else:
            opens[-1] = closes[-2]
            highs[-1] = closes[-2] + 0.02
            closes[-1] = closes[-2] - 3.0
            lows[-1] = closes[-1] - 0.1

        df = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 1_000_000.0), timeframe="1d")
        atr = compute_atr(df)
        pivots = find_zigzag_pivots(df, "1d", atr=atr, atr_mult=1.6, min_bars=3)
        confirmed = [p for p in pivots if p.confirmed]
        assert all(p.index < n - 1 for p in confirmed), f"Confirmed pivot landed on n-1: {confirmed}"
        assert all(p.index < n - 1 for p in pivots), f"Trailing pivot must not land on n-1: {pivots}"

        res = analyze_timeframe(df, "1d", load_settings())
        latest_time = res["latest_time"]
        assert all(z["time"] != latest_time for z in res["zigzag"]), "Exported zigzag must not land on latest bar"


def test_recent_prior_low_picks_true_lowest_over_higher_prominence_515880() -> None:
    """515880 regression: recent_prior_low must pick true lowest (0.354) over higher-prominence higher swing low and score > 0 on 1d."""
    n = 120
    closes = np.full(n, 0.430, dtype=np.float64)
    # Early high-volatility regime (bars 0..59) so mean_atr >> latest_atr
    for i in range(60):
        closes[i] = 0.65 + 0.12 * np.sin(i / 2.5)
    opens = closes - 0.01
    highs = closes + 0.03
    lows = closes - 0.03

    # Recent 60 bars (60..119):
    # 1) Higher-prominence swing low around bar 72 at 0.395 with sharp rally to 0.490
    seg1 = np.linspace(0.55, 0.395, 13)
    seg2 = np.linspace(0.395, 0.490, 12)
    seg3 = np.linspace(0.490, 0.375, 10)
    # 2) True lowest swing low around bar 105 at 0.354 with milder bounce to 0.375, then pullback to 0.360
    seg4 = np.linspace(0.375, 0.354, 11)
    seg5 = np.linspace(0.354, 0.376, 8)
    seg6 = np.linspace(0.376, 0.360, 6)
    recent_c = np.concatenate([seg1, seg2, seg3, seg4, seg5, seg6])
    assert len(recent_c) == 60
    closes[60:] = recent_c
    opens[60:] = closes[60:] + 0.002
    highs[60:] = np.maximum(opens[60:], closes[60:]) + 0.004
    lows[60:] = np.minimum(opens[60:], closes[60:]) - 0.004
    # Pin exact swing lows (ensure no neighboring bar dips below 0.354)
    lows[60:] = np.maximum(lows[60:], 0.358)
    lows[72] = 0.395
    lows[105] = 0.354
    closes[119] = 0.360
    lows[119] = 0.356
    highs[119] = 0.364

    df = _make_ohlcv_df(opens, highs, lows, closes, np.full(n, 2_000_000.0), timeframe="1d", symbol="515880")
    settings = load_settings()
    res_1d = analyze_timeframe(df, "1d", settings)
    rpl = [
        x
        for x in res_1d["key_levels"]
        if x.get("type") == "horizontal_sr" and x.get("subtype") == "recent_prior_low"
    ]
    assert len(rpl) == 1
    assert rpl[0]["price_ref"] == pytest.approx(0.354, abs=1e-4)

    sym_res = analyze_symbol({"symbol": "515880", "name": "通信ETF", "board": "etf"}, {"1d": df}, settings)
    assert sym_res["scores"]["1d"] > 0.0







