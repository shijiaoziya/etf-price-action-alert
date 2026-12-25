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
from zoneinfo import ZoneInfo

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
QT_QUOTE_URL = "https://qt.gtimg.cn/q={symbols}"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
THS_KLINE_LAST_URL = "https://d.10jqka.com.cn/v4/line/bk_{ths_code}/01/last.js"
THS_KLINE_TODAY_URL = "https://d.10jqka.com.cn/v4/line/bk_{ths_code}/01/today.js"
THS_KLINE_YEAR_URL = "https://d.10jqka.com.cn/v4/line/bk_{ths_code}/01/{year}.js"
DEFAULT_HISTORY_START = "1990-01-01"
DEFAULT_THS_SEED_PATH = ROOT_DIR / "data" / "ths_sector_seed_1d.parquet"

_thread_local = threading.local()
_backfill_lock = threading.Lock()
_ths_v_lock = threading.Lock()
_ths_seed_lock = threading.Lock()
_BACKFILL_DONE_CACHE: dict[Path, set[str]] = {}
_THS_SEED_CACHE: dict[Path, dict[str, pd.DataFrame]] = {}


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
                time.sleep(min(10.0, 1.0 * (2**attempt)))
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


def _backfill_missing_hfq_from_bfq(
    clean_hfq: pd.DataFrame,
    clean_bfq: pd.DataFrame,
    adj_series: pd.Series,
    cache_id: str,
) -> tuple[pd.DataFrame, pd.Series]:
    """Backfill trailing missing hfq daily bars from bfq bars using the latest adj_factor."""
    if clean_hfq.empty or clean_bfq.empty:
        return clean_hfq, adj_series

    hfq_max_ts = clean_hfq["timestamp"].max()
    tail_bfq = clean_bfq.loc[clean_bfq["timestamp"] > hfq_max_ts].tail(5).copy()
    if tail_bfq.empty:
        return clean_hfq, adj_series

    valid_adj = adj_series.dropna() if adj_series is not None and not adj_series.empty else pd.Series(dtype="float64")
    latest_adj = float(valid_adj.iloc[-1]) if not valid_adj.empty else 1.0

    for col in ("open", "high", "low", "close"):
        tail_bfq[col] = tail_bfq[col].astype("float64") * latest_adj

    merged_hfq = clean_ohlcv(
        pd.concat([clean_hfq, tail_bfq], ignore_index=True),
        cache_id,
        timeframe="1d",
    )
    extra_adj = pd.Series(
        latest_adj,
        index=pd.DatetimeIndex(tail_bfq["timestamp"]),
        dtype="float64",
    )
    base_adj = adj_series if adj_series is not None else pd.Series(dtype="float64")
    merged_adj = pd.concat([base_adj, extra_adj])
    merged_adj = merged_adj[~merged_adj.index.duplicated(keep="last")].sort_index()

    logger.info(
        "Backfilled %d lagging hfqday bar(s) for %s from bfq using latest_adj=%.6f (latest=%s)",
        len(tail_bfq),
        cache_id,
        latest_adj,
        tail_bfq["timestamp"].max().strftime("%Y-%m-%d"),
    )
    return merged_hfq, merged_adj


