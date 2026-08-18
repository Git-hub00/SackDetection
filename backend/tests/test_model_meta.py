"""SAC-35: how to read a model file, recorded beside it instead of assumed.

The detector had one hard-coded shape assumption — 512 px, no objectness column,
classes `{0: sack, 1: vehicle}` — which was true of every model the synthetic
pipeline produced and of nothing else. Shipping a YOLOv5 single-class detector made
it false, and the failure is silent: a YOLOv5 `(N, 6)` output and a two-class YOLO11
`(N, 6)` output are indistinguishable by shape, so the objectness column gets read as
a class score and the detector returns confident, wrong boxes.

Hence the tests below are mostly about refusing to guess.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.vision.detect import COCO_CONTEXT_MAP, CompositeDetector, postprocess_yolo
from app.vision.model_meta import (
    DEFAULT_CLASSES,
    DEFAULT_INPUT_SIZE,
    BadModelMeta,
    build_counting_detector,
    build_detector,
    load_meta,
)
from app.vision.model_resolve import NoModelAvailable


def write(path: Path, payload: object) -> Path:
    weights = path / "m.onnx"
    weights.write_bytes(b"x")
    weights.with_suffix(".meta.json").write_text(json.dumps(payload), encoding="utf-8")
    return weights


class TestSidecar:
    def test_no_sidecar_keeps_the_historical_defaults(self, tmp_path: Path) -> None:
        """Every model produced before this file existed is a 512 px YOLO11 with two
        classes, so the default is a statement of fact, not a hopeful guess."""
        weights = tmp_path / "old.onnx"
        weights.write_bytes(b"x")
        meta = load_meta(weights)
        assert meta.layout == "yolo11"
        assert meta.input_size == DEFAULT_INPUT_SIZE
        assert meta.classes == DEFAULT_CLASSES
        assert meta.has_objectness is False

    def test_a_yolov5_sidecar_switches_the_layout(self, tmp_path: Path) -> None:
        meta = load_meta(write(tmp_path, {"layout": "yolov5", "input_size": 640}))
        assert meta.has_objectness is True
        assert meta.input_size == 640

    def test_an_unknown_layout_is_refused(self, tmp_path: Path) -> None:
        """Not coerced to a default. Somebody wrote a layout this build cannot decode,
        and running a different one would produce numbers under a name they did not
        ask for."""
        with pytest.raises(BadModelMeta, match="cannot decode"):
            load_meta(write(tmp_path, {"layout": "detectron"}))

    def test_a_malformed_sidecar_raises_rather_than_falling_back(self, tmp_path: Path) -> None:
        """A MISSING sidecar is normal and silent; a BROKEN one is loud. The
        difference is intent: somebody wrote this file meaning something."""
        weights = tmp_path / "m.onnx"
        weights.write_bytes(b"x")
        weights.with_suffix(".meta.json").write_text("{ not json", encoding="utf-8")
        with pytest.raises(BadModelMeta):
            load_meta(weights)

    def test_empty_classes_are_refused(self, tmp_path: Path) -> None:
        """A model that can name nothing detects nothing — silently."""
        with pytest.raises(BadModelMeta, match="non-empty"):
            load_meta(write(tmp_path, {"classes": {}}))

    def test_a_zero_input_size_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(BadModelMeta, match="positive"):
            load_meta(write(tmp_path, {"input_size": 0}))


class TestBuildDetector:
    def test_the_sidecar_reaches_the_detector(self, tmp_path: Path) -> None:
        weights = write(
            tmp_path,
            {
                "layout": "yolov5",
                "input_size": 640,
                "classes": {"0": "sack"},
                "max_aspect": 1.6,
                "min_confidence": 0.35,
            },
        )
        detector = build_detector(weights)
        assert detector.has_objectness is True
        assert detector.input_size == 640
        assert detector.class_map == {0: "sack"}
        assert detector.max_aspect == 1.6
        assert detector.min_confidence == 0.35


class TestObjectnessDecoding:
    """The column that must not be mistaken for a class score."""

    @staticmethod
    def _row(cx: float, cy: float, w: float, h: float, obj: float, cls: float) -> np.ndarray:
        """One real anchor plus dead filler.

        The filler is not padding for its own sake: `postprocess_yolo` decides which
        axis is the anchor axis by comparing the two lengths, and a single-row tensor
        is ambiguous (1 x 6 transposes to 6 x 1). Real exports emit thousands of
        anchors, so the heuristic is safe there and only a toy tensor can confuse it.
        The filler rows score zero and are dropped by the confidence gate.
        """
        dead = [0.0, 0.0, 1.0, 1.0, 0.0, 0.0]
        rows = [[cx, cy, w, h, obj, cls]] + [dead] * 7
        return np.array([rows], dtype=np.float32)

    def test_confidence_is_objectness_times_class(self) -> None:
        raw = self._row(100, 100, 40, 40, 0.8, 0.5)
        got = postprocess_yolo(
            raw,
            image_size=(640, 640),
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.3,
            iou_threshold=0.5,
            class_map={0: "sack"},
            has_objectness=True,
        )
        assert len(got) == 1
        assert got[0].confidence == pytest.approx(0.4)

    def test_a_confident_class_on_an_empty_anchor_is_dropped(self) -> None:
        """The whole reason objectness exists. Class score 0.95 says "if there is
        something here it is a sack"; objectness 0.01 says there is nothing here.
        Reading the class score alone keeps the box."""
        raw = self._row(100, 100, 40, 40, 0.01, 0.95)
        got = postprocess_yolo(
            raw,
            image_size=(640, 640),
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.3,
            iou_threshold=0.5,
            class_map={0: "sack"},
            has_objectness=True,
        )
        assert got == []

    def test_reading_a_v5_output_without_the_flag_gets_it_wrong(self) -> None:
        """Documents the trap this parameter exists to close, so nobody 'simplifies'
        it into shape inference later. Same tensor, flag off: objectness 0.8 is taken
        for the sack score and a 0.4-confidence box is reported at 0.8."""
        raw = self._row(100, 100, 40, 40, 0.8, 0.5)
        wrong = postprocess_yolo(
            raw,
            image_size=(640, 640),
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.3,
            iou_threshold=0.5,
            class_map={0: "sack"},
            has_objectness=False,
        )
        assert len(wrong) == 1
        assert wrong[0].confidence == pytest.approx(0.8)  # not 0.4 — and nothing raised

    def test_a_short_row_is_refused_when_objectness_is_expected(self) -> None:
        raw = np.array([[[10.0, 10.0, 5.0, 5.0, 0.9]] * 8], dtype=np.float32)
        with pytest.raises(ValueError, match="objectness"):
            postprocess_yolo(
                raw,
                image_size=(64, 64),
                scale=1.0,
                pad=(0.0, 0.0),
                min_confidence=0.1,
                iou_threshold=0.5,
                class_map={0: "sack"},
                has_objectness=True,
            )


class TestAspectFilter:
    def test_a_person_shaped_box_is_dropped(self) -> None:
        """A sack-only model has no class for a worker, and on low-resolution CCTV an
        upright person is the commonest false positive. Measured by the reference
        implementation at h/w ~2.2 for people, <=1.5 for sacks."""
        tall = np.array([[[100, 100, 20, 60, 0.9, 0.9]] * 8], dtype=np.float32)  # h/w = 3
        got = postprocess_yolo(
            tall,
            image_size=(640, 640),
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.3,
            iou_threshold=0.5,
            class_map={0: "sack"},
            has_objectness=True,
            max_aspect=1.6,
        )
        assert got == []

    def test_a_sack_shaped_box_survives(self) -> None:
        wide = np.array([[[100, 100, 60, 40, 0.9, 0.9]] * 8], dtype=np.float32)  # h/w = 0.67
        got = postprocess_yolo(
            wide,
            image_size=(640, 640),
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.3,
            iou_threshold=0.5,
            class_map={0: "sack"},
            has_objectness=True,
            max_aspect=1.6,
        )
        assert len(got) == 1

    def test_zero_disables_it(self) -> None:
        """The right default for a multi-class model, which can already tell a
        vehicle from a sack and would lose every upright one to this filter."""
        tall = np.array([[[100, 100, 20, 60, 0.9, 0.9]] * 8], dtype=np.float32)
        got = postprocess_yolo(
            tall,
            image_size=(640, 640),
            scale=1.0,
            pad=(0.0, 0.0),
            min_confidence=0.3,
            iou_threshold=0.5,
            class_map={0: "sack"},
            has_objectness=True,
            max_aspect=0.0,
        )
        assert len(got) == 1


class TestTheShippedDefault:
    """What a fresh clone actually runs."""

    def test_the_default_model_ships_with_a_sidecar_that_matches_it(self) -> None:
        from app.core.settings import load_settings
        from app.vision.model_resolve import resolve_model_path

        weights = resolve_model_path(load_settings().model.active, None)
        meta = load_meta(weights)
        assert weights.is_file()
        # If the shipped default is the cuval detector it MUST be read as YOLOv5;
        # decoding it as YOLO11 is the silent-wrong-boxes case.
        if "cuval" in weights.name:
            assert meta.layout == "yolov5"
            assert meta.classes == {0: "sack"}
            assert meta.max_aspect > 0


class TestBuildCountingDetector:
    """SAC-40: one place builds the detector both workers run.

    The camera worker and the upload worker each had their own copy of these three
    steps. FS-804 requires an upload to be analysed by the same model version as the
    live session it is compared against — and "same version" has to mean the same
    decoding and the same set of classes, or the comparison is between two different
    systems that happen to share a filename.
    """

    @staticmethod
    def _settings(active: str, context: str = "", confidence: float = 0.45):
        return SimpleNamespace(
            model=SimpleNamespace(active=active, context=context, context_confidence=confidence)
        )

    def test_the_context_model_is_attached_when_configured(self, tmp_path: Path) -> None:
        primary = write(tmp_path, {"layout": "yolov5", "classes": {"0": "sack"}})
        context = tmp_path / "coco.onnx"
        context.write_bytes(b"x")
        built = build_counting_detector(self._settings(str(primary), str(context)))
        # Asserted on behaviour, not on the object graph: the composite has to still
        # report the COUNTING model's version, because that string is what a session
        # row claims produced its numbers.
        assert built.model_version_name == primary.stem
        assert isinstance(built, CompositeDetector)
        assert built._context is not None
        assert built._context.class_map == dict(COCO_CONTEXT_MAP)
        assert built._context.min_confidence == 0.45

    def test_no_context_configured_is_the_primary_alone(self, tmp_path: Path) -> None:
        primary = write(tmp_path, {"layout": "yolov5", "classes": {"0": "sack"}})
        built = build_counting_detector(self._settings(str(primary)))
        assert built._context is None
        assert built.model_version_name == primary.stem

    def test_a_missing_context_model_does_not_stop_the_worker(self, tmp_path: Path) -> None:
        """The counting model is essential; the context model is decoration.

        A worker that refused to start because the extra model was missing would
        trade a complete outage for a cosmetic regression. It is logged instead —
        and the sacks keep being counted.
        """
        primary = write(tmp_path, {"layout": "yolov5", "classes": {"0": "sack"}})
        built = build_counting_detector(
            self._settings(str(primary), str(tmp_path / "not-there.onnx"))
        )
        assert built._context is None
        assert built.model_version_name == primary.stem

    def test_a_missing_counting_model_still_refuses_to_start(self, tmp_path: Path) -> None:
        with pytest.raises(NoModelAvailable):
            build_counting_detector(self._settings(str(tmp_path / "gone.onnx")))
