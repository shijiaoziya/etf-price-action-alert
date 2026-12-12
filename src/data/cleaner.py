"""OHLCV standardization, anomaly cleaning, validation gate, and cache I/O."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

CANONICAL_COLUMNS = ["timestamp", "symbol", "open", "high", "low", "close", "volume"]
FLOAT_COLS = ["open", "high", "low", "close", "volume"]
Timeframe = Literal["1M", "1w", "1d", "1h"]


def detect_parquet_engine() -> str | None:
    """Return available parquet engine ('pyarrow' or 'fastparquet'), or None."""
    for eng in ("pyarrow", "fastparquet"):
        try:
            __import__(eng)
            return eng
        except ImportError:
            continue
    return None


PARQUET_ENGINE = detect_parquet_engine()


def get_cache_path(symbol: str, timeframe: str, cache_dir: Path | str = "data/cache") -> Path:
    """Return cache file path for a symbol and timeframe."""
    ext = ".parquet" if PARQUET_ENGINE else ".csv"
    return Path(cache_dir) / timeframe / f"{symbol}{ext}"


def clean_ohlcv(df: pd.DataFrame, symbol: str, timeframe: str = "1d") -> pd.DataFrame:
    """Clean raw OHLCV DataFrame into canonical ml4t schema.

    - Columns: ["timestamp", "symbol", "open", "high", "low", "close", "volume"]
    - Drops NaN/Inf, non-positive prices, and zero-volume suspension bars.
    - Deduplicates by timestamp (keep='last') and sorts ascending.
    - Repairs OHLC envelope invariants: high >= max(open, close), low <= min(open, close),
      and clamps extreme >50% single-bar wick glitches.
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    out = df.copy()
    out["symbol"] = str(symbol)
    out["timestamp"] = pd.to_datetime(out["timestamp"], errors="coerce")
    out = out.dropna(subset=["timestamp"])

    for col in FLOAT_COLS:
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")

    out = out.replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=FLOAT_COLS)

    # Filter out non-positive prices and zero-volume suspension bars
    valid_mask = (
        (out["open"] > 0.0)
        & (out["high"] > 0.0)
        & (out["low"] > 0.0)
        & (out["close"] > 0.0)
        & (out["volume"] > 0.0)
    )
    out = out.loc[valid_mask]
    if out.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    # Deduplicate and sort ascending
    out = out.sort_values("timestamp", kind="mergesort")
    out = out.drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)

    # Clamp extreme single-bar wick glitches (>50% away from body)
    body_max = np.maximum(out["open"].to_numpy(), out["close"].to_numpy())
    body_min = np.minimum(out["open"].to_numpy(), out["close"].to_numpy())
    high_arr = out["high"].to_numpy().copy()
    low_arr = out["low"].to_numpy().copy()

    glitch_high = high_arr > body_max * 1.5
    if glitch_high.any():
        logger.warning("%s [%s]: clamped %d extreme high glitches", symbol, timeframe, int(glitch_high.sum()))
        high_arr[glitch_high] = body_max[glitch_high] * 1.2

    glitch_low = low_arr < body_min * 0.5
    if glitch_low.any():
        logger.warning("%s [%s]: clamped %d extreme low glitches", symbol, timeframe, int(glitch_low.sum()))
        low_arr[glitch_low] = body_min[glitch_low] * 0.8

    # Enforce strict OHLC envelope invariants
    out["high"] = np.maximum(high_arr, body_max).astype("float64")
    out["low"] = np.minimum(low_arr, body_min).astype("float64")

    # Log abnormal inter-bar jumps (>35%) for auditability
    if len(out) > 1:
        ret = out["close"].pct_change().abs()
        jumps = ret > 0.35
        if jumps.any():
            jump_dates = out.loc[jumps, "timestamp"].dt.strftime("%Y-%m-%d").tolist()
            logger.warning("%s [%s]: detected %d large close jumps (>35%%) at %s", symbol, timeframe, int(jumps.sum()), jump_dates[:5])

    out = out[CANONICAL_COLUMNS].reset_index(drop=True)
    return out


