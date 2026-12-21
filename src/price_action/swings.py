"""Core indicators (ATR, Volume MA) and multi-scale swing / ZigZag pivot detection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd


# 2026-12-12: monthly (1M) is display-only; fewer than 8 monthly bars -> no swing structure at all.
MIN_BARS_1M = 8


@dataclass(frozen=True)
class SwingPoint:
    """Represents a detected swing high or swing low."""

    index: int
    time: str | int
    ts: int
    price: float
    kind: Literal["high", "low"]
    prominence_atr: float = 0.0
    confirmed: bool = True

    def to_dict(self) -> dict:
        return {
            "index": int(self.index),
            "time": self.time,
            "ts": int(self.ts),
            "price": round(float(self.price), 4),
            "kind": self.kind,
            "type": self.kind,
            "prominence_atr": round(float(self.prominence_atr), 3),
            "confirmed": bool(self.confirmed),
        }


def to_unix_ts(ts: object) -> int:
    """Convert a timestamp to integer Unix seconds aligned with Asia/Shanghai."""
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("Asia/Shanghai")
    else:
        t = t.tz_convert("Asia/Shanghai")
    return int(t.timestamp())


def format_bar_time(ts: object, timeframe: str) -> str | int:
    """Format bar timestamp for frontend consumption.

    - ``1M`` / ``1w`` / ``1d`` -> ``"YYYY-MM-DD"`` string (1M = last actual trading day of the month)
    - ``1h`` -> integer Unix seconds aligned with Asia/Shanghai (UTC+8)
    """
    if timeframe == "1h":
        return to_unix_ts(ts)
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def dataframe_to_bars(df: pd.DataFrame, timeframe: str) -> list[dict]:
    """Convert canonical OHLCV DataFrame into lightweight-charts bar dicts."""
    if df.empty:
        return []
    bars: list[dict] = []
    for row in df.itertuples(index=False):
        bars.append(
            {
                "time": format_bar_time(row.timestamp, timeframe),
                "open": round(float(row.open), 4),
                "high": round(float(row.high), 4),
                "low": round(float(row.low), 4),
                "close": round(float(row.close), 4),
                "volume": round(float(row.volume), 2),
            }
        )
    return bars


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Compute Wilder's ATR(period) using exponential moving average (alpha=1/period)."""
    if df.empty:
        return pd.Series(dtype="float64")
    high = df["high"].astype("float64")
    low = df["low"].astype("float64")
    prev_close = df["close"].astype("float64").shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = tr.ewm(alpha=1.0 / max(1, period), min_periods=1, adjust=False).mean()
    # Guard against zero-ATR edge cases on flat synthetic bars
    floor = (df["close"].astype("float64") * 0.002).clip(lower=1e-6)
    return atr.where(atr > 1e-8, floor)


