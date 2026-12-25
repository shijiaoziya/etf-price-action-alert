"""Gate 1: Data quality, canonical schema, and cross-timeframe reconciliation invariants."""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.data.boards import load_board_universe
from src.data.cleaner import CANONICAL_COLUMNS, FLOAT_COLS, load_ohlcv, validate_ohlcv
from src.pipeline.run_daily import (
    _compute_norm_flow,
    _rank_by_score,
    compute_sector_flow_signals,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
UNIVERSE_PATH = ROOT_DIR / "config" / "etf_universe.json"
CACHE_DIR = ROOT_DIR / "data" / "cache"

EXPECTED_CATEGORY_KEYS = {"行业", "宽基策略", "跨境", "商品"}


@pytest.fixture(scope="module")
def universe() -> list[dict[str, str]]:
    assert UNIVERSE_PATH.exists(), f"Missing {UNIVERSE_PATH}"
    with UNIVERSE_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    assert isinstance(data, list)
    return data


PRUNED_18_ETFS = {
    "510770", "562530", "159822", "512750", "159391", "561200", "510020", "510990", "561690", "512530", "159623",
    "515110", "512950", "562850", "515750", "561130", "563210", "517180",
}


def test_universe_count_uniqueness_and_categories(universe: list[dict[str, str]]) -> None:
    """Universe must contain exactly 102 unique valid A-share ETFs with exact category counts."""
    expected_etf_count = len(universe)
    assert expected_etf_count == 102, f"Expected 102 ETFs, got {expected_etf_count}"

    symbols = [item["symbol"] for item in universe]
    assert not (set(symbols) & PRUNED_18_ETFS), f"Pruned ETFs still in universe: {set(symbols) & PRUNED_18_ETFS}"

    extra_path = ROOT_DIR / "config" / "etf_extra_universe.json"
    extra_data = json.loads(extra_path.read_text(encoding="utf-8"))
    extra_syms = {item["symbol"] for item in extra_data}
    assert PRUNED_18_ETFS <= extra_syms, f"Pruned ETFs missing from extra universe: {PRUNED_18_ETFS - extra_syms}"
    assert not (set(symbols) & extra_syms), f"Overlap between universe and extra universe: {set(symbols) & extra_syms}"
    dupes = [sym for sym, cnt in Counter(symbols).items() if cnt > 1]
    assert not dupes, f"Duplicate symbols in universe: {dupes}"

    cat_counts = Counter(item["category"] for item in universe)
    assert set(cat_counts.keys()) == EXPECTED_CATEGORY_KEYS, (
        f"Category keys mismatch: got {set(cat_counts.keys())}, expected {EXPECTED_CATEGORY_KEYS}"
    )
    assert all(cat_counts[k] >= 4 for k in EXPECTED_CATEGORY_KEYS), (
        f"Each category must have >= 4 ETFs, got {dict(cat_counts)}"
    )
    assert cat_counts["行业"] > max(cat_counts["宽基策略"], cat_counts["跨境"], cat_counts["商品"]), (
        f"Sector ('行业') must be the largest category, got {dict(cat_counts)}"
    )

    invalid_items: list[str] = []
    for item in universe:
        sym = str(item.get("symbol", ""))
        exch = item.get("exchange", "")
        name = str(item.get("name", "")).strip()
        sub_cat = str(item.get("sub_category", "")).strip()
        # A-share ETFs on SH/SZ are 6-digit codes typically starting with 51/52/56/58 (SH) or 15/16 (SZ)
        if not (len(sym) == 6 and sym.isdigit()):
            invalid_items.append(f"{sym}: invalid 6-digit code")
        if exch not in ("sh", "sz"):
            invalid_items.append(f"{sym}: invalid exchange {exch!r}")
        if exch == "sh" and not sym.startswith(("51", "52", "56", "58")):
            invalid_items.append(f"{sym}: unexpected SH ETF prefix")
        if exch == "sz" and not sym.startswith(("15", "16")):
            invalid_items.append(f"{sym}: unexpected SZ ETF prefix")
        if not name or not sub_cat:
            invalid_items.append(f"{sym}: empty name or sub_category")

    assert not invalid_items, f"Invalid ETF entries: {invalid_items}"


def test_all_360_parquet_files_canonical_and_ohlc_valid(universe: list[dict[str, str]]) -> None:
    """All 120 x 3 timeframes must exist as parquet and pass ml4t-validate-data invariants."""
    failures: list[str] = []

    for item in universe:
        sym = item["symbol"]
        for tf in ("1d", "1w", "1h"):
            parquet_path = CACHE_DIR / tf / f"{sym}.parquet"
            if not parquet_path.exists():
                failures.append(f"{sym} [{tf}]: missing parquet file {parquet_path}")
                continue

            df = load_ohlcv(sym, tf, cache_dir=CACHE_DIR)
            if df is None or df.empty:
                failures.append(f"{sym} [{tf}]: empty DataFrame")
                continue

            try:
                validate_ohlcv(df, sym, tf)
            except Exception as exc:
                failures.append(f"{sym} [{tf}]: validate_ohlcv failed: {exc}")
                continue

            if list(df.columns) != CANONICAL_COLUMNS:
                failures.append(f"{sym} [{tf}]: columns {list(df.columns)} != {CANONICAL_COLUMNS}")
            if df.isna().any().any():
                failures.append(f"{sym} [{tf}]: contains NaN values")
            if not (df["symbol"].astype(str) == sym).all():
                failures.append(f"{sym} [{tf}]: mismatched symbol column values")
            for col in FLOAT_COLS:
                if df[col].dtype != np.float64:
                    failures.append(f"{sym} [{tf}]: {col} dtype is {df[col].dtype}")
            if not (df["high"] >= df["low"]).all():
                failures.append(f"{sym} [{tf}]: high < low")
            if not ((df["open"] >= df["low"]) & (df["open"] <= df["high"])).all():
                failures.append(f"{sym} [{tf}]: open outside [low, high]")
            if not ((df["close"] >= df["low"]) & (df["close"] <= df["high"])).all():
                failures.append(f"{sym} [{tf}]: close outside [low, high]")

    assert not failures, "Parquet validation failures:\n" + "\n".join(failures[:30])


def test_no_residual_split_or_dividend_jumps(universe: list[dict[str, str]]) -> None:
    """No unadjusted split/dividend jumps: |daily return| > 40% with volume ratio < 3.0."""
    anomalies: list[str] = []

    for item in universe:
        sym = item["symbol"]
        df = load_ohlcv(sym, "1d", cache_dir=CACHE_DIR)
        assert df is not None and len(df) > 1, f"{sym} [1d]: missing or too short"

        ret = df["close"].pct_change().abs()
        vol_ma20 = df["volume"].rolling(20, min_periods=5).mean().shift(1)
        vol_ratio = df["volume"] / vol_ma20

        mask = (ret > 0.40) & (vol_ratio < 3.0)
        if mask.any():
            for idx in df.index[mask]:
                ts = df.loc[idx, "timestamp"].strftime("%Y-%m-%d")
                anomalies.append(
                    f"{sym} [1d] {ts}: abs_ret={ret.loc[idx]:.2%}, vol_ratio={vol_ratio.loc[idx]:.2f}"
                )

    assert not anomalies, "Residual split/dividend jump anomalies:\n" + "\n".join(anomalies)


def test_history_depth_and_latest_date_alignment(universe: list[dict[str, str]]) -> None:
    """Check 1h >= 250 bars, 1d >= 60 bars, and unified latest 1d/1h trading date."""
    depth_failures: list[str] = []
    latest_1d_dates: dict[str, pd.Timestamp] = {}
    latest_1h_dates: dict[str, pd.Timestamp] = {}

    for item in universe:
        sym = item["symbol"]
        df_1d = load_ohlcv(sym, "1d", cache_dir=CACHE_DIR)
        df_1h = load_ohlcv(sym, "1h", cache_dir=CACHE_DIR)
        assert df_1d is not None and not df_1d.empty
        assert df_1h is not None and not df_1h.empty

        if len(df_1h) < 250:
            depth_failures.append(f"{sym} [1h]: only {len(df_1h)} bars (< 250)")

        if len(df_1d) < 60:
            depth_failures.append(f"{sym} [1d]: only {len(df_1d)} bars (< 60)")

        latest_1d_dates[sym] = df_1d["timestamp"].iloc[-1].normalize()
        latest_1h_dates[sym] = df_1h["timestamp"].iloc[-1].normalize()

    assert not depth_failures, "History depth failures:\n" + "\n".join(depth_failures)

    unique_1d_latest = set(latest_1d_dates.values())
    assert len(unique_1d_latest) == 1, (
        f"Latest 1d trading day not aligned across 120 ETFs: "
        f"{ {k: v.strftime('%Y-%m-%d') for k, v in latest_1d_dates.items() if v != max(unique_1d_latest)} }"
    )

    expected_latest = next(iter(unique_1d_latest))
    misaligned_1h = {
        sym: dt.strftime("%Y-%m-%d")
        for sym, dt in latest_1h_dates.items()
        if dt != expected_latest
    }
    assert not misaligned_1h, (
        f"Latest 1h trading day misaligned vs 1d ({expected_latest.strftime('%Y-%m-%d')}): {misaligned_1h}"
    )


def test_cross_timeframe_weekly_daily_reconciliation(universe: list[dict[str, str]]) -> None:
    """1w close must match corresponding week-end 1d close within <= 1.5%."""
    mismatches: list[str] = []

    for item in universe:
        sym = item["symbol"]
        df_1d = load_ohlcv(sym, "1d", cache_dir=CACHE_DIR)
        df_1w = load_ohlcv(sym, "1w", cache_dir=CACHE_DIR)
        assert df_1d is not None and df_1w is not None

        d1 = df_1d.copy()
        d1["week"] = d1["timestamp"].dt.to_period("W-FRI")
        d1_week_end = d1.groupby("week", sort=True)["close"].last()

        w1 = df_1w.copy()
        w1["week"] = w1["timestamp"].dt.to_period("W-FRI")
        w1_week_end = w1.groupby("week", sort=True)["close"].last()

        common_weeks = d1_week_end.index.intersection(w1_week_end.index)
        assert len(common_weeks) > 0, f"{sym}: no overlapping weeks between 1d and 1w"

        rel_err = (w1_week_end.loc[common_weeks] - d1_week_end.loc[common_weeks]).abs() / d1_week_end.loc[common_weeks]
        bad = rel_err[rel_err > 0.015]
        if not bad.empty:
            worst_wk = bad.idxmax()
            mismatches.append(
                f"{sym}: {len(bad)} weeks > 1.5% (worst={worst_wk}, err={bad.loc[worst_wk]:.2%}, "
                f"1w={w1_week_end.loc[worst_wk]:.4f}, 1d={d1_week_end.loc[worst_wk]:.4f})"
            )

    assert not mismatches, "1w vs 1d weekly close reconciliation failures:\n" + "\n".join(mismatches[:30])


def test_cross_timeframe_hourly_daily_latest_reconciliation(universe: list[dict[str, str]]) -> None:
    """Latest 1h close must match latest 1d hfq close within <= 0.5%."""
    mismatches: list[str] = []

    for item in universe:
        sym = item["symbol"]
        df_1d = load_ohlcv(sym, "1d", cache_dir=CACHE_DIR)
        df_1h = load_ohlcv(sym, "1h", cache_dir=CACHE_DIR)
        assert df_1d is not None and df_1h is not None

        latest_1d_close = float(df_1d["close"].iloc[-1])
        latest_1h_close = float(df_1h["close"].iloc[-1])
        rel_err = abs(latest_1h_close - latest_1d_close) / latest_1d_close
        if rel_err > 0.005:
            mismatches.append(
                f"{sym}: 1h_close={latest_1h_close:.4f} vs 1d_close={latest_1d_close:.4f} (err={rel_err:.2%})"
            )

    assert not mismatches, "1h vs 1d latest close reconciliation failures:\n" + "\n".join(mismatches)


def test_universe_low_correlation(universe: list[dict[str, str]]) -> None:
    """Pairwise daily return correlation across all 120 ETFs must have 0 pairs with corr >= 0.94."""
    ret_series: dict[str, pd.Series] = {}
    for item in universe:
        sym = item["symbol"]
        df_1d = load_ohlcv(sym, "1d", cache_dir=CACHE_DIR)
        assert df_1d is not None and len(df_1d) >= 60, f"{sym} [1d]: insufficient data"
        s = df_1d.set_index(pd.to_datetime(df_1d["timestamp"]).dt.tz_localize(None).dt.normalize())["close"]
        ret_series[sym] = s.pct_change().dropna()

    ret_df = pd.DataFrame(ret_series).tail(250)
    corr_mat = ret_df.corr(min_periods=30)
    syms = list(corr_mat.columns)
    mat = corr_mat.to_numpy(dtype=np.float64)

    high_pairs: list[str] = []
    iu, ju = np.triu_indices(len(syms), k=1)
    for i, j in zip(iu, ju):
        c = mat[i, j]
        if np.isfinite(c) and c >= 0.94:
            high_pairs.append(f"{syms[i]}-{syms[j]}={c:.4f}")

    assert not high_pairs, f"Found {len(high_pairs)} ETF pairs with corr >= 0.94: {high_pairs[:20]}"


def test_sector_and_index_boards_valid(universe: list[dict[str, str]]) -> None:
    """Verify sector (90 THS, no 1h) and index (31) parquet caches pass validate_ohlcv and latest_report boards are sorted."""
    sector_items = load_board_universe("sector")
    index_items = load_board_universe("index")
    assert len(sector_items) == 90, f"Expected 90 sectors, got {len(sector_items)}"
    assert all(it.get("source") == "ths" for it in sector_items), "All 90 sectors must have source=='ths'"
    assert len(index_items) == 31, f"Expected 31 indices, got {len(index_items)}"

    failures: list[str] = []
    for item in sector_items + index_items:
        item_id = item["id"]
        for tf in ("1d", "1w", "1h"):
            parquet_path = CACHE_DIR / tf / f"{item_id}.parquet"
            if not parquet_path.exists():
                if tf == "1h" and (item.get("allow_empty_1h") or item.get("source") == "ths"):
                    continue
                failures.append(f"{item_id} [{tf}]: missing parquet file {parquet_path}")
                continue
            df = load_ohlcv(item_id, tf, cache_dir=CACHE_DIR)
            if df is None or df.empty:
                failures.append(f"{item_id} [{tf}]: empty DataFrame")
                continue
            try:
                validate_ohlcv(df, item_id, tf)
            except Exception as exc:
                failures.append(f"{item_id} [{tf}]: validate_ohlcv failed: {exc}")

    assert not failures, "Sector/Index parquet validation failures:\n" + "\n".join(failures[:30])

    report_path = ROOT_DIR / "web" / "data" / "latest_report.json"
    assert report_path.exists(), f"Missing {report_path}"
    with report_path.open("r", encoding="utf-8") as f:
        report = json.load(f)

    boards = report.get("boards")
    assert isinstance(boards, dict), "latest_report.json missing 'boards' dict"
    assert {"etf", "sector", "index"} <= set(boards.keys())
    expected_etf_count = len(universe)
    assert len(boards["etf"]) == expected_etf_count
    assert len(boards["sector"]) == 90
    assert len(boards["index"]) == 31

    for b_name in ("etf", "sector", "index"):
        scores = [item["total_score"] for item in boards[b_name]]
        assert all(a >= b for a, b in zip(scores, scores[1:])), (
            f"Board '{b_name}' is not sorted descending by total_score"
        )


def test_web_data_artifacts_bundles_extra_and_history_1d(universe: list[dict[str, str]]) -> None:
    """Verify latest_report < 400KB, compact_v1 bundles, 0-money/0-overlap extra index, and history_1d ordering."""
    data_dir = ROOT_DIR / "web" / "data"

    # 1. latest_report.json < 400 KB (120 ETF + 90 THS sector + 31 index)
    report_path = data_dir / "latest_report.json"
    assert report_path.exists(), f"Missing {report_path}"
    report_size = report_path.stat().st_size
    assert report_size < 400 * 1024, f"latest_report.json too large: {report_size} bytes (>= 400 KB)"

    def _validate_compact_vp(vp: object, ctx: str) -> None:
        assert isinstance(vp, dict), f"{ctx}: vp must be dict"
        assert vp.get("bins_format") == "tuple3", f"{ctx}: bins_format != 'tuple3'"
        bins = vp.get("bins")
        assert isinstance(bins, list), f"{ctx}: bins must be list"
        for idx, b in enumerate(bins):
            assert isinstance(b, list) and len(b) == 3, f"{ctx}: bin[{idx}] not 3-tuple: {b!r}"
            low, high, pct = b
            for val in (low, high, pct):
                assert isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val), (
                    f"{ctx}: bin[{idx}] non-finite value {b!r}"
                )
            assert low <= high, f"{ctx}: bin[{idx}] low > high ({low} > {high})"
            assert 0.0 <= pct <= 1.0, f"{ctx}: bin[{idx}] pct out of [0, 1]: {pct}"

    # 2. bundle_{etf,sector,index}.json compact_v1 validation
    expected_etf_count = len(universe)
    expected_counts = {"etf": expected_etf_count, "sector": 90, "index": 31}
    bundle_1d_map: dict[str, dict] = {}
    for b_name, exp_cnt in expected_counts.items():
        bundle_path = data_dir / f"bundle_{b_name}.json"
        assert bundle_path.exists(), f"Missing {bundle_path}"
        with bundle_path.open("r", encoding="utf-8") as f:
            bundle = json.load(f)
        assert bundle.get("format") == "compact_v1", f"{bundle_path.name}: format != compact_v1"
        assert bundle.get("board") == b_name
        syms_map = bundle.get("symbols")
        assert isinstance(syms_map, dict)
        assert bundle.get("count") == len(syms_map) == exp_cnt
        for sym_id, payload in syms_map.items():
            assert "confluence_clusters" not in payload, f"{b_name}:{sym_id} still has confluence_clusters"
            if payload.get("shared_vp") is not None:
                _validate_compact_vp(payload["shared_vp"], f"{b_name}:{sym_id}.shared_vp")
            tfs = payload.get("timeframes", {})
            assert isinstance(tfs, dict) and len(tfs) >= 1, f"{b_name}:{sym_id} missing timeframes"
            for tf_name, tf_obj in tfs.items():
                assert "swings" not in tf_obj, f"{b_name}:{sym_id}[{tf_name}] still has swings"
                if tf_obj.get("volume_profile") is not None:
                    _validate_compact_vp(tf_obj["volume_profile"], f"{b_name}:{sym_id}[{tf_name}].volume_profile")
                bars = tf_obj.get("bars", [])
                if bars:
                    assert isinstance(bars[0], list) and len(bars[0]) == 6, (
                        f"{b_name}:{sym_id}[{tf_name}] bars not compact_v1 6-tuple"
                    )
            if "1d" in tfs:
                bundle_1d_map[sym_id] = tfs["1d"]

    # 3. etf_extra_index.json: 0 money-market funds and 0 overlap with 120 in-pool ETFs
    extra_index_path = data_dir / "etf_extra_index.json"
    assert extra_index_path.exists(), f"Missing {extra_index_path}"
    with extra_index_path.open("r", encoding="utf-8") as f:
        extra_idx = json.load(f)
    extra_items = extra_idx.get("items", [])
    assert extra_idx.get("count") == len(extra_items)
    assert len(extra_items) > 0, "etf_extra_index.json should contain out-of-pool ETFs"

    in_pool_syms = {item["symbol"] for item in universe}
    money_keywords = ("货币", "现金", "添益", "日利", "快线", "保证金", "理财")
    money_hits: list[str] = []
    overlap_hits: list[str] = []
    for it in extra_items:
        sym = str(it.get("symbol", ""))
        name = str(it.get("name", ""))
        assert it.get("in_pool") is False, f"Extra ETF {sym} must have in_pool=False"
        if sym in in_pool_syms:
            overlap_hits.append(sym)
        if sym.startswith("511") or any(kw in name for kw in money_keywords):
            money_hits.append(f"{sym}:{name}")
    assert not overlap_hits, f"etf_extra_index overlaps with 120 universe: {overlap_hits}"
    assert not money_hits, f"etf_extra_index contains money-market ETFs: {money_hits}"

    # 4. history_1d/*.json: strictly older than main symbol's first 1d bar and zero timestamp overlap
    history_dir = data_dir / "history_1d"
    symbols_dir = data_dir / "symbols"
    symbols_extra_dir = data_dir / "symbols_extra"
    assert history_dir.exists(), f"Missing {history_dir}"
    hist_files = sorted(history_dir.glob("*.json"))
    assert len(hist_files) > 0, "Expected non-empty history_1d/*.json"

    for h_path in hist_files:
        with h_path.open("r", encoding="utf-8") as f:
            hist_bars = json.load(f)
        assert isinstance(hist_bars, list) and len(hist_bars) > 0, f"Empty history file {h_path.name}"
        assert isinstance(hist_bars[0], list) and len(hist_bars[0]) == 6, (
            f"{h_path.name}: history_1d bars not 6-tuple"
        )
        hist_dates = [str(row[0]) for row in hist_bars]
        assert all(a < b for a, b in zip(hist_dates, hist_dates[1:])), (
            f"{h_path.name}: history_1d dates not strictly increasing"
        )

        main_path = symbols_dir / h_path.name
        if not main_path.exists():
            main_path = symbols_extra_dir / h_path.name
        if main_path.exists():
            with main_path.open("r", encoding="utf-8") as f:
                main_data = json.load(f)
            d1_obj = main_data.get("timeframes", {}).get("1d", {})
            d1_bars = d1_obj.get("bars", [])
            assert len(d1_bars) == 400, f"{main_path.name}: expected 400 recent 1d bars, got {len(d1_bars)}"
            assert d1_obj.get("has_older_1d") is True, f"{main_path.name}: missing has_older_1d=True"
            assert len(hist_bars) + len(d1_bars) == d1_obj.get("total_1d_bars"), (
                f"{main_path.name}: history({len(hist_bars)}) + main({len(d1_bars)}) != total_1d_bars({d1_obj.get('total_1d_bars')})"
            )
            main_dates = [str(row[0] if isinstance(row, list) else row["time"]) for row in d1_bars]
            combined_dates = hist_dates + main_dates
            assert all(a < b for a, b in zip(combined_dates, combined_dates[1:])), (
                f"{h_path.name}: concatenated history_1d + main 400 bars not strictly increasing"
            )

        sym_id = h_path.stem
        if sym_id in bundle_1d_map:
            b_d1 = bundle_1d_map[sym_id]
            b_bars = b_d1.get("bars", [])
            assert len(b_bars) == 400, f"bundle:{sym_id}: expected 400 recent 1d bars, got {len(b_bars)}"
            assert len(hist_bars) + len(b_bars) == b_d1.get("total_1d_bars"), (
                f"bundle:{sym_id}: history + bundle 1d != total_1d_bars"
            )
            b_dates = [str(row[0]) for row in b_bars]
            assert hist_dates[-1] < b_dates[0], (
                f"bundle:{sym_id}: history_1d last={hist_dates[-1]} >= bundle first={b_dates[0]}"
            )


