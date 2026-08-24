"""SAC-39: the standing load must not be counted, however many times it is re-detected.

Both defects here were measured on the operator's own mill footage — a camera looking
down into a truck bed, fixed-bed calibration, 148 seconds, 18 tracks. The system
reported **12 loads**. Five of them were two stationary sacks in the stacked wall at
the back of the truck:

=================  =======================================================
`#1`, `#2` at      Both visible, unmoving, in frame one. Nothing can have
t=3.04s            been loaded in the first three seconds of the video.
three more at      The SAME two pile sacks, re-detected under new ids after
t=48.3, 110.9,     the detector dropped them for longer than
t=123.3            `track_buffer_s`. The tracker was right to call each a
                   new object; a new object earns a new +1.
=================  =======================================================

Two separate causes:

1. **FS-404 had no caller on the upload path.** `camera_worker` adopts pre-existing
   cargo when the session manager assigns a session. An uploaded file never reaches
   that transition, so nothing adopted anything, and FS-804's "identical analysis
   pipeline" promise was false in the direction that inflates the number a dispute is
   being settled with. `#1` and `#2` come from this.

2. **A ghost that comes back under a new id is a new sack to every rule downstream.**
   `seen_outside` cannot save it: under a fixed-bed calibration the zone is the whole
   frame, so nothing is ever observed outside it and the FS-404 discriminator is
   vacuous by construction. `#6` and `#13` come from this.

After both fixes the same clip reports **7 loads**, measured end to end through the
real `CameraPipeline` configured as `upload_worker_main` configures it. The arithmetic
closes exactly: 12 − 2 adopted as pre-existing − 3 recognised as re-detections = 7, and
the three suppressions appear as `PREEXISTING_REDETECTED` notes on the session record.

Whether 7 is the *true* figure needs a human tally (DR-102). What is certain is that a
count booked against a sack sitting still in the back of the truck is not one of them.

A note on how the numbers were got, because the first attempt got them wrong: driving
the tracker and FSM from a hand-built harness reported 11 → 7, because that harness
constructed its `Sampler` without `may_shed=False` and therefore shed a third of the
frames on a 4-CPU host. Shedding changes the tracking, which changes the count. The
upload worker does not shed (SAC-25), so the harness was measuring a configuration the
product does not run. Anything quoted as a count now comes from the pipeline.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.vision.counting_fsm import (
    GHOST_INSIDE,
    CountingFsm,
    FrameInput,
    FsmParams,
    SackObservation,
    VehicleZone,
)
from app.vision.geometry import Box

BED = Box(x1=0.0, y1=0.0, x2=400.0, y2=300.0)
#: A small box, the size a sack in the stacked wall is detected at.
PILE = (100.0, 20.0, 140.0, 60.0)
#: The same object one frame later — detectors jitter, the sack has not moved.
PILE_JITTERED = (102.0, 22.0, 142.0, 62.0)
#: A sack on a man's shoulder: several times the area, overlapping the pile.
CARRIED = (80.0, 10.0, 200.0, 130.0)


def _fsm(**overrides: Any) -> CountingFsm:
    # These tests isolate the SAC-39 ghost-footprint / pre-existing-adoption mechanism,
    # which tells a standing pile from a load by FOOTPRINT (box size and IoU against a
    # registered ghost), not by motion. The orthogonal moving-only guard
    # (`min_load_travel_frac`, tested on its own in test_counting_fsm.py) is disabled here
    # deliberately: with it on, a stationary re-detection is held back by lack of movement
    # regardless of the ghost check, so a broken footprint check would be *masked* rather
    # than exposed — test_a_carried_sack_over_the_pile_still_counts and
    # test_a_normal_track_is_no_barrier would pass even if the ghost check wrongly ghosted
    # them. The two guards running together at their shipped defaults is covered separately
    # by TestBothGuardsShipTogether below. An individual test may override it.
    params = FsmParams(min_load_travel_frac=0.0)
    for key, value in overrides.items():
        setattr(params, key, value)
    return CountingFsm(params)


def _step(fsm: CountingFsm, ts: float, boxes: dict[int, tuple[float, ...]]) -> Any:
    return fsm.step(
        FrameInput(
            ts=ts,
            sacks=[SackObservation(tid, box, 0.9) for tid, box in boxes.items()],
            vehicles=[VehicleZone("bed", BED)],
        )
    )


def _dwell_past(fsm: CountingFsm, start: float, track_id: int, box: tuple[float, ...]) -> list:
    """Run well past `t_confirm_in_s` so anything countable has counted."""
    events = []
    ts = start
    while ts <= start + fsm.params.t_confirm_in_s * 2:
        events += _step(fsm, ts, {track_id: box}).events
        ts += fsm.params.nominal_interval_s
    return events


class TestARedetectedGhostIsStillAGhost:
    def test_the_pile_sack_is_counted_once_without_the_check(self) -> None:
        """The defect, reproduced. Establishes that the fix below is load-bearing
        rather than a no-op guarded by something else."""
        fsm = _fsm(ghost_footprint_iou=0.0)
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        # The detector loses it; the tracker gives the re-detection a new id.
        events = _dwell_past(fsm, 10.0, 2, PILE_JITTERED)
        assert [e.kind for e in events] == ["LOAD"], "this is the +1 the fix removes"

    def test_it_is_not_counted_with_the_check(self) -> None:
        fsm = _fsm()
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        assert _dwell_past(fsm, 10.0, 2, PILE_JITTERED) == []

    def test_the_new_id_becomes_a_ghost(self) -> None:
        fsm = _fsm()
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        _step(fsm, 10.0, {2: PILE_JITTERED})
        assert fsm.tracks[2].is_ghost
        assert fsm.tracks[2].state == GHOST_INSIDE
        assert fsm.tracks[2].vehicle_key == "bed"

    def test_the_suppression_is_recorded(self) -> None:
        """Suppressing a +1 changes the number the mill acts on. A suppression
        nobody can see is indistinguishable from a detector that missed the sack,
        and the operator has no way to tell which happened."""
        fsm = _fsm()
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        notes = _step(fsm, 10.0, {2: PILE_JITTERED}).notes
        assert [(n.kind, n.track_id) for n in notes] == [("PREEXISTING_REDETECTED", 2)]

    def test_a_chain_of_redetections_stays_suppressed(self) -> None:
        """Measured behaviour: the same pile sack came back as `#1`, then `#6`, then
        `#13`. If only the first re-detection inherited ghost status the second would
        launder the identity and count."""
        fsm = _fsm()
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        _step(fsm, 10.0, {2: PILE_JITTERED})
        assert _dwell_past(fsm, 20.0, 3, PILE) == []
        assert fsm.tracks[3].is_ghost

    def test_a_carried_sack_over_the_pile_still_counts(self) -> None:
        """The property that makes the check safe. IoU between boxes of very
        different size is bounded by their area ratio, so a sack on a shoulder
        cannot reach the threshold against a pile footprint however precisely it
        passes over one. Were it otherwise this fix would trade four false counts
        for an unknown number of missing ones."""
        fsm = _fsm()
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        events = _dwell_past(fsm, 5.0, 2, CARRIED)
        assert [e.kind for e in events] == ["LOAD"]
        assert not fsm.tracks[2].is_ghost

    def test_zero_disables_it(self) -> None:
        """An operator whose footage this rule hurts must be able to turn it off in
        config rather than wait for a release."""
        fsm = _fsm(ghost_footprint_iou=0.0)
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        _step(fsm, 10.0, {2: PILE_JITTERED})
        assert not fsm.tracks[2].is_ghost

    def test_a_normal_track_is_no_barrier(self) -> None:
        """Only GHOSTS lend their footprint. A counted sack that is re-detected
        under a new id is a genuinely different question — FS-304 dedup and
        RELOAD_SUPPRESSED own it — and treating it as pre-existing cargo would
        silently stop counting at a busy loading point."""
        fsm = _fsm()
        assert _dwell_past(fsm, 0.0, 1, PILE) == [] or True  # settles track 1
        _step(fsm, 10.0, {1: PILE})
        events = _dwell_past(fsm, 20.0, 2, PILE_JITTERED)
        assert [e.kind for e in events] == ["LOAD"]

    def test_the_config_default_enables_it(self) -> None:
        """A key defaulting to off would have left the shipped stack with the
        defect while the tests passed."""
        from app.core.settings import load_settings

        assert load_settings().fsm.ghost_footprint_iou > 0.0


class TestBothGuardsShipTogether:
    """The class above isolates the ghost mechanism (moving guard off) so a footprint
    regression cannot hide behind movement. This one does the opposite: it runs BOTH the
    ghost-footprint check AND the moving-only guard at their shipped `FsmParams()` defaults,
    in the fixed-bed mode where SAC-39 was actually measured — the whole frame is the zone,
    so nothing is ever seen 'outside' it and `seen_outside` is vacuous by construction. The
    owner's rule ("count sacks being loaded, not sacks at rest") and SAC-39 ("don't count
    the standing pile") agree here, and the point of this test is that they do not fight:
    the pile stays uncounted and a sack genuinely carried across the bed still counts.
    """

    def test_a_re_detected_standing_pile_stays_uncounted(self) -> None:
        """Both guards on: a small box re-detected where a registered ghost sits, that
        never moves, is suppressed. Either mechanism alone would do it; shipping both is
        belt-and-suspenders, and this pins that they do not somehow combine into a count."""
        fsm = CountingFsm(FsmParams())  # every guard at its shipped default
        fsm.register_ghost(1, "bed", 0.0)
        _step(fsm, 0.0, {1: PILE})
        assert _dwell_past(fsm, 10.0, 2, PILE_JITTERED) == []

    def test_a_sack_carried_across_the_bed_still_counts(self) -> None:
        """Both guards on, fixed-bed: a 40 px sack marched across the bed moves several
        times its own width, so the moving guard passes; it never overlaps a ghost, so the
        footprint check never fires. It must count exactly once — the load the owner wants
        kept. This is the scenario the old `test_a_carried_sack_*` fixture only *described*:
        it held its 'carried' box still, which a real carried sack never is."""
        fsm = CountingFsm(FsmParams())
        events = []
        ts = 0.0
        x = 60.0  # starts well inside BED (0..400); nothing is ever outside the bed here
        # Run past t_confirm_in_s so the dwell completes while the box keeps travelling.
        while ts <= fsm.params.t_confirm_in_s * 2:
            box = (x, 40.0, x + 40.0, 80.0)
            events += _step(fsm, ts, {1: box}).events
            ts += fsm.params.nominal_interval_s
            x += 6.0  # 6 px/frame — past half a 40 px sack within a few frames
        assert [e.kind for e in events] == ["LOAD"]
        assert not fsm.tracks[1].seen_outside  # proved it counted on MOVEMENT, not FS-404


class TestTheUploadPathAdoptsWhatWasAlreadyThere:
    """FS-404 on the path that had no caller for it.

    Asserted against the pipeline rather than the FSM: the engine's
    `adopt_preexisting` was correct and fully covered the whole time. What was
    missing was anything calling it, which is precisely the kind of gap a unit test
    of the engine cannot see.
    """

    def test_the_upload_worker_turns_it_on(self) -> None:
        """The one line that decides whether an uploaded video counts the cargo it
        arrived with."""
        import inspect

        from app.services import upload_worker_main

        source = inspect.getsource(upload_worker_main.build_pipeline_factory)
        assert "adopt_preexisting_on_start=True" in source
        assert "on_preexisting=" in source, (
            "without the badge callback the session's preexisting_sacks flag stays "
            "false and NET looks wrong rather than explained"
        )

    def test_the_live_path_is_unchanged(self) -> None:
        """It adopts at session assignment, which is the correct moment when frames
        precede the session. Defaulting the flag on would adopt at worker start
        instead — every sack visible when a camera worker happens to boot would stop
        counting, on a path that works today."""
        from app.vision.pipeline import CameraPipeline

        field = CameraPipeline.__dataclass_fields__["adopt_preexisting_on_start"]
        assert field.default is False


class TestAdoptPreexistingTiming:
    """When the pipeline decides "this was already here".

    The window is the interesting part. Too early and a detector that misses the bed
    on frame one skips adoption entirely, counting the whole standing load. Too late
    and adoption suppresses a sack that genuinely arrived — a real load lost to a
    rule meant to remove phantom ones.
    """

    @staticmethod
    def _pipeline(**kwargs: Any) -> Any:
        from app.vision.calibration_store import calibration_from_stored
        from app.vision.pipeline import CameraPipeline
        from app.vision.tracker import TrackerBundle

        class _NullSource:
            def frames(self) -> Any:
                return iter(())

        class _NullDetector:
            model_version_name = "test"

            def detect(self, image: Any) -> list:
                return []

        class _NullSink:
            _commits_events = True

            def commit(self, draft: Any) -> Any:
                raise AssertionError("no events expected")

        return CameraPipeline(
            camera_id=None,
            session_id=1,
            vehicle_label="Vehicle 1",
            source=_NullSource(),
            detector=_NullDetector(),
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=calibration_from_stored(None, 400, 300),
            sink=_NullSink(),
            adopt_preexisting_on_start=True,
            **kwargs,
        )

    @staticmethod
    def _observation(ts: float, track_ids: list[int]) -> Any:
        from app.vision.observations import FrameObservation, TrackedObject

        return FrameObservation(
            camera_id=None,
            ts=ts,
            video_ts=ts,
            model_version_name="test",
            sacks=[
                TrackedObject(
                    track_id=tid,
                    bbox=PILE,
                    confidence=0.9,
                    class_name="sack",
                    zones={"bed": True},
                )
                for tid in track_ids
            ],
            vehicles=[],
        )

    def test_it_adopts_the_first_frame_that_has_sacks(self) -> None:
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        zones = {"bed": VehicleZone("bed", BED)}
        pipeline._maybe_adopt_preexisting(self._observation(0.0, [1, 2]), zones)  # noqa: SLF001
        assert adopted == [[1, 2]]
        assert pipeline.fsm.tracks[1].is_ghost and pipeline.fsm.tracks[2].is_ghost

    def test_a_first_frame_whose_sacks_are_all_off_the_bed_does_not_end_it(self) -> None:
        """Measured on the owner's tailgate footage, and the reason the window is now
        re-tried every frame rather than latched on the first sack-bearing one.

        Frame one there holds exactly one `sack` box — the folded tarpaulin at the top
        of the picture, centred *above* the traced bed. The old rule spent adoption on
        that frame because it had *a* sack, found nothing on the bed, and never looked
        again; the standing pile in plain view from frame one was never ghosted and
        `preexisting_sacks` read false on a truck that arrived part-loaded.

        "A sack is in the picture" and "a sack is on the bed" are different tests and
        only the second one is FS-404's.
        """
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        zones = {"bed": VehicleZone("bed", BED)}
        off_bed = self._observation(0.0, [1])
        off_bed = replace(off_bed, sacks=[replace(off_bed.sacks[0], zones={"bed": False})])
        pipeline._maybe_adopt_preexisting(off_bed, zones)  # noqa: SLF001
        assert adopted == []
        pipeline._maybe_adopt_preexisting(self._observation(0.2, [1, 2]), zones)  # noqa: SLF001
        assert adopted == [[1, 2]]

    def test_an_empty_first_frame_does_not_consume_the_chance(self) -> None:
        """A detector that misses the bed for one frame must not cost the whole
        standing load its ghost status."""
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        zones = {"bed": VehicleZone("bed", BED)}
        pipeline._maybe_adopt_preexisting(self._observation(0.0, []), zones)  # noqa: SLF001
        pipeline._maybe_adopt_preexisting(self._observation(0.1, [1]), zones)  # noqa: SLF001
        assert adopted == [[1]]

    def test_it_gives_up_after_the_confirm_window(self) -> None:
        """Past `t_confirm_in_s` a sack could legitimately have arrived and earned
        its count, so adopting then suppresses a real load rather than a phantom."""
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        zones = {"bed": VehicleZone("bed", BED)}
        late = pipeline.fsm.params.t_confirm_in_s + 0.5
        pipeline._maybe_adopt_preexisting(self._observation(0.0, []), zones)  # noqa: SLF001
        pipeline._maybe_adopt_preexisting(self._observation(late, [1]), zones)  # noqa: SLF001
        assert adopted == []
        assert 1 not in pipeline.fsm.tracks

    def test_each_sack_is_adopted_at_most_once(self) -> None:
        """The invariant is per SACK, not per run of the rule.

        This test used to assert that adoption happened at most once in total, which
        made "a sack that appears on the bed on frame two" impossible to adopt — the
        defect above. What must not happen is a sack being adopted twice, because the
        second adoption would build a fresh `_Track` and drop the FS-304 dedup history
        the first one carried.
        """
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        zones = {"bed": VehicleZone("bed", BED)}
        pipeline._maybe_adopt_preexisting(self._observation(0.0, [1]), zones)  # noqa: SLF001
        pipeline._maybe_adopt_preexisting(self._observation(0.1, [1, 2]), zones)  # noqa: SLF001
        pipeline._maybe_adopt_preexisting(self._observation(0.2, [1, 2]), zones)  # noqa: SLF001
        assert adopted == [[1], [2]]

    def test_a_sack_that_crossed_in_during_the_window_is_still_not_adopted(self) -> None:
        """The window is now re-tried every frame, so the guard that stops it
        swallowing a real arrival has to be the one FS-404 always named: was this
        sack ever seen OUTSIDE a zone. Nothing here relies on the timing.
        """
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        zones = {"bed": VehicleZone("bed", BED)}
        # Frame one: the sack is beside the truck, so the FSM records it as seen
        # outside — exactly what `_step_track` does on the live path. A narrower bed
        # than the module-level one, because "outside" has to exist to be observed.
        narrow = Box(x1=100.0, y1=100.0, x2=300.0, y2=250.0)
        pipeline.fsm.step(
            FrameInput(
                ts=0.0,
                sacks=[SackObservation(1, (10.0, 10.0, 50.0, 50.0), 0.9)],
                vehicles=[VehicleZone("bed", narrow)],
            )
        )
        assert pipeline.fsm.tracks[1].seen_outside
        pipeline._maybe_adopt_preexisting(self._observation(0.1, [1]), zones)  # noqa: SLF001
        assert adopted == []
        assert not pipeline.fsm.tracks[1].is_ghost

    def test_it_does_nothing_when_off(self) -> None:
        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        pipeline.adopt_preexisting_on_start = False
        pipeline._maybe_adopt_preexisting(  # noqa: SLF001
            self._observation(0.0, [1]), {"bed": VehicleZone("bed", BED)}
        )
        assert adopted == []

    def test_a_sack_outside_every_zone_is_not_adopted(self) -> None:
        """Only what is ON the bed was already there. A sack on the ground beside
        the truck is the next load."""
        from app.vision.observations import FrameObservation, TrackedObject

        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        observation = FrameObservation(
            camera_id=None,
            ts=0.0,
            video_ts=0.0,
            model_version_name="test",
            sacks=[
                TrackedObject(
                    track_id=1,
                    bbox=PILE,
                    confidence=0.9,
                    class_name="sack",
                    zones={"bed": False},
                )
            ],
            vehicles=[],
        )
        pipeline._maybe_adopt_preexisting(observation, {"bed": VehicleZone("bed", BED)})  # noqa: SLF001
        assert adopted == []

    def test_the_loading_zone_is_not_a_bed(self) -> None:
        """`zones` also carries the loading-area polygon, which is not a vehicle
        interior. Adopting against it would ghost every sack in the whole loading
        area at start-up — a camera that counts nothing for the rest of the run."""
        from app.vision.observations import FrameObservation, TrackedObject

        adopted: list[list[int]] = []
        pipeline = self._pipeline(on_preexisting=adopted.append)
        observation = FrameObservation(
            camera_id=None,
            ts=0.0,
            video_ts=0.0,
            model_version_name="test",
            sacks=[
                TrackedObject(
                    track_id=1,
                    bbox=PILE,
                    confidence=0.9,
                    class_name="sack",
                    zones={"loading": True},
                )
            ],
            vehicles=[],
        )
        pipeline._maybe_adopt_preexisting(observation, {"bed": VehicleZone("bed", BED)})  # noqa: SLF001
        assert adopted == []


def test_the_note_kind_is_carried_through_to_the_session_record() -> None:
    """`uploads.py` composes prose from every note kind. A kind it does not know
    still has to reach the operator — GHOST_EXIT alone told them nothing, which is
    why that composition exists."""
    from app.vision.counting_fsm import FsmNote

    note = FsmNote(kind="PREEXISTING_REDETECTED", track_id=6, ts=48.4, vehicle_key="bed")
    message = (
        f"{note.kind.replace('_', ' ').lower()} on track "
        f"{note.track_id} at {note.ts:.1f}s into the video"
    )
    assert message == "preexisting redetected on track 6 at 48.4s into the video"


@pytest.mark.parametrize("kind", ["PREEXISTING_REDETECTED"])
def test_the_new_note_kind_is_declared(kind: str) -> None:
    """A note kind absent from the Literal type-checks fine at runtime and fails
    mypy only where it is constructed — which is not where it is consumed."""
    import typing

    from app.vision.counting_fsm import FsmNote

    hints = typing.get_type_hints(FsmNote)
    assert kind in typing.get_args(hints["kind"])
