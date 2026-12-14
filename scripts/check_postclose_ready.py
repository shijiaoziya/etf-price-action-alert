"""Check whether latest_report.json is ready as a post-close snapshot."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_REPORT_PATH = ROOT_DIR / "web" / "data" / "latest_report.json"


def _load_report(url: str | None, path: Path) -> dict[str, Any]:
    if url:
        sess = requests.Session()
        sess.trust_env = False
        resp = sess.get(url, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("Remote latest_report.json is not a JSON object")
        return data

    if not path.exists():
        raise FileNotFoundError(f"Report file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("Local latest_report.json is not a JSON object")
    return data


def evaluate_postclose_ready(report: dict[str, Any], target_date: str | None = None) -> dict[str, Any]:
    """Evaluate post-close readiness from a parsed latest_report.json payload."""
    trading_date = report.get("trading_date")
    update_mode = report.get("update_mode")
    snapshot_slot = report.get("snapshot_slot")
    generated_at = report.get("generated_at")

    date_ok = (trading_date == target_date) if target_date else bool(trading_date)
    ready = bool(update_mode == "post_close" and date_ok)
    return {
        "ready": ready,
        "trading_date": trading_date,
        "update_mode": update_mode,
        "snapshot_slot": snapshot_slot,
        "generated_at": generated_at,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check if latest_report.json is a ready post-close snapshot.")
    parser.add_argument("--url", type=str, default=None, help="Optional remote URL to latest_report.json")
    parser.add_argument(
        "--path",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help="Local path to latest_report.json (default: web/data/latest_report.json)",
    )
    parser.add_argument("--date", type=str, default=None, help="Expected trading date (YYYY-MM-DD)")
    args = parser.parse_args(argv)

    try:
        report = _load_report(args.url, args.path)
        result = evaluate_postclose_ready(report, target_date=args.date)
    except Exception as exc:  # noqa: BLE001
        result = {
            "ready": False,
            "trading_date": None,
            "update_mode": None,
            "snapshot_slot": None,
            "generated_at": None,
            "error": str(exc),
        }

    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
