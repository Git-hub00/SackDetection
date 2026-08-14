"""SAC-10 AC3/AC4/AC5: detector contract, RF-DETR postprocessing, tracking."""

from __future__ import annotations

import numpy as np
import pytest

from app.vision.detect import (
    DEFAULT_CLASS_MAP,
    Detection,
    Detector,
    OnnxRfDetrDetector,
    ScriptedDetector,
    letterbox,
    postprocess_rfdetr,
)
from app.vision.observations import FrameObservation, TrackedObject
from app.vision.tracker import SackTracker, TrackerBundle, TrackerParams, VehicleTracker


def det(x: float, y: float, *, cls: str = "sack", conf: float = 0.9, size: float = 20.0):
    return Detection(
        bbox=(x - size / 2, y - size / 2, x + size / 2, y + size / 2),
        confidence=conf,
        class_name=cls,  # type: ignore[arg-type]
    )


class TestDetectorContract:
    def test_scripted_detector_returns_frames_in_order_then_empty(self) -> None:
        script = [[det(10, 10)], [det(20, 20), det(30, 30)], []]
        d = ScriptedDetector(script)
        assert len(d.detect(np.zeros((2, 2, 3), np.uint8))) == 1
        assert len(d.detect(np.zeros((2, 2, 3), np.uint8))) == 2
        assert d.detect(np.zeros((2, 2, 3), np.uint8)) == []
        assert d.detect(np.zeros((2, 2, 3), np.uint8)) == []  # past the script

    def test_scripted_detector_can_loop_last_frame(self) -> None:
        d = ScriptedDetector([[det(10, 10)]], loop_last=True)
        d.detect(np.zeros((2, 2, 3), np.uint8))
        assert len(d.detect(np.zeros((2, 2, 3), np.uint8))) == 1

    def test_scripted_detector_returns_copies(self) -> None:
        script: list[list[Detection]] = [[det(10, 10)]]
        d = ScriptedDetector(script)
        out = d.detect(np.zeros((2, 2, 3), np.uint8))
        out.clear()
        assert len(script[0]) == 1  # caller cannot corrupt the script

    def test_both_detectors_satisfy_the_same_interface(self) -> None:
        scripted = ScriptedDetector([])
        onnx = OnnxRfDetrDetector("model.onnx", model_version_name="rfdetr-l-v1")
        for d in (scripted, onnx):
            assert isinstance(d, Detector)
            assert hasattr(d, "detect") and isinstance(d.model_version_name, str)
        assert scripted.model_version_name == "scripted-test-detector"
        assert onnx.model_version_name == "rfdetr-l-v1"


class TestLetterbox:
    def test_wide_image_pads_vertically(self) -> None:
        image = np.zeros((100, 200, 3), np.uint8)
        canvas, scale, (pad_x, pad_y) = letterbox(image, 704)
        assert canvas.shape == (704, 704, 3)
        assert scale == pytest.approx(704 / 200)
        assert pad_x == 0
        assert pad_y == pytest.approx((704 - 100 * (704 / 200)) / 2)

    def test_square_image_has_no_padding(self) -> None:
        canvas, scale, pad = letterbox(np.zeros((50, 50, 3), np.uint8), 704)
        assert canvas.shape == (704, 704, 3)
        assert pad == (0.0, 0.0)
        assert scale == pytest.approx(704 / 50)


