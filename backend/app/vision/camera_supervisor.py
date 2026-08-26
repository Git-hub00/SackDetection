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

## Why the rescan compares more than the list of ids (FS-103, FS-308)

`camera_worker.run` reads the camera row **once**, detaches it (`db.expunge`) and keeps
what it read for the life of the process: the address it opened, the calibration it
counts against, whether it commits counts at all, and whether it takes the FS-901
stills. Nothing re-reads any of them. So until this rescan compared them, a worker was
whatever the row said at the moment it started, forever.

FS-103 says a saved calibration "takes effect immediately". Measured on a local install
before this: the operator traced the truck bed (`PUT /api/cameras/1/calibration` → 200,
stored and echoed back), started the next load, and it counted **0** and told them *"the
truck bed has not been marked out for this camera"* — the one sentence that was no longer
true, and the exact instruction they had just followed. The running worker was still on
the no-bed calibration and had no way to learn otherwise: a worker that is "silently wrong
until restart" is not recoverable, and nothing was going to restart this one.

The fix is at this layer rather than in the pipeline on purpose. A live pipeline captures
its calibration deliberately — `LoadCoverage` reads `bed_traced` once so that a bed
traced *during* a load cannot rewrite the note for the load that is finishing — so
hot-swapping the shape underneath a running FSM would break an invariant that is there
for a reason. Replacing the process does not: a restart mid-load is already a supported
path (`run` re-adopts the open session and re-seeds the durable counters), so the new
worker picks the load straight back up with the new shapes.

Only the fields the worker captures at start are compared, and the signature is kept
deliberately narrow: a field the worker re-reads on its own, or one that cannot change a
count, is left out so a restart is never spent to change nothing.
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
#: have to restart the stack. Also how long an edit to an existing camera — a traced bed,
#: a corrected address — takes to reach the worker for it, which is what FS-103's "takes
#: effect immediately" amounts to in practice.
RESCAN_S = 30.0
#: How long a worker gets to stop after SIGTERM before it is killed. It has one shutdown
#: path and it is short (close the capture, mark the row OFFLINE), so this is generous
#: rather than tuned; it is a bound on the supervisor's own loop, not a target.
TERMINATE_GRACE_S = 5.0


#: What a worker fixes at startup, as a comparable value. Everything in it is read once
#: by `camera_worker.run`/`build_pipeline` and never again, so a change to any of it is a
#: worker running against a row that no longer exists.
WorkerSignature = tuple[object, ...]


def _worker_signature(camera: Camera) -> WorkerSignature:
    """The row as the worker for it captured it.

    The calibration contributes only the three shapes `calibration_from_stored` actually
    reads. Not the whole column: `history` grows on every save and
    `recalibration_recommended` is a notice for a screen, so hashing the column would
    restart a worker for edits that cannot change one count.
    """
    current = (camera.calibration or {}).get("current") or {}
    return (
        camera.stream_url,
        # Normalised to tuples so a list from JSONB and a tuple from anywhere else compare
        # equal — the point is whether the SHAPE moved, not how the driver spelled it.
        _points(current.get("loading_zone")),
        _band(current.get("bed_band")),
        _points(current.get("fixed_bed_zone")),
        bool(camera.is_primary),
        bool(camera.counts_sacks),
        camera.detect_model,
        camera.area_id,
    )


def _points(value: object) -> tuple[tuple[float, float], ...] | None:
    if not isinstance(value, list):
        return None
    out = []
    for point in value:
        if isinstance(point, list | tuple) and len(point) == 2:
            out.append((float(point[0]), float(point[1])))
    return tuple(out)


def _band(value: object) -> tuple[float, float] | None:
    if not isinstance(value, dict):
        return None
    y1, y2 = value.get("y1"), value.get("y2")
    if y1 is None or y2 is None:
        return None
    return (float(y1), float(y2))


