"""Concurrent Tencent Finance ETF data fetcher with hfq alignment and incremental 1h cache."""

from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

from src.data.cleaner import (
    CANONICAL_COLUMNS,
    clean_ohlcv,
    load_ohlcv,
    save_ohlcv,
)
from src.data.universe import DEFAULT_UNIVERSE_PATH, load_universe

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[2]
SETTINGS_PATH = ROOT_DIR / "config" / "settings.json"
FQKLINE_URL = "https://ifzq.gtimg.cn/appstock/app/fqkline/get"
FQKLINE_FALLBACK_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
FQKLINE_PROXY_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
MKLINE_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline"

_thread_local = threading.local()


def _get_session() -> requests.Session:
    """Return thread-local requests.Session with trust_env=False (bypass broken system proxy)."""
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.trust_env = False
        sess.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        _thread_local.session = sess
    return sess


def _load_settings() -> dict[str, Any]:
    if SETTINGS_PATH.exists():
        with SETTINGS_PATH.open("r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _request_json(
    url: str,
    params: dict[str, str],
    timeout: int = 15,
    retries: int = 3,
) -> dict[str, Any]:
    """GET JSON with retries, fallback host, and polite exponential backoff."""
    sess = _get_session()
    last_exc: Exception | None = None
    urls = [url]
    if url == FQKLINE_URL:
        urls.extend([FQKLINE_PROXY_URL, FQKLINE_FALLBACK_URL])
    for attempt in range(retries):
        target_url = urls[attempt % len(urls)]
        try:
            resp = sess.get(target_url, params=params, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(0.5 * (2**attempt))
    raise RuntimeError(f"Request failed after {retries} attempts: {url} {params} -> {last_exc}")


def _build_date_slices(start_date: str = "2020-01-01", end_date: str | None = None) -> list[tuple[str, str]]:
    """Build <=2.5-year date slices so Tencent 640-bar cap is never hit."""
    if end_date is None:
        end_date = date.today().strftime("%Y-%m-%d")
    start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
    end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()

    slices: list[tuple[str, str]] = []
    cur = start_dt
    while cur <= end_dt:
        # ~2 years per slice (~500 trading days < 640 cap)
        nxt_year = cur.year + 2
        try:
            slice_end = cur.replace(year=nxt_year)
        except ValueError:
            slice_end = cur.replace(year=nxt_year, day=28)
        if slice_end > end_dt:
            slice_end = end_dt
        slices.append((cur.strftime("%Y-%m-%d"), slice_end.strftime("%Y-%m-%d")))
        if slice_end >= end_dt:
            break
        cur = date.fromordinal(slice_end.toordinal() + 1)
    return slices


def _parse_tencent_bars(rows: list[list[Any]], symbol: str, is_hourly: bool = False) -> pd.DataFrame:
    """Parse Tencent kline rows [ts, open, close, high, low, volume, ...] into canonical column order."""
    if not rows:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    records: list[dict[str, Any]] = []
    for row in rows:
        if len(row) < 6:
            continue
        raw_ts = str(row[0]).strip()
        if is_hourly:
            ts = pd.to_datetime(raw_ts, format="%Y%m%d%H%M", errors="coerce")
        else:
            ts = pd.to_datetime(raw_ts, errors="coerce")
        if pd.isna(ts):
            continue
        records.append(
            {
                "timestamp": ts,
                "symbol": symbol,
                "open": row[1],
                "close": row[2],
                "high": row[3],
                "low": row[4],
                "volume": row[5],
            }
        )
    if not records:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)
    return pd.DataFrame(records, columns=CANONICAL_COLUMNS)


