"""Retention worker — the daily FS-904 job and the FS-905 storage guard.

Runs the cycle on an interval rather than at a fixed clock time. A fixed 02:00 job
misses entirely on a host that was down at 02:00, and "the disk filled up because
the machine rebooted last night" is a real failure mode in a mill office.
"""

from __future__ import annotations

import time

import structlog

from app.core.db import make_engine, make_session_factory
from app.core.logging import configure_logging
from app.core.settings import load_settings
from app.services.alerts import AlertService
from app.services.retention import run_once

#: FS-904 says daily. Six-hourly means a missed window costs hours, not a day, and
#: the job is cheap when there is nothing to delete.
INTERVAL_S = 6 * 60 * 60


def main() -> None:  # pragma: no cover - the loop is exercised via run_once
    log: structlog.BoundLogger = configure_logging("retention-worker")
    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    alerts = AlertService(factory)
    log.info("service_started", interval_s=INTERVAL_S, root=settings.storage.root)
    while True:
        try:
            report, verdict = run_once(
                factory,
                settings.storage.root,
                warn_pct=settings.storage.warn_pct,
                alert_pct=settings.storage.alert_pct,
                stop_pct=settings.storage.stop_pct,
                alert_service=alerts,
            )
            log.info(
                "cycle_complete",
                deleted=report.deleted,
                bytes_freed=report.bytes_freed,
                level=verdict.level,
                used_pct=round(verdict.used_pct, 1),
            )
        except Exception as exc:  # noqa: BLE001 - a worker that dies stops purging
            log.error("cycle_failed", error=str(exc))
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    main()
