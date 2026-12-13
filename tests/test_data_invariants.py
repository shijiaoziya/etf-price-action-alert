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
from src.pipeline.run_daily import compute_sector_flow_signals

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


def test_universe_count_uniqueness_and_categories(universe: list[dict[str, str]]) -> None:
    """Universe must contain exactly 120 unique valid A-share ETFs with exact category counts."""
    assert len(universe) == 120, f"Expected 120 ETFs, got {len(universe)}"

    symbols = [item["symbol"] for item in universe]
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


def test_sector_and_index_boards_valid() -> None:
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
    assert len(boards["etf"]) == 120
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
    expected_counts = {"etf": 120, "sector": 90, "index": 31}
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
    required_flow_keys = ("net_1d", "net_3d", "net_5d", "net_10d", "net_20d")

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
                sym_path = symbols_dir / f"{item_id}.json"
                assert sym_path.exists(), f"Missing {sym_path}"
                with sym_path.open("r", encoding="utf-8") as sf:
                    sym_data = json.load(sf)
                assert sym_data.get("has_1h") is False, f"{sym_path.name}: expected has_1h==False"
                assert "1h" not in sym_data.get("timeframes", {}), (
                    f"{sym_path.name}: THS sector timeframes must not contain '1h'"
                )


def test_exported_241_symbols_scoring_invariants() -> None:
    """Validate 6-tier scoring schema, descending order, and anti-spam caps across all 241 web/data/symbols/*.json."""
    symbols_dir = ROOT_DIR / "web" / "data" / "symbols"
    sym_files = sorted(symbols_dir.glob("*.json"))
    assert len(sym_files) == 241, f"Expected 241 exported symbol JSONs (120 ETF + 90 THS sector + 31 index), got {len(sym_files)}"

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
        assert all(tf == "1w" for tf in vp_poc_tfs) and len(vp_poc_tfs) <= 1, (
            f"{fpath.name}: invalid vp_poc timeframes {vp_poc_tfs}"
        )
        for tf, cnt in fib_by_tf.items():
            assert cnt <= 1, f"{fpath.name} [{tf}]: fib_* count={cnt} > 1"
        for tf, ma_scores in ma_by_tf.items():
            assert len(ma_scores) <= 2, f"{fpath.name} [{tf}]: ma_* count={len(ma_scores)} > 2"
            assert sum(ma_scores) <= 2.0 + 1e-9, f"{fpath.name} [{tf}]: ma_* sum={sum(ma_scores)} > 2.0"


def _make_neutral_90_latest() -> dict[str, dict[str, float | int]]:
    """Build 90 neutral sector flow records so top25 == 22 and top30 == 27."""
    return {
        f"88{i:04d}": {
            "net_1d": 0.0,
            "inflow_rank": 45,
            "outflow_rank": 45,
            "change_pct": 0.5,
        }
        for i in range(1, 91)
    }


