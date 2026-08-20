"""A count of zero must never be indistinguishable from a count that could not be attempted.

## The measured failure

The product owner's own mill video went through `POST /api/uploads` with the shipped
`sack-detector-cuval-v1.onnx`:

    frames analysed        1775 of 3699
    frames with sack boxes 1770  (99.7%), mean 2.13 per frame, 0.84-0.92 confidence
    blue "+1" boxes        0
    net count              0
    status                 COMPLETED
    alerts                 0
    notes                  none explaining it

A hand tally of the same clip is **9**. The detector saw sacks on virtually every frame,
the system counted zero, and it reported COMPLETED with green dots and nothing said.

The mechanism was never in doubt. Without a hand-traced bed, FS-306 derives the counting
region from a **detected vehicle**, and the shipped detector has no `vehicle` class at all
(`{"0": "sack"}`) — a class histogram over 11 frames of that clip: `sack` 31, `human` 4,
`road_vehicle` 1, `vehicle` **0**. No vehicle, no region; no region and `counting_fsm` can
never find a sack inside anything. With the bed traced once, the same clip returned 8.
`upload_worker_main._upload_calibration`'s own docstring already called it "a region that
holds nothing, which reads as a confident zero".

So the mechanism was understood and **the silence was the defect**. These tests are about
the silence.

## Why the suite missed it

`tests/fixtures/scenarios.py` has carried `NO_VEHICLE` — sacks moving with no vehicle in
the frame — since SAC-12, with `expected_loads=0`, and `test_pipeline.py` asserts that zero
on every run. The suite therefore *pinned the fault as correct behaviour*: it checked that
the number was 0 and never asked whether anything said why. That scenario is reused below
for the opposite purpose, because the geometry is exactly right and only the question was
wrong.

## What each part pins

1. **The decision** (`RegionReport`) — which of the three states a run ended in, including
   the one that must stay silent. A note on every zero is worth what no note is worth.
2. **The measurement** (`CameraPipeline`) — that the two per-frame counters the decision
   rests on are the real thing, taken over a real MP4 with a real FSM, and that they come
   out DIFFERENT for footage that could be counted and footage that could not.
3. **The report** (`UploadRunner`) — that the sentence reaches `sessions.notes`, which is
   what the load's page renders, for the same footage that produced the zero.
4. **The progress bar** — the smaller version of the same dishonesty, in the same run.

Every fixture is paired: the failing case and its neighbour that must NOT fire, with
different values, because a fixture where right and wrong agree is this project's most
repeated defect.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import Camera, LoadingArea, MediaAsset, SessionRow, Upload
from app.services.counting_region import (
    COUNT_COVERAGE_KINDS,
    NOTE_NO_TRUCK_BED,
    NOTE_PART_OF_THE_VIDEO,
    RegionReport,
)
from app.services.events import EventCommitter
from app.services.upload_worker_main import _upload_calibration
from app.services.uploads import UploadRunner
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.pipeline import CameraPipeline, PipelineResult
from app.vision.stream import FileSource, Frame, Sampler, SourceHealth
from app.vision.tracker import TrackerBundle
from tests.fixtures import scenarios
from tests.fixtures.scenarios import BED_BAND, FPS, FRAME_H, FRAME_W, LOADING_ZONE, Scenario

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


# ── Part 1: which kind of zero is this ─────────────────────────────────────────


def _report(**overrides: Any) -> RegionReport:
    """A run that COULD count: region on every frame, sacks throughout, bed traced.

    Deliberately the silent case, so every test below has to move a field to make its
    message appear. A helper whose default already fired would let a mutation that fires
    on everything pass every test in this class.
    """
    return RegionReport(
        **{
            "frames_analysed": 1775,
            "frames_with_region": 1775,
            "frames_with_sacks": 1770,
            "bed_traced": True,
            "camera_named": True,
            **overrides,
        }
    )


class TestWhichKindOfZeroThisIs:
    def test_a_genuine_zero_is_left_alone(self) -> None:
        """Case 2, and the constraint the other cases are worth nothing without.

        A region that was there throughout and nothing crossing it is a real answer to a
        real question. A warning printed on every zero is exactly as informative as no
        warning, so this must stay None — and it is the assertion that fails if the
        diagnosis is widened to "the count was zero".
        """
        assert _report().note() is None
        assert _report().message() is None

    def test_a_zero_with_nowhere_to_count_names_the_missing_bed(self) -> None:
        message = _report(frames_with_region=0, bed_traced=False).message()
        assert message is not None
        assert "truck bed has not been marked out for this camera" in message
        assert "put the file through again" in message

    def test_and_says_the_sacks_were_there_all_along(self) -> None:
        """The contradiction, in the system's own numbers. This is the whole ticket.

        Sacks in the picture on 1,770 of 1,775 frames beside a count of nothing is
        something the run can see about itself, and reporting the missing bed without it
        leaves the operator unable to tell this from a video of an empty yard.
        """
        message = _report(frames_with_region=0, bed_traced=False).message()
        assert message is not None
        assert "1,770 of the 1,775 frames looked at" in message
        assert "not about the video" in message

    def test_a_zero_with_no_sacks_in_it_does_not_claim_there_were_sacks(self) -> None:
        """The same state with an honest difference: nothing was seen, so nothing is said.

        Paired with the test above and differing in one field, because a message that
        mentioned sacks unconditionally would pass that one and be false here.
        """
        message = _report(frames_with_region=0, bed_traced=False, frames_with_sacks=0).message()
        assert message is not None
        assert "truck bed has not been marked out" in message
        assert "frames looked at" not in message
        assert "Sacks were in the picture" not in message

    def test_a_file_with_no_camera_named_is_told_to_name_one(self) -> None:
        """A different fix, because a different thing is missing.

        Telling somebody to mark out the bed on a camera they never named sends them
        looking for a screen that is not there.
        """
        message = _report(frames_with_region=0, bed_traced=False, camera_named=False).message()
        assert message is not None
        assert "Say which camera this footage came from" in message
        assert "has not been marked out for this camera" not in message

    def test_a_bed_that_covers_nothing_is_not_reported_as_an_unmarked_one(self) -> None:
        """The third fix. Reachable only through a bed that scales to no area on this
        frame size — the calibration endpoint refuses one at save time — and worth a
        branch anyway: answering it with either sentence above would send an operator to
        redo work they had already done, or to a camera they had already named."""
        message = _report(frames_with_region=0).message()
        assert message is not None
        assert "covers nothing on this video's picture" in message
        assert "has not been marked out" not in message

    def test_a_region_that_came_and_went_reports_the_proportion(self) -> None:
        """Case 3. Not gated on the count: a load that counted 2 of 9 because the truck
        was only in shot at the end is the same fault, quieter."""
        note = _report(frames_with_region=412).note()
        assert note is not None
        assert note["kind"] == NOTE_PART_OF_THE_VIDEO
        message = _report(frames_with_region=412).message()
        assert message is not None
        assert "412 of the 1,775 frames looked at" in message
        assert "not of the whole file" in message

    def test_a_region_present_throughout_is_not_reported_as_partial(self) -> None:
        """The boundary, from the other side: 1,775 of 1,775 is not a partial count."""
        assert _report(frames_with_region=1775).message() is None

    def test_a_run_that_analysed_nothing_is_a_different_fault(self) -> None:
        """A file that decoded no frames has an empty region count for a reason that has
        nothing to do with the truck bed, and sending its operator to trace one would send
        them to fix the wrong thing."""
        assert _report(frames_analysed=0, frames_with_region=0, frames_with_sacks=0).note() is None

    def test_the_note_is_shaped_like_every_other_session_note(self) -> None:
        note = _report(frames_with_region=0, bed_traced=False).note()
        assert note is not None
        assert set(note) == {"kind", "message", "at"}
        assert note["kind"] == NOTE_NO_TRUCK_BED
        # Parses as a timestamp — the load page and the archive both read this field.
        datetime.fromisoformat(note["at"])

    def test_the_two_kinds_are_distinct_and_pinned_as_stored(self) -> None:
        """The kinds are wire values, so they are asserted as LITERALS.

        Every other assertion here compares a note's kind against the constant that
        produced it, which cannot fail when the constant itself is what moved: mutation
        testing collapsed both kinds to one string and all 24 tests passed. A kind is
        written into `sessions.notes`, comes back out of `GET /api/sessions/{id}`, and is
        matched by name in `frontend/src/components/Caveats.tsx` — the literals are the
        contract, and the pair being DISTINCT is the point of there being two.
        """
        assert NOTE_NO_TRUCK_BED == "NO_TRUCK_BED"
        assert NOTE_PART_OF_THE_VIDEO == "TRUCK_SEEN_PART_OF_THE_TIME"
        assert COUNT_COVERAGE_KINDS == {"NO_TRUCK_BED", "TRUCK_SEEN_PART_OF_THE_TIME"}

        nowhere = _report(frames_with_region=0, bed_traced=False).note()
        partial = _report(frames_with_region=412).note()
        assert nowhere is not None and partial is not None
        assert nowhere["kind"] == "NO_TRUCK_BED"
        assert partial["kind"] == "TRUCK_SEEN_PART_OF_THE_TIME"

    def test_the_load_page_renders_every_kind_this_module_writes(self) -> None:
        """A note kind nothing on screen matches is a note nobody sees.

        The load page filters `sessions.notes` by kind (`Caveats.tsx`, `COUNT_NOTE_KINDS`),
        so a kind added here and not added there is written to the record and rendered by
        nothing — which is the exact failure this whole change exists to end, reintroduced
        one layer further out. Read from the real file, in the manner of
        `test_palette_parity.py`: it is the weaker claim that the two DECLARATIONS agree,
        and it catches the realistic mistake, which is editing one of them.
        """
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Caveats.tsx"
        ).read_text(encoding="utf-8")
        declared = source.split("COUNT_NOTE_KINDS = [", 1)[1].split("]", 1)[0]
        rendered = {value.strip().strip("'\"") for value in declared.split(",") if value.strip()}
        assert rendered == set(COUNT_COVERAGE_KINDS), (
            f"the load page renders {sorted(rendered)} but this module writes "
            f"{sorted(COUNT_COVERAGE_KINDS)}"
        )

    def test_the_wording_carries_no_jargon(self) -> None:
        """The operator's word for it is the truck bed. Checked because every earlier
        attempt at this message reached for the words in the code."""
        banned = ("zone", "calibration", "FS-306", "FS-103", "region", "degenerate", "bbox")
        for report in (
            _report(frames_with_region=0, bed_traced=False),
            _report(frames_with_region=0, camera_named=False, bed_traced=False),
            _report(frames_with_region=0),
            _report(frames_with_region=412),
        ):
            message = report.message() or ""
            assert message
            for word in banned:
                assert word.lower() not in message.lower(), f"{word!r} in {message!r}"


# ── Part 2: the two numbers the diagnosis rests on ─────────────────────────────


def _bed_calibration(box: tuple[float, float, float, float]) -> dict:
    """A camera calibration with the bed traced by hand, in stored 0-1 form."""
    x1, y1, x2, y2 = box
    return {
        "current": {
            "loading_zone": [[x / FRAME_W, y / FRAME_H] for x, y in LOADING_ZONE],
            "bed_band": {"y1": BED_BAND[0] / FRAME_H, "y2": BED_BAND[1] / FRAME_H},
            "fixed_bed_zone": [
                [x1 / FRAME_W, y1 / FRAME_H],
                [x2 / FRAME_W, y1 / FRAME_H],
                [x2 / FRAME_W, y2 / FRAME_H],
                [x1 / FRAME_W, y2 / FRAME_H],
            ],
        }
    }


#: The bed of the scenario truck, as an operator would trace it: the vehicle bbox
#: intersected with the bed band. `INSIDE` falls in it and `OUTSIDE` does not, so a clip
#: analysed against it must produce the SAME count the vehicle-derived region produces.
TRACED_BED = (150.0, 100.0, 300.0, 190.0)


def _camera(factory: Any, *, calibration: dict | None) -> int:
    with factory() as db:
        area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"cam-{uuid4().hex[:8]}",
            area_id=area.id,
            stream_url="file://fixture",
            is_primary=True,
            status="OK",
            calibration=calibration,
        )
        db.add(camera)
        db.commit()
        return int(camera.id)


def _upload_session(factory: Any) -> int:
    with factory() as db:
        row = SessionRow(
            type="UPLOAD",
            vehicle_label="Vehicle 1",
            status="PROCESSING",
            started_at=datetime.now(UTC),
            notes=[],
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _pipeline(
    scenario: Scenario,
    video: Path,
    *,
    factory: Any,
    session_id: int,
    camera_id: int | None,
    fps: int = FPS,
) -> CameraPipeline:
    """The real upload pipeline over a real file, with only the detector scripted.

    Same components `upload_worker_main.build_pipeline_factory` assembles, and the same
    `_upload_calibration` — so the seam this ticket is about (a camera's traced bed, or its
    absence, reaching the counting region) is exercised rather than described. The detector
    is scripted for the reason the whole scenario suite scripts it: the counting outcome
    then follows from known geometry instead of from an unvalidated model.
    """
    sampler = Sampler(pipeline_fps=fps, may_shed=False)
    return CameraPipeline(
        camera_id=None,  # an upload event carries no camera id — FS-809
        session_id=session_id,
        vehicle_label="Vehicle 1",
        # No `nominal_fps` override, exactly as `build_pipeline_factory` builds it: the
        # source reads the file's OWN frame rate, which is what makes the sampler really
        # thin a 25 fps clip. Pinning it to the pipeline rate would emit every frame and
        # quietly delete the thinning these tests are partly about.
        source=FileSource(str(video), sampler=sampler),
        detector=scenario.detector(),
        tracker=TrackerBundle(),
        fsm=CountingFsm(FsmParams()),
        calibration=_upload_calibration(factory, camera_id, video),
        sink=EventCommitter(factory, publisher=None),
        source_tag="UPLOAD",
        retain=None,
        measure_health=False,
        sampler=sampler,
    )


class TestThePipelineMeasuresWhetherItCouldCountAtAll:
    """`frames_with_region` and `frames_with_sacks`, over a real MP4 and a real FSM."""

    def test_footage_with_no_truck_and_no_traced_bed_had_nowhere_to_count(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The shipped fault, measured: sacks on every frame, a region on none, net zero.

        `scenarios.NO_VEHICLE` is the mill camera's situation exactly — sacks moving with
        nothing vehicle-shaped in shot — and the suite has been asserting its zero as
        correct since SAC-12.
        """
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "no-truck.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenarios.NO_VEHICLE,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=None),
        )
        result = pipeline.run()

        assert result.frames_processed > 20
        assert result.frames_with_region == 0
        # The contradiction, as two numbers from one run.
        assert result.frames_with_sacks == result.frames_processed
        assert [event.kind for event in result.events] == []

    def test_the_same_footage_with_the_bed_traced_counts_it(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The paired fixture. One field of the camera row differs and all three numbers
        move: a region on every frame, and a count where there was none."""
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "no-truck-traced.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            scenarios.NO_VEHICLE,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )
        result = pipeline.run()

        assert result.frames_with_region == result.frames_processed
        assert result.frames_with_sacks == result.frames_processed
        assert [event.kind for event in result.events] == ["LOAD"]

    def test_a_truck_in_shot_for_part_of_the_run_is_measured_as_part(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Case 3's fixture, and it must be strictly between the other two.

        The truck arrives half way through, so a count taken from this file covers the
        second half. `0 < region < processed` is the whole distinction, so the assertion
        is on both bounds.
        """
        arriving = _late_truck_scenario()
        video = arriving.write_video(tmp_path / "late-truck.mp4")
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            arriving,
            video,
            factory=factory,
            session_id=session_id,
            camera_id=_camera(factory, calibration=None),
        )
        result = pipeline.run()

        assert 0 < result.frames_with_region < result.frames_processed

    def test_a_frame_that_failed_is_in_neither_numerator_nor_denominator(self) -> None:
        """A proportion whose halves are counted at different moments can exceed 1.

        `_process` raises after the zones are derived for every frame here, so a
        numerator incremented where the facts are known — rather than beside
        `frames_processed` — would report a region on frames the run never finished.
        """
        result = PipelineResult(retain=None)
        pipeline = _exploding_pipeline()
        for _ in pipeline.iter_frames(result):
            pass
        assert result.frames_failed > 0
        assert result.frames_processed == 0
        assert result.frames_with_region == 0
        assert result.frames_with_sacks == 0


