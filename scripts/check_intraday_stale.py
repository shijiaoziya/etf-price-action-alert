"""Fast stdlib-only staleness check for intraday 1h snapshot updates."""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TZ_SHANGHAI = ZoneInfo("Asia/Shanghai")
DEFAULT_REPORT_URL = "https://shijiaoziya.github.io/etf-price-action-alert/data/latest_report.json"
MKLINE_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline"
VALID_SLOTS = ("10:30", "11:30", "14:00", "15:00")
DEFAULT_PROBE_SYMBOLS = ("sh588000", "sh510300", "sh510050")


def parse_latest_closed_1h_bar(m60_rows: list[list[Any]], now_cst: datetime) -> str | None:
    """Parse Tencent m60 rows and return max closed bar time <= now_cst as 'YYYY-MM-DD HH:MM'."""
    ref_cst = now_cst.replace(tzinfo=TZ_SHANGHAI) if now_cst.tzinfo is None else now_cst.astimezone(TZ_SHANGHAI)
    latest_dt: datetime | None = None
    for row in m60_rows:
        if not isinstance(row, (list, tuple)) or not row:
            continue
        raw_ts = str(row[0]).strip()
        if len(raw_ts) != 12 or not raw_ts.isdigit():
            continue
        try:
            bar_dt = datetime.strptime(raw_ts, "%Y%m%d%H%M").replace(tzinfo=TZ_SHANGHAI)
        except ValueError:
            continue
        if bar_dt <= ref_cst and (latest_dt is None or bar_dt > latest_dt):
            latest_dt = bar_dt
    if latest_dt is None:
        return None
    return latest_dt.strftime("%Y-%m-%d %H:%M")


def infer_slot_from_bar_time(bar_time: str | None) -> str:
    """Extract HH:MM snapshot slot from 'YYYY-MM-DD HH:MM', falling back to '15:00'."""
    if not bar_time or not isinstance(bar_time, str):
        return "15:00"
    text = bar_time.strip()
    hhmm: str | None = None
    try:
        hhmm = datetime.strptime(text, "%Y-%m-%d %H:%M").strftime("%H:%M")
    except ValueError:
        if len(text) == 5 and text[2] == ":":
            hhmm = text
    if hhmm in VALID_SLOTS:
        return hhmm
    return "15:00"


def _infer_published_1h_bar_time(published_report: dict[str, Any] | None) -> str | None:
    """Extract latest_1h_bar_time from published report, or infer from trading_date + slot."""
    if not isinstance(published_report, dict):
        return None
    explicit = published_report.get("latest_1h_bar_time")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    trading_date = published_report.get("trading_date")
    if not isinstance(trading_date, str) or not trading_date.strip():
        return None
    trading_date = trading_date.strip()
    update_mode = published_report.get("update_mode")
    snapshot_slot = published_report.get("snapshot_slot")
    if update_mode == "intraday" and isinstance(snapshot_slot, str) and snapshot_slot.strip() in VALID_SLOTS:
        return f"{trading_date} {snapshot_slot.strip()}"
    return f"{trading_date} 15:00"


def evaluate_staleness(
    market_bar_time: str | None,
    published_report: dict[str, Any] | None,
    now_cst: datetime | None = None,
) -> dict[str, Any]:
    """Decide whether an intraday rebuild is needed by comparing market 1h bar vs published report."""
    published_1h = _infer_published_1h_bar_time(published_report)
    if market_bar_time is None:
        return {
            "should_run": False,
            "reason": "no_market_bar",
            "snapshot_slot": None,
            "market_latest_1h": None,
            "published_latest_1h": published_1h,
        }

    slot = infer_slot_from_bar_time(market_bar_time)
    if published_report is None and now_cst is not None:
        ref_cst = now_cst.replace(tzinfo=TZ_SHANGHAI) if now_cst.tzinfo is None else now_cst.astimezone(TZ_SHANGHAI)
        if market_bar_time[:10] < ref_cst.strftime("%Y-%m-%d"):
            return {
                "should_run": False,
                "reason": "remote_unavailable_no_today_bar",
                "snapshot_slot": slot,
                "market_latest_1h": market_bar_time,
                "published_latest_1h": None,
            }

    if published_1h is None or market_bar_time > published_1h:
        return {
            "should_run": True,
            "reason": "stale",
            "snapshot_slot": slot,
            "market_latest_1h": market_bar_time,
            "published_latest_1h": published_1h,
        }

    return {
        "should_run": False,
        "reason": "up_to_date",
        "snapshot_slot": slot,
        "market_latest_1h": market_bar_time,
        "published_latest_1h": published_1h,
    }


