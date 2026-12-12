"""Multi-board universe registry and loaders (ETF, Sector, Major Index)."""

from __future__ import annotations

import json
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
