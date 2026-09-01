"""Session manager loop tests — the impure half of the lifecycle.

The lifecycle *rules* are tested in test_sessions.py against a pure coordinator.
What is tested here is the plumbing, and the failures it can cause:

* a malformed report from one camera must not stop the lifecycle for every area;
* the coordinator must be ticked on wall time, because a departed vehicle produces
  no reports and nothing would otherwise conclude it had gone;
* camera workers must be told which session to commit against, and told again when
  it changes — a worker holding a finalised session id keeps writing counts to it;
* an unchanged state must not be re-broadcast on every tick.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest

from app.services.session_manager import (
    ASSIGNMENT_CHANNEL,
    WS_SESSIONS_CHANNEL,
    SessionManager,
    parse_observation,
)
from app.services.sessions import (
    CameraReport,
    SessionNote,
    SessionParams,
    VehicleSighting,
)

T0 = 1_770_000_000.0


class MemoryStore:
    """An in-memory SessionStore. Keeps these tests free of a database."""

    def __init__(self) -> None:
        self.sessions: dict[int, dict] = {}
        self.notes: list[tuple[int, SessionNote]] = []
        self.alerts: list[tuple[Any, int | None]] = []
        self.gaps: list[tuple[int, Any, int | None]] = []
        self.primary: dict[int, int] = {}
        self._next_id = 1
        self._label = 0

    def allocate_vehicle_label(self, local_day: date) -> str:
        self._label += 1
        return f"Vehicle {self._label}"

    def open_session(self, spec: Any) -> int:
        session_id = self._next_id
        self._next_id += 1
        self.sessions[session_id] = {"spec": spec, "status": "ACTIVE"}
        return session_id

    def set_status(
        self,
        session_id: int,
        status: str,
        *,
        ended_at: Any = None,
        finalized_at: Any = None,
        clear_end: bool = False,
    ) -> None:
        self.sessions.setdefault(session_id, {})["status"] = status

    def append_note(self, session_id: int, note: SessionNote) -> None:
        self.notes.append((session_id, note))

    def raise_alert(self, alert: Any, session_id: int | None) -> None:
        self.alerts.append((alert, session_id))

    def set_primary_camera(self, area_id: int, camera_id: int) -> None:
        self.primary[area_id] = camera_id

    def record_gap(self, camera_id: int, window: Any, session_id: int | None) -> None:
        self.gaps.append((camera_id, window, session_id))

    def load_area(self, area_id: int) -> Any:
        """What the real SqlSessionStore returns — the state a restart must adopt."""
        from app.services.session_store import AreaBootstrap

        open_id = next(
            (
                sid
                for sid, row in self.sessions.items()
                if row.get("status") in ("ACTIVE", "DEPARTING")
                and getattr(row.get("spec"), "area_id", None) == area_id
            ),
            None,
        )
        return AreaBootstrap(
            area_id=area_id,
            camera_ids=(),
            primary_camera_id=self.primary.get(area_id),
            open_session_id=open_id,
            open_session_status=self.sessions[open_id]["status"] if open_id else None,
            open_session_label=getattr(self.sessions[open_id]["spec"], "vehicle_label", None)
            if open_id
            else None,
        )


class Spy:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        text = message if isinstance(message, str) else message.decode()
        self.published.append((channel, json.loads(text)))
        return None

    def on(self, channel: str) -> list[dict]:
        return [payload for name, payload in self.published if name == channel]


@pytest.fixture()
def manager() -> tuple[SessionManager, Spy, MemoryStore]:
    # ONE store shared by every area, because the real store is one database. Giving
    # each area its own would let two areas allocate session id 1 and vehicle label
    # "Vehicle 1" simultaneously — precisely what FS-401 forbids.
    store = MemoryStore()
    spy = Spy()
    return (
        SessionManager(params=SessionParams(), store_factory=lambda _area: store, publisher=spy),
        spy,
        store,
    )


def report(
    *, camera_id: int = 1, ts: float, vehicles: bool, load: bool = False, healthy: bool = True
) -> CameraReport:
    return CameraReport(
        camera_id=camera_id,
        ts=ts,
        healthy=healthy,
        vehicles=[VehicleSighting(track_id=9, bbox=(10.0, 20.0, 110.0, 120.0))] if vehicles else [],
        load_activity=load,
    )


# ── Parsing ────────────────────────────────────────────────────────────────


class TestParsing:
    def test_a_full_report_round_trips(self) -> None:
        payload = json.dumps(
            {
                "camera_id": 3,
                "ts": T0,
                "healthy": True,
                "vehicles": [
                    {
                        "track_id": 11,
                        "bbox": [1.0, 2.0, 3.0, 4.0],
                        "signature": {"histogram": [0.5, 0.5], "area": 1200.0},
                    }
                ],
                "load_activity": True,
                "sacks_inside": {"7": "vehicle-a"},
            }
        )
        parsed = parse_observation(payload)
        assert parsed is not None
        assert parsed.camera_id == 3
        assert parsed.load_activity is True
        assert parsed.sacks_inside == {7: "vehicle-a"}
        assert parsed.vehicles[0].track_id == 11
        assert parsed.vehicles[0].signature is not None
        assert parsed.vehicles[0].signature.area == pytest.approx(1200.0)

    def test_a_sighting_without_a_signature_is_accepted(self) -> None:
        """FS-403 then cannot use appearance for it, which is the honest outcome —
        fabricating a signature would let two different trucks match."""
        parsed = parse_observation(
            json.dumps(
                {
                    "camera_id": 1,
                    "ts": T0,
                    "healthy": True,
                    "vehicles": [{"track_id": 2, "bbox": [0, 0, 5, 5]}],
                }
            )
        )
        assert parsed is not None
        assert parsed.vehicles[0].signature is None

    @pytest.mark.parametrize(
        "payload",
        [
            "not json at all",
            "{}",
            json.dumps({"camera_id": "x", "ts": T0, "healthy": True}),
            json.dumps({"camera_id": 1, "ts": "soon", "healthy": True}),
            json.dumps({"camera_id": 1, "ts": T0, "healthy": True, "vehicles": [{"track_id": 1}]}),
            json.dumps(
                {
                    "camera_id": 1,
                    "ts": T0,
                    "healthy": True,
                    "vehicles": [{"track_id": 1, "bbox": [1, 2, 3]}],
                }
            ),
        ],
    )
    def test_malformed_reports_return_none_rather_than_raising(self, payload: str) -> None:
        """One bad frame from one camera must not stop the lifecycle everywhere."""
        assert parse_observation(payload) is None

    def test_a_short_bbox_is_refused_rather_than_padded(self) -> None:
        # A 3-value bbox padded to 4 would place a vehicle somewhere it is not, and
        # the session would open against the wrong geometry.
        assert (
            parse_observation(
                json.dumps(
                    {
                        "camera_id": 1,
                        "ts": T0,
                        "healthy": True,
                        "vehicles": [{"track_id": 1, "bbox": [1, 2, 3]}],
                    }
                )
            )
            is None
        )


# ── The loop ───────────────────────────────────────────────────────────────


class TestLoop:
    def test_a_vehicle_with_load_activity_opens_a_session(self, manager: Any) -> None:
        instance, _, store = manager
        result = instance.observe(1, report(ts=T0, vehicles=True, load=True))
        assert result.opened is True
        assert result.session_id is not None
        assert store.sessions[result.session_id]["status"] == "ACTIVE"

    def test_workers_are_told_which_session_to_commit_against(self, manager: Any) -> None:
        instance, spy, _ = manager
        result = instance.observe(1, report(ts=T0, vehicles=True, load=True))

        assignments = spy.on(ASSIGNMENT_CHANNEL)
        assert assignments, "a worker with no assignment cannot commit anything"
        assert assignments[-1]["session_id"] == result.session_id
        assert assignments[-1]["area_id"] == 1

    def test_an_unchanged_state_is_not_rebroadcast(self, manager: Any) -> None:
        instance, spy, _ = manager
        instance.observe(1, report(ts=T0, vehicles=True, load=True))
        before = len(spy.on(ASSIGNMENT_CHANNEL))
        for step in range(1, 4):
            instance.observe(1, report(ts=T0 + step * 0.5, vehicles=True, load=True))
        # Re-publishing every frame would have the workers churning on a value that
        # never changed.
        assert len(spy.on(ASSIGNMENT_CHANNEL)) == before

    def test_a_departed_vehicle_is_noticed_by_ticking_not_by_reports(self, manager: Any) -> None:
        """A vehicle that has left produces no reports at all.

        Without a wall-clock tick nothing would ever conclude it had gone, and the
        session would stay ACTIVE — with its count never finalised — indefinitely.
        """
        instance, spy, _ = manager
        opened = instance.observe(1, report(ts=T0, vehicles=True, load=True))
        assert opened.session_id is not None

        # The camera keeps reporting, now with no vehicle.
        instance.observe(1, report(ts=T0 + 1.0, vehicles=False))
        results = [instance.tick(1, T0 + seconds) for seconds in (2.0, 6.0, 12.0, 20.0, 30.0, 40.0)]

        assert any(result.departing for result in results), "departure must be detected"
        assert any(result.completed for result in results), "and then finalised"

    def test_tick_all_covers_every_known_area(self, manager: Any) -> None:
        instance, _, _ = manager
        instance.observe(1, report(camera_id=1, ts=T0, vehicles=True, load=True))
        instance.observe(2, report(camera_id=2, ts=T0, vehicles=True, load=True))
        assert len(instance.tick_all(T0 + 1.0)) == 2

    def test_two_areas_get_distinct_sessions_and_labels(self, manager: Any) -> None:
        """FS-401: two areas allocating in the same instant must not collide."""
        instance, _, store = manager
        first = instance.observe(1, report(camera_id=1, ts=T0, vehicles=True, load=True))
        second = instance.observe(2, report(camera_id=2, ts=T0, vehicles=True, load=True))
        assert first.session_id != second.session_id
        labels = {
            store.sessions[sid]["spec"].vehicle_label
            for sid in (first.session_id, second.session_id)
        }
        assert len(labels) == 2, f"labels collided: {labels}"
        # And each area keeps its own coordinator, so one truck's state cannot leak.
        assert instance.coordinator(1) is not instance.coordinator(2)

    def test_a_session_transition_is_published_for_the_dashboard(self, manager: Any) -> None:
        instance, spy, _ = manager
        instance.observe(1, report(ts=T0, vehicles=True, load=True))
        events = spy.on(WS_SESSIONS_CHANNEL)
        assert events, "the Live screen learns about a new session from this"
        assert events[-1]["t"] == "session"

    def test_a_publish_failure_does_not_break_the_lifecycle(self) -> None:
        class Broken:
            def publish(self, channel: str, message: bytes | str) -> object:
                raise RuntimeError("redis down")

        store = MemoryStore()
        instance = SessionManager(
            params=SessionParams(), store_factory=lambda _area: store, publisher=Broken()
        )
        result = instance.observe(1, report(ts=T0, vehicles=True, load=True))
        # The decision is already durable in the store; only the notification failed.
        assert result.opened is True
        assert store.sessions[result.session_id]["status"] == "ACTIVE"

    def test_the_manager_works_without_a_publisher(self) -> None:
        store = MemoryStore()
        instance = SessionManager(params=SessionParams(), store_factory=lambda _area: store)
        assert instance.observe(1, report(ts=T0, vehicles=True, load=True)).opened is True

    def test_a_restart_adopts_the_open_session_instead_of_opening_a_second(self) -> None:
        """Two ACTIVE rows for one truck, two partial counts, neither flagged.

        A manager restart mid-load starts from MONITORING. Without adopting the
        durable row it sees a truck being loaded and opens a NEW session for it.
        """
        store = MemoryStore()
        first = SessionManager(
            params=SessionParams(), store_factory=lambda _area: store, publisher=Spy()
        )
        opened = first.observe(1, report(ts=T0, vehicles=True, load=True))
        assert opened.session_id is not None

        # A fresh manager over the same database — i.e. the process restarted.
        second = SessionManager(
            params=SessionParams(), store_factory=lambda _area: store, publisher=Spy()
        )
        after = second.observe(1, report(ts=T0 + 2.0, vehicles=True, load=True))

        assert after.session_id == opened.session_id, "the open session must be adopted"
        assert after.opened is False, "no second session for the same truck"
        assert len(store.sessions) == 1

    def test_a_restart_with_nothing_open_starts_clean(self) -> None:
        store = MemoryStore()
        SessionManager(params=SessionParams(), store_factory=lambda _area: store).coordinator(1)
        assert store.sessions == {}

    def test_a_bootstrap_failure_does_not_block_start_up(self) -> None:
        """A database hiccup at start-up must not stop the lifecycle entirely."""

        class Broken(MemoryStore):
            def load_area(self, area_id: int) -> Any:
                raise RuntimeError("database unavailable")

        instance = SessionManager(params=SessionParams(), store_factory=lambda _area: Broken())
        assert instance.coordinator(1) is not None

    def test_the_coordinator_is_reused_per_area(self, manager: Any) -> None:
        instance, _, _ = manager
        assert instance.coordinator(5) is instance.coordinator(5)


class TestAMissedAssignmentIsReOfferedNotLost:
    """SAC-92: one failed publish cost every count of a whole load.

    `session:assign` is the only thing that tells a running camera worker which load to
    commit against, it is Redis pub/sub, and pub/sub has no replay. The manager recorded
    the assignment in `_published` BEFORE attempting to send it, and `_publish` swallows
    its failure — so a transition that never left the process was cached as delivered.
    Because `_after` returns early on an unchanged assignment, it was then never
    re-offered: not on the next tick, and not when Redis came back.

    Downstream, `SessionGatedSink.session_id` stayed at `NO_SESSION` and every commit for
    that load returned `shadow` — computed by the FSM and thrown away. `shadow` is the
    status a non-primary camera returns when declining *by design*, so it raises no alert,
    and the "count not durable" overlay is suppressed while commits are disabled. The load
    read ACTIVE at `0 sacks so far`, which is exactly what an unloaded truck reads.

    A wrong count for a whole load with nothing anywhere saying so.
    """

    class Flaky:
        """A publisher that fails until told to work — a Redis outage that then ends."""

        def __init__(self) -> None:
            self.up = False
            self.published: list[tuple[str, dict]] = []

        def publish(self, channel: str, message: bytes | str) -> object:
            if not self.up:
                raise RuntimeError("redis down")
            text = message if isinstance(message, str) else message.decode()
            self.published.append((channel, json.loads(text)))
            return None

        def assigns(self) -> list[dict]:
            return [p for name, p in self.published if name == ASSIGNMENT_CHANNEL]

    def test_the_assignment_is_re_sent_once_redis_returns(self) -> None:
        store = MemoryStore()
        publisher = self.Flaky()
        instance = SessionManager(
            params=SessionParams(), store_factory=lambda _area: store, publisher=publisher
        )

        opened = instance.observe(1, report(ts=T0, vehicles=True, load=True))
        assert opened.session_id is not None
        assert publisher.assigns() == [], "the outage means nothing went out"

        # Redis comes back. No new lifecycle transition happens — the load simply
        # continues — so the ONLY thing that can deliver the assignment now is the
        # manager re-offering the one it failed to send.
        publisher.up = True
        instance.observe(1, report(ts=T0 + 1.0, vehicles=True, load=True))

        assigns = publisher.assigns()
        assert assigns, "the missed assignment must be re-offered, not cached as sent"
        assert assigns[-1]["session_id"] == opened.session_id
        assert assigns[-1]["area_id"] == 1

    def test_a_failed_publish_is_not_recorded_as_published(self) -> None:
        """The precise defect, asserted on the cache itself: `_published` must not hold a
        transition that never went out, because the early return keys off it."""
        store = MemoryStore()
        publisher = self.Flaky()
        instance = SessionManager(
            params=SessionParams(), store_factory=lambda _area: store, publisher=publisher
        )
        instance.observe(1, report(ts=T0, vehicles=True, load=True))
        assert instance._published.get(1) is None

    def test_a_delivered_assignment_is_still_only_sent_once(self) -> None:
        """The guard against fixing this by simply re-broadcasting every tick. An
        unchanged assignment re-sent on every tick is its own bug — the module docstring
        names it."""
        store = MemoryStore()
        publisher = self.Flaky()
        publisher.up = True
        instance = SessionManager(
            params=SessionParams(), store_factory=lambda _area: store, publisher=publisher
        )
        instance.observe(1, report(ts=T0, vehicles=True, load=True))
        first = len(publisher.assigns())
        assert first == 1
        for step in range(1, 4):
            instance.observe(1, report(ts=T0 + step, vehicles=True, load=True))
        assert len(publisher.assigns()) == first, "an unchanged assignment must not repeat"

    def test_no_publisher_configured_does_not_retry_for_ever(self) -> None:
        """A build with no publisher publishes nothing by design, so there is nothing to
        retry — it must still record the assignment or it would re-attempt every tick."""
        store = MemoryStore()
        instance = SessionManager(params=SessionParams(), store_factory=lambda _area: store)
        opened = instance.observe(1, report(ts=T0, vehicles=True, load=True))
        assert instance._published.get(1) is not None
        assert instance._published[1].session_id == opened.session_id
