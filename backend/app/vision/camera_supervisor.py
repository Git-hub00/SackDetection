"""Camera worker supervisor — one isolated process per camera (TDD §1, FR-701).

This is FR-701's concurrent multi-camera processing: the MVP reference capacity of
four 1080p streams is met by four independent processes rather than one loop over
four cameras, so a slow or broken stream cannot steal another camera's frame budget.

A decoder crash, a corrupt frame or an ONNX fault takes down one camera, not all of
them (NFR-302). The supervisor restarts a dead child with backoff and — importantly
— marks that camera OFFLINE while it is not running, because a camera nobody is
decoding must not keep showing a green dot.

Restart backoff is capped and the reason is logged rather than being retried in a
tight loop: a camera whose URL is wrong will never come up, and a restart storm on it
would starve the ones that work.
"""

from __future__ import annotations

import multiprocessing
import time

import structlog
from sqlalchemy import select

from app.core.db import make_engine, make_session_factory
from app.core.heartbeat import BEAT_INTERVAL_S, beat
from app.core.logging import configure_logging
from app.core.redisbus import make_redis
from app.core.settings import load_settings
from app.models import Camera

log = structlog.get_logger("camera-supervisor")

SERVICE = "camera-supervisor"
RESTART_START_S = 2.0
RESTART_MAX_S = 60.0
#: How often the camera list is re-read, so an operator adding a camera does not
#: have to restart the stack.
RESCAN_S = 30.0


def _enabled_cameras(factory) -> list[int]:  # noqa: ANN001
    with factory() as db:
        return [int(row) for row in db.execute(select(Camera.id).order_by(Camera.id)).scalars()]


def _mark_offline(factory, camera_id: int) -> None:  # noqa: ANN001
    """A camera with no worker is not being watched, and must not read OK."""
    try:
        with factory() as db:
            row = db.get(Camera, camera_id)
            if row is not None and row.status != "OFFLINE":
                row.status = "OFFLINE"
                db.commit()
                log.warning("camera_marked_offline_no_worker", camera_id=camera_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("offline_mark_failed", camera_id=camera_id, error=str(exc))


def main() -> None:  # pragma: no cover - process supervision
    configure_logging(SERVICE)
    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    client = make_redis(settings.redis_url)

    from app.vision.camera_worker import run as run_camera

    children: dict[int, multiprocessing.Process] = {}
    backoff: dict[int, float] = {}
    next_start: dict[int, float] = {}
    last_scan = last_beat = 0.0
    known: list[int] = []

    log.info("service_started")
    while True:
        now = time.time()
        if now - last_scan >= RESCAN_S:
            last_scan = now
            try:
                known = _enabled_cameras(factory)
            except Exception as exc:  # noqa: BLE001 - keep supervising what is running
                log.error("camera_scan_failed", error=str(exc))

        for camera_id in known:
            child = children.get(camera_id)
            if child is not None and child.is_alive():
                continue
            if child is not None:
                log.error("camera_worker_died", camera_id=camera_id, exitcode=child.exitcode)
                _mark_offline(factory, camera_id)
                backoff[camera_id] = min(
                    RESTART_MAX_S, max(RESTART_START_S, backoff.get(camera_id, 0.0) * 2)
                )
                next_start[camera_id] = now + backoff[camera_id]
                children.pop(camera_id, None)
                continue
            if now < next_start.get(camera_id, 0.0):
                continue
            process = multiprocessing.Process(
                target=run_camera, args=(camera_id,), name=f"camera-{camera_id}", daemon=True
            )
            process.start()
            children[camera_id] = process
            backoff.setdefault(camera_id, RESTART_START_S)
            log.info("camera_worker_started", camera_id=camera_id, pid=process.pid)

        # A camera removed from the database loses its worker.
        for camera_id in [key for key in children if key not in known]:
            children.pop(camera_id).terminate()
            log.info("camera_worker_removed", camera_id=camera_id)

        if now - last_beat >= BEAT_INTERVAL_S:
            last_beat = now
            beat(client, SERVICE)
        time.sleep(1.0)


if __name__ == "__main__":
    main()
