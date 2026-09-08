"""A LIVE load that counted zero must say whether it could have counted anything — SAC-75.

## The measured failure

`80d68cd` made an **uploaded** video explain its zero, and left the live path silent. The
same footage, the same detector, the same absent truck bed:

    frames analysed           60
    frames with sack boxes    60   (100%)
    frames with a region       0
    count events              []
    session status        COMPLETED
    net_count                  0
    sessions.notes            []      <-- the whole ticket

That was reproduced against a live-shaped worker before any of this was written, and it is
the state a mill meets first: the upload path is the diagnostic tool, the live path is the
product. Somebody connects a bed-mounted camera, before anyone has told them a bed has to
be traced, and the first real truck of the day closes at 0 with a green dot.

## Why the upload fix did not simply cover it

Structural, not an oversight, and it is the trap this module is mostly about. The upload
path builds one `CameraPipeline` and one `PipelineResult` per file, so `frames_with_region`
and `frames_with_sacks` are that file's own measurements. A live worker builds **one** of
each for its whole lifetime and swaps `session_id` in and out as loads open and close, so
those same fields are worker-lifetime figures — a worker up since Tuesday has a hundred
trucks in them. Reporting them against a single load would state a proportion measured
over a different span: a number that looks like evidence and is not.

So `TestCountersAreThisLoadsOwn` is the load-bearing class here, and its fixture is built
so that the worker-lifetime answer and the per-load answer are **different in kind and in
value** — a second load whose numbers say `NO_TRUCK_BED, 20 of 20` where the unwindowed
reading would say `TRUCK_SEEN_PART_OF_THE_TIME, 40 of 62`. A fixture where right and wrong
come out the same value is this project's most repeated test defect and it has shipped
three of them.

## What is NOT re-tested here

The state decision and the sentences for it belong to `counting_region.py` and are pinned
by `test_unexplained_zero.py`. This module reuses that judgement through `LiveLoadReport`
and asserts only what is new: that every counter it rests on is windowed to one load, that
the note reaches `sessions.notes`, that the live wording is true of a live load, and that a
genuine zero is still met with silence.

SAC-76's fourth state (`TRUCK_BED_NOT_WATCHED`) is reachable live and is covered here for
that reason: both shapes it is about come out of `camera.calibration`, which the live worker
reads through the same `calibration_store` the upload worker uses. So it is a *camera*
misconfiguration, it surfaces on the next real truck, and its sentence had to be told which
path it is on — inherited unchanged it would have told a mill to put a live load through
again.

SAC-78's fifth state (`TRUCK_OUTSIDE_WATCHED_PART`) is reachable live for exactly the same
reason and is worse here: it needs no bed traced, which is the state a camera is in on the
day it is connected. A watched part drawn so that it excludes the truck leaves the region
underived, and the live load then carried case 1's sentence — no whole truck was ever in
shot — about a truck the worker had detected and discarded. Its measurement has to be
windowed per load like every other, or one truck parked outside the watched part for a
morning would have every load after it told the same thing.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import Camera, CountEvent, LoadingArea, SessionRow
from app.services.counting_region import (
    COUNT_COVERAGE_KINDS,
    NOTE_NO_TRUCK_BED,
    NOTE_PART_OF_THE_VIDEO,
)
from app.services.events import EventCommitter
from app.services.session_store import SqlSessionStore
from app.services.sessions import COMPLETED, OpenSessionSpec
from app.vision.calibration_store import calibration_from_stored
from app.vision.camera_worker import (
    NO_SESSION,
    FrameHandler,
    RegionCounters,
    SessionGatedSink,
)
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.detect import Detection, ScriptedDetector
from app.vision.line_counter import LINE_VEHICLE_KEY
from app.vision.pipeline import CameraPipeline, PipelineResult
from app.vision.stream import Frame, Sampler, SourceHealth
from app.vision.tracker import TrackerBundle
from tests.fixtures import scenarios
from tests.fixtures.scenarios import FPS, FRAME_H, FRAME_W

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


# ── The live worker, driven ────────────────────────────────────────────────────


class StubLiveSource:
    """An RTSP-shaped source: `frames` frames at `FPS`, then end of stream.

    A stub rather than a `FileSource` over a written MP4, because what is under test is a
    worker that outlives the loads it watches — several loads have to open and close inside
    one uninterrupted stream, and the frame the transition lands on has to be exact.
    """

    def __init__(self, frames: int) -> None:
        self.health = SourceHealth()
        self._frames = frames

    def frames(self) -> Any:
        for index in range(self._frames):
            # Flat grey: nothing here reads the pixels. The detections are scripted, and
            # `measure_health=False` keeps the frame-quality check out of it.
            image = np.full((FRAME_H, FRAME_W, 3), 90, dtype=np.uint8)
            yield Frame(
                image=image,
                ts=1000.0 + index / FPS,
                video_ts=index / FPS,
                index=index,
            )

    def close(self) -> None:
        return None


#: Where the scripted sack sits. `OUTSIDE` and not `INSIDE`, deliberately: it keeps the
#: sack in the picture on every frame — so `frames_with_sacks` is full and the
#: contradiction sentence is earned — while never crossing into the bed, so a run WITH a
#: truck in shot is a genuine zero and the only thing separating the two fixtures below is
#: whether the truck was there.
SACK_AT = scenarios.OUTSIDE


def _script(
    frames: int,
    *,
    truck: range | None = None,
    sack_at: tuple[float, float] | None = SACK_AT,
) -> list[list[Detection]]:
    """Detections per frame: a sack at `sack_at`, and a truck on the frames in `truck`.

    `truck=None` is the mill camera's situation exactly — sacks moving with nothing
    vehicle-shaped in shot, because the shipped detector has no `vehicle` class at all, so
    FS-306 has nothing to derive a counting region from and there is nowhere to count onto.
    """
    out: list[list[Detection]] = []
    for index in range(frames):
        frame: list[Detection] = []
        if truck is not None and index in truck:
            frame.append(
                Detection(bbox=scenarios.VEHICLE_BBOX, confidence=0.95, class_name="vehicle")
            )
        if sack_at is not None:
            x, y = sack_at
            frame.append(
                Detection(
                    bbox=(x - 12.0, y - 12.0, x + 12.0, y + 12.0),
                    confidence=0.9,
                    class_name="sack",
                )
            )
        out.append(frame)
    return out


def _carried_across_the_line(frames: int, *, truck: range | None = None) -> list[list[Detection]]:
    """A sack CARRIED from the out-side of the line to the truck side, in one glide.

    SAC-157 round 5, replacing `_script(frames, truck=...)`, whose sack sits at one fixed
    point for the whole run. **That sack never crossed the line, so the load counted
    nothing** — a test using it asserts a note over a load with zero counts, on a camera
    whose engine never fired at all. Found only by asserting WHICH engine produced the count.

    Continuous motion, not a teleport: ~8 px a frame for a 24 px box, well inside the
    tracker's `max_jump_box_multiple * box_size` allowance, so one identity survives the
    crossing. A jump would land two ids either side of the line and count nothing.

    Round 12 lifted this out of one test class and gave it `truck`, because the SECOND live
    pair had the same defect and review found it the same way: its `fsm=` argument could be
    deleted with everything green, and adding the engine assertion showed the load had
    committed no counts at all. `truck` puts a vehicle in shot for those frames, so a
    partial counting region and a real line count can hold at once.
    """
    x0, x1 = scenarios.OUTSIDE[0], scenarios.INSIDE[0]
    y = scenarios.OUTSIDE[1]
    start, span = 5, 20
    out: list[list[Detection]] = []
    for index in range(frames):
        share = min(1.0, max(0.0, (index - start) / span))
        x = x0 + (x1 - x0) * share
        frame = [
            Detection(
                bbox=(x - 12.0, y - 12.0, x + 12.0, y + 12.0),
                confidence=0.9,
                class_name="sack",
            )
        ]
        if truck is not None and index in truck:
            frame.append(
                Detection(bbox=scenarios.VEHICLE_BBOX, confidence=0.95, class_name="vehicle")
            )
        out.append(frame)
    return out


def _camera(factory: Any, *, calibration: dict | None) -> tuple[int, int]:
    """One primary camera on its own area. `calibration=None` is an untraced truck bed."""
    with factory() as db:
        area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"cam-{uuid4().hex[:6]}",
            area_id=area.id,
            stream_url="rtsp://fixture/1",
            is_primary=True,
            status="OK",
            calibration=calibration,
            probe={"width": FRAME_W, "height": FRAME_H},
        )
        db.add(camera)
        db.commit()
        return int(area.id), int(camera.id)


class FakeAssignments:
    """`AssignmentListener` with the transitions scripted by frame ordinal.

    Stands in for Redis pub/sub only. The worker's own contract with it is preserved
    exactly: `poll()` answers `None` when nothing has changed — which is every frame but a
    boundary — and an int, `NO_SESSION` included, when it has.
    """

    def __init__(self, at: dict[int, int]) -> None:
        self._at = dict(at)
        self.calls = 0

    def poll(self) -> int | None:
        self.calls += 1
        return self._at.pop(self.calls - 1, None)

    def reconcile(self, _factory: object, _now: float) -> int | None:
        """SAC-92's database re-read seam. None here: these tests script the pub/sub path,
        and the durable row is defined to agree with it, so there is nothing to correct.
        Implemented rather than left to `getattr` so that deleting `reconcile` from the
        real listener breaks this suite instead of silently disconnecting the fix."""
        return None


class LiveWorker:
    """One live camera worker: one pipeline, one result, many loads.

    Built from the worker's own parts — `SessionGatedSink`, `LoadCoverage` and
    `FrameHandler`, wired the way `run()` wires them — rather than by calling `run()`,
    which opens an RTSP capture and loads 187 MB of ONNX. `FrameHandler` is the piece that
    matters: it is the real frame callback, so a test here fails if the coverage writer is
    disconnected from it, which is the thing `run()`'s `# pragma: no cover` makes untestable.
    """

    def __init__(
        self,
        factory: Any,
        *,
        camera_id: int,
        calibration: dict | None,
        frames: int,
        script: list[list[Detection]],
        assignments: FakeAssignments,
        #: The counting engine, for a load on a camera with a drawn counting line. Named
        #: rather than left to the default below because production picks it with
        #: `counting_engine_for` (`camera_worker.py:122`) and a harness that always builds
        #: the zone FSM cannot represent a line camera at all — which is why the live path
        #: had no coverage of `counts_on_a_line` before SAC-157 round 4.
        fsm: Any = None,
        #: The detector's class map, stamped on BEFORE `FrameHandler` is built. It has to be
        #: here rather than set by the caller afterwards: `LoadCoverage` reads
        #: `pipeline.uses_provisional_region` once at construction — `FrameHandler.__init__`
        #: passes `provisional_region=bool(getattr(pipeline, "uses_provisional_region", False))`
        #: into it — and that property reads the class map, so a stamp applied after
        #: this constructor returns is too late and the load is reported as counting against
        #: a derived region it never had. Found by that exact mistake.
        class_map: dict[int, str] | None = None,
    ) -> None:
        sampler = Sampler(FPS)
        self.sink = SessionGatedSink(EventCommitter(factory, publisher=None))
        self.pipeline = CameraPipeline(
            camera_id=camera_id,
            session_id=NO_SESSION,
            vehicle_label="Vehicle 1",
            source=StubLiveSource(frames),
            detector=ScriptedDetector(script),
            tracker=TrackerBundle(),
            fsm=fsm if fsm is not None else CountingFsm(FsmParams()),
            calibration=calibration_from_stored(calibration, FRAME_W, FRAME_H),
            sink=self.sink,
            source_tag="LIVE",
            sampler=sampler,
            measure_health=False,
        )
        if class_map is not None:
            self.pipeline.detector.class_map = class_map
        self.result = PipelineResult(retain=self.pipeline.retain)
        self.handler = FrameHandler(
            pipeline=self.pipeline,
            gate=self.sink,
            factory=factory,
            camera_id=camera_id,
            assignments=assignments,
            result=self.result,
        )
        self.coverage = self.handler.coverage
        self.pipeline.on_frame = self.handler

    def run(self) -> PipelineResult:
        for _ in self.pipeline.iter_frames(self.result):
            pass
        # Nothing here may be excused by a swallowed exception: `CameraPipeline` absorbs a
        # raise from `on_frame` into `callback_failures` and carries on, so a coverage
        # writer that threw on every transition would leave every assertion below to fail
        # for a reason no message named.
        assert self.result.callback_failures == 0, self.result.failures
        return self.result


def _open_load(factory: Any, area_id: int, label: str = "Vehicle 1") -> int:
    """A LIVE session row, opened the way `SessionCoordinator._open` opens one."""
    return SqlSessionStore(factory).open_session(
        OpenSessionSpec(
            area_id=area_id,
            vehicle_label=label,
            started_at=datetime.now(UTC),
            mode="AUTO",
            preexisting_sacks=False,
        )
    )


def _finalize(factory: Any, session_id: int) -> None:
    """COMPLETED, exactly as `SessionCoordinator._finalize` writes it."""
    at = datetime.now(UTC)
    SqlSessionStore(factory).set_status(session_id, COMPLETED, ended_at=at, finalized_at=at)


def _committed_vehicle_keys(factory: Any, session_id: int) -> set[str | None]:
    """The `vehicle_key` on every LOAD row of this session — read out of `extra`.

    SAC-157 round 5. This is how a test tells WHICH counting engine produced a durable
    count rather than merely that one exists: `LineCrossingCounter` stamps
    `LINE_VEHICLE_KEY`, the zone FSM stamps a bed or `vehicle-<id>` key. `test_pipeline.py`
    has the same helper for the upload path and the live path had none — which is why the
    `fsm=` argument that selects the engine went a whole round without changing an outcome.
    """
    from app.services.count_integrity import VEHICLE_KEY

    with factory() as db:
        rows = db.execute(
            sa.select(CountEvent.type, CountEvent.extra).where(CountEvent.session_id == session_id)
        ).all()
    return {(row.extra or {}).get(VEHICLE_KEY) for row in rows if row.type == "LOAD"}


def _coverage_notes(factory: Any, session_id: int) -> list[dict]:
    """The load's notes about whether it could be counted, as the load page filters them."""
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        return [note for note in (row.notes or []) if note["kind"] in COUNT_COVERAGE_KINDS]


