"""Upload analysis worker — FS-803/FS-804, NFR-105.

Polls for QUEUED uploads and runs each through the *same* pipeline the live
cameras use. The components are assembled from the same settings the camera
workers read, because FS-804 requires identical behaviour and the way to get that
is one configuration rather than two kept in step by hand.

Live work always wins (NFR-105). `LiveCameraDemand` asks Redis whether any camera
worker reported lag recently; if one did, the upload reports PREEMPTED and yields.
Counting a truck in real time matters more than finishing a file.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import structlog

from app.core.db import make_engine, make_session_factory
from app.core.logging import configure_logging
from app.core.settings import Settings, load_settings
from app.services.uploads import UploadRunner
from app.vision.calibration_store import DEFAULT_BED_BAND

log = structlog.get_logger(__name__)

IDLE_SLEEP_S = 5.0
#: A camera reporting within this window counts as live work in progress.
LIVE_ACTIVE_WINDOW_S = 5.0
#: The camera_id recorded for upload events: **NULL, not 0**. No camera produced
#: these frames.
#:
#: 0 is not a spare value — it is a foreign key to `cameras.id`, so every upload
#: event failed to commit with a ForeignKeyViolation, the SYSTEM alert that reports
#: that failure ALSO failed (same bad key), and the upload still finished COMPLETED
#: with a net of 0. NULL is what the FS-304 dedup constraint already expects for
#: upload and offline events (`NULLS NOT DISTINCT` in the DDL).
NO_CAMERA = None
#: The bed band used for an uncalibrated file. Defined once, in the module both
#: workers read, so live and upload cannot drift apart on what "uncalibrated" means.
UPLOAD_BED_BAND = DEFAULT_BED_BAND


def _frame_size(path: Path) -> tuple[int, int]:
    """The video's own pixel size, for scaling a normalised calibration.

    Falls back to 1920x1080 (the quality floor) when the container will not report
    it, rather than to a fraction — a band of 0.35 px makes every interior zone
    degenerate, which is a silent zero-count.
    """
    import cv2

    capture = cv2.VideoCapture(str(path))
    try:
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        capture.release()
    return (width if width > 0 else 1920, height if height > 0 else 1080)


class LiveCameraDemand:
    """True while any camera worker is reporting activity.

    Errs towards "busy" when Redis cannot be reached: if the state of live work is
    unknown, yielding is the safe answer, because a slow upload costs an operator
    some waiting and a starved camera costs a missed sack.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Any | None = None

    def _redis(self):  # noqa: ANN202 - the redis client type is not worth importing
        if self._client is None:
            from app.core.redisbus import make_redis

            self._client = make_redis(self._settings.redis_url)
        return self._client

    def busy(self) -> bool:
        from app.core.redisbus import live_lag_key

        try:
            client = self._redis()
            for key in client.scan_iter(match=live_lag_key(0).replace(":0", ":*"), count=100):
                raw = client.get(key)
                if raw is None:
                    continue
                try:
                    if (time.time() - float(raw)) < LIVE_ACTIVE_WINDOW_S:
                        return True
                except (TypeError, ValueError):
                    # An unparseable marker means a camera wrote something we do not
                    # understand — treated as active for the same reason as above.
                    return True
        except Exception:  # noqa: BLE001 - unknown means yield, see the docstring
            return True
        return False


def _upload_calibration(factory, camera_id: int | None, path: Path):  # noqa: ANN001, ANN202
    """The calibration this file is analysed with (FS-804).

    With a camera named, its own calibration — including a hand-traced
    `fixed_bed_zone`. That is what makes the upload path agree with the live path:
    a camera mounted looking into the bed counts correctly live because the
    operator traced the bed, and its own recording used to count zero here because
    the upload worker derived the region from a vehicle that camera never sees.

    With no camera named, the previous behaviour: monitor the whole frame with a
    wide bed band. The operator drew no zone on this footage and inventing one
    would silently drop detections.

    Either way the normalised values are scaled to the FILE's own pixel size, not
    the camera's. `Calibration` is in pixels, and a zone drawn on a 1080p live view
    applied unscaled to a 352x288 export lands outside the frame — a region that
    holds nothing, which reads as a confident zero.
    """
    from app.models import Camera
    from app.vision.calibration_store import calibration_from_stored

    width, height = _frame_size(path)
    stored = None
    if camera_id is not None:
        with factory() as db:
            camera = db.get(Camera, camera_id)
            # A camera deleted between upload and analysis falls back to whole-frame
            # rather than failing the run: the footage is still worth counting, and
            # `SET NULL` on the FK means the row itself is already consistent.
            stored = camera.calibration if camera is not None else None
    return calibration_from_stored(stored, width, height)


