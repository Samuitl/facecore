"""FastAPI-Anwendung: JSON-API für Connectoren und HTMX-Dashboard."""
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .routes_api import router as api_router
from .routes_ui import router as ui_router

app = FastAPI(title="facecore", version="0.1.0")
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(api_router)
app.include_router(ui_router)


@app.get("/health")
def health():
    return {"ok": True}