def _row(factory: Any, session_id: int) -> SessionRow:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        db.expunge(row)
        return row


def _numerator(message: str, denominator: int) -> int:
    """The `N` out of `N of the {denominator} frames looked at`.

    Read back out of the sentence rather than out of the object that produced it: what a
    proportion is *measured over* is the whole of this ticket, and the only place that
    claim is made to a person is the text.
    """
    import re

    found = re.search(rf"(\d[\d,]*) of the {denominator:,} frames looked at", message)
    assert found is not None, f"no proportion over {denominator} frames in {message!r}"
    return int(found.group(1).replace(",", ""))


#: Where the assignments land, and therefore what span each load's numbers cover.
#: `poll()` is called once per analysed frame, so a transition keyed on `k` is applied on
#: the frame after `k` frames have been counted: a load opened at 3 and closed at 51 was
#: attached for exactly 48 of them. Chosen well inside the stream at both ends so the
#: worker has frames of its own OUTSIDE the load — which is the only way a per-load figure
#: and a worker-lifetime figure can be told apart.
OPENS_AT, CLOSES_AT = 3, 51
LOAD_FRAMES = CLOSES_AT - OPENS_AT
WORKER_FRAMES = 60


# ── 1: a live zero that could not have been anything else ──────────────────────


class TestALiveZeroSaysWhyItCountedNothing:
    """AC1 and AC2, as one pair. The scripts differ in a single field — whether a truck was
    ever in shot — and that field decides whether the load gets a sentence."""

    def _run(self, factory: Any, *, truck: range | None) -> tuple[int, PipelineResult]:
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        assignments = FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION})
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=truck),
            assignments=assignments,
        )
        result = worker.run()
        _finalize(factory, session_id)
        return session_id, result

    def test_a_load_with_no_traced_bed_and_no_truck_names_the_truck_bed(self, factory: Any) -> None:
        """The reproduction, now answered. Sacks in the picture throughout, a counting
        region on no frame at all, and a count of nothing that arrives with its reason."""
        session_id, result = self._run(factory, truck=None)

        assert result.frames_with_region == 0
        assert [event.kind for event in result.events] == []
        assert _row(factory, session_id).net_count == 0

        notes = _coverage_notes(factory, session_id)
        assert len(notes) == 1, "a live zero with nowhere to count must carry exactly one note"
        assert notes[0]["kind"] == NOTE_NO_TRUCK_BED
        assert "truck bed has not been marked out for this camera" in notes[0]["message"]

    def test_and_the_proportions_are_measured_over_THAT_LOAD(self, factory: Any) -> None:
        """The half of this ticket that is not the note: WHICH frames the numbers are of.

        The worker analysed 60 frames and the load was attached for 48 of them. Reporting
        the pipeline's own `frames_with_sacks` would say 60 — a proportion measured over a
        different span, which is a number that looks like evidence and is not.
        """
        session_id, result = self._run(factory, truck=None)
        message = _coverage_notes(factory, session_id)[0]["message"]

        assert result.frames_processed == WORKER_FRAMES, "the worker outlived the load"
        assert result.frames_with_sacks == WORKER_FRAMES, "and saw sacks outside it too"
        # So 48 is right and 60 is the lifetime figure, and they are not the same number.
        assert f"{LOAD_FRAMES} of the {LOAD_FRAMES} frames looked at" in message
        assert str(WORKER_FRAMES) not in message

    def test_the_same_load_with_the_truck_in_shot_says_nothing(self, factory: Any) -> None:
        """AC2, and the assertion that makes the one above mean anything.

        One field of the script differs — a truck is detected on every frame, so a counting
        region exists on every frame — and the load still closes at 0, because the sack
        never crosses into the bed. That is a real answer to a real question, and a warning
        printed on every zero is worth exactly what no warning is worth. So: silence.
        """
        session_id, result = self._run(factory, truck=range(WORKER_FRAMES))

        assert result.frames_with_region == result.frames_processed
        assert _row(factory, session_id).net_count == 0, "still a zero — just an explained one"
        assert _coverage_notes(factory, session_id) == []

    def test_a_load_that_saw_no_sacks_does_not_claim_it_saw_sacks(self, factory: Any) -> None:
        """The contradiction sentence is the reason the note exists, and it is a claim about
        this load's own footage — so on an empty yard it must not be made."""
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None, sack_at=None),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        )
        worker.run()
        _finalize(factory, session_id)

        message = _coverage_notes(factory, session_id)[0]["message"]
        assert "truck bed has not been marked out" in message
        assert "Sacks were in the picture" not in message
        assert "frames looked at" not in message