def _upload_model(factory, camera_id: int | None) -> str | None:  # noqa: ANN001
    """The detector this file is analysed with — the named camera's own, if it has one.

    SAC-61 · FS-1404, and it is the same argument `_upload_calibration` above makes about the
    counting region. An upload exists to settle a disputed live count; analysing it with
    a different detector from the camera that produced the dispute guarantees the two
    disagree about the same footage, which makes the tool worse than useless.

    A camera deleted between upload and analysis falls back to the global default, for the
    same reason the calibration does: the footage is still worth counting.
    """
    if camera_id is None:
        return None
    from app.models import Camera

    with factory() as db:
        camera = db.get(Camera, camera_id)
        return camera.detect_model if camera is not None else None


def _preexisting_badge(factory, session_id: int):  # noqa: ANN001, ANN202
    """FS-306: mark the session so NET reads as "loaded during this analysis".

    Without the badge an upload of a truck that arrived half full reports a number
    that is correct and looks wrong, and the operator has nothing on the screen to
    tell them which. The live path sets the same flag from `camera_worker`.
    """

    def mark(adopted: list[int]) -> None:
        try:
            from app.models import SessionRow

            with factory() as db:
                row = db.get(SessionRow, session_id)
                if row is not None and not row.preexisting_sacks:
                    row.preexisting_sacks = True
                    db.commit()
        except Exception as exc:  # noqa: BLE001 - the ghosts are registered either way
            log.warning(
                "preexisting_flag_failed",
                session_id=session_id,
                tracks=adopted,
                error=str(exc),
            )

    return mark


def build_pipeline_factory(settings: Settings, factory):  # noqa: ANN201
    """Return a callable that assembles the shared pipeline for one file."""

    def make(*, session_id: int, path: Path, camera_id: int | None = None):  # noqa: ANN202
        from app.core.redisbus import make_redis
        from app.services.events import EventCommitter
        from app.vision.counting_fsm import FsmParams
        from app.vision.pipeline import CameraPipeline, counting_engine_for
        from app.vision.stream import FileSource, Sampler
        from app.vision.tracker import (
            SackTracker,
            TrackerBundle,
            VehicleTracker,
            params_from_config,
        )

        sampler = Sampler(
            settings.pipeline.fps,
            shed_fps=settings.pipeline.shed_fps,
            max_backlog_s=settings.pipeline.max_backlog_s,
            # Offline: take longer rather than count less. See `Sampler.may_shed` —
            # on a host slower than real time the lag never drains, so a shedding
            # upload analyses a third fewer frames and still reports COMPLETED.
            may_shed=False,
        )
        tracker_params = params_from_config(settings.tracker, settings.pipeline, settings.fsm)
        # Same resolution the camera workers do, so FS-804's "same model version"
        # is a fact rather than two code paths reading the same config string — including
        # the named camera's own model (SAC-61).
        upload_override = _upload_model(factory, camera_id)
        detector = _detector(settings, factory, model=upload_override)
        # Built here so the engine choice and the pipeline agree on one calibration: a
        # named camera with a drawn counting line makes this upload count on the line too,
        # keeping FS-804's "identical analysis pipeline" true for the line mode as well.
        calibration = _upload_calibration(factory, camera_id, path)
        # SAC-103: report the counting model this worker ACTUALLY loaded to the same
        # Redis the workers publish liveness on, so /api/health reports the running model
        # and whether it is a degraded fallback. Guarded end-to-end — reporting the model
        # must never fail an upload (make_redis can raise; publish_loaded_model cannot).
        #
        # Only the DEFAULT detector writes the single global model:loaded key: an upload
        # analysed with a named camera's per-camera SAC-61 override is not the deployment
        # default and must not make /api/health report that override as "the loaded model"
        # (same rule as the live worker). An override upload still analyses with the right
        # detector — it just doesn't clobber the health key.
        if not (upload_override or "").strip():
            try:
                from app.core.heartbeat import publish_loaded_model

                publish_loaded_model(
                    make_redis(settings.redis_url),
                    detector.model_version_name,
                    detector.fallback_active,
                )
            except Exception:  # noqa: BLE001 - see above
                pass
        return CameraPipeline(
            # NO_CAMERA even when the upload names one. `camera_id` here is stamped
            # on every committed EVENT, and an upload event carrying a live camera's
            # id would collide with that camera's FS-304 dedup key and break the
            # FS-809 isolation rule. The named camera contributes its CALIBRATION
            # and nothing else.
            camera_id=NO_CAMERA,
            session_id=session_id,
            vehicle_label="Vehicle 1",
            source=FileSource(str(path), sampler=sampler),
            detector=detector,
            tracker=TrackerBundle(
                model_version_name=detector.model_version_name,
                sacks=SackTracker(tracker_params),
                vehicles=VehicleTracker(
                    tracker_params, t_vehicle_absent_s=settings.sessions.t_vehicle_absent_s
                ),
            ),
            fsm=counting_engine_for(
                calibration, FsmParams.from_config(settings.fsm, settings.pipeline)
            ),
            calibration=calibration,
            sink=EventCommitter(factory, make_redis(settings.redis_url)),
            source_tag="UPLOAD",
            retain=None,  # offline runs terminate and need the whole sequence
            measure_health=False,  # a file has no camera health to measure
            sampler=sampler,
            # FS-404. An upload has no session-open moment for the session manager to
            # act on, so nothing adopted the cargo already on the bed and the standing
            # load was counted as fresh — measured at two false +1s inside the first
            # three seconds of real mill footage. FS-804 promises the identical
            # pipeline; this is the rule it was missing.
            adopt_preexisting_on_start=True,
            on_preexisting=_preexisting_badge(factory, session_id),
        )

    return make


