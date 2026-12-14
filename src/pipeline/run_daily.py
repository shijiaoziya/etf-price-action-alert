"""Daily Price Action pipeline: fetch/load OHLCV -> 3-TF analysis -> rank -> export web/data JSONs."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.data.boards import get_board_names, load_board_universe
from src.data.cleaner import load_ohlcv, resample_monthly
from src.data.fetcher import (
    fetch_all,
    fetch_all_boards,
    fetch_board,
    fetch_extra_etfs,
    fetch_ths_industry_fund_flow,
)
from src.data.universe import (
    DEFAULT_EXTRA_UNIVERSE_PATH,
    discover_extra_etfs,
    load_extra_etf_universe,
    load_universe,
    save_extra_etf_universe,
)
from src.pipeline.agent_export import export_agent_layer
from src.price_action.ai_reviewer import review_top_symbols
from src.price_action.factors import compute_raw_factors, score_board_factors
from src.price_action.scorer import analyze_symbol, load_settings, rank_universe
from src.price_action.swings import format_bar_time

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = ROOT_DIR / "config" / "settings.json"
DEFAULT_THS_FLOW_HISTORY_PATH = ROOT_DIR / "data" / "ths_fund_flow_history.json"
RECENT_1D_BARS = 400
MAX_THS_FLOW_HISTORY_DAYS = 30


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically (UTF-8, ensure_ascii=False) to overwrite target safely."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, path)


def _compute_change_pct(df_1d: Any) -> float:
    """Compute latest 1d percentage change from last two closes."""
    if df_1d is None or df_1d.empty or len(df_1d) < 2:
        return 0.0
    prev_close = float(df_1d["close"].iloc[-2])
    last_close = float(df_1d["close"].iloc[-1])
    if prev_close <= 0:
        return 0.0
    return round((last_close - prev_close) / prev_close * 100.0, 2)


def _dataframe_to_full_bars(df: Any, timeframe: str) -> list[dict[str, Any]]:
    """Convert full-history OHLCV DataFrame to compact JSON bar dicts (4-dec price, int volume)."""
    if df is None or df.empty:
        return []
    bars: list[dict[str, Any]] = []
    for row in df.itertuples(index=False):
        bars.append(
            {
                "time": format_bar_time(row.timestamp, timeframe),
                "open": round(float(row.open), 4),
                "high": round(float(row.high), 4),
                "low": round(float(row.low), 4),
                "close": round(float(row.close), 4),
                "volume": int(round(float(row.volume))),
            }
        )
    return bars


def _dataframe_to_compact_tuples(df: Any, timeframe: str) -> list[list[Any]]:
    """Convert OHLCV DataFrame to compact 6-tuple list [time, open, high, low, close, volume]."""
    if df is None or df.empty:
        return []
    bars: list[list[Any]] = []
    for row in df.itertuples(index=False):
        bars.append(
            [
                format_bar_time(row.timestamp, timeframe),
                round(float(row.open), 4),
                round(float(row.high), 4),
                round(float(row.low), 4),
                round(float(row.close), 4),
                int(round(float(row.volume))),
            ]
        )
    return bars


def _analyze_one_item(
    meta: dict[str, Any],
    cache_dir: Path,
    timeframes: list[str],
    settings: dict[str, Any],
    history_1d_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Load cached OHLCV for one symbol, run 250-bar Price Action analysis, and export recent/full bars."""
    import pandas as pd

    item_id = str(meta.get("id") or meta["symbol"])
    is_sector_or_ths = meta.get("board") == "sector" or meta.get("source") == "ths"
    effective_tfs = ["1M", "1w", "1d"] if is_sector_or_ths else list(timeframes)

    data_by_tf: dict[str, Any] = {}
    missing_1m = False
    for tf in effective_tfs:
        df = load_ohlcv(item_id, tf, cache_dir=cache_dir)
        if df is None:
            if tf == "1M":
                missing_1m = True
                continue
            if tf == "1h" and meta.get("allow_empty_1h"):
                logger.info("Allowing empty 1h cache for %s (%s)", item_id, meta.get("name", ""))
                data_by_tf[tf] = pd.DataFrame()
                continue
            logger.warning("Missing cached %s data for %s (%s)", tf, item_id, meta.get("name", ""))
            return None
        data_by_tf[tf] = df.sort_values("timestamp").reset_index(drop=True)

    if missing_1m:
        df_1d_tmp = data_by_tf.get("1d")
        if df_1d_tmp is not None and not df_1d_tmp.empty:
            logger.info("Resampling missing 1M cache from 1d for %s (%s)", item_id, meta.get("name", ""))
            data_by_tf["1M"] = resample_monthly(df_1d_tmp).sort_values("timestamp").reset_index(drop=True)
        else:
            data_by_tf["1M"] = pd.DataFrame()

    if is_sector_or_ths:
        item_settings = dict(settings)
        item_analysis = dict(settings.get("analysis", {}))
        item_analysis["timeframes"] = effective_tfs
        item_settings["analysis"] = item_analysis
    else:
        item_settings = settings

    result = analyze_symbol(meta, data_by_tf, item_settings)
    result["id"] = item_id
    result["code"] = str(meta.get("code") or meta["symbol"])
    result["board"] = str(meta.get("board") or "etf")
    result["in_pool"] = bool(meta.get("in_pool", True))
    result["change_pct"] = _compute_change_pct(data_by_tf.get("1d"))
    result["_raw_factors"] = compute_raw_factors(data_by_tf.get("1d"))

    if is_sector_or_ths:
        result.setdefault("scores", {})["1h"] = 0.0
        result["has_1h"] = False
        result.get("timeframes", {}).pop("1h", None)
        result["dedup_keep"] = bool(meta.get("dedup_keep", True))
        result["dedup_similar_to"] = meta.get("dedup_similar_to")
        result["dedup_corr"] = meta.get("dedup_corr")
    else:
        tf_1h = (result.get("timeframes") or {}).get("1h") or {}
        result["has_1h"] = bool(tf_1h.get("bars"))

    # Replace 250-bar window bars with full history for 1w/1M/1h and recent 400 bars for 1d
    # (exporting older 1d bars to history_1d/<id>.json for lazy loading).
    lookback = int(settings.get("analysis", {}).get("lookback_bars", 250))
    tf_map = result.get("timeframes", {})
    for tf in effective_tfs:
        df_full = data_by_tf.get(tf)
        tf_res = tf_map.get(tf)
        if df_full is None or df_full.empty or tf_res is None:
            continue
        if tf == "1d":
            total_1d = len(df_full)
            tf_res["total_1d_bars"] = total_1d
            if total_1d > RECENT_1D_BARS:
                df_recent = df_full.iloc[-RECENT_1D_BARS:]
                df_older = df_full.iloc[:-RECENT_1D_BARS]
                tf_res["bars"] = _dataframe_to_full_bars(df_recent, tf)
                tf_res["has_older_1d"] = True
                if history_1d_dir is not None:
                    _atomic_write_json(
                        history_1d_dir / f"{item_id}.json",
                        _dataframe_to_compact_tuples(df_older, tf),
                    )
            else:
                tf_res["bars"] = _dataframe_to_full_bars(df_full, tf)
                tf_res["has_older_1d"] = False
        else:
            tf_res["bars"] = _dataframe_to_full_bars(df_full, tf)
        win_start_ts = df_full["timestamp"].iloc[max(0, len(df_full) - lookback)]
        tf_res["calc_window_start_time"] = format_bar_time(win_start_ts, tf)
        tf_res["calc_window_start_ts"] = int(format_bar_time(win_start_ts, "1h"))

    return result