def validate_ohlcv(df: pd.DataFrame, symbol: str, timeframe: str = "1d") -> None:
    """Validate canonical OHLCV invariants (ml4t-validate-data gate)."""
    if df is None or df.empty:
        raise ValueError(f"{symbol} [{timeframe}]: empty OHLCV DataFrame")

    if list(df.columns) != CANONICAL_COLUMNS:
        raise ValueError(f"{symbol} [{timeframe}]: invalid columns {list(df.columns)}")

    if not df["timestamp"].is_monotonic_increasing:
        raise ValueError(f"{symbol} [{timeframe}]: timestamp is not monotonically increasing")
    if df["timestamp"].duplicated().any():
        raise ValueError(f"{symbol} [{timeframe}]: duplicate timestamps found")

    for col in FLOAT_COLS:
        if df[col].dtype != np.float64:
            raise ValueError(f"{symbol} [{timeframe}]: column {col} is {df[col].dtype}, expected float64")
        if not np.isfinite(df[col]).all():
            raise ValueError(f"{symbol} [{timeframe}]: non-finite values in {col}")

    if not ((df["open"] > 0).all() and (df["high"] > 0).all() and (df["low"] > 0).all() and (df["close"] > 0).all()):
        raise ValueError(f"{symbol} [{timeframe}]: non-positive OHLC values")
    if not (df["volume"] >= 0).all():
        raise ValueError(f"{symbol} [{timeframe}]: negative volume values")

    if not ((df["high"] >= df["open"]).all() and (df["high"] >= df["close"]).all()):
        raise ValueError(f"{symbol} [{timeframe}]: high < max(open, close)")
    if not ((df["low"] <= df["open"]).all() and (df["low"] <= df["close"]).all()):
        raise ValueError(f"{symbol} [{timeframe}]: low > min(open, close)")


def save_ohlcv(df: pd.DataFrame, symbol: str, timeframe: str, cache_dir: Path | str = "data/cache") -> Path:
    """Validate and save OHLCV DataFrame to parquet (or csv fallback)."""
    validate_ohlcv(df, symbol, timeframe)
    path = get_cache_path(symbol, timeframe, cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if PARQUET_ENGINE:
        df.to_parquet(path, index=False, engine=PARQUET_ENGINE)
    else:
        df.to_csv(path, index=False)
    return path


def load_ohlcv(symbol: str, timeframe: str, cache_dir: Path | str = "data/cache") -> pd.DataFrame | None:
    """Load cached OHLCV DataFrame if present, else return None."""
    path = get_cache_path(symbol, timeframe, cache_dir)
    if not path.exists():
        # Check alternate extension just in case
        alt = path.with_suffix(".csv" if path.suffix == ".parquet" else ".parquet")
        if not alt.exists():
            return None
        path = alt

    if path.suffix == ".parquet":
        df = pd.read_parquet(path, engine=PARQUET_ENGINE or "auto")
    else:
        df = pd.read_csv(path)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df


def resample_monthly(df_1d: pd.DataFrame) -> pd.DataFrame:
    """Resample hfq daily bars to monthly bars ('ME'), using each month's last actual trading day."""
    if df_1d is None or df_1d.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    df = df_1d.sort_values("timestamp").copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["timestamp"])
    if df.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)

    symbol = str(df["symbol"].iloc[0])
    df["_ts"] = df["timestamp"]
    agg = (
        df.set_index("timestamp")
        .resample("ME")
        .agg(
            timestamp=("_ts", "max"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .dropna(subset=["timestamp", "open", "close"])
        .reset_index(drop=True)
    )
    if agg.empty:
        return pd.DataFrame(columns=CANONICAL_COLUMNS)
    agg["symbol"] = symbol
    out = clean_ohlcv(agg[CANONICAL_COLUMNS], symbol, timeframe="1M")
    if not out.empty:
        validate_ohlcv(out, symbol, timeframe="1M")
    return out