def fetch_tencent_realtime_quotes(
    query_symbols: list[str],
    timeout: int = 10,
) -> dict[str, dict[str, Any]]:
    """Batch-fetch realtime quotes from qt.gtimg.cn (prev_close = exchange ex-dividend reference)."""
    unique_syms = list(dict.fromkeys(str(s).strip() for s in query_symbols if str(s).strip()))
    if not unique_syms:
        return {}

    quotes: dict[str, dict[str, Any]] = {}
    sess = _get_session()
    batch_size = 50
    for i in range(0, len(unique_syms), batch_size):
        batch = unique_syms[i : i + batch_size]
        url = QT_QUOTE_URL.format(symbols=",".join(batch))
        try:
            resp = sess.get(url, timeout=timeout)
            resp.raise_for_status()
            for raw_line in resp.text.splitlines():
                line = raw_line.strip()
                if not line.startswith("v_") or '="' not in line:
                    continue
                sym_part, _, rest = line.partition('="')
                sym = sym_part[2:].strip()
                payload = rest.rstrip('";').strip()
                parts = payload.split("~")
                if len(parts) <= 30:
                    continue
                try:
                    now_val = float(parts[3]) if parts[3] else 0.0
                    prev_close_val = float(parts[4]) if parts[4] else 0.0
                    open_val = float(parts[5]) if parts[5] else 0.0
                except ValueError:
                    continue
                raw_dt = str(parts[30]).strip()
                quote_date = ""
                if len(raw_dt) >= 8 and raw_dt[:8].isdigit():
                    quote_date = f"{raw_dt[:4]}-{raw_dt[4:6]}-{raw_dt[6:8]}"
                elif len(raw_dt) >= 10 and raw_dt[4] == "-" and raw_dt[7] == "-":
                    quote_date = raw_dt[:10]
                quotes[sym] = {
                    "now": now_val,
                    "prev_close": prev_close_val,
                    "open": open_val,
                    "quote_date": quote_date,
                }
        except Exception as exc:
            logger.warning("Failed to fetch qt.gtimg.cn realtime quotes for batch %d: %s", i // batch_size, exc)
    return quotes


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


def _compute_proportional_qfq_scale(
    clean_hfq: pd.DataFrame,
    clean_bfq: pd.DataFrame,
    qt_quote: dict[str, Any] | None = None,
    is_etf: bool = False,
) -> tuple[float, pd.Timestamp | None]:
    """Compute proportional QFQ scale anchored to ex-dividend prev_close (when newer) or latest bfq/hfq."""
    if clean_hfq.empty:
        return 1.0, None

    hfq_max_ts = clean_hfq["timestamp"].max()
    h_rows = clean_hfq.loc[clean_hfq["timestamp"] == hfq_max_ts, "close"]
    h_last = float(h_rows.iloc[-1]) if not h_rows.empty else 0.0

    b_last = 0.0
    if not clean_bfq.empty:
        b_rows = clean_bfq.loc[clean_bfq["timestamp"] == hfq_max_ts, "close"]
        if not b_rows.empty:
            b_last = float(b_rows.iloc[-1])

    if not is_etf:
        return 1.0, hfq_max_ts

    if qt_quote and h_last > 0:
        q_date_str = str(qt_quote.get("quote_date") or "").strip()
        try:
            prev_close = float(qt_quote.get("prev_close") or 0.0)
        except (TypeError, ValueError):
            prev_close = 0.0
        if q_date_str and prev_close > 0:
            try:
                q_date = pd.Timestamp(q_date_str).normalize()
                if q_date > hfq_max_ts.normalize():
                    return prev_close / h_last, hfq_max_ts
            except Exception:
                pass

    if h_last > 0 and b_last > 0:
        return b_last / h_last, hfq_max_ts

    return 1.0, hfq_max_ts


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
    qt_quote: dict[str, Any] | None = None,
    is_etf: bool = False,
) -> tuple[pd.DataFrame, pd.Series]:
    """Fetch hfq & bfq daily bars, apply proportional QFQ for ETFs, with smart incremental cache."""

    def _apply_proportional_qfq(
        clean_hfq: pd.DataFrame,
        clean_bfq: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.Series]:
        raw_adj = _compute_adj_series(clean_hfq, clean_bfq)
        if clean_hfq.empty:
            raw_adj.attrs["hfq_max_date"] = None
            raw_adj.attrs["is_qfq"] = bool(is_etf)
            return clean_hfq, raw_adj

        scale, hfq_max_ts = _compute_proportional_qfq_scale(
            clean_hfq,
            clean_bfq,
            qt_quote=qt_quote,
            is_etf=is_etf,
        )
        clean_qfq = clean_hfq.copy()
        if scale != 1.0:
            for col in ("open", "high", "low", "close"):
                clean_qfq[col] = (clean_qfq[col].astype("float64") * scale).astype("float64")
            clean_qfq = clean_ohlcv(clean_qfq, cache_id, timeframe="1d")
        qfq_adj = (raw_adj * scale).astype("float64")

        if not clean_bfq.empty and hfq_max_ts is not None:
            tail_bfq = clean_bfq.loc[clean_bfq["timestamp"] > hfq_max_ts].tail(5).copy()
            if not tail_bfq.empty:
                clean_qfq = clean_ohlcv(
                    pd.concat([clean_qfq, tail_bfq], ignore_index=True),
                    cache_id,
                    timeframe="1d",
                )
                extra_adj = pd.Series(
                    1.0,
                    index=pd.DatetimeIndex(tail_bfq["timestamp"]),
                    dtype="float64",
                )
                qfq_adj = pd.concat([qfq_adj, extra_adj])
                qfq_adj = qfq_adj[~qfq_adj.index.duplicated(keep="last")].sort_index()

        qfq_adj.attrs["hfq_max_date"] = hfq_max_ts.normalize() if hfq_max_ts is not None else None
        qfq_adj.attrs["is_qfq"] = bool(is_etf)
        return clean_qfq, qfq_adj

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
                clean_new_qfq, qfq_adj = _apply_proportional_qfq(clean_new_hfq, clean_new_bfq)

                ov = pd.merge(
                    existing_1d[["timestamp", "close"]].rename(columns={"close": "old_close"}),
                    clean_new_qfq[["timestamp", "close"]].rename(columns={"close": "new_close"}),
                    on="timestamp",
                    how="inner",
                )
                if len(ov) > 1:
                    ov = ov.loc[ov["timestamp"] < ov["timestamp"].max()]
                if not ov.empty:
                    rel_diff = np.abs(ov["new_close"] - ov["old_close"]) / np.maximum(ov["old_close"], 1e-12)
                    max_rel_diff = float(rel_diff.max())
                    if max_rel_diff < 1e-4:
                        merged_1d = clean_ohlcv(
                            pd.concat([existing_1d, clean_new_qfq], ignore_index=True),
                            cache_id,
                            timeframe="1d",
                        )

                        earliest_cached = merged_1d["timestamp"].min()
                        if earliest_cached >= pd.Timestamp("2019-01-01") and not _is_backfill_done(cache_id, cache_dir):
                            probe_end = (earliest_cached.date() - timedelta(days=1)).strftime("%Y-%m-%d")
                            if probe_end >= start_date:
                                older_hfq, older_bfq = _fetch_tencent_reverse_slices(
                                    query_symbol,
                                    cache_id,
                                    start_date=start_date,
                                    end_date=probe_end,
                                    timeout=timeout,
                                    retries=retries,
                                )
                                if older_hfq:
                                    older_raw = clean_ohlcv(
                                        pd.concat(older_hfq, ignore_index=True),
                                        cache_id,
                                        timeframe="1d",
                                    )
                                    scale, _ = _compute_proportional_qfq_scale(
                                        clean_new_hfq,
                                        clean_new_bfq,
                                        qt_quote=qt_quote,
                                        is_etf=is_etf,
                                    )
                                    if scale != 1.0 and not older_raw.empty:
                                        for col in ("open", "high", "low", "close"):
                                            older_raw[col] = (older_raw[col].astype("float64") * scale).astype("float64")
                                    merged_1d = clean_ohlcv(
                                        pd.concat([older_raw, merged_1d], ignore_index=True),
                                        cache_id,
                                        timeframe="1d",
                                    )
                            _mark_backfill_done(cache_id, cache_dir)

                        return merged_1d, qfq_adj
                    logger.info(
                        "Split/adj change detected for %s (max_rel_diff=%.6f >= 1e-4); re-fetching full history",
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
    clean_qfq, qfq_adj = _apply_proportional_qfq(clean_hfq, clean_bfq)
    if cache_dir is not None and not clean_qfq.empty:
        _mark_backfill_done(cache_id, cache_dir)
    return clean_qfq, qfq_adj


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


def synthesize_intraday_daily_bar(
    df_1h: pd.DataFrame,
    target_date: pd.Timestamp | str,
    symbol: str,
) -> pd.DataFrame:
    """Synthesize a single canonical 1d OHLCV bar from 1h bars on target_date."""
    if df_1h is None or df_1h.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    target_ts = pd.Timestamp(target_date).normalize()
    if pd.isna(target_ts):
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    work = df_1h.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], errors="coerce")
    work = work.dropna(subset=["timestamp"])
    day_df = work.loc[work["timestamp"].dt.normalize() == target_ts].sort_values("timestamp", kind="mergesort")
    if day_df.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    bar = {
        "timestamp": target_ts,
        "symbol": str(symbol),
        "open": float(day_df["open"].iloc[0]),
        "high": float(day_df["high"].max()),
        "low": float(day_df["low"].min()),
        "close": float(day_df["close"].iloc[-1]),
        "volume": float(day_df["volume"].sum()),
    }
    return pd.DataFrame([bar], columns=CANONICAL_COLUMNS)


_VALID_INTRADAY_1H_SLOTS = ("10:30", "11:30", "14:00", "15:00")


