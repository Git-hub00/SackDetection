"""FS-1203 and FS-1206 end to end — BR-26, one increment per individual.

SAC-41 end to end: durable rows, through the real pipeline and the real committer.

The unit tests next door prove the detector and the presence counter behave. This file
exists because that is not the same claim. The operator's requirement is about what ends
up in the record — four independent totals, and nothing at all for a category they did not
tick — and the only honest way to assert that is to run the pipeline, commit through
`EventCommitter`, and then read the database.

The distinction has bitten this project before: a count can be decided by the FSM,
rendered onto the video, and silently declined by the sink, with the operator's screen
showing a box and the record showing nothing.
"""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.db import make_session_factory
from app.models import Camera, CountEvent, LoadingArea, SessionRow
from app.services.events import EventCommitter, recompute_all_counters
from app.vision.categories import ALL_CATEGORIES
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.detect import CompositeDetector, Detection, ScriptedDetector
from app.vision.pipeline import Calibration, CameraPipeline
from app.vision.presence import MIN_HITS
from app.vision.stream import Frame, Sampler, SourceHealth
from app.vision.tracker import TrackerBundle
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


class SpyPublisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        self.published.append((channel, message if isinstance(message, str) else message.decode()))
        return 1


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


def _new_session(factory: Any) -> tuple[int, int]:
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
        )
        db.add(camera)
        db.flush()
        row = SessionRow(
            type="LIVE", area_id=area.id, vehicle_label="Vehicle 1", status="ACTIVE", notes=[]
        )
        db.add(row)
        db.commit()
        return row.id, camera.id


def frame() -> np.ndarray:
    return np.zeros((240, 320, 3), dtype=np.uint8)


class _Frames:
    """A fixed number of identical frames — no codec, no file, no timing."""

    def __init__(self, count: int, fps: float = 10.0, *, start: int = 0) -> None:
        self.health = SourceHealth()
        self._count = count
        self._fps = fps
        # `start` continues the timeline across two runs of one pipeline. Restarting at
        # zero is correctly refused: the FSM requires non-decreasing timestamps, because
        # a clock that went backwards would make dwell windows meaningless.
        self._start = start

    def frames(self):
        for i in range(self._start, self._start + self._count):
            yield Frame(image=frame(), ts=i / self._fps, video_ts=i / self._fps, index=i)

    def close(self) -> None:
        pass


def det(x: float, y: float, cls: str, *, conf: float = 0.9, size: float = 30.0) -> Detection:
    return Detection(
        bbox=(x - size / 2, y - size / 2, x + size / 2, y + size / 2),
        confidence=conf,
        class_name=cls,  # type: ignore[arg-type]
    )


_ZONE = [(20.0, 20.0), (300.0, 20.0), (300.0, 220.0), (20.0, 220.0)]
#: A fixed bed covering the frame, so a sack needs no detected truck to be counted. This
#: file is about category routing; a missing vehicle would make it pass for the wrong
#: reason.
_CALIBRATION = Calibration(
    loading_zone=_ZONE, bed_band=(20.0, 220.0), bed_inset=0.05, fixed_bed_zone=_ZONE
)


def _run(factory: Any, selection: set[str], *, frames: int = 40) -> tuple[int, Any]:
    """Run the real pipeline over a frame containing one of every category."""
    session_id, camera_id = _new_session(factory)
    everything = [
        det(60, 120, "sack"),
        det(120, 120, "human"),
        det(180, 120, "road_vehicle"),
        det(240, 120, "animal"),
    ]
    detector = CompositeDetector(
        ScriptedDetector([[d for d in everything if d.class_name == "sack"]], loop_last=True),
        ScriptedDetector([[d for d in everything if d.class_name != "sack"]], loop_last=True),
        categories=frozenset(selection),
    )
    publisher = SpyPublisher()
    pipeline = CameraPipeline(
        camera_id=camera_id,
        session_id=session_id,
        vehicle_label="Vehicle 1",
        source=_Frames(frames),
        detector=detector,
        tracker=TrackerBundle(),
        fsm=CountingFsm(FsmParams()),
        calibration=_CALIBRATION,
        sink=EventCommitter(factory, publisher),
        sampler=Sampler(pipeline_fps=10, may_shed=False),
        measure_health=False,
    )
    pipeline.run()
    return session_id, publisher


def _counts(factory: Any, session_id: int) -> dict[str, int]:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        return {
            "sack": row.loaded_count,
            "human": row.human_count,
            "vehicle": row.vehicle_count,
            "animal": row.animal_count,
        }


def _event_types(factory: Any, session_id: int) -> list[str]:
    with factory() as db:
        return sorted(
            db.execute(select(CountEvent.type).where(CountEvent.session_id == session_id)).scalars()
        )


