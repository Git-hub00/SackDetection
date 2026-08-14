"""One camera's worker process — the live counting path.

Builds the same `CameraPipeline` the upload worker builds, points it at an RTSP
stream instead of a file, and does the three things a live worker must do that an
offline run does not:

1. **Publish an observation per frame** so the session manager can decide whether a
   truck is being loaded (FS-402). Without this the lifecycle never starts.
2. **Persist `last_frame_ts`** so a restart can work out how long this camera was
   blind (FS-1101). Without it, recovery reports a clean restart after a power cut
   and the count silently omits whatever moved.
3. **Write `Camera.status`** so the dashboard's dot and banners reflect reality.
   Nothing else writes it, so without this every camera reads OK forever — including
   one that has been unplugged since Tuesday.

Only the **primary** camera commits counts (FS-501). A secondary runs the identical
pipeline into a `ShadowSink`, so it is warm and correct for failover but cannot
double-count.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import structlog

from app.core.db import make_engine, make_session_factory
from app.core.heartbeat import BEAT_INTERVAL_S, beat
from app.core.logging import configure_logging
from app.core.redisbus import frames_key, live_lag_key, make_redis, observations_channel
from app.core.settings import Settings, load_settings
from app.models import Camera, SystemState
from app.services.events import EventCommitter
from app.services.recovery import LAST_FRAME_KEY
from app.services.session_manager import OBSERVATION_CHANNEL

log = structlog.get_logger("camera-worker")

SERVICE = "camera-worker"
#: How often the durable last-frame marker is written. One second bounds the gap a
#: crash can hide to one second, at one small write per camera per second.
LAST_FRAME_INTERVAL_S = 1.0


def build_pipeline(settings: Settings, factory, camera: Camera, session_id: int):  # noqa: ANN201
    """Assemble the live pipeline for one camera."""
    from app.services.events import EventDraft  # noqa: F401 - re-exported for typing
    from app.vision.counting_fsm import CountingFsm, FsmParams
    from app.vision.health import CameraHealth
    from app.vision.pipeline import CameraPipeline, ShadowSink
    from app.vision.stream import RtspSource, Sampler
    from app.vision.tracker import SackTracker, TrackerBundle, VehicleTracker, params_from_config

    sampler = Sampler(
        settings.pipeline.fps,
        shed_fps=settings.pipeline.shed_fps,
        max_backlog_s=settings.pipeline.max_backlog_s,
    )
    params = params_from_config(settings.tracker, settings.pipeline, settings.fsm)
    probe = camera.probe or {}
    width = int(probe.get("width") or 1920)
    height = int(probe.get("height") or 1080)
    return CameraPipeline(
        camera_id=camera.id,
        session_id=session_id,
        vehicle_label="Vehicle 1",
        source=RtspSource(camera.stream_url, sampler=sampler),
        detector=_detector(settings),
        tracker=TrackerBundle(
            model_version_name=settings.model.active,
            sacks=SackTracker(params),
            vehicles=VehicleTracker(
                params, t_vehicle_absent_s=settings.sessions.t_vehicle_absent_s
            ),
        ),
        fsm=CountingFsm(FsmParams.from_config(settings.fsm, settings.pipeline)),
        calibration=_calibration(camera, width, height),
        # FS-501 enforced structurally: a secondary is handed a sink that cannot
        # write, so a promotion bug cannot turn into a double count.
        sink=EventCommitter(factory, make_redis(settings.redis_url))
        if camera.is_primary
        else ShadowSink(),
        health=CameraHealth(),
        source_tag="LIVE",
        sampler=sampler,
    )


def _calibration(camera: Camera, width: int, height: int):  # noqa: ANN202
    """The stored 0–1 calibration, in pixels for this camera's frame size.

    An uncalibrated camera monitors the whole frame with a wide bed band. That is
    less accurate than a drawn zone, but it counts — and the Settings screen says
    "not calibrated" so the operator knows to fix it.
    """
    from app.vision.pipeline import Calibration

    current = (camera.calibration or {}).get("current") or {}
    zone = [(float(x), float(y)) for x, y in current.get("loading_zone", [])]
    band = current.get("bed_band") or {}
    return Calibration.from_normalised(
        zone,
        (float(band.get("y1", 0.35)), float(band.get("y2", 0.95))),
        width=width,
        height=height,
    )


def _detector(settings: Settings):  # noqa: ANN202
    from app.vision.detect import YoloOnnxDetector

    return YoloOnnxDetector(
        settings.model.active, model_version_name=Path(settings.model.active).stem
    )


class LiveReporter:
    """The side effects a live worker owns, kept out of the pipeline itself."""

    def __init__(self, settings: Settings, factory, camera: Camera) -> None:
        self._factory = factory
        self._redis = make_redis(settings.redis_url)
        self._camera_id = camera.id
        self._area_id = camera.area_id
        self._quality = settings.stream_out.jpeg_quality
        self._last_beat = 0.0
        self._status = camera.status

    def on_frame(self, observation, frame_image) -> None:  # noqa: ANN001
        """Publish the annotated frame, the observation, and the heartbeat."""
        self._publish_frame(frame_image)
        self._publish_observation(observation)
        now = time.time()
        if now - self._last_beat >= BEAT_INTERVAL_S:
            self._last_beat = now
            beat(self._redis, SERVICE, self._camera_id)
            self._safe(lambda: self._redis.set(live_lag_key(self._camera_id), str(now), ex=30))

    def _publish_frame(self, image) -> None:  # noqa: ANN001
        import cv2

        ok, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality])
        if not ok:
            return
        self._safe(lambda: self._redis.set(frames_key(self._camera_id), buffer.tobytes(), ex=10))

    def _publish_observation(self, observation) -> None:  # noqa: ANN001
        if self._area_id is None:
            return
        vehicles = [
            {
                "track_id": vehicle.track_id,
                "bbox": list(vehicle.bbox),
            }
            for vehicle in observation.vehicles
        ]
        payload = json.dumps(
            {
                "camera_id": self._camera_id,
                "ts": observation.ts,
                "healthy": self._status == "OK",
                "vehicles": vehicles,
                # BR-11: a sack actually inside a vehicle is what starts a session.
                # Parking alone must not, so this is the FSM's own membership flag
                # rather than "a vehicle is present".
                "load_activity": any(
                    getattr(sack, "flags", {}).get("inside") for sack in observation.sacks
                ),
                "sacks_inside": {
                    str(sack.track_id): str(getattr(sack, "vehicle_key", "") or "")
                    for sack in observation.sacks
                    if getattr(sack, "flags", {}).get("inside")
                },
            }
        )
        self._safe(
            lambda: self._redis.publish(OBSERVATION_CHANNEL.format(area_id=self._area_id), payload)
        )
        self._safe(lambda: self._redis.publish(observations_channel(self._area_id), payload))

    def persist_last_frame_ts(self, camera_id: int, ts: float) -> None:
        """FS-1101's durable marker. Without it recovery cannot size a gap."""
        from sqlalchemy.dialects.postgresql import insert

        key = LAST_FRAME_KEY.format(camera_id=camera_id)
        try:
            with self._factory() as db:
                statement = insert(SystemState).values(key=key, value={"ts": ts})
                db.execute(
                    statement.on_conflict_do_update(
                        index_elements=[SystemState.key], set_={"value": {"ts": ts}}
                    )
                )
                db.commit()
        except Exception as exc:  # noqa: BLE001 - a marker write must not stop counting
            log.warning("last_frame_ts_write_failed", camera_id=camera_id, error=str(exc))

    def set_status(self, status: str) -> None:
        """Write `Camera.status`, which nothing else writes.

        Without this the dashboard shows a green dot for a camera that has been
        unplugged since Tuesday — the archetype of a system that looks healthy while
        counting nothing.
        """
        if status == self._status:
            return
        self._status = status
        try:
            with self._factory() as db:
                row = db.get(Camera, self._camera_id)
                if row is not None:
                    row.status = status
                    db.commit()
            self._safe(
                lambda: self._redis.publish(
                    "ws:cameras",
                    json.dumps({"t": "camera", "camera_id": self._camera_id, "status": status}),
                )
            )
            log.info("camera_status_changed", camera_id=self._camera_id, status=status)
        except Exception as exc:  # noqa: BLE001
            log.warning("camera_status_write_failed", camera_id=self._camera_id, error=str(exc))

    @staticmethod
    def _safe(call) -> None:  # noqa: ANN001
        try:
            call()
        except Exception as exc:  # noqa: BLE001 - publishing is best-effort
            log.debug("publish_failed", error=str(exc))


