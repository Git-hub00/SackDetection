"""Catch-up worker — FS-1102/FS-1103.

Runs start-up recovery once, then works the pending-gap queue. Each gap ends in
exactly one of two states: RECOVERED with its events committed, or UNVERIFIED with
the red mark on the session. There is deliberately no third outcome — a gap left
PENDING forever would be a window nobody watched and nobody was told about.

`NvrFootage` is the seam for a site's recorder. TDD §11 leaves the protocol to
deployment (most mills have an HTTP export endpoint or an SMB share), so the
default implementation reports "no footage" rather than pretending: an unconfigured
NVR must produce an honest UNVERIFIED gap, not a silent resume.
"""

from __future__ import annotations

import time
from datetime import datetime

import structlog

from app.core.db import make_engine, make_session_factory
from app.core.logging import configure_logging
from app.core.redisbus import make_redis
from app.core.settings import Settings, load_settings
from app.services.alerts import AlertService
from app.services.events import EventCommitter
from app.services.recovery import catch_up_gap, pending_gaps, recover_on_start

log = structlog.get_logger("catchup-worker")

POLL_S = 60.0


class NvrFootage:
    """Fetch footage for a window from the configured recorder.

    Returns None when no source is configured or the window is not held. That is a
    correct answer, not a failure to handle: FS-1103 exists for exactly this case,
    and reporting a gap as unverified is the honest outcome.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def fetch(self, camera_id: int, start: datetime, end: datetime) -> str | None:
        # No NVR integration is configured in this build. Stated plainly and logged,
        # so an operator reading "Unverified / Missing Video" can find out why.
        log.info(
            "nvr_not_configured",
            camera_id=camera_id,
            window_start=start.isoformat(),
            window_end=end.isoformat(),
        )
        return None


def main() -> None:  # pragma: no cover - the logic is exercised via recovery.py
    configure_logging("catchup-worker")
    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    publisher = make_redis(settings.redis_url)
    alerts = AlertService(factory, publisher)
    sink = EventCommitter(factory, publisher)
    footage = NvrFootage(settings)

    # This worker IS the queue processor, so a new gap can legitimately start life
    # PENDING here and be resolved by the loop below.
    report = recover_on_start(factory, catchup_available=True, alert_service=alerts)
    log.info(
        "startup_recovery",
        sessions=report.sessions_reloaded,
        counters_corrected=report.counters_corrected,
        gaps=report.gaps_opened,
        alerts_reconciled=report.alerts_reconciled,
    )

    while True:
        try:
            for gap_id in pending_gaps(factory):
                outcome = catch_up_gap(
                    factory,
                    gap_id,
                    footage=footage,
                    # No analyser until an NVR is integrated; `catch_up_gap` then
                    # takes the FS-1103 route, which is the correct behaviour rather
                    # than a gap silently left pending.
                    analyser=None,
                    sink=sink,
                    alert_service=alerts,
                )
                log.info("gap_resolved", gap_id=gap_id, status=outcome.status)
        except Exception as exc:  # noqa: BLE001 - a dead worker leaves gaps pending
            log.error("catchup_cycle_failed", error=str(exc))
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