def _median_gap_days(dates: list[str] | pd.Series) -> float:
    ts = pd.to_datetime(dates)
    if isinstance(ts, pd.Series):
        ts = ts.dt.tz_localize(None).dt.normalize()
    diffs = pd.Series(ts).diff().dropna().dt.total_seconds() / 86400.0
    assert len(diffs) > 0, "Insufficient timestamps to compute median gap"
    return float(diffs.median())


def test_all_boards_daily_and_weekly_granularity_valid(universe: list[dict[str, str]]) -> None:
    """Verify 1d median gap <= 4.0d, 1w in [5.0, 10.0]d across all boards, and 1M in [25.0, 35.0]d in bundle_index."""
    sector_items = load_board_universe("sector")
    index_items = load_board_universe("index")
    all_ids = [item["symbol"] for item in universe] + [item["id"] for item in sector_items + index_items]

    bad_gaps: list[str] = []
    for sym_id in all_ids:
        df_1d = load_ohlcv(sym_id, "1d", cache_dir=CACHE_DIR)
        df_1w = load_ohlcv(sym_id, "1w", cache_dir=CACHE_DIR)
        assert df_1d is not None and len(df_1d) >= 30, f"{sym_id} [1d]: missing or too short"
        assert df_1w is not None and len(df_1w) >= 10, f"{sym_id} [1w]: missing or too short"

        gap_1d = _median_gap_days(df_1d["timestamp"])
        gap_1w = _median_gap_days(df_1w["timestamp"])
        if gap_1d > 4.0:
            bad_gaps.append(f"{sym_id} [1d cache]: median_gap={gap_1d:.2f}d (> 4.0d)")
        if not (5.0 <= gap_1w <= 10.0):
            bad_gaps.append(f"{sym_id} [1w cache]: median_gap={gap_1w:.2f}d (not in [5.0, 10.0])")

    bundle_index_path = ROOT_DIR / "web" / "data" / "bundle_index.json"
    assert bundle_index_path.exists(), f"Missing {bundle_index_path}"
    with bundle_index_path.open("r", encoding="utf-8") as f:
        bundle_index = json.load(f)
    idx_syms = bundle_index.get("symbols", {})
    assert len(idx_syms) == 31, f"Expected 31 indices in bundle_index.json, got {len(idx_syms)}"

    for idx_id, payload in idx_syms.items():
        tfs = payload.get("timeframes", {})
        for tf_name, lo, hi in (("1d", 0.0, 4.0), ("1w", 5.0, 10.0), ("1M", 25.0, 35.0)):
            bars = tfs.get(tf_name, {}).get("bars", [])
            assert len(bars) >= 5, f"bundle_index:{idx_id} [{tf_name}]: too few bars ({len(bars)})"
            dates = [str(row[0]) for row in bars]
            gap = _median_gap_days(dates)
            if not (lo <= gap <= hi):
                bad_gaps.append(f"bundle_index:{idx_id} [{tf_name}]: median_gap={gap:.2f}d (not in [{lo}, {hi}])")

    assert not bad_gaps, "Timeframe granularity anomalies:\n" + "\n".join(bad_gaps)


