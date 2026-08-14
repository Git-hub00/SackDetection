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

from app.core.db import make_engine, make_session_factory
from app.core.logging import configure_logging
from app.core.settings import Settings, load_settings
from app.services.uploads import UploadRunner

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
#: The bed band used for an uncalibrated file, as a fraction of frame height. An
#: operator draws no zone on a video, so the band spans most of the frame; the
#: loading zone is left empty, which means "monitor the whole frame".
UPLOAD_BED_BAND = (0.35, 0.95)


def _frame_height(path: Path) -> int:
    """The video's own pixel height, for scaling the band.

    Falls back to 1080 (the quality floor) when the container will not report it,
    rather than to a fraction — a band of 0.35 px makes every interior zone
    degenerate, which is a silent zero-count.
    """
    import cv2

    capture = cv2.VideoCapture(str(path))
    try:
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        capture.release()
    return height if height > 0 else 1080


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


def build_pipeline_factory(settings: Settings, factory):  # noqa: ANN201
    """Return a callable that assembles the shared pipeline for one file."""

    def make(*, session_id: int, path: Path):  # noqa: ANN202
        from app.core.redisbus import make_redis
        from app.services.events import EventCommitter
        from app.vision.counting_fsm import CountingFsm, FsmParams
        from app.vision.pipeline import Calibration, CameraPipeline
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
        )
        tracker_params = params_from_config(settings.tracker, settings.pipeline, settings.fsm)
        return CameraPipeline(
            camera_id=NO_CAMERA,
            session_id=session_id,
            vehicle_label="Vehicle 1",
            source=FileSource(str(path), sampler=sampler),
            detector=_detector(settings),
            tracker=TrackerBundle(
                model_version_name=settings.model.active,
                sacks=SackTracker(tracker_params),
                vehicles=VehicleTracker(
                    tracker_params, t_vehicle_absent_s=settings.sessions.t_vehicle_absent_s
                ),
            ),
            fsm=CountingFsm(FsmParams.from_config(settings.fsm, settings.pipeline)),
            # An uncalibrated file monitors the whole frame: the operator drew no
            # zone on a video, and inventing one would silently drop detections.
            #
            # The band is derived from the file's OWN height, because Calibration is
            # in pixels. Passing the fractions directly made `interior_zone`
            # degenerate for every vehicle, so every uploaded video counted zero and
            # still reported COMPLETED.
            calibration=Calibration.from_normalised(
                [], UPLOAD_BED_BAND, width=1, height=_frame_height(path)
            ),
            sink=EventCommitter(factory, make_redis(settings.redis_url)),
            source_tag="UPLOAD",
            retain=None,  # offline runs terminate and need the whole sequence
            measure_health=False,  # a file has no camera health to measure
            sampler=sampler,
        )

    return make


def _detector(settings: Settings):  # noqa: ANN202
    """The active model, loaded the same way a camera worker loads it.

    FS-804 requires the *same model version* as the live path, so the version name
    travels with the detector and gets stamped on every observation. An upload
    analysed by a different model than the live session it is being compared
    against would answer the operator's question with the wrong evidence.
    """
    from app.vision.detect import YoloOnnxDetector

    return YoloOnnxDetector(
        settings.model.active,
        model_version_name=Path(settings.model.active).stem,
    )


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
