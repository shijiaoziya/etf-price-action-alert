"""AI Agent CLI radar for querying, filtering, and inspecting the 3-layer Price Action data."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = ROOT_DIR / "web" / "data"


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _load_resource(rel_path: str, data_dir: Path, base_url: str | None) -> str:
    """Load text from local web/data or remote --base-url."""
    if base_url:
        base = base_url.rstrip("/")
        # rel_path is relative to web/data/ (or web/ if prefixed)
        url = f"{base}/data/{rel_path.lstrip('/')}"
        req = urllib.request.Request(url, headers={"User-Agent": "agent-radar/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8")
    local_path = data_dir / rel_path
    if not local_path.exists():
        raise FileNotFoundError(f"Resource not found: {local_path}")
    return local_path.read_text(encoding="utf-8")


def _load_json(rel_path: str, data_dir: Path, base_url: str | None) -> Any:
    return json.loads(_load_resource(rel_path, data_dir, base_url))


def _compute_custom_score(item: dict[str, Any], score_tfs: list[str] | None) -> float:
    if not score_tfs:
        return float(item.get("total_score") or 0.0)
    scores = item.get("scores") or {}
    return round(sum(float(scores.get(tf) or 0.0) for tf in score_tfs), 2)


def _get_sort_value(
    item: dict[str, Any],
    sort_by: str,
    score_tfs: list[str] | None,
    flow_period: str,
) -> float:
    if sort_by == "score":
        return _compute_custom_score(item, score_tfs)
    if sort_by == "momentum":
        return float(item.get("momentum_score") if item.get("momentum_score") is not None else -1e9)
    if sort_by == "reversal":
        return float(item.get("reversal_score") if item.get("reversal_score") is not None else -1e9)
    if sort_by == "change_pct":
        return float(item.get("change_pct") if item.get("change_pct") is not None else -1e9)
    if sort_by == "fund_flow":
        ff = item.get("fund_flow") or {}
        val = ff.get(f"net_{flow_period}")
        return float(val) if val is not None else -1e9
    return 0.0


def _print_market_regime(regime: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(regime, ensure_ascii=False, indent=2))
        return
    summary = regime.get("summary") or {}
    print(
        f"Market Regime ({regime.get('trading_date')}) | "
        f"1d上升={summary.get('1d_uptrend', 0)} 震荡={summary.get('1d_range', 0)} 下降={summary.get('1d_downtrend', 0)}"
    )
    print("-" * 108)
    print(f"{'ID':<14} {'名称':<10} {'现价':>10} {'涨跌%':>8} {'总分':>6} {'1M/1w/1d':<22} {'位置':<16} {'S1/R1(ATR)':<14} {'主交互'}")
    for idx in regime.get("indices") or []:
        tfs = idx.get("tf_trends") or {}
        tf_s = f"{tfs.get('1M','-')}/{tfs.get('1w','-')}/{tfs.get('1d','-')}"
        s1 = idx.get("nearest_support_atr")
        r1 = idx.get("nearest_resistance_atr")
        sr_s = f"{s1 if s1 is not None else '-'}/{r1 if r1 is not None else '-'}"
        print(
            f"{idx['id']:<14} {idx['name']:<10} {idx['latest_close']:>10.2f} {idx['change_pct']:>+7.2f}% "
            f"{idx['total_score']:>6.2f} {tf_s:<22} {idx['position_state']:<16} {sr_s:<14} {idx['primary_interaction_label']}"
        )


def _filter_and_sort(
    items: list[dict[str, Any]],
    args: argparse.Namespace,
    score_tfs: list[str] | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in items:
        if args.board and it.get("board") != args.board:
            continue
        if args.category:
            cat_text = f"{it.get('category', '')} {it.get('sub_category', '')}"
            if args.category not in cat_text:
                continue
        if args.style and it.get("style") != args.style:
            continue
        if args.flow_signal and it.get("flow_signal") != args.flow_signal:
            continue
        if args.no_conflict and it.get("has_bull_bear_conflict"):
            continue
        if args.near_support_atr is not None:
            sups = it.get("nearest_supports") or []
            if not sups or float(sups[0].get("distance_atr", 999.0)) > args.near_support_atr:
                continue
        if args.min_rr is not None:
            rr = it.get("est_rr_to_res1")
            if rr is None or float(rr) < args.min_rr:
                continue
        if args.dedup and it.get("board") == "sector" and not it.get("dedup_keep", True):
            continue
        out.append(it)

    out.sort(
        key=lambda x: (
            _get_sort_value(x, args.sort, score_tfs, args.flow_period),
            -float(x.get("min_distance_pct") if x.get("min_distance_pct") is not None else 9999.0),
            str(x.get("id") or ""),
        ),
        reverse=not args.asc,
    )

    if args.dedup:
        seen_clusters: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for it in out:
            cl = it.get("corr_cluster")
            if it.get("board") == "etf" and cl:
                if cl in seen_clusters:
                    continue
                seen_clusters.add(cl)
            deduped.append(it)
        out = deduped

    return out[: args.limit]


def _print_table(items: list[dict[str, Any]], score_tfs: list[str] | None, flow_period: str) -> None:
    if not items:
        print("No matching symbols.")
        return
    print(
        f"{'#':>3} {'ID':<12} {'板':<6} {'风格':<9} {'名称':<14} {'现价':>8} {'涨跌%':>7} "
        f"{'分值':>6} {'动量':>5} {'反转':>5} {'位置':<15} {'R:R':>5} {'资金/集群':<14} {'主交互'}"
    )
    print("-" * 130)
    for idx, it in enumerate(items, start=1):
        sc_val = _compute_custom_score(it, score_tfs)
        ff = it.get("fund_flow") or {}
        flow_val = ff.get(f"net_{flow_period}")
        extra = (
            f"{flow_val:+.2f}亿"
            if flow_val is not None
            else (it.get("corr_cluster") or "-")
        )
        rr_s = f"{it['est_rr_to_res1']:.2f}" if it.get("est_rr_to_res1") is not None else "-"
        print(
            f"{idx:>3} {str(it['id']):<12} {str(it['board']):<6} {str(it.get('style','-')):<9} "
            f"{str(it['name'])[:12]:<14} {float(it['latest_close']):>8.3f} {float(it['change_pct']):>+6.2f}% "
            f"{sc_val:>6.2f} {float(it.get('momentum_score') or 0):>5.1f} {float(it.get('reversal_score') or 0):>5.1f} "
            f"{str(it.get('position_state','-')):<15} {rr_s:>5} {str(extra)[:14]:<14} {it.get('primary_interaction_label','')}"
        )


def main() -> int:
    _configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="AI Agent Price Action Radar CLI")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Local web/data directory")
    parser.add_argument("--base-url", type=str, default=None, help="Remote base URL, e.g. https://shijiaoziya.github.io/etf-price-action-alert")
    parser.add_argument("--market-regime", action="store_true", help="Show macro market regime snapshot")
    parser.add_argument("--board", choices=["etf", "sector", "index"], default=None, help="Filter by board")
    parser.add_argument("--sort", choices=["score", "momentum", "reversal", "change_pct", "fund_flow"], default="score")
    parser.add_argument("--score-tfs", type=str, default=None, help="Comma-separated timeframes for custom score sum, e.g. 1w,1d")
    parser.add_argument("--flow-period", choices=["1d", "3d", "5d", "10d", "20d"], default="1d")
    parser.add_argument("--asc", action="store_true", help="Sort ascending")
    parser.add_argument("--category", type=str, default=None, help="Filter by category/sub_category substring")
    parser.add_argument("--style", choices=["defensive", "neutral", "offensive"], default=None)
    parser.add_argument("--dedup", action="store_true", help="Deduplicate similar ETFs (corr_cluster) and sectors (dedup_keep)")
    parser.add_argument("--flow-signal", choices=["accumulation", "distribution"], default=None)
    parser.add_argument("--no-conflict", action="store_true", help="Exclude symbols with bull/bear conflict")
    parser.add_argument("--near-support-atr", type=float, default=None, help="Max ATR distance to nearest support")
    parser.add_argument("--min-rr", type=float, default=None, help="Min estimated R:R to R1")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--json", action="store_true", help="Output JSON")
    parser.add_argument("--chart", type=str, default=None, help="Print Layer 2 Markdown chart for symbol id")
    parser.add_argument("--raw", type=str, default=None, help="Print Layer 3 lossless JSON for symbol id")
    args = parser.parse_args()

    if args.chart:
        md = _load_resource(f"agent/charts/{args.chart}.md", args.data_dir, args.base_url)
        print(md)
        return 0

    if args.raw:
        raw_text = _load_resource(f"symbols/{args.raw}.json", args.data_dir, args.base_url)
        print(raw_text)
        return 0

    universe = _load_json("agent/universe_map.json", args.data_dir, args.base_url)

    if args.market_regime:
        _print_market_regime(universe.get("market_regime") or {}, as_json=args.json)
        return 0

    score_tfs = [t.strip() for t in args.score_tfs.split(",") if t.strip()] if args.score_tfs else None
    results = _filter_and_sort(universe.get("items") or [], args, score_tfs)

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        _print_table(results, score_tfs, args.flow_period)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