def test_sector_universe_low_correlation() -> None:
    """Verify 90-THS-sector universe matches latest_report and dedup_keep==True subset has 0 pairs with corr >= 0.92."""
    sector_items = load_board_universe("sector")
    assert len(sector_items) == 90, f"Expected 90 sectors in sector_universe.json, got {len(sector_items)}"
    assert all(it.get("source") == "ths" for it in sector_items), "All 90 sectors must have source=='ths'"

    report_path = ROOT_DIR / "web" / "data" / "latest_report.json"
    with report_path.open("r", encoding="utf-8") as f:
        report = json.load(f)
    report_sectors = report.get("boards", {}).get("sector", [])
    assert len(report_sectors) == 90, f"Expected 90 sectors in latest_report.json, got {len(report_sectors)}"
    assert {it["id"] for it in sector_items} == {it["id"] for it in report_sectors}

    dedup_items = [item for item in sector_items if item.get("dedup_keep") is True]
    assert 0 < len(dedup_items) < 90, f"Expected non-empty dedup_keep==True subset (< 90), got {len(dedup_items)}"

    ret_series: dict[str, pd.Series] = {}
    for item in dedup_items:
        sec_id = item["id"]
        df_1d = load_ohlcv(sec_id, "1d", cache_dir=CACHE_DIR)
        assert df_1d is not None and len(df_1d) >= 120, f"{sec_id} [1d]: insufficient data"
        s = df_1d.set_index(pd.to_datetime(df_1d["timestamp"]).dt.tz_localize(None).dt.normalize())["close"]
        ret_series[sec_id] = s.pct_change().dropna()

    ret_df = pd.DataFrame(ret_series).tail(500)
    corr_mat = ret_df.corr(min_periods=60)
    ids = list(corr_mat.columns)
    mat = corr_mat.to_numpy(dtype=np.float64)

    high_pairs: list[str] = []
    iu, ju = np.triu_indices(len(ids), k=1)
    for i, j in zip(iu, ju):
        c = mat[i, j]
        if np.isfinite(c) and c >= 0.92:
            high_pairs.append(f"{ids[i]}-{ids[j]}={c:.4f}")

    assert not high_pairs, f"Found {len(high_pairs)} dedup_keep==True sector pairs with corr >= 0.92: {high_pairs[:20]}"


