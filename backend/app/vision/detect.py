"""Detection — find sacks and vehicles in one frame (FR-201…FR-203, TDD §7.3).

The model sits behind a narrow interface: the counting path must be provable
without weights or an inference runtime (ScriptedDetector drives CI), and the
detector family is swappable (RF-DETR primary, DEIM fallback per BRD §14)
without touching counting logic.

Every detector carries a ``model_version_name`` recorded on observations and
sessions (FR-203, OQ-19) — a bad model is always attributable.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import structlog

log = structlog.get_logger("detect")

#: What a detection can be.
#:
#: `sack` and `vehicle` are the COUNTING vocabulary — the classes the trained mill
#: detector produces and the two the trackers consume.
#:
#: `vehicle` here is the mill model's own class and drives the session lifecycle:
#: `VehicleTracker` consumes it, and once one is seen its later absence for
#: `t_vehicle_absent_s` moves the session to DEPARTING and then finalises it. It is a
#: session-lifecycle input, not an operator-facing counter.
ClassName = Literal["sack", "vehicle"]

#: The classes any tracker consumes, and therefore the only ones that can be counted.
#: Named so the safety property is stated once and can be asserted, rather than being
#: an emergent consequence of two string comparisons in tracker.py.
COUNTING_CLASSES: frozenset[str] = frozenset({"sack", "vehicle"})

# RF-DETR two-class fine-tune convention (TDD §14): index → class name.
DEFAULT_CLASS_MAP: dict[int, ClassName] = {1: "sack", 2: "vehicle"}


@dataclass(frozen=True)
class Detection:
    """One candidate object in one frame, pixel coordinates (x1,y1,x2,y2)."""

    bbox: tuple[float, float, float, float]
    confidence: float
    class_name: ClassName


class Detector(abc.ABC):
    """Frame in, candidates out. No state that survives a frame."""

    model_version_name: str = "unspecified"
    #: Whether the workers are running a DEGRADED fallback rather than the configured
    #: counting model. A real class attribute — not a value monkey-patched on after
    #: construction — so `report_loaded_model` can read it off *any* detector (a bare
    #: `ScriptedDetector` in the offline path included) without an AttributeError, and so the
    #: default is the honest one: a detector nobody marked as a fallback is not a fallback.
    #: `build_counting_detector` builds the single counting model directly and leaves this
    #: False; the flag — and the `/api/health` field it feeds — is kept as the place a future
    #: degraded-model path would surface to an operator, but nothing sets it True today.
    fallback_active: bool = False

    @abc.abstractmethod
    def detect(self, image: np.ndarray) -> list[Detection]:
        """Return candidates for one BGR frame, any order, unfiltered by zone."""


class ScriptedDetector(Detector):
    """Pre-written detections, one list per frame — how CI proves the pipeline.

    A failure downstream of a ScriptedDetector can only be the pipeline's
    fault: exact positions, no model, no download, no inference cost.
    """

    model_version_name = "scripted-test-detector"

    def __init__(self, script: list[list[Detection]], *, loop_last: bool = False) -> None:
        self._script = script
        self._frame = 0
        self._loop_last = loop_last

    def detect(self, image: np.ndarray) -> list[Detection]:
        if self._frame >= len(self._script):
            if self._loop_last and self._script:
                return list(self._script[-1])
            return []
        out = self._script[self._frame]
        self._frame += 1
        return list(out)


def letterbox(image: np.ndarray, size: int) -> tuple[np.ndarray, float, tuple[float, float]]:
    """Resize keeping aspect ratio onto a size×size canvas (RF-DETR input).

    Returns (canvas, scale, (pad_x, pad_y)) so detections can be mapped back:
    original = (canvas_coord − pad) ÷ scale.
    """
    import cv2

    height, width = image.shape[:2]
    scale = min(size / width, size / height)
    new_w, new_h = round(width * scale), round(height * scale)
    resized = cv2.resize(image, (new_w, new_h))
    canvas = np.full((size, size, 3), 114, dtype=image.dtype)
    # Integer padding: the content is placed at whole pixels, so the undo must
    # subtract whole pixels too — a float pad biases every box by half a pixel.
    pad_x, pad_y = (size - new_w) // 2, (size - new_h) // 2
    canvas[pad_y : pad_y + new_h, pad_x : pad_x + new_w] = resized
    return canvas, scale, (float(pad_x), float(pad_y))


def _sigmoid(x: np.ndarray) -> np.ndarray:
    """Branch-stable logistic: no overflow warning on large negative logits."""
    out = np.empty_like(x, dtype=np.float64)
    positive = x >= 0
    out[positive] = 1.0 / (1.0 + np.exp(-x[positive]))
    exp_x = np.exp(x[~positive])
    out[~positive] = exp_x / (1.0 + exp_x)
    return out


def postprocess_rfdetr(
    boxes: np.ndarray,
    logits: np.ndarray,
    *,
    image_size: tuple[int, int],
    input_size: int,
    scale: float,
    pad: tuple[float, float],
    min_confidence: float,
    class_map: dict[int, ClassName],
) -> list[Detection]:
    """Map RF-DETR ONNX outputs back to pixel-space detections.

    ``boxes``: (N, 4) as normalized (cx, cy, w, h) in letterboxed input space.
    ``logits``: (N, C) raw class logits (sigmoid-activated per RF-DETR/DETR
    convention — no background softmax).
    """
    width, height = image_size
    if logits.size and (max(class_map) >= logits.shape[-1]):
        # A class-map/export mismatch would otherwise drop every prediction
        # silently — indistinguishable from an empty scene.
        raise ValueError(
            f"class map indices {sorted(class_map)} exceed logits width {logits.shape[-1]}: "
            "the engine export and the class map disagree"
        )
    scores = _sigmoid(logits)
    out: list[Detection] = []
    for i in range(boxes.shape[0]):
        row = scores[i]
        if not np.all(np.isfinite(row)):
            # NaN/inf from a broken FP16 engine must be rejected explicitly:
            # `nan < threshold` is False, so it would otherwise pass the gate.
            continue
        class_idx = int(np.argmax(row))
        confidence = float(row[class_idx])
        if confidence < min_confidence:
            continue
        class_name = class_map.get(class_idx)
        if class_name is None:
            continue  # background / unmapped index
        cx, cy, w, h = boxes[i] * input_size
        x1 = (cx - w / 2.0 - pad[0]) / scale
        y1 = (cy - h / 2.0 - pad[1]) / scale
        x2 = (cx + w / 2.0 - pad[0]) / scale
        y2 = (cy + h / 2.0 - pad[1]) / scale
        # Clamp to the frame; degenerate boxes are dropped.
        x1, x2 = max(0.0, min(x1, width)), max(0.0, min(x2, width))
        y1, y2 = max(0.0, min(y1, height)), max(0.0, min(y2, height))
        if x2 <= x1 or y2 <= y1:
            continue
        out.append(Detection(bbox=(x1, y1, x2, y2), confidence=confidence, class_name=class_name))
    return out


def _session_options(intra_op_threads: int) -> Any:
    """ONNX Runtime session options that stop N camera workers thrashing (SAC-87).

    Left to itself the CPU provider sizes its thread pool from the machine's CORE COUNT,
    so every camera worker asks for the whole box and N workers oversubscribe it N-fold.
    The cost is not the arithmetic of sharing, it is the contention: measured on 4 vCPU
    with two cameras, unpinned gave 2.20 and 2.26 fps (4.46 aggregate) and two threads
    each gave 3.43 and 3.27 (6.70 aggregate) — half again as much work out of one box.

    ``0`` returns ``None`` and the library decides, which is deliberately the default: on a
    ONE-camera host pinning COSTS throughput (6.82 fps unpinned against 3.39 at two
    threads), so the pool is only ever narrowed by a caller that knows how many cameras
    are sharing the machine.

    One thread per camera is NOT the answer, and the measurement is why: at one thread each
    the same two cameras managed 2.05 and 1.93 fps — worse than unpinned. The useful value
    is cores divided by cameras, not one.
    """
    if intra_op_threads <= 0:
        return None
    import onnxruntime as ort  # imported here so CI stays runtime-free

    options = ort.SessionOptions()
    options.intra_op_num_threads = int(intra_op_threads)
    # One inter-op thread: this graph is a single sequential chain, so a pool for running
    # independent branches in parallel has nothing to run and only adds contention.
    options.inter_op_num_threads = 1
    return options


class OnnxRfDetrDetector(Detector):
    """RF-DETR via ONNX Runtime (CPU) / TensorRT EP (deployment GPU).

    The runtime import is lazy so CI never needs onnxruntime unless this
    class is instantiated; the session is injectable for contract tests.
    """

    def __init__(
        self,
        engine_path: str,
        *,
        model_version_name: str,
        input_size: int = 704,
        min_confidence: float = 0.40,
        class_map: dict[int, ClassName] | None = None,
        session: Any = None,
        providers: list[str] | None = None,
        boxes_output: str = "dets",
        logits_output: str = "labels",
        intra_op_threads: int = 0,
    ) -> None:
        self.engine_path = engine_path
        self.model_version_name = model_version_name
        self.input_size = input_size
        self.min_confidence = min_confidence
        self.class_map = class_map or dict(DEFAULT_CLASS_MAP)
        self._session = session
        self._providers = providers or ["CPUExecutionProvider"]
        #: SAC-87. Threads this session may use, or 0 to let the library choose. Set by
        #: whoever knows how many camera workers share the host.
        self.intra_op_threads = int(intra_op_threads or 0)
        self.boxes_output = boxes_output
        self.logits_output = logits_output

    def _load(self) -> Any:
        if self._session is None:
            import onnxruntime as ort  # imported here so CI stays runtime-free

            self._session = ort.InferenceSession(
                self.engine_path,
                sess_options=_session_options(self.intra_op_threads),
                providers=self._providers,
            )
        return self._session

    def detect(self, image: np.ndarray) -> list[Detection]:
        session = self._load()
        canvas, scale, pad = letterbox(image, self.input_size)
        # BGR→RGB, HWC→CHW, [0,1] float32, batch of 1 (rfdetr export convention).
        tensor = canvas[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0
        input_name = session.get_inputs()[0].name
        # Outputs bound BY NAME: positional unpacking silently mis-maps boxes
        # and logits if an export orders them differently.
        names = [o.name for o in session.get_outputs()]
        outputs = dict(zip(names, session.run(names, {input_name: tensor}), strict=True))
        boxes = outputs[self.boxes_output]
        logits = outputs[self.logits_output]
        return postprocess_rfdetr(
            boxes[0],
            logits[0],
            image_size=(image.shape[1], image.shape[0]),
            input_size=self.input_size,
            scale=scale,
            pad=pad,
            min_confidence=self.min_confidence,
            class_map=self.class_map,
        )


class YoloOnnxDetector(Detector):
    """YOLO-family ONNX detector — the model the synthetic training run produces.

    Sits behind the same ``Detector`` interface as RF-DETR, so which architecture
    counts the sacks is a deployment choice and not a code change. The postprocess
    below is YOLO's own output layout: ``(1, 4 + num_classes, num_anchors)`` with
    xywh in input-space pixels and per-class scores, no objectness column.

    Letterboxing is undone with the same integer padding ``letterbox`` applied,
    because a half-pixel bias on every box shifts the FS-306 zone test at exactly
    the moment a sack crosses the bed edge — which is the decision BR-04 turns on.
    """

    def __init__(
        self,
        engine_path: str,
        *,
        model_version_name: str,
        input_size: int = 512,
        min_confidence: float = 0.25,
        iou_threshold: float = 0.55,
        class_map: dict[int, ClassName] | None = None,
        session: Any = None,
        providers: list[str] | None = None,
        has_objectness: bool = False,
        max_aspect: float = 0.0,
        intra_op_threads: int = 0,
    ) -> None:
        self.engine_path = engine_path
        self.model_version_name = model_version_name
        self.input_size = input_size
        self.min_confidence = min_confidence
        self.iou_threshold = iou_threshold
        # The training class order (training/synth/scene.py): 0 sack, 1 vehicle.
        self.class_map = class_map or {0: "sack", 1: "vehicle"}
        self._session = session
        self._providers = providers or ["CPUExecutionProvider"]
        #: SAC-87. Threads this session may use, or 0 to let the library choose. Set by
        #: whoever knows how many camera workers share the host.
        self.intra_op_threads = int(intra_op_threads or 0)
        #: YOLOv5 exports carry an objectness column; YOLO11 exports do not. Stated,
        #: never guessed — see `postprocess_yolo`.
        self.has_objectness = has_objectness
        self.max_aspect = max_aspect

    def _load(self) -> Any:
        if self._session is None:
            import onnxruntime as ort  # imported here so CI stays runtime-free

            self._session = ort.InferenceSession(
                self.engine_path,
                sess_options=_session_options(self.intra_op_threads),
                providers=self._providers,
            )
        return self._session

    def detect(self, image: np.ndarray) -> list[Detection]:
        session = self._load()
        canvas, scale, pad = letterbox(image, self.input_size)
        tensor = canvas[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0
        input_name = session.get_inputs()[0].name
        raw = session.run(None, {input_name: tensor})[0]
        return postprocess_yolo(
            raw,
            image_size=(image.shape[1], image.shape[0]),
            scale=scale,
            pad=pad,
            min_confidence=self.min_confidence,
            iou_threshold=self.iou_threshold,
            class_map=self.class_map,
            has_objectness=self.has_objectness,
            max_aspect=self.max_aspect,
        )


def nms(boxes: list[Detection], iou_threshold: float) -> list[Detection]:
    """Greedy per-class non-maximum suppression, highest confidence first.

    Per class, not class-agnostic: a sack resting against a vehicle overlaps it
    heavily, and suppressing across classes would delete one of the two objects the
    counting engine needs to see together.
    """
    from app.vision.geometry import iou as box_iou

    kept: list[Detection] = []
    for candidate in sorted(boxes, key=lambda d: -d.confidence):
        if all(
            box_iou(candidate.bbox, other.bbox) <= iou_threshold
            for other in kept
            if other.class_name == candidate.class_name
        ):
            kept.append(candidate)
    return kept


def postprocess_yolo(
    raw: np.ndarray,
    *,
    image_size: tuple[int, int],
    scale: float,
    pad: tuple[float, float],
    min_confidence: float,
    iou_threshold: float,
    class_map: dict[int, ClassName],
    has_objectness: bool = False,
    max_aspect: float = 0.0,
) -> list[Detection]:
    """Map a YOLO ONNX output tensor back to pixel-space detections.

    ``has_objectness`` selects the layout, and is a parameter rather than something
    inferred from the shape **on purpose**. YOLOv5 emits ``(N, 5 + classes)`` with an
    objectness column between the box and the class scores; YOLO11 emits
    ``(N, 4 + classes)`` with none. On a single-class model the two are
    ``(N, 6)`` and ``(N, 5)`` — no shape tells them apart with certainty, and
    guessing wrong makes column 4 (objectness) read as a class score. That does not
    fail: it produces confident, plausible, wrong detections, which is the exact
    outcome this project refuses. The caller states the layout; a mismatch is then a
    configuration error somebody can find.

    ``max_aspect`` drops boxes taller than that multiple of their width. A sack-only
    detector has no class for a person, and on low-resolution CCTV an upright worker
    is the most common false positive; the reference implementation measured people
    at h/w ≈ 2.2 and sacks at ≤ 1.5. ``0`` disables it — the correct default for a
    multi-class model that can already tell a vehicle from a sack.
    """
    array = np.asarray(raw)
    if array.ndim == 3:
        array = array[0]
    if array.shape[0] < array.shape[1]:
        array = array.T  # (anchors, 4 + classes)
    minimum = 6 if has_objectness else 5
    if array.shape[1] < minimum:
        raise ValueError(
            f"YOLO output has {array.shape[1]} columns; expected 4 box values"
            + (" plus objectness" if has_objectness else "")
            + " plus at least one class score — the export and this postprocess disagree"
        )
    objectness = array[:, 4] if has_objectness else None
    if has_objectness:
        array = np.concatenate([array[:, :4], array[:, 5:]], axis=1)
    class_count = array.shape[1] - 4
    if class_map and max(class_map) >= class_count:
        # Silently dropping every prediction would be indistinguishable from an
        # empty scene, which is the one thing a detector must never fake.
        raise ValueError(
            f"class map indices {sorted(class_map)} exceed the {class_count} classes in "
            "the export: the engine and the class map disagree"
        )
    width, height = image_size

    # ── Screening, vectorised ──────────────────────────────────────────────
    #
    # This used to be a Python loop over EVERY anchor: 5,376 rows for the site model,
    # 25,200 for the shipped default. Measured, it cost 27 ms a frame on the site model
    # — about a third of that model's whole per-frame budget — and proportionally more on
    # the default, for work that discards all but a handful of rows.
    #
    # That is an accuracy matter, not a tidiness one. The counting engine needs several
    # consecutive looks at a sack above its confidence floor, and how many looks it gets
    # is set by the analysed frame rate (SAC-45's low-rate banner is about exactly that). Time
    # spent screening anchors in Python is looks the engine does not get.
    #
    # **The arithmetic that produces a box is deliberately NOT vectorised.** It stays the
    # original per-row Python below, run only over the rows that survive screening —
    # usually none to a few dozen. A box recomputed in float32 would differ in its last
    # bits, and a box that differs in its last bits can fall on the other side of the
    # FS-306 zone test at exactly the moment a sack crosses the bed edge, which is the
    # decision the whole net count turns on. So the fast path decides *which* rows, and the original
    # code decides *what they mean*.
    scores_all = array[:, 4:]
    viable = np.all(np.isfinite(scores_all), axis=1)
    if objectness is not None:
        # YOLOv5's confidence is objectness x class probability. Using the class score
        # alone would keep every anchor the head is confident is *a sack rather than
        # something else*, including the ones it is confident hold nothing at all.
        finite_obj = np.isfinite(objectness)
        viable &= finite_obj
        # Zeroed where objectness is not finite, so no inf/NaN reaches the product; those
        # rows are already excluded by `viable`.
        scores_all = scores_all * np.where(finite_obj, objectness, 0)[:, None]
    best = np.argmax(scores_all, axis=1)
    viable &= scores_all[np.arange(scores_all.shape[0]), best] >= min_confidence
    # A class index this build has no name for is dropped, exactly as `class_map.get`
    # returning None did.
    named = np.array([i in class_map for i in range(scores_all.shape[1])], dtype=bool)
    viable &= named[best]
    candidates = np.flatnonzero(viable)

    out: list[Detection] = []
    for position in candidates:
        index = int(best[position])
        confidence = float(scores_all[position, index])
        class_name = class_map[index]
        row = array[position]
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
            continue  # person-shaped: tall and narrow. See the docstring.
        out.append(Detection(bbox=(x1, y1, x2, y2), confidence=confidence, class_name=class_name))
    return nms(out, iou_threshold)


def counting_classes_of(detector: object) -> frozenset[str] | None:
    """Which of `COUNTING_CLASSES` this detector can EVER emit — or None when unknowable.

    A capability, read off the weights' own class map, and not a count of what any one
    frame contained. `pipeline._derive_zones` needs it because the counting region it can
    build depends on it: FS-306 derives the region from a detected `vehicle`, and
    `models/sack-detector-cuval-v1` — the model a fresh install runs — declares
    `{"0": "sack"}`, so no frame of any video will ever hand it one.
    `sack-detector-north-out-v1` declares `{"0": "sack", "1": "vehicle"}` and will.

    Two answers, and the second one is load-bearing rather than a formality:

    * a detector carrying a `class_map` is answered from it, narrowed to
      `COUNTING_CLASSES`;
    * anything else answers None, meaning *unknown*, and a caller must read that as
      "assume it can emit anything" rather than "it can emit nothing". `ScriptedDetector`
      and every other test double is in that class, and choosing a counting mode for them
      on the strength of an attribute they never had would decide the behaviour of
      production code from the absence of a field.
    """
    class_map = getattr(detector, "class_map", None)
    if class_map is None:
        return None
    return frozenset(str(name) for name in class_map.values()) & COUNTING_CLASSES