class TestRfDetrPostprocess:
    def _logit(self, p: float) -> float:
        return float(np.log(p / (1 - p)))

    def test_maps_normalized_cxcywh_back_to_pixels(self) -> None:
        # One sack at the exact center of a square (no padding) frame.
        boxes = np.array([[0.5, 0.5, 0.2, 0.4]], dtype=np.float32)
        logits = np.zeros((1, 3), dtype=np.float32) - 10.0
        logits[0, 1] = self._logit(0.88)  # class index 1 → "sack"
        out = postprocess_rfdetr(
            boxes,
            logits,
            image_size=(704, 704),
            input_size=704,
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.4,
            class_map=dict(DEFAULT_CLASS_MAP),
        )
        assert len(out) == 1
        x1, y1, x2, y2 = out[0].bbox
        assert (x1, y1, x2, y2) == pytest.approx((281.6, 211.2, 422.4, 492.8))
        assert out[0].class_name == "sack"
        assert out[0].confidence == pytest.approx(0.88, abs=1e-3)

    def test_undoes_scale_and_padding(self) -> None:
        boxes = np.array([[0.5, 0.5, 0.1, 0.1]], dtype=np.float32)
        logits = np.zeros((1, 3), dtype=np.float32) - 10.0
        logits[0, 2] = self._logit(0.9)  # vehicle
        out = postprocess_rfdetr(
            boxes,
            logits,
            image_size=(1920, 1080),
            input_size=704,
            scale=704 / 1920,
            pad=(0.0, 154.0),
            min_confidence=0.4,
            class_map=dict(DEFAULT_CLASS_MAP),
        )
        assert out[0].class_name == "vehicle"
        x1, y1, x2, y2 = out[0].bbox
        assert x1 == pytest.approx((0.45 * 704) / (704 / 1920))
        assert y1 == pytest.approx((0.45 * 704 - 154.0) / (704 / 1920))

    def test_drops_below_threshold_and_unmapped_classes(self) -> None:
        boxes = np.array([[0.5, 0.5, 0.2, 0.2], [0.3, 0.3, 0.2, 0.2]], dtype=np.float32)
        logits = np.zeros((2, 4), dtype=np.float32) - 10.0
        logits[0, 1] = self._logit(0.2)  # sack but low confidence
        logits[1, 3] = self._logit(0.99)  # confident but unmapped class index
        out = postprocess_rfdetr(
            boxes,
            logits,
            image_size=(704, 704),
            input_size=704,
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.4,
            class_map=dict(DEFAULT_CLASS_MAP),
        )
        assert out == []

    def test_clamps_to_frame_and_drops_degenerate(self) -> None:
        # A box entirely off-frame collapses after clamping and is dropped.
        boxes = np.array([[1.4, 0.5, 0.1, 0.1]], dtype=np.float32)
        logits = np.zeros((1, 3), dtype=np.float32) - 10.0
        logits[0, 1] = self._logit(0.9)
        out = postprocess_rfdetr(
            boxes,
            logits,
            image_size=(704, 704),
            input_size=704,
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.4,
            class_map=dict(DEFAULT_CLASS_MAP),
        )
        assert out == []


class TestOnnxDetectorWithFakeSession:
    class FakeSession:
        def __init__(self) -> None:
            self.calls: list[np.ndarray] = []

        def get_inputs(self):
            class _In:
                name = "input"

            return [_In()]

        def get_outputs(self):
            class _Out:
                def __init__(self, name: str) -> None:
                    self.name = name

            return [_Out("dets"), _Out("labels")]

        def run(self, _outputs, feed):
            self.calls.append(feed["input"])
            boxes = np.array([[[0.5, 0.5, 0.2, 0.2]]], dtype=np.float32)
            logits = np.full((1, 1, 3), -10.0, dtype=np.float32)
            logits[0, 0, 1] = 4.0  # confident sack
            return boxes, logits

    def test_runs_session_and_returns_detections(self) -> None:
        session = self.FakeSession()
        d = OnnxRfDetrDetector(
            "model.onnx", model_version_name="rfdetr-l-v1", input_size=64, session=session
        )
        out = d.detect(np.zeros((32, 64, 3), np.uint8))
        assert len(out) == 1 and out[0].class_name == "sack"
        tensor = session.calls[0]
        assert tensor.shape == (1, 3, 64, 64)  # NCHW letterboxed
        assert tensor.dtype == np.float32
        assert 0.0 <= float(tensor.max()) <= 1.0  # normalized