def test_sector_and_index_best_etf_attached() -> None:
    """Verify every sector (90 THS) and index (31) has valid best_etf, plus THS fund_flow & has_1h==False."""
    data_dir = ROOT_DIR / "web" / "data"
    with (data_dir / "latest_report.json").open("r", encoding="utf-8") as f:
        report = json.load(f)

    symbols_dir = data_dir / "symbols"
    symbols_extra_dir = data_dir / "symbols_extra"
    required_flow_keys = (
        "net_1d",
        "net_3d",
        "net_5d",
        "net_10d",
        "net_20d",
        "norm_flow",
        "norm_inflow_rank",
        "norm_outflow_rank",
        "sigma_60d",
        "norm_ret_1d",
        "norm_chg_rank",
    )

    for b_name, exp_cnt in (("sector", 90), ("index", 31)):
        items = report.get("boards", {}).get(b_name, [])
        assert len(items) == exp_cnt, f"latest_report[{b_name}] count={len(items)} != {exp_cnt}"

        with (data_dir / f"bundle_{b_name}.json").open("r", encoding="utf-8") as f:
            bundle_syms = json.load(f).get("symbols", {})
        assert len(bundle_syms) == exp_cnt

        for it in items:
            item_id = it["id"]
            best = it.get("best_etf")
            assert isinstance(best, dict), f"{b_name}:{item_id} missing best_etf in latest_report"
            for key in ("id", "code", "name"):
                assert isinstance(best.get(key), str) and best[key].strip(), (
                    f"{b_name}:{item_id} best_etf missing {key}"
                )
            corr = best.get("corr")
            min_corr = 0.3 if b_name == "sector" else 0.15
            assert isinstance(corr, (int, float)) and not isinstance(corr, bool) and min_corr < corr <= 1.0, (
                f"{b_name}:{item_id} best_etf invalid corr={corr!r}"
            )
            etf_id = best["id"]
            assert (symbols_dir / f"{etf_id}.json").exists() or (symbols_extra_dir / f"{etf_id}.json").exists(), (
                f"{b_name}:{item_id} best_etf target {etf_id}.json missing in symbols/ and symbols_extra/"
            )
            assert bundle_syms.get(item_id, {}).get("best_etf") == best, (
                f"{b_name}:{item_id} bundle_{b_name}.json best_etf mismatch"
            )

            if b_name == "sector":
                assert item_id.startswith("sec_ths"), f"Expected sec_ths* id, got {item_id}"
                assert it.get("has_1h") is False, f"{item_id}: expected has_1h==False"
                ff = it.get("fund_flow")
                assert isinstance(ff, dict), f"{item_id}: missing fund_flow dict"
                for fk in required_flow_keys:
                    fv = ff.get(fk)
                    assert isinstance(fv, (int, float)) and not isinstance(fv, bool) and math.isfinite(fv), (
                        f"{item_id}: invalid fund_flow[{fk!r}]={fv!r}"
                    )
                assert float(ff["sigma_60d"]) >= 0.3, f"{item_id}: sigma_60d={ff['sigma_60d']} < 0.3"
                assert -1.0 <= float(ff["norm_flow"]) <= 1.0, (
                    f"{item_id}: norm_flow={ff['norm_flow']} out of [-1.0, 1.0]"
                )
                for rk in ("norm_inflow_rank", "norm_outflow_rank", "norm_chg_rank"):
                    assert 1 <= int(ff[rk]) <= 90, f"{item_id}: {rk}={ff[rk]} out of [1, 90]"
                sym_path = symbols_dir / f"{item_id}.json"
                assert sym_path.exists(), f"Missing {sym_path}"
                with sym_path.open("r", encoding="utf-8") as sf:
                    sym_data = json.load(sf)
                assert sym_data.get("has_1h") is False, f"{sym_path.name}: expected has_1h==False"
                assert "1h" not in sym_data.get("timeframes", {}), (
                    f"{sym_path.name}: THS sector timeframes must not contain '1h'"
                )


