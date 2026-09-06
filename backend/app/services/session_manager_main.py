"""Session manager service — the loop that drives the lifecycle.

Three responsibilities, and the second and third are the ones a subscribe-only loop
would miss:

1. **Start-up recovery** (FS-1101). Runs here rather than in the on-demand catch-up
   worker, because this service always runs: counters are rebuilt from the event log
   and each camera's downtime becomes a gap, on every start, whether or not an NVR
   is configured.
2. **Ticking on wall time.** A departed vehicle publishes no observations at all, so
   a loop that only reacts to messages would leave the session ACTIVE forever and
   never finalise the count.
3. **Telling the camera workers which session to commit against**, and telling them
   again when it changes — a worker holding a finalised session id keeps writing
   counts to it.

The decisions themselves live in the pure `SessionCoordinator`; this module is
transport and timing only.
"""

from __future__ import annotations

import time

from app.core.db import make_engine, make_session_factory
from app.core.heartbeat import BEAT_INTERVAL_S, beat
from app.core.logging import configure_logging
from app.core.redisbus import make_redis
from app.core.settings import load_settings
from app.services.alerts import AlertService
from app.services.recovery import recover_on_start
from app.services.session_manager import (
    OBSERVATION_CHANNEL,
    TICK_INTERVAL_S,
    SessionManager,
    parse_observation,
)
from app.services.session_store import SqlSessionStore
from app.services.sessions import SessionParams

SERVICE = "session-manager"
#: Blocking read timeout. Short enough that the tick below stays on schedule even
#: when no camera is publishing — which is exactly when a departure needs noticing.
POLL_TIMEOUT_S = 0.5


def main() -> None:  # pragma: no cover - the loop is a process entry point
    log = configure_logging(SERVICE)
    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    client = make_redis(settings.redis_url)

    # No `catchup_available`: the catch-up worker is an opt-in compose profile and is
    # off in the shipped stack, so any gap this finds is one nobody will ever look at.
    # It is marked UNVERIFIED and raises MISSING_VIDEO here rather than waiting in a
    # PENDING queue no process is draining — which is how FS-1103 came to be inert on
    # every default install. `alert_service` is what puts it in the review queue.
    report = recover_on_start(factory, alert_service=AlertService(factory, client))
    log.info(
        "startup_recovery",
        sessions=report.sessions_reloaded,
        counters_corrected=report.counters_corrected,
        gaps=report.gaps_opened,
        alerts_reconciled=report.alerts_reconciled,
    )

    manager = SessionManager(
        params=SessionParams.from_config(settings.sessions),
        # One store for every area: it is one database, and FS-401 requires that
        # two areas allocating a label in the same instant cannot collide.
        # SAC-117: the reconciliation's two tunables reach the store HERE, and nowhere
        # else constructs one in production. Without this the config keys were documented,
        # validated and dead — the module defaults were always used, so lowering
        # `conf_commit` would have moved the FSM's commit gate and left the
        # reconciliation's singleton bar behind, dropping counts the FSM had committed.
        store_factory=lambda _area_id: SqlSessionStore(
            factory,
            reconcile_window_s=settings.pipeline.reconcile_window_s,
            reconcile_min_confidence=settings.pipeline.conf_commit,
        ),
        publisher=client,
    )

    subscriber = client.pubsub(ignore_subscribe_messages=True)
    subscriber.psubscribe(OBSERVATION_CHANNEL.format(area_id="*"))
    log.info("service_started", tick_interval_s=TICK_INTERVAL_S)

    last_tick = last_beat = 0.0
    while True:
        try:
            message = subscriber.get_message(timeout=POLL_TIMEOUT_S)
            if message and message.get("type") in ("message", "pmessage"):
                channel = message.get("channel", b"")
                area_id = _area_from_channel(
                    channel.decode() if isinstance(channel, bytes) else str(channel)
                )
                report_in = parse_observation(message["data"])
                if area_id is not None and report_in is not None:
                    manager.observe(area_id, report_in)

            now = time.time()
            if now - last_tick >= TICK_INTERVAL_S:
                last_tick = now
                # The heartbeat of the lifecycle: without this, a truck that drove
                # away is never noticed and its session never finalises.
                manager.tick_all(now)
            if now - last_beat >= BEAT_INTERVAL_S:
                last_beat = now
                beat(client, SERVICE)
        except Exception as exc:  # noqa: BLE001 - a dead manager stops every session
            log.error("cycle_failed", error=str(exc))
            time.sleep(1.0)


def _area_from_channel(channel: str) -> int | None:
    """`obs:area:7` -> 7. Returns None for anything unexpected rather than raising."""
    try:
        return int(channel.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return None


if __name__ == "__main__":  # pragma: no cover
    main()