#: SAC-76's geometry, on a live camera. The bed traced on the right of the picture and the
#: part the camera watches drawn on the left, touching it nowhere — so every sack detected
#: is thrown away by the zone filter before the bed can be tested against it.
TRACED_BED = (150.0, 100.0, 300.0, 190.0)
WATCHED_LEFT_OF_THE_BED = [(10.0, 60.0), (140.0, 60.0), (140.0, 235.0), (10.0, 235.0)]
#: Below the bed and to the right of the watched part, so the sack is outside both on every
#: frame. One that started inside the watched part would be tracked for a few frames and
#: `frames_with_sacks` would then be non-zero for a reason that is not about the shapes.
BESIDE_THE_BED = (200.0, 215.0)


def _traced_bed_calibration(watched: list[tuple[float, float]]) -> dict:
    """A camera with the truck bed traced by hand and `watched` as the part it watches."""
    x1, y1, x2, y2 = TRACED_BED
    return {
        "current": {
            "loading_zone": [[x / FRAME_W, y / FRAME_H] for x, y in watched],
            "bed_band": {
                "y1": scenarios.BED_BAND[0] / FRAME_H,
                "y2": scenarios.BED_BAND[1] / FRAME_H,
            },
            "fixed_bed_zone": [
                [x1 / FRAME_W, y1 / FRAME_H],
                [x2 / FRAME_W, y1 / FRAME_H],
                [x2 / FRAME_W, y2 / FRAME_H],
                [x1 / FRAME_W, y2 / FRAME_H],
            ],
        }
    }


class TestALiveLoadCanAlsoHitTheFourthState:
    """SAC-76's state, reached live — because it is reachable live, and its sentence had to
    be told which path it is on.

    Both shapes it is about come out of `camera.calibration`, which the live worker reads
    through the same `calibration_store` the upload worker uses, so a bed traced in one
    place and a watched part drawn in another is a *camera* misconfiguration and shows up on
    the next real truck. Its file-flavoured wording inherited unchanged would have told a
    mill to put a live load through again.
    """

    def _run(self, factory: Any, *, watched: list[tuple[float, float]]) -> tuple[int, Any]:
        calibration = _traced_bed_calibration(watched)
        area_id, camera_id = _camera(factory, calibration=calibration)
        session_id = _open_load(factory, area_id)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=calibration,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None, sack_at=BESIDE_THE_BED),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        )
        result = worker.run()
        _finalize(factory, session_id)
        return session_id, result

    def test_a_bed_the_camera_does_not_watch_says_so_in_a_loads_words(self, factory: Any) -> None:
        from app.services.counting_region import NOTE_BED_NOT_WATCHED

        session_id, result = self._run(factory, watched=WATCHED_LEFT_OF_THE_BED)

        # The measurement, as the pipeline took it: a bed on every frame, not one sack that
        # survived the filter, and a discard on every frame.
        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_sacks == 0
        assert result.frames_with_sacks_outside_zone == result.frames_processed

        notes = _coverage_notes(factory, session_id)
        assert [note["kind"] for note in notes] == [NOTE_BED_NOT_WATCHED]
        message = notes[0]["message"]
        # This load's own share of discards, not the worker's.
        assert f"{LOAD_FRAMES} of the {LOAD_FRAMES} frames looked at" in message
        assert str(WORKER_FRAMES) not in message
        # And the words of a load, not of a file that could be put through again.
        assert "on this load" in message
        assert "file" not in message.lower()

    def test_the_same_bed_with_the_camera_watching_it_says_nothing(self, factory: Any) -> None:
        """The pair. One shape moves — the watched part now takes in the bed — and the sack
        is tracked, reaches the bed on no frame, and the load is a genuine zero again."""
        session_id, result = self._run(factory, watched=scenarios.LOADING_ZONE)

        assert result.frames_with_sacks == result.frames_processed
        assert result.frames_with_sacks_outside_zone == 0
        assert _row(factory, session_id).net_count == 0
        assert _coverage_notes(factory, session_id) == []


def _watched_part_only(watched: list[tuple[float, float]]) -> dict:
    """A camera with a watched part drawn and **no** hand-traced truck bed.

    SAC-78's setup, and the state a camera is in on the day it is connected: with no bed,
    FS-306 has to derive the counting region from a detected truck, so the truck detection
    is the only thing that can produce one.
    """
    return {
        "current": {
            "loading_zone": [[x / FRAME_W, y / FRAME_H] for x, y in watched],
            "bed_band": {
                "y1": scenarios.BED_BAND[0] / FRAME_H,
                "y2": scenarios.BED_BAND[1] / FRAME_H,
            },
        }
    }