def test_exported_241_symbols_scoring_invariants(universe: list[dict[str, str]]) -> None:
    """Validate 6-tier scoring schema, descending order, and anti-spam caps across all exported web/data/symbols/*.json."""
    expected_etf_count = len(universe)
    expected_total_count = expected_etf_count + 90 + 31
    symbols_dir = ROOT_DIR / "web" / "data" / "symbols"
    sym_files = sorted(symbols_dir.glob("*.json"))
    assert len(sym_files) == expected_total_count, (
        f"Expected {expected_total_count} exported symbol JSONs ({expected_etf_count} ETF + 90 THS sector + 31 index), got {len(sym_files)}"
    )

    expected_score_keys = {"1M", "1w", "1d", "1h", "total"}
    for fpath in sym_files:
        with fpath.open("r", encoding="utf-8") as f:
            data = json.load(f)

        scores = data.get("scores")
        assert isinstance(scores, dict) and set(scores.keys()) == expected_score_keys, (
            f"{fpath.name}: invalid scores keys {scores!r}"
        )
        for k, v in scores.items():
            assert isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0.0, (
                f"{fpath.name}: invalid scores[{k!r}]={v!r}"
            )

        expected_total = round(float(scores["1w"]) + float(scores["1d"]), 2)
        assert float(scores["total"]) == pytest.approx(expected_total, abs=1e-6), (
            f"{fpath.name}: scores.total={scores['total']} != {expected_total}"
        )
        assert float(data.get("total_score", -1.0)) == pytest.approx(expected_total, abs=1e-6), (
            f"{fpath.name}: total_score={data.get('total_score')} != {expected_total}"
        )

        trig = data.get("triggered_structures")
        assert isinstance(trig, list), f"{fpath.name}: triggered_structures must be list"
        assert all(float(a["score"]) >= float(b["score"]) for a, b in zip(trig, trig[1:])), (
            f"{fpath.name}: triggered_structures not sorted descending by score"
        )

        climax_anchors = 0
        vp_poc_tfs: list[str] = []
        fib_by_tf: dict[str, int] = {}
        ma_by_tf: dict[str, list[float]] = {}

        for idx, item in enumerate(trig):
            for req_key in ("id", "timeframe", "label", "reason"):
                val = item.get(req_key)
                assert isinstance(val, str) and val.strip(), (
                    f"{fpath.name}: triggered_structures[{idx}] empty/missing {req_key}"
                )
            sc = item.get("score")
            assert isinstance(sc, (int, float)) and not isinstance(sc, bool) and math.isfinite(sc) and sc > 0.0, (
                f"{fpath.name}: triggered_structures[{idx}] invalid score={sc!r}"
            )

            tf = item["timeframe"]
            itype = str(item.get("type", ""))
            if itype == "climax_anchor":
                climax_anchors += 1
            elif itype == "vp_poc":
                vp_poc_tfs.append(tf)
            elif itype.startswith("fib_"):
                fib_by_tf[tf] = fib_by_tf.get(tf, 0) + 1
            elif itype.startswith("ma_"):
                ma_by_tf.setdefault(tf, []).append(float(sc))

        assert climax_anchors <= 2, f"{fpath.name}: climax_anchor count={climax_anchors} > 2"
        assert sum(1 for item in trig if item.get("type") == "consolidation_zone") == 0, (
            f"{fpath.name}: consolidation_zone must not appear in triggered_structures"
        )
        assert all(tf == "1w" for tf in vp_poc_tfs) and len(vp_poc_tfs) <= 1, (
            f"{fpath.name}: invalid vp_poc timeframes {vp_poc_tfs}"
        )
        for tf, cnt in fib_by_tf.items():
            assert cnt <= 1, f"{fpath.name} [{tf}]: fib_* count={cnt} > 1"
        for tf, ma_scores in ma_by_tf.items():
            assert len(ma_scores) <= 2, f"{fpath.name} [{tf}]: ma_* count={len(ma_scores)} > 2"
            assert sum(ma_scores) <= 2.0 + 1e-9, f"{fpath.name} [{tf}]: ma_* sum={sum(ma_scores)} > 2.0"


