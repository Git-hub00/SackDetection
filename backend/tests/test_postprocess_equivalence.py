"""SAC-63 — the vectorised anchor screen must mean exactly what the loop it replaced meant.

## Why it was changed

`postprocess_yolo` screened every anchor in a Python `for` loop: 5,376 rows for the site
model, 25,200 for the shipped default. Measured on real model output, that cost **33 ms a
frame** on the site model and **179 ms** on the default — the latter being more than the
inference it followed.

That is an accuracy matter, not tidiness. The counting engine needs several consecutive
looks at a sack above its floor, and how many looks it gets is set by the analysed frame
rate (SAC-45's low-rate banner is about exactly that). Time spent screening anchors in Python is
looks the engine does not get.

## Why this file exists

A faster postprocess is worth **nothing** unless it produces the same detections. A box
that moves by a fraction of a pixel can fall on the other side of the FS-306 zone test at
exactly the moment a sack crosses the bed edge, which is the decision the net count turns on.

So the original loop is kept here verbatim as `reference`, and every test compares the two.
`reference` is deliberately a copy rather than an import: it is the *specification* the fast
path has to meet, and a future edit to the fast path must be checked against what it
replaced rather than against itself.

The comparison is on `Detection` equality — box floats, confidence and class name — and
`Detection` is a frozen dataclass, so `==` is exact. Not `approx`. There is no tolerance
here on purpose: the box arithmetic is deliberately still the original per-row Python, run
only over the rows that survive screening, so the two should agree bit for bit. Any
tolerance would hide the one thing this file is for.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.vision.detect import Detection, nms, postprocess_yolo

REPO = Path(__file__).resolve().parents[2]


def reference(
    raw: np.ndarray,
    *,
    image_size: tuple[int, int],
    scale: float,
    pad: tuple[float, float],
    min_confidence: float,
    iou_threshold: float,
    class_map: dict[int, str],
    has_objectness: bool = False,
    max_aspect: float = 0.0,
) -> list[Detection]:
    """The pre-SAC-63 implementation, kept verbatim as the specification."""
    array = np.asarray(raw)
    if array.ndim == 3:
        array = array[0]
    if array.shape[0] < array.shape[1]:
        array = array.T
    objectness = array[:, 4] if has_objectness else None
    if has_objectness:
        array = np.concatenate([array[:, :4], array[:, 5:]], axis=1)
    width, height = image_size
    out: list[Detection] = []
    for position, row in enumerate(array):
        scores = row[4:]
        if not np.all(np.isfinite(scores)):
            continue
        if objectness is not None:
            obj = float(objectness[position])
            if not np.isfinite(obj):
                continue
            scores = scores * obj
        index = int(np.argmax(scores))
        confidence = float(scores[index])
        if confidence < min_confidence:
            continue
        class_name = class_map.get(index)
        if class_name is None:
            continue
        cx, cy, box_w, box_h = (float(v) for v in row[:4])
        x1 = (cx - box_w / 2.0 - pad[0]) / scale
        y1 = (cy - box_h / 2.0 - pad[1]) / scale
        x2 = (cx + box_w / 2.0 - pad[0]) / scale
        y2 = (cy + box_h / 2.0 - pad[1]) / scale
        x1, x2 = max(0.0, min(x1, width)), max(0.0, min(x2, width))
        y1, y2 = max(0.0, min(y1, height)), max(0.0, min(y2, height))
        if x2 <= x1 or y2 <= y1:
            continue
        if max_aspect and (y2 - y1) > max_aspect * (x2 - x1):
            continue
        out.append(Detection(bbox=(x1, y1, x2, y2), confidence=confidence, class_name=class_name))  # type: ignore[arg-type]
    return nms(out, iou_threshold)


def both(raw: np.ndarray, **kwargs) -> tuple[list[Detection], list[Detection]]:
    return reference(raw, **kwargs), postprocess_yolo(raw, **kwargs)


YOLO11 = dict(
    image_size=(352, 288),
    scale=1.4545,
    pad=(0.0, 46.0),
    iou_threshold=0.55,
    class_map={0: "sack", 1: "vehicle"},
    has_objectness=False,
    max_aspect=0.0,
)
YOLOV5 = dict(
    image_size=(478, 268),
    scale=1.3389,
    pad=(0.0, 140.0),
    iou_threshold=0.55,
    class_map={0: "sack"},
    has_objectness=True,
    max_aspect=1.6,
)


def yolo11_tensor(anchors: int = 400, seed: int = 1) -> np.ndarray:
    """`(1, 4 + classes, anchors)` — the layout a YOLO11 export emits."""
    rng = np.random.default_rng(seed)
    box = rng.uniform(20, 480, size=(4, anchors)).astype(np.float32)
    scores = rng.uniform(0.0, 1.0, size=(2, anchors)).astype(np.float32)
    return np.concatenate([box, scores], axis=0)[None]


def yolov5_tensor(anchors: int = 400, seed: int = 2) -> np.ndarray:
    """`(1, anchors, 5 + classes)` — objectness in column 4."""
    rng = np.random.default_rng(seed)
    box = rng.uniform(20, 620, size=(anchors, 4)).astype(np.float32)
    obj = rng.uniform(0.0, 1.0, size=(anchors, 1)).astype(np.float32)
    cls = rng.uniform(0.0, 1.0, size=(anchors, 1)).astype(np.float32)
    return np.concatenate([box, obj, cls], axis=1)[None]


class TestTheTwoAgreeOnSyntheticTensors:
    @pytest.mark.parametrize("conf", [0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0])
    def test_yolo11_at_every_confidence_floor(self, conf: float) -> None:
        raw = yolo11_tensor()
        old, new = both(raw, min_confidence=conf, **YOLO11)
        assert old == new
        assert isinstance(new, list)

    @pytest.mark.parametrize("conf", [0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0])
    def test_yolov5_with_objectness_at_every_floor(self, conf: float) -> None:
        raw = yolov5_tensor()
        old, new = both(raw, min_confidence=conf, **YOLOV5)
        assert old == new

    @pytest.mark.parametrize("nms_iou", [0.0, 0.2, 0.35, 0.55, 0.75, 1.0])
    def test_across_nms_thresholds(self, nms_iou: float) -> None:
        raw = yolo11_tensor(seed=7)
        kwargs = {**YOLO11, "iou_threshold": nms_iou}
        old, new = both(raw, min_confidence=0.2, **kwargs)
        assert old == new

    def test_equal_confidences_are_broken_the_same_way(self) -> None:
        """Anchor order decides which of two tied boxes survives NMS.

        `nms` sorts by `-confidence` with Python's stable sort, so for equal confidences
        the INPUT order is the tiebreak — and the fast path must therefore emit candidates
        in anchor order. Random tensors never tie, so nothing else in this file pins it:
        reversing the candidate order passed every other test here. Real model output does
        tie (many anchors saturate at the same value), and the surviving box would then be
        a different box in a different place, which is a different count.
        """
        # 12 and not 6: the layout check is `shape[0] < shape[1]`, so a 6x6 tensor is
        # genuinely ambiguous and would be read with rows and columns swapped. No real
        # export is square, but a fixture can be.
        anchors = 12
        box = np.zeros((4, anchors), dtype=np.float32)
        scores = np.zeros((2, anchors), dtype=np.float32)
        for i in range(anchors):
            # Heavily overlapping, so NMS keeps exactly one — and identical confidence, so
            # only the ordering can decide which.
            box[:, i] = (200.0 + i, 200.0 + i, 60.0, 60.0)
            scores[0, i] = 0.75
        raw = np.concatenate([box, scores], axis=0)[None]
        old, new = both(raw, min_confidence=0.5, **{**YOLO11, "iou_threshold": 0.3})
        assert len(old) == 1, "the fixture must actually create a tie NMS has to resolve"
        assert old == new

    @pytest.mark.parametrize("aspect", [0.0, 1.0, 1.6, 2.5])
    def test_across_aspect_filters(self, aspect: float) -> None:
        raw = yolov5_tensor(seed=11)
        kwargs = {**YOLOV5, "max_aspect": aspect}
        old, new = both(raw, min_confidence=0.15, **kwargs)
        assert old == new

    def test_a_class_index_with_no_name_is_dropped_by_both(self) -> None:
        """A three-class export read with a two-class map. The loop used
        `class_map.get(index) is None -> continue`; the fast path masks on the same
        condition, and getting it wrong would relabel or crash rather than drop."""
        rng = np.random.default_rng(3)
        box = rng.uniform(20, 480, size=(4, 300)).astype(np.float32)
        scores = rng.uniform(0.0, 1.0, size=(3, 300)).astype(np.float32)
        raw = np.concatenate([box, scores], axis=0)[None]
        kwargs = {**YOLO11, "class_map": {0: "sack", 2: "vehicle"}}
        old, new = both(raw, min_confidence=0.1, **kwargs)
        assert old == new

    def test_an_empty_result_is_empty_in_both(self) -> None:
        raw = yolo11_tensor()
        old, new = both(raw, min_confidence=1.01, **YOLO11)
        assert old == new == []


class TestTheAwkwardValues:
    """NaN and inf are where a vectorised rewrite silently diverges."""

    def test_a_nan_class_score_is_rejected_by_both(self) -> None:
        raw = yolo11_tensor(seed=5)
        raw[0, 4, 10] = np.nan
        raw[0, 5, 11] = np.nan
        old, new = both(raw, min_confidence=0.1, **YOLO11)
        assert old == new

    def test_an_infinite_class_score_behaves_the_same(self) -> None:
        raw = yolo11_tensor(seed=6)
        raw[0, 4, 20] = np.inf
        raw[0, 5, 21] = -np.inf
        old, new = both(raw, min_confidence=0.1, **YOLO11)
        assert old == new

    def test_a_nan_objectness_is_rejected_by_both(self) -> None:
        raw = yolov5_tensor(seed=8)
        raw[0, 30, 4] = np.nan
        raw[0, 31, 4] = np.inf
        old, new = both(raw, min_confidence=0.1, **YOLOV5)
        assert old == new

    def test_a_zero_objectness_row_cannot_survive_either_path(self) -> None:
        """The reason objectness is multiplied in rather than checked separately: a row
        the head is sure holds nothing must not be kept because its class score is high."""
        raw = yolov5_tensor(seed=9)
        raw[0, :, 4] = 0.0
        raw[0, :, 5] = 1.0
        old, new = both(raw, min_confidence=0.01, **YOLOV5)
        assert old == new == []


class TestAgainstTheRealModels:
    """Synthetic tensors exercise the branches; the shipped models exercise reality.

    Both are needed. A random tensor has no spatial structure, so it never produces the
    dense overlapping clusters a real frame does — and those are what NMS ordering
    actually decides between.
    """

    @pytest.mark.parametrize(
        ("name", "size", "kwargs"),
        [
            ("sack-detector-north-out-v1", 512, YOLO11),
            ("sack-detector-cuval-v1", 640, YOLOV5),
        ],
    )
    def test_real_model_output_matches_on_a_real_frame(
        self, name: str, size: int, kwargs: dict
    ) -> None:
        weights = REPO / "models" / f"{name}.onnx"
        frames = sorted((REPO / "work/site-north-out/dataset/images/test").glob("*.jpg"))
        if not weights.is_file() or not frames:
            pytest.skip(f"{name} or the site frames are not on this host")

        import cv2
        import onnxruntime as ort

        session = ort.InferenceSession(str(weights), providers=["CPUExecutionProvider"])
        inputs = session.get_inputs()[0].name
        checked = 0
        for path in frames[:12]:
            image = cv2.imread(str(path))
            height, width = image.shape[:2]
            ratio = min(size / width, size / height)
            new_w, new_h = round(width * ratio), round(height * ratio)
            canvas = np.full((size, size, 3), 114, dtype=image.dtype)
            px, py = (size - new_w) // 2, (size - new_h) // 2
            canvas[py : py + new_h, px : px + new_w] = cv2.resize(image, (new_w, new_h))
            tensor = canvas[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0
            raw = session.run(None, {inputs: tensor})[0]
            for conf in (0.10, 0.25, 0.35, 0.50):
                shared = {
                    **kwargs,
                    "image_size": (width, height),
                    "scale": ratio,
                    "pad": (float(px), float(py)),
                }
                old, new = both(raw, min_confidence=conf, **shared)
                assert old == new, f"{path.name} at conf {conf}"
                checked += 1
        assert checked == 48, "every frame and floor must have been compared"