class TestSackTracker:
    def test_stable_id_across_frames(self) -> None:
        tracker = SackTracker()
        first = tracker.update([det(100, 100)], ts=0.0)
        second = tracker.update([det(104, 102)], ts=0.1)
        assert first[0].track_id == second[0].track_id

    def test_new_id_for_a_distant_new_object(self) -> None:
        tracker = SackTracker()
        a = tracker.update([det(100, 100)], ts=0.0)
        b = tracker.update([det(100, 100), det(900, 900)], ts=0.1)
        assert {o.track_id for o in b} == {a[0].track_id, a[0].track_id + 1}

    def test_id_survives_occlusion_within_buffer(self) -> None:
        tracker = SackTracker(TrackerParams(track_buffer_s=2.5))
        first = tracker.update([det(100, 100)], ts=0.0)
        for i in range(20):  # 2.0 s with no detections
            tracker.update([], ts=0.1 * (i + 1))
        again = tracker.update([det(140, 110)], ts=2.2)
        assert again[0].track_id == first[0].track_id
        assert tracker.lost_track_ids == []

    def test_id_is_lost_beyond_buffer(self) -> None:
        tracker = SackTracker(TrackerParams(track_buffer_s=2.5))
        first = tracker.update([det(100, 100)], ts=0.0)
        tracker.update([], ts=3.0)
        assert tracker.lost_track_ids == [first[0].track_id]
        assert tracker.live_track_ids == []
        fresh = tracker.update([det(100, 100)], ts=3.1)
        assert fresh[0].track_id != first[0].track_id

    def test_reappearance_beyond_gate_gets_a_new_id(self) -> None:
        tracker = SackTracker(TrackerParams(max_center_distance_px=50.0))
        first = tracker.update([det(100, 100)], ts=0.0)
        later = tracker.update([det(900, 900)], ts=0.5)
        assert later[0].track_id != first[0].track_id

    def test_low_confidence_detections_are_not_tracked(self) -> None:
        tracker = SackTracker(TrackerParams(activation_confidence=0.40))
        assert tracker.update([det(100, 100, conf=0.30)], ts=0.0) == []

    def test_only_its_own_class_is_tracked(self) -> None:
        tracker = SackTracker()
        out = tracker.update([det(100, 100, cls="vehicle"), det(300, 300)], ts=0.0)
        assert len(out) == 1 and out[0].class_name == "sack"

    def test_two_tracks_do_not_swap_ids(self) -> None:
        tracker = SackTracker()
        first = tracker.update([det(100, 100), det(400, 400)], ts=0.0)
        left_id = next(o.track_id for o in first if o.bbox[0] < 300)
        right_id = next(o.track_id for o in first if o.bbox[0] >= 300)
        second = tracker.update([det(105, 100), det(405, 400)], ts=0.1)
        for o in second:
            assert o.track_id == (left_id if o.bbox[0] < 300 else right_id)

    def test_association_is_deterministic(self) -> None:
        def run() -> list[int]:
            tracker = SackTracker()
            out: list[int] = []
            for i in range(5):
                tracked = tracker.update(
                    [det(100 + i * 5, 100), det(300 - i * 5, 300), det(500, 500 + i * 5)],
                    ts=0.1 * i,
                )
                out.extend(o.track_id for o in tracked)
            return out

        assert run() == run()


class TestVehicleTracker:
    def test_patience_is_longer_than_sacks(self) -> None:
        tracker = VehicleTracker(t_vehicle_absent_s=5.0)
        first = tracker.update([det(500, 500, cls="vehicle", size=300)], ts=0.0)
        tracker.update([], ts=4.0)
        assert tracker.lost_track_ids == []
        again = tracker.update([det(510, 500, cls="vehicle", size=300)], ts=4.5)
        assert again[0].track_id == first[0].track_id
        tracker.update([], ts=10.0)
        assert tracker.lost_track_ids == [first[0].track_id]


