"""Tests for pattern invalidation lifecycle, W/M degraded consolidation zones, and 513120 weekly."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.price_action.lines_patterns import detect_classic_patterns
from src.price_action.scorer import (
    _deduplicate_degraded_zones,
    _is_scored_level,
    analyze_symbol,
    analyze_timeframe,
    load_settings,
)
from src.price_action.swings import SwingPoint, compute_atr, find_zigzag_pivots, format_bar_time, to_unix_ts

ROOT_DIR = Path(__file__).resolve().parents[1]
SYMBOL_513120_PATH = ROOT_DIR / "web" / "data" / "symbols" / "513120.json"


def _make_ohlcv(closes: list[float], spread: float = 0.015, freq: str = "1D") -> pd.DataFrame:
    """Build a clean OHLCV DataFrame from a sequence of close prices."""
    n = len(closes)
    dates = pd.date_range("2025-01-01", periods=n, freq=freq)
    rows = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        o = prev
        hi = max(o, c) + spread
        lo = min(o, c) - spread
        rows.append(
            {
                "timestamp": dates[i],
                "open": round(o, 4),
                "high": round(hi, 4),
                "low": round(lo, 4),
                "close": round(c, 4),
                "volume": 1_000_000.0,
            }
        )
    return pd.DataFrame(rows)


def _pt(df: pd.DataFrame, idx: int, price: float, kind: str, tf: str = "1d", prom: float = 3.0) -> SwingPoint:
    ts_val = df["timestamp"].iloc[idx]
    return SwingPoint(
        index=idx,
        time=format_bar_time(ts_val, tf),
        ts=to_unix_ts(ts_val),
        price=float(price),
        kind=kind,
        prominence_atr=prom,
    )


def test_513120_weekly_real_and_synthetic() -> None:
    """513120 1w must emit active M-top (invalidated=False) + invalidated H&S bottom (score=0.0)."""
    if SYMBOL_513120_PATH.exists():
        raw = json.loads(SYMBOL_513120_PATH.read_text(encoding="utf-8"))
        bars = raw["timeframes"]["1w"]["bars"]
        df = pd.DataFrame(bars, columns=["time", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["time"])
        settings = load_settings()
        res = analyze_timeframe(df, "1w", settings)
        pats = res["patterns"]
        assert len(pats) == 2
        m_tops = [p for p in pats if p["pattern_type"] == "double_top"]
        hs_bots = [p for p in pats if p["pattern_type"] == "head_shoulders_bottom"]
        assert len(m_tops) == 1 and m_tops[0]["invalidated"] is False
        assert m_tops[0]["label"] == "M顶"
        assert len(hs_bots) == 1 and hs_bots[0]["invalidated"] is True
        assert hs_bots[0]["status"] == "invalidated"
        assert hs_bots[0]["label"] == "头肩底（已失效）"

        # Verify invalidated pattern's key_levels are excluded from scoring
        hs_id = hs_bots[0]["id"]
        hs_levels = [lv for lv in res["key_levels"] if lv.get("pattern_id") == hs_id]
        assert hs_levels
        for lv in hs_levels:
            assert lv["invalidated"] is True
            assert lv["status"] == "invalidated"
            assert lv.get("score", 0.0) == 0.0
            assert lv.get("counted_in_score") is False
            assert str(lv["label"]).endswith("（已失效）")
            assert _is_scored_level(lv) is False

    # Synthetic control: 1.75*ATR M-top with true neckline breakdown + overlapping invalidated H&S bottom
    closes = (
        [1.80] * 10
        + [1.68, 1.56, 1.44, 1.32, 1.20, 1.10]  # down to LS (idx 15)
        + [1.18, 1.25, 1.32, 1.35]  # up to neck1 (idx 19)
        + [1.28, 1.20, 1.10, 1.02, 0.96]  # down to head (idx 24)
        + [1.05, 1.15, 1.25, 1.34, 1.37]  # up to neck2 / P1 of M-top (idx 29)
        + [1.33, 1.28, 1.24, 1.22]  # down to RS / P2 of M-top (idx 33)
        + [1.28, 1.35, 1.39]  # up to P3 of M-top (idx 36)
        + [1.31, 1.23, 1.18, 1.15, 1.10, 1.07, 1.12, 1.18]  # breakdown below neckline & RS
    )
    df_syn = _make_ohlcv(closes, spread=0.02, freq="7D")
    atr_syn = pd.Series(np.full(len(df_syn), 0.095), index=df_syn.index)
    pivots_syn = [
        _pt(df_syn, 0, 1.82, "high", "1w"),
        _pt(df_syn, 15, 1.09, "low", "1w"),
        _pt(df_syn, 19, 1.35, "high", "1w"),
        _pt(df_syn, 24, 0.96, "low", "1w"),
        _pt(df_syn, 29, 1.37, "high", "1w"),
        _pt(df_syn, 33, 1.22, "low", "1w"),
        _pt(df_syn, 36, 1.39, "high", "1w"),
        _pt(df_syn, 42, 1.07, "low", "1w"),
    ]
    kl_syn, pats_syn = detect_classic_patterns(df_syn, atr_syn, pivots_syn, "1w")
    assert any(p["pattern_type"] == "double_top" and not p["invalidated"] for p in pats_syn)
    assert any(p["pattern_type"] == "head_shoulders_bottom" and p["invalidated"] and p["status"] == "invalidated" for p in pats_syn)
    for lv in kl_syn:
        if lv.get("invalidated"):
            assert lv["counted_in_score"] is False
            assert lv["score"] == 0.0


def test_w_bottom_invalidation_degrades_to_consolidation_zone_and_dedups() -> None:
    """Invalidated W-bottom with span >= 6 and height <= 0.22 * full_range emits a degraded consolidation_zone."""
    # Big prior range (100 -> 150) so full_250_range >= 50, W-bottom height ~ 6 <= 0.22 * 50 = 11
    closes = (
        [100.0 + i * 2.0 for i in range(25)]  # 100 -> 148
        + [148.0, 145.0, 142.0, 138.0, 134.0, 130.0]  # drop to P1=130 (idx 30)
        + [131.5, 133.0, 135.0, 136.0]  # bounce to P2=136 (idx 34)
        + [134.5, 133.0, 131.5, 130.2]  # second bottom P3=130.2 (idx 38)
        + [131.0, 130.5, 128.0, 127.0, 126.5]  # breakdown below P1 - 0.5*ATR
    )
    df = _make_ohlcv(closes, spread=0.3, freq="1D")
    atr = pd.Series(np.full(len(df), 1.5), index=df.index)
    pivots = [
        _pt(df, 25, 150.0, "high", "1d"),
        _pt(df, 30, 130.0, "low", "1d"),
        _pt(df, 34, 136.0, "high", "1d"),
        _pt(df, 38, 130.2, "low", "1d"),
    ]
    kl, pats = detect_classic_patterns(df, atr, pivots, "1d")
    assert len(pats) == 1
    assert pats[0]["pattern_type"] == "double_bottom"
    assert pats[0]["invalidated"] is True
    assert pats[0]["status"] == "invalidated"
    assert pats[0]["label"] == "W底（已失效）"

    degraded = [lv for lv in kl if lv.get("degraded_from_pattern") is True]
    assert len(degraded) == 1
    dz = degraded[0]
    assert dz["kind"] == "band"
    assert dz["type"] == "consolidation_zone"
    assert dz["label"] == "盘整中枢（原W底降级）"
    assert dz["invalidated"] is False

    # Deduplication against native consolidation_zone (>40% time & >50% price overlap)
    native_zone = {
        "id": "1d_zone_0",
        "type": "consolidation_zone",
        "kind": "band",
        "start_ts": dz["start_ts"],
        "end_ts": dz["end_ts"],
        "price_low": dz["price_low"],
        "price_high": dz["price_high"],
    }
    deduped = _deduplicate_degraded_zones([native_zone], kl, max_total_zones=10)
    assert not any(lv.get("degraded_from_pattern") is True for lv in deduped)

    # Cap <= 10 enforcement
    ten_zones = [dict(native_zone, id=f"1d_zone_{i}", start_ts=1, end_ts=2) for i in range(10)]
    capped = _deduplicate_degraded_zones(ten_zones, kl, max_total_zones=10)
    assert not any(lv.get("degraded_from_pattern") is True for lv in capped)


def test_parallel_channel_never_invalidated_on_breakout() -> None:
    """Parallel ascending channel broken downward remains valid (invalidated=False)."""
    # Entry swing from high=14.0 (idx 2) down to low=10.0 (idx 10), then ascending channel idx 10..30
    pts_spec = [
        (2, 14.0, "high"),
        (10, 10.0, "low"),
        (14, 14.0, "high"),
        (18, 12.0, "low"),
        (22, 16.0, "high"),
        (26, 14.0, "low"),
        (30, 18.0, "high"),
    ]
    anchors = {idx: val for idx, val, _ in pts_spec}
    sorted_idxs = sorted(anchors)
    closes = []
    for k in range(31):
        if k < 2:
            closes.append(14.0)
        elif k in anchors:
            closes.append(anchors[k])
        else:
            prev_i = max(i for i in sorted_idxs if i < k)
            next_i = min(i for i in sorted_idxs if i > k)
            t = (k - prev_i) / (next_i - prev_i)
            closes.append(anchors[prev_i] + t * (anchors[next_i] - anchors[prev_i]))
    # Breakdown below lower channel boundary after idx 30
    closes.extend([16.0, 14.0, 12.0, 11.0, 10.5, 10.0])

    df = _make_ohlcv(closes, spread=0.05, freq="1D")
    atr = pd.Series(np.full(len(df), 0.6), index=df.index)
    pivots = [_pt(df, idx, val, kind, "1d") for idx, val, kind in pts_spec]
    kl, pats = detect_classic_patterns(df, atr, pivots, "1d")
    channels = [p for p in pats if p.get("geometry_kind") == "channel"]
    assert channels, "Expected ascending_channel to be detected"
    assert channels[0]["invalidated"] is False


def test_wedge_and_triangle_opposite_breakout_invalidates() -> None:
    """Falling wedge (bullish) breaking down and ascending triangle (bullish) breaking down are invalidated."""
    # 1. Falling wedge (bullish) breaking DOWN: entry_pt at idx 2 (low=14.0) -> high=20.0 (idx 10)
    wedge_pts = [
        (2, 14.0, "low"),
        (10, 20.0, "high"),
        (14, 14.0, "low"),
        (18, 18.2, "high"),
        (22, 13.28, "low"),
        (26, 16.4, "high"),
        (30, 12.56, "low"),
    ]
    anchors = {idx: val for idx, val, _ in wedge_pts}
    sorted_idxs = sorted(anchors)
    closes = []
    for k in range(31):
        if k < 2:
            closes.append(14.0)
        elif k in anchors:
            closes.append(anchors[k])
        else:
            prev_i = max(i for i in sorted_idxs if i < k)
            next_i = min(i for i in sorted_idxs if i > k)
            t = (k - prev_i) / (next_i - prev_i)
            closes.append(anchors[prev_i] + t * (anchors[next_i] - anchors[prev_i]))
    closes.extend([11.8, 10.5, 10.0])  # decisive break down

    df_w = _make_ohlcv(closes, spread=0.05, freq="1D")
    atr_w = pd.Series(np.full(len(df_w), 0.5), index=df_w.index)
    piv_w = [_pt(df_w, idx, val, kind, "1d") for idx, val, kind in wedge_pts]
    _, pats_w = detect_classic_patterns(df_w, atr_w, piv_w, "1d")
    fw = [p for p in pats_w if p["pattern_type"] == "falling_wedge"]
    assert fw and fw[0]["invalidated"] is True and fw[0]["status"] == "invalidated"

    # 2. Ascending triangle (bullish) breaking DOWN: entry_pt at idx 2 (low=14.0) -> high=20.0 (idx 10)
    tri_pts = [
        (2, 14.0, "low"),
        (10, 20.0, "high"),
        (14, 14.0, "low"),
        (18, 20.0, "high"),
        (22, 15.5, "low"),
        (26, 20.0, "high"),
        (30, 17.0, "low"),
    ]
    anchors_t = {idx: val for idx, val, _ in tri_pts}
    sorted_t = sorted(anchors_t)
    closes_t = []
    for k in range(31):
        if k < 2:
            closes_t.append(14.0)
        elif k in anchors_t:
            closes_t.append(anchors_t[k])
        else:
            prev_i = max(i for i in sorted_t if i < k)
            next_i = min(i for i in sorted_t if i > k)
            t = (k - prev_i) / (next_i - prev_i)
            closes_t.append(anchors_t[prev_i] + t * (anchors_t[next_i] - anchors_t[prev_i]))
    closes_t.extend([16.0, 15.0, 14.5])  # decisive break down

    df_t = _make_ohlcv(closes_t, spread=0.05, freq="1D")
    atr_t = pd.Series(np.full(len(df_t), 0.5), index=df_t.index)
    piv_t = [_pt(df_t, idx, val, kind, "1d") for idx, val, kind in tri_pts]
    _, pats_t = detect_classic_patterns(df_t, atr_t, piv_t, "1d")
    at = [p for p in pats_t if p["pattern_type"] == "ascending_triangle"]
    assert at and at[0]["invalidated"] is True and at[0]["status"] == "invalidated"


def test_invalidated_pattern_excluded_from_symbol_total_score() -> None:
    """End-to-end analyze_symbol ensures invalidated pattern lines contribute 0 to total_score."""
    closes = (
        [100.0 + i * 2.0 for i in range(25)]
        + [148.0, 145.0, 142.0, 138.0, 134.0, 130.0]
        + [131.5, 133.0, 135.0, 136.0]
        + [134.5, 133.0, 131.5, 130.2]
        + [131.0, 130.5, 128.0, 127.0, 126.5]
    )
    df_1d = _make_ohlcv(closes, spread=0.3, freq="1D")
    settings = load_settings()
    res = analyze_symbol(
        {"symbol": "TEST_INV", "name": "TestInvalidated", "exchange": "sh", "category": "测试"},
        {"1d": df_1d},
        settings,
    )
    tf_1d = res["timeframes"]["1d"]
    for lv in tf_1d["key_levels"]:
        if lv.get("invalidated") is True:
            assert lv["counted_in_score"] is False
            assert lv["score"] == 0.0
    for item in res["triggered_structures"]:
        assert "（已失效）" not in item["label"]