class TestALiveLoadCanAlsoHitTheFifthState:
    """SAC-78's state, reached live — where it is worse than on an upload, because it needs
    no bed traced and so is reachable on a camera nobody has calibrated yet.

    The watched part comes out of `camera.calibration`, which the live worker reads through
    the same `calibration_store` the upload worker uses, so a shape drawn to exclude the
    truck is a camera misconfiguration that surfaces on the next real load — carrying, until
    this state existed, a sentence saying no truck had been in shot.
    """

    def _run(self, factory: Any, *, watched: list[tuple[float, float]]) -> tuple[int, Any]:
        calibration = _watched_part_only(watched)
        area_id, camera_id = _camera(factory, calibration=calibration)
        session_id = _open_load(factory, area_id)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=calibration,
            frames=WORKER_FRAMES,
            # A truck in shot for the whole stream, and a sack sitting inside the watched
            # part throughout — so the sack is tracked on every frame either way and none
            # of the numbers below can be about it.
            script=_script(WORKER_FRAMES, truck=range(WORKER_FRAMES)),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        )
        result = worker.run()
        _finalize(factory, session_id)
        return session_id, result

    def test_a_truck_the_watched_part_shuts_out_says_so_in_a_loads_words(
        self, factory: Any
    ) -> None:
        from app.services.counting_region import NOTE_TRUCK_NOT_WATCHED

        session_id, result = self._run(factory, watched=WATCHED_LEFT_OF_THE_BED)

        # The measurement, as the pipeline took it: no region on any frame, the sack tracked
        # on all of them, and the truck discarded on all of them.
        assert result.frames_with_region == 0
        assert result.frames_with_sacks == result.frames_processed
        assert result.frames_with_vehicle_outside_zone == result.frames_processed

        notes = _coverage_notes(factory, session_id)
        assert [note["kind"] for note in notes] == [NOTE_TRUCK_NOT_WATCHED]
        message = notes[0]["message"]
        # The claim that used to be made about this load, gone.
        assert "no whole truck was ever in shot" not in message
        assert "a truck was in shot but outside the part of the picture" in message
        # This load's own share of discards, not the worker's.
        assert f"{LOAD_FRAMES} of the {LOAD_FRAMES} frames looked at" in message
        assert str(WORKER_FRAMES) not in message
        # And the words of a load, not of a file that could be put through again.
        assert "on this load" in message
        assert "file" not in message.lower()

    def test_the_same_truck_inside_the_watched_part_says_nothing(self, factory: Any) -> None:
        """The pair. One shape moves — the watched part now takes the truck in — and the
        region is derived on every frame, so the load is a genuine zero and is met with
        silence. The count is 0 on both runs, so nothing but the record differs."""
        session_id, result = self._run(factory, watched=scenarios.LOADING_ZONE)

        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_vehicle_outside_zone == 0
        assert _row(factory, session_id).net_count == 0
        assert _coverage_notes(factory, session_id) == []

    def test_a_load_with_no_truck_in_shot_at_all_keeps_the_missing_bed_sentence(
        self, factory: Any
    ) -> None:
        """**The criterion this fix is most likely to break**, live: the same uncalibrated
        camera watching a yard with no truck in it.

        Nothing was discarded because nothing was there, so case 1's sentence is true and
        must be what the load carries. Differs from the first test in the script and in one
        number, and a fifth state that fired on any regionless load would fail here.
        """
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        )
        result = worker.run()
        _finalize(factory, session_id)

        assert result.frames_with_region == 0
        assert result.frames_with_vehicle_outside_zone == 0
        notes = _coverage_notes(factory, session_id)
        assert [note["kind"] for note in notes] == [NOTE_NO_TRUCK_BED]
        assert "no whole truck was ever in shot" in notes[0]["message"]

    def test_the_discards_are_this_loads_own_and_not_the_workers(self, factory: Any) -> None:
        """The windowing, on the counter this ticket adds, over the fixture built for it.

        The worker sees the truck outside the watched part on all 80 frames of the stream;
        the load is attached for 20 of them. Unwindowed, the note would read 66 of 66 — a
        proportion measured over a different truck's frames, which is a number that looks
        like evidence and is not.
        """
        from app.services.counting_region import NOTE_TRUCK_NOT_WATCHED

        calibration = _watched_part_only(WATCHED_LEFT_OF_THE_BED)
        area_id, camera_id = _camera(factory, calibration=calibration)
        first = _open_load(factory, area_id, "Vehicle 1")
        second = _open_load(factory, area_id, "Vehicle 2")
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=calibration,
            frames=TWO_LOADS_FRAMES,
            script=_script(TWO_LOADS_FRAMES, truck=range(TWO_LOADS_FRAMES)),
            assignments=FakeAssignments(
                {
                    FIRST_OPENS: first,
                    FIRST_CLOSES: NO_SESSION,
                    SECOND_OPENS: second,
                    SECOND_CLOSES: NO_SESSION,
                }
            ),
        )
        result = worker.run()
        _finalize(factory, first)
        _finalize(factory, second)

        assert result.frames_with_vehicle_outside_zone == TWO_LOADS_FRAMES, "the lifetime figure"
        first_note = _coverage_notes(factory, first)[0]
        second_note = _coverage_notes(factory, second)[0]
        assert first_note["kind"] == NOTE_TRUCK_NOT_WATCHED
        assert second_note["kind"] == NOTE_TRUCK_NOT_WATCHED
        assert f"{FIRST_SPAN} of the {FIRST_SPAN} frames looked at" in first_note["message"]
        assert f"{SECOND_SPAN} of the {SECOND_SPAN} frames looked at" in second_note["message"]
        # Three distinct strings, so no assertion above can be satisfied by another's value.
        assert FIRST_SPAN != SECOND_SPAN
        assert str(FIRST_SPAN) not in second_note["message"]
        assert str(UNWINDOWED_AT_SECOND_CLOSE) not in second_note["message"]
        assert str(TWO_LOADS_FRAMES) not in second_note["message"]


class TestAPartialLoadReportsItsOwnProportion:
    """AC3. Not gated on the count being zero: a load that counted 2 of 9 because the truck
    was only in shot at the end is the same fault, quieter."""

    def test_a_truck_in_shot_for_part_of_the_load_says_which_part(self, factory: Any) -> None:
        truck_from = 27
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=range(truck_from, WORKER_FRAMES)),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        )
        result = worker.run()
        _finalize(factory, session_id)

        notes = _coverage_notes(factory, session_id)
        assert len(notes) == 1
        # Its OWN kind. `NO_TRUCK_BED` on a load whose sentence says the truck WAS in shot
        # for half of it would be a label contradicting the text under it.
        assert notes[0]["kind"] == NOTE_PART_OF_THE_VIDEO
        message = notes[0]["message"]
        # The denominator is the load's, not the worker's.
        assert f"of the {LOAD_FRAMES} frames looked at" in message
        assert str(WORKER_FRAMES) not in message
        # And the numerator is inside the window the fixture allows: the truck was scripted
        # into shot for the last 24 of the load's 48 frames, and a region cannot have
        # existed on a frame there was no truck on.
        in_shot = CLOSES_AT - truck_from
        assert 0 < _numerator(message, LOAD_FRAMES) <= in_shot
        assert 0 < result.frames_with_region < result.frames_processed


# ── 2: the counters belong to the load, not to the worker ──────────────────────

#: Two loads inside one uninterrupted stream, and the numbers that separate a per-load
#: reading from a worker-lifetime one. The first load is attached for 40 frames and the
#: second for 20, so no assertion below can be satisfied by the other load's figure, and
#: neither can be satisfied by the 80-frame stream they both sit in.
TWO_LOADS_FRAMES = 80
FIRST_OPENS, FIRST_CLOSES = 2, 42
SECOND_OPENS, SECOND_CLOSES = 46, 66
FIRST_SPAN = FIRST_CLOSES - FIRST_OPENS
SECOND_SPAN = SECOND_CLOSES - SECOND_OPENS
#: What the unwindowed reading would say at the second load's close, and the reason this
#: fixture exists: 66 is not 20, and `TRUCK_SEEN_PART_OF_THE_TIME` is not `NO_TRUCK_BED`.
UNWINDOWED_AT_SECOND_CLOSE = SECOND_CLOSES


