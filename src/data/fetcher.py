"""Concurrent Tencent Finance ETF data fetcher with hfq alignment and incremental 1h cache."""

from __future__ import annotations

import argparse
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

from src.data.boards import get_board_names, load_board_universe
from src.data.cleaner import (
    CANONICAL_COLUMNS,
    clean_ohlcv,
    get_cache_path,
    load_ohlcv,
    resample_monthly,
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
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
DEFAULT_HISTORY_START = "1990-01-01"

_thread_local = threading.local()
_backfill_lock = threading.Lock()
_BACKFILL_DONE_CACHE: dict[Path, set[str]] = {}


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
    params: dict[str, Any],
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


def _backfill_marker_path(cache_dir: Path | str) -> Path:
    return Path(cache_dir) / "1d" / ".backfill_done.json"


def _is_backfill_done(cache_id: str, cache_dir: Path | str) -> bool:
    marker = _backfill_marker_path(cache_dir)
    with _backfill_lock:
        if marker not in _BACKFILL_DONE_CACHE:
            if marker.exists():
                try:
                    data = json.loads(marker.read_text(encoding="utf-8"))
                    _BACKFILL_DONE_CACHE[marker] = set(map(str, data)) if isinstance(data, list) else set()
                except Exception:
                    _BACKFILL_DONE_CACHE[marker] = set()
            else:
                _BACKFILL_DONE_CACHE[marker] = set()
        return cache_id in _BACKFILL_DONE_CACHE[marker]


def _mark_backfill_done(cache_id: str, cache_dir: Path | str) -> None:
    marker = _backfill_marker_path(cache_dir)
    with _backfill_lock:
        done_set = _BACKFILL_DONE_CACHE.setdefault(marker, set())
        if marker.exists() and not done_set:
            try:
                data = json.loads(marker.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    done_set.update(map(str, data))
            except Exception:
                pass
        if cache_id in done_set:
            return
        done_set.add(cache_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(sorted(done_set), ensure_ascii=False, indent=2), encoding="utf-8")


def _build_date_slices(
    start_date: str = DEFAULT_HISTORY_START,
    end_date: str | None = None,
    reverse: bool = True,
) -> list[tuple[str, str]]:
    """Build <=2-year date slices so Tencent 640-bar cap is never hit (newest-first when reverse=True)."""
    if end_date is None:
        end_date = date.today().strftime("%Y-%m-%d")
    start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
    end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
    if start_dt > end_dt:
        return []

    slices: list[tuple[str, str]] = []
    cur_end = end_dt
    while cur_end >= start_dt:
        prev_year = cur_end.year - 2
        try:
            two_years_ago = cur_end.replace(year=prev_year)
        except ValueError:
            two_years_ago = cur_end.replace(year=prev_year, day=28)
        cur_start = date.fromordinal(two_years_ago.toordinal() + 1)
        if cur_start < start_dt:
            cur_start = start_dt
        slices.append((cur_start.strftime("%Y-%m-%d"), cur_end.strftime("%Y-%m-%d")))
        if cur_start <= start_dt:
            break
        cur_end = date.fromordinal(cur_start.toordinal() - 1)

    if not reverse:
        slices.reverse()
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


def _extract_tencent_dict(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Safely extract Tencent nested data dict (Tencent returns [] when empty)."""
    data = payload.get("data")
    if not isinstance(data, dict):
        return {}
    sub = data.get(key)
    return sub if isinstance(sub, dict) else {}


def _fetch_tencent_slice(
    query_symbol: str,
    cache_id: str,
    s_start: str,
    s_end: str,
    timeout: int = 15,
    retries: int = 3,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch one (s_start, s_end) slice of hfq & bfq daily bars from Tencent."""
    j_hfq = _request_json(
        FQKLINE_URL,
        {"param": f"{query_symbol},day,{s_start},{s_end},640,hfq"},
        timeout=timeout,
        retries=retries,
    )
    d_hfq = _extract_tencent_dict(j_hfq, query_symbol)
    rows_hfq = d_hfq.get("hfqday") or d_hfq.get("day") or []
    if not rows_hfq:
        return pd.DataFrame(columns=CANONICAL_COLUMNS), pd.DataFrame(columns=CANONICAL_COLUMNS)

    df_hfq = _parse_tencent_bars(rows_hfq, cache_id, is_hourly=False)

    j_bfq = _request_json(
        FQKLINE_URL,
        {"param": f"{query_symbol},day,{s_start},{s_end},640,bfq"},
        timeout=timeout,
        retries=retries,
    )
    d_bfq = _extract_tencent_dict(j_bfq, query_symbol)
    rows_bfq = d_bfq.get("day") or []
    df_bfq = (
        _parse_tencent_bars(rows_bfq, cache_id, is_hourly=False)
        if rows_bfq
        else pd.DataFrame(columns=CANONICAL_COLUMNS)
    )
    return df_hfq, df_bfq


def _compute_adj_series(clean_hfq: pd.DataFrame, clean_bfq: pd.DataFrame) -> pd.Series:
    """Compute daily adj_factor = hfq_close / bfq_close indexed by normalized date."""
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
        return pd.Series(
            merged["adj_factor"].to_numpy(dtype="float64"),
            index=pd.DatetimeIndex(merged["timestamp"]),
        ).sort_index()
    if not clean_hfq.empty:
        return pd.Series(1.0, index=pd.DatetimeIndex(clean_hfq["timestamp"]), dtype="float64")
    return pd.Series(dtype="float64")


def _fetch_tencent_reverse_slices(
    query_symbol: str,
    cache_id: str,
    start_date: str = DEFAULT_HISTORY_START,
    end_date: str | None = None,
    timeout: int = 15,
    retries: int = 3,
) -> tuple[list[pd.DataFrame], list[pd.DataFrame]]:
    """Reverse-chronological 2-year slice fetch; stops immediately at listing date or empty slice."""
    slices = _build_date_slices(start_date=start_date, end_date=end_date, reverse=True)
    hfq_frames: list[pd.DataFrame] = []
    bfq_frames: list[pd.DataFrame] = []

    for s_start, s_end in slices:
        df_hfq, df_bfq = _fetch_tencent_slice(
            query_symbol, cache_id, s_start, s_end, timeout=timeout, retries=retries
        )
        if df_hfq.empty:
            break
        hfq_frames.append(df_hfq)
        if not df_bfq.empty:
            bfq_frames.append(df_bfq)

        earliest_bar = df_hfq["timestamp"].min().date()
        slice_start_dt = datetime.strptime(s_start, "%Y-%m-%d").date()
        if earliest_bar > slice_start_dt + timedelta(days=35):
            break

    return hfq_frames, bfq_frames


def _fetch_tencent_daily_and_adj(
    query_symbol: str,
    cache_id: str,
    start_date: str = DEFAULT_HISTORY_START,
    end_date: str | None = None,
    cache_dir: Path | str | None = None,
    full_history: bool = False,
    timeout: int = 15,
    retries: int = 3,
) -> tuple[pd.DataFrame, pd.Series]:
    """Fetch hfq & bfq daily bars with smart incremental cache + split detection + listing backfill."""
    if not full_history and cache_dir is not None:
        existing_1d = load_ohlcv(cache_id, "1d", cache_dir=cache_dir)
        if existing_1d is not None and not existing_1d.empty:
            latest_slices = _build_date_slices(start_date=start_date, end_date=end_date, reverse=True)
            if latest_slices:
                s_start, s_end = latest_slices[0]
                new_hfq_raw, new_bfq_raw = _fetch_tencent_slice(
                    query_symbol, cache_id, s_start, s_end, timeout=timeout, retries=retries
                )
                clean_new_hfq = clean_ohlcv(new_hfq_raw, cache_id, timeframe="1d")
                clean_new_bfq = clean_ohlcv(new_bfq_raw, cache_id, timeframe="1d")

                ov = pd.merge(
                    existing_1d[["timestamp", "close"]].rename(columns={"close": "old_close"}),
                    clean_new_hfq[["timestamp", "close"]].rename(columns={"close": "new_close"}),
                    on="timestamp",
                    how="inner",
                )
                if not ov.empty:
                    rel_diff = np.abs(ov["new_close"] - ov["old_close"]) / np.maximum(ov["old_close"], 1e-12)
                    max_rel_diff = float(rel_diff.max())
                    if max_rel_diff < 1e-3:
                        merged_1d = clean_ohlcv(
                            pd.concat([existing_1d, clean_new_hfq], ignore_index=True),
                            cache_id,
                            timeframe="1d",
                        )
                        adj_series = _compute_adj_series(clean_new_hfq, clean_new_bfq)

                        earliest_cached = merged_1d["timestamp"].min()
                        if earliest_cached >= pd.Timestamp("2019-01-01") and not _is_backfill_done(cache_id, cache_dir):
                            probe_end = (earliest_cached.date() - timedelta(days=1)).strftime("%Y-%m-%d")
                            if probe_end >= start_date:
                                older_hfq, _ = _fetch_tencent_reverse_slices(
                                    query_symbol,
                                    cache_id,
                                    start_date=start_date,
                                    end_date=probe_end,
                                    timeout=timeout,
                                    retries=retries,
                                )
                                if older_hfq:
                                    older_raw = pd.concat(older_hfq, ignore_index=True)
                                    merged_1d = clean_ohlcv(
                                        pd.concat([older_raw, merged_1d], ignore_index=True),
                                        cache_id,
                                        timeframe="1d",
                                    )
                            _mark_backfill_done(cache_id, cache_dir)

                        return merged_1d, adj_series
                    logger.info(
                        "Split/adj change detected for %s (max_rel_diff=%.6f >= 1e-3); re-fetching full history",
                        cache_id,
                        max_rel_diff,
                    )

    hfq_frames, bfq_frames = _fetch_tencent_reverse_slices(
        query_symbol,
        cache_id,
        start_date=start_date,
        end_date=end_date,
        timeout=timeout,
        retries=retries,
    )
    raw_hfq = pd.concat(hfq_frames, ignore_index=True) if hfq_frames else pd.DataFrame(columns=CANONICAL_COLUMNS)
    raw_bfq = pd.concat(bfq_frames, ignore_index=True) if bfq_frames else pd.DataFrame(columns=CANONICAL_COLUMNS)

    clean_hfq = clean_ohlcv(raw_hfq, cache_id, timeframe="1d")
    clean_bfq = clean_ohlcv(raw_bfq, cache_id, timeframe="1d")
    adj_series = _compute_adj_series(clean_hfq, clean_bfq)
    if cache_dir is not None and not clean_hfq.empty:
        _mark_backfill_done(cache_id, cache_dir)
    return clean_hfq, adj_series


def fetch_daily_and_adj_factor(
    symbol: str,
    exchange: str,
    start_date: str = "2020-01-01",
    timeout: int = 15,
    retries: int = 3,
) -> tuple[pd.DataFrame, pd.Series]:
    """Fetch hfq & bfq daily bars, return (clean_hfq_daily_df, daily_adj_factor_series)."""
    return _fetch_tencent_daily_and_adj(
        f"{exchange}{symbol}",
        symbol,
        start_date=start_date,
        timeout=timeout,
        retries=retries,
    )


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


def _fetch_tencent_hourly_incremental(
    query_symbol: str,
    cache_id: str,
    adj_series: pd.Series,
    cache_dir: Path | str = "data/cache",
    hourly_bars: int = 320,
    timeout: int = 15,
    retries: int = 3,
) -> pd.DataFrame:
    """Fetch recent 1h bars from Tencent, align OHLC to hfq via daily adj_factor, and merge with cache."""
    j_h = _request_json(
        MKLINE_URL,
        {"param": f"{query_symbol},m60,,{hourly_bars}"},
        timeout=timeout,
        retries=retries,
    )
    rows_h = _extract_tencent_dict(j_h, query_symbol).get("m60") or []
    raw_h = _parse_tencent_bars(rows_h, cache_id, is_hourly=True)
    clean_new = clean_ohlcv(raw_h, cache_id, timeframe="1h")

    if not clean_new.empty and not adj_series.empty:
        bar_dates = pd.DatetimeIndex(clean_new["timestamp"].dt.normalize())
        aligned_factors = adj_series.reindex(bar_dates, method="ffill")
        if aligned_factors.isna().any():
            aligned_factors = aligned_factors.bfill().fillna(1.0)
        factors = aligned_factors.to_numpy(dtype="float64")
        for col in ("open", "high", "low", "close"):
            clean_new[col] = (clean_new[col].to_numpy(dtype="float64") * factors).astype("float64")

    existing = load_ohlcv(cache_id, "1h", cache_dir=cache_dir)
    if existing is not None and not existing.empty:
        combined = pd.concat([existing, clean_new], ignore_index=True)
    else:
        combined = clean_new

    return clean_ohlcv(combined, cache_id, timeframe="1h")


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
    return _fetch_tencent_hourly_incremental(
        f"{exchange}{symbol}",
        symbol,
        adj_series,
        cache_dir=cache_dir,
        hourly_bars=hourly_bars,
        timeout=timeout,
        retries=retries,
    )


def _parse_yahoo_chart(payload: dict[str, Any], cache_id: str, is_hourly: bool = False) -> pd.DataFrame:
    """Parse Yahoo Finance chart JSON into canonical OHLCV DataFrame (exchange-local naive timestamps)."""
    results = payload.get("chart", {}).get("result") or []
    if not results:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    res0 = results[0]
    timestamps = res0.get("timestamp") or []
    if not timestamps:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    meta = res0.get("meta") or {}
    tz_name = meta.get("exchangeTimezoneName") or "UTC"
    quote = (res0.get("indicators") or {}).get("quote", [{}])[0]

    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    dt_idx = pd.to_datetime(timestamps, unit="s", utc=True).tz_convert(tz_name).tz_localize(None)
    if not is_hourly:
        dt_idx = dt_idx.normalize()

    n = len(timestamps)
    records: list[dict[str, Any]] = []
    for i in range(n):
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        c = closes[i] if i < len(closes) else None
        v = volumes[i] if i < len(volumes) else None
        if o is None or h is None or l is None or c is None:
            continue
        if o <= 0 or h <= 0 or l <= 0 or c <= 0:
            continue
        # Some Yahoo indices (^SOX, ^RUT 60m, ^HSI 60m) report volume=0/None; preserve valid OHLC bar
        vol_val = float(v) if (v is not None and float(v) > 0.0) else 1.0
        records.append(
            {
                "timestamp": dt_idx[i],
                "symbol": cache_id,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": vol_val,
            }
        )

    if not records:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)
    return pd.DataFrame(records, columns=CANONICAL_COLUMNS)


def _median_calendar_gap_days(df: pd.DataFrame) -> float:
    """Return median calendar day gap between sorted unique timestamps (0.0 if <2 bars)."""
    if df is None or len(df) < 2:
        return 0.0
    ts = pd.to_datetime(df["timestamp"], errors="coerce").dropna().sort_values().drop_duplicates()
    if len(ts) < 2:
        return 0.0
    diffs = ts.diff().dropna().dt.total_seconds() / 86400.0
    return float(diffs.median()) if not diffs.empty else 0.0


def fetch_yahoo_daily(
    yahoo_symbol: str,
    cache_id: str,
    start_date: str = DEFAULT_HISTORY_START,
    timeout: int = 15,
    retries: int = 3,
) -> pd.DataFrame:
    """Fetch full-history daily bars from Yahoo Finance chart API using explicit period1/period2."""
    del start_date  # Always fetch from 1990-01-01 (631152000) to avoid range=max monthly/quarterly degradation
    payload = _request_json(
        YAHOO_CHART_URL.format(symbol=yahoo_symbol),
        {"period1": 631152000, "period2": int(time.time()) + 86400, "interval": "1d"},
        timeout=timeout,
        retries=retries,
    )
    results = payload.get("chart", {}).get("result") or []
    if not results:
        raise RuntimeError(f"Yahoo 1d returned empty chart result for {cache_id} ({yahoo_symbol})")
    meta = results[0].get("meta") or {}
    granularity = meta.get("dataGranularity")
    if granularity != "1d":
        raise RuntimeError(
            f"Yahoo 1d granularity mismatch for {cache_id} ({yahoo_symbol}): expected '1d', got {granularity!r}"
        )
    raw = _parse_yahoo_chart(payload, cache_id, is_hourly=False)
    df = clean_ohlcv(raw, cache_id, timeframe="1d")
    if len(df) >= 2:
        median_gap = _median_calendar_gap_days(df)
        if median_gap > 4.0:
            raise RuntimeError(
                f"Yahoo 1d median calendar gap too large for {cache_id} ({yahoo_symbol}): "
                f"{median_gap:.2f} days (> 4.0)"
            )
    return df


def fetch_yahoo_hourly_incremental(
    yahoo_symbol: str,
    cache_id: str,
    cache_dir: Path | str = "data/cache",
    range_str: str = "3mo",
    timeout: int = 15,
    retries: int = 3,
) -> pd.DataFrame:
    """Fetch 60m bars from Yahoo Finance (range=3mo) and merge incrementally with local cache."""
    payload = _request_json(
        YAHOO_CHART_URL.format(symbol=yahoo_symbol),
        {"interval": "60m", "range": range_str},
        timeout=timeout,
        retries=retries,
    )
    raw = _parse_yahoo_chart(payload, cache_id, is_hourly=True)
    clean_new = clean_ohlcv(raw, cache_id, timeframe="1h")

    existing = load_ohlcv(cache_id, "1h", cache_dir=cache_dir)
    if existing is not None and not existing.empty:
        combined = pd.concat([existing, clean_new], ignore_index=True)
    else:
        combined = clean_new

    return clean_ohlcv(combined, cache_id, timeframe="1h")


def process_one_item(
    item: dict[str, Any],
    start_date: str = DEFAULT_HISTORY_START,
    cache_dir: Path | str = "data/cache",
    hourly_bars: int = 320,
    timeout: int = 15,
    retries: int = 3,
    full_history: bool = False,
) -> dict[str, Any]:
    """Fetch, clean, validate, and cache 1d, 1w, and 1h data for an ETF, sector, or index item."""
    cache_id = str(item.get("id") or item["symbol"])
    board = str(item.get("board", "etf"))
    source = str(item.get("source", "tencent"))
    allow_empty_1h = bool(item.get("allow_empty_1h", False))

    result: dict[str, Any] = {
        "id": cache_id,
        "symbol": cache_id,
        "board": board,
        "category": item.get("category", ""),
        "name": item.get("name", ""),
        "ok": False,
        "1M_bars": 0,
        "1d_bars": 0,
        "1w_bars": 0,
        "1h_bars": 0,
        "1d_start": None,
        "1d_end": None,
        "1h_end": None,
        "error": None,
    }
    try:
        if not full_history:
            existing_1d = load_ohlcv(cache_id, "1d", cache_dir=cache_dir)
            if existing_1d is not None and len(existing_1d) >= 2:
                med_gap = _median_calendar_gap_days(existing_1d)
                if med_gap > 5.0:
                    logger.warning(
                        "Corrupted 1d cache detected for %s (median gap %.2f days > 5.0); discarding and forcing full refetch",
                        cache_id,
                        med_gap,
                    )
                    cache_path = get_cache_path(cache_id, "1d", cache_dir)
                    for candidate in (
                        cache_path,
                        cache_path.with_suffix(".csv" if cache_path.suffix == ".parquet" else ".parquet"),
                    ):
                        if candidate.exists():
                            candidate.unlink()
                    full_history = True

        df_1d = pd.DataFrame(columns=CANONICAL_COLUMNS)
        df_1h = pd.DataFrame(columns=CANONICAL_COLUMNS)
        adj_series = pd.Series(dtype="float64")

        if source == "yahoo":
            yahoo_sym = str(item["yahoo_symbol"])
            try:
                df_1d = fetch_yahoo_daily(
                    yahoo_sym, cache_id, start_date=start_date, timeout=timeout, retries=retries
                )
            except Exception as y_exc:
                logger.warning("Yahoo 1d failed for %s (%s): %s", cache_id, yahoo_sym, y_exc)
                df_1d = pd.DataFrame(columns=CANONICAL_COLUMNS)

            if df_1d.empty and item.get("tencent_symbol"):
                df_1d, adj_series = _fetch_tencent_daily_and_adj(
                    str(item["tencent_symbol"]),
                    cache_id,
                    start_date=start_date,
                    cache_dir=cache_dir,
                    full_history=full_history,
                    timeout=timeout,
                    retries=retries,
                )

            save_ohlcv(df_1d, cache_id, "1d", cache_dir=cache_dir)
            df_1M = resample_monthly(df_1d)
            if not df_1M.empty:
                save_ohlcv(df_1M, cache_id, "1M", cache_dir=cache_dir)
            df_1w = _resample_daily_to_weekly(df_1d, cache_id)
            save_ohlcv(df_1w, cache_id, "1w", cache_dir=cache_dir)

            try:
                df_1h = fetch_yahoo_hourly_incremental(
                    yahoo_sym, cache_id, cache_dir=cache_dir, range_str="3mo", timeout=timeout, retries=retries
                )
            except Exception as yh_exc:
                if not allow_empty_1h:
                    raise
                logger.warning("Yahoo 1h empty/failed for %s (%s): %s", cache_id, yahoo_sym, yh_exc)
                df_1h = pd.DataFrame(columns=CANONICAL_COLUMNS)

            if not df_1h.empty:
                save_ohlcv(df_1h, cache_id, "1h", cache_dir=cache_dir)
            elif not allow_empty_1h:
                raise ValueError(f"{cache_id} [1h]: empty OHLCV DataFrame")
        else:
            query_sym = str(
                item.get("query_symbol")
                or item.get("tencent_symbol")
                or f"{item.get('exchange', '')}{item['symbol']}"
            )
            df_1d, adj_series = _fetch_tencent_daily_and_adj(
                query_sym,
                cache_id,
                start_date=start_date,
                cache_dir=cache_dir,
                full_history=full_history,
                timeout=timeout,
                retries=retries,
            )
            save_ohlcv(df_1d, cache_id, "1d", cache_dir=cache_dir)
            df_1M = resample_monthly(df_1d)
            if not df_1M.empty:
                save_ohlcv(df_1M, cache_id, "1M", cache_dir=cache_dir)

            df_1w = _resample_daily_to_weekly(df_1d, cache_id)
            save_ohlcv(df_1w, cache_id, "1w", cache_dir=cache_dir)

            df_1h = _fetch_tencent_hourly_incremental(
                query_sym,
                cache_id,
                adj_series,
                cache_dir=cache_dir,
                hourly_bars=hourly_bars,
                timeout=timeout,
                retries=retries,
            )
            if df_1h.empty and item.get("yahoo_symbol"):
                try:
                    df_1h = fetch_yahoo_hourly_incremental(
                        str(item["yahoo_symbol"]),
                        cache_id,
                        cache_dir=cache_dir,
                        range_str="3mo",
                        timeout=timeout,
                        retries=retries,
                    )
                except Exception as yh_exc:
                    if not allow_empty_1h:
                        raise
                    logger.warning("Yahoo 1h fallback failed for %s: %s", cache_id, yh_exc)

            if not df_1h.empty:
                save_ohlcv(df_1h, cache_id, "1h", cache_dir=cache_dir)
            elif not allow_empty_1h:
                raise ValueError(f"{cache_id} [1h]: empty OHLCV DataFrame")

        result["ok"] = True
        result["1M_bars"] = len(df_1M)
        result["1d_bars"] = len(df_1d)
        result["1w_bars"] = len(df_1w)
        result["1h_bars"] = len(df_1h)
        result["1d_start"] = df_1d["timestamp"].iloc[0].strftime("%Y-%m-%d")
        result["1d_end"] = df_1d["timestamp"].iloc[-1].strftime("%Y-%m-%d")
        result["1h_end"] = df_1h["timestamp"].iloc[-1].strftime("%Y-%m-%d %H:%M") if not df_1h.empty else None
    except Exception as exc:
        result["error"] = str(exc)
        logger.error("Failed %s (%s): %s", cache_id, item.get("name", ""), exc)
    return result


def process_one_etf(
    etf: dict[str, str],
    start_date: str = DEFAULT_HISTORY_START,
    cache_dir: Path | str = "data/cache",
    hourly_bars: int = 320,
    timeout: int = 15,
    retries: int = 3,
    full_history: bool = False,
) -> dict[str, Any]:
    """Fetch, clean, validate, and cache 1d, 1w, and 1h data for one ETF."""
    item = dict(etf)
    item.setdefault("id", item["symbol"])
    item.setdefault("board", "etf")
    item.setdefault("source", "tencent")
    item.setdefault("query_symbol", f"{item['exchange']}{item['symbol']}")
    return process_one_item(
        item,
        start_date=start_date,
        cache_dir=cache_dir,
        hourly_bars=hourly_bars,
        timeout=timeout,
        retries=retries,
        full_history=full_history,
    )


def _fetch_items_concurrently(
    items: list[dict[str, Any]],
    full_history: bool = False,
    max_workers: int | None = None,
    cache_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache a list of normalized board items."""
    settings = _load_settings()
    ds_cfg = settings.get("data_source", {})
    pag_cfg = ds_cfg.get("pagination", {})

    start_date = DEFAULT_HISTORY_START
    hourly_bars = int(pag_cfg.get("hourly_fetch_bars", 320))
    resolved_cache_dir = Path(cache_dir) if cache_dir is not None else (ROOT_DIR / ds_cfg.get("cache", {}).get("dir", "data/cache"))
    concurrency = int(max_workers) if max_workers is not None else int(ds_cfg.get("concurrency", 6))
    timeout = int(ds_cfg.get("timeout_seconds", 15))
    retries = int(ds_cfg.get("retry_count", 3))

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futs = {
            pool.submit(
                process_one_item,
                item,
                start_date,
                resolved_cache_dir,
                hourly_bars,
                timeout,
                retries,
                full_history,
            ): item
            for item in items
        }
        for fut in as_completed(futs):
            results.append(fut.result())

    order = {str(e.get("id") or e["symbol"]): idx for idx, e in enumerate(items)}
    results.sort(key=lambda r: order.get(str(r.get("id") or r["symbol"]), 9999))
    return results


def fetch_board(
    board: str,
    symbols: list[str] | None = None,
    full_history: bool = False,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache all items in a given board ('etf', 'sector', 'index')."""
    items = load_board_universe(board)
    if symbols:
        sym_set = set(symbols)
        items = [
            it for it in items
            if it.get("id") in sym_set or it.get("symbol") in sym_set or it.get("code") in sym_set
        ]
    return _fetch_items_concurrently(items, full_history=full_history)


def fetch_all_boards(
    boards: list[str] | None = None,
    full_history: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch all requested boards (defaults to etf, sector, index)."""
    selected = boards if boards is not None else get_board_names()
    return {b: fetch_board(b, full_history=full_history) for b in selected}


def fetch_all(
    universe_path: Path | str = DEFAULT_UNIVERSE_PATH,
    symbols: list[str] | None = None,
    full_history: bool = False,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache all ETFs in the universe."""
    etfs = load_universe(universe_path)
    items: list[dict[str, Any]] = []
    for e in etfs:
        rec = dict(e)
        sym = str(rec["symbol"])
        rec.setdefault("id", sym)
        rec.setdefault("board", "etf")
        rec.setdefault("source", "tencent")
        rec.setdefault("query_symbol", f"{rec.get('exchange', '')}{sym}")
        items.append(rec)
    if symbols:
        sym_set = set(symbols)
        items = [e for e in items if e["symbol"] in sym_set or e["id"] in sym_set]
    return _fetch_items_concurrently(items, full_history=full_history)


def fetch_extra_etfs(
    extra_list: list[dict[str, Any]],
    shard_idx: int | None = None,
    num_shards: int | None = None,
    max_workers: int = 10,
    cache_dir: Path | str = ROOT_DIR / "data" / "cache",
    full_history: bool = False,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache extra (out-of-pool) ETFs into unified data/cache/{1d,1w,1h}."""
    selected = list(extra_list)
    if shard_idx is not None or num_shards is not None:
        if shard_idx is None or num_shards is None or num_shards <= 0 or not (0 <= shard_idx < num_shards):
            raise ValueError(f"Invalid shard specification: shard_idx={shard_idx}, num_shards={num_shards}")
        selected = [it for idx, it in enumerate(selected) if idx % num_shards == shard_idx]

    items: list[dict[str, Any]] = []
    for e in selected:
        rec = dict(e)
        sym = str(rec["symbol"])
        rec.setdefault("id", sym)
        rec.setdefault("board", "etf_extra")
        rec.setdefault("source", "tencent")
        rec.setdefault("query_symbol", f"{rec.get('exchange', '')}{sym}")
        rec.setdefault("allow_empty_1h", True)
        items.append(rec)
    if not items:
        return []
    return _fetch_items_concurrently(
        items,
        full_history=full_history,
        max_workers=max_workers,
        cache_dir=cache_dir,
    )


def build_monthly_from_cache(cache_dir: Path | str | None = None) -> dict[str, int]:
    """Scan all cached 1d parquet/csv files and build 1M monthly cache files."""
    if cache_dir is None:
        settings = _load_settings()
        rel_dir = settings.get("data_source", {}).get("cache", {}).get("dir", "data/cache")
        base_dir = ROOT_DIR / rel_dir
    else:
        base_dir = Path(cache_dir)

    dir_1d = base_dir / "1d"
    if not dir_1d.exists():
        return {"total": 0, "built": 0, "failed": 0}

    files = sorted(
        [fp for fp in dir_1d.iterdir() if fp.is_file() and fp.suffix in (".parquet", ".csv")],
        key=lambda p: p.stem,
    )
    built = 0
    failed = 0
    for fp in files:
        sym = fp.stem
        try:
            df_1d = load_ohlcv(sym, "1d", cache_dir=base_dir)
            if df_1d is None or df_1d.empty:
                failed += 1
                continue
            df_1M = resample_monthly(df_1d)
            if df_1M.empty:
                failed += 1
                continue
            save_ohlcv(df_1M, sym, "1M", cache_dir=base_dir)
            built += 1
        except Exception as exc:
            failed += 1
            logger.warning("Failed building 1M for %s: %s", sym, exc)

    return {"total": len(files), "built": built, "failed": failed}


def _print_summary(label: str, results: list[dict[str, Any]], elapsed: float) -> int:
    ok_list = [r for r in results if r["ok"]]
    fail_list = [r for r in results if not r["ok"]]
    low_h = [r for r in ok_list if 0 < r["1h_bars"] < 250]
    empty_h = [r for r in ok_list if r["1h_bars"] == 0]

    print(
        f"[{label}] FETCH_SUMMARY: {len(ok_list)}/{len(results)} succeeded in {elapsed:.1f}s | "
        f"failed={len(fail_list)} | 1h<250={len(low_h)} | 1h=0={len(empty_h)}"
    )
    if ok_list:
        min_d = min(r["1d_bars"] for r in ok_list)
        max_d = max(r["1d_bars"] for r in ok_list)
        min_w = min(r["1w_bars"] for r in ok_list)
        max_w = max(r["1w_bars"] for r in ok_list)
        min_h = min(r["1h_bars"] for r in ok_list)
        max_h = max(r["1h_bars"] for r in ok_list)
        min_start = min(r["1d_start"] for r in ok_list if r["1d_start"])
        latest_1d = max(r["1d_end"] for r in ok_list if r["1d_end"])
        h_ends = [r["1h_end"] for r in ok_list if r["1h_end"]]
        latest_1h = max(h_ends) if h_ends else "N/A"
        print(
            f"[{label}] BAR_STATS: 1d=[{min_d}..{max_d}] ({min_start}..{latest_1d}) | "
            f"1w=[{min_w}..{max_w}] | 1h=[{min_h}..{max_h}] (latest={latest_1h})"
        )
    for r in fail_list:
        print(f"  FAIL {r['symbol']} ({r['name']}): {r['error']}")
    return 0 if not fail_list else 1


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Fetch and clean multi-board OHLCV data (ETF, Sector, Index)")
    parser.add_argument("--all", action="store_true", help="Fetch all 120 ETFs in config/etf_universe.json")
    parser.add_argument("--symbol", nargs="+", help="Fetch specific symbol(s)")
    parser.add_argument("--board", choices=get_board_names(), help="Fetch a specific board (etf, sector, index)")
    parser.add_argument("--all-boards", action="store_true", help="Fetch all boards (etf, sector, index)")
    parser.add_argument("--full-history", action="store_true", help="Force full-history fetch back to listing date")
    parser.add_argument("--build-monthly", action="store_true", help="Build 1M monthly cache from all existing 1d cache files")
    args = parser.parse_args()

    if not args.all and not args.symbol and not args.board and not args.all_boards and not args.build_monthly:
        parser.error("Specify --all, --symbol <code...>, --board <name>, --all-boards, or --build-monthly")

    if args.build_monthly:
        t0 = time.perf_counter()
        stats = build_monthly_from_cache()
        elapsed = time.perf_counter() - t0
        print(
            f"[1M] BUILD_MONTHLY: built={stats['built']}/{stats['total']} "
            f"(failed={stats['failed']}) in {elapsed:.2f}s"
        )
        return 0 if stats["failed"] == 0 else 1

    if args.all_boards:
        exit_code = 0
        for b in get_board_names():
            t0 = time.perf_counter()
            res = fetch_board(b, symbols=args.symbol, full_history=args.full_history)
            rc = _print_summary(b, res, time.perf_counter() - t0)
            if rc != 0:
                exit_code = 1
        return exit_code

    if args.board:
        t0 = time.perf_counter()
        res = fetch_board(args.board, symbols=args.symbol, full_history=args.full_history)
        return _print_summary(args.board, res, time.perf_counter() - t0)

    t0 = time.perf_counter()
    results = fetch_all(symbols=args.symbol, full_history=args.full_history)
    return _print_summary("etf", results, time.perf_counter() - t0)


if __name__ == "__main__":
    raise SystemExit(main())
