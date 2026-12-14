#!/usr/bin/env python3
"""
无头 Playwright 批量 K 线截屏工具（供多模态 AI Agent 看图使用）。

示例：
    E:\\Python\\python.exe scripts/render_agent_chart.py --symbols 588000,159930 --tfs 1d,1w --out-dir tmp/charts
    E:\\Python\\python.exe scripts/render_agent_chart.py --symbols sec_ths881121 --tfs 1d --url https://example.github.io/pa-alert/
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import socketserver
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
UNIVERSE_MAP_PATH = WEB_DIR / "data" / "agent" / "universe_map.json"
LATEST_REPORT_PATH = WEB_DIR / "data" / "latest_report.json"

VALID_BOARDS = {"etf", "sector", "index"}
VALID_TFS = {"1M", "1w", "1d", "1h"}


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_static_server(directory: Path) -> tuple[_ThreadingHTTPServer, str]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = _ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/"


def load_board_lookup() -> Dict[str, str]:
    """从 universe_map.json（及 latest_report.json 兜底）构建 symbol -> board 映射。"""
    lookup: Dict[str, str] = {}

    if UNIVERSE_MAP_PATH.exists():
        try:
            data = json.loads(UNIVERSE_MAP_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                items_dict = data.get("symbols") if isinstance(data.get("symbols"), dict) else data
                if isinstance(items_dict, dict):
                    for sym, meta in items_dict.items():
                        if isinstance(meta, dict) and meta.get("board") in VALID_BOARDS:
                            lookup[str(sym)] = str(meta["board"])
                        elif isinstance(meta, str) and meta in VALID_BOARDS:
                            lookup[str(sym)] = meta
                elif isinstance(data.get("items"), list):
                    for row in data["items"]:
                        if isinstance(row, dict):
                            sid = str(row.get("id") or row.get("symbol") or row.get("code") or "").strip()
                            brd = str(row.get("board") or "").strip()
                            if sid and brd in VALID_BOARDS:
                                lookup[sid] = brd
            elif isinstance(data, list):
                for row in data:
                    if isinstance(row, dict):
                        sid = str(row.get("id") or row.get("symbol") or row.get("code") or "").strip()
                        brd = str(row.get("board") or "").strip()
                        if sid and brd in VALID_BOARDS:
                            lookup[sid] = brd
        except Exception:
            pass

    if not lookup and LATEST_REPORT_PATH.exists():
        try:
            report = json.loads(LATEST_REPORT_PATH.read_text(encoding="utf-8"))
            boards = report.get("boards") if isinstance(report.get("boards"), dict) else {}
            board_sources = (
                ("etf", boards.get("etf") or report.get("items") or []),
                ("sector", boards.get("sector") or report.get("sector_items") or []),
                ("index", boards.get("index") or report.get("index_items") or []),
            )
            for brd, rows in board_sources:
                for row in rows:
                    if isinstance(row, dict):
                        sid = str(row.get("id") or row.get("symbol") or row.get("code") or "").strip()
                        if sid:
                            lookup[sid] = brd
        except Exception:
            pass

    return lookup


def resolve_board(symbol: str, explicit_board: Optional[str], lookup: Dict[str, str]) -> str:
    if explicit_board:
        return explicit_board
    if symbol in lookup:
        return lookup[symbol]
    if symbol.startswith("sec_"):
        return "sector"
    if symbol.startswith("idx_"):
        return "index"
    return "etf"


def parse_csv_arg(raw: str) -> List[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def build_target_url(base_url: str, board: str, symbol: str, tf: str, higher_tf: int, clean: int) -> str:
    sep = "&" if "?" in base_url else "?"
    query = urlencode(
        {
            "board": board,
            "symbol": symbol,
            "tf": tf,
            "higher_tf": str(higher_tf),
            "clean": str(clean),
        }
    )
    return f"{base_url}{sep}{query}"


def render_charts(
    symbols: List[str],
    tfs: List[str],
    out_dir: Path,
    explicit_board: Optional[str] = None,
    base_url: Optional[str] = None,
    higher_tf: int = 1,
    clean: int = 1,
    width: int = 1280,
    height: int = 720,
    timeout_ms: int = 15000,
) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    lookup = load_board_lookup()

    server: Optional[_ThreadingHTTPServer] = None
    if base_url:
        resolved_base = base_url if base_url.endswith("/") or "?" in base_url else base_url + "/"
    else:
        if not WEB_DIR.exists():
            raise FileNotFoundError(f"Web directory not found: {WEB_DIR}")
        server, resolved_base = start_static_server(WEB_DIR)

    saved_files: List[Path] = []
    t0 = time.perf_counter()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=1,
            )
            page = context.new_page()

            for sym in symbols:
                board = resolve_board(sym, explicit_board, lookup)
                for tf in tfs:
                    target_url = build_target_url(resolved_base, board, sym, tf, higher_tf, clean)
                    page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)

                    page.wait_for_function(
                        """() => {
                            const loading = document.getElementById('chartLoading');
                            const code = document.getElementById('hdrCode');
                            const container = document.getElementById('chartContainer');
                            if (!loading || !loading.classList.contains('hidden')) return false;
                            if (!code || !code.textContent || code.textContent.trim() === '------') return false;
                            if (!container) return false;
                            const canvases = container.querySelectorAll('canvas');
                            return Array.from(canvases).some((c) => c.width > 200 && c.height > 200);
                        }""",
                        timeout=timeout_ms,
                    )

                    # 等待两帧确保 K 线与价格行为图元完成绘制
                    page.evaluate(
                        "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                    )

                    out_path = out_dir / f"{sym}_{tf}.png"
                    page.screenshot(path=str(out_path), type="png")
                    saved_files.append(out_path)

            context.close()
            browser.close()
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()

    elapsed = time.perf_counter() - t0
    print(f"Rendered {len(saved_files)} chart(s) in {elapsed:.2f}s -> {out_dir}")
    return saved_files


def main() -> int:
    parser = argparse.ArgumentParser(
        description="基于无头 Playwright 的 A股ETF关键位雷达批量 K 线截屏工具",
    )
    parser.add_argument(
        "--symbols",
        required=True,
        help="逗号分隔标的代码/ID，如 588000,159930,sec_ths881121",
    )
    parser.add_argument(
        "--tfs",
        default="1d",
        help="逗号分隔周期（1M,1w,1d,1h），默认 1d",
    )
    parser.add_argument(
        "--board",
        choices=sorted(VALID_BOARDS),
        default=None,
        help="强制指定所属板块（默认自动查 universe_map.json / latest_report.json 解析）",
    )
    parser.add_argument(
        "--out-dir",
        default=str(ROOT_DIR / "tmp" / "agent_charts"),
        help="截图输出目录，保存为 <symbol>_<tf>.png",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="可选：指向线上或外部静态站点 URL（不传则自动在本地随机端口启动 web/ 静态服务）",
    )
    parser.add_argument(
        "--higher-tf",
        type=int,
        choices=(0, 1),
        default=1,
        help="是否叠加显示大周期结构（1 开启 / 0 关闭，默认 1）",
    )
    parser.add_argument(
        "--clean",
        type=int,
        choices=(0, 1),
        default=1,
        help="是否启用纯净截屏模式（1 开启 / 0 关闭，默认 1）",
    )
    parser.add_argument("--width", type=int, default=1280, help="视口宽度（默认 1280）")
    parser.add_argument("--height", type=int, default=720, help="视口高度（默认 720）")
    parser.add_argument("--timeout", type=int, default=15000, help="单图渲染超时毫秒数（默认 15000）")

    args = parser.parse_args()
    symbols = parse_csv_arg(args.symbols)
    tfs = parse_csv_arg(args.tfs)

    if not symbols:
        print("Error: --symbols cannot be empty", file=sys.stderr)
        return 2
    invalid_tfs = [tf for tf in tfs if tf not in VALID_TFS]
    if invalid_tfs:
        print(f"Error: invalid timeframe(s): {invalid_tfs}. Allowed: {sorted(VALID_TFS)}", file=sys.stderr)
        return 2

    render_charts(
        symbols=symbols,
        tfs=tfs,
        out_dir=Path(args.out_dir),
        explicit_board=args.board,
        base_url=args.url,
        higher_tf=args.higher_tf,
        clean=args.clean,
        width=args.width,
        height=args.height,
        timeout_ms=args.timeout,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
