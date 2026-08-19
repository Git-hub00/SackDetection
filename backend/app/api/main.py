"""FastAPI application — REST, WebSocket and MJPEG in one service (TDD §4).

No authentication, by BRD constraint C6: the API binds to the LAN interface and the
deployment instructions require an isolated VLAN with an operator-subnet allow-list
(TDD §16). That is a *recorded accepted risk* (threat model R-06), not an oversight,
and it is why nothing here takes a filesystem path from a request and why the CORS
allow-list is explicit rather than ``*``.
"""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routers import dashboard, live, sessions, site, system, uploads
from app.core.logging import configure_logging
from app.core.settings import SettingsError, load_settings

log = structlog.get_logger("api")

DESCRIPTION = """
AI-based sack detection, counting and video analysis.

Counts come from `count_events`, which is the source of truth; every number this API
returns is derived from durable rows rather than from in-memory state, so a restart
cannot change a total. Where a count cannot be trusted the payload says so —
`bring_up_model` on health and session detail, `notes` on a session, and the alert
list — because a number without its caveats is the failure this product exists to
avoid.
"""


def create_app() -> FastAPI:
    configure_logging("api")
    app = FastAPI(
        title="Sack Detection & Counting",
        description=DESCRIPTION,
        version="1.0.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    # Explicit origins, not "*": the SPA is served from the same host by nginx, and
    # a wildcard on an unauthenticated LAN API invites a browser on the operator
    # subnet to drive it from any page the user happens to open.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost",
            "http://localhost:5173",
            "http://127.0.0.1",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type"],
    )

    app.include_router(sessions.start_router)  # /start before /{session_id}
    # Before `sessions.router` for the same reason: its paths are literal suffixes
    # (/archive, /archive.zip) and `sessions.router` owns /{session_id}/... patterns.
    app.include_router(sessions.archive_router)
    app.include_router(sessions.router)
    # SAC-66. `POST /api/areas/{id}/loads` — under /api/areas but implemented in
    # `sessions.py`, because it is the same state transition as /api/sessions/start and
    # shares its one function. Registered before `system.router`, which owns the area's
    # other routes; the paths do not overlap, so the order is for readers rather than for
    # the matcher.
    app.include_router(sessions.area_loads_router)
    app.include_router(site.router)
    app.include_router(dashboard.router)
    app.include_router(system.router)
    app.include_router(system.alerts_router)
    app.include_router(system.media_router)
    app.include_router(uploads.router)
    # Contract §5 gives the live picture as `/api/live/stream/{id}.mjpeg`, and the router was
    # mounted with no prefix — so the frontend's picture 404'd while `/stream/...` answered.
    # The contract's path is the canonical one, so the backend moves.
    #
    # Mounted TWICE, and the second line is not redundant: the unprefixed paths keep working
    # for the WebSocket the SPA already opens at `/ws`, for the `location /stream/` block
    # nginx still proxies, and for anybody with a bookmarked MJPEG URL. Two paths to one
    # read-only relay is not the SAC-62 hazard — nothing here transitions state, and the
    # alternative is breaking a live view to move a URL.
    app.include_router(live.router, prefix="/api/live")
    app.include_router(live.router)

    @app.exception_handler(SettingsError)
    async def _settings_error(request: Request, exc: SettingsError) -> JSONResponse:
        # A broken config is a 503, not a 500: the service is correctly refusing to
        # serve numbers it cannot stand behind.
        log.error("settings_error", detail=str(exc))
        return JSONResponse(status_code=503, content={"error": str(exc)})

    @app.on_event("startup")
    def _startup() -> None:
        settings = load_settings()  # fail loudly here rather than per request
        # Name the model we are actually running. Without this the registry stays
        # empty on every install, the dashboard reports "Active model: none", and
        # the workers count anyway using the shipped weights — the UI contradicting
        # the running system. Never overrides an operator's own activation.
        from app.api import deps
        from app.services.model_bootstrap import ensure_registered

        # Through `deps`, not straight to `load_settings`/`make_session_factory`:
        # those are the seams the app is wired on, and reaching around them means
        # startup writes to a different database than the one the requests use.
        live = deps.get_settings()
        if live.model.autoregister:
            ensure_registered(deps._session_factory(), live.model.active)  # noqa: SLF001
        log.info(
            "api_started",
            bind=settings.server.bind,
            port=settings.server.port,
            lan_only=settings.server.lan_only,
        )

    return app


app = create_app()