def compute_volume_ma(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Compute simple moving average of volume over ``period`` bars."""
    if df.empty:
        return pd.Series(dtype="float64")
    return df["volume"].astype("float64").rolling(window=max(1, period), min_periods=1).mean()


def find_minor_swings(
    df: pd.DataFrame,
    timeframe: str,
    order: int = 3,
    atr: pd.Series | None = None,
) -> tuple[list[SwingPoint], list[SwingPoint]]:
    """Detect minor swing highs and swing lows with window ``[i-order, i+order]``."""
    n = len(df)
    if n < 2 * order + 1 or (timeframe == "1M" and n < MIN_BARS_1M):
        return [], []

    if atr is None:
        atr = compute_atr(df)

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    swing_highs: list[SwingPoint] = []
    swing_lows: list[SwingPoint] = []

    for i in range(order, n - order):
        win_h = highs[i - order : i + order + 1]
        win_l = lows[i - order : i + order + 1]
        local_atr = max(float(atr_arr[i]), 1e-6)

        if highs[i] >= np.max(win_h) and highs[i] > np.min(win_h):
            # Avoid duplicate flat-top consecutive swings within `order` bars
            if not swing_highs or (i - swing_highs[-1].index) > order or highs[i] > swing_highs[-1].price:
                if swing_highs and (i - swing_highs[-1].index) <= order:
                    swing_highs.pop()
                prom = (highs[i] - float(np.min(win_l))) / local_atr
                swing_highs.append(
                    SwingPoint(
                        index=i,
                        time=times[i],
                        ts=ts_arr[i],
                        price=float(highs[i]),
                        kind="high",
                        prominence_atr=prom,
                    )
                )

        if lows[i] <= np.min(win_l) and lows[i] < np.max(win_l):
            if not swing_lows or (i - swing_lows[-1].index) > order or lows[i] < swing_lows[-1].price:
                if swing_lows and (i - swing_lows[-1].index) <= order:
                    swing_lows.pop()
                prom = (float(np.max(win_h)) - lows[i]) / local_atr
                swing_lows.append(
                    SwingPoint(
                        index=i,
                        time=times[i],
                        ts=ts_arr[i],
                        price=float(lows[i]),
                        kind="low",
                        prominence_atr=prom,
                    )
                )

    return swing_highs, swing_lows


def find_zigzag_pivots(
    df: pd.DataFrame,
    timeframe: str,
    atr: pd.Series | None = None,
    atr_mult: float = 1.6,
    min_bars: int = 3,
) -> list[SwingPoint]:
    """Detect strictly alternating major ZigZag pivots using ATR-adaptive reversal threshold.

    2026-12-21: 禁止把未确认右端/最新K线作为已确认 ZigZag 拐点。主循环反转确认的拐点
    confirmed=True；末尾未反转确认的右端极值若落在 n-1 则绝不输出，否则标记 confirmed=False。
    """
    n = len(df)
    if n < 5 or (timeframe == "1M" and n < MIN_BARS_1M):
        return []

    if atr is None:
        atr = compute_atr(df)

    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    atr_arr = atr.to_numpy(dtype=np.float64)
    times = [format_bar_time(ts, timeframe) for ts in df["timestamp"]]
    ts_arr = [to_unix_ts(ts) for ts in df["timestamp"]]
    pivots: list[SwingPoint] = []
    direction = 0  # 1 = searching for high, -1 = searching for low
    candidate_idx = 0
    candidate_price = highs[0]

    high_idx = 0
    low_idx = 0
    for i in range(1, n):
        if highs[i] > highs[high_idx]:
            high_idx = i
        if lows[i] < lows[low_idx]:
            low_idx = i
        rev = max(atr_mult * float(atr_arr[i]), 1e-6)
        if highs[high_idx] - lows[low_idx] >= rev:
            if high_idx > low_idx:
                pivots.append(
                    SwingPoint(
                        index=low_idx,
                        time=times[low_idx],
                        ts=ts_arr[low_idx],
                        price=float(lows[low_idx]),
                        kind="low",
                        prominence_atr=(highs[high_idx] - lows[low_idx]) / max(float(atr_arr[low_idx]), 1e-6),
                    )
                )
                direction = 1
                candidate_idx = high_idx
                candidate_price = float(highs[high_idx])
            else:
                pivots.append(
                    SwingPoint(
                        index=high_idx,
                        time=times[high_idx],
                        ts=ts_arr[high_idx],
                        price=float(highs[high_idx]),
                        kind="high",
                        prominence_atr=(highs[high_idx] - lows[low_idx]) / max(float(atr_arr[high_idx]), 1e-6),
                    )
                )
                direction = -1
                candidate_idx = low_idx
                candidate_price = float(lows[low_idx])
            break

    if direction == 0:
        return []

    start_scan = candidate_idx + 1
    for i in range(start_scan, n):
        rev = max(atr_mult * float(atr_arr[i]), 1e-6)
        if direction == 1:
            if highs[i] >= candidate_price:
                candidate_price = float(highs[i])
                candidate_idx = i
            elif (candidate_price - lows[i]) >= rev and (i - candidate_idx) >= min_bars:
                confirmed_idx = candidate_idx
                confirmed_price = float(highs[confirmed_idx])
                prev_price = pivots[-1].price
                prom = abs(confirmed_price - prev_price) / max(float(atr_arr[confirmed_idx]), 1e-6)
                pivots.append(
                    SwingPoint(
                        index=confirmed_idx,
                        time=times[confirmed_idx],
                        ts=ts_arr[confirmed_idx],
                        price=confirmed_price,
                        kind="high",
                        prominence_atr=prom,
                    )
                )
                direction = -1
                sub_start = confirmed_idx + 1
                rel_min = int(np.argmin(lows[sub_start : i + 1]))
                candidate_idx = sub_start + rel_min
                candidate_price = float(lows[candidate_idx])
        else:
            if lows[i] <= candidate_price:
                candidate_price = float(lows[i])
                candidate_idx = i
            elif (highs[i] - candidate_price) >= rev and (i - candidate_idx) >= min_bars:
                confirmed_idx = candidate_idx
                confirmed_price = float(lows[confirmed_idx])
                prev_price = pivots[-1].price
                prom = abs(prev_price - confirmed_price) / max(float(atr_arr[confirmed_idx]), 1e-6)
                pivots.append(
                    SwingPoint(
                        index=confirmed_idx,
                        time=times[confirmed_idx],
                        ts=ts_arr[confirmed_idx],
                        price=confirmed_price,
                        kind="low",
                        prominence_atr=prom,
                    )
                )
                direction = 1
                sub_start = confirmed_idx + 1
                rel_max = int(np.argmax(highs[sub_start : i + 1]))
                candidate_idx = sub_start + rel_max
                candidate_price = float(highs[candidate_idx])

    # 2026-12-21: Trailing unreversed extreme must never land on the latest bar (n - 1),
    # and even when strictly earlier (< n - 1), it must be marked confirmed=False.
    if pivots:
        last_p = pivots[-1]
        if candidate_idx < n - 1 and (candidate_idx - last_p.index) >= min_bars:
            final_price = float(highs[candidate_idx]) if direction == 1 else float(lows[candidate_idx])
            move = abs(final_price - last_p.price)
            if move >= 0.8 * atr_mult * max(float(atr_arr[candidate_idx]), 1e-6):
                pivots.append(
                    SwingPoint(
                        index=candidate_idx,
                        time=times[candidate_idx],
                        ts=ts_arr[candidate_idx],
                        price=final_price,
                        kind="high" if direction == 1 else "low",
                        prominence_atr=move / max(float(atr_arr[candidate_idx]), 1e-6),
                        confirmed=False,
                    )
                )

    return pivots


def extract_recent_k_swings(swings: list[SwingPoint], k: int = 5) -> list[SwingPoint]:
    """Return the most recent ``k`` swing points in chronological order."""
    if k <= 0 or not swings:
        return []
    return swings[-k:]