def _late_truck_scenario() -> Scenario:
    """A clip whose truck only appears half way through.

    Built by hand rather than added to `ALL_SCENARIOS`: that list is the golden counting
    table and every entry of it carries an expected count this scenario has no business
    asserting.
    """
    from app.vision.detect import Detection, ScriptedDetector

    frames = 60
    arrives = 30

    class _LateTruck(Scenario):
        def detection_script(self) -> list[list[Detection]]:
            script = super().detection_script()
            for index in range(arrives):
                script[index] = [d for d in script[index] if d.class_name != "vehicle"]
            return script

        def detector(self) -> ScriptedDetector:
            return ScriptedDetector(self.detection_script())

    return _LateTruck(
        name="truck_arrives_late",
        frames=frames,
        tracks=[scenarios.Track(track_id=1, waypoints=[(0, scenarios.INSIDE)])],
        vehicle=True,
    )


def _exploding_pipeline() -> CameraPipeline:
    """A pipeline whose every frame fails AFTER the zones for it are known.

    A truck and a sack are detected on each of the four frames, so both counters would be
    incremented by a numerator placed next to `_derive_zones`; the FSM then raises, so
    `frames_processed` stays 0. That is the mismatch the placement guards against.
    """
    import numpy as np

    from app.services.events import CommitSink
    from app.vision.detect import Detection
    from app.vision.pipeline import Calibration

    class _Source:
        def __init__(self) -> None:
            self.health = SourceHealth()

        def frames(self) -> Any:
            for index in range(4):
                yield Frame(
                    image=np.zeros((FRAME_H, FRAME_W, 3), np.uint8),
                    ts=100.0 + index,
                    video_ts=float(index),
                    index=index,
                )

        def close(self) -> None:
            return None

    class _Detector:
        model_version_name = "boom"

        def detect(self, image: Any) -> list[Detection]:
            return [
                Detection(bbox=scenarios.VEHICLE_BBOX, confidence=0.95, class_name="vehicle"),
                Detection(bbox=(220.0, 140.0, 244.0, 164.0), confidence=0.9, class_name="sack"),
            ]

    class _AngryFsm(CountingFsm):
        def step(self, frame: Any) -> Any:
            raise RuntimeError("this frame is not going to finish")

    return CameraPipeline(
        camera_id=None,
        session_id=1,
        vehicle_label="Vehicle 1",
        source=_Source(),
        detector=_Detector(),
        tracker=TrackerBundle(),
        fsm=_AngryFsm(FsmParams()),
        calibration=Calibration(loading_zone=LOADING_ZONE, bed_band=BED_BAND),
        sink=CommitSink(),
        measure_health=False,
        retain=None,
    )