def resolve_intraday_1h_cutoff(
    snapshot_slot: str | None = None,
    now_cst: datetime | None = None,
) -> pd.Timestamp:
    """Resolve naive Asia/Shanghai cutoff timestamp for closed intraday 1h bars."""
    tz_cst = ZoneInfo("Asia/Shanghai")
    if now_cst is None:
        ref_naive = datetime.now(tz_cst).replace(tzinfo=None)
    elif now_cst.tzinfo is not None:
        ref_naive = now_cst.astimezone(tz_cst).replace(tzinfo=None)
    else:
        ref_naive = now_cst

    slot = snapshot_slot.strip() if isinstance(snapshot_slot, str) else None
    if slot in _VALID_INTRADAY_1H_SLOTS:
        hh, mm = map(int, slot.split(":"))
        slot_ts = pd.Timestamp(ref_naive.replace(hour=hh, minute=mm, second=0, microsecond=0))
        return min(slot_ts, pd.Timestamp(ref_naive))

    hm = (ref_naive.hour, ref_naive.minute)
    if hm >= (15, 0):
        return pd.Timestamp(ref_naive.replace(hour=15, minute=0, second=0, microsecond=0))
    if hm >= (14, 0):
        return pd.Timestamp(ref_naive.replace(hour=14, minute=0, second=0, microsecond=0))
    if hm >= (11, 30):
        return pd.Timestamp(ref_naive.replace(hour=11, minute=30, second=0, microsecond=0))
    if hm >= (10, 30):
        return pd.Timestamp(ref_naive.replace(hour=10, minute=30, second=0, microsecond=0))
    prev_day = ref_naive.date() - timedelta(days=1)
    return pd.Timestamp(datetime.combine(prev_day, datetime.max.time()).replace(microsecond=0))


def filter_closed_intraday_1h_bars(
    df_1h: pd.DataFrame,
    cutoff_ts: pd.Timestamp,
) -> pd.DataFrame:
    """Strictly drop unclosed intraday 1h bars with timestamp > cutoff_ts."""
    if df_1h is None or df_1h.empty:
        return df_1h if df_1h is not None else pd.DataFrame(columns=CANONICAL_COLUMNS)
    cutoff_naive = pd.Timestamp(cutoff_ts)
    if cutoff_naive.tzinfo is not None:
        cutoff_naive = cutoff_naive.tz_convert("Asia/Shanghai").tz_localize(None)
    ts = pd.to_datetime(df_1h["timestamp"], errors="coerce")
    if getattr(ts.dt, "tz", None) is not None:
        ts = ts.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    mask = ts.notna() & (ts <= cutoff_naive)
    return df_1h.loc[mask].reset_index(drop=True)


def upsert_intraday_daily_snapshot(
    df_1d: pd.DataFrame,
    df_1h: pd.DataFrame,
    symbol: str,
) -> pd.DataFrame:
    """Upsert today's 1d bar synthesized from 1h bars into df_1d and return cleaned 1d DataFrame."""
    if df_1h is None or df_1h.empty:
        return df_1d if df_1d is not None else pd.DataFrame(columns=CANONICAL_COLUMNS)

    ts_1h = pd.to_datetime(df_1h["timestamp"], errors="coerce").dropna()
    if ts_1h.empty:
        return df_1d if df_1d is not None else pd.DataFrame(columns=CANONICAL_COLUMNS)

    latest_1h_date = ts_1h.max().normalize()
    base_1d = df_1d.copy() if df_1d is not None and not df_1d.empty else pd.DataFrame(columns=CANONICAL_COLUMNS)
    if not base_1d.empty:
        base_1d["timestamp"] = pd.to_datetime(base_1d["timestamp"], errors="coerce")
        base_1d = base_1d.dropna(subset=["timestamp"])

    if not base_1d.empty:
        latest_1d_date = base_1d["timestamp"].max().normalize()
        if latest_1h_date < latest_1d_date:
            return df_1d

    snap_bar = synthesize_intraday_daily_bar(df_1h, latest_1h_date, symbol)
    if snap_bar.empty:
        return df_1d if df_1d is not None else pd.DataFrame(columns=CANONICAL_COLUMNS)

    if not base_1d.empty:
        same_day = base_1d.loc[base_1d["timestamp"].dt.normalize() == latest_1h_date]
        if not same_day.empty:
            orig_vol = float(pd.to_numeric(same_day["volume"], errors="coerce").fillna(0.0).max())
            snap_vol = float(pd.to_numeric(snap_bar["volume"].iloc[0], errors="coerce") or 0.0)
            if snap_vol <= 24.0 and orig_vol > snap_vol * 10.0:
                snap_bar = snap_bar.copy()
                snap_bar.loc[snap_bar.index[0], "volume"] = orig_vol
        base_1d = base_1d.loc[base_1d["timestamp"].dt.normalize() != latest_1h_date]
        combined = pd.concat([base_1d[CANONICAL_COLUMNS], snap_bar], ignore_index=True)
    else:
        combined = snap_bar

    return clean_ohlcv(combined, symbol, timeframe="1d")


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
        adj_clean = adj_series.dropna().copy()
        adj_clean.index = pd.DatetimeIndex(adj_clean.index).normalize()
        adj_clean = adj_clean.sort_index()
        adj_clean = adj_clean[~adj_clean.index.duplicated(keep="last")]
        is_qfq = bool(adj_series.attrs.get("is_qfq", False))
        hfq_max_date = adj_series.attrs.get("hfq_max_date")
        if not adj_clean.empty:
            bar_dates = pd.DatetimeIndex(clean_new["timestamp"].dt.normalize())
            aligned_factors = adj_clean.reindex(bar_dates, method="ffill")
            if aligned_factors.isna().any():
                aligned_factors = aligned_factors.bfill().fillna(1.0)
            factors = aligned_factors.to_numpy(dtype="float64")
            if is_qfq:
                cutoff_date = (
                    pd.Timestamp(hfq_max_date).normalize()
                    if hfq_max_date is not None
                    else adj_clean.index.max()
                )
                factors = np.where(bar_dates > cutoff_date, 1.0, factors)
            for col in ("open", "high", "low", "close"):
                clean_new[col] = (clean_new[col].to_numpy(dtype="float64") * factors).astype("float64")

    existing = load_ohlcv(cache_id, "1h", cache_dir=cache_dir)
    if existing is not None and not existing.empty and not clean_new.empty:
        ov_1h = pd.merge(
            existing[["timestamp", "close"]].rename(columns={"close": "old_close"}),
            clean_new[["timestamp", "close"]].rename(columns={"close": "new_close"}),
            on="timestamp",
            how="inner",
        )
        if not ov_1h.empty:
            rel_diff_1h = np.abs(ov_1h["new_close"] - ov_1h["old_close"]) / np.maximum(ov_1h["old_close"], 1e-12)
            if float(rel_diff_1h.max()) >= 1e-4:
                valid_ratio = (ov_1h["old_close"] > 0) & (ov_1h["new_close"] > 0)
                if valid_ratio.any():
                    scale_1h = float(
                        np.median(ov_1h.loc[valid_ratio, "new_close"] / ov_1h.loc[valid_ratio, "old_close"])
                    )
                    min_new_ts = clean_new["timestamp"].min()
                    older_mask = existing["timestamp"] < min_new_ts
                    if older_mask.any() and scale_1h > 0:
                        existing = existing.copy()
                        for col in ("open", "high", "low", "close"):
                            existing.loc[older_mask, col] = (
                                existing.loc[older_mask, col].astype("float64") * scale_1h
                            )
        combined = pd.concat([existing, clean_new], ignore_index=True)
    elif existing is not None and not existing.empty:
        combined = existing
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