def _build_report_entry(item: dict[str, Any], ai_note: Any) -> dict[str, Any]:
    """Build lightweight summary entry for latest_report.json (without near_levels)."""
    item_id = str(item.get("id") or item["symbol"])
    entry: dict[str, Any] = {
        "rank": item["rank"],
        "id": item_id,
        "symbol": item["symbol"],
        "code": str(item.get("code") or item["symbol"]),
        "board": str(item.get("board") or "etf"),
        "in_pool": bool(item.get("in_pool", True)),
        "name": item["name"],
        "exchange": item.get("exchange", ""),
        "category": item.get("category", ""),
        "sub_category": item.get("sub_category", ""),
        "latest_close": item["latest_close"],
        "change_pct": item["change_pct"],
        "latest_date": item["latest_date"],
        "atr_1d": item["atr_1d"],
        "proximity_threshold": item["proximity_threshold"],
        "scores": item["scores"],
        "total_score": item["total_score"],
        "momentum_score": item.get("momentum_score", 50.0),
        "reversal_score": item.get("reversal_score", 50.0),
        "factors": item.get("factors", {}),
        "near_levels_count": item["near_levels_count"],
        "min_distance_pct": item["min_distance_pct"],
        "primary_interaction": item["primary_interaction"],
        "primary_interaction_label": item["primary_interaction_label"],
        "skip_candle_patterns": bool(item.get("skip_candle_patterns", False)),
        "underlying_benchmark": item.get("underlying_benchmark"),
        "has_1h": bool(item.get("has_1h", True)),
        "ai_note": ai_note,
    }
    if item.get("board") == "sector" or "dedup_keep" in item:
        entry["dedup_keep"] = bool(item.get("dedup_keep", True))
        entry["dedup_similar_to"] = item.get("dedup_similar_to")
        entry["dedup_corr"] = item.get("dedup_corr")
    if "fund_flow" in item:
        entry["fund_flow"] = item["fund_flow"]
    if "flow_signal" in item:
        entry["flow_signal"] = item["flow_signal"]
        entry["flow_signal_reason"] = item.get("flow_signal_reason")
    return entry


def _compact_vp(vp: Any) -> Any:
    """Compress volume_profile bins from 5-key dicts into compact 3-tuples [price_low, price_high, pct]."""
    if not isinstance(vp, dict):
        return vp
    vp_copy = dict(vp)
    bins = vp_copy.get("bins")
    if isinstance(bins, list) and bins and isinstance(bins[0], dict):
        max_vol = max((float(b.get("volume", 0.0) or 0.0) for b in bins), default=0.0)
        vp_copy["bins"] = [
            [
                round(float(b["price_low"]), 4),
                round(float(b["price_high"]), 4),
                round((float(b.get("volume", 0.0) or 0.0) / max_vol) if max_vol > 0 else 0.0, 4),
            ]
            for b in bins
        ]
    vp_copy["bins_format"] = "tuple3"
    return vp_copy


def _compact_symbol_for_bundle(item: dict[str, Any], keep_near_levels: bool = False) -> dict[str, Any]:
    """Compact one symbol payload (array bars, tuple3 shared_vp, strip unused swings/clusters)."""
    compact = dict(item)
    compact.pop("confluence_clusters", None)
    if not keep_near_levels:
        compact.pop("near_levels", None)

    tfs = item.get("timeframes")
    if not isinstance(tfs, dict):
        return compact

    compact_tfs: dict[str, Any] = {}
    vp_list: list[Any] = []
    vp_keys: list[str] = []

    for tf_key, tf_res in tfs.items():
        if not isinstance(tf_res, dict):
            compact_tfs[tf_key] = tf_res
            continue
        tf_copy = dict(tf_res)
        tf_copy.pop("swings", None)
        bars = tf_copy.get("bars")
        if isinstance(bars, list) and bars and isinstance(bars[0], dict):
            tf_copy["bars"] = [
                [
                    b["time"],
                    b["open"],
                    b["high"],
                    b["low"],
                    b["close"],
                    b.get("volume", 0),
                ]
                for b in bars
            ]
        if tf_copy.get("volume_profile") is not None:
            vp_list.append(tf_copy["volume_profile"])
            vp_keys.append(tf_key)
        compact_tfs[tf_key] = tf_copy

    if vp_list and all(vp == vp_list[0] for vp in vp_list[1:]):
        compact["shared_vp"] = _compact_vp(vp_list[0])
        for tf_key in vp_keys:
            compact_tfs[tf_key].pop("volume_profile", None)
    else:
        for tf_key in vp_keys:
            compact_tfs[tf_key]["volume_profile"] = _compact_vp(compact_tfs[tf_key]["volume_profile"])

    compact["timeframes"] = compact_tfs
    return compact


def _extract_1d_returns(sym_payload: dict[str, Any], max_days: int = 250) -> dict[str, float]:
    """Extract recent daily close percentage returns {YYYY-MM-DD: ret} from a symbol payload."""
    bars = ((sym_payload.get("timeframes") or {}).get("1d") or {}).get("bars") or []
    if len(bars) < 2:
        return {}
    tail = bars[-(max_days + 1):]
    rets: dict[str, float] = {}
    prev_c: float | None = None
    for b in tail:
        if isinstance(b, (list, tuple)):
            t_str, c_val = str(b[0]), float(b[4])
        else:
            t_str, c_val = str(b["time"]), float(b["close"])
        if prev_c is not None and prev_c > 0 and c_val > 0:
            rets[t_str] = (c_val - prev_c) / prev_c
        prev_c = c_val
    return rets


def _vec_pearson_corr(M: Any, M_mask: Any, y: Any, min_overlap: int = 60) -> Any:
    """Compute vectorized Pearson correlation between each row of M (N x D) and 1D vector y (D,)."""
    import numpy as np

    valid = M_mask & ~np.isnan(y)
    cnt = valid.sum(axis=1)
    X = np.where(valid, M, 0.0)
    Y = np.where(valid, y, 0.0)
    n = cnt.astype(np.float64)
    sx = X.sum(axis=1)
    sy = Y.sum(axis=1)
    sxx = (X * X).sum(axis=1)
    syy = (Y * Y).sum(axis=1)
    sxy = (X * Y).sum(axis=1)
    num = n * sxy - sx * sy
    den_x = np.maximum(0.0, n * sxx - sx * sx)
    den_y = np.maximum(0.0, n * syy - sy * sy)
    den = np.sqrt(den_x * den_y)
    return np.where((cnt >= min_overlap) & (den > 1e-12), num / den, -2.0)