def test_compute_sector_flow_signals_rules_and_exclusion() -> None:
    """Verify Rule A (single-day contrarian), Rule B (5-day persistence), and strict mutual exclusion."""
    # --- Rule A: single-day contrarian (top25 == 22 for 90 sectors) ---
    latest_a = _make_neutral_90_latest()
    # Accumulation positive: change_pct == 0.0 and -0.5 with inflow_rank <= 22 & net_1d > 0
    latest_a["880001"] = {"net_1d": 5.0, "inflow_rank": 22, "outflow_rank": 69, "change_pct": 0.0}
    latest_a["880002"] = {"net_1d": 3.0, "inflow_rank": 10, "outflow_rank": 80, "change_pct": -0.5}
    # Accumulation negative: change_pct == 0.1 (> 0) or inflow_rank == 23 (> 22)
    latest_a["880003"] = {"net_1d": 5.0, "inflow_rank": 22, "outflow_rank": 69, "change_pct": 0.1}
    latest_a["880004"] = {"net_1d": 5.0, "inflow_rank": 23, "outflow_rank": 68, "change_pct": -0.5}
    # Distribution mirror: outflow_rank <= 22 & net_1d < 0 & change_pct >= 0.0
    latest_a["880005"] = {"net_1d": -4.0, "inflow_rank": 69, "outflow_rank": 22, "change_pct": 0.0}
    latest_a["880006"] = {"net_1d": -6.0, "inflow_rank": 80, "outflow_rank": 5, "change_pct": 0.5}
    # Distribution negative: change_pct == -0.1 (< 0) or outflow_rank == 23 (> 22)
    latest_a["880007"] = {"net_1d": -4.0, "inflow_rank": 69, "outflow_rank": 22, "change_pct": -0.1}
    latest_a["880008"] = {"net_1d": -4.0, "inflow_rank": 68, "outflow_rank": 23, "change_pct": 0.5}

    sig_a = compute_sector_flow_signals([], latest_a)
    assert sig_a["880001"]["flow_signal"] == "accumulation"
    assert sig_a["880002"]["flow_signal"] == "accumulation"
    assert sig_a["880003"]["flow_signal"] is None
    assert sig_a["880004"]["flow_signal"] is None
    assert sig_a["880005"]["flow_signal"] == "distribution"
    assert sig_a["880006"]["flow_signal"] == "distribution"
    assert sig_a["880007"]["flow_signal"] is None
    assert sig_a["880008"]["flow_signal"] is None

    # --- Rule B: 5-day persistence (4/5 days in top 30% == rank <= 27, 5d compound return cap ±2.5%) ---
    # Daily pct chosen so Rule A is NOT triggered on latest day while 5d compound matches +1.8%, +5.0%, -1.8%, -5.0%
    r_acc_ok = ((1.018 ** 0.2) - 1.0) * 100.0
    r_acc_hi = ((1.050 ** 0.2) - 1.0) * 100.0
    r_dist_ok = ((0.982 ** 0.2) - 1.0) * 100.0
    r_dist_lo = ((0.950 ** 0.2) - 1.0) * 100.0

    latest_b = _make_neutral_90_latest()
    # Keep latest day out of Rule A (change_pct > 0 for acc, < 0 for dist)
    latest_b["880011"] = {"net_1d": 2.0, "inflow_rank": 27, "outflow_rank": 64, "change_pct": r_acc_ok}
    latest_b["880012"] = {"net_1d": 2.0, "inflow_rank": 27, "outflow_rank": 64, "change_pct": r_acc_hi}
    latest_b["880013"] = {"net_1d": -2.0, "inflow_rank": 64, "outflow_rank": 27, "change_pct": r_dist_ok}
    latest_b["880014"] = {"net_1d": -2.0, "inflow_rank": 64, "outflow_rank": 27, "change_pct": r_dist_lo}
    # Conflict case for strict mutual exclusion: Rule B accumulation (4/5 days top30, +1.8%) + Rule A distribution
    latest_b["880015"] = {"net_1d": -3.0, "inflow_rank": 70, "outflow_rank": 10, "change_pct": 0.2}

    history_5d: list[dict[str, object]] = []
    for day_idx in range(5):
        in_hit = day_idx < 4
        by_code = {
            "880011": {
                "net_1d": 2.0 if in_hit else -0.1,
                "inflow_rank": 27 if in_hit else 60,
                "outflow_rank": 64 if in_hit else 40,
                "change_pct": r_acc_ok,
            },
            "880012": {
                "net_1d": 2.0 if in_hit else -0.1,
                "inflow_rank": 27 if in_hit else 60,
                "outflow_rank": 64 if in_hit else 40,
                "change_pct": r_acc_hi,
            },
            "880013": {
                "net_1d": -2.0 if in_hit else 0.1,
                "inflow_rank": 64 if in_hit else 40,
                "outflow_rank": 27 if in_hit else 60,
                "change_pct": r_dist_ok,
            },
            "880014": {
                "net_1d": -2.0 if in_hit else 0.1,
                "inflow_rank": 64 if in_hit else 40,
                "outflow_rank": 27 if in_hit else 60,
                "change_pct": r_dist_lo,
            },
            "880015": (
                {"net_1d": -3.0, "inflow_rank": 70, "outflow_rank": 10, "change_pct": 0.2}
                if day_idx == 4
                else {"net_1d": 2.5, "inflow_rank": 15, "outflow_rank": 75, "change_pct": 0.2}
            ),
        }
        history_5d.append({"date": f"2026-12-0{day_idx + 1}", "by_code": by_code})

    sig_b = compute_sector_flow_signals(history_5d, latest_b)
    assert sig_b["880011"]["flow_signal"] == "accumulation"
    assert sig_b["880012"]["flow_signal"] is None
    assert sig_b["880013"]["flow_signal"] == "distribution"
    assert sig_b["880014"]["flow_signal"] is None
    # Strict mutual exclusion: latest net_1d < 0 adjudicates conflict to distribution (single value, never both)
    assert sig_b["880015"]["flow_signal"] == "distribution"
    for rec in sig_b.values():
        assert rec["flow_signal"] in (None, "accumulation", "distribution")