class TestCountersAreThisLoadsOwn:
    """AC4 — and the reason SAC-75 was a separate ticket from the upload fix.

    One `CameraPipeline` and one `PipelineResult` serve every load this worker will ever
    see, so `frames_with_region` and `frames_with_sacks` are worker-lifetime figures.
    Attributing them to one load would state a proportion measured over a different span,
    which is the failure shape this project keeps finding: a number that looks like
    evidence and is not.
    """

    def _two_loads(self, factory: Any, *, truck: range | None) -> tuple[int, int, PipelineResult]:
        area_id, camera_id = _camera(factory, calibration=None)
        first = _open_load(factory, area_id, "Vehicle 1")
        second = _open_load(factory, area_id, "Vehicle 2")
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=TWO_LOADS_FRAMES,
            script=_script(TWO_LOADS_FRAMES, truck=truck),
            assignments=FakeAssignments(
                {
                    FIRST_OPENS: first,
                    FIRST_CLOSES: NO_SESSION,
                    SECOND_OPENS: second,
                    SECOND_CLOSES: NO_SESSION,
                }
            ),
        )
        result = worker.run()
        _finalize(factory, first)
        _finalize(factory, second)
        return first, second, result

    def test_each_load_reports_the_frames_it_was_actually_open_for(self, factory: Any) -> None:
        """Two loads, one worker, no truck in shot at any point — so both get a note and
        the only thing that can distinguish them is the span each was measured over.

        The two figures are 40 and 20 and the stream is 80, so every one of the three
        possible answers is a different string. Without the per-load re-basing the second
        load would report 66 of 66: its own 20 frames plus the first load's 40 plus the 6
        between them.
        """
        first, second, result = self._two_loads(factory, truck=None)

        assert result.frames_processed == TWO_LOADS_FRAMES
        assert result.frames_with_sacks == TWO_LOADS_FRAMES, "the lifetime figure, for contrast"

        first_message = _coverage_notes(factory, first)[0]["message"]
        second_message = _coverage_notes(factory, second)[0]["message"]
        assert f"{FIRST_SPAN} of the {FIRST_SPAN} frames looked at" in first_message
        assert f"{SECOND_SPAN} of the {SECOND_SPAN} frames looked at" in second_message
        # The two really are different numbers, so the assertions above cannot both be
        # satisfied by one shared value.
        assert FIRST_SPAN != SECOND_SPAN
        assert str(FIRST_SPAN) not in second_message
        assert str(UNWINDOWED_AT_SECOND_CLOSE) not in second_message
        assert str(TWO_LOADS_FRAMES) not in second_message

    def test_a_second_load_that_could_be_counted_is_not_given_the_first_loads_fault(
        self, factory: Any
    ) -> None:
        """The same two loads with a truck arriving for the second one, and the strongest
        form of the same check: the second load must be met with **silence**.

        Its region existed on every frame it was open for, so there is nothing to say. Carry
        the first load's frames into it and the reading becomes 20 of 66 — a region for part
        of the run — and the load is handed `TRUCK_SEEN_PART_OF_THE_TIME`: a sentence about
        a truck arriving late, on a load whose truck was there the whole time, generated
        entirely out of a different truck's frames.
        """
        first, second, result = self._two_loads(
            factory, truck=range(SECOND_OPENS, TWO_LOADS_FRAMES)
        )

        # The first load still says its piece, so this is not silence from a dead writer.
        assert [note["kind"] for note in _coverage_notes(factory, first)] == [NOTE_NO_TRUCK_BED]
        assert _coverage_notes(factory, second) == []
        # And the lifetime reading at the second load's close really was partial, which is
        # what the unwindowed version would have reported on it.
        assert 0 < result.frames_with_region < result.frames_processed


class TestTheArithmeticOfAWindow:
    """`RegionCounters`, on its own. The end-to-end tests above pin the behaviour; this
    pins the one line that could be wrong in a way they would report as something else."""

    def test_a_span_is_the_difference_between_two_readings(self) -> None:
        """Every field, with a different arithmetic in each, so a `since` that windowed
        three of the four and passed the fourth through whole could not pass this."""
        opened = RegionCounters(
            frames_analysed=40,
            frames_with_region=40,
            frames_with_sacks=40,
            frames_with_sacks_thrown_away=4,
            frames_with_truck_thrown_away=11,
        )
        closed = RegionCounters(
            frames_analysed=66,
            frames_with_region=40,
            frames_with_sacks=66,
            frames_with_sacks_thrown_away=9,
            frames_with_truck_thrown_away=28,
        )

        span = closed.since(opened)

        assert span == RegionCounters(
            frames_analysed=26,
            frames_with_region=0,
            frames_with_sacks=26,
            frames_with_sacks_thrown_away=5,
            frames_with_truck_thrown_away=17,
        )

    def test_every_counter_the_decision_needs_is_windowed(self) -> None:
        """A measurement added to `RegionReport` and not to `RegionCounters` would be
        reported over the worker's lifetime while its neighbours were reported over the
        load — one honest number beside three, in one sentence, with nothing saying which.

        `RegionReport` takes no defaults, so the field names are the contract: this asserts
        the two sets agree rather than that some particular count of them is right.
        """
        import dataclasses

        from app.services.counting_region import RegionReport

        needed = {
            field.name
            for field in dataclasses.fields(RegionReport)
            if field.name.startswith("frames_")
        }
        windowed = {field.name for field in dataclasses.fields(RegionCounters)}

        assert needed <= windowed, f"not windowed per load: {sorted(needed - windowed)}"

    def test_the_pipelines_own_counters_are_left_where_they_are(self) -> None:
        """Reading, not zeroing. These counters are also what a worker-lifetime report and
        the failure log are taken from, so a note that got its numbers by resetting them
        would be correct at the cost of making every other reader of them wrong."""
        result = PipelineResult()
        result.frames_processed = 12
        result.frames_with_region = 5
        result.frames_with_sacks = 9

        RegionCounters.read(result).since(RegionCounters())

        assert (result.frames_processed, result.frames_with_region, result.frames_with_sacks) == (
            12,
            5,
            9,
        )

    def test_a_counter_that_went_backwards_does_not_produce_a_negative_proportion(self) -> None:
        """Cannot happen — they only increase — and a lie is a worse failure than a crash:
        `-4 of the 96 frames looked at` is a sentence somebody would act on."""
        span = RegionCounters(frames_analysed=3).since(RegionCounters(frames_analysed=10))

        assert span.frames_analysed == 0


# ── 3: the note on the record, and the load page's contract ────────────────────