def _attach_best_etf_to_boards(
    data_dir: Path,
    symbols_dir: Path | None = None,
    max_days: int = 250,
    min_overlap: int = 60,
    in_pool_tie_tol: float = 0.005,
) -> dict[str, int]:
    """Match each sector & index to the highest-correlated investable A-share ETF (core + symbols_extra)."""
    import numpy as np

    latest_report_path = data_dir / "latest_report.json"
    if not latest_report_path.exists():
        return {"sector": 0, "index": 0}

    with latest_report_path.open("r", encoding="utf-8") as f:
        report_payload = json.load(f)

    boards = report_payload.get("boards", {})
    target_boards = [b for b in ("sector", "index") if isinstance(boards.get(b), list) and boards[b]]
    if not target_boards:
        return {"sector": 0, "index": 0}

    symbols_dir = symbols_dir or (data_dir / "symbols")
    etf_metas: list[dict[str, Any]] = []
    etf_rets_list: list[dict[str, float]] = []
    seen_etf_ids: set[str] = set()

    bundle_etf_path = data_dir / "bundle_etf.json"
    if bundle_etf_path.exists():
        with bundle_etf_path.open("r", encoding="utf-8") as f:
            bundle_etf = json.load(f)
        for eid, sym_obj in (bundle_etf.get("symbols") or {}).items():
            rets = _extract_1d_returns(sym_obj, max_days=max_days)
            if len(rets) < min_overlap:
                continue
            eid_str = str(sym_obj.get("id") or eid)
            seen_etf_ids.add(eid_str)
            etf_metas.append({
                "id": eid_str,
                "code": str(sym_obj.get("code") or sym_obj.get("symbol") or eid_str),
                "name": str(sym_obj.get("name") or ""),
                "in_pool": True,
            })
            etf_rets_list.append(rets)

    symbols_extra_dir = data_dir / "symbols_extra"
    if symbols_extra_dir.exists():
        for extra_file in sorted(symbols_extra_dir.glob("*.json")):
            try:
                with extra_file.open("r", encoding="utf-8") as f:
                    sym_obj = json.load(f)
            except Exception:
                continue
            eid_str = str(sym_obj.get("id") or extra_file.stem)
            if eid_str in seen_etf_ids:
                continue
            rets = _extract_1d_returns(sym_obj, max_days=max_days)
            if len(rets) < min_overlap:
                continue
            seen_etf_ids.add(eid_str)
            etf_metas.append({
                "id": eid_str,
                "code": str(sym_obj.get("code") or sym_obj.get("symbol") or eid_str),
                "name": str(sym_obj.get("name") or ""),
                "in_pool": False,
            })
            etf_rets_list.append(rets)

    if not etf_metas:
        logger.warning("No ETF return series available for best_etf matching.")
        return {"sector": 0, "index": 0}

    all_dates = sorted({d for r in etf_rets_list for d in r.keys()})
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    n_etf = len(etf_metas)
    n_dates = len(all_dates)

    M = np.full((n_etf, n_dates), np.nan, dtype=np.float64)
    for row_i, rets in enumerate(etf_rets_list):
        for d_str, val in rets.items():
            M[row_i, date_to_idx[d_str]] = val
    M_mask = ~np.isnan(M)
    in_pool_mask = np.array([m["in_pool"] for m in etf_metas], dtype=bool)

    matched_counts: dict[str, int] = {"sector": 0, "index": 0}
    for b in target_boards:
        bundle_path = data_dir / f"bundle_{b}.json"
        bundle_obj: dict[str, Any] | None = None
        if bundle_path.exists():
            with bundle_path.open("r", encoding="utf-8") as f:
                bundle_obj = json.load(f)
        bundle_syms = (bundle_obj or {}).get("symbols") or {}

        for entry in boards[b]:
            sym_id = str(entry.get("id") or entry.get("symbol") or "")
            if not sym_id:
                continue
            sym_payload = bundle_syms.get(sym_id)
            sym_file_path = symbols_dir / f"{sym_id}.json"
            sym_file_obj: dict[str, Any] | None = None
            if sym_file_path.exists():
                with sym_file_path.open("r", encoding="utf-8") as f:
                    sym_file_obj = json.load(f)
            src_payload = sym_payload or sym_file_obj
            if not src_payload:
                continue

            t_rets = _extract_1d_returns(src_payload, max_days=max_days)
            if len(t_rets) < min_overlap:
                continue

            y0 = np.full(n_dates, np.nan, dtype=np.float64)
            for d_str, val in t_rets.items():
                col_i = date_to_idx.get(d_str)
                if col_i is not None:
                    y0[col_i] = val
            corr = _vec_pearson_corr(M, M_mask, y0, min_overlap=min_overlap)

            is_us = entry.get("category") == "美股" or sym_id.startswith("idx_us")
            if is_us:
                # Compatible with US-to-CN 1-trading-day timezone lag (including weekends/1-day holidays)
                y_lag1 = np.full(n_dates, np.nan, dtype=np.float64)
                for col_i, d_str in enumerate(all_dates):
                    dt = datetime.strptime(d_str, "%Y-%m-%d")
                    for delta in (1, 2, 3, 4):
                        prev_str = (dt - timedelta(days=delta)).strftime("%Y-%m-%d")
                        if prev_str in t_rets:
                            y_lag1[col_i] = t_rets[prev_str]
                            break
                corr_lag1 = _vec_pearson_corr(M, M_mask, y_lag1, min_overlap=min_overlap)
                corr = np.maximum(corr, corr_lag1)

            best_idx = int(np.argmax(corr))
            best_corr = float(corr[best_idx])
            if best_corr <= -1.5:
                continue

            # Prefer in-pool ETF if within tie tolerance
            if not in_pool_mask[best_idx]:
                pool_corrs = np.where(in_pool_mask, corr, -2.0)
                pool_best_idx = int(np.argmax(pool_corrs))
                if float(pool_corrs[pool_best_idx]) >= best_corr - in_pool_tie_tol:
                    best_idx = pool_best_idx
                    best_corr = float(pool_corrs[pool_best_idx])

            chosen = etf_metas[best_idx]
            best_etf = {
                "id": chosen["id"],
                "code": chosen["code"],
                "name": chosen["name"],
                "corr": round(best_corr, 3),
                "in_pool": bool(chosen["in_pool"]),
            }
            entry["best_etf"] = best_etf
            if sym_id in bundle_syms:
                bundle_syms[sym_id]["best_etf"] = best_etf
            if sym_file_obj is not None:
                sym_file_obj["best_etf"] = best_etf
                _atomic_write_json(sym_file_path, sym_file_obj)
            matched_counts[b] += 1

        if bundle_obj is not None:
            _atomic_write_json(bundle_path, bundle_obj)

    _atomic_write_json(latest_report_path, report_payload)
    logger.info(
        "Attached best_etf across %d ETFs (%d in-pool + %d extra): %s",
        n_etf,
        int(in_pool_mask.sum()),
        n_etf - int(in_pool_mask.sum()),
        matched_counts,
    )
    return matched_counts


def _compute_norm_flow(
    net_1d: float,
    inflow_1d: float | None,
    outflow_1d: float | None,
) -> float:
    """Normalize net_1d by total turnover (inflow_1d + outflow_1d) to remove sector size bias."""
    total_io = (float(inflow_1d) if inflow_1d is not None else 0.0) + (
        float(outflow_1d) if outflow_1d is not None else 0.0
    )
    if total_io > 0.0:
        return float(net_1d) / max(total_io, 1e-6)
    if float(net_1d) == 0.0:
        return 0.0
    return float(net_1d) / max(abs(float(net_1d)), 1e-6)


def _compute_sigma_60d(item: dict[str, Any]) -> float:
    """Compute 60-day daily return std (%) with a 0.3% floor from cached 1d bars."""
    bars = ((item.get("timeframes") or {}).get("1d") or {}).get("bars") or []
    closes: list[float] = []
    for bar in bars[-61:]:
        if isinstance(bar, dict) and bar.get("close") is not None:
            closes.append(float(bar["close"]))
    ret_pct = [
        (closes[i] / closes[i - 1] - 1.0) * 100.0
        for i in range(1, len(closes))
        if closes[i - 1] > 0.0
    ][-60:]
    if len(ret_pct) < 2:
        return 0.3
    mean = sum(ret_pct) / len(ret_pct)
    var = sum((r - mean) ** 2 for r in ret_pct) / (len(ret_pct) - 1)
    return max(math.sqrt(var), 0.3)


def _rank_by_score(items: list[tuple[str, float]], descending: bool = True) -> dict[str, int]:
    """Rank (code, score) pairs 1..N with code ascending as tie-breaker."""
    sorted_items = sorted(
        items,
        key=lambda kv: (-kv[1] if descending else kv[1], kv[0]),
    )
    return {code: idx for idx, (code, _) in enumerate(sorted_items, start=1)}


