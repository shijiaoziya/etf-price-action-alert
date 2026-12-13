"""Multi-board universe registry and loaders (ETF, Sector, Major Index)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]

BOARD_PATHS: dict[str, Path] = {
    "etf": ROOT_DIR / "config" / "etf_universe.json",
    "sector": ROOT_DIR / "config" / "sector_universe.json",
    "index": ROOT_DIR / "config" / "index_universe.json",
}

BOARD_LABELS: dict[str, str] = {
    "etf": "ETF",
    "sector": "行业板块",
    "index": "主要指数",
}


def get_board_names() -> list[str]:
    """Return supported board keys in canonical order."""
    return list(BOARD_PATHS.keys())


def load_board_universe(board: str, path: Path | str | None = None) -> list[dict[str, Any]]:
    """Load and normalize universe items for a given board ('etf', 'sector', or 'index')."""
    if board not in BOARD_PATHS:
        raise ValueError(f"Unknown board '{board}'. Expected one of {get_board_names()}")

    target_path = Path(path) if path is not None else BOARD_PATHS[board]
    with target_path.open("r", encoding="utf-8") as f:
        raw_items: list[dict[str, Any]] = json.load(f)

    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        rec = dict(item)
        if board == "etf":
            sym = str(rec["symbol"])
            exch = str(rec.get("exchange", ""))
            rec.setdefault("id", sym)
            rec.setdefault("code", sym)
            rec.setdefault("query_symbol", f"{exch}{sym}" if exch else sym)
            rec.setdefault("board", "etf")
            rec.setdefault("source", "tencent")
        else:
            item_id = str(rec.get("id") or rec["symbol"])
            rec["id"] = item_id
            rec.setdefault("symbol", item_id)
            rec.setdefault("board", board)
            rec.setdefault("source", "tencent")
        normalized.append(rec)
    return normalized


def load_all_boards(boards: list[str] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Load universes for all requested boards (defaults to all supported boards)."""
    selected = boards if boards is not None else get_board_names()
    return {b: load_board_universe(b) for b in selected}


_OVERSEAS_COMMODITY_CATEGORIES = frozenset({"跨境", "商品"})

_OVERSEAS_COMMODITY_KEYWORDS: tuple[str, ...] = (
    "跨境",
    "海外",
    "商品",
    "黄金",
    "金矿",
    "白银",
    "原油",
    "油气",
    "能源化工",
    "豆粕",
    "有色",
    "纳指",
    "纳斯达克",
    "标普",
    "道琼斯",
    "恒生",
    "港股",
    "香港",
    "H股",
    "日经",
    "日本",
    "德国",
    "法国",
    "印度",
    "中概",
    "东南亚",
    "沙特",
    "亚太",
    "欧美",
    "全球",
)

# Ordered from most specific to most general (e.g. 标普油气 -> 油气 before 标普; 恒生科技 before 恒生).
_BENCHMARK_KEYWORD_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("黄金", "金矿"), "idx_cmdGC"),
    (("白银",), "idx_cmdSI"),
    (("原油", "油气", "能源化工"), "idx_cmdCL"),
    (("豆粕",), "idx_cmdZM"),
    (("有色", "铜"), "idx_cmdHG"),
    (("纳指", "纳斯达克"), "idx_usNDX"),
    (("道琼斯",), "idx_usDJI"),
    (("费城半导体", "半导体", "芯片"), "idx_usSOX"),
    (("标普500", "标普"), "idx_usGSPC"),
    (("恒生科技",), "idx_hkHSTECH"),
    (("恒生", "港股", "香港", "国企", "H股"), "idx_hkHSI"),
    (("中概", "海外中国"), "idx_glKWEB"),
    (("日经", "日本"), "idx_glN225"),
    (("德国",), "idx_glGDAXI"),
    (("法国",), "idx_glFCHI"),
    (("印度",), "idx_glNSEI"),
)

_FALLBACK_BENCHMARK_ID = "idx_usGSPC"


@lru_cache(maxsize=1)
def _get_index_benchmark_map() -> dict[str, dict[str, str]]:
    """Return {id: {id, name, code}} lookup built from index_universe.json."""
    items = load_board_universe("index")
    return {
        str(item["id"]): {
            "id": str(item["id"]),
            "name": str(item["name"]),
            "code": str(item["code"]),
        }
        for item in items
    }


def is_overseas_or_commodity_etf(meta: dict[str, Any]) -> bool:
    """Return True if meta represents an overseas/cross-border or commodity ETF (excluding A-share ETFs)."""
    if str(meta.get("board") or "") not in ("etf", "etf_extra"):
        return False

    name = str(meta.get("name") or "")
    if "A股" in name:
        return False

    category = str(meta.get("category") or "")
    if category in _OVERSEAS_COMMODITY_CATEGORIES:
        return True

    return any(kw in name for kw in _OVERSEAS_COMMODITY_KEYWORDS)


def resolve_underlying_benchmark(meta: dict[str, Any]) -> dict[str, str] | None:
    """Resolve an overseas/commodity ETF to its native underlying benchmark {id, name, code}, else None."""
    if not is_overseas_or_commodity_etf(meta):
        return None

    name = str(meta.get("name") or "")
    benchmarks = _get_index_benchmark_map()

    for keywords, bench_id in _BENCHMARK_KEYWORD_RULES:
        if any(kw in name for kw in keywords):
            bench = benchmarks.get(bench_id)
            if bench is not None:
                return dict(bench)

    fallback = benchmarks.get(_FALLBACK_BENCHMARK_ID)
    return dict(fallback) if fallback is not None else None


__all__ = [
    "BOARD_LABELS",
    "BOARD_PATHS",
    "get_board_names",
    "is_overseas_or_commodity_etf",
    "load_all_boards",
    "load_board_universe",
    "resolve_underlying_benchmark",
]