def run(camera_id: int) -> None:  # pragma: no cover - the loop is a process entry point
    """Run one camera until the process is stopped."""
    configure_logging(f"{SERVICE}-{camera_id}")
    settings = load_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    with factory() as db:
        camera = db.get(Camera, camera_id)
        if camera is None:
            log.error("camera_missing", camera_id=camera_id)
            return
        db.expunge(camera)

    reporter = LiveReporter(settings, factory, camera)
    pipeline = build_pipeline(settings, factory, camera, session_id=0)
    pipeline.on_frame = reporter.on_frame
    pipeline.persist_last_frame_ts = reporter.persist_last_frame_ts
    pipeline.last_frame_ts_interval_s = LAST_FRAME_INTERVAL_S
    pipeline.on_alert = lambda code, message, ts: reporter.set_status(
        "OFFLINE" if code == "CAMERA_OFFLINE" else "POOR_VIEW"
    )

    log.info("camera_worker_started", camera_id=camera_id, primary=camera.is_primary)
    reporter.set_status("OK")
    try:
        pipeline.run()
    finally:
        # The worker is stopping, so the camera is no longer being watched. Saying so
        # is the whole point: a stale OK is what this module exists to prevent.
        reporter.set_status("OFFLINE")
        log.warning("camera_worker_stopped", camera_id=camera_id)


if __name__ == "__main__":  # pragma: no cover
    import sys

    run(int(sys.argv[1]))