def compute_sector_flow_signals(
    history_days: list[dict[str, Any]],
    latest_by_code: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Compute mutually-exclusive 'accumulation' / 'distribution' divergence signals for THS sectors.

    Uses double-normalized cross-sectional ranks:
    - norm_flow = net_1d / (inflow_1d + outflow_1d) -> norm_inflow_rank / norm_outflow_rank
    - norm_ret_1d = change_pct / sigma_60d -> norm_chg_rank (and norm_ret_Nd -> norm_cum_chg_rank)
    """
    total = len(latest_by_code)
    if total == 0:
        return {}

    top25 = max(1, int(round(0.25 * total)))
    top30 = max(1, int(round(0.30 * total)))

    # Resolve or backfill normalized metrics for latest_by_code
    norm_flow_by_code: dict[str, float] = {}
    norm_ret_1d_by_code: dict[str, float] = {}
    raw_chg_for_rank: list[tuple[str, float]] = []
    for code, latest in latest_by_code.items():
        if latest.get("norm_flow") is not None:
            norm_flow_by_code[code] = float(latest["norm_flow"])
        elif latest.get("net_1d") is not None:
            norm_flow_by_code[code] = _compute_norm_flow(
                float(latest["net_1d"]),
                latest.get("inflow_1d"),
                latest.get("outflow_1d"),
            )

        if latest.get("norm_ret_1d") is not None:
            norm_ret_1d_by_code[code] = float(latest["norm_ret_1d"])
        elif latest.get("change_pct") is not None:
            sigma = (
                max(float(latest["sigma_60d"]), 0.3)
                if latest.get("sigma_60d") is not None
                else 1.0
            )
            norm_ret_1d_by_code[code] = float(latest["change_pct"]) / sigma

        raw_chg_for_rank.append(
            (
                code,
                float(latest["change_pct"]) if latest.get("change_pct") is not None else float("-inf"),
            )
        )

    chg_rank_by_code = _rank_by_score(raw_chg_for_rank, descending=True)

    if all(latest.get("norm_inflow_rank") is not None for latest in latest_by_code.values()):
        norm_inflow_rank_by_code = {
            c: int(latest["norm_inflow_rank"]) for c, latest in latest_by_code.items()
        }
    else:
        norm_inflow_rank_by_code = _rank_by_score(
            [(c, norm_flow_by_code.get(c, float("-inf"))) for c in latest_by_code],
            descending=True,
        )

    if all(latest.get("norm_outflow_rank") is not None for latest in latest_by_code.values()):
        norm_outflow_rank_by_code = {
            c: int(latest["norm_outflow_rank"]) for c, latest in latest_by_code.items()
        }
    else:
        norm_outflow_rank_by_code = _rank_by_score(
            [(c, norm_flow_by_code.get(c, float("inf"))) for c in latest_by_code],
            descending=False,
        )

    if all(latest.get("norm_chg_rank") is not None for latest in latest_by_code.values()):
        norm_chg_rank_by_code = {
            c: int(latest["norm_chg_rank"]) for c, latest in latest_by_code.items()
        }
    else:
        norm_chg_rank_by_code = _rank_by_score(
            [(c, norm_ret_1d_by_code.get(c, float("-inf"))) for c in latest_by_code],
            descending=True,
        )

    recent_days = history_days[-5:] if history_days else []
    n_days = len(recent_days)
    min_hits = math.ceil(0.75 * n_days) if n_days >= 3 else 0
    acc_hits_by_code: dict[str, int] = {c: 0 for c in latest_by_code}
    dist_hits_by_code: dict[str, int] = {c: 0 for c in latest_by_code}
    cum_factor_by_code: dict[str, float] = {c: 1.0 for c in latest_by_code}
    has_chg_by_code: dict[str, bool] = {c: False for c in latest_by_code}

    if n_days >= 3:
        for day in recent_days:
            day_recs: dict[str, dict[str, Any]] = {}
            day_items = day.get("items")
            if isinstance(day_items, list):
                for rec in day_items:
                    c = str(rec.get("code") or "")
                    if c:
                        day_recs[c] = rec
            elif isinstance(day.get("by_code"), dict):
                for c, rec in day["by_code"].items():
                    day_recs[str(c)] = rec

            day_norm_flow: dict[str, float] = {}
            for c, rec in day_recs.items():
                if rec.get("norm_flow") is not None:
                    day_norm_flow[c] = float(rec["norm_flow"])
                elif rec.get("net_1d") is not None:
                    day_norm_flow[c] = _compute_norm_flow(
                        float(rec["net_1d"]),
                        rec.get("inflow_1d"),
                        rec.get("outflow_1d"),
                    )

            if day_recs and all(r.get("norm_inflow_rank") is not None for r in day_recs.values()):
                day_in_rank = {c: int(r["norm_inflow_rank"]) for c, r in day_recs.items()}
            else:
                day_in_rank = _rank_by_score(list(day_norm_flow.items()), descending=True)

            if day_recs and all(r.get("norm_outflow_rank") is not None for r in day_recs.values()):
                day_out_rank = {c: int(r["norm_outflow_rank"]) for c, r in day_recs.items()}
            else:
                day_out_rank = _rank_by_score(list(day_norm_flow.items()), descending=False)

            for code in latest_by_code:
                rec = day_recs.get(code)
                if rec is None:
                    continue
                chg = rec.get("change_pct")
                if chg is not None:
                    cum_factor_by_code[code] *= 1.0 + float(chg) / 100.0
                    has_chg_by_code[code] = True
                nf = day_norm_flow.get(code)
                r_in = day_in_rank.get(code)
                r_out = day_out_rank.get(code)
                if nf is not None and r_in is not None and r_in <= top30 and nf > 0.0:
                    acc_hits_by_code[code] += 1
                if nf is not None and r_out is not None and r_out <= top30 and nf < 0.0:
                    dist_hits_by_code[code] += 1

    norm_ret_nd_by_code: dict[str, float] = {}
    if n_days >= 3:
        sqrt_n = math.sqrt(n_days)
        for code, latest in latest_by_code.items():
            if not has_chg_by_code[code]:
                continue
            cum_ret_nd = (cum_factor_by_code[code] - 1.0) * 100.0
            sigma = (
                max(float(latest["sigma_60d"]), 0.3)
                if latest.get("sigma_60d") is not None
                else 1.0
            )
            norm_ret_nd_by_code[code] = cum_ret_nd / (sigma * sqrt_n)

    m_cum = len(norm_ret_nd_by_code)
    norm_cum_chg_rank_by_code = _rank_by_score(list(norm_ret_nd_by_code.items()), descending=True)

    signals: dict[str, dict[str, Any]] = {}

    for code, latest in latest_by_code.items():
        norm_flow = norm_flow_by_code.get(code)
        norm_inflow_rank = norm_inflow_rank_by_code.get(code)
        norm_outflow_rank = norm_outflow_rank_by_code.get(code)
        norm_chg_rank = norm_chg_rank_by_code.get(code)
        change_pct = latest.get("change_pct")
        chg_rank = chg_rank_by_code[code]

        acc_reason: str | None = None
        dist_reason: str | None = None

        # Rule A: single-day double-normalized divergence
        if (
            norm_inflow_rank is not None
            and norm_flow is not None
            and change_pct is not None
            and norm_chg_rank is not None
            and norm_inflow_rank <= top25
            and norm_flow > 0.0
            and norm_chg_rank > total // 2
        ):
            acc_reason = f"一日·占#{norm_inflow_rank}/波#{norm_chg_rank}"

        if (
            norm_outflow_rank is not None
            and norm_flow is not None
            and change_pct is not None
            and norm_chg_rank is not None
            and norm_outflow_rank <= top25
            and norm_flow < 0.0
            and norm_chg_rank <= (total + 1) // 2
        ):
            dist_reason = f"一日·出#{norm_outflow_rank}/波#{norm_chg_rank}"

        # Rule B: multi-day persistence double-normalized divergence (3 <= N <= 5)
        if n_days >= 3:
            acc_hits = acc_hits_by_code[code]
            dist_hits = dist_hits_by_code[code]
            norm_cum_chg_rank = norm_cum_chg_rank_by_code.get(code)
            if (
                acc_reason is None
                and acc_hits >= min_hits
                and norm_cum_chg_rank is not None
                and norm_cum_chg_rank > m_cum // 2
            ):
                acc_reason = f"{n_days}日{acc_hits}天前30%·波#{norm_cum_chg_rank}"
            if (
                dist_reason is None
                and dist_hits >= min_hits
                and norm_cum_chg_rank is not None
                and norm_cum_chg_rank <= (m_cum + 1) // 2
            ):
                dist_reason = f"{n_days}日{dist_hits}天前30%·波#{norm_cum_chg_rank}"

        # Strict mutual exclusion adjudicated by latest norm_flow sign
        if acc_reason and dist_reason:
            if norm_flow is not None and norm_flow > 0.0:
                sig, reason = "accumulation", acc_reason
            elif norm_flow is not None and norm_flow < 0.0:
                sig, reason = "distribution", dist_reason
            else:
                sig, reason = None, None
        elif acc_reason:
            sig, reason = "accumulation", acc_reason
        elif dist_reason:
            sig, reason = "distribution", dist_reason
        else:
            sig, reason = None, None

        signals[code] = {
            "flow_signal": sig,
            "flow_signal_reason": reason,
            "chg_rank": chg_rank,
            "norm_chg_rank": norm_chg_rank,
        }

    return signals


def _load_or_fetch_ths_fund_flow(cache_dir: Path, skip_fetch: bool) -> dict[str, Any]:
    """Fetch THS industry fund flow (or read cached data/cache/ths_fund_flow.json when skip_fetch)."""
    flow_cache_path = cache_dir / "ths_fund_flow.json"
    if not skip_fetch:
        try:
            return fetch_ths_industry_fund_flow(cache_dir)
        except Exception as exc:  # noqa: BLE001
            logger.warning("fetch_ths_industry_fund_flow failed (%s); falling back to cache", exc)

    if flow_cache_path.exists():
        try:
            with flow_cache_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to read %s: %s", flow_cache_path, exc)
    return {}


def _detect_snapshot_slot(
    intraday: bool,
    explicit_slot: str | None = None,
    now: datetime | None = None,
) -> str:
    """Resolve snapshot slot label ('close', '10:30', '11:30', '14:00', '15:00')."""
    if explicit_slot is not None and str(explicit_slot).strip():
        return str(explicit_slot).strip()
    if not intraday:
        return "close"
    tz_bj = timezone(timedelta(hours=8))
    bj_now = now.astimezone(tz_bj) if now is not None else datetime.now(tz_bj)
    hm = (bj_now.hour, bj_now.minute)
    if hm < (11, 30):
        return "10:30"
    if hm < (14, 0):
        return "11:30"
    if hm < (15, 0):
        return "14:00"
    return "15:00"


def _attach_sector_fund_flow_and_signals(
    sector_ranked: list[dict[str, Any]],
    fund_flow_payload: dict[str, Any],
    history_path: Path = DEFAULT_THS_FLOW_HISTORY_PATH,
    persist_history: bool = True,
    reference_trading_date: str | None = None,
) -> tuple[str | None, int]:
    """Rank THS fund flow, persist 30-day snapshot, compute signals, and attach to sector items."""
    by_code_raw = fund_flow_payload.get("by_code") or {}
    by_name_raw = fund_flow_payload.get("by_name") or {}
    updated_at = fund_flow_payload.get("updated_at")

    sector_dates = [str(it["latest_date"]) for it in sector_ranked if it.get("latest_date")]
    snapshot_date = max(sector_dates) if sector_dates else None

    flow_rows: list[dict[str, Any]] = []
    raw_by_code: dict[str, dict[str, Any]] = {}
    for item in sector_ranked:
        code = str(item.get("code") or "")
        name = str(item.get("name") or "")
        raw = by_code_raw.get(code) or by_name_raw.get(name) or {}
        if not raw or raw.get("net_1d") is None:
            continue
        net_1d = float(raw["net_1d"])
        change_pct = round(float(item.get("change_pct", 0.0)), 2)
        norm_flow = _compute_norm_flow(net_1d, raw.get("inflow_1d"), raw.get("outflow_1d"))
        sigma_60d = _compute_sigma_60d(item)
        norm_ret_1d = change_pct / sigma_60d
        raw_by_code[code] = raw
        flow_rows.append(
            {
                "code": code,
                "name": name,
                "net_1d": net_1d,
                "change_pct": change_pct,
                "norm_flow": round(norm_flow, 6),
                "sigma_60d": round(sigma_60d, 4),
                "norm_ret_1d": round(norm_ret_1d, 4),
            }
        )

    # Raw & normalized cross-sectional ranks (1..N, code ascending tie-breaker)
    inflow_sorted = sorted(flow_rows, key=lambda r: (-r["net_1d"], r["code"]))
    for idx, row in enumerate(inflow_sorted, start=1):
        row["inflow_rank"] = idx

    outflow_sorted = sorted(flow_rows, key=lambda r: (r["net_1d"], r["code"]))
    for idx, row in enumerate(outflow_sorted, start=1):
        row["outflow_rank"] = idx

    norm_inflow_sorted = sorted(flow_rows, key=lambda r: (-r["norm_flow"], r["code"]))
    for idx, row in enumerate(norm_inflow_sorted, start=1):
        row["norm_inflow_rank"] = idx

    norm_outflow_sorted = sorted(flow_rows, key=lambda r: (r["norm_flow"], r["code"]))
    for idx, row in enumerate(norm_outflow_sorted, start=1):
        row["norm_outflow_rank"] = idx

    norm_chg_sorted = sorted(flow_rows, key=lambda r: (-r["norm_ret_1d"], r["code"]))
    for idx, row in enumerate(norm_chg_sorted, start=1):
        row["norm_chg_rank"] = idx

    latest_by_code: dict[str, dict[str, Any]] = {row["code"]: row for row in inflow_sorted}

    # Load existing history
    if history_path.exists():
        try:
            with history_path.open("r", encoding="utf-8") as f:
                history_obj = json.load(f)
            if not isinstance(history_obj, dict) or not isinstance(history_obj.get("days"), list):
                history_obj = {"days": []}
        except Exception:  # noqa: BLE001
            history_obj = {"days": []}
    else:
        history_obj = {"days": []}

    days_list: list[dict[str, Any]] = [
        d for d in history_obj.get("days", []) if isinstance(d, dict) and d.get("date")
    ]

    if reference_trading_date and snapshot_date and snapshot_date < reference_trading_date:
        logger.warning(
            "Skipping THS fund flow history update: snapshot_date=%s < reference_trading_date=%s (cross-day guard)",
            snapshot_date,
            reference_trading_date,
        )
    elif snapshot_date and inflow_sorted:
        day_entry = {
            "date": snapshot_date,
            "items": [
                {
                    "code": r["code"],
                    "name": r["name"],
                    "net_1d": r["net_1d"],
                    "inflow_rank": r["inflow_rank"],
                    "outflow_rank": r["outflow_rank"],
                    "change_pct": r["change_pct"],
                    "norm_flow": r["norm_flow"],
                    "norm_inflow_rank": r["norm_inflow_rank"],
                    "norm_outflow_rank": r["norm_outflow_rank"],
                    "sigma_60d": r["sigma_60d"],
                    "norm_ret_1d": r["norm_ret_1d"],
                    "norm_chg_rank": r["norm_chg_rank"],
                }
                for r in inflow_sorted
            ],
        }
        days_list = [d for d in days_list if d.get("date") != snapshot_date]
        days_list.append(day_entry)
        days_list.sort(key=lambda d: str(d["date"]))
        days_list = days_list[-MAX_THS_FLOW_HISTORY_DAYS:]
        history_obj = {"updated_at": updated_at, "days": days_list}
        if persist_history:
            _atomic_write_json(history_path, history_obj)

    signals = compute_sector_flow_signals(days_list, latest_by_code)

    for item in sector_ranked:
        code = str(item.get("code") or "")
        raw = raw_by_code.get(code)
        latest = latest_by_code.get(code)
        sig = signals.get(code, {})
        if raw and latest:
            item["fund_flow"] = {
                "net_1d": raw.get("net_1d"),
                "net_3d": raw.get("net_3d"),
                "net_5d": raw.get("net_5d"),
                "net_10d": raw.get("net_10d"),
                "net_20d": raw.get("net_20d"),
                "inflow_1d": raw.get("inflow_1d"),
                "outflow_1d": raw.get("outflow_1d"),
                "inflow_rank": latest["inflow_rank"],
                "outflow_rank": latest["outflow_rank"],
                "chg_rank": sig.get("chg_rank"),
                "norm_flow": latest["norm_flow"],
                "norm_inflow_rank": latest["norm_inflow_rank"],
                "norm_outflow_rank": latest["norm_outflow_rank"],
                "sigma_60d": latest["sigma_60d"],
                "norm_ret_1d": latest["norm_ret_1d"],
                "norm_chg_rank": latest["norm_chg_rank"],
                "lead_stock": raw.get("lead_stock"),
                "lead_pct": raw.get("lead_pct"),
                "updated_at": updated_at,
            }
        else:
            item["fund_flow"] = None

        item["flow_signal"] = sig.get("flow_signal")
        item["flow_signal_reason"] = sig.get("flow_signal_reason")

    return updated_at, len(days_list)


def _analyze_items_batch(
    metas: list[dict[str, Any]],
    cache_dir: Path,
    timeframes: list[str],
    settings: dict[str, Any],
    history_1d_dir: Path | None = None,
    proc_workers: int | None = None,
) -> list[dict[str, Any]]:
    """Run _analyze_one_item in parallel processes for >2 items or sequentially for small batches."""
    if not metas:
        return []
    workers = proc_workers if proc_workers is not None else min(os.cpu_count() or 4, 6)
    analyzed: list[dict[str, Any]] = []
    if len(metas) > 2:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futs = [
                pool.submit(_analyze_one_item, meta, cache_dir, timeframes, settings, history_1d_dir)
                for meta in metas
            ]
            for fut in futs:
                res = fut.result()
                if res is not None:
                    analyzed.append(res)
    else:
        for meta in metas:
            res = _analyze_one_item(meta, cache_dir, timeframes, settings, history_1d_dir)
            if res is not None:
                analyzed.append(res)
    return analyzed


def _parse_shard(shard_spec: str | None) -> tuple[int, int] | None:
    """Parse '<idx>/<total>' shard specification."""
    if not shard_spec:
        return None
    parts = shard_spec.strip().split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid --shard format '{shard_spec}', expected '<idx>/<total>'")
    idx = int(parts[0])
    total = int(parts[1])
    if total <= 0 or not (0 <= idx < total):
        raise ValueError(f"Invalid --shard range '{shard_spec}', expected 0 <= idx < total")
    return idx, total


def _build_extra_shard_entry(item: dict[str, Any]) -> dict[str, Any]:
    """Build compact shard entry for extra ETFs (retaining _raw_factors for merge-stage scoring)."""
    item_id = str(item.get("id") or item["symbol"])
    return {
        "id": item_id,
        "symbol": item["symbol"],
        "code": str(item.get("code") or item["symbol"]),
        "board": "etf_extra",
        "in_pool": False,
        "name": item["name"],
        "exchange": item.get("exchange", ""),
        "category": item.get("category", ""),
        "sub_category": item.get("sub_category", ""),
        "latest_close": item["latest_close"],
        "change_pct": item["change_pct"],
        "latest_date": item.get("latest_date"),
        "scores": item["scores"],
        "total_score": item["total_score"],
        "near_levels_count": item["near_levels_count"],
        "min_distance_pct": item["min_distance_pct"],
        "primary_interaction": item["primary_interaction"],
        "primary_interaction_label": item["primary_interaction_label"],
        "skip_candle_patterns": bool(item.get("skip_candle_patterns", False)),
        "underlying_benchmark": item.get("underlying_benchmark"),
        "_raw_factors": item.get("_raw_factors"),
    }


def run_extra_etfs_pipeline(
    skip_fetch: bool = False,
    shard: str | None = None,
    extra_limit: int | None = None,
    settings_path: Path | str | None = None,
    extra_universe_path: Path | str = DEFAULT_EXTRA_UNIVERSE_PATH,
) -> dict[str, Any]:
    """Fetch/analyze out-of-pool non-money ETFs for one shard and export symbols_extra + extra_shards."""
    t0 = time.perf_counter()
    settings = load_settings(settings_path or DEFAULT_SETTINGS_PATH)
    ds_cfg = settings.get("data_source", {})
    cache_dir = ROOT_DIR / ds_cfg.get("cache", {}).get("dir", "data/cache")
    timeframes = list(settings.get("analysis", {}).get("timeframes", ["1w", "1d", "1h"]))

    out_cfg = settings.get("output", {})
    latest_report_path = ROOT_DIR / out_cfg.get("latest_report_path", "web/data/latest_report.json")
    data_dir = latest_report_path.parent
    symbols_extra_dir = data_dir / "symbols_extra"
    history_1d_dir = data_dir / "history_1d"
    extra_shards_dir = data_dir / "extra_shards"
    symbols_extra_dir.mkdir(parents=True, exist_ok=True)
    history_1d_dir.mkdir(parents=True, exist_ok=True)
    extra_shards_dir.mkdir(parents=True, exist_ok=True)

    uni_path = Path(extra_universe_path)
    if uni_path.exists():
        extra_list = load_extra_etf_universe(uni_path)
    else:
        logger.info("Extra ETF universe %s not found; discovering via Eastmoney...", uni_path)
        extra_list = discover_extra_etfs()
        save_extra_etf_universe(extra_list, uni_path)

    if extra_limit is not None and extra_limit > 0:
        extra_list = extra_list[:extra_limit]

    parsed_shard = _parse_shard(shard)
    shard_idx = parsed_shard[0] if parsed_shard is not None else 0
    if parsed_shard is not None:
        _, total_shards = parsed_shard
        selected = [it for idx, it in enumerate(extra_list) if idx % total_shards == shard_idx]
    else:
        selected = list(extra_list)

    metas: list[dict[str, Any]] = []
    for raw in selected:
        m = dict(raw)
        sym = str(m["symbol"])
        m["id"] = sym
        m["code"] = str(m.get("code") or sym)
        m["board"] = "etf_extra"
        m["in_pool"] = False
        m.setdefault("source", "tencent")
        m.setdefault("query_symbol", f"{m.get('exchange', '')}{sym}")
        m.setdefault("allow_empty_1h", True)
        metas.append(m)

    if not skip_fetch and metas:
        logger.info("Fetching %d extra ETFs for shard %s...", len(metas), shard or "0/1")
        fetch_extra_etfs(metas, cache_dir=cache_dir)

    logger.info("Analyzing %d extra ETFs for shard %s...", len(metas), shard or "0/1")
    analyzed = _analyze_items_batch(
        metas,
        cache_dir=cache_dir,
        timeframes=timeframes,
        settings=settings,
        history_1d_dir=history_1d_dir,
    )

    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    shard_entries: list[dict[str, Any]] = []
    for item in analyzed:
        item_id = str(item.get("id") or item["symbol"])
        item["generated_at"] = generated_at
        shard_entries.append(_build_extra_shard_entry(item))

        compact_item = _compact_symbol_for_bundle(item)
        compact_item.pop("_raw_factors", None)
        compact_item["format"] = "compact_v1"
        _atomic_write_json(symbols_extra_dir / f"{item_id}.json", compact_item)

    shard_path = extra_shards_dir / f"shard_{shard_idx}.json"
    _atomic_write_json(shard_path, shard_entries)

    elapsed = round(time.perf_counter() - t0, 2)
    logger.info("Extra ETF shard %d completed in %.2fs (%d/%d analyzed)", shard_idx, elapsed, len(shard_entries), len(metas))
    return {
        "shard_idx": shard_idx,
        "requested": len(metas),
        "analyzed": len(shard_entries),
        "elapsed_seconds": elapsed,
        "shard_path": str(shard_path),
    }


def merge_extra_etfs_pipeline(settings_path: Path | str | None = None) -> dict[str, Any]:
    """Merge extra_shards/shard_*.json, compute cross-sectional factors, export etf_extra_index.json, and clean up."""
    t0 = time.perf_counter()
    settings = load_settings(settings_path or DEFAULT_SETTINGS_PATH)
    out_cfg = settings.get("output", {})
    latest_report_path = ROOT_DIR / out_cfg.get("latest_report_path", "web/data/latest_report.json")
    data_dir = latest_report_path.parent
    extra_shards_dir = data_dir / "extra_shards"
    index_path = data_dir / "etf_extra_index.json"

    items: list[dict[str, Any]] = []
    if extra_shards_dir.exists():
        for shard_file in sorted(extra_shards_dir.glob("shard_*.json")):
            with shard_file.open("r", encoding="utf-8") as f:
                part = json.load(f)
            if isinstance(part, list):
                items.extend(part)

    # Sort by total_score desc, min_distance_pct asc, id asc for deterministic ranking
    items.sort(
        key=lambda x: (
            -float(x.get("total_score", 0.0)),
            float(x["min_distance_pct"]) if x.get("min_distance_pct") is not None else 9999.0,
            str(x.get("id") or x.get("symbol") or ""),
        )
    )
    for rank_idx, item in enumerate(items, start=1):
        item["rank"] = rank_idx
        item["in_pool"] = False

    score_board_factors(items)
    for item in items:
        item.pop("_raw_factors", None)

    trading_dates = [str(it["latest_date"]) for it in items if it.get("latest_date")]
    trading_date = max(trading_dates) if trading_dates else None
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")

    payload = {
        "generated_at": generated_at,
        "trading_date": trading_date,
        "count": len(items),
        "items": items,
    }
    _atomic_write_json(index_path, payload)

    if extra_shards_dir.exists():
        shutil.rmtree(extra_shards_dir, ignore_errors=True)

    symbols_dir = ROOT_DIR / out_cfg.get("symbols_dir", "web/data/symbols")
    _attach_best_etf_to_boards(data_dir=data_dir, symbols_dir=symbols_dir)

    elapsed = round(time.perf_counter() - t0, 2)
    logger.info("Merged %d extra ETFs into %s in %.2fs", len(items), index_path, elapsed)
    return {
        "count": len(items),
        "trading_date": trading_date,
        "elapsed_seconds": elapsed,
        "index_path": str(index_path),
    }


def _compute_latest_1h_bar_time(etf_items: list[dict[str, Any]]) -> str | None:
    """Compute max last-1h-bar timestamp formatted in Asia/Shanghai as 'YYYY-MM-DD HH:MM'."""
    tz_cst = ZoneInfo("Asia/Shanghai")
    latest_ts: int | None = None
    for item in etf_items:
        bars = ((item.get("timeframes") or {}).get("1h") or {}).get("bars") or []
        if not bars:
            continue
        last_bar = bars[-1]
        if isinstance(last_bar, dict):
            raw_time = last_bar.get("time")
        elif isinstance(last_bar, (list, tuple)) and last_bar:
            raw_time = last_bar[0]
        else:
            raw_time = None
        if raw_time is None:
            continue
        try:
            ts = int(raw_time)
        except (TypeError, ValueError):
            continue
        if latest_ts is None or ts > latest_ts:
            latest_ts = ts
    if latest_ts is None:
        return None
    return datetime.fromtimestamp(latest_ts, tz=tz_cst).strftime("%Y-%m-%d %H:%M")


def run_pipeline(
    skip_fetch: bool = False,
    enable_ai: bool = False,
    symbols: list[str] | None = None,
    settings_path: Path | str | None = None,
    universe_path: Path | str | None = None,
    boards: list[str] | None = None,
    intraday: bool = False,
    snapshot_slot: str | None = None,
) -> dict[str, Any]:
    """Execute the end-to-end daily Price Action pipeline across all boards and overwrite web/data JSONs."""
    t0 = time.perf_counter()
    resolved_slot = _detect_snapshot_slot(intraday=intraday, explicit_slot=snapshot_slot)
    update_mode = "intraday" if intraday else "post_close"
    settings = load_settings(settings_path or DEFAULT_SETTINGS_PATH)
    if enable_ai:
        settings.setdefault("ai_review", {})["enabled"] = True

    ds_cfg = settings.get("data_source", {})
    cache_dir = ROOT_DIR / ds_cfg.get("cache", {}).get("dir", "data/cache")
    timeframes = list(settings.get("analysis", {}).get("timeframes", ["1w", "1d", "1h"]))

    out_cfg = settings.get("output", {})
    latest_report_path = ROOT_DIR / out_cfg.get("latest_report_path", "web/data/latest_report.json")
    symbols_dir = ROOT_DIR / out_cfg.get("symbols_dir", "web/data/symbols")
    history_1d_dir = latest_report_path.parent / "history_1d"

    sym_set = set(symbols) if symbols else None
    board_items_meta: dict[str, list[dict[str, Any]]] = {}

    if universe_path is not None:
        uni_path = Path(universe_path)
        etfs = load_universe(uni_path)
        for e in etfs:
            e.setdefault("id", str(e["symbol"]))
            e.setdefault("code", str(e["symbol"]))
            e.setdefault("board", "etf")
        if sym_set:
            etfs = [e for e in etfs if e["symbol"] in sym_set or e["id"] in sym_set]
        board_items_meta["etf"] = etfs
        selected_boards = ["etf"]
    else:
        selected_boards = boards if boards is not None else get_board_names()
        for b in selected_boards:
            items = load_board_universe(b)
            if sym_set:
                items = [
                    it for it in items
                    if it.get("id") in sym_set or it.get("symbol") in sym_set or it.get("code") in sym_set
                ]
            board_items_meta[b] = items

    total_targets = sum(len(v) for v in board_items_meta.values())
    fetch_stats = {
        "mode": "skip_fetch" if skip_fetch else ("intraday" if intraday else "full"),
        "ok": total_targets,
        "failed": 0,
    }
    if not skip_fetch:
        logger.info("Fetching latest OHLCV data for %d symbols across %s (intraday=%s)...", total_targets, selected_boards, intraday)
        slot_arg = resolved_slot if intraday else None
        if universe_path is not None:
            fetch_results = fetch_all(
                universe_path=Path(universe_path),
                symbols=symbols,
                intraday=intraday,
                snapshot_slot=slot_arg,
            )
        elif sym_set:
            fetch_results = []
            for b in selected_boards:
                if board_items_meta[b]:
                    fetch_results.extend(
                        fetch_board(b, symbols=symbols, intraday=intraday, snapshot_slot=slot_arg)
                    )
        else:
            all_board_res = fetch_all_boards(
                selected_boards,
                intraday=intraday,
                snapshot_slot=slot_arg,
            )
            fetch_results = [r for res_list in all_board_res.values() for r in res_list]

        ok_cnt = sum(1 for r in fetch_results if r.get("ok"))
        fail_list = [r for r in fetch_results if not r.get("ok")]
        fetch_stats["ok"] = ok_cnt
        fetch_stats["failed"] = len(fail_list)
        logger.info("Fetch finished: %d/%d succeeded, %d failed", ok_cnt, len(fetch_results), len(fail_list))
        for r in fail_list:
            logger.warning("Fetch failed %s (%s): %s", r.get("id") or r["symbol"], r.get("name", ""), r.get("error"))

    proc_workers = min(os.cpu_count() or 4, 6)
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    symbols_dir.mkdir(parents=True, exist_ok=True)
    history_1d_dir.mkdir(parents=True, exist_ok=True)
    active_ids: set[str] = set()
    boards_report: dict[str, list[dict[str, Any]]] = {}
    bundles_by_board: dict[str, dict[str, dict[str, Any]]] = {}
    all_trading_dates: list[str] = []
    ranked_by_board: dict[str, list[dict[str, Any]]] = {}

    for b in selected_boards:
        metas = board_items_meta[b]
        logger.info("Running 3-timeframe Price Action analysis for board '%s' (%d items)...", b, len(metas))
        analyzed = _analyze_items_batch(
            metas,
            cache_dir=cache_dir,
            timeframes=timeframes,
            settings=settings,
            history_1d_dir=history_1d_dir,
            proc_workers=proc_workers,
        )

        ranked = rank_universe(analyzed)
        score_board_factors(ranked)
        for item in ranked:
            item.pop("_raw_factors", None)

        ranked = review_top_symbols(ranked, settings)
        all_trading_dates.extend(str(r["latest_date"]) for r in ranked if r.get("latest_date"))
        ranked_by_board[b] = ranked

    fund_flow_updated_at: str | None = None
    fund_flow_history_days = 0
    if "sector" in ranked_by_board:
        etf_dates = [
            str(r["latest_date"])
            for r in ranked_by_board.get("etf", [])
            if r.get("latest_date")
        ]
        reference_trading_date = max(etf_dates) if etf_dates else None
        flow_payload = _load_or_fetch_ths_fund_flow(cache_dir=cache_dir, skip_fetch=skip_fetch)
        fund_flow_updated_at, fund_flow_history_days = _attach_sector_fund_flow_and_signals(
            ranked_by_board["sector"],
            flow_payload,
            history_path=DEFAULT_THS_FLOW_HISTORY_PATH,
            persist_history=not intraday and not skip_fetch and not symbols,
            reference_trading_date=reference_trading_date,
        )

    for b in selected_boards:
        ranked = ranked_by_board[b]
        board_entries: list[dict[str, Any]] = []
        bundle_items: dict[str, dict[str, Any]] = {}
        for item in ranked:
            item_id = str(item.get("id") or item["symbol"])
            active_ids.add(item_id)
            ai_note = item.get("ai_review")
            item["ai_note"] = ai_note
            item["generated_at"] = generated_at

            compact_single = _compact_symbol_for_bundle(item, keep_near_levels=True)
            compact_single["format"] = "compact_v1"
            _atomic_write_json(symbols_dir / f"{item_id}.json", compact_single)
            board_entries.append(_build_report_entry(item, ai_note))
            bundle_items[item_id] = _compact_symbol_for_bundle(item)

        boards_report[b] = board_entries
        bundles_by_board[b] = bundle_items

    core_trading_dates = [
        str(r["latest_date"])
        for b_name in ("etf", "sector")
        for r in ranked_by_board.get(b_name, [])
        if r.get("latest_date")
    ]
    trading_date = (
        max(core_trading_dates)
        if core_trading_dates
        else (max(all_trading_dates) if all_trading_dates else None)
    )
    latest_1h_bar_time = _compute_latest_1h_bar_time(ranked_by_board.get("etf", []))
    if intraday and (snapshot_slot is None or not str(snapshot_slot).strip()) and latest_1h_bar_time:
        bar_hhmm = latest_1h_bar_time[-5:]
        if bar_hhmm in ("10:30", "11:30", "14:00", "15:00"):
            resolved_slot = bar_hhmm
    data_version = f"{trading_date}|{'intraday' if intraday else 'post_close'}|{resolved_slot}|{generated_at[-8:].replace(':', '')}"

    for b in selected_boards:
        bundle_items = bundles_by_board.get(b, {})
        bundle_payload = {
            "format": "compact_v1",
            "board": b,
            "trading_date": trading_date,
            "generated_at": generated_at,
            "update_mode": update_mode,
            "snapshot_slot": resolved_slot,
            "latest_1h_bar_time": latest_1h_bar_time,
            "data_version": data_version,
            "count": len(bundle_items),
            "symbols": bundle_items,
        }
        _atomic_write_json(latest_report_path.parent / f"bundle_{b}.json", bundle_payload)

    # Remove stale symbol JSONs and legacy Eastmoney/Tencent sector files if running full multi-board universe
    if not symbols and universe_path is None and boards is None:
        for old_file in symbols_dir.glob("*.json"):
            if old_file.stem not in active_ids:
                old_file.unlink(missing_ok=True)
        for pattern in ("sec_sh*.json", "sec_sz*.json"):
            for old_hist in history_1d_dir.glob(pattern):
                old_hist.unlink(missing_ok=True)

    etf_items = boards_report.get("etf", [])
    board_counts = {b: len(boards_report[b]) for b in selected_boards}
    total_exported = sum(board_counts.values())

    report_payload = {
        "generated_at": generated_at,
        "trading_date": trading_date,
        "update_mode": update_mode,
        "snapshot_slot": resolved_slot,
        "latest_1h_bar_time": latest_1h_bar_time,
        "data_version": data_version,
        "universe_count": total_exported,
        "board_counts": board_counts,
        "fetch_mode": fetch_stats["mode"],
        "fetch_stats": fetch_stats,
        "ai_review_enabled": bool(settings.get("ai_review", {}).get("enabled", False)),
        "weights": settings.get("analysis", {}).get("weights", {"1w": 3, "1d": 2, "1h": 1}),
        "fund_flow_updated_at": fund_flow_updated_at,
        "fund_flow_history_days": fund_flow_history_days,
        "items": etf_items,
        "boards": boards_report,
    }
    _atomic_write_json(latest_report_path, report_payload)
    _attach_best_etf_to_boards(data_dir=latest_report_path.parent, symbols_dir=symbols_dir)
    agent_summary = export_agent_layer(
        data_dir=latest_report_path.parent,
        symbols_dir=symbols_dir,
        ths_flow_history_path=DEFAULT_THS_FLOW_HISTORY_PATH,
    )

    elapsed = round(time.perf_counter() - t0, 2)
    logger.info(
        "Pipeline completed in %.2fs: %d symbols exported %s (trading_date=%s)",
        elapsed,
        total_exported,
        board_counts,
        trading_date,
    )
    return {
        "generated_at": generated_at,
        "trading_date": trading_date,
        "update_mode": update_mode,
        "snapshot_slot": resolved_slot,
        "data_version": data_version,
        "universe_count": total_exported,
        "board_counts": board_counts,
        "elapsed_seconds": elapsed,
        "fetch_stats": fetch_stats,
        "top5": etf_items[:5],
        "boards_top5": {b: boards_report[b][:5] for b in selected_boards},
    }


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    _configure_stdio_utf8()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Run daily multi-board Price Action pipeline")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--full", action="store_true", help="Fetch latest data from network then analyze (default)")
    mode_group.add_argument("--skip-fetch", action="store_true", help="Skip network fetch and analyze local data/cache")
    parser.add_argument("--ai", action="store_true", help="Force enable AI review for Top-N symbols (rate-limited)")
    parser.add_argument("--symbols", nargs="+", help="Optional subset of symbol IDs/codes to process")
    parser.add_argument("--boards", nargs="+", choices=get_board_names(), help="Optional subset of boards (etf, sector, index)")
    parser.add_argument("--with-extra-etfs", action="store_true", help="Also fetch/analyze all out-of-pool non-money ETFs after core boards")
    parser.add_argument("--extra-only", action="store_true", help="Only run out-of-pool extra ETFs (optionally with --shard)")
    parser.add_argument("--merge-extra", action="store_true", help="Merge extra_shards/shard_*.json into etf_extra_index.json")
    parser.add_argument("--shard", type=str, default=None, help="Shard spec '<idx>/<total>' for --extra-only")
    parser.add_argument("--extra-limit", type=int, default=None, help="Optional limit on extra ETFs count (for local sampling)")
    parser.add_argument("--intraday", action="store_true", help="Run intraday 1h snapshot synthesis mode")
    parser.add_argument("--snapshot-slot", type=str, default=None, help="Explicit snapshot slot label (e.g. 10:30, 11:30, 14:00, 15:00, close)")
    args = parser.parse_args()

    if args.merge_extra:
        merge_res = merge_extra_etfs_pipeline()
        print(
            f"EXTRA_MERGE_DONE: count={merge_res['count']} | "
            f"trading_date={merge_res['trading_date']} | "
            f"elapsed={merge_res['elapsed_seconds']:.2f}s"
        )
        return 0

    if args.extra_only:
        extra_res = run_extra_etfs_pipeline(
            skip_fetch=bool(args.skip_fetch),
            shard=args.shard,
            extra_limit=args.extra_limit,
        )
        print(
            f"EXTRA_SHARD_DONE: shard={extra_res['shard_idx']} | "
            f"analyzed={extra_res['analyzed']}/{extra_res['requested']} | "
            f"elapsed={extra_res['elapsed_seconds']:.2f}s"
        )
        return 0

    summary = run_pipeline(
        skip_fetch=bool(args.skip_fetch),
        enable_ai=bool(args.ai),
        symbols=args.symbols,
        boards=args.boards,
        intraday=bool(args.intraday),
        snapshot_slot=args.snapshot_slot,
    )

    print(
        f"PIPELINE_DONE: total={summary['universe_count']} | "
        f"boards={summary['board_counts']} | "
        f"trading_date={summary['trading_date']} | "
        f"elapsed={summary['elapsed_seconds']:.2f}s | "
        f"mode={summary['fetch_stats']['mode']}"
    )
    for b, top_rows in summary["boards_top5"].items():
        print(f"TOP-5 [{b.upper()}]:")
        for row in top_rows:
            sc = row["scores"]
            print(
                f"  #{row['rank']:>2} {row['id']} ({row['code']}) {row['name']} | "
                f"close={row['latest_close']:.4f} ({row['change_pct']:+.2f}%) | "
                f"score={row['total_score']} (1w={sc['1w']},1d={sc['1d']},1h={sc['1h']}) | "
                f"{row['primary_interaction_label']}"
            )

    if args.with_extra_etfs:
        extra_res = run_extra_etfs_pipeline(
            skip_fetch=bool(args.skip_fetch),
            shard=args.shard,
            extra_limit=args.extra_limit,
        )
        merge_res = merge_extra_etfs_pipeline()
        print(
            f"WITH_EXTRA_DONE: analyzed={extra_res['analyzed']}/{extra_res['requested']} | "
            f"merged={merge_res['count']} | elapsed={extra_res['elapsed_seconds'] + merge_res['elapsed_seconds']:.2f}s"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