class TestTheNoteOnTheLoadsRecord:
    def _noted_load(self, factory: Any) -> int:
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        ).run()
        _finalize(factory, session_id)
        return session_id

    def test_the_note_is_shaped_like_every_other_session_note(self, factory: Any) -> None:
        """`GET /api/sessions/{id}` returns this array verbatim and the load page reads all
        three fields, so a note missing one of them renders as a blank caveat."""
        note = _coverage_notes(factory, self._noted_load(factory))[0]

        assert set(note) == {"kind", "message", "at"}
        datetime.fromisoformat(note["at"])

    def test_the_kind_is_the_literal_the_load_page_matches_on(self, factory: Any) -> None:
        """A wire value, asserted as a LITERAL. Comparing it against the constant that
        produced it cannot fail when the constant itself is what moved — mutation testing
        of the upload side collapsed both kinds to one string and 24 tests passed."""
        assert _coverage_notes(factory, self._noted_load(factory))[0]["kind"] == "NO_TRUCK_BED"

    def test_it_is_appended_and_does_not_erase_what_finalising_already_wrote(
        self, factory: Any
    ) -> None:
        """A load can reach this point already carrying notes — `_finalize` writes the
        unverified-count note, and the operator's Start/End presses leave their own. A
        read-modify-write of `sessions.notes` would drop whichever landed in the window,
        and one of the things it could drop is "count may be incomplete"."""
        from app.services.sessions import SessionNote

        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        SqlSessionStore(factory).append_note(
            session_id,
            SessionNote(kind="MANUAL_END", message="operator pressed End Loading", ts=1000.0),
        )
        LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
        ).run()
        _finalize(factory, session_id)

        kinds = [note["kind"] for note in (_row(factory, session_id).notes or [])]
        assert kinds == ["MANUAL_END", NOTE_NO_TRUCK_BED]

    def test_a_load_that_reopens_does_not_collect_a_second_contradictory_note(
        self, factory: Any
    ) -> None:
        """FS-403: a completed load reopens when its vehicle returns inside half an hour,
        which reaches this worker as an attach to an id it has already closed.

        Two notes on one load would each be measured over one half of it and would disagree
        about the same truck — and the load page renders every one it finds, so the operator
        would be shown both.
        """
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            assignments=FakeAssignments(
                {3: session_id, 20: NO_SESSION, 30: session_id, 55: NO_SESSION}
            ),
        ).run()
        _finalize(factory, session_id)

        notes = _coverage_notes(factory, session_id)
        assert len(notes) == 1, [note["message"] for note in notes]
        # The first span, 17 frames — the one that was measured when the load first closed.
        assert "17 of the 17 frames looked at" in notes[0]["message"]

    def test_a_worker_stopped_mid_load_writes_nothing_about_it(self, factory: Any) -> None:
        """The load is still open. `no sacks were counted on this load` about a truck still
        at the bay would be a false statement about a count nobody has finished taking —
        and the supervisor restarts workers routinely, so this is the ordinary case."""
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            # Opens, and never closes: the stream ends with the load still attached.
            assignments=FakeAssignments({OPENS_AT: session_id}),
        ).run()

        assert _row(factory, session_id).status == "ACTIVE"
        assert _coverage_notes(factory, session_id) == []

    def test_a_load_this_worker_analysed_no_frames_of_is_a_different_fault(
        self, factory: Any
    ) -> None:
        """A worker that starts up, adopts the load already open for its area, and learns on
        its very first frame that the load has closed — the ordinary shape of a supervisor
        restart landing next to a truck leaving.

        It analysed none of that load, so its region count is empty for a reason that has
        nothing to do with the truck bed, and sending its operator to trace one would send
        them to fix the wrong thing. Same rule as an upload that decoded no frames.
        """
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            assignments=FakeAssignments({0: NO_SESSION}),
        )
        # Exactly what `run()` does with `assignments.current(factory)` before the loop.
        worker.coverage.follow(session_id, worker.result)
        worker.run()
        _finalize(factory, session_id)

        assert _coverage_notes(factory, session_id) == []

    def test_but_a_load_of_one_frame_is_still_a_load_with_nowhere_to_count(
        self, factory: Any
    ) -> None:
        """The boundary from the other side, so the test above cannot be satisfied by a
        writer that has simply stopped working. One frame analysed and no region on it is a
        thin measurement, not an absent one, and the fix it names is still the right one."""
        area_id, camera_id = _camera(factory, calibration=None)
        session_id = _open_load(factory, area_id)
        LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=None,
            frames=WORKER_FRAMES,
            script=_script(WORKER_FRAMES, truck=None),
            assignments=FakeAssignments({OPENS_AT: session_id, OPENS_AT + 1: NO_SESSION}),
        ).run()
        _finalize(factory, session_id)

        notes = _coverage_notes(factory, session_id)
        assert [note["kind"] for note in notes] == [NOTE_NO_TRUCK_BED]
        assert "1 of the 1 frames looked at" in notes[0]["message"]


# ── 4: the words, and where the decision comes from ───────────────────────────


class TestTheLiveWordingIsTrueOfALiveLoad:
    """Every sentence has to be true in its own state and in no other. An upload can be
    put through again; a truck that has been driven away cannot."""

    def _live_messages(self) -> list[str]:
        from app.services.counting_region import LiveLoadReport

        def report(**overrides: Any) -> LiveLoadReport:
            """A live load that COULD be counted, so every case below has to move a field.

            Same trick as `test_unexplained_zero._report`: a helper whose default already
            spoke would let a mutation that fires on everything pass all of these.
            """
            return LiveLoadReport(
                **{
                    "frames_analysed": 48,
                    "frames_with_region": 48,
                    "frames_with_sacks": 48,
                    "frames_with_sacks_thrown_away": 0,
                    "frames_with_truck_thrown_away": 0,
                    "bed_traced": True,
                    "camera_named": True,
                    "region_provisional": False,
                    # SAC-80. A generously traced bed, below the threshold, for the same
                    # reason as every other default here: case 7 has to be moved off to fire.
                    "bed_covers_watched": 0.62,
                    # SAC-80 round 5. True, so case 8 is gated only by the line above — which
                    # keeps it measurable, so case 8 also has to be moved off to fire.
                    "watched_traced": True,
                    **overrides,
                }
            )

        assert report().message() is None, "the helper's default must be the silent case"
        reports = [
            # 1: nowhere to count, sacks seen — the shipped fault
            report(frames_with_region=0, bed_traced=False),
            # 1: nowhere to count, nothing seen
            report(frames_with_region=0, frames_with_sacks=0, bed_traced=False),
            # 1: a bed that was marked out and covers nothing
            report(frames_with_region=0),
            # 3: a truck in shot for part of the load
            report(frames_with_region=20, bed_traced=False),
            # 4 (SAC-76): the bed and the watched part drawn where they do not meet
            report(frames_with_sacks=0, frames_with_sacks_thrown_away=40),
            # 5 (SAC-78): no bed, and the watched part drawn where the truck is not
            report(frames_with_region=0, bed_traced=False, frames_with_truck_thrown_away=40),
            # 6: no bed, a detector that cannot see a truck, so the load was counted
            # against the whole picture, a guess. The only one of the six that is not about a
            # zero, which is why its live wording is the hardest of the six to get right: the
            # load WAS counted, so "so the next load can be counted" would be false here.
            report(bed_traced=False, region_provisional=True),
            # 7 (SAC-80): a bed marked out over the whole of the watched part. Like case 6
            # this is not about a zero — the load has a total — and its live wording has the
            # same trap: "so the next load can be counted" would be false, because this one
            # WAS counted, against a bed that told nothing apart from anything.
            report(bed_covers_watched=1.0),
        ]
        messages = [report_.message() or "" for report_ in reports]
        assert all(messages), "every state above must produce a sentence"
        return messages

    def test_it_never_tells_a_mill_to_re_upload_a_live_load(self) -> None:
        """The one sentence that is false on this path, and the reason `LiveLoadReport`
        exists at all: there is no file, and the screen that would take one holds nothing
        about the truck that has just left."""
        for message in self._live_messages():
            assert "file" not in message.lower(), message
            assert "upload" not in message.lower(), message
            assert "footage" not in message.lower(), message

    def test_it_calls_the_thing_a_load(self) -> None:
        for message in self._live_messages():
            assert "video" not in message.lower(), message
        assert "on this load" in self._live_messages()[0]

    def test_the_wording_carries_no_jargon(self) -> None:
        """The operator's word for it is the truck bed. Same rule the upload wording is
        held to, applied to the wording that is new."""
        banned = ("zone", "calibration", "FS-306", "FS-103", "region", "degenerate", "bbox")
        for message in self._live_messages():
            for word in banned:
                assert word.lower() not in message.lower(), f"{word!r} in {message!r}"