def _detector(settings: Settings, factory=None, *, model: str | None = None):  # noqa: ANN001, ANN202
    """The active model, loaded the same way a camera worker loads it.

    FS-804 requires the *same model version* as the live path, so the version name
    travels with the detector and gets stamped on every observation. An upload
    analysed by a different model than the live session it is being compared
    against would answer the operator's question with the wrong evidence.

    That is exactly why `model` (SAC-61) is threaded through here as well. When an upload
    names a camera and that camera runs its own detector, the upload has to run the same
    one — otherwise the tool built to settle a disputed count is guaranteed to disagree
    with the camera about the same footage, which is the fault FS-804 exists to prevent.
    """
    from app.vision.model_meta import build_counting_detector

    # Same construction as the camera workers, through the same helper — FS-804's
    # "same model version" has to mean the same decoding too, and the same set of
    # classes: an upload that could not see the person in the frame would answer a
    # question about a live count with different evidence than the camera had.
    return build_counting_detector(settings, factory, model=model)


def main() -> None:  # pragma: no cover - the loop is exercised via UploadRunner
    log = configure_logging("upload-worker")
    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    from app.core.redisbus import make_redis

    runner = UploadRunner(
        factory,
        pipeline_factory=build_pipeline_factory(settings, factory),
        publisher=make_redis(settings.redis_url),
        live_demand=LiveCameraDemand(settings),
        media_root=Path(settings.media_root),
    )
    log.info("service_started", idle_sleep_s=IDLE_SLEEP_S)
    while True:
        try:
            # Before claiming: return anything a dead worker abandoned. Without
            # this, three worker deaths permanently exhaust `max_concurrent` and
            # every new upload is refused with no explanation.
            runner.reclaim_stale()
            upload_id = runner.claim_next()
            if upload_id is None:
                time.sleep(IDLE_SLEEP_S)
                continue
            log.info("upload_claimed", upload_id=upload_id)
            runner.run(upload_id)
        except Exception as exc:  # noqa: BLE001 - a worker that dies stops the queue
            log.error("worker_cycle_failed", error=str(exc))
            time.sleep(IDLE_SLEEP_S)


if __name__ == "__main__":
    main()