def fetch_daily_and_adj_factor(
    symbol: str,
    exchange: str,
    start_date: str = "2020-01-01",
    timeout: int = 15,
    retries: int = 3,
) -> tuple[pd.DataFrame, pd.Series]:
    """Fetch hfq & bfq daily bars, return (clean_hfq_daily_df, daily_adj_factor_series)."""
    full = f"{exchange}{symbol}"
    slices = _build_date_slices(start_date)

    hfq_frames: list[pd.DataFrame] = []
    bfq_frames: list[pd.DataFrame] = []

    for s_start, s_end in slices:
        # 1. hfqday
        j_hfq = _request_json(
            FQKLINE_URL,
            {"param": f"{full},day,{s_start},{s_end},640,hfq"},
            timeout=timeout,
            retries=retries,
        )
        d_hfq = j_hfq.get("data", {}).get(full, {})
        rows_hfq = d_hfq.get("hfqday") or d_hfq.get("day") or []
        if rows_hfq:
            hfq_frames.append(_parse_tencent_bars(rows_hfq, symbol, is_hourly=False))

        # 2. bfq day (for exact adj_factor = hfq_close / bfq_close)
        j_bfq = _request_json(
            FQKLINE_URL,
            {"param": f"{full},day,{s_start},{s_end},640,bfq"},
            timeout=timeout,
            retries=retries,
        )
        d_bfq = j_bfq.get("data", {}).get(full, {})
        rows_bfq = d_bfq.get("day") or []
        if rows_bfq:
            bfq_frames.append(_parse_tencent_bars(rows_bfq, symbol, is_hourly=False))

    raw_hfq = pd.concat(hfq_frames, ignore_index=True) if hfq_frames else pd.DataFrame(columns=CANONICAL_COLUMNS)
    raw_bfq = pd.concat(bfq_frames, ignore_index=True) if bfq_frames else pd.DataFrame(columns=CANONICAL_COLUMNS)

    clean_hfq = clean_ohlcv(raw_hfq, symbol, timeframe="1d")
    clean_bfq = clean_ohlcv(raw_bfq, symbol, timeframe="1d")

    # Compute daily adj_factor indexed by normalized date
    if not clean_hfq.empty and not clean_bfq.empty:
        merged = pd.merge(
            clean_hfq[["timestamp", "close"]].rename(columns={"close": "hfq_close"}),
            clean_bfq[["timestamp", "close"]].rename(columns={"close": "bfq_close"}),
            on="timestamp",
            how="inner",
        )
        merged["adj_factor"] = np.where(
            merged["bfq_close"] > 0,
            merged["hfq_close"] / merged["bfq_close"],
            1.0,
        )
        adj_series = pd.Series(
            merged["adj_factor"].to_numpy(dtype="float64"),
            index=pd.DatetimeIndex(merged["timestamp"]),
        ).sort_index()
    elif not clean_hfq.empty:
        adj_series = pd.Series(1.0, index=pd.DatetimeIndex(clean_hfq["timestamp"]), dtype="float64")
    else:
        adj_series = pd.Series(dtype="float64")

    return clean_hfq, adj_series