class TestOnlyOnePlaceDecides:
    """The judgement is `counting_region`'s and is not re-implemented here.

    Asserted behaviourally rather than by reading the source: what matters is not that
    `LiveLoadReport` subclasses something, it is that it cannot reach a different verdict
    from the upload path on the same measurements. A second copy of the case analysis would
    pass a `isinstance` check and fail this one the first time either copy was edited.
    """

    @pytest.mark.parametrize(
        (
            "region",
            "sacks",
            "thrown_away",
            "trucks_thrown_away",
            "bed_traced",
            "provisional",
            "covers",
            "watched_traced",
        ),
        [
            (0, 48, 0, 0, False, False, None, True),
            (0, 0, 0, 0, False, False, None, True),
            (0, 48, 0, 0, True, False, 0.62, True),
            (20, 48, 0, 0, False, False, None, True),
            (48, 48, 0, 0, True, False, 0.62, True),
            (48, 0, 0, 0, True, False, 0.62, True),
            (48, 0, 40, 0, True, False, 0.62, True),
            (48, 0, 2, 0, True, False, 0.62, True),
            (0, 48, 0, 40, False, False, None, True),
            (0, 48, 0, 2, False, False, None, True),
            (48, 48, 0, 0, False, True, None, True),
            (48, 0, 0, 0, False, True, None, True),
            (0, 48, 0, 0, False, True, None, True),
            # SAC-80. Case 7, and the two neighbours that must NOT be it — the threshold
            # exactly, which fires, and a hair under, which is silence.
            (48, 48, 0, 0, True, False, 1.0, True),
            (48, 48, 0, 0, True, False, 0.95, True),
            (48, 48, 0, 0, True, False, 0.949, True),
            # SAC-80 round 5. Case 8 and the state it must be told apart from: an
            # unmeasurable watched part that WAS drawn, and a camera with none drawn, which
            # watches the whole frame on purpose and gets no note.
            (48, 48, 0, 0, True, False, None, True),
            (48, 48, 0, 0, True, False, None, False),
        ],
        ids=[
            "nowhere to count, sacks seen",
            "nowhere to count, nothing seen",
            "a bed that covers nothing",
            "a truck for part of it",
            "a region throughout, sacks seen",
            "a genuine zero",
            "the bed and the watched part do not meet",
            "a few sacks carried past the edge",
            "the truck shut out of the watched part",
            "a truck driving past the edge",
            "a guessed bed that counted",
            "a guessed bed that counted nothing",
            "a guessed bed that never resolved",
            "a bed marked out over the whole watched part",
            "a bed at the threshold exactly",
            "a generously marked-out bed, just inside",
            "a watched part that cannot be measured",
            "no watched part drawn at all",
        ],
    )
    def test_the_live_report_reaches_the_upload_paths_verdict(
        self,
        region: int,
        sacks: int,
        thrown_away: int,
        trucks_thrown_away: int,
        bed_traced: bool,
        provisional: bool,
        covers: float | None,
        watched_traced: bool,
    ) -> None:
        from app.services.counting_region import LiveLoadReport, RegionReport

        shape: dict[str, Any] = {
            "frames_analysed": 48,
            "frames_with_region": region,
            "frames_with_sacks": sacks,
            "frames_with_sacks_thrown_away": thrown_away,
            "frames_with_truck_thrown_away": trucks_thrown_away,
            "bed_traced": bed_traced,
            "camera_named": True,
            "region_provisional": provisional,
            "bed_covers_watched": covers,
            # SAC-80 round 5. Part of the SHAPE both reports are built from, so the parity
            # this test is for covers case 8 as well: a watched part the upload path calls
            # unusable and the live path calls fine would be the same drift by a new route.
            "watched_traced": watched_traced,
        }
        upload, live = RegionReport(**shape).note(), LiveLoadReport(**shape).note()

        assert (upload is None) == (live is None), "one speaks where the other is silent"
        if upload is not None and live is not None:
            assert upload["kind"] == live["kind"]
            # Same state, same measurements, different words — which is the entire
            # difference there is licence for.
            assert upload["message"] != live["message"]


#: A camera calibrated the way the dashboard calibrates one: the whole frame as the watched
#: part, no traced bed, and a counting line. `BedTracer` posts exactly this shape —
#: `{watched: WHOLE_FRAME, bed: []}` plus the line — so this is not a contrived state but
#: the state of every camera set up through the product since 31 August.
#:
#: The line is vertical at x = 140 of 320 with the truck side to the right, so the fixtures'
#: `OUTSIDE` (60, 145) and `INSIDE` (225, 145) sit either side of it with 80 px of clearance.
LINE_ONLY_CALIBRATION = {
    "current": {
        "loading_zone": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        "bed_band": {
            "y1": scenarios.BED_BAND[0] / FRAME_H,
            "y2": scenarios.BED_BAND[1] / FRAME_H,
        },
        "counting_line": {
            "a": [140.0 / FRAME_W, 0.05],
            "b": [140.0 / FRAME_W, 0.95],
            "inside": [0.8, 0.5],
        },
    }
}


class TestALiveLoadOnALineCameraIsNotToldItsCountWasAGuess:
    """SAC-157 round 4, and the live path had **no** coverage of this at all.

    Round 3 moved the line exclusion into the note predicates and populated
    `RegionReport.counts_on_a_line` from two places: `UploadRunner._region_note` for a file
    and `LoadCoverage.__init__` for a live load. Review deleted BOTH and the whole suite
    stayed green — `grep -c counts_on_a_line tests/test_live_zero_note.py` was 0. So the
    live half of the fix was defended by nothing, on the path a mill meets first: somebody
    connects a camera, draws a line, and the first real truck of the day closes.

    This is the pair that kills that mutant. It goes through `FrameHandler` and
    `LoadCoverage` — the worker's own parts, wired as `run()` wires them — so a test here
    fails if the flag is dropped anywhere between the stored calibration and the note.
    """

    def _run(self, factory: Any, calibration: dict) -> tuple[int, Any]:
        from app.vision.pipeline import counting_engine_for

        area_id, camera_id = _camera(factory, calibration=calibration)
        session_id = _open_load(factory, area_id)
        pixels = calibration_from_stored(calibration, FRAME_W, FRAME_H)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=calibration,
            frames=WORKER_FRAMES,
            # No truck, and one sack carried across the line during the load window: with no
            # bed and a sack-only class map the region is the provisional whole frame, which
            # is the state case 6 is about — so this load WOULD carry `TRUCK_BED_GUESSED` if
            # the line were not excluded, and the pair below proves that is what decides it.
            script=_carried_across_the_line(WORKER_FRAMES),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
            # What production would hand this camera. On the line calibration this is a
            # `LineCrossingCounter`; on the no-line one it is the zone FSM.
            fsm=counting_engine_for(pixels, FsmParams()),
            # The shipped model's class map, and it must be set through the constructor:
            # `LoadCoverage` reads `uses_provisional_region` once when `FrameHandler` builds
            # it, so stamping the detector after `LiveWorker(...)` returned left this load
            # reported as NOT provisional — and the control test then FAILED loudly, losing
            # its `TRUCK_BED_GUESSED`, which is exactly what a pair is for. Not silent.
            class_map={0: "sack"},
        )
        result = worker.run()
        _finalize(factory, session_id)
        return session_id, result

    def test_a_line_camera_gets_no_note_about_being_counted_against_the_whole_picture(
        self, factory: Any
    ) -> None:
        """The load an operator sees. `TRUCK_BED_GUESSED` says the sacks "were counted
        against the whole picture and not against the truck bed", and on this camera each
        crossing was decided by the line — `LineCrossingCounter.step` never reads
        `frame.vehicles`. Its own remedy is "draw the counting line", so before round 3 it
        told this operator to re-create the state that produced it.
        """
        session_id, result = self._run(factory, LINE_ONLY_CALIBRATION)

        # The precondition, measured rather than assumed: the region really is the
        # provisional whole frame, so case 6's predicate holds on everything except the line.
        assert result.frames_with_region == result.frames_processed > 0
        # SAC-157 round 5. **The count came from the LINE, not from the zone FSM.**
        # `LineCrossingCounter._event` stamps `vehicle_key="counting-line"`
        # (`line_counter.py:57, 319`); the zone FSM stamps a bed or `vehicle-<id>` key.
        # Without this the `fsm=counting_engine_for(...)` argument was inert — review deleted
        # it and all 49 tests here still passed — so the pair proved that note suppression
        # follows the stored calibration and NOT that the count was by crossing. Suppressing
        # `TRUCK_BED_GUESSED` while the ZONE FSM decided the total is precisely the state in
        # which suppressing it would be wrong.
        assert _committed_vehicle_keys(factory, session_id) == {LINE_VEHICLE_KEY}, (
            "this load's counts did not come from the counting line, so the note this test "
            "asserts is absent was suppressed on a camera whose total the ZONE FSM decided"
        )
        assert _coverage_notes(factory, session_id) == [], (
            "a live load counted BY CROSSING must not be told it was counted against the "
            "whole picture — and this is the path a mill meets first"
        )

    def test_the_same_camera_without_the_line_does_get_that_note(self, factory: Any) -> None:
        """The other half, and the reason the first is about the line rather than about the
        fixture. One key comes out of the stored calibration and the note comes back."""
        from app.services.counting_region import NOTE_BED_GUESSED

        no_line = {"current": dict(LINE_ONLY_CALIBRATION["current"])}
        del no_line["current"]["counting_line"]

        session_id, result = self._run(factory, no_line)

        assert result.frames_with_region == result.frames_processed > 0
        notes = _coverage_notes(factory, session_id)
        assert [note["kind"] for note in notes] == [NOTE_BED_GUESSED], (
            "the guessed-region note must still fire on a camera with no line — otherwise "
            "the test above passes because nothing fires here at all"
        )
        # A load's words, not a file's: the live subclass is what built this.
        assert "on this load" in notes[0]["message"]


