"""FS-1205 — the resolution order, per camera and per session.

SAC-42: per camera, and pinned when a load starts.

Three layers — open session, then the camera, then everything — and the tests here are
mostly about the boundaries between them, because that is where this can go quietly wrong:

* a camera changed mid-load must not change what the load in progress counts, or the total
  on the record is a sum of two different questions;
* NULL and `[]` must not collapse, because one follows the layer below and the other is an
  operator's decision;
* a finished load must still say what it was counting, after somebody has changed the
  camera, or its zeros are unexplainable.

Asserted through `resolve_selection` and the API, never by reading a column back and
declaring the feature present.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import Camera, LoadingArea, SessionRow
from app.services.detection_settings import SelectionWatcher, resolve_selection
from app.vision.categories import ALL_CATEGORIES, to_payload
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

EVERYTHING = frozenset(ALL_CATEGORIES)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


def _camera(factory: Any, categories: set[str] | None) -> tuple[int, int]:
    with factory() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"Cam {uuid4().hex[:8]}",
            area_id=area.id,
            stream_url="file://fixture",
            is_primary=True,
            status="OK",
            detect_categories=None if categories is None else to_payload(frozenset(categories)),
        )
        db.add(camera)
        db.commit()
        return camera.id, area.id


def _open_load(factory: Any, area_id: int, categories: set[str] | None, *, pinned: bool) -> int:
    with factory() as db:
        row = SessionRow(
            type="LIVE",
            area_id=area_id,
            vehicle_label="Vehicle 1",
            status="ACTIVE",
            started_at=datetime.now(UTC),
            notes=[],
            detect_categories=(to_payload(frozenset(categories or set())) if pinned else None),
        )
        db.add(row)
        db.commit()
        return row.id


class TestThePrecedence:
    def test_a_camera_with_no_setting_counts_everything(self, factory: Any) -> None:
        camera_id, area_id = _camera(factory, None)
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == EVERYTHING

    def test_a_cameras_own_selection_is_used(self, factory: Any) -> None:
        camera_id, area_id = _camera(factory, {"sack", "human"})
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == frozenset({"sack", "human"})

    def test_two_cameras_keep_separate_selections(self, factory: Any) -> None:
        # The operator's actual correction: not one setting for the whole system. A shared
        # one would be invisible on a single-camera install and silently wrong on two.
        first, first_area = _camera(factory, {"sack"})
        second, second_area = _camera(factory, {"animal"})
        with factory() as db:
            assert resolve_selection(db, first, first_area) == frozenset({"sack"})
            assert resolve_selection(db, second, second_area) == frozenset({"animal"})

    def test_an_open_load_outranks_the_camera(self, factory: Any) -> None:
        camera_id, area_id = _camera(factory, {"sack"})
        _open_load(factory, area_id, {"sack", "human"}, pinned=True)
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == frozenset({"sack", "human"})

    def test_changing_the_camera_mid_load_does_not_change_the_load(self, factory: Any) -> None:
        # The property the pinning exists for. Without it a load's total would be the sum of
        # two different questions, with nothing on the record saying where the boundary was.
        camera_id, area_id = _camera(factory, {"sack"})
        _open_load(factory, area_id, {"sack"}, pinned=True)
        with factory() as db:
            camera = db.get(Camera, camera_id)
            assert camera is not None
            camera.detect_categories = to_payload(EVERYTHING)
            db.commit()
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == frozenset({"sack"})

    def test_an_unpinned_load_follows_the_camera(self, factory: Any) -> None:
        # Every existing caller of /sessions/start omits the field, and this is what that
        # means: follow the cameras, including when they change.
        camera_id, area_id = _camera(factory, {"human"})
        _open_load(factory, area_id, None, pinned=False)
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == frozenset({"human"})

    def test_a_finalised_load_does_not_govern(self, factory: Any) -> None:
        camera_id, area_id = _camera(factory, {"sack"})
        load_id = _open_load(factory, area_id, {"animal"}, pinned=True)
        with factory() as db:
            row = db.get(SessionRow, load_id)
            assert row is not None
            row.status = "COMPLETED"
            db.commit()
        with factory() as db:
            # And its own record still says `animal` — the point of storing it on the row.
            closed = db.get(SessionRow, load_id)
            assert closed is not None
            assert closed.detect_categories == {"selected": ["animal"]}
            assert resolve_selection(db, camera_id, area_id) == frozenset({"sack"})


class TestEmptyIsNotUnset:
    def test_an_empty_camera_selection_counts_nothing(self, factory: Any) -> None:
        camera_id, area_id = _camera(factory, set())
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == frozenset()

    def test_an_empty_load_selection_beats_a_full_camera(self, factory: Any) -> None:
        # The case a truthiness check gets wrong. `{"selected": []}` is an operator asking
        # for nothing, and falling through to the camera's list would start counting things
        # they had just excluded.
        camera_id, area_id = _camera(factory, EVERYTHING)
        _open_load(factory, area_id, set(), pinned=True)
        with factory() as db:
            assert resolve_selection(db, camera_id, area_id) == frozenset()


class TestTheWatcherIsPerCamera:
    def test_each_watcher_sees_its_own_camera(self, factory: Any) -> None:
        first, first_area = _camera(factory, {"sack"})
        second, second_area = _camera(factory, {"human", "animal"})
        one = SelectionWatcher(factory, camera_id=first, area_id=first_area)
        two = SelectionWatcher(factory, camera_id=second, area_id=second_area)
        assert one.current == frozenset({"sack"})
        assert two.current == frozenset({"human", "animal"})

    def test_a_change_is_picked_up_after_the_ttl(self, factory: Any) -> None:
        clock = {"now": 1000.0}
        camera_id, area_id = _camera(factory, {"sack"})
        watcher = SelectionWatcher(
            factory,
            camera_id=camera_id,
            area_id=area_id,
            ttl_s=3.0,
            monotonic=lambda: clock["now"],
        )
        assert watcher.current == frozenset({"sack"})
        with factory() as db:
            camera = db.get(Camera, camera_id)
            assert camera is not None
            camera.detect_categories = to_payload(frozenset({"sack", "human"}))
            db.commit()
        # Still cached — the TTL is the stated cost, not an accident.
        assert watcher.current == frozenset({"sack"})
        clock["now"] += 3.1
        assert watcher.current == frozenset({"sack", "human"})

    def test_a_database_failure_keeps_the_last_known_selection(self, factory: Any) -> None:
        """A blip must not silently start counting what the operator switched off."""
        clock = {"now": 0.0}
        camera_id, area_id = _camera(factory, {"sack"})
        watcher = SelectionWatcher(
            factory,
            camera_id=camera_id,
            area_id=area_id,
            ttl_s=1.0,
            monotonic=lambda: clock["now"],
        )
        assert watcher.current == frozenset({"sack"})

        def boom() -> Any:
            raise RuntimeError("connection refused")

        watcher._factory = boom  # type: ignore[assignment]
        clock["now"] += 2.0
        assert watcher.current == frozenset({"sack"})
        assert watcher.read_failures == 1