class TestOnlySelectedCategoriesReachTheDatabase:
    def test_sack_and_human(self, factory: Any) -> None:
        session_id, _ = _run(factory, {"sack", "human"})
        counts = _counts(factory, session_id)
        assert counts["human"] == 1
        assert counts["sack"] >= 1, "a sack on a fixed bed for 4 seconds was not counted"
        # The requirement, asserted as an absence in the durable record.
        assert counts["vehicle"] == 0
        assert counts["animal"] == 0
        assert "VEHICLE" not in _event_types(factory, session_id)
        assert "ANIMAL" not in _event_types(factory, session_id)

    def test_human_and_animal(self, factory: Any) -> None:
        session_id, _ = _run(factory, {"human", "animal"})
        counts = _counts(factory, session_id)
        assert counts["human"] == 1
        assert counts["animal"] == 1
        assert counts["sack"] == 0, "a sack was counted although Sack was unticked"
        assert counts["vehicle"] == 0
        assert set(_event_types(factory, session_id)) == {"ANIMAL", "HUMAN"}

    def test_only_vehicle(self, factory: Any) -> None:
        session_id, _ = _run(factory, {"vehicle"})
        assert _counts(factory, session_id) == {
            "sack": 0,
            "human": 0,
            "vehicle": 1,
            "animal": 0,
        }
        assert _event_types(factory, session_id) == ["VEHICLE"]

    def test_only_sack_is_exactly_the_old_behaviour(self, factory: Any) -> None:
        session_id, _ = _run(factory, {"sack"})
        counts = _counts(factory, session_id)
        assert counts["sack"] >= 1
        assert (counts["human"], counts["vehicle"], counts["animal"]) == (0, 0, 0)
        assert set(_event_types(factory, session_id)) <= {"LOAD", "REMOVE"}

    def test_selecting_nothing_counts_nothing(self, factory: Any) -> None:
        session_id, _ = _run(factory, set())
        assert _counts(factory, session_id) == {
            "sack": 0,
            "human": 0,
            "vehicle": 0,
            "animal": 0,
        }
        assert _event_types(factory, session_id) == []


class TestTheCountersMatchTheirEventLog:
    """FS-1101: the counters are a cache and the events are the record."""

    def test_every_category_is_reconstructible_from_its_events(self, factory: Any) -> None:
        session_id, _ = _run(factory, set(ALL_CATEGORIES))
        derived = recompute_all_counters(factory(), session_id)
        stored = _counts(factory, session_id)
        assert derived["human_count"] == stored["human"]
        assert derived["vehicle_count"] == stored["vehicle"]
        assert derived["animal_count"] == stored["animal"]
        assert derived["loaded_count"] == stored["sack"]

    def test_one_individual_produces_exactly_one_event(self, factory: Any) -> None:
        # 40 frames of the same person. The table's UNIQUE (session, camera, track, type)
        # is the mechanism; this asserts it is actually load-bearing rather than merely
        # present, because the presence counter also refuses to re-emit.
        session_id, _ = _run(factory, {"human"}, frames=40)
        assert _event_types(factory, session_id) == ["HUMAN"]


class TestTheLiveScreenIsToldEveryTotal:
    def test_the_websocket_payload_carries_all_four(self, factory: Any) -> None:
        # The dashboard advances its figures from these messages. A payload with only the
        # sack pair would leave People frozen until somebody reloaded the page — right in
        # the database, stale on the screen.
        import json

        _, publisher = _run(factory, set(ALL_CATEGORIES))
        counts = [json.loads(m) for _, m in publisher.published if '"t": "count"' in m]
        assert counts, "no count message was published"
        for message in counts:
            assert set(message) >= {
                "loaded",
                "removed",
                "net",
                "human_count",
                "vehicle_count",
                "animal_count",
            }
            # `vehicle` on this message is the session's vehicle LABEL, and the presence
            # counter must not have overwritten it. A number here would still parse and
            # would put an integer where the screen shows "Vehicle 1".
            assert isinstance(message["vehicle"], str)

    def test_the_message_names_which_category_moved(self, factory: Any) -> None:
        import json

        _, publisher = _run(factory, {"human", "animal"})
        events = {json.loads(m)["event"] for _, m in publisher.published if '"t": "count"' in m}
        assert events == {"HUMAN", "ANIMAL"}


class TestASelectionChangeTakesEffectMidLoad:
    def test_ticking_a_box_starts_counting_without_a_restart(self, factory: Any) -> None:
        session_id, camera_id = _new_session(factory)
        selection = {"value": frozenset({"sack"})}
        detector = CompositeDetector(
            ScriptedDetector([[det(60, 120, "sack")]], loop_last=True),
            ScriptedDetector([[det(120, 120, "human")]], loop_last=True),
            categories=frozenset({"sack"}),
        )
        pipeline = CameraPipeline(
            camera_id=camera_id,
            session_id=session_id,
            vehicle_label="Vehicle 1",
            source=_Frames(MIN_HITS + 2),
            detector=detector,
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=_CALIBRATION,
            sink=EventCommitter(factory, SpyPublisher()),
            sampler=Sampler(pipeline_fps=10, may_shed=False),
            measure_health=False,
            categories=lambda: selection["value"],  # type: ignore[arg-type]
        )
        pipeline.run()
        assert _counts(factory, session_id)["human"] == 0

        # The operator ticks People. Same pipeline object, no rebuild.
        selection["value"] = frozenset({"sack", "human"})
        pipeline.source = _Frames(MIN_HITS + 2, start=MIN_HITS + 2)
        pipeline.run()
        assert _counts(factory, session_id)["human"] == 1