# ── Part 3: the sentence reaches the load's record ─────────────────────────────


def _queued_upload(factory: Any, video: Path, *, camera_id: int | None, frames: int) -> int:
    with factory() as db:
        asset = MediaAsset(
            kind="UPLOAD_SRC",
            path=str(video),
            size_bytes=video.stat().st_size,
            ts_start=datetime.now(UTC),
            retention_until=None,
        )
        db.add(asset)
        db.flush()
        row = Upload(
            filename=video.name,
            size_bytes=video.stat().st_size,
            status="QUEUED",
            progress=0.0,
            total_frames=frames,
            source_asset_id=asset.id,
            camera_id=camera_id,
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _queued_upload_without_file(factory: Any) -> int:
    """An upload row whose stored file is a stub.

    `UploadRunner.run` refuses to start when the file is gone, and a pipeline that never
    decodes anything does not care what is in it — so eighteen bytes is a video here.
    """
    import tempfile

    stub = Path(tempfile.mkdtemp()) / "stub.mp4"
    stub.write_bytes(b"not really a video")
    return _queued_upload(factory, stub, camera_id=None, frames=3)


def _run_upload(
    factory: Any,
    scenario: Scenario,
    video: Path,
    *,
    camera_id: int | None,
    publisher: Any = None,
    fps: int = FPS,
) -> tuple[int, SessionRow]:
    """One upload, all the way through the real `UploadRunner`."""
    upload_id = _queued_upload(factory, video, camera_id=camera_id, frames=scenario.frames)

    def make(*, session_id: int, path: Path, camera_id: int | None = None) -> CameraPipeline:
        return _pipeline(
            scenario,
            path,
            factory=factory,
            session_id=session_id,
            camera_id=camera_id,
            fps=fps,
        )

    runner = UploadRunner(factory, pipeline_factory=make, publisher=publisher, progress_every=5)
    session_id = runner.run(upload_id)
    assert session_id is not None
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        db.expunge(row)
    return upload_id, row


def _region_notes(row: SessionRow) -> list[dict]:
    return [note for note in (row.notes or []) if note["kind"] in COUNT_COVERAGE_KINDS]


class TestAnUploadSaysWhyItCountedNothing:
    """The assertion that could not have passed before: the reason lands on the record.

    `sessions.notes` is what `GET /api/sessions/{id}` returns and what the load's page
    renders (`frontend/src/components/Caveats.tsx`), so a note here is a sentence on the
    screen the operator is looking at when they ask why it says nothing.
    """

    def test_the_zero_arrives_with_its_reason(self, factory: Any, tmp_path: Path) -> None:
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "silent.mp4")
        _, row = _run_upload(
            factory,
            scenarios.NO_VEHICLE,
            video,
            camera_id=_camera(factory, calibration=None),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 0
        notes = _region_notes(row)
        assert len(notes) == 1
        message = notes[0]["message"]
        assert "truck bed has not been marked out for this camera" in message
        assert "Sacks were in the picture on" in message

    def test_a_load_that_could_be_counted_says_nothing_extra(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The same footage, the same code path, one field of the camera row different —
        and no note at all, because the count is now an answer rather than an absence.

        This is the pair that makes the test above mean something: a diagnosis that fired
        on every finished upload would satisfy it and fail here.
        """
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "counted.mp4")
        _, row = _run_upload(
            factory,
            scenarios.NO_VEHICLE,
            video,
            camera_id=_camera(factory, calibration=_bed_calibration(TRACED_BED)),
        )

        assert row.status == "COMPLETED"
        assert row.net_count == 1
        assert _region_notes(row) == []

    def test_a_genuine_zero_stays_a_bare_zero(self, factory: Any, tmp_path: Path) -> None:
        """A truck in shot throughout and nothing put on it. The count is nothing and
        nothing is the answer, so the record gains no sentence."""
        empty = Scenario(name="empty_bed", frames=36, tracks=[], vehicle=True)
        video = empty.write_video(tmp_path / "empty.mp4")
        _, row = _run_upload(factory, empty, video, camera_id=_camera(factory, calibration=None))

        assert row.net_count == 0
        assert _region_notes(row) == []

    def test_a_file_with_no_camera_named_is_told_to_name_one(
        self, factory: Any, tmp_path: Path
    ) -> None:
        video = scenarios.NO_VEHICLE.write_video(tmp_path / "no-camera.mp4")
        _, row = _run_upload(factory, scenarios.NO_VEHICLE, video, camera_id=None)

        notes = _region_notes(row)
        assert len(notes) == 1
        assert "Say which camera this footage came from" in notes[0]["message"]

    def test_a_partial_count_is_not_reported_as_a_whole_one(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The quieter half of the same fault: a count that IS non-zero and still covers
        only part of the file. Not gated on the count being zero, which is why this case
        exists at all."""
        arriving = _late_truck_scenario()
        video = arriving.write_video(tmp_path / "late.mp4")
        _, row = _run_upload(factory, arriving, video, camera_id=_camera(factory, calibration=None))

        notes = _region_notes(row)
        assert len(notes) == 1
        # Its OWN kind: `NO_TRUCK_BED` on a load whose message says the truck WAS in shot
        # would be a label contradicting the sentence under it.
        assert notes[0]["kind"] == NOTE_PART_OF_THE_VIDEO
        assert "only in shot for part of this video" in notes[0]["message"]
        assert "frames looked at" in notes[0]["message"]

    def test_the_reason_is_the_first_note_a_reader_meets(self, factory: Any) -> None:
        """Ordering, because it is a fact about a screen. The record opens with the file's
        name; the sentence that decides whether the number means anything must come before
        the per-track counting notes rather than after a list of them.

        Driven by a pipeline that produces BOTH kinds of note, and that is the point of the
        fixture. Asserted against a run of `scenarios.NO_VEHICLE` this test PASSED with the
        ordering reversed: that footage yields no per-track notes, so first and last are the
        same position and right and wrong are the same value. Found by mutation, which is
        the only way that class of fixture is ever found.
        """
        from app.vision.counting_fsm import FsmNote

        class _Noting:
            """No region, sacks throughout, and three per-track notes on the way."""

            retain: int | None = None

            def iter_frames(self, result: Any) -> Any:
                for index in range(3):
                    result.frames_processed += 1
                    result.frames_with_sacks += 1
                    result.notes.append(FsmNote(kind="GHOST_EXIT", track_id=7, ts=float(index)))
                    yield object()

        upload_id = _queued_upload_without_file(factory)
        runner = UploadRunner(factory, pipeline_factory=lambda **_: _Noting(), progress_every=5)
        session_id = runner.run(upload_id)
        assert session_id is not None
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            kinds = [note["kind"] for note in row.notes or []]

        assert kinds[0] == "UPLOAD_SOURCE"  # written when the session opens
        assert kinds[1] == NOTE_NO_TRUCK_BED
        assert kinds[2:] == ["GHOST_EXIT"] * 3


# ── Part 4: a bar that stops at 48% on a finished job ──────────────────────────


class Spy:
    """Records what the browser would be told. `set` is here because `UploadPreview`
    mirrors frames through the same client, and a publisher missing it would have this
    run logging a warning per analysis for a reason unrelated to what is being tested."""

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.keys: dict[str, Any] = {}

    def publish(self, channel: str, message: bytes | str) -> object:
        self.messages.append(json.loads(message if isinstance(message, str) else message.decode()))
        return None

    def set(self, key: str, value: Any, **kwargs: Any) -> object:
        self.keys[key] = value
        return None

    def delete(self, *keys: str) -> object:
        for key in keys:
            self.keys.pop(key, None)
        return None


def _clip_at(path: Path, *, frames: int, fps: int) -> Path:
    """A real MP4 at a chosen frame rate, so the sampler really thins it."""
    import cv2
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (FRAME_W, FRAME_H))
    try:
        for index in range(frames):
            image = np.full((FRAME_H, FRAME_W, 3), 90, dtype=np.uint8)
            image[::8, :, :] = 150
            cv2.putText(
                image, f"f{index}", (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1
            )
            writer.write(image)
    finally:
        writer.release()
    return path


class TestProgressIsInTheSameUnitAsItsDenominator:
    """The secondary fault from the same run, and the same shape as the first.

    Progress was *frames ANALYSED ÷ frames in the FILE*. The sampler analyses at
    `pipeline.fps`, so on the 25 fps mill video 1,775 of 3,699 frames were analysed and a
    finished job reported 48%; `_with_eta` derives its estimate from that same fraction, so
    it promised about twice the work that was left. A bar that stops at 48% on a completed
    job is the same dishonesty as a zero with no reason beside it, in a smaller place.
    """

    #: 25 fps in, 12 fps analysed. Chosen because it is the mill video's own ratio, and
    #: because the wrong answer (0.48) and the right one (1.0) are nowhere near each other.
    SOURCE_FPS = 25
    FRAMES = 100

    def test_a_finished_upload_reports_a_finished_bar(self, factory: Any, tmp_path: Path) -> None:
        video = _clip_at(tmp_path / "fast.mp4", frames=self.FRAMES, fps=self.SOURCE_FPS)
        blank = Scenario(name="blank", frames=self.FRAMES, tracks=[], vehicle=False)
        spy = Spy()
        upload_id, _ = _run_upload(factory, blank, video, camera_id=None, publisher=spy, fps=FPS)

        analysed = [m for m in spy.messages if m["status"] in ("PROCESSING", "COMPLETED")]
        # The last thing the browser is told, and the row the API reads back.
        assert analysed[-1]["progress"] == pytest.approx(1.0, abs=0.02)
        with factory() as db:
            assert db.get(Upload, upload_id).progress == pytest.approx(1.0, abs=0.001)

    def test_the_analysed_count_is_still_reported_honestly(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The fix must not paper over the thinning: fewer frames ARE looked at than the
        file holds, and that is a fact about the analysis worth keeping. What changed is
        which of the two numbers is divided by the file's frame count."""
        video = _clip_at(tmp_path / "fast2.mp4", frames=self.FRAMES, fps=self.SOURCE_FPS)
        blank = Scenario(name="blank2", frames=self.FRAMES, tracks=[], vehicle=False)
        session_id = _upload_session(factory)
        pipeline = _pipeline(
            blank, video, factory=factory, session_id=session_id, camera_id=None, fps=FPS
        )
        result = pipeline.run()

        # Really thinned — this is what made the old numerator wrong.
        assert result.frames_processed < self.FRAMES * 0.75
        assert result.frames_processed > 10
        # And the source knows how much of the file it read, which is the honest numerator.
        assert pipeline.source.frames_decoded == self.FRAMES

    def test_progress_tracks_the_file_and_not_the_thinning(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Mid-run, not only at the end: an operator watches this bar move.

        Under the old numerator every intermediate reading was low by the same factor, so
        the bar crawled to 48% and stopped. Each reading here has to be at least the
        analysed fraction it replaced, and the last one has to be whole.
        """
        video = _clip_at(tmp_path / "fast3.mp4", frames=self.FRAMES, fps=self.SOURCE_FPS)
        blank = Scenario(name="blank3", frames=self.FRAMES, tracks=[], vehicle=False)
        spy = Spy()
        _run_upload(factory, blank, video, camera_id=None, publisher=spy, fps=FPS)

        readings = [
            m["progress"]
            for m in spy.messages
            if m["status"] == "PROCESSING" and m["progress"] is not None
        ]
        assert readings, "the run published no progress at all"
        # Non-decreasing, and it gets all the way there.
        assert readings == sorted(readings)
        assert max(readings) > 0.9
        # Every reading is the decode position: with `progress_every=5` analysed frames,
        # roughly 5 * 25/12 ≈ 10 frames of the file per checkpoint.
        assert readings[0] > 5 / self.FRAMES