class TestALineCameraIsNotToldItsCountCoversPartOfTheLoad:
    """SAC-157 round 4. Case 3's exclusion, which round 3 shipped with no test at all.

    Review deleted `if self.counts_on_a_line: return False` from `region_was_partial` and
    the whole suite stayed green. Two of the three exclusions round 3 added
    were pinned by the probes it wrote; this one was not, and I added it on my own
    initiative after sweeping the field space, then wrote probes for the two states review
    had named. This module's own doctrine is explicit about that
    (`RegionReport.truck_was_never_watched`'s docstring in `counting_region.py`): "a clause
    that changes no note anybody reads is a clause a suite that only asks for notes will not
    defend."

    **Why the clause is right.** `TRUCK_SEEN_PART_OF_THE_TIME` says the count "is a count of
    that part and not of the whole load". On a line camera it is a count of the whole load:
    `LineCrossingCounter.step` tests every sack against the line on every frame and never
    reads `frame.vehicles`, so a region that came and went restricted nothing. Telling an
    operator otherwise sends them to re-shoot footage for a completeness problem their count
    does not have.

    **Why it is reachable**, which is what makes an untested clause a live one rather than a
    dead one: it needs a vehicle-capable detector (`sack-detector-north-out-v1`,
    `coco-context-yolov8m/n`), no traced bed, and a truck in shot for part of the load — so
    FS-306 derives a region for some frames and not others.
    """

    TRUCK_IN_SHOT = range(0, 20)

    def _run(self, factory: Any, calibration: dict) -> tuple[int, Any]:
        from app.vision.pipeline import counting_engine_for

        area_id, camera_id = _camera(factory, calibration=calibration)
        session_id = _open_load(factory, area_id)
        pixels = calibration_from_stored(calibration, FRAME_W, FRAME_H)
        worker = LiveWorker(
            factory,
            camera_id=camera_id,
            calibration=calibration,
            frames=WORKER_FRAMES,
            # The truck leaves part-way through the load window (frames 3-51), so the
            # region is derived for some of this load's frames and not others.
            script=_carried_across_the_line(WORKER_FRAMES, truck=self.TRUCK_IN_SHOT),
            assignments=FakeAssignments({OPENS_AT: session_id, CLOSES_AT: NO_SESSION}),
            fsm=counting_engine_for(pixels, FsmParams()),
            # Vehicle-capable, so FS-306 is in force and the region comes from the truck
            # rather than from the provisional whole frame.
            #
            # **It changes nothing on this fixture, and the first version of this comment
            # claimed it did** ("Without this the region is on every frame and case 3 cannot
            # arise at all"). False: `ScriptedDetector` carries no `class_map`, so
            # `counting_classes_of` answers None, `_detector_can_emit_vehicle()` reads
            # unknown as "assume it can emit anything" and returns True, and
            # `uses_provisional_region` is already False — the vehicle-derived branch is
            # taken either way. Deleting this line leaves every test in this file passing.
            #
            # It stays because a fixture should say what the camera IS rather than lean on a
            # default that happens to agree, and the assertion below now pins that: if the
            # unknown-detector default is ever flipped, this test says so instead of quietly
            # becoming a provisional-region test wearing a vehicle-capable label.
            class_map={0: "sack", 1: "vehicle"},
        )
        assert worker.pipeline.uses_provisional_region is False, (
            "this class is about a region derived from a detected truck (FS-306). With the "
            "provisional whole-frame region the region is on every frame, case 3's predicate "
            "cannot hold, and the test below would pass for the wrong reason."
        )
        result = worker.run()
        _finalize(factory, session_id)
        return session_id, result

    def test_a_partial_region_says_nothing_on_a_camera_that_counts_on_a_line(
        self, factory: Any
    ) -> None:
        session_id, result = self._run(factory, LINE_ONLY_CALIBRATION)

        # Case 3's predicate is a region on some frames and not others. This reads the
        # WORKER-LIFETIME counters, and `LoadCoverage` builds the note from a delta over the
        # LOAD's own span — so the two are not the same measurement.
        #
        # **Round 4 called this "measured rather than assumed" and it is weaker than that.**
        # Review proved it: with `TRUCK_IN_SHOT = range(0, 3)` — the truck gone before the
        # load even opens at frame 3 — this assertion still holds while the load's own span
        # is `frames_with_region=0`, a case-1 run and not a case-3 one. The thing that
        # actually pins the fixture is the CONTROL test below, which asserts the load's note
        # is `TRUCK_SEEN_PART_OF_THE_TIME` and quotes the load's own frames. Kept as a cheap
        # sanity check on the worker, labelled for what it is.
        #
        # Getting the load's span here would mean reaching into `LoadCoverage`'s private
        # deltas; the pair is the honest way to pin it and the pair is what does.
        assert 0 < result.frames_with_region < result.frames_processed, (
            f"the worker never saw a partial region at all: "
            f"{result.frames_with_region} of {result.frames_processed}"
        )
        # SAC-157 round 12. The engine that produced the count, asserted — because review
        # deleted this class's `fsm=counting_engine_for(...)` argument and every test in the
        # docstring's own harness stayed green. Round 5 closed exactly this hole for the
        # sibling class above and left it open here.
        #
        # Without it, "case 3 is suppressed on a line camera" is indistinguishable from
        # "case 3 is suppressed while the ZONE fsm decided the total" — the note under test
        # would be right for a load counted by the wrong engine, which is this feature's
        # whole subject.
        assert _committed_vehicle_keys(factory, session_id) == {LINE_VEHICLE_KEY}, (
            "this load's counts did not come from the line counter. The note asserted below "
            "is about a line camera's coverage, so a count produced by the zone FSM makes it "
            "true of the wrong thing. Check the `fsm=` argument on the worker above."
        )
        assert _coverage_notes(factory, session_id) == [], (
            "a line camera counted every crossing on every frame, so its count covers the "
            "whole load — a note saying it covers part of it is false about the number"
        )

    def test_the_same_load_without_the_line_does_report_its_proportion(self, factory: Any) -> None:
        """The pair, and the reason the test above is about the line and not the fixture.
        One key comes out of the stored calibration and the note comes back."""
        from app.services.counting_region import NOTE_PART_OF_THE_VIDEO

        no_line = {"current": dict(LINE_ONLY_CALIBRATION["current"])}
        del no_line["current"]["counting_line"]

        session_id, result = self._run(factory, no_line)

        assert 0 < result.frames_with_region < result.frames_processed
        notes = _coverage_notes(factory, session_id)
        assert [note["kind"] for note in notes] == [NOTE_PART_OF_THE_VIDEO], (
            "the partial-region note must still fire without a line — otherwise the test "
            "above passes because nothing fires here at all"
        )
        # A load's words, and its own frames rather than the worker's.
        assert "part of this load" in notes[0]["message"]
