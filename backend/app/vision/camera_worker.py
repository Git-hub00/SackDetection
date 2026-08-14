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
from app.services.events import CommitSink, EventCommitter
from app.services.recovery import LAST_FRAME_KEY
from app.services.session_manager import ASSIGNMENT_CHANNEL, OBSERVATION_CHANNEL

log = structlog.get_logger("camera-worker")

SERVICE = "camera-worker"
#: No session assigned yet. Sessions are BIGSERIAL from 1, so 0 is never valid.
NO_SESSION = 0
#: The one `TrackedObject.zones` key that is not a vehicle (see `_with_zones`).
LOADING_ZONE_KEY = "loading"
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
        # FS-501 enforced structurally, and gated on having a session to commit to.
        sink=SessionGatedSink(EventCommitter(factory, make_redis(settings.redis_url)))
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


def _durable_counters(factory, session_id: int) -> tuple[int, int]:  # noqa: ANN001
    """(loaded, removed) as stored, so the overlay does not restart from zero."""
    from sqlalchemy import select

    from app.models import SessionRow

    try:
        with factory() as db:
            row = db.execute(
                select(SessionRow.loaded_count, SessionRow.removed_count).where(
                    SessionRow.id == session_id
                )
            ).one_or_none()
    except Exception as exc:  # noqa: BLE001 - a display detail must not stop counting
        log.warning("opening_counters_read_failed", session_id=session_id, error=str(exc))
        return (0, 0)
    return (int(row.loaded_count), int(row.removed_count)) if row else (0, 0)


def _detector(settings: Settings):  # noqa: ANN202
    from app.vision.detect import YoloOnnxDetector

    return YoloOnnxDetector(
        settings.model.active, model_version_name=Path(settings.model.active).stem
    )


class SessionGatedSink(CommitSink):
    """Commits only while a session is actually assigned to this camera's area.

    The worker starts before the session manager has told it anything, and
    `count_events.session_id` is a foreign key — so a placeholder id would make every
    commit fail with a ForeignKeyViolation, exactly as `camera_id = 0` did. Declining
    is the correct answer: no session means no load is in progress, and FS-404's
    ghost registration covers sacks already inside when one opens.

    Answers ``shadow`` rather than ``failed``: nothing durable happened and nothing
    should be retried, which is precisely what that status means. ``failed`` would
    grow the retry queue with events that can never land.
    """

    def __init__(self, inner) -> None:  # noqa: ANN001
        self._inner = inner
        self.session_id: int = NO_SESSION
        self._warned = False

    @property
    def commits_events(self) -> bool:
        """Whether this sink is committing *now*.

        A pinned class attribute was wrong in both directions: the pipeline reads
        this to decide whether the burned-in "count not durable" banner applies, so
        a constant False on a committing primary camera suppressed the one on-video
        warning that a displayed count is not stored.
        """
        return self.session_id != NO_SESSION

    def commit(self, draft):  # noqa: ANN001, ANN201
        from dataclasses import replace as _replace

        from app.services.events import CommitResult

        if self.session_id == NO_SESSION:
            if not self._warned:
                self._warned = True
                # Once, loudly: a camera counting into nowhere is worth a log line,
                # but not one per frame.
                log.warning(
                    "commit_declined_no_session",
                    camera_id=draft.camera_id,
                    reason="no session assigned to this area yet",
                )
            return CommitResult(status="shadow")
        self._warned = False
        # The draft is built by the pipeline from its own session_id, which the
        # assignment listener keeps in step; re-stamping here means a stale pipeline
        # field can never outvote the assignment.
        return self._inner.commit(_replace(draft, session_id=self.session_id))


