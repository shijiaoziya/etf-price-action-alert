"""Daily Price Action pipeline: fetch/load OHLCV -> 3-TF analysis -> rank -> export web/data JSONs."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

from src.data.boards import get_board_names, load_board_universe
from src.data.cleaner import load_ohlcv
from src.data.fetcher import fetch_all, fetch_all_boards, fetch_board
from src.data.universe import load_universe
from src.price_action.ai_reviewer import review_top_symbols
from src.price_action.scorer import analyze_symbol, load_settings, rank_universe
from src.price_action.swings import format_bar_time

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = ROOT_DIR / "config" / "settings.json"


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


def _analyze_one_item(
    meta: dict[str, Any],
    cache_dir: Path,
    timeframes: list[str],
    settings: dict[str, Any],
) -> dict[str, Any] | None:
    """Load cached OHLCV for one symbol, run 250-bar Price Action analysis, and export full-history bars."""
    import pandas as pd

    item_id = str(meta.get("id") or meta["symbol"])
    data_by_tf: dict[str, Any] = {}
    for tf in timeframes:
        df = load_ohlcv(item_id, tf, cache_dir=cache_dir)
        if df is None:
            if tf == "1h" and meta.get("allow_empty_1h"):
                logger.info("Allowing empty 1h cache for %s (%s)", item_id, meta.get("name", ""))
                data_by_tf[tf] = pd.DataFrame()
                continue
            logger.warning("Missing cached %s data for %s (%s)", tf, item_id, meta.get("name", ""))
            return None
        data_by_tf[tf] = df.sort_values("timestamp").reset_index(drop=True)

    result = analyze_symbol(meta, data_by_tf, settings)
    result["id"] = item_id
    result["code"] = str(meta.get("code") or meta["symbol"])
    result["board"] = str(meta.get("board") or "etf")
    result["change_pct"] = _compute_change_pct(data_by_tf.get("1d"))

    # Replace 250-bar window bars with full 2020+ history for frontend display,
    # while recording the 250-bar calculation window start timestamp.
    lookback = int(settings.get("analysis", {}).get("lookback_bars", 250))
    tf_map = result.get("timeframes", {})
    for tf in timeframes:
        df_full = data_by_tf.get(tf)
        tf_res = tf_map.get(tf)
        if df_full is None or df_full.empty or tf_res is None:
            continue
        tf_res["bars"] = _dataframe_to_full_bars(df_full, tf)
        win_start_ts = df_full["timestamp"].iloc[max(0, len(df_full) - lookback)]
        tf_res["calc_window_start_time"] = format_bar_time(win_start_ts, tf)
        tf_res["calc_window_start_ts"] = int(format_bar_time(win_start_ts, "1h"))

    return result


def _build_report_entry(item: dict[str, Any], ai_note: Any) -> dict[str, Any]:
    """Build lightweight summary entry for latest_report.json."""
    item_id = str(item.get("id") or item["symbol"])
    return {
        "rank": item["rank"],
        "id": item_id,
        "symbol": item["symbol"],
        "code": str(item.get("code") or item["symbol"]),
        "board": str(item.get("board") or "etf"),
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
        "near_levels_count": item["near_levels_count"],
        "min_distance_pct": item["min_distance_pct"],
        "primary_interaction": item["primary_interaction"],
        "primary_interaction_label": item["primary_interaction_label"],
        "near_levels": item["near_levels"],
        "ai_note": ai_note,
    }


def run_pipeline(
    skip_fetch: bool = False,
    enable_ai: bool = False,
    symbols: list[str] | None = None,
    settings_path: Path | str | None = None,
    universe_path: Path | str | None = None,
    boards: list[str] | None = None,
) -> dict[str, Any]:
    """Execute the end-to-end daily Price Action pipeline across all boards and overwrite web/data JSONs."""
    t0 = time.perf_counter()
    settings = load_settings(settings_path or DEFAULT_SETTINGS_PATH)
    if enable_ai:
        settings.setdefault("ai_review", {})["enabled"] = True

    ds_cfg = settings.get("data_source", {})
    cache_dir = ROOT_DIR / ds_cfg.get("cache", {}).get("dir", "data/cache")
    timeframes = list(settings.get("analysis", {}).get("timeframes", ["1w", "1d", "1h"]))

    out_cfg = settings.get("output", {})
    latest_report_path = ROOT_DIR / out_cfg.get("latest_report_path", "web/data/latest_report.json")
    symbols_dir = ROOT_DIR / out_cfg.get("symbols_dir", "web/data/symbols")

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
    fetch_stats = {"mode": "skip_fetch" if skip_fetch else "full", "ok": total_targets, "failed": 0}
    if not skip_fetch:
        logger.info("Fetching latest OHLCV data for %d symbols across %s...", total_targets, selected_boards)
        if universe_path is not None:
            fetch_results = fetch_all(universe_path=Path(universe_path), symbols=symbols)
        elif sym_set:
            fetch_results = []
            for b in selected_boards:
                if board_items_meta[b]:
                    fetch_results.extend(fetch_board(b, symbols=symbols))
        else:
            all_board_res = fetch_all_boards(selected_boards)
            fetch_results = [r for res_list in all_board_res.values() for r in res_list]

        ok_cnt = sum(1 for r in fetch_results if r.get("ok"))
        fail_list = [r for r in fetch_results if not r.get("ok")]
        fetch_stats["ok"] = ok_cnt
        fetch_stats["failed"] = len(fail_list)
        logger.info("Fetch finished: %d/%d succeeded, %d failed", ok_cnt, len(fetch_results), len(fail_list))
        for r in fail_list:
            logger.warning("Fetch failed %s (%s): %s", r.get("id") or r["symbol"], r.get("name", ""), r.get("error"))

    max_workers = min(8, max(1, int(ds_cfg.get("concurrency", 6))))
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    symbols_dir.mkdir(parents=True, exist_ok=True)
    active_ids: set[str] = set()
    boards_report: dict[str, list[dict[str, Any]]] = {}
    all_trading_dates: list[str] = []

    for b in selected_boards:
        metas = board_items_meta[b]
        logger.info("Running 3-timeframe Price Action analysis for board '%s' (%d items)...", b, len(metas))
        analyzed: list[dict[str, Any]] = []
        if metas:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {
                    pool.submit(_analyze_one_item, meta, cache_dir, timeframes, settings): meta
                    for meta in metas
                }
                for fut in as_completed(futs):
                    res = fut.result()
                    if res is not None:
                        analyzed.append(res)

        ranked = rank_universe(analyzed)
        ranked = review_top_symbols(ranked, settings)
        all_trading_dates.extend(str(r["latest_date"]) for r in ranked if r.get("latest_date"))

        board_entries: list[dict[str, Any]] = []
        for item in ranked:
            item_id = str(item.get("id") or item["symbol"])
            active_ids.add(item_id)
            ai_note = item.get("ai_review")
            item["ai_note"] = ai_note
            item["generated_at"] = generated_at

            _atomic_write_json(symbols_dir / f"{item_id}.json", item)
            board_entries.append(_build_report_entry(item, ai_note))

        boards_report[b] = board_entries

    trading_date = max(all_trading_dates) if all_trading_dates else None

    # Remove stale symbol JSONs if running full multi-board universe
    if not symbols and universe_path is None and boards is None:
        for old_file in symbols_dir.glob("*.json"):
            if old_file.stem not in active_ids:
                old_file.unlink(missing_ok=True)

    etf_items = boards_report.get("etf", [])
    board_counts = {b: len(boards_report[b]) for b in selected_boards}
    total_exported = sum(board_counts.values())

    report_payload = {
        "generated_at": generated_at,
        "trading_date": trading_date,
        "universe_count": total_exported,
        "board_counts": board_counts,
        "fetch_mode": fetch_stats["mode"],
        "fetch_stats": fetch_stats,
        "ai_review_enabled": bool(settings.get("ai_review", {}).get("enabled", False)),
        "weights": settings.get("analysis", {}).get("weights", {"1w": 3, "1d": 2, "1h": 1}),
        "items": etf_items,
        "boards": boards_report,
    }
    _atomic_write_json(latest_report_path, report_payload)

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
    args = parser.parse_args()

    summary = run_pipeline(
        skip_fetch=bool(args.skip_fetch),
        enable_ai=bool(args.ai),
        symbols=args.symbols,
        boards=args.boards,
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