def _make_neutral_90_latest(
    change_pct: float = 0.5,
    sigma_60d: float = 1.0,
) -> dict[str, dict[str, float | int]]:
    """Build 90 neutral sector flow records so top25 == 22 and top30 == 27."""
    return {
        f"88{i:04d}": {
            "net_1d": 0.0,
            "inflow_1d": 100.0,
            "outflow_1d": 100.0,
            "change_pct": change_pct,
            "sigma_60d": sigma_60d,
        }
        for i in range(1, 91)
    }


def test_compute_sector_flow_signals_rules_and_exclusion() -> None:
    """Verify double normalization, single-day & 5-day (sqrt(N)) rules, and strict mutual exclusion."""
    # --- 1. Flow normalization: small turnover high ratio > large turnover low ratio ---
    small_nf = _compute_norm_flow(3.0, 18.0, 15.0)  # +3 / 33 = +9.09%
    large_nf = _compute_norm_flow(10.0, 505.0, 495.0)  # +10 / 1000 = +1.00%
    assert small_nf == pytest.approx(3.0 / 33.0, rel=1e-6)
    assert large_nf == pytest.approx(0.01, rel=1e-6)
    assert small_nf > large_nf

    latest_flow = _make_neutral_90_latest(change_pct=1.0, sigma_60d=1.0)
    # Place 21 sectors with +5% norm_flow (ranks 1..21) so small_nf (+9.09%) is rank 1 <= 22,
    # while large_nf (+1.0%) is rank 23 > 22.
    for i in range(10, 31):
        latest_flow[f"88{i:04d}"] = {
            "net_1d": 5.0,
            "inflow_1d": 52.5,
            "outflow_1d": 47.5,  # norm_flow = +0.05
            "change_pct": 1.2,
            "sigma_60d": 1.0,
        }
    latest_flow["880001"] = {
        "net_1d": 3.0,
        "inflow_1d": 18.0,
        "outflow_1d": 15.0,  # +9.09% -> norm_inflow_rank == 1 <= 22
        "change_pct": 0.4,
        "sigma_60d": 1.0,  # +0.4sigma -> norm_chg_rank > 45
    }
    latest_flow["880002"] = {
        "net_1d": 10.0,
        "inflow_1d": 505.0,
        "outflow_1d": 495.0,  # +1.00% -> norm_inflow_rank == 23 > 22
        "change_pct": 0.4,
        "sigma_60d": 1.0,
    }
    nf_ranks = _rank_by_score(
        [
            (
                c,
                _compute_norm_flow(
                    float(rec["net_1d"]),
                    float(rec["inflow_1d"]),
                    float(rec["outflow_1d"]),
                ),
            )
            for c, rec in latest_flow.items()
        ],
        descending=True,
    )
    assert nf_ranks["880001"] < nf_ranks["880002"]
    assert nf_ranks["880001"] <= 22 < nf_ranks["880002"]
    sig_flow = compute_sector_flow_signals([], latest_flow)
    assert sig_flow["880001"]["flow_signal"] == "accumulation"
    assert sig_flow["880002"]["flow_signal"] is None

    # --- 2. Volatility normalization: low-vol +1.2% (+2.0sigma) > high-vol +1.5% (+0.5sigma) ---
    latest_vol = _make_neutral_90_latest(change_pct=1.0, sigma_60d=1.0)
    latest_vol["880001"] = {
        "net_1d": 1.0,
        "inflow_1d": 55.0,
        "outflow_1d": 45.0,
        "change_pct": 1.2,
        "sigma_60d": 0.6,  # +2.0sigma
    }
    latest_vol["880002"] = {
        "net_1d": 1.0,
        "inflow_1d": 55.0,
        "outflow_1d": 45.0,
        "change_pct": 1.5,
        "sigma_60d": 3.0,  # +0.5sigma
    }
    sig_vol = compute_sector_flow_signals([], latest_vol)
    assert sig_vol["880001"]["norm_chg_rank"] < sig_vol["880002"]["norm_chg_rank"]
    assert sig_vol["880001"]["chg_rank"] > sig_vol["880002"]["chg_rank"]

    # --- 3. Rule A (all-up day): norm_inflow_rank <= 22 & norm_chg_rank > 45 -> accumulation ---
    latest_up = _make_neutral_90_latest(change_pct=1.0, sigma_60d=1.0)  # +1.0sigma
    # 21 fillers with norm_flow=+0.08 and +2.0sigma so ranks 1..22 are top25 and +0.5sigma is in bottom half
    for i in range(10, 31):
        latest_up[f"88{i:04d}"] = {
            "net_1d": 8.0,
            "inflow_1d": 54.0,
            "outflow_1d": 46.0,
            "change_pct": 2.0,
            "sigma_60d": 1.0,
        }
    # 880001: rank 1 <= 22, norm_ret_1d = +0.5sigma (rank > 45) -> accumulation
    latest_up["880001"] = {
        "net_1d": 10.0,
        "inflow_1d": 55.0,
        "outflow_1d": 45.0,
        "change_pct": 0.5,
        "sigma_60d": 1.0,
    }
    # 880002: rank 23 > 22, +0.5sigma -> None
    latest_up["880002"] = {
        "net_1d": 5.0,
        "inflow_1d": 52.5,
        "outflow_1d": 47.5,
        "change_pct": 0.5,
        "sigma_60d": 1.0,
    }
    # 880003: rank 2 <= 22, +2.5sigma (norm_chg_rank <= 45) -> None
    latest_up["880003"] = {
        "net_1d": 9.0,
        "inflow_1d": 54.5,
        "outflow_1d": 45.5,
        "change_pct": 2.5,
        "sigma_60d": 1.0,
    }
    sig_up = compute_sector_flow_signals([], latest_up)
    assert sig_up["880001"]["flow_signal"] == "accumulation"
    assert sig_up["880001"]["flow_signal_reason"].startswith("一日·")
    assert sig_up["880001"]["norm_chg_rank"] > 45
    assert sig_up["880002"]["flow_signal"] is None
    assert sig_up["880003"]["flow_signal"] is None
    assert sig_up["880003"]["norm_chg_rank"] <= 45

    # --- 4. Rule A (all-down day): norm_outflow_rank <= 22 & norm_chg_rank <= 45 -> distribution ---
    latest_dn = _make_neutral_90_latest(change_pct=-1.0, sigma_60d=1.0)  # -1.0sigma
    for i in range(10, 31):
        latest_dn[f"88{i:04d}"] = {
            "net_1d": -8.0,
            "inflow_1d": 46.0,
            "outflow_1d": 54.0,
            "change_pct": -2.0,
            "sigma_60d": 1.0,
        }
    # 880001: norm_outflow_rank == 1 <= 22, norm_ret_1d = -0.3sigma (norm_chg_rank <= 45) -> distribution
    latest_dn["880001"] = {
        "net_1d": -10.0,
        "inflow_1d": 45.0,
        "outflow_1d": 55.0,
        "change_pct": -0.3,
        "sigma_60d": 1.0,
    }
    # 880002: norm_outflow_rank == 23 > 22 -> None
    latest_dn["880002"] = {
        "net_1d": -5.0,
        "inflow_1d": 47.5,
        "outflow_1d": 52.5,
        "change_pct": -0.3,
        "sigma_60d": 1.0,
    }
    # 880003: norm_outflow_rank == 2 <= 22, -2.5sigma (norm_chg_rank > 45) -> None
    latest_dn["880003"] = {
        "net_1d": -9.0,
        "inflow_1d": 45.5,
        "outflow_1d": 54.5,
        "change_pct": -2.5,
        "sigma_60d": 1.0,
    }
    sig_dn = compute_sector_flow_signals([], latest_dn)
    assert sig_dn["880001"]["flow_signal"] == "distribution"
    assert sig_dn["880001"]["flow_signal_reason"].startswith("一日·")
    assert sig_dn["880001"]["norm_chg_rank"] <= 45
    assert sig_dn["880002"]["flow_signal"] is None
    assert sig_dn["880003"]["flow_signal"] is None
    assert sig_dn["880003"]["norm_chg_rank"] > 45

    # --- 5. Rule B: 5-day persistence (4/5 days in top 30% + sqrt(N) scaled cum rank) & mutual exclusion ---
    # 880011: 4/5 days norm_inflow_rank <= 27, 5d cum_ret=+1.0% with sigma=2.0 -> norm_ret_5d=+0.2236 (bottom half) -> accumulation
    # 880012: 4/5 days norm_inflow_rank <= 27, 5d cum_ret=+1.0% with sigma=0.3 -> norm_ret_5d=+1.4907 (top half) -> None (sqrt(N) scaling)
    # 880013: 4/5 days norm_outflow_rank <= 27, 5d cum_ret=+2.5% with sigma=2.0 -> norm_ret_5d=+0.5590 (top half) -> distribution
    # 880014: 4/5 days norm_outflow_rank <= 27, 5d cum_ret=-3.0% with sigma=0.5 -> norm_ret_5d=-2.6833 (bottom half) -> None
    # 880015: 3/5 days norm_inflow_rank <= 27 (< ceil(0.75*5)=4) -> None
    # 880016: conflict: Rule B accumulation (4/5 days top30 inflow, bottom half cum) + Rule A distribution (norm_flow < 0) -> distribution
    # 880017: conflict: Rule B distribution (4/5 days top30 outflow, top half cum) + Rule A accumulation (norm_flow > 0) -> accumulation
    latest_b = _make_neutral_90_latest(change_pct=0.2, sigma_60d=1.0)
    # Place 25 sectors with +0.05 and 25 with -0.05 on latest_b so +/-0.02 ranks outside top25 (> 22)
    for i in range(20, 45):
        latest_b[f"88{i:04d}"] = {"norm_flow": 0.05, "change_pct": 0.2, "sigma_60d": 1.0}
    for i in range(45, 70):
        latest_b[f"88{i:04d}"] = {"norm_flow": -0.05, "change_pct": 0.2, "sigma_60d": 1.0}
    latest_b["880011"] = {"norm_flow": 0.02, "change_pct": 0.2, "sigma_60d": 2.0}
    latest_b["880012"] = {"norm_flow": 0.02, "change_pct": 0.2, "sigma_60d": 0.3}
    latest_b["880013"] = {"norm_flow": -0.02, "change_pct": 0.495, "sigma_60d": 2.0}
    latest_b["880014"] = {"norm_flow": -0.02, "change_pct": -0.6, "sigma_60d": 0.5}
    latest_b["880015"] = {"norm_flow": 0.02, "change_pct": 0.2, "sigma_60d": 2.0}
    latest_b["880016"] = {"norm_flow": -0.10, "change_pct": 0.8, "sigma_60d": 2.0}
    latest_b["880017"] = {"norm_flow": 0.10, "change_pct": -0.8, "sigma_60d": 2.0}

    r_1p0 = ((1.010 ** 0.2) - 1.0) * 100.0
    r_2p5 = ((1.025 ** 0.2) - 1.0) * 100.0
    r_m30 = ((0.970 ** 0.2) - 1.0) * 100.0

    history_5d: list[dict[str, object]] = []
    for day_idx in range(5):
        in_hit = day_idx < 4
        hit_3 = day_idx < 3
        by_code = {
            f"88{i:04d}": {
                "norm_flow": 0.0,
                "norm_inflow_rank": 45,
                "norm_outflow_rank": 45,
                "change_pct": 0.2,
            }
            for i in range(1, 91)
        }
        by_code["880011"] = {
            "norm_flow": 0.05 if in_hit else -0.01,
            "norm_inflow_rank": 27 if in_hit else 60,
            "norm_outflow_rank": 64 if in_hit else 40,
            "change_pct": r_1p0,
        }
        by_code["880012"] = {
            "norm_flow": 0.05 if in_hit else -0.01,
            "norm_inflow_rank": 27 if in_hit else 60,
            "norm_outflow_rank": 64 if in_hit else 40,
            "change_pct": r_1p0,
        }
        by_code["880013"] = {
            "norm_flow": -0.05 if in_hit else 0.01,
            "norm_inflow_rank": 64 if in_hit else 40,
            "norm_outflow_rank": 27 if in_hit else 60,
            "change_pct": r_2p5,
        }
        by_code["880014"] = {
            "norm_flow": -0.05 if in_hit else 0.01,
            "norm_inflow_rank": 64 if in_hit else 40,
            "norm_outflow_rank": 27 if in_hit else 60,
            "change_pct": r_m30,
        }
        by_code["880015"] = {
            "norm_flow": 0.05 if hit_3 else -0.01,
            "norm_inflow_rank": 27 if hit_3 else 60,
            "norm_outflow_rank": 64 if hit_3 else 40,
            "change_pct": r_1p0,
        }
        by_code["880016"] = (
            {"norm_flow": -0.10, "norm_inflow_rank": 85, "norm_outflow_rank": 5, "change_pct": 0.2}
            if day_idx == 4
            else {"norm_flow": 0.06, "norm_inflow_rank": 15, "norm_outflow_rank": 75, "change_pct": 0.0}
        )
        by_code["880017"] = (
            {"norm_flow": 0.10, "norm_inflow_rank": 5, "norm_outflow_rank": 85, "change_pct": -0.8}
            if day_idx == 4
            else {"norm_flow": -0.06, "norm_inflow_rank": 75, "norm_outflow_rank": 15, "change_pct": 0.8}
        )
        history_5d.append({"date": f"2026-12-0{day_idx + 1}", "by_code": by_code})

    sig_b = compute_sector_flow_signals(history_5d, latest_b)
    assert sig_b["880011"]["flow_signal"] == "accumulation"
    assert sig_b["880011"]["flow_signal_reason"].startswith("5日4天前30%·")
    assert sig_b["880012"]["flow_signal"] is None
    assert sig_b["880013"]["flow_signal"] == "distribution"
    assert sig_b["880013"]["flow_signal_reason"].startswith("5日4天前30%·")
    assert sig_b["880014"]["flow_signal"] is None
    assert sig_b["880015"]["flow_signal"] is None
    # Strict mutual exclusion: adjudicated by latest norm_flow sign
    assert sig_b["880016"]["flow_signal"] == "distribution"
    assert sig_b["880017"]["flow_signal"] == "accumulation"
    for rec in sig_b.values():
        assert rec["flow_signal"] in (None, "accumulation", "distribution")


