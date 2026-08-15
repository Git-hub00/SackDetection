"""SAC-13: the durable half of the session lifecycle, against real PostgreSQL.

These tests exist because the two operations that could lose data do so only
under concurrency, which an in-memory double cannot exhibit: label allocation
(two areas must never receive the same ``Vehicle N``) and note appending (a
concurrent write must not overwrite the note that explains why a count is
unreliable). Both are asserted here against the migrated schema, with real
parallel connections.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.db import make_session_factory
from app.models import Alert, Camera, Gap, LoadingArea, SessionRow, SystemState
from app.services.session_store import VEHICLE_LABEL_COUNTER_PREFIX, SqlSessionStore
from app.services.sessions import (
    ACTIVE,
    COMPLETED,
    DEPARTING,
    BlindWindow,
    OpenSessionSpec,
    SessionAlert,
    SessionNote,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

DAY = date(2026, 8, 14)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


@pytest.fixture()
def store(factory: Any) -> SqlSessionStore:
    return SqlSessionStore(factory)


def make_area(
    factory: Any, cameras: int = 2, primary_index: int | None = 0
) -> tuple[int, list[int]]:
    with factory() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        ids = []
        for index in range(cameras):
            camera = Camera(
                name=f"Cam {uuid4().hex[:6]}",
                area_id=area.id,
                stream_url="rtsp://fixture",
                is_primary=(primary_index is not None and index == primary_index),
                status="OK",
            )
            db.add(camera)
            db.flush()
            ids.append(camera.id)
        db.commit()
        return area.id, ids


def open_one(store: SqlSessionStore, area_id: int, label: str = "Vehicle 1") -> int:
    return store.open_session(
        OpenSessionSpec(
            area_id=area_id,
            vehicle_label=label,
            started_at=datetime(2026, 8, 14, 9, 0, tzinfo=UTC),
            mode="AUTO",
            preexisting_sacks=False,
        )
    )


class TestVehicleLabels:
    def test_labels_start_at_one_and_increment(self, store: SqlSessionStore) -> None:
        day = date(2026, 1, 1)
        assert store.allocate_vehicle_label(day) == "Vehicle 1"
        assert store.allocate_vehicle_label(day) == "Vehicle 2"
        assert store.allocate_vehicle_label(day) == "Vehicle 3"

    def test_each_day_has_its_own_counter(self, store: SqlSessionStore) -> None:
        """FS-401 — labels reset daily without a scheduled job."""
        assert store.allocate_vehicle_label(date(2026, 2, 1)) == "Vehicle 1"
        assert store.allocate_vehicle_label(date(2026, 2, 1)) == "Vehicle 2"
        assert store.allocate_vehicle_label(date(2026, 2, 2)) == "Vehicle 1"

    def test_the_counter_is_stored_under_a_dated_key(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        store.allocate_vehicle_label(date(2026, 3, 3))
        with factory() as db:
            row = db.get(SystemState, f"{VEHICLE_LABEL_COUNTER_PREFIX}2026-03-03")
        assert row is not None and row.value == {"n": 1}
        assert row.updated_at is not None

    def test_concurrent_allocation_never_hands_out_the_same_label(self, factory: Any) -> None:
        """A read-then-write would give two areas the same Vehicle N.

        Sixteen real connections allocate at once; every label must be distinct
        and the set must be exactly 1..16 with no gaps.
        """
        store = SqlSessionStore(factory)
        day = date(2026, 4, 4)
        with ThreadPoolExecutor(max_workers=16) as pool:
            labels = list(pool.map(lambda _: store.allocate_vehicle_label(day), range(16)))
        assert len(set(labels)) == 16, f"duplicate labels: {sorted(labels)}"
        numbers = sorted(int(label.split()[1]) for label in labels)
        assert numbers == list(range(1, 17))

    def test_a_malformed_counter_value_is_recovered_not_crashed(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        day = date(2026, 5, 5)
        with factory() as db:
            db.add(SystemState(key=f"{VEHICLE_LABEL_COUNTER_PREFIX}{day.isoformat()}", value={}))
            db.commit()
        assert store.allocate_vehicle_label(day) == "Vehicle 1"


class TestSessionRows:
    def test_open_session_writes_an_active_live_row(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory)
        session_id = store.open_session(
            OpenSessionSpec(
                area_id=area_id,
                vehicle_label="Vehicle 7",
                started_at=datetime(2026, 8, 14, 9, 30, tzinfo=UTC),
                mode="MANUAL",
                preexisting_sacks=True,
            )
        )
        with factory() as db:
            row = db.get(SessionRow, session_id)
        assert row is not None
        assert (row.type, row.status, row.mode) == ("LIVE", ACTIVE, "MANUAL")
        assert row.vehicle_label == "Vehicle 7"
        assert row.preexisting_sacks is True
        assert (row.loaded_count, row.removed_count, row.net_count) == (0, 0, 0)
        assert row.notes == []
        assert row.ended_at is None and row.finalized_at is None

    def test_status_transitions_record_their_timestamps(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)
        departed = datetime(2026, 8, 14, 10, 0, tzinfo=UTC)
        store.set_status(session_id, DEPARTING, ended_at=departed)
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.status == DEPARTING
            assert row.ended_at == departed and row.finalized_at is None
        finalized = datetime(2026, 8, 14, 10, 0, 15, tzinfo=UTC)
        store.set_status(session_id, COMPLETED, ended_at=departed, finalized_at=finalized)
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.status == COMPLETED
            assert row.finalized_at == finalized

    def test_reopening_clears_the_stale_end_timestamps(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """FS-403 — a reopened session must not render as finished in History."""
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)
        store.set_status(
            session_id,
            COMPLETED,
            ended_at=datetime(2026, 8, 14, 10, 0, tzinfo=UTC),
            finalized_at=datetime(2026, 8, 14, 10, 0, 15, tzinfo=UTC),
        )
        store.set_status(session_id, ACTIVE, clear_end=True)
        with factory() as db:
            row = db.get(SessionRow, session_id)
        assert row is not None and row.status == ACTIVE
        assert row.ended_at is None and row.finalized_at is None

    def test_net_count_is_computed_by_the_database(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            row.loaded_count, row.removed_count = 9, 2
            db.commit()
        with factory() as db:
            assert db.get(SessionRow, session_id).net_count == 7  # type: ignore[union-attr]


class TestNotes:
    def test_notes_append_in_order_with_their_kind_and_time(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)
        store.append_note(session_id, SessionNote("VEHICLE_RETURNED", "came back", 1_786_000_000.0))
        store.append_note(session_id, SessionNote("HANDOVER", "promoted camera 2", 1_786_000_060.0))
        with factory() as db:
            notes = db.get(SessionRow, session_id).notes  # type: ignore[union-attr]
        assert [n["kind"] for n in notes] == ["VEHICLE_RETURNED", "HANDOVER"]
        assert notes[0]["message"] == "came back"
        assert notes[0]["at"].startswith("2026-")

    def test_concurrent_notes_are_all_kept(self, factory: Any) -> None:
        """A read-modify-write drops notes — including "count may be incomplete"."""
        store = SqlSessionStore(factory)
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)

        def write(index: int) -> None:
            store.append_note(session_id, SessionNote("BLIND_WINDOW", f"note {index}", 1.0))

        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(write, range(24)))
        with factory() as db:
            notes = db.get(SessionRow, session_id).notes  # type: ignore[union-attr]
        assert len(notes) == 24, f"only {len(notes)} of 24 notes survived"
        assert {n["message"] for n in notes} == {f"note {i}" for i in range(24)}


class TestAlerts:
    def test_an_alert_is_written_against_the_session(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, camera_ids = make_area(factory)
        session_id = open_one(store, area_id)
        store.raise_alert(
            SessionAlert(
                code="UNCERTAIN_HANDOVER",
                severity="orange",
                message="counting moved camera",
                ts=1_786_000_000.0,
                camera_id=camera_ids[1],
            ),
            session_id,
        )
        with factory() as db:
            row = db.execute(select(Alert).where(Alert.session_id == session_id)).scalar_one()
        assert row.code == "UNCERTAIN_HANDOVER"
        assert row.severity == "orange"
        assert row.camera_id == camera_ids[1]
        assert row.reviewed_at is None, "it must land in the FS-604 review queue"
        assert row.started_at.year == 2026

    def test_an_alert_with_no_session_is_still_recorded(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """An area-level doubt before any session exists must not be dropped."""
        before = _alert_count(factory)
        store.raise_alert(
            SessionAlert(
                code="UNCERTAIN_ASSIGNMENT",
                severity="orange",
                message="could not match a returning vehicle",
                ts=1_786_000_000.0,
            ),
            None,
        )
        assert _alert_count(factory) == before + 1


def _alert_count(factory: Any) -> int:
    with factory() as db:
        return int(db.execute(select(sa.func.count()).select_from(Alert)).scalar_one())


class TestPrimaryCamera:
    def test_promotion_leaves_exactly_one_primary(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """FS-501 is a data invariant: two primaries double-count every sack."""
        area_id, camera_ids = make_area(factory, cameras=3, primary_index=0)
        store.set_primary_camera(area_id, camera_ids[2])
        with factory() as db:
            flags = db.execute(
                select(Camera.id, Camera.is_primary).where(Camera.area_id == area_id)
            ).all()
        primaries = [row.id for row in flags if row.is_primary]
        assert primaries == [camera_ids[2]]

    def test_repeated_promotion_is_idempotent(self, store: SqlSessionStore, factory: Any) -> None:
        area_id, camera_ids = make_area(factory, cameras=2, primary_index=0)
        store.set_primary_camera(area_id, camera_ids[1])
        store.set_primary_camera(area_id, camera_ids[1])
        with factory() as db:
            primaries = db.execute(
                select(Camera.id).where(Camera.area_id == area_id, Camera.is_primary.is_(True))
            ).scalars()
            assert list(primaries) == [camera_ids[1]]

    def test_a_camera_from_another_area_is_not_promoted(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """The area filter is what stops a mis-typed id silencing a whole bay."""
        area_a, cameras_a = make_area(factory, cameras=2, primary_index=0)
        _, cameras_b = make_area(factory, cameras=1, primary_index=0)
        store.set_primary_camera(area_a, cameras_b[0])
        with factory() as db:
            in_a = db.execute(
                select(Camera.id).where(Camera.area_id == area_a, Camera.is_primary.is_(True))
            ).scalars()
            assert list(in_a) == [], "area A has no primary now, and that is visible"
            foreign = db.get(Camera, cameras_b[0])
            assert foreign is not None and foreign.is_primary is True


class TestGaps:
    def test_a_blind_window_is_stored_pending_per_camera(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, camera_ids = make_area(factory)
        session_id = open_one(store, area_id)
        window = BlindWindow(
            started_at=1_786_000_000.0, ended_at=1_786_000_042.0, camera_ids=tuple(camera_ids)
        )
        for camera_id in camera_ids:
            store.record_gap(camera_id, window, session_id)
        with factory() as db:
            rows = db.execute(select(Gap).where(Gap.session_id == session_id)).scalars().all()
        assert {row.camera_id for row in rows} == set(camera_ids)
        assert {row.status for row in rows} == {"PENDING"}
        assert all(row.ended_at > row.started_at for row in rows)

    def test_a_gap_with_no_session_is_allowed(self, store: SqlSessionStore, factory: Any) -> None:
        """An outage while the area was merely monitoring is still a gap."""
        _, camera_ids = make_area(factory, cameras=1)
        window = BlindWindow(
            started_at=1_786_100_000.0, ended_at=1_786_100_030.0, camera_ids=(camera_ids[0],)
        )
        store.record_gap(camera_ids[0], window, None)
        with factory() as db:
            row = db.execute(select(Gap).where(Gap.camera_id == camera_ids[0])).scalars().all()[-1]
        assert row.session_id is None


class TestBootstrap:
    def test_load_area_reports_cameras_and_the_configured_primary(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, camera_ids = make_area(factory, cameras=3, primary_index=1)
        boot = store.load_area(area_id)
        assert boot.area_id == area_id
        assert boot.camera_ids == tuple(camera_ids)
        assert boot.primary_camera_id == camera_ids[1]
        assert boot.open_session_id is None

    def test_load_area_finds_a_session_left_open_by_a_crash(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """FS-1101 — a restart must resume the session, not start a second one."""
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id, label="Vehicle 4")
        boot = store.load_area(area_id)
        assert boot.open_session_id == session_id
        assert boot.open_session_status == ACTIVE
        assert boot.open_session_label == "Vehicle 4"

    def test_a_departing_session_also_counts_as_open(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)
        store.set_status(session_id, DEPARTING, ended_at=datetime(2026, 8, 14, 10, tzinfo=UTC))
        assert store.load_area(area_id).open_session_id == session_id

    def test_a_completed_session_is_not_reported_as_open(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory)
        session_id = open_one(store, area_id)
        store.set_status(
            session_id,
            COMPLETED,
            ended_at=datetime(2026, 8, 14, 10, tzinfo=UTC),
            finalized_at=datetime(2026, 8, 14, 10, 0, 15, tzinfo=UTC),
        )
        assert store.load_area(area_id).open_session_id is None

    def test_no_primary_configured_is_reported_as_none(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        area_id, _ = make_area(factory, cameras=2, primary_index=None)
        assert store.load_area(area_id).primary_camera_id is None

    def test_two_primaries_are_reported_not_silently_repaired(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """Both have been committing, so the existing counts are already suspect."""
        area_id, camera_ids = make_area(factory, cameras=2, primary_index=0)
        with factory() as db:
            second = db.get(Camera, camera_ids[1])
            assert second is not None
            second.is_primary = True
            db.commit()
        boot = store.load_area(area_id)
        assert boot.primary_camera_id == camera_ids[0], "the lowest id is chosen deterministically"
        with factory() as db:
            still_both = db.execute(
                select(sa.func.count())
                .select_from(Camera)
                .where(Camera.area_id == area_id, Camera.is_primary.is_(True))
            ).scalar_one()
        assert still_both == 2, "the state is left as found for a human to see"

    def test_the_newest_open_session_wins(self, store: SqlSessionStore, factory: Any) -> None:
        area_id, _ = make_area(factory)
        older = store.open_session(
            OpenSessionSpec(
                area_id=area_id,
                vehicle_label="Vehicle 1",
                started_at=datetime(2026, 8, 14, 8, 0, tzinfo=UTC),
                mode="AUTO",
                preexisting_sacks=False,
            )
        )
        newer = store.open_session(
            OpenSessionSpec(
                area_id=area_id,
                vehicle_label="Vehicle 2",
                started_at=datetime(2026, 8, 14, 11, 0, tzinfo=UTC),
                mode="AUTO",
                preexisting_sacks=False,
            )
        )
        assert store.load_area(area_id).open_session_id == newer
        assert older != newer


class TestCoordinatorAgainstTheRealStore:
    def test_the_full_lifecycle_lands_in_the_database(
        self, store: SqlSessionStore, factory: Any
    ) -> None:
        """One pass over the real store: open, depart, finalize, reopen."""
        from app.services.sessions import CameraReport, SessionCoordinator, SessionParams
        from tests.test_sessions import RED, RED_ISH

        area_id, camera_ids = make_area(factory, cameras=1, primary_index=0)
        coordinator = SessionCoordinator(
            area_id=area_id,
            store=store,
            params=SessionParams(),
            primary_camera_id=camera_ids[0],
        )

        def report(ts: float, vehicle: Any = None, load: bool = False) -> CameraReport:
            from app.services.sessions import VehicleSighting

            return CameraReport(
                camera_id=camera_ids[0],
                ts=ts,
                healthy=True,
                vehicles=[VehicleSighting(track_id=1, bbox=(0, 0, 10, 10), signature=vehicle)]
                if vehicle is not None
                else [],
                load_activity=load,
            )

        coordinator.observe(report(100.0, RED))
        opened = coordinator.observe(report(101.0, RED, load=True))
        assert opened.opened
        session_id = coordinator.session_id
        assert session_id is not None

        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.status == ACTIVE
            assert row.vehicle_label == "Vehicle 1"

        coordinator.observe(report(107.0))  # >5 s absent → DEPARTING
        coordinator.tick(122.5)  # quiet period elapsed → COMPLETED
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.status == COMPLETED
            assert row.finalized_at is not None

        reopened = coordinator.observe(report(400.0, RED_ISH))
        assert reopened.reopened and coordinator.session_id == session_id
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.status == ACTIVE
            assert row.finalized_at is None, "the stale finalization must be cleared"
            kinds = [n["kind"] for n in row.notes]
        assert "VEHICLE_RETURNED" in kinds
