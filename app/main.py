"""FastAPI app: API + static UI on a single process."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.quotes import build_board

STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="行情看板", docs_url=None, redoc_url=None)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")


@app.get("/api/health")
@app.get("/health")
async def health() -> dict:
    return {"ok": True}


@app.get("/api/board")
async def api_board() -> dict:
    return await build_board()
