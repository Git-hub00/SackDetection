"""FastAPI application entrypoint.

SAC-7 ships the skeleton (liveness only) so `docker compose up` works from
day one (TDD §18 bring-up). The full TDD §6 surface lands with SAC-14.
"""

from __future__ import annotations

from fastapi import FastAPI

from app.core.logging import configure_logging
from app.core.settings import load_settings

log = configure_logging("api")

app = FastAPI(title="sackcount", docs_url=None, redoc_url=None)


@app.get("/api/health")
def health() -> dict[str, object]:
    settings = load_settings()
    return {
        "status": "ok",
        "service": "api",
        "config_loaded": True,
        "lan_only": settings.server.lan_only,
    }