def _get_ths_v_cookie() -> str | None:
    """Generate THS 'v' cookie via py_mini_racer + akshare ths.js, or return None on fallback."""
    try:
        import akshare as ak
        from py_mini_racer import MiniRacer

        ths_js_path = Path(ak.__file__).resolve().parent / "data" / "ths.js"
        if not ths_js_path.exists():
            return None
        js_code = ths_js_path.read_text(encoding="utf-8")
        with _ths_v_lock:
            ctx = MiniRacer()
            ctx.eval(js_code)
            token = ctx.call("v")
        return str(token) if token else None
    except Exception as exc:
        logger.debug("THS v-cookie generation unavailable, falling back to standard headers: %s", exc)
        return None


def _get_ths_headers() -> dict[str, str]:
    """Build HTTP headers for 10jqka requests, attaching dynamic 'v' cookie when available."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Referer": "https://q.10jqka.com.cn/",
    }
    v_cookie = _get_ths_v_cookie()
    if v_cookie:
        headers["Cookie"] = f"v={v_cookie}"
    return headers


def _request_ths_jsonp(url: str, timeout: int = 15, retries: int = 3) -> dict[str, Any]:
    """GET 10jqka JSONP endpoint with retries and return parsed JSON dict (empty dict on 404)."""
    sess = _get_session()
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = sess.get(url, headers=_get_ths_headers(), timeout=timeout)
            if resp.status_code == 404:
                return {}
            resp.raise_for_status()
            text = resp.text.strip()
            l_idx = text.find("(")
            r_idx = text.rfind(")")
            if l_idx == -1 or r_idx == -1 or r_idx <= l_idx:
                raise ValueError(f"Unexpected JSONP payload from {url}: {text[:120]!r}")
            return json.loads(text[l_idx + 1 : r_idx])
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(min(10.0, 1.0 * (2**attempt)))
    raise RuntimeError(f"THS request failed after {retries} attempts: {url} -> {last_exc}")


def _parse_ths_kline_data(data_str: str, cache_id: str) -> list[dict[str, Any]]:
    """Parse THS semicolon-separated kline string 'YYYYMMDD,o,h,l,c,vol,amt,...' into records."""
    records: list[dict[str, Any]] = []
    if not data_str:
        return records
    for raw_row in str(data_str).split(";"):
        row = raw_row.strip()
        if not row:
            continue
        parts = row.split(",")
        if len(parts) < 6:
            continue
        dt_str = parts[0].strip()
        ts = pd.to_datetime(dt_str, format="%Y%m%d", errors="coerce")
        if pd.isna(ts):
            ts = pd.to_datetime(dt_str, errors="coerce")
        if pd.isna(ts):
            continue
        amt_val: Any = parts[6].strip() if len(parts) >= 7 and parts[6].strip() else 0.0
        records.append(
            {
                "timestamp": ts,
                "symbol": cache_id,
                "open": parts[1],
                "high": parts[2],
                "low": parts[3],
                "close": parts[4],
                "volume": parts[5],
                "amount": amt_val,
            }
        )
    return records


def _load_ths_seed_1d(
    cache_id: str,
    seed_path: Path | None = None,
) -> pd.DataFrame:
    """Thread-safely load and cache bundled THS 1d historical seed grouped by symbol."""
    # 2026-12-25: 定案——同花顺 90 行业历史底库只读一次按 symbol 分组缓存，避免冷启动 90 行业全量重拉历史年触发 403/502
    resolved = Path(seed_path if seed_path is not None else DEFAULT_THS_SEED_PATH).resolve()
    with _ths_seed_lock:
        grouped = _THS_SEED_CACHE.get(resolved)
        if grouped is None:
            grouped = {}
            if resolved.exists():
                try:
                    seed_df = pd.read_parquet(resolved)
                    if not seed_df.empty and "symbol" in seed_df.columns:
                        seed_df = seed_df[CANONICAL_COLUMNS].copy()
                        seed_df["timestamp"] = pd.to_datetime(seed_df["timestamp"], errors="coerce")
                        seed_df = seed_df.dropna(subset=["timestamp"])
                        for sym, grp in seed_df.groupby("symbol", sort=False):
                            grouped[str(sym)] = grp.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
                except Exception as exc:
                    logger.warning("Failed to load THS seed %s: %s", resolved, exc)
            _THS_SEED_CACHE[resolved] = grouped
        hit = grouped.get(cache_id)
        return hit.copy() if hit is not None else pd.DataFrame(columns=CANONICAL_COLUMNS)


def fetch_ths_industry_daily(
    ths_code: str,
    cache_id: str,
    existing_1d: pd.DataFrame | None = None,
    timeout: int = 15,
    retries: int = 5,
) -> pd.DataFrame:
    """Fetch daily OHLCV + amount for a THS industry index with incremental year skipping & 502 preservation."""
    # 2026-12-25: 定案——同花顺行业日线先解析 last.js 并与 existing_1d 合并统计每年覆盖度（含当年），连续则跳过 {yr}.js，残缺年低并发礼貌补拉
    cols_with_amt = CANONICAL_COLUMNS + ["amount"]

    try:
        last_payload = _request_ths_jsonp(
            THS_KLINE_LAST_URL.format(ths_code=ths_code),
            timeout=timeout,
            retries=retries,
        )
    except Exception as exc:
        logger.warning("THS last.js failed for %s (%s): %s", cache_id, ths_code, exc)
        if existing_1d is not None and not existing_1d.empty:
            preserved = clean_ohlcv(existing_1d[CANONICAL_COLUMNS], cache_id, timeframe="1d")
            if not preserved.empty:
                preserved["amount"] = (
                    pd.to_numeric(existing_1d["amount"], errors="coerce").fillna(0.0).astype("float64")
                    if "amount" in existing_1d.columns
                    else 0.0
                )
                return preserved[cols_with_amt].reset_index(drop=True)
        raise

    last_records: list[dict[str, Any]] = (
        _parse_ths_kline_data(str(last_payload["data"]), cache_id)
        if last_payload.get("data")
        else []
    )

    years_raw = last_payload.get("year")
    expected_by_year: dict[str, int | None] = {}
    if isinstance(years_raw, dict):
        for k, v in years_raw.items():
            try:
                expected_by_year[str(k)] = int(v) if v is not None else None
            except (TypeError, ValueError):
                expected_by_year[str(k)] = None
        years = sorted(expected_by_year.keys())
    elif isinstance(years_raw, list):
        expected_by_year = {str(y): None for y in years_raw}
        years = sorted(expected_by_year.keys())
    else:
        years = []

    existing_records: list[dict[str, Any]] = []
    existing_ts_list: list[pd.Timestamp] = []
    if existing_1d is not None and not existing_1d.empty:
        ex_df = existing_1d.copy()
        ex_df["timestamp"] = pd.to_datetime(ex_df["timestamp"], errors="coerce")
        ex_df = ex_df.dropna(subset=["timestamp"]).sort_values("timestamp", kind="mergesort")
        if not ex_df.empty:
            existing_ts_list = list(ex_df["timestamp"].drop_duplicates().sort_values())
            has_amt = "amount" in ex_df.columns
            for row in ex_df.itertuples(index=False):
                existing_records.append(
                    {
                        "timestamp": row.timestamp,
                        "symbol": cache_id,
                        "open": row.open,
                        "high": row.high,
                        "low": row.low,
                        "close": row.close,
                        "volume": row.volume,
                        "amount": getattr(row, "amount", 0.0) if has_amt else 0.0,
                    }
                )

    last_ts_list = [pd.Timestamp(r["timestamp"]) for r in last_records if r.get("timestamp") is not None]
    existing_by_year: dict[str, pd.DatetimeIndex] = {}
    if existing_ts_list:
        ex_idx = pd.DatetimeIndex(existing_ts_list).unique().sort_values()
        for yr_val in ex_idx.year.unique():
            existing_by_year[str(yr_val)] = ex_idx[ex_idx.year == yr_val]

    last_by_year: dict[str, pd.DatetimeIndex] = {}
    if last_ts_list:
        la_idx = pd.DatetimeIndex(last_ts_list).unique().sort_values()
        for yr_val in la_idx.year.unique():
            last_by_year[str(yr_val)] = la_idx[la_idx.year == yr_val]

    merged_all_ts = pd.DatetimeIndex(existing_ts_list + last_ts_list).unique().sort_values()
    merged_by_year: dict[str, pd.DatetimeIndex] = {}
    for yr_val in merged_all_ts.year.unique():
        merged_by_year[str(yr_val)] = merged_all_ts[merged_all_ts.year == yr_val]

    current_year = str(datetime.now(ZoneInfo("Asia/Shanghai")).year)
    latest_year = years[-1] if years else current_year
    fetched_records: list[dict[str, Any]] = []
    for yr in years:
        exp_cnt = expected_by_year.get(yr)
        yr_ts = merged_by_year.get(yr, pd.DatetimeIndex([]))
        cnt = int(len(yr_ts))
        max_gap = int(yr_ts.to_series().diff().dt.days.max()) if cnt >= 2 else (0 if cnt == 1 else 999)

        if yr == latest_year:
            prev_ts = merged_all_ts[merged_all_ts < pd.Timestamp(f"{yr}-01-01")]
            anchor_ts = prev_ts[-1] if len(prev_ts) > 0 else pd.Timestamp(f"{yr}-01-01")
            head_gap = int((yr_ts[0] - anchor_ts).days) if cnt > 0 else 999
            ex_yr = existing_by_year.get(yr, pd.DatetimeIndex([]))
            la_yr = last_by_year.get(yr, pd.DatetimeIndex([]))
            has_overlap = len(ex_yr) > 0 and len(la_yr) > 0 and ex_yr.max() >= la_yr.min()
            enough_bars = exp_cnt is None or cnt >= int(exp_cnt * 0.9)
            is_complete = cnt > 0 and head_gap <= 30 and max_gap <= 30 and (enough_bars or has_overlap)
        else:
            is_complete = (
                cnt > 0
                and (cnt >= 2 and max_gap <= 30 or cnt == 1 and exp_cnt == 1)
                and (exp_cnt is None or cnt >= exp_cnt)
            )

        if is_complete:
            continue

        time.sleep(0.5)
        try:
            yr_payload = _request_ths_jsonp(
                THS_KLINE_YEAR_URL.format(ths_code=ths_code, year=yr),
                timeout=timeout,
                retries=retries,
            )
            if yr_payload.get("data"):
                fetched_records.extend(_parse_ths_kline_data(str(yr_payload["data"]), cache_id))
        except Exception as exc:
            logger.warning("THS year %s unavailable for %s (%s): %s", yr, cache_id, ths_code, exc)

    if last_records:
        fetched_records.extend(last_records)

    existing_max_ts = max(
        (pd.Timestamp(r["timestamp"]) for r in (existing_records + fetched_records)),
        default=None,
    )
    try:
        today_payload = _request_ths_jsonp(
            THS_KLINE_TODAY_URL.format(ths_code=ths_code),
            timeout=timeout,
            retries=1,
        )
        today_records = _parse_ths_today_payload(today_payload, ths_code, cache_id)
        for rec in today_records:
            rec_ts = pd.Timestamp(rec["timestamp"])
            if existing_max_ts is None or rec_ts > existing_max_ts:
                rec.setdefault("amount", 0.0)
                fetched_records.append(rec)
    except Exception as exc:
        logger.debug("THS today.js fallback skipped for %s (%s): %s", cache_id, ths_code, exc)

    records = existing_records + fetched_records
    if not records:
        return pd.DataFrame(columns=cols_with_amt)

    for rec in records:
        rec.setdefault("amount", 0.0)

    raw_df = pd.DataFrame(records)
    raw_df["timestamp"] = pd.to_datetime(raw_df["timestamp"], errors="coerce")
    raw_df = raw_df.dropna(subset=["timestamp"]).drop_duplicates(subset=["timestamp"], keep="last")
    raw_df["amount"] = pd.to_numeric(raw_df["amount"], errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float64")
    clean_df = clean_ohlcv(raw_df[CANONICAL_COLUMNS], cache_id, timeframe="1d")
    if clean_df.empty:
        return pd.DataFrame(columns=cols_with_amt)

    if len(clean_df) >= 2:
        max_merged_gap = int(clean_df["timestamp"].sort_values().diff().dt.days.max())
        if max_merged_gap > 30:
            logger.warning(
                "THS merged 1d still has %d-day gap (>30d) for %s (%s)",
                max_merged_gap,
                cache_id,
                ths_code,
            )

    amt_df = (
        raw_df[["timestamp", "amount"]]
        .dropna(subset=["timestamp"])
        .sort_values("timestamp", kind="mergesort")
        .drop_duplicates(subset=["timestamp"], keep="last")
    )
    merged = pd.merge(clean_df, amt_df, on="timestamp", how="left")
    merged["amount"] = merged["amount"].fillna(0.0).astype("float64")
    return merged[cols_with_amt].reset_index(drop=True)


def _parse_ths_today_payload(payload: dict[str, Any], ths_code: str, cache_id: str) -> list[dict[str, Any]]:
    """Best-effort parse of THS today.js JSONP payload into kline records."""
    if not isinstance(payload, dict) or not payload:
        return []
    if payload.get("data"):
        return _parse_ths_kline_data(str(payload["data"]), cache_id)

    candidate = payload.get(f"bk_{ths_code}") or payload.get(ths_code)
    if not isinstance(candidate, dict):
        for val in payload.values():
            if isinstance(val, dict) and "1" in val and "11" in val:
                candidate = val
                break
    if not isinstance(candidate, dict):
        return []

    dt_str = str(candidate.get("1") or "").strip()
    ts = pd.to_datetime(dt_str, format="%Y%m%d", errors="coerce")
    if pd.isna(ts):
        ts = pd.to_datetime(dt_str, errors="coerce")
    if pd.isna(ts):
        return []

    o = candidate.get("7")
    h = candidate.get("8")
    l_val = candidate.get("9")
    c = candidate.get("11")
    v = candidate.get("13")
    if any(x is None or str(x).strip() == "" for x in (o, h, l_val, c, v)):
        return []

    return [
        {
            "timestamp": ts,
            "symbol": cache_id,
            "open": o,
            "high": h,
            "low": l_val,
            "close": c,
            "volume": v,
            "amount": candidate.get("19") or 0.0,
        }
    ]


def fetch_ths_industry_intraday(
    ths_code: str,
    cache_id: str,
    existing_1d: pd.DataFrame | None,
    timeout: int = 15,
    retries: int = 3,
) -> pd.DataFrame:
    """Fetch intraday THS industry daily bar (last.js + optional today.js) and merge with existing_1d."""
    if existing_1d is None or existing_1d.empty:
        return fetch_ths_industry_daily(ths_code, cache_id, timeout=timeout, retries=retries)

    records: list[dict[str, Any]] = []
    try:
        last_payload = _request_ths_jsonp(
            THS_KLINE_LAST_URL.format(ths_code=ths_code),
            timeout=timeout,
            retries=retries,
        )
        if last_payload.get("data"):
            records.extend(_parse_ths_kline_data(str(last_payload["data"]), cache_id))
    except Exception as exc:
        logger.warning(
            "THS last.js failed for %s (%s); falling back to existing_1d/today.js: %s",
            cache_id,
            ths_code,
            exc,
        )

    try:
        today_payload = _request_ths_jsonp(
            THS_KLINE_TODAY_URL.format(ths_code=ths_code),
            timeout=timeout,
            retries=1,
        )
        today_records = _parse_ths_today_payload(today_payload, ths_code, cache_id)
        if today_records:
            records.extend(today_records)
    except Exception as exc:
        logger.debug("THS today.js fallback to last.js for %s (%s): %s", cache_id, ths_code, exc)

    if not records:
        return clean_ohlcv(existing_1d[CANONICAL_COLUMNS], cache_id, timeframe="1d")

    new_df = pd.DataFrame(records)[CANONICAL_COLUMNS]
    combined = pd.concat([existing_1d[CANONICAL_COLUMNS], new_df], ignore_index=True)
    return clean_ohlcv(combined, cache_id, timeframe="1d")


def _parse_cn_amount_yi(val: Any) -> float | None:
    """Convert Chinese monetary string (e.g. '12.34亿', '-5600万') or number into float in 亿元."""
    if val is None:
        return None
    if isinstance(val, (int, float, np.number)):
        fval = float(val)
        return None if not np.isfinite(fval) else fval
    text = str(val).strip().replace(",", "")
    if not text or text in {"-", "--", "nan", "NaN", "None"}:
        return None
    mult = 1.0
    if text.endswith("亿元"):
        text = text[:-2].strip()
    elif text.endswith("亿"):
        text = text[:-1].strip()
    elif text.endswith("万元"):
        text = text[:-2].strip()
        mult = 1e-4
    elif text.endswith("万"):
        text = text[:-1].strip()
        mult = 1e-4
    elif text.endswith("元"):
        text = text[:-1].strip()
        mult = 1e-8
    try:
        fval = float(text) * mult
        return None if not np.isfinite(fval) else round(fval, 6)
    except ValueError:
        return None


def _parse_pct_float(val: Any) -> float | None:
    """Parse percentage string like '+3.45%' or numeric value into float."""
    if val is None:
        return None
    if isinstance(val, (int, float, np.number)):
        fval = float(val)
        return None if not np.isfinite(fval) else fval
    text = str(val).strip().rstrip("%").strip()
    if not text or text in {"-", "--", "nan", "NaN", "None"}:
        return None
    try:
        fval = float(text)
        return None if not np.isfinite(fval) else fval
    except ValueError:
        return None


def _find_col(columns: list[str], *candidates: str) -> str | None:
    """Return first matching column name by exact match or substring priority."""
    for cand in candidates:
        if cand in columns:
            return cand
    for cand in candidates:
        for col in columns:
            if cand in col:
                return col
    return None


def fetch_ths_industry_fund_flow(cache_dir: Path | None = None) -> dict[str, Any]:
    """Fetch 5-period THS industry fund flows via akshare and persist data/cache/ths_fund_flow.json."""
    import akshare as ak

    if cache_dir is None:
        settings = _load_settings()
        rel_dir = settings.get("data_source", {}).get("cache", {}).get("dir", "data/cache")
        resolved_dir = ROOT_DIR / rel_dir
    else:
        resolved_dir = Path(cache_dir)

    name_to_code: dict[str, str] = {}
    sector_path = ROOT_DIR / "config" / "sector_universe.json"
    if sector_path.exists():
        try:
            items = json.loads(sector_path.read_text(encoding="utf-8"))
            for it in items:
                if it.get("source") == "ths" and it.get("name") and it.get("code"):
                    name_to_code[str(it["name"]).strip()] = str(it["code"]).strip()
        except Exception:
            pass

    if not name_to_code:
        df_names = ak.stock_board_industry_name_ths()
        if df_names is not None and not df_names.empty:
            for _, row in df_names.iterrows():
                nm = str(row.get("name", "")).strip()
                cd = str(row.get("code", "")).strip()
                if nm and cd:
                    name_to_code[nm] = cd

    periods: tuple[tuple[str, str], ...] = (
        ("即时", "net_1d"),
        ("3日排行", "net_3d"),
        ("5日排行", "net_5d"),
        ("10日排行", "net_10d"),
        ("20日排行", "net_20d"),
    )

    by_name: dict[str, dict[str, Any]] = {}

    def _ensure_entry(ind_name: str) -> dict[str, Any]:
        if ind_name not in by_name:
            by_name[ind_name] = {
                "name": ind_name,
                "code": name_to_code.get(ind_name, ""),
                "net_1d": None,
                "inflow_1d": None,
                "outflow_1d": None,
                "net_3d": None,
                "net_5d": None,
                "net_10d": None,
                "net_20d": None,
                "lead_stock": None,
                "lead_pct": None,
            }
        return by_name[ind_name]

    for sym_label, net_key in periods:
        df = ak.stock_fund_flow_industry_ths(symbol=sym_label)
        if df is None or df.empty:
            raise RuntimeError(f"ak.stock_fund_flow_industry_ths(symbol={sym_label!r}) returned empty DataFrame")
        cols = [str(c) for c in df.columns]
        name_col = _find_col(cols, "行业", "行业名称", "板块名称", "名称")
        net_col = _find_col(cols, "净额", "净流入", "资金净流入")
        if name_col is None or net_col is None:
            raise RuntimeError(
                f"Unexpected columns for symbol={sym_label!r}: {cols}"
            )
        inflow_col = _find_col(cols, "流入资金", "流入") if sym_label == "即时" else None
        outflow_col = _find_col(cols, "流出资金", "流出") if sym_label == "即时" else None
        lead_stock_col = _find_col(cols, "领涨股") if sym_label == "即时" else None
        lead_pct_col = _find_col(cols, "领涨股-涨跌幅", "领涨股涨跌幅") if sym_label == "即时" else None

        for _, row in df.iterrows():
            ind_name = str(row[name_col]).strip()
            if not ind_name:
                continue
            entry = _ensure_entry(ind_name)
            entry[net_key] = _parse_cn_amount_yi(row[net_col])
            if sym_label == "即时":
                if inflow_col:
                    entry["inflow_1d"] = _parse_cn_amount_yi(row[inflow_col])
                if outflow_col:
                    entry["outflow_1d"] = _parse_cn_amount_yi(row[outflow_col])
                if lead_stock_col:
                    ls = str(row[lead_stock_col]).strip()
                    entry["lead_stock"] = ls if ls and ls not in {"-", "nan", "None"} else None
                if lead_pct_col:
                    entry["lead_pct"] = _parse_pct_float(row[lead_pct_col])

    by_code: dict[str, dict[str, Any]] = {}
    for entry in by_name.values():
        code = entry.get("code")
        if code:
            by_code[str(code)] = entry

    result: dict[str, Any] = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "by_name": by_name,
        "by_code": by_code,
    }
    resolved_dir.mkdir(parents=True, exist_ok=True)
    out_path = resolved_dir / "ths_fund_flow.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def process_one_item(
    item: dict[str, Any],
    start_date: str = DEFAULT_HISTORY_START,
    cache_dir: Path | str = "data/cache",
    hourly_bars: int = 320,
    timeout: int = 15,
    retries: int = 3,
    full_history: bool = False,
    intraday: bool = False,
    snapshot_slot: str | None = None,
    qt_quote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch, clean, validate, and cache 1d, 1w, and 1h data for an ETF, sector, or index item."""
    cache_id = str(item.get("id") or item["symbol"])
    board = str(item.get("board", "etf"))
    source = str(item.get("source", "tencent"))
    allow_empty_1h = bool(item.get("allow_empty_1h", False))
    is_etf = board in ("etf", "etf_extra")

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
        existing_1d: pd.DataFrame | None = None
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
                    existing_1d = None
                    full_history = True

        df_1d = pd.DataFrame(columns=CANONICAL_COLUMNS)
        df_1h = pd.DataFrame(columns=CANONICAL_COLUMNS)
        adj_series = pd.Series(dtype="float64")

        if source == "ths":
            ths_code = str(
                item.get("code")
                or item.get("ths_code")
                or str(cache_id).removeprefix("sec_ths")
            )
            seed_1d = _load_ths_seed_1d(cache_id)
            if not seed_1d.empty:
                if existing_1d is not None and not existing_1d.empty:
                    merged_seed = pd.concat(
                        [seed_1d[CANONICAL_COLUMNS], existing_1d[CANONICAL_COLUMNS]],
                        ignore_index=True,
                    )
                    merged_seed["timestamp"] = pd.to_datetime(merged_seed["timestamp"], errors="coerce")
                    existing_1d = (
                        merged_seed.dropna(subset=["timestamp"])
                        .sort_values("timestamp", kind="mergesort")
                        .drop_duplicates(subset=["timestamp"], keep="last")
                        .reset_index(drop=True)
                    )
                else:
                    existing_1d = seed_1d[CANONICAL_COLUMNS].copy()
            if intraday:
                df_1d_full = fetch_ths_industry_intraday(
                    ths_code,
                    cache_id,
                    existing_1d=existing_1d,
                    timeout=timeout,
                    retries=retries,
                )
            else:
                df_1d_full = fetch_ths_industry_daily(
                    ths_code,
                    cache_id,
                    existing_1d=existing_1d,
                    timeout=timeout,
                    retries=max(retries, 5),
                )
            df_1d = df_1d_full[CANONICAL_COLUMNS].copy()
            save_ohlcv(df_1d, cache_id, "1d", cache_dir=cache_dir)
            df_1M = resample_monthly(df_1d)
            if not df_1M.empty:
                save_ohlcv(df_1M, cache_id, "1M", cache_dir=cache_dir)
            df_1w = _resample_daily_to_weekly(df_1d, cache_id)
            save_ohlcv(df_1w, cache_id, "1w", cache_dir=cache_dir)
            df_1h = pd.DataFrame(columns=CANONICAL_COLUMNS)
        elif source == "yahoo":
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
                    qt_quote=qt_quote,
                    is_etf=is_etf,
                )

            try:
                df_1h = fetch_yahoo_hourly_incremental(
                    yahoo_sym, cache_id, cache_dir=cache_dir, range_str="3mo", timeout=timeout, retries=retries
                )
            except Exception as yh_exc:
                if not allow_empty_1h:
                    raise
                logger.warning("Yahoo 1h empty/failed for %s (%s): %s", cache_id, yahoo_sym, yh_exc)
                df_1h = pd.DataFrame(columns=CANONICAL_COLUMNS)

            if intraday and not df_1h.empty:
                cutoff_ts = resolve_intraday_1h_cutoff(snapshot_slot=snapshot_slot)
                df_1h = filter_closed_intraday_1h_bars(df_1h, cutoff_ts)

            if not df_1h.empty:
                save_ohlcv(df_1h, cache_id, "1h", cache_dir=cache_dir)
            elif not allow_empty_1h:
                raise ValueError(f"{cache_id} [1h]: empty OHLCV DataFrame")

            if intraday and not df_1h.empty:
                df_1d = upsert_intraday_daily_snapshot(df_1d, df_1h, cache_id)
            elif not df_1h.empty and not df_1d.empty:
                if df_1h["timestamp"].max().normalize() > df_1d["timestamp"].max().normalize():
                    logger.info(
                        "Post-close 1h fallback for %s: 1h date %s > 1d date %s",
                        cache_id,
                        df_1h["timestamp"].max().strftime("%Y-%m-%d"),
                        df_1d["timestamp"].max().strftime("%Y-%m-%d"),
                    )
                    df_1d = upsert_intraday_daily_snapshot(df_1d, df_1h, cache_id)

            save_ohlcv(df_1d, cache_id, "1d", cache_dir=cache_dir)
            df_1M = resample_monthly(df_1d)
            if not df_1M.empty:
                save_ohlcv(df_1M, cache_id, "1M", cache_dir=cache_dir)
            df_1w = _resample_daily_to_weekly(df_1d, cache_id)
            save_ohlcv(df_1w, cache_id, "1w", cache_dir=cache_dir)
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
                qt_quote=qt_quote,
                is_etf=is_etf,
            )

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

            if intraday and not df_1h.empty:
                cutoff_ts = resolve_intraday_1h_cutoff(snapshot_slot=snapshot_slot)
                df_1h = filter_closed_intraday_1h_bars(df_1h, cutoff_ts)

            if not df_1h.empty:
                save_ohlcv(df_1h, cache_id, "1h", cache_dir=cache_dir)
            elif not allow_empty_1h:
                raise ValueError(f"{cache_id} [1h]: empty OHLCV DataFrame")

            if intraday and not df_1h.empty:
                df_1d = upsert_intraday_daily_snapshot(df_1d, df_1h, cache_id)
            elif not df_1h.empty and not df_1d.empty:
                if df_1h["timestamp"].max().normalize() > df_1d["timestamp"].max().normalize():
                    logger.info(
                        "Post-close 1h fallback for %s: 1h date %s > 1d date %s",
                        cache_id,
                        df_1h["timestamp"].max().strftime("%Y-%m-%d"),
                        df_1d["timestamp"].max().strftime("%Y-%m-%d"),
                    )
                    df_1d = upsert_intraday_daily_snapshot(df_1d, df_1h, cache_id)

            save_ohlcv(df_1d, cache_id, "1d", cache_dir=cache_dir)
            df_1M = resample_monthly(df_1d)
            if not df_1M.empty:
                save_ohlcv(df_1M, cache_id, "1M", cache_dir=cache_dir)

            df_1w = _resample_daily_to_weekly(df_1d, cache_id)
            save_ohlcv(df_1w, cache_id, "1w", cache_dir=cache_dir)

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
    intraday: bool = False,
    snapshot_slot: str | None = None,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache a list of normalized board items."""
    settings = _load_settings()
    ds_cfg = settings.get("data_source", {})
    pag_cfg = ds_cfg.get("pagination", {})

    start_date = DEFAULT_HISTORY_START
    hourly_bars = int(pag_cfg.get("hourly_fetch_bars", 320))
    resolved_cache_dir = Path(cache_dir) if cache_dir is not None else (ROOT_DIR / ds_cfg.get("cache", {}).get("dir", "data/cache"))
    concurrency = int(max_workers) if max_workers is not None else int(ds_cfg.get("concurrency", 6))
    # 2026-12-25: 定案——同花顺行业（sector / source=ths）并发上限压到 min(concurrency, 2) + 礼貌间隔避免触发 403/502
    if any(str(item.get("board", "")) == "sector" or str(item.get("source", "")) == "ths" for item in items):
        concurrency = min(concurrency, 2)
    timeout = int(ds_cfg.get("timeout_seconds", 15))
    retries = int(ds_cfg.get("retry_count", 3))

    etf_query_symbols = [
        str(item.get("query_symbol") or item.get("tencent_symbol") or f"{item.get('exchange', '')}{item['symbol']}")
        for item in items
        if str(item.get("board", "etf")) in ("etf", "etf_extra") and str(item.get("source", "tencent")) == "tencent"
    ]
    qt_quotes = fetch_tencent_realtime_quotes(etf_query_symbols, timeout=min(timeout, 10)) if etf_query_symbols else {}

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
                intraday,
                snapshot_slot,
                qt_quotes.get(
                    str(
                        item.get("query_symbol")
                        or item.get("tencent_symbol")
                        or f"{item.get('exchange', '')}{item['symbol']}"
                    )
                ),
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
    intraday: bool = False,
    snapshot_slot: str | None = None,
) -> list[dict[str, Any]]:
    """Concurrently fetch, clean, and cache all items in a given board ('etf', 'sector', 'index')."""
    items = load_board_universe(board)
    if symbols:
        sym_set = set(symbols)
        items = [
            it for it in items
            if it.get("id") in sym_set or it.get("symbol") in sym_set or it.get("code") in sym_set
        ]
    results = _fetch_items_concurrently(
        items,
        full_history=full_history,
        intraday=intraday,
        snapshot_slot=snapshot_slot,
    )
    if board in {"etf", "sector"}:
        dates = [str(r["1d_end"]) for r in results if r.get("ok") and r.get("1d_end")]
        if dates:
            max_1d_end = max(dates)
            lagging = [
                f"{r['id']}({r['1d_end']})"
                for r in results
                if r.get("ok") and r.get("1d_end") and str(r["1d_end"]) < max_1d_end
            ]
            if lagging:
                logger.warning(
                    "Board '%s' has %d lagging symbol(s) behind max 1d_end=%s: %s",
                    board,
                    len(lagging),
                    max_1d_end,
                    ", ".join(lagging[:15]),
                )
    return results


def fetch_all_boards(
    boards: list[str] | None = None,
    full_history: bool = False,
    intraday: bool = False,
    snapshot_slot: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch all requested boards (defaults to etf, sector, index)."""
    selected = boards if boards is not None else get_board_names()
    return {
        b: fetch_board(
            b,
            full_history=full_history,
            intraday=intraday,
            snapshot_slot=snapshot_slot,
        )
        for b in selected
    }


def fetch_all(
    universe_path: Path | str = DEFAULT_UNIVERSE_PATH,
    symbols: list[str] | None = None,
    full_history: bool = False,
    intraday: bool = False,
    snapshot_slot: str | None = None,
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
    results = _fetch_items_concurrently(
        items,
        full_history=full_history,
        intraday=intraday,
        snapshot_slot=snapshot_slot,
    )
    if board in {"etf", "sector"}:
        dates = [str(r["1d_end"]) for r in results if r.get("ok") and r.get("1d_end")]
        if dates:
            max_1d_end = max(dates)
            lagging = [
                f"{r['id']}({r['1d_end']})"
                for r in results
                if r.get("ok") and r.get("1d_end") and str(r["1d_end"]) < max_1d_end
            ]
            if lagging:
                logger.warning(
                    "Board '%s' has %d lagging symbol(s) behind max 1d_end=%s: %s",
                    board,
                    len(lagging),
                    max_1d_end,
                    ", ".join(lagging[:15]),
                )
    return results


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