def _camera_signatures(factory) -> dict[int, WorkerSignature]:  # noqa: ANN001
    """Every camera with the signature its worker should be running against.

    The signature carries HOW MANY cameras there are, not only this camera's own row, and
    that is SAC-87. A worker sizes its inference thread pool from the number of cameras
    sharing the host, read once when it builds its detector. Left out of the signature,
    adding a second camera left the first one still holding the whole machine while the new
    one started narrowed — asymmetric contention, and none of the measured gain (4.46 fps
    aggregate against 6.70) until every worker happened to restart for some other reason.

    The cost is that adding or removing a camera anywhere restarts every camera worker.
    That is acceptable now and would not have been before SAC-95: a restart mid-load used
    to reset the tracker's ids into the dedup constraint and lose the rest of that load's
    count. It no longer does. Adding a camera to a bay already restarted that bay's other
    worker anyway, through `is_primary`.
    """
    with factory() as db:
        rows = db.execute(select(Camera).order_by(Camera.id)).scalars().all()
        # One number for every camera, so the whole fleet agrees about the split.
        count = len(rows)
        return {int(row.id): (*_worker_signature(row), count) for row in rows}


def _stale_workers(
    signatures: dict[int, WorkerSignature], started_with: dict[int, WorkerSignature]
) -> list[int]:
    """Cameras whose running worker was started from a row that has since changed.

    Only cameras present in BOTH: one that has gone from the database is handled by the
    removal path below, and one with no worker yet will be started from the current row
    anyway — reporting either here would terminate a process that does not exist or
    restart one that is already right.
    """
    return sorted(
        camera_id
        for camera_id, signature in signatures.items()
        if camera_id in started_with and started_with[camera_id] != signature
    )


def _stop(child, camera_id: int) -> None:  # noqa: ANN001
    """Terminate a worker and wait for it, before anything can replace it.

    Waited for rather than fired and forgotten, because the caller is about to start a
    replacement on the same camera. Two workers on one camera are two decoders with two
    independent sets of track ids, and FS-304 de-duplicates a commit per (track, vehicle,
    event type) — so an overlap can commit the same sack twice, which is the one error in
    this system that nothing downstream can detect.

    `terminate` is SIGTERM, which `camera_worker.run` handles into a clean stop that marks
    the camera OFFLINE. The kill is for a child wedged somewhere that does not return: the
    wait is bounded so one stuck worker cannot stop this process from supervising the rest.
    """
    child.terminate()
    child.join(TERMINATE_GRACE_S)
    if child.is_alive():
        log.warning("camera_worker_kill_after_grace", camera_id=camera_id)
        child.kill()
        child.join(TERMINATE_GRACE_S)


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
    #: The row each running worker was started from. Written when the process starts and
    #: compared on every rescan — a worker whose row has moved is replaced rather than
    #: left counting against shapes nobody can see any more.
    started_with: dict[int, WorkerSignature] = {}
    signatures: dict[int, WorkerSignature] = {}
    last_scan = last_beat = 0.0
    known: list[int] = []

    log.info("service_started")
    while True:
        now = time.time()
        if now - last_scan >= RESCAN_S:
            last_scan = now
            try:
                signatures = _camera_signatures(factory)
                known = sorted(signatures)
                # Terminated, not signalled some other way: `run` handles SIGTERM into a
                # clean stop that marks the camera OFFLINE, and the loop below then
                # restarts it from the row as it is now. Dropping the entry here is what
                # makes that a restart rather than a `camera_worker_died` with backoff —
                # this is an operator's edit, not a fault, and it must not be punished
                # with a growing delay.
                for camera_id in _stale_workers(signatures, started_with):
                    child = children.pop(camera_id, None)
                    started_with.pop(camera_id, None)
                    if child is not None:
                        _stop(child, camera_id)
                    log.info("camera_worker_restarting_row_changed", camera_id=camera_id)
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
            # Recorded from the same scan the worker is about to read the row for. A
            # signature taken later could be a row edited in between, which would leave
            # the worker one edit behind and this supervisor believing it was current.
            started_with[camera_id] = signatures.get(camera_id, ())
            backoff.setdefault(camera_id, RESTART_START_S)
            log.info("camera_worker_started", camera_id=camera_id, pid=process.pid)

        # A camera removed from the database loses its worker.
        for camera_id in [key for key in children if key not in known]:
            children.pop(camera_id).terminate()
            started_with.pop(camera_id, None)
            log.info("camera_worker_removed", camera_id=camera_id)

        if now - last_beat >= BEAT_INTERVAL_S:
            last_beat = now
            beat(client, SERVICE)
        time.sleep(1.0)


if __name__ == "__main__":
    main()