class AssignmentListener:
    """Follows `session:assign` so the worker commits against the right session.

    Polled from the frame loop rather than run on its own thread: the pipeline is
    single-threaded by design, and a session id changing underneath a commit is the
    kind of race that produces a count on the wrong session.
    """

    def __init__(self, client, area_id: int | None) -> None:  # noqa: ANN001
        self._area_id = area_id
        self._pubsub = None
        if area_id is None:
            return
        try:
            self._pubsub = client.pubsub(ignore_subscribe_messages=True)
            self._pubsub.subscribe(ASSIGNMENT_CHANNEL)
        except Exception as exc:  # noqa: BLE001 - no assignments means no commits
            log.error("assignment_subscribe_failed", area_id=area_id, error=str(exc))
            self._pubsub = None

    def current(self, factory) -> int:  # noqa: ANN001
        """The session open for this area right now, read from the database.

        Pub/sub has no replay and the manager only publishes on *change*, so a worker
        restarted mid-load would otherwise wait for the next transition — silently
        counting nothing for the rest of that truck while its FSM advanced, spending
        those tracks forever. Supervisor restarts are routine, so this is the normal
        case rather than an edge one.
        """
        if self._area_id is None:
            return NO_SESSION
        from sqlalchemy import select

        from app.models import SessionRow

        try:
            with factory() as db:
                found = db.execute(
                    select(SessionRow.id)
                    .where(
                        SessionRow.area_id == self._area_id,
                        SessionRow.type == "LIVE",
                        SessionRow.status.in_(("ACTIVE", "DEPARTING")),
                    )
                    .order_by(SessionRow.started_at.desc())
                    .limit(1)
                ).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001 - unknown means decline, which is safe
            log.error("assignment_read_failed", area_id=self._area_id, error=str(exc))
            return NO_SESSION
        return int(found) if found else NO_SESSION

    def poll(self) -> int | None:
        """The newest session id for this area, or None if nothing changed."""
        if self._pubsub is None:
            return None
        newest: int | None = None
        try:
            while True:
                message = self._pubsub.get_message(timeout=0)
                if not message:
                    break
                if message.get("type") != "message":
                    continue
                payload = json.loads(message["data"])
                if int(payload.get("area_id", -1)) != self._area_id:
                    continue
                # None (no open session) is meaningful and must reach the sink, so it
                # is mapped to NO_SESSION rather than ignored.
                newest = int(payload.get("session_id") or NO_SESSION)
        except Exception as exc:  # noqa: BLE001 - a bad frame must not stop counting
            log.warning("assignment_poll_failed", error=str(exc))
        return newest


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
        """Publish the annotated frame, the observation, and the heartbeat.

        A delivered frame is also the evidence that clears a transient bad status.
        Without this there is no path from POOR_VIEW/OFFLINE back to OK, so one bad
        moment marks the camera degraded for the rest of the process's life.
        """
        if self._status != "OK":
            self.set_status("OK")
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
            {"track_id": vehicle.track_id, "bbox": list(vehicle.bbox)}
            for vehicle in observation.vehicles
        ]
        # `TrackedObject.zones` — NOT `flags`. An earlier version read a `flags`
        # attribute that does not exist, so `load_activity` was always False, no
        # session ever opened, no assignment was ever published, and the gate declined
        # every commit: cameras decoded, dots were green, `count_events` stayed empty.
        # Every key except "loading" is a vehicle_key (see `_with_zones`).
        inside = {
            sack.track_id: key
            for sack in observation.sacks
            for key, is_inside in sack.zones.items()
            if is_inside and key != LOADING_ZONE_KEY
        }
        payload = json.dumps(
            {
                "camera_id": self._camera_id,
                "ts": observation.ts,
                "healthy": self._status == "OK",
                "vehicles": vehicles,
                # BR-11: a sack actually inside a vehicle is what starts a session.
                # Parking alone must not, which is why this is zone membership rather
                # than "a vehicle is present".
                "load_activity": bool(inside),
                "sacks_inside": {str(track): key for track, key in inside.items()},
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

    #: Worker-level alert codes that describe the CAMERA's state, and the status each
    #: implies. Anything else — SYSTEM in particular — says nothing about the view.
    STATUS_FROM_ALERT = {"CAMERA_OFFLINE": "OFFLINE", "POOR_VIEW": "POOR_VIEW"}

    def on_alert(self, code: str, message: str, ts: float) -> None:
        """Map a worker alert to a camera status, and only when it means one.

        An earlier version mapped *everything* that was not CAMERA_OFFLINE to
        POOR_VIEW with no path back. A declined commit raises SYSTEM, so the first
        frame before a session opened pinned a healthy camera to POOR_VIEW
        permanently: a false banner, the live tile replaced by a frozen-frame box,
        `healthy: False` in every observation, and — because the coordinator stops
        believing an unhealthy camera's reports — sessions that never finalise.
        """
        status = self.STATUS_FROM_ALERT.get(code)
        if status is None:
            log.warning("worker_alert", code=code, message=message, camera_id=self._camera_id)
            return
        self.set_status(status)

    def clear_status(self) -> None:
        """Back to OK once frames are flowing again — the path that did not exist."""
        self.set_status("OK")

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
    pipeline = build_pipeline(settings, factory, camera, session_id=NO_SESSION)
    gate = pipeline.sink if isinstance(pipeline.sink, SessionGatedSink) else None
    assignments = AssignmentListener(make_redis(settings.redis_url), camera.area_id)
    # Adopt whatever is already open BEFORE the first frame, so a restart mid-load
    # keeps counting instead of waiting for the next transition.
    opening = assignments.current(factory)
    pipeline.session_id = opening
    if gate is not None:
        gate.session_id = opening
    if opening != NO_SESSION:
        # Seed the burned-in NET from the durable counters. `opening_counters` exists
        # for exactly this and was unset, so a worker restarted mid-load drew NET 0
        # over the video until it happened to commit something — and that video is
        # the evidence an operator shows at the gate.
        pipeline.opening_counters = _durable_counters(factory, opening)
        log.info(
            "adopted_open_session",
            camera_id=camera_id,
            session_id=opening,
            opening_counters=pipeline.opening_counters,
        )

    def on_frame(observation, image) -> None:  # noqa: ANN001
        assigned = assignments.poll()
        if assigned is not None:
            pipeline.session_id = assigned
            if gate is not None:
                gate.session_id = assigned
            log.info("session_assigned", camera_id=camera_id, session_id=assigned)
        reporter.on_frame(observation, image)

    pipeline.on_frame = on_frame
    pipeline.persist_last_frame_ts = reporter.persist_last_frame_ts
    pipeline.last_frame_ts_interval_s = LAST_FRAME_INTERVAL_S
    pipeline.on_alert = reporter.on_alert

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
