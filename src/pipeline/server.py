"""Local FastAPI + Uvicorn server for A-Share ETF Price Action Radar."""

from __future__ import annotations

import argparse
import json
import logging
import threading
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from src.pipeline.run_daily import ROOT_DIR, run_pipeline
from src.price_action.scorer import load_settings

logger = logging.getLogger(__name__)

WEB_DIR = ROOT_DIR / "web"

_refresh_lock = threading.Lock()
_refresh_state: dict[str, Any] = {
    "running": False,
    "last_error": None,
}


def _read_report_meta(report_path: Path) -> dict[str, Any]:
    if not report_path.exists():
        return {
            "report_exists": False,
            "generated_at": None,
            "trading_date": None,
            "universe_count": 0,
        }
    try:
        with report_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "report_exists": True,
            "generated_at": data.get("generated_at"),
            "trading_date": data.get("trading_date"),
            "universe_count": int(data.get("universe_count", len(data.get("items", [])))),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to read report metadata from %s: %s", report_path, exc)
        return {
            "report_exists": False,
            "generated_at": None,
            "trading_date": None,
            "universe_count": 0,
        }


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = load_settings()
    report_rel = settings.get("output", {}).get("latest_report_path", "web/data/latest_report.json")
    report_path = ROOT_DIR / report_rel

    app = FastAPI(title="A-Share ETF Price Action Radar", version="1.0.0")

    @app.middleware("http")
    async def no_cache_data_middleware(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        path = request.url.path
        if path.startswith("/data/") or path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.get("/api/status")
    def get_status() -> JSONResponse:
        meta = _read_report_meta(report_path)
        return JSONResponse(
            content={
                "status": "ok",
                **meta,
                "refresh_running": _refresh_state["running"],
                "last_error": _refresh_state["last_error"],
            }
        )

    @app.post("/api/refresh")
    def post_refresh(skip_fetch: bool = False, ai: bool = False) -> JSONResponse:
        if not _refresh_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Refresh is already running")
        _refresh_state["running"] = True
        _refresh_state["last_error"] = None
        try:
            summary = run_pipeline(skip_fetch=skip_fetch, enable_ai=ai)
            meta = _read_report_meta(report_path)
            return JSONResponse(
                content={
                    "status": "ok",
                    **meta,
                    "elapsed_seconds": summary.get("elapsed_seconds"),
                    "fetch_stats": summary.get("fetch_stats"),
                    "refresh_running": False,
                    "last_error": None,
                }
            )
        except Exception as exc:  # noqa: BLE001
            _refresh_state["last_error"] = str(exc)
            logger.exception("Refresh failed: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        finally:
            _refresh_state["running"] = False
            _refresh_lock.release()

    WEB_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    return app


app = create_app()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = load_settings()
    srv_cfg = settings.get("server", {})
    default_host = str(srv_cfg.get("host", "127.0.0.1"))
    default_port = int(srv_cfg.get("port", 8765))

    parser = argparse.ArgumentParser(description="Start local ETF Price Action Radar web server")
    parser.add_argument("--host", default=default_host, help=f"Bind host (default {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"Bind port (default {default_port})")
    args = parser.parse_args()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