class TestBundleAndObservations:
    def test_bundle_splits_classes(self) -> None:
        bundle = TrackerBundle()
        sacks, vehicles = bundle.update(
            [det(100, 100), det(500, 500, cls="vehicle", size=300)], ts=0.0
        )
        assert len(sacks) == 1 and len(vehicles) == 1
        assert sacks[0].class_name == "sack" and vehicles[0].class_name == "vehicle"

    def test_observation_record_shape_is_fs203(self) -> None:
        obs = FrameObservation(
            camera_id=2,
            ts=1000.5,
            video_ts=12.25,
            sacks=[
                TrackedObject(track_id=1, class_name="sack", bbox=(0, 0, 10, 10), confidence=0.9)
            ],
            vehicles=[],
            model_version_name="rfdetr-l-v1",
        )
        assert obs.camera_id == 2
        assert obs.ts == 1000.5 and obs.video_ts == 12.25
        assert obs.sacks[0].track_id == 1
        assert obs.model_version_name == "rfdetr-l-v1"


class TestTrackerIntegrity:
    """Regressions for the two ID-integrity blockers found in review."""

    def test_gap_beyond_buffer_loses_the_id_without_intervening_calls(self) -> None:
        # Expiry used to run at the END of update(), so a stale slot was matched
        # first and its timestamp refreshed — track_buffer_s bounded nothing and
        # a new sack inherited a counted sack's identity (silent undercount).
        for gap in (2.6, 5.0, 60.0, 3600.0, 86400.0):
            tracker = SackTracker(TrackerParams(track_buffer_s=2.5))
            first = tracker.update([det(100, 100)], ts=0.0)
            again = tracker.update([det(100, 100)], ts=gap)
            assert again[0].track_id != first[0].track_id, f"id survived a {gap}s gap"

    def test_rtsp_outage_does_not_resurrect_pre_outage_ids(self) -> None:
        tracker = SackTracker(TrackerParams(track_buffer_s=2.5))
        before = tracker.update([det(100, 100)], ts=0.0)
        # No update() calls at all during a 30 s outage (no frames arrive).
        after = tracker.update([det(100, 100)], ts=30.0)
        assert after[0].track_id != before[0].track_id

    def test_reidentification_is_not_decided_by_detection_order(self) -> None:
        # Both detections are inside both tracks' gates; the nearest track must
        # win regardless of the order the detector happened to emit them in.
        def run(order_reversed: bool) -> dict[float, int]:
            tracker = SackTracker(TrackerParams(max_center_distance_px=250.0))
            tracker.update([det(100, 100), det(300, 100)], ts=0.0)
            tracker.update([], ts=0.2)  # one missed frame
            moved = [det(130, 100), det(330, 100)]
            if order_reversed:
                moved.reverse()
            return {round(o.bbox[0]): o.track_id for o in tracker.update(moved, ts=0.4)}

        assert run(False) == run(True)

    def test_nearest_detection_wins_a_missed_track_id(self) -> None:
        tracker = SackTracker(TrackerParams(max_center_distance_px=250.0))
        first = tracker.update([det(100, 100)], ts=0.0)
        tracker.update([], ts=0.1)
        # 220 px away is within the gate but is a different object; the nearest
        # match still wins, and a far-away object gets its own id.
        out = tracker.update([det(100, 100), det(320, 100)], ts=0.2)
        near = next(o for o in out if o.bbox[0] < 200)
        far = next(o for o in out if o.bbox[0] >= 200)
        assert near.track_id == first[0].track_id
        assert far.track_id != first[0].track_id

    def test_an_implausible_jump_is_a_different_object(self) -> None:
        # A 240 px jump of a 20 px box is 12x its size — not the same sack.
        tracker = SackTracker(TrackerParams(max_center_distance_px=250.0))
        first = tracker.update([det(100, 100)], ts=0.0)
        jumped = tracker.update([det(340, 100)], ts=0.083)
        assert jumped[0].track_id != first[0].track_id

    def test_a_plausible_jump_keeps_one_stable_id(self) -> None:
        # A fast sack: 80 px box moving 70 px/frame (840 px/s at 12 fps). A
        # time-based gate made this alternate between two live ids — both
        # accruing dwell, both committing, so ONE sack counted twice.
        tracker = SackTracker(TrackerParams(max_center_distance_px=250.0))
        ids, live = [], []
        for index in range(12):
            out = tracker.update([det(200 + index * 70, 500, size=80)], ts=index / 12)
            ids.append(out[0].track_id)
            live.append(len(tracker.live_track_ids))
        assert len(set(ids)) == 1, f"identity churned: {ids}"
        assert max(live) == 1, "a second generation stayed alive alongside the first"

    def test_displacement_sweep_never_produces_two_live_generations(self) -> None:
        for step in (10, 40, 55, 70, 90, 120):
            tracker = SackTracker(TrackerParams(max_center_distance_px=250.0))
            for index in range(10):
                tracker.update([det(200 + index * step, 500, size=80)], ts=index / 12)
            assert len(tracker.live_track_ids) == 1, f"{step}px/frame left duplicates"