def test_agent_layer_files_and_universe_map_invariants(universe: list[dict[str, str]]) -> None:
    """Verify AI Agent Layer docs, schemas, universe_map (no market_regime/style), and chart markdowns."""
    import re

    web_dir = ROOT_DIR / "web"
    agent_dir = web_dir / "data" / "agent"

    llms_path = web_dir / "llms.txt"
    assert llms_path.exists(), f"Missing {llms_path}"
    llms_text = llms_path.read_text(encoding="utf-8").strip()
    assert len(llms_text) > 100
    assert "universe_map.json" in llms_text and "agent_radar.py" in llms_text
    assert "market_regime" not in llms_text and "--market-regime" not in llms_text
    assert "--style" not in llms_text and "风格标签" not in llms_text

    ffh_path = web_dir / "data" / "ths_fund_flow_history.json"
    assert ffh_path.exists(), f"Missing {ffh_path}"
    ffh = json.loads(ffh_path.read_text(encoding="utf-8"))
    assert isinstance(ffh, dict) and ffh.get("updated_at") and isinstance(ffh.get("days"), list)
    assert len(ffh["days"]) > 0, "ths_fund_flow_history.json days must be non-empty"

    schema_path = agent_dir / "schema.json"
    assert schema_path.exists(), f"Missing {schema_path}"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema.get("schema_version")
    for key in (
        "endpoints",
        "interactions",
        "six_tier_scoring",
        "shared_vp_tuple3",
        "exact_1d_time",
        "double_normalized_fund_flow",
    ):
        assert key in schema, f"schema.json missing key {key!r}"

    for md_name in ("visual_legend.md", "pa_guide.md"):
        md_path = agent_dir / md_name
        assert md_path.exists(), f"Missing {md_path}"
        assert len(md_path.read_text(encoding="utf-8").strip()) > 200, f"{md_name} unexpectedly short"

    expected_etf_count = len(universe)
    expected_total_count = expected_etf_count + 90 + 31
    um_path = agent_dir / "universe_map.json"
    assert um_path.exists(), f"Missing {um_path}"
    um = json.loads(um_path.read_text(encoding="utf-8"))
    assert um.get("universe_count") == expected_total_count
    assert um.get("board_counts") == {"etf": expected_etf_count, "sector": 90, "index": 31}
    assert "market_regime" not in um, "universe_map.json must not contain market_regime"

    items = um.get("items")
    assert isinstance(items, list) and len(items) == expected_total_count, (
        f"Expected {expected_total_count} items, got {len(items or [])}"
    )
    item_ids = [str(it["id"]) for it in items]
    assert len(set(item_ids)) == expected_total_count, "Duplicate item ids in universe_map.json"
    assert sum(1 for it in items if it.get("board") == "etf") == expected_etf_count
    assert sum(1 for it in items if it.get("board") == "sector") == 90
    assert sum(1 for it in items if it.get("board") == "index") == 31

    charts_dir = agent_dir / "charts"
    assert charts_dir.is_dir(), f"Missing {charts_dir}"
    chart_files = list(charts_dir.glob("*.md"))
    assert len(chart_files) == expected_total_count, (
        f"Expected {expected_total_count} chart markdowns, got {len(chart_files)}"
    )

    for it in items:
        sym_id = str(it["id"])
        assert "style" not in it, f"{sym_id}: style field must be removed"
        assert isinstance(it.get("nearest_supports"), list), f"{sym_id}: nearest_supports must be list"
        assert isinstance(it.get("nearest_resistances"), list), f"{sym_id}: nearest_resistances must be list"
        for sr in it["nearest_supports"] + it["nearest_resistances"]:
            for k in ("id", "timeframe", "label", "price_ref", "distance_pct", "distance_atr", "interaction", "score"):
                assert k in sr, f"{sym_id}: support/resistance entry missing {k}"
        assert isinstance(it.get("factors"), dict), f"{sym_id}: factors must be dict"
        if it.get("board") == "sector":
            ff = it.get("fund_flow")
            assert isinstance(ff, dict) and "net_1d" in ff and "norm_flow" in ff, (
                f"{sym_id}: sector fund_flow invalid: {ff!r}"
            )
        else:
            assert it.get("fund_flow") is None or isinstance(it.get("fund_flow"), dict)

        chart_path = charts_dir / f"{sym_id}.md"
        assert chart_path.exists(), f"Missing chart markdown for {sym_id}: {chart_path}"
        chart_text = chart_path.read_text(encoding="utf-8")
        assert chart_text.startswith(f"# {sym_id} · "), f"{sym_id}.md missing expected title header"
        assert "## 上下价位阶梯" in chart_text and "## 多周期结构链" in chart_text
        assert "板块/风格" not in chart_text, f"{sym_id}.md must not contain 板块/风格"
        assert not re.search(r"\bNaN\b|\binf\b", chart_text), f"{sym_id}.md contains NaN/inf"