def _resample_daily_to_weekly(daily_hfq: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Resample hfq daily bars to weekly hfq bars using last trading day of each week."""
    if daily_hfq.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)
    df = daily_hfq.copy()
    df["week_key"] = df["timestamp"].dt.to_period("W-FRI")
    agg = (
        df.groupby("week_key", sort=True)
        .agg(
            timestamp=("timestamp", "max"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .reset_index(drop=True)
    )
    agg["symbol"] = symbol
    return clean_ohlcv(agg[CANONICAL_COLUMNS], symbol, timeframe="1w")


def fetch_weekly(
    symbol: str,
    exchange: str,
    daily_hfq: pd.DataFrame,
    start_date: str = "2020-01-01",
    timeout: int = 15,
    retries: int = 3,
) -> pd.DataFrame:
    """Build 100% reconciled hfq weekly bars from hfq daily bars (fallback to hfqweek if daily empty)."""
    if not daily_hfq.empty:
        return _resample_daily_to_weekly(daily_hfq, symbol)

    full = f"{exchange}{symbol}"
    today_str = date.today().strftime("%Y-%m-%d")
    j_w = _request_json(
        FQKLINE_URL,
        {"param": f"{full},week,{start_date},{today_str},640,hfq"},
        timeout=timeout,
        retries=retries,
    )
    w_data = j_w.get("data", {}).get(full, {})
    rows_hfq_w = w_data.get("hfqweek") or []
    if rows_hfq_w:
        raw_w = _parse_tencent_bars(rows_hfq_w, symbol, is_hourly=False)
        return clean_ohlcv(raw_w, symbol, timeframe="1w")
    return pd.DataFrame(columns=CANONICAL_COLUMNS)


def fetch_hourly_incremental(
    symbol: str,
    exchange: str,
    adj_series: pd.Series,
    cache_dir: Path | str = "data/cache",
    hourly_bars: int = 320,
    timeout: int = 15,
    retries: int = 3,
) -> pd.DataFrame:
    """Fetch recent 1h bars, align OHLC to hfq via daily adj_factor, and merge with local cache."""
    full = f"{exchange}{symbol}"
    j_h = _request_json(
        MKLINE_URL,
        {"param": f"{full},m60,,{hourly_bars}"},
        timeout=timeout,
        retries=retries,
    )
    rows_h = j_h.get("data", {}).get(full, {}).get("m60") or []
    raw_h = _parse_tencent_bars(rows_h, symbol, is_hourly=True)
    clean_new = clean_ohlcv(raw_h, symbol, timeframe="1h")

    if not clean_new.empty and not adj_series.empty:
        bar_dates = pd.DatetimeIndex(clean_new["timestamp"].dt.normalize())
        # Match exact date or nearest prior trading day's adj_factor
        aligned_factors = adj_series.reindex(bar_dates, method="ffill")
        if aligned_factors.isna().any():
            aligned_factors = aligned_factors.bfill().fillna(1.0)
        factors = aligned_factors.to_numpy(dtype="float64")
        for col in ("open", "high", "low", "close"):
            clean_new[col] = (clean_new[col].to_numpy(dtype="float64") * factors).astype("float64")

    existing = load_ohlcv(symbol, "1h", cache_dir=cache_dir)
    if existing is not None and not existing.empty:
        combined = pd.concat([existing, clean_new], ignore_index=True)
    else:
        combined = clean_new

    return clean_ohlcv(combined, symbol, timeframe="1h")


def process_one_etf(
    etf: dict[str, str],
    start_date: str = "2020-01-01",
    cache_dir: Path | str = "data/cache",
    hourly_bars: int = 320,
    timeout: int = 15,
    retries: int = 3,
) -> dict[str, Any]:
    """Fetch, clean, validate, and cache 1d, 1w, and 1h data for one ETF."""
    symbol = etf["symbol"]
    exchange = etf["exchange"]
    result: dict[str, Any] = {
        "symbol": symbol,
        "name": etf.get("name", ""),
        "ok": False,
        "1d_bars": 0,
        "1w_bars": 0,
        "1h_bars": 0,
        "1d_start": None,
        "1d_end": None,
        "1h_end": None,
        "error": None,
    }
    try:
        df_1d, adj_series = fetch_daily_and_adj_factor(
            symbol, exchange, start_date=start_date, timeout=timeout, retries=retries
        )
        save_ohlcv(df_1d, symbol, "1d", cache_dir=cache_dir)

        df_1w = fetch_weekly(
            symbol, exchange, df_1d, start_date=start_date, timeout=timeout, retries=retries
        )
        save_ohlcv(df_1w, symbol, "1w", cache_dir=cache_dir)

        df_1h = fetch_hourly_incremental(
            symbol, exchange, adj_series, cache_dir=cache_dir, hourly_bars=hourly_bars, timeout=timeout, retries=retries
        )
        save_ohlcv(df_1h, symbol, "1h", cache_dir=cache_dir)

        result["ok"] = True
        result["1d_bars"] = len(df_1d)
        result["1w_bars"] = len(df_1w)
        result["1h_bars"] = len(df_1h)
        result["1d_start"] = df_1d["timestamp"].iloc[0].strftime("%Y-%m-%d")
        result["1d_end"] = df_1d["timestamp"].iloc[-1].strftime("%Y-%m-%d")
        result["1h_end"] = df_1h["timestamp"].iloc[-1].strftime("%Y-%m-%d %H:%M")
    except Exception as exc:
        result["error"] = str(exc)
        logger.error("Failed %s (%s): %s", symbol, etf.get("name", ""), exc)
    return result


def fetch_all(
    universe_path: Path | str = DEFAULT_UNIVERSE_PATH,
    symbols: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache all ETFs in the universe."""
    settings = _load_settings()
    ds_cfg = settings.get("data_source", {})
    pag_cfg = ds_cfg.get("pagination", {})

    start_date = pag_cfg.get("daily_start_date", "2020-01-01")
    hourly_bars = int(pag_cfg.get("hourly_fetch_bars", 320))
    cache_dir = ROOT_DIR / ds_cfg.get("cache", {}).get("dir", "data/cache")
    concurrency = int(ds_cfg.get("concurrency", 6))
    timeout = int(ds_cfg.get("timeout_seconds", 15))
    retries = int(ds_cfg.get("retry_count", 3))

    etfs = load_universe(universe_path)
    if symbols:
        sym_set = set(symbols)
        etfs = [e for e in etfs if e["symbol"] in sym_set]

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futs = {
            pool.submit(
                process_one_etf,
                etf,
                start_date,
                cache_dir,
                hourly_bars,
                timeout,
                retries,
            ): etf
            for etf in etfs
        }
        for fut in as_completed(futs):
            results.append(fut.result())

    order = {e["symbol"]: idx for idx, e in enumerate(etfs)}
    results.sort(key=lambda r: order.get(r["symbol"], 9999))
    return results


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Fetch and clean A-Share ETF OHLCV data")
    parser.add_argument("--all", action="store_true", help="Fetch all 120 ETFs in config/etf_universe.json")
    parser.add_argument("--symbol", nargs="+", help="Fetch specific symbol(s)")
    args = parser.parse_args()

    if not args.all and not args.symbol:
        parser.error("Specify --all or --symbol <code...>")

    t0 = time.perf_counter()
    results = fetch_all(symbols=args.symbol)
    elapsed = time.perf_counter() - t0

    ok_list = [r for r in results if r["ok"]]
    fail_list = [r for r in results if not r["ok"]]
    low_h = [r for r in ok_list if r["1h_bars"] < 250]

    print(
        f"FETCH_SUMMARY: {len(ok_list)}/{len(results)} succeeded in {elapsed:.1f}s | "
        f"failed={len(fail_list)} | 1h<250={len(low_h)}"
    )
    if ok_list:
        min_d = min(r["1d_bars"] for r in ok_list)
        max_d = max(r["1d_bars"] for r in ok_list)
        min_w = min(r["1w_bars"] for r in ok_list)
        max_w = max(r["1w_bars"] for r in ok_list)
        min_h = min(r["1h_bars"] for r in ok_list)
        max_h = max(r["1h_bars"] for r in ok_list)
        latest_1d = max(r["1d_end"] for r in ok_list)
        latest_1h = max(r["1h_end"] for r in ok_list)
        print(
            f"BAR_STATS: 1d=[{min_d}..{max_d}] (latest={latest_1d}) | "
            f"1w=[{min_w}..{max_w}] | 1h=[{min_h}..{max_h}] (latest={latest_1h})"
        )
    for r in fail_list:
        print(f"  FAIL {r['symbol']} ({r['name']}): {r['error']}")

    return 0 if not fail_list else 1


if __name__ == "__main__":
    raise SystemExit(main())