class TestDetectorRobustness:
    def _logits(self, width: int, index: int, prob: float) -> np.ndarray:
        out = np.full((1, width), -10.0, dtype=np.float32)
        out[0, index] = float(np.log(prob / (1 - prob)))
        return out

    def test_class_map_wider_than_logits_raises(self) -> None:
        # A 0-indexed or single-class export used to yield zero detections
        # forever — indistinguishable from an empty scene.
        with pytest.raises(ValueError, match="engine export and the class map disagree"):
            postprocess_rfdetr(
                np.array([[0.5, 0.5, 0.2, 0.2]], dtype=np.float32),
                self._logits(1, 0, 0.99),
                image_size=(704, 704),
                input_size=704,
                scale=1.0,
                pad=(0.0, 0.0),
                min_confidence=0.4,
                class_map=dict(DEFAULT_CLASS_MAP),
            )

    def test_non_finite_scores_are_rejected(self) -> None:
        logits = self._logits(3, 1, 0.9)
        logits[0, 1] = np.nan
        out = postprocess_rfdetr(
            np.array([[0.5, 0.5, 0.2, 0.2]], dtype=np.float32),
            logits,
            image_size=(704, 704),
            input_size=704,
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.4,
            class_map=dict(DEFAULT_CLASS_MAP),
        )
        assert out == []  # never a Detection carrying confidence=nan

    def test_large_negative_logits_do_not_overflow(self) -> None:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error")  # any RuntimeWarning fails the test
            out = postprocess_rfdetr(
                np.array([[0.5, 0.5, 0.2, 0.2]], dtype=np.float32),
                np.full((1, 3), -1e6, dtype=np.float32),
                image_size=(704, 704),
                input_size=704,
                scale=1.0,
                pad=(0.0, 0.0),
                min_confidence=0.4,
                class_map=dict(DEFAULT_CLASS_MAP),
            )
        assert out == []

    def test_letterbox_padding_is_whole_pixels(self) -> None:
        # A float pad biased every mapped box by half a pixel.
        _, _, (pad_x, pad_y) = letterbox(np.zeros((481, 640, 3), np.uint8), 704)
        assert pad_x == float(int(pad_x)) and pad_y == float(int(pad_y))


class TestObservationFactory:
    def test_bundle_stamps_the_model_version_on_every_record(self) -> None:
        bundle = TrackerBundle(model_version_name="rfdetr-l-v1")
        observation = bundle.observe(
            [det(100, 100), det(500, 500, cls="vehicle", size=300)],
            camera_id=3,
            ts=1000.0,
            video_ts=12.5,
        )
        assert observation.model_version_name == "rfdetr-l-v1"
        assert observation.camera_id == 3
        assert (observation.ts, observation.video_ts) == (1000.0, 12.5)
        assert len(observation.sacks) == 1 and len(observation.vehicles) == 1

    def test_zone_flags_are_part_of_the_record(self) -> None:
        tracked = TrackedObject(
            track_id=1,
            class_name="sack",
            bbox=(0, 0, 10, 10),
            confidence=0.9,
            zones={"loading": True, "vehicle-1": False},
        )
        assert tracked.in_zone("loading") is True
        assert tracked.in_zone("vehicle-1") is False
        assert tracked.in_zone("absent") is False
