"""Session manager loop — connects camera observations to the session lifecycle.

`SessionCoordinator` is pure: it takes `CameraReport`s and returns decisions. This
module is the impure half — it collects reports from the camera workers over Redis,
drives one coordinator per loading area, and persists what comes back.

The seam matters. Keeping the lifecycle rules pure is what let them be tested
against 101 cases without a database or a camera, and this loop is deliberately
thin so that nothing decision-shaped lives here where it would be untested.

Three things this loop is responsible for and the coordinator cannot be:

* **Ticking on wall time.** A vehicle that has left produces no reports at all, so
  nothing would ever conclude it had gone if the coordinator were only driven by
  incoming observations. DR-104: identity and dwell use media time, but "has five
  seconds of real time passed with no vehicle" is a wall-clock question.
* **Telling the camera workers which session to commit against.** A worker holds a
  session id; when a session opens, closes or is reassigned, the workers have to be
  told, or they keep committing counts against a session that has been finalised.
* **Surviving a restart.** The coordinator's in-memory state is rebuilt from the
  open sessions in the database, so a manager restart mid-load does not orphan the
  session or open a second one for the same vehicle.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import structlog

from app.services.sessions import (
    CameraReport,
    SessionCoordinator,
    SessionParams,
    TickResult,
    VehicleSighting,
    VehicleSignature,
)

log = structlog.get_logger("session-manager")

#: Camera workers publish one of these per processed frame.
OBSERVATION_CHANNEL = "obs:area:{area_id}"
#: Session assignments the camera workers subscribe to.
ASSIGNMENT_CHANNEL = "session:assign"
WS_SESSIONS_CHANNEL = "ws:sessions"

#: How often the coordinators are ticked when no observation arrives. Must be well
#: below t_vehicle_absent_s or a departure is noticed late.
TICK_INTERVAL_S = 1.0


class Publisher(Protocol):
    def publish(self, channel: str, message: bytes | str) -> object: ...


@dataclass(frozen=True)
class Assignment:
    """What a camera worker needs to know to commit correctly."""

    area_id: int
    session_id: int | None
    vehicle_label: str
    status: str
    primary_camera_id: int | None


def parse_observation(payload: str | bytes) -> CameraReport | None:
    """Decode one worker's frame report.

    Returns None for anything malformed rather than raising: one bad frame from one
    camera must not stop the session lifecycle for every area. The failure is logged
    so a persistently broken publisher is visible.
    """
    try:
        raw = json.loads(payload)
        return CameraReport(
            camera_id=int(raw["camera_id"]),
            ts=float(raw["ts"]),
            healthy=bool(raw["healthy"]),
            vehicles=[_sighting(entry) for entry in raw.get("vehicles", [])],
            load_activity=bool(raw.get("load_activity", False)),
            sacks_inside={
                int(track): str(vehicle)
                for track, vehicle in (raw.get("sacks_inside") or {}).items()
            },
        )
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        log.warning("observation_unparseable", error=str(exc))
        return None


def _sighting(entry: dict) -> VehicleSighting:
    box = [float(value) for value in entry["bbox"]]
    if len(box) != 4:
        raise ValueError(f"a vehicle bbox needs 4 values, got {len(box)}")
    signature = None
    raw = entry.get("signature")
    if raw:
        # Absent or empty is fine: FS-403 re-association simply cannot use appearance
        # for that sighting. Fabricating a signature would let two different trucks
        # match each other.
        signature = VehicleSignature(
            histogram=tuple(float(value) for value in raw.get("histogram", ())),
            area=float(raw.get("area", 0.0)),
        )
    return VehicleSighting(
        track_id=int(entry["track_id"]),
        bbox=(box[0], box[1], box[2], box[3]),
        signature=signature,
    )


class SessionManager:
    """One coordinator per area, plus the plumbing around them."""

    def __init__(
        self,
        *,
        params: SessionParams,
        store_factory,
        publisher: Publisher | None = None,
        timezone: str = "UTC",
    ) -> None:
        # `store_factory(area_id) -> SessionStore`. Passed in rather than built here
        # so the loop can be driven in tests against an in-memory store, which is
        # what keeps the lifecycle rules testable without a database.
        self._params = params
        self._store_factory = store_factory
        self._publisher = publisher
        self._timezone = timezone
        self._coordinators: dict[int, SessionCoordinator] = {}
        #: Last assignment published per area, so an unchanged state is not
        #: re-broadcast on every tick — the workers would churn on it.
        self._published: dict[int, Assignment] = {}

    def coordinator(self, area_id: int) -> SessionCoordinator:
        existing = self._coordinators.get(area_id)
        if existing is not None:
            return existing
        store = self._store_factory(area_id)
        created = SessionCoordinator(
            area_id=area_id,
            store=store,
            params=self._params,
            timezone=self._timezone,
        )
        self._adopt_open_session(created, store)
        self._coordinators[area_id] = created
        return created

    @staticmethod
    def _adopt_open_session(coordinator: SessionCoordinator, store) -> None:  # noqa: ANN001
        """Rebuild in-memory state from the session already open for this area.

        Without this, a manager restart mid-load starts from MONITORING, sees a truck
        being loaded, and opens a SECOND session for it: two ACTIVE rows for one
        vehicle, two partial counts, and nothing flagging either as incomplete. The
        durable row is the truth, so the coordinator adopts it.

        `load_area` is optional on the store protocol — an in-memory test store need
        not provide it — so its absence is tolerated rather than required.
        """
        loader = getattr(store, "load_area", None)
        if loader is None:
            return
        try:
            state = loader(coordinator.area_id)
        except Exception as exc:  # noqa: BLE001 - a failed read must not block start-up
            log.error("area_bootstrap_failed", area_id=coordinator.area_id, error=str(exc))
            return
        if state.primary_camera_id is not None:
            coordinator.primary_camera_id = state.primary_camera_id
        if state.open_session_id is None:
            return
        coordinator.session_id = state.open_session_id
        coordinator.vehicle_label = state.open_session_label
        coordinator.status = state.open_session_status or coordinator.status
        log.warning(
            "adopted_open_session",
            area_id=coordinator.area_id,
            session_id=state.open_session_id,
            status=coordinator.status,
        )

    def observe(self, area_id: int, report: CameraReport) -> TickResult:
        result = self.coordinator(area_id).observe(report)
        self._after(area_id, result)
        return result

    def tick(self, area_id: int, ts: float) -> TickResult:
        result = self.coordinator(area_id).tick(ts)
        self._after(area_id, result)
        return result

    def tick_all(self, ts: float) -> list[TickResult]:
        """Tick every area whose coordinator exists.

        A vehicle that has left produces no reports, so without this nothing would
        ever conclude it had gone and the session would stay ACTIVE forever.
        """
        return [self.tick(area_id, ts) for area_id in list(self._coordinators)]

    def _after(self, area_id: int, result: TickResult) -> None:
        """Publish the assignment and the live update when something changed."""
        coordinator = self.coordinator(area_id)
        assignment = Assignment(
            area_id=area_id,
            session_id=result.session_id,
            vehicle_label=coordinator.vehicle_label or "",
            status=result.status,
            primary_camera_id=coordinator.primary_camera_id,
        )
        if self._published.get(area_id) == assignment:
            return
        # SAC-92. Recorded as published ONLY IF THE PUBLISH SUCCEEDED. It used to be
        # recorded first, and `_publish` swallows its failure, so an assignment that
        # never left the process was cached as delivered — and because the check above
        # returns early on an unchanged assignment, it was never re-offered. Not on the
        # next tick, not when Redis came back. `session:assign` is the only thing that
        # tells a camera worker which load to commit against and pub/sub has no replay,
        # so one failed publish meant every commit for that whole load returned `shadow`:
        # counted by the FSM, thrown away, and nothing on any screen saying so.
        # Leaving it uncached costs a re-publish attempt per tick (once a second) while
        # Redis is down, and buys automatic recovery the moment it returns.
        delivered = self._publish(
            ASSIGNMENT_CHANNEL,
            {
                "t": "assign",
                "area_id": area_id,
                "session_id": assignment.session_id,
                "vehicle_label": assignment.vehicle_label,
                "status": assignment.status,
                "primary_camera_id": assignment.primary_camera_id,
            },
        )
        if delivered:
            self._published[area_id] = assignment
        if result.session_id is not None and (
            result.opened or result.completed or result.departing or result.reopened
        ):
            self._publish(
                WS_SESSIONS_CHANNEL,
                {
                    "t": "session",
                    "session_id": result.session_id,
                    "status": result.status,
                    "at": datetime.now(UTC).isoformat(),
                },
            )
        if result.opened or result.completed:
            log.info(
                "session_transition",
                area_id=area_id,
                session_id=result.session_id,
                status=result.status,
                opened=result.opened,
                completed=result.completed,
                reopened=result.reopened,
            )

    def _publish(self, channel: str, payload: dict) -> bool:
        """Send one message. True if it went out, so a caller can retry.

        SAC-92: this used to return None and its one caller cached the message as
        delivered before calling it, which turned a transient Redis outage into a whole
        load counted into nowhere. The failure is still swallowed — a publish failure
        must not stop the tick, because the lifecycle decision itself is already durable
        in Postgres — but it is no longer invisible to the caller.

        No publisher configured is NOT a failure: publishing is a no-op by design in that
        build, so there is nothing to retry and reporting False would re-attempt for ever.
        """
        if self._publisher is None:
            return True
        try:
            self._publisher.publish(channel, json.dumps(payload))
        except Exception as exc:  # noqa: BLE001 - the decision is already durable
            log.warning("publish_failed", channel=channel, error=str(exc))
            return False
        return True
