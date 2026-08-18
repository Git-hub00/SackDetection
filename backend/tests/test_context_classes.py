"""FS-1204 — the measured per-class floors.

SAC-40: the system sees people, animals and road vehicles — and counts none of them.

The operator asked for the model to recognise more than sacks. The risk in granting
that is not that a person goes unseen; it is that a person gets *counted*. A loading
bay has workers in it continuously, so a single class-routing mistake does not produce
an occasional wrong count — it produces a count that climbs on its own, and the number
on the screen still looks like a number of sacks.

So the tests that matter here are the negative ones, and they are asserted on the
objects that decide (the trackers, the FSM's input, the committed rows), never on the
configuration that is supposed to make them behave. A test that reads
`CONTEXT_CLASSES` and concludes "humans are excluded" passes on a codebase where the
tracker ignores that set entirely.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from app.vision.categories import ALL_CATEGORIES
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.detect import (
    COCO_CONTEXT_MAP,
    CONTEXT_CLASSES,
    CONTEXT_MIN_CONFIDENCE,
    COUNTING_CLASSES,
    CompositeDetector,
    Detection,
    Detector,
    ScriptedDetector,
    build_context_detector,
)
from app.vision.overlay import (
    COLOR_HUMAN,
    PRESENCE_COLORS,
    PRESENCE_LABELS,
    OverlayInput,
    OverlayStyle,
    PresenceBox,
    render,
)
from app.vision.pipeline import Calibration, CameraPipeline, ShadowSink
from app.vision.stream import Frame, Sampler, SourceHealth
from app.vision.tracker import TrackerBundle


def det(
    x: float, y: float, *, cls: str = "sack", conf: float = 0.9, size: float = 20.0
) -> Detection:
    return Detection(
        bbox=(x - size / 2, y - size / 2, x + size / 2, y + size / 2),
        confidence=conf,
        class_name=cls,  # type: ignore[arg-type]
    )


def frame(width: int = 320, height: int = 240) -> np.ndarray:
    return np.full((height, width, 3), 128, dtype=np.uint8)


class Boom(Detector):
    """A context model that fails the way a broken ONNX file actually fails."""

    model_version_name = "broken-context"

    def detect(self, image: np.ndarray) -> list[Detection]:
        raise RuntimeError("onnxruntime: failed to run")


class TestAContextClassCanNeverBeCounted:
    """The load-bearing property of the whole change."""

    @pytest.mark.parametrize("cls", sorted(CONTEXT_CLASSES))
    def test_the_trackers_produce_no_track_for_a_context_detection(self, cls: str) -> None:
        # Fed to the real bundle, in the middle of the frame, at maximum confidence,
        # for long enough to satisfy any activation rule. If either tracker adopted
        # it, it would arrive at the FSM as cargo or as a truck.
        bundle = TrackerBundle()
        for i in range(20):
            sacks, vehicles = bundle.update([det(100, 100, cls=cls, conf=0.99)], ts=i * 0.1)
            assert sacks == [], f"{cls} was tracked as a sack"
            assert vehicles == [], f"{cls} was tracked as a vehicle"

    def test_a_person_beside_a_real_sack_does_not_change_the_sack_count(self) -> None:
        # The realistic frame: a worker standing where the cargo is. The sack must
        # still be tracked, and exactly one thing must come out.
        bundle = TrackerBundle()
        for i in range(20):
            sacks, _ = bundle.update(
                [det(100, 100), det(104, 96, cls="human", conf=0.99, size=60)], ts=i * 0.1
            )
        assert len(sacks) == 1
        assert sacks[0].class_name == "sack"

    def test_the_two_class_sets_do_not_overlap(self) -> None:
        # Not a restatement of the constants: this is the invariant that makes the
        # tracker's class filter sufficient. If a name ever appeared in both, the
        # filter would admit it and every test above would still pass on its own.
        assert COUNTING_CLASSES.isdisjoint(CONTEXT_CLASSES)

    def test_no_coco_index_maps_to_a_countable_class(self) -> None:
        # The specific mistake this guards: mapping COCO's truck (7) to `vehicle`.
        # `vehicle` drives the session lifecycle — a vehicle leaving ends the load —
        # so an intermittent 0.25-confidence truck detection would close an
        # operator's open session under them. It maps to `road_vehicle` instead.
        assert set(COCO_CONTEXT_MAP.values()).isdisjoint(COUNTING_CLASSES)


class TestTheContextModelCannotBreakCounting:
    def test_a_failing_context_model_still_yields_the_sacks(self) -> None:
        primary = ScriptedDetector([[det(50, 50), det(80, 80)]], loop_last=True)
        composite = CompositeDetector(primary, Boom())
        found = composite.detect(frame())
        assert [d.class_name for d in found] == ["sack", "sack"]

    def test_a_failing_primary_is_not_swallowed(self) -> None:
        # The asymmetry is deliberate. No sack detections is not "no sacks"; it is
        # "we do not know", and a pipeline that quietly counted zero through a broken
        # detector is this project's worst failure mode.
        composite = CompositeDetector(Boom(), ScriptedDetector([[]], loop_last=True))
        with pytest.raises(RuntimeError):
            composite.detect(frame())

    def test_the_context_model_cannot_inject_countable_detections(self) -> None:
        # Defence in depth against a mis-written class map: even if the context model
        # returned a `sack`, it is filtered out. The counting model is the only
        # source of countable detections, and that is enforced here rather than
        # assumed of every model file anyone ever configures.
        rogue = ScriptedDetector(
            [[det(10, 10, cls="sack"), det(20, 20, cls="vehicle")]], loop_last=True
        )
        composite = CompositeDetector(ScriptedDetector([[det(50, 50)]], loop_last=True), rogue)
        found = composite.detect(frame())
        assert len(found) == 1
        assert found[0].bbox == det(50, 50).bbox

    def test_the_stamped_model_version_is_the_counting_model(self) -> None:
        # This string lands on every observation and on the session's model version.
        # It has to answer "what counted these sacks", so the context model must not
        # appear in it.
        primary = ScriptedDetector([[]], loop_last=True)
        composite = CompositeDetector(primary, Boom())
        assert composite.model_version_name == primary.model_version_name

    def test_context_off_is_the_old_behaviour_exactly(self) -> None:
        assert build_context_detector("", min_confidence=0.45) is None
        assert build_context_detector(None, min_confidence=0.45) is None
        primary = ScriptedDetector([[det(50, 50)]], loop_last=True)
        assert CompositeDetector(primary, None).detect(frame()) == [det(50, 50)]


class TestEachContextClassHasItsOwnConfidenceFloor:
    """One threshold for three classes cannot be right, and the numbers say why.

    Measured over 81 frames of the site's own footage: people at 0.41-0.72, and every
    animal detection up to 0.59 was cargo in shadow. A single gate has to sit above
    0.59 to exclude the noise, which discards three of the four real people.
    """

    @staticmethod
    def _composite(cls: str, conf: float) -> list[Detection]:
        context = ScriptedDetector([[det(100, 100, cls=cls, conf=conf)]], loop_last=True)
        return CompositeDetector(ScriptedDetector([[]], loop_last=True), context).detect(frame())

    def test_the_highest_observed_false_animal_does_not_pass(self) -> None:
        # 0.53 is not an arbitrary number: it is the top score of a false animal on this
        # camera with the shipped model, and the 0.49 one is a person in dark clothing. If
        # the floor ever drops below these, the screen starts labelling the load "Animal"
        # and a worker "Animal".
        assert self._composite("animal", 0.53) == []
        assert self._composite("animal", 0.49) == []
        assert self._composite("animal", 0.66) != []

    def test_a_real_person_at_the_measured_low_end_does_pass(self) -> None:
        # 0.41 and 0.40 are real people in the measured set. An animal-safe single threshold
        # (which would have to exceed 0.53) would throw away most of them.
        assert self._composite("human", 0.41) != []
        assert self._composite("human", 0.40) != []

    def test_the_lorry_at_its_measured_confidence_does_pass(self) -> None:
        # The lorry is found 59 times at 0.31-0.55. A floor of 0.50 admitted 2 of those, so
        # a Vehicles counter would have looked broken; 0.40 admits the detections the
        # tracker can actually use.
        assert self._composite("road_vehicle", 0.55) != []
        assert self._composite("road_vehicle", 0.44) != []

    def test_the_vehicle_floor_is_not_below_what_the_tracker_will_track(self) -> None:
        """A box admitted here and refused by the tracker is drawn and never counted.

        `TrackerParams.activation_confidence` is the tracker's own cutoff. If a presence
        floor sits below it, those detections reach the overlay and then vanish from the
        counting path — which on screen looks exactly like the counter being broken, and is
        the hardest version of this bug to diagnose because both halves are behaving as
        written.
        """
        from app.vision.tracker import TrackerParams

        activation = TrackerParams().activation_confidence
        for category, floor in CONTEXT_MIN_CONFIDENCE.items():
            assert floor >= activation, (
                f"{category} is admitted at {floor} but the tracker only tracks from "
                f"{activation} — those boxes would be drawn and never counted"
            )

    def test_every_context_class_has_a_measured_floor(self) -> None:
        # A class added to CONTEXT_CLASSES without a floor would fall to the strictest
        # value and appear to "not work" for reasons nobody could see. Naming it here
        # forces whoever adds one to decide.
        assert set(CONTEXT_MIN_CONFIDENCE) == set(CONTEXT_CLASSES)

    def test_an_unmeasured_class_is_not_drawn_at_any_confidence(self) -> None:
        # Defence for the case above: a class with no measured floor must not sail
        # through at whatever the model floor happens to be. 0.99 on purpose — the
        # rule is about the absence of evidence, not about the score.
        composite = CompositeDetector(
            ScriptedDetector([[]], loop_last=True),
            ScriptedDetector([[det(10, 10, cls="animal", conf=0.99)]], loop_last=True),
            class_floors={"human": 0.40},
        )
        assert composite.detect(frame()) == []


class TestTheOperatorCanTellWhatTheBoxesAre:
    def test_a_context_box_is_drawn_in_its_own_colour(self) -> None:
        boxes = [PresenceBox(bbox=(40.0, 40.0, 120.0, 200.0), category="human", confidence=0.8)]
        out = render(OverlayInput(frame=frame(), ts=0.0, presence=boxes))
        # Sampled on the box edge, not counted in the abstract: the point is that
        # something visibly different from a sack appears on the pixels.
        assert tuple(int(v) for v in out[40, 80]) == COLOR_HUMAN

    def test_a_road_vehicle_is_labelled_vehicle_for_the_operator(self) -> None:
        # The internal detection class is `road_vehicle`, to keep it away from the
        # session lifecycle. A loading-bay screen saying "road_vehicle" would be leaking
        # that decision at the one person it should not concern.
        assert PRESENCE_LABELS["vehicle"] == "Vehicle"
        assert PRESENCE_LABELS["human"] == "Person"
        # Every category that can be drawn has a label and a colour. One without either
        # renders as an unnamed grey box, which reads as a bug in the detector.
        drawable = set(ALL_CATEGORIES) - {"sack"}
        assert drawable <= set(PRESENCE_LABELS)
        assert drawable <= set(PRESENCE_COLORS)

    def test_context_boxes_can_be_switched_off(self) -> None:
        boxes = [PresenceBox(bbox=(40.0, 40.0, 120.0, 200.0), category="human", confidence=0.8)]
        style = OverlayStyle(show_presence=False)
        # Against a render of the SAME frame with no context boxes, not against the
        # bare frame: the running total is drawn either way, so comparing to the
        # blank input would pass for the wrong reason if the flag stopped working.
        plain = render(OverlayInput(frame=frame(), ts=0.0, presence=boxes), style)
        empty = render(OverlayInput(frame=frame(), ts=0.0), style)
        assert np.array_equal(plain, empty)

    def test_rendering_stays_deterministic_with_context_boxes(self) -> None:
        # TDD §9: evidence clips are regenerated from stored observations and must
        # come out byte-identical. Detector output order is not stable, so the draw
        # order cannot depend on it.
        a = [
            PresenceBox(bbox=(10.0, 10.0, 50.0, 90.0), category="human", confidence=0.7),
            PresenceBox(bbox=(60.0, 20.0, 140.0, 100.0), category="vehicle", confidence=0.6),
        ]
        first = render(OverlayInput(frame=frame(), ts=0.0, presence=a))
        second = render(OverlayInput(frame=frame(), ts=0.0, presence=list(reversed(a))))
        assert hashlib.sha256(first.tobytes()).hexdigest() == (
            hashlib.sha256(second.tobytes()).hexdigest()
        )

    def test_an_unmapped_category_is_still_drawn(self) -> None:
        # A category nobody added a label or colour for is a mistake worth seeing on
        # screen. Skipping the box would make a mis-configured model indistinguishable
        # from a model that found nothing.
        boxes = [PresenceBox(bbox=(40.0, 40.0, 120.0, 200.0), category="forklift", confidence=0.8)]
        out = render(OverlayInput(frame=frame(), ts=0.0, presence=boxes))
        assert not np.array_equal(out, frame())


class _ListSource:
    """A fixed list of identical frames, so the pipeline runs with no file or codec."""

    def __init__(self, count: int, fps: float = 10.0) -> None:
        self.health = SourceHealth()
        self._count = count
        self._fps = fps

    def frames(self):
        for i in range(self._count):
            yield Frame(image=frame(), ts=i / self._fps, video_ts=i / self._fps, index=i)

    def close(self) -> None:
        pass


#: A bed occupying the middle of the 320x240 test frame, in pixels.
_ZONE = [(80.0, 60.0), (240.0, 60.0), (240.0, 180.0), (80.0, 180.0)]
# A fixed bed, so a count needs no detected truck: this test is about class
# routing, and a missing vehicle would let it pass for the wrong reason.
_CALIBRATION = Calibration(
    loading_zone=_ZONE, bed_band=(60.0, 180.0), bed_inset=0.05, fixed_bed_zone=_ZONE
)


def _run(script: list[list[Detection]]) -> tuple[list[np.ndarray], list]:
    """Run the real pipeline over the script and collect annotated frames + events."""
    annotated: list[np.ndarray] = []
    pipeline = CameraPipeline(
        camera_id=None,
        session_id=1,
        vehicle_label="Vehicle 1",
        source=_ListSource(len(script)),
        detector=ScriptedDetector(script),
        tracker=TrackerBundle(),
        fsm=CountingFsm(params=FsmParams()),
        calibration=_CALIBRATION,
        sink=ShadowSink(),
        on_frame=lambda obs, img, **kw: annotated.append(img),
        sampler=Sampler(pipeline_fps=10, may_shed=False),
        measure_health=False,
    )
    result = pipeline.run()
    return annotated, result.events


class TestTheWholePipelineDrawsContextAndCountsNone:
    def test_a_person_in_the_bed_is_drawn_and_never_counted(self) -> None:
        # A human sitting exactly where a sack would be counted, for 40 frames — far
        # longer than any dwell threshold. This is the end-to-end version of the
        # tracker test: it exercises the class filter through the real detector,
        # tracker, FSM and sink, because that chain is what actually decides.
        script = [[det(160, 120, cls="human", conf=0.95, size=50)] for _ in range(40)]
        annotated, events = _run(script)
        assert events == [], f"a person produced count events: {events}"
        assert any(not np.array_equal(img, frame()) for img in annotated), (
            "the person was never drawn — detected and invisible is the worst of both"
        )

    def test_a_person_outside_the_bed_is_still_drawn(self) -> None:
        # The calibration crops detections to the bed because that is where a count
        # is decided. Context boxes deliberately bypass that: "who was standing
        # behind the truck" is a question about the part of the frame the counting
        # zone excludes, so cropping them would make the answer always "nobody".
        outside = (10.0, 10.0, 60.0, 55.0)  # entirely above/left of the bed
        assert not _CALIBRATION.contains(outside)
        script = [[Detection(bbox=outside, confidence=0.9, class_name="human")] for _ in range(5)]
        annotated, events = _run(script)
        assert events == []
        # Looked for inside the box's own region rather than at one sampled pixel:
        # the running total is burned in at the top-left and overwrites part of this
        # box, and a test pinned to a single coordinate would be reporting on the
        # counter's font metrics instead of on whether the person was drawn.
        crop = annotated[-1][10:56, 10:61]
        assert np.any(np.all(crop == COLOR_HUMAN, axis=-1)), (
            "a person outside the bed was silently discarded"
        )


class TestBothWorkersSeeTheSameClasses:
    """FS-804: an upload must be analysed by the same model as the live camera.

    Two copies of "resolve, load, wrap" is two places for that to stop being true,
    and the symptom is quiet: an operator uploads the footage of a load to check a
    disputed count, and gets an answer from a detector that could not see the person
    who was standing in the frame. Asserted by calling both workers' own builders,
    not by comparing the source files.
    """

    @staticmethod
    def _settings(tmp_path, context: str):
        weights = tmp_path / "m.onnx"
        weights.write_bytes(b"x")
        weights.with_suffix(".meta.json").write_text(
            '{"layout": "yolov5", "classes": {"0": "sack"}}', encoding="utf-8"
        )
        return SimpleNamespace(
            model=SimpleNamespace(active=str(weights), context=context, context_confidence=0.45)
        )

    def test_the_live_and_upload_workers_build_the_same_detector(self, tmp_path) -> None:
        from app.services import upload_worker_main
        from app.vision import camera_worker

        context = tmp_path / "coco.onnx"
        context.write_bytes(b"x")
        settings = self._settings(tmp_path, str(context))

        live = camera_worker._detector(settings, None)
        upload = upload_worker_main._detector(settings, None)

        for built in (live, upload):
            assert isinstance(built, CompositeDetector)
            assert built._context is not None
            assert built._context.class_map == dict(COCO_CONTEXT_MAP)
        assert live.model_version_name == upload.model_version_name