def _fetch_json(url: str, timeout: float = 5.0, no_cache: bool = False) -> Any:
    headers = {"User-Agent": "Mozilla/5.0"}
    if no_cache:
        headers["Cache-Control"] = "no-cache"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def fetch_tencent_m60(query_symbol: str = "sh510300", count: int = 12, timeout: float = 5.0) -> list[list[Any]]:
    """Fetch recent m60 bars from Tencent Finance using stdlib urllib."""
    url = f"{MKLINE_URL}?param={query_symbol},m60,,{count}"
    payload = _fetch_json(url, timeout=timeout)
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    sym_data = data.get(query_symbol)
    if not isinstance(sym_data, dict):
        return []
    rows = sym_data.get("m60")
    return rows if isinstance(rows, list) else []


def load_published_report(
    report_url: str | None = DEFAULT_REPORT_URL,
    local_report: Path | None = None,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """Load published latest_report.json from remote URL, falling back to local file if needed."""
    if report_url:
        try:
            sep = "&" if "?" in report_url else "?"
            busted_url = f"{report_url}{sep}t={int(time.time())}"
            data = _fetch_json(busted_url, timeout=timeout, no_cache=True)
            if isinstance(data, dict):
                return data
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            pass

    if local_report and local_report.exists():
        try:
            data = json.loads(local_report.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            pass

    return None


def check_intraday_stale(
    report_url: str | None = DEFAULT_REPORT_URL,
    local_report: Path | None = None,
    query_symbol: str = "sh510300",
    now_cst: datetime | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Fetch latest market 1h bar and published report, then evaluate staleness."""
    ref_now = now_cst or datetime.now(TZ_SHANGHAI)
    probe_symbols = (query_symbol,) if query_symbol not in DEFAULT_PROBE_SYMBOLS else DEFAULT_PROBE_SYMBOLS

    market_bar_time: str | None = None
    for sym in probe_symbols:
        try:
            rows = fetch_tencent_m60(query_symbol=sym, count=12, timeout=timeout)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            continue
        candidate = parse_latest_closed_1h_bar(rows, ref_now)
        if candidate is not None and (market_bar_time is None or candidate > market_bar_time):
            market_bar_time = candidate

    published_report = load_published_report(report_url=report_url, local_report=local_report, timeout=timeout)
    return evaluate_staleness(market_bar_time, published_report, now_cst=ref_now)


def write_github_output(github_output: Path, result: dict[str, Any]) -> None:
    """Append check outputs in GitHub Actions GITHUB_OUTPUT format."""
    lines = [
        f"should_run={'true' if result.get('should_run') else 'false'}",
        f"snapshot_slot={result.get('snapshot_slot') or ''}",
        f"market_latest_1h={result.get('market_latest_1h') or ''}",
        f"reason={result.get('reason') or ''}",
    ]
    github_output.parent.mkdir(parents=True, exist_ok=True)
    with github_output.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check if published intraday 1h snapshot is stale.")
    parser.add_argument("--report-url", type=str, default=DEFAULT_REPORT_URL, help="Remote latest_report.json URL")
    parser.add_argument("--local-report", type=Path, default=None, help="Fallback local latest_report.json path")
    parser.add_argument("--symbol", type=str, default="sh510300", help="Tencent probe symbol (default: sh510300)")
    parser.add_argument("--github-output", type=Path, default=None, help="Optional GITHUB_OUTPUT file path")
    parser.add_argument("--timeout", type=float, default=5.0, help="HTTP timeout in seconds")
    args = parser.parse_args(argv)

    result = check_intraday_stale(
        report_url=args.report_url or None,
        local_report=args.local_report,
        query_symbol=args.symbol,
        timeout=args.timeout,
    )
    if args.github_output:
        write_github_output(args.github_output, result)

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