def test_agent_radar_cli_json_outputs() -> None:
    """Verify scripts/agent_radar.py CLI produces valid JSON for index/etf queries and omits --style/--market-regime."""
    import subprocess
    import sys

    script_path = ROOT_DIR / "scripts" / "agent_radar.py"
    assert script_path.exists(), f"Missing {script_path}"

    res_help = subprocess.run(
        [sys.executable, str(script_path), "--help"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert res_help.returncode == 0, f"agent_radar --help failed: {res_help.stderr}"
    assert "--style" not in res_help.stdout and "--market-regime" not in res_help.stdout

    res_index = subprocess.run(
        [sys.executable, str(script_path), "--board", "index", "--limit", "31", "--json"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert res_index.returncode == 0, f"agent_radar --board index failed: {res_index.stderr}"
    index_list = json.loads(res_index.stdout)
    assert isinstance(index_list, list) and len(index_list) == 31
    assert all(item.get("board") == "index" and "style" not in item for item in index_list)

    res_etf = subprocess.run(
        [sys.executable, str(script_path), "--board", "etf", "--sort", "score", "--limit", "5", "--json"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert res_etf.returncode == 0, f"agent_radar --board etf failed: {res_etf.stderr}"
    etf_list = json.loads(res_etf.stdout)
    assert isinstance(etf_list, list) and len(etf_list) == 5
    assert all(item.get("board") == "etf" for item in etf_list)
    scores = [float(item.get("total_score") or 0.0) for item in etf_list]
    assert scores == sorted(scores, reverse=True), f"Expected descending scores, got {scores}"





