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
from pathlib import Path
from typing import Any, Literal

import numpy as np
import structlog

from app.vision.categories import ALL_CATEGORIES, DETECTION_CLASS
from app.vision.geometry import iou

log = structlog.get_logger("detect")

#: What a detection can be.
#:
#: `sack` and `vehicle` are the COUNTING vocabulary — the classes the trained mill
#: detector produces and the two the trackers consume. Everything else is CONTEXT: it
#: is drawn on the video so an operator can see what is going on, and no tracker
#: consumes it, so it can never reach a count (SAC-40).
#:
#: `road_vehicle` is deliberately NOT `vehicle`, and the distinction is load-bearing
#: rather than cosmetic. `VehicleTracker` consumes `vehicle`, and a vehicle sighting
#: drives the session lifecycle: once one is seen, its later absence for
#: `t_vehicle_absent_s` moves the session to DEPARTING and then finalises it. A general
#: COCO model finds trucks in this footage at about 0.25 confidence, intermittently —
#: so feeding those into the lifecycle would auto-close an operator's open load the
#: moment a flaky detection stopped. The overlay still LABELS it "vehicle", because
#: that is what it is to the person looking at it.
ClassName = Literal["sack", "vehicle", "human", "animal", "road_vehicle"]

#: The classes any tracker consumes, and therefore the only ones that can be counted.
#: Named so the safety property is stated once and can be asserted, rather than being
#: an emergent consequence of two string comparisons in tracker.py.
COUNTING_CLASSES: frozenset[str] = frozenset({"sack", "vehicle"})
CONTEXT_CLASSES: frozenset[str] = frozenset({"human", "animal", "road_vehicle"})

#: Per-class confidence floor for the context model, **re-measured for yolov8m** on this
#: site's own footage (81 frames sampled across the 352x288 "Unload point North out" clip).
#: Re-measured, not inherited: these numbers were first taken from yolov8n, and carrying
#: them onto a different model would be exactly the mistake of using figures that were
#: honestly measured — just not on the thing they are now applied to.
#:
#:   human        55 detections, 26 of them at 0.40 or above, top 0.82. Every box is small
#:                (0.6%-10% of the frame), so yolov8n's frame-filling "people" — cargo
#:                texture at 0.17-0.31 — are simply gone. 0.40 is where the dense run of
#:                detections ends; below it they thin out from 0.38 to 0.11 with no clean
#:                break, so this floor is a judgement about diminishing returns rather than
#:                a measured cliff, and it is written down as such.
#:   animal       24 detections, **all false**. Peaks at 0.53, and the 0.49 one is a person
#:                in dark clothing standing on the sack stack. The floor sits above the
#:                highest observed false positive rather than at a round number. A real
#:                animal close enough to matter scores far above this.
#:   road_vehicle 59 detections of the lorry, 0.31-0.55, and every box covers 92%+ of the
#:                frame — correct, because this camera looks INTO the truck bed. Aligned
#:                with the tracker's `activation_confidence` (0.40) on purpose: a floor
#:                below it admits boxes the tracker then refuses to track, so they would be
#:                drawn on the video and never counted. Drawn-but-uncountable is worse than
#:                absent, because it looks like the count itself is broken.
#:
#: One number for all three would have to exceed 0.53 to exclude the animal noise, which
#: would discard most of the real people and the whole vehicle. A confident wrong label is
#: the failure this project refuses; a class-blind threshold trades one for the other.
#: Reported once each. Per-frame at 12 fps this would be millions of identical lines an
#: hour, and filling the disk is a worse outcome than the mis-configuration it reports
#: (the same reasoning as the overlay's unknown-state log).
_UNFLOORED_CLASSES: set[str] = set()

#: FS-1204: a measured floor per context class, not one threshold for all three. The
#: animal floor is the highest because every animal detection observed on pilot
#: footage so far has been false. The measurements are in models/README.md.
CONTEXT_MIN_CONFIDENCE: dict[str, float] = {
    "human": 0.40,
    "animal": 0.65,
    "road_vehicle": 0.40,
}

#: A `sack` box overlapping a `human` box by at least this much IS that person.
#:
#: **Measured on the product owner's own footage, on the frames where a count was
#: committed.** The mill model has a single class and no notion of a worker, and on the
#: tailgate camera it boxed a man's torso at 0.86 confidence and the counting engine
#: booked him as a sack. The two box sets are already both in this class's hands, so the
#: evidence needed to refuse that was present and unused.
#:
#: The separation is not marginal, which is the only reason a threshold is defensible
#: here. A worker *carrying* a sack produces two boxes that are adjacent rather than
#: coincident — the sack rides on the shoulder or the head, so it sits beside or above
#: the person's box:
#:
#:     clip 2, four real carries      IoU(sack, human) = 0.126, 0.134, 0.145, 0.161
#:     clip 2, the man counted        IoU(sack, human) = 0.541   (96% of the sack box
#:                                    was inside the human box)
#:     clip 1, nine real carries      IoU(sack, human) = 0.000 — no human box near any
#:
#: 0.35 sits between the two clusters with more than a factor of two of margin on each
#: side. It is a judgement about where a gap is, not a fitted number, and the gap is what
#: makes it safe: a threshold tuned to sit just under 0.541 would be a different thing.
HUMAN_VETO_IOU: float = 0.35

# RF-DETR two-class fine-tune convention (TDD §14): index → class name.
DEFAULT_CLASS_MAP: dict[int, ClassName] = {1: "sack", 2: "vehicle"}

#: COCO index → context class, for a general-purpose detector run ALONGSIDE the mill
#: model (SAC-40). Only the classes a loading bay can plausibly contain are listed: an
#: 80-class map invites "boat" and "cake" onto the video, both of which this model
#: really does report on 352x288 CCTV — and a confident wrong label is worse than no
#: label, because it teaches an operator to disbelieve the right ones.
COCO_CONTEXT_MAP: dict[int, ClassName] = {
    0: "human",
    1: "road_vehicle",  # bicycle
    2: "road_vehicle",  # car
    3: "road_vehicle",  # motorcycle
    5: "road_vehicle",  # bus
    7: "road_vehicle",  # truck
    14: "animal",  # bird
    15: "animal",  # cat
    16: "animal",  # dog
    17: "animal",  # horse
    18: "animal",  # sheep
    19: "animal",  # cow
    20: "animal",  # elephant
    21: "animal",  # bear
}


@dataclass(frozen=True)
class Detection:
    """One candidate object in one frame, pixel coordinates (x1,y1,x2,y2)."""

    bbox: tuple[float, float, float, float]
    confidence: float
    class_name: ClassName


class Detector(abc.ABC):
    """Frame in, candidates out. No state that survives a frame."""

    model_version_name: str = "unspecified"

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
    ) -> None:
        self.engine_path = engine_path
        self.model_version_name = model_version_name
        self.input_size = input_size
        self.min_confidence = min_confidence
        self.class_map = class_map or dict(DEFAULT_CLASS_MAP)
        self._session = session
        self._providers = providers or ["CPUExecutionProvider"]
        self.boxes_output = boxes_output
        self.logits_output = logits_output

    def _load(self) -> Any:
        if self._session is None:
            import onnxruntime as ort  # imported here so CI stays runtime-free

            self._session = ort.InferenceSession(self.engine_path, providers=self._providers)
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
        #: YOLOv5 exports carry an objectness column; YOLO11 exports do not. Stated,
        #: never guessed — see `postprocess_yolo`.
        self.has_objectness = has_objectness
        self.max_aspect = max_aspect

    def _load(self) -> Any:
        if self._session is None:
            import onnxruntime as ort  # imported here so CI stays runtime-free

            self._session = ort.InferenceSession(self.engine_path, providers=self._providers)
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


class CompositeDetector(Detector):
    """The mill detector plus a general-purpose one, on the same frame (SAC-40).

    The operator asked for humans, vehicles and animals as well as sacks. Retraining
    the mill model to four classes needs a labelled four-class dataset of this site,
    which does not exist — and the sack model's value is precisely that it was
    fine-tuned on this footage, so widening it risks the one thing that works.

    Running a second, already-trained model beside it costs no data and no training. It
    also keeps the two answers separable: the mill model owns what gets counted, the
    context model owns what gets drawn, and neither can affect the other's job.

    **Cost, measured on the deployment VM's CPUs:** the mill model is ~750 ms per frame
    and yolov8n adds ~95 ms, so about +13%. yolov8s is ~137 ms and yolov8m ~319 ms; the
    model is a config value because that trade belongs to whoever is watching the count,
    not to this file.

    **A failure in the context model is not a failure of counting.** Its exceptions are
    caught and logged: sacks keep being counted with no context boxes, which is exactly
    the old behaviour. The reverse is not true — if the mill model raises, that
    propagates, because a frame with no sack detection is not a frame worth counting.
    """

    def __init__(
        self,
        primary: Detector,
        context: Detector | None,
        *,
        class_floors: dict[str, float] | None = None,
        categories: frozenset[str] | None = None,
        human_veto_iou: float = 0.0,
    ) -> None:
        self._primary = primary
        self._context = context
        self._floors = dict(CONTEXT_MIN_CONFIDENCE if class_floors is None else class_floors)
        self._human_veto_iou = float(human_veto_iou)
        #: How many `sack` boxes the veto has thrown away, for the lifetime of this
        #: detector. Public because a suppression nobody can see is indistinguishable
        #: from a detector that missed the sack, and this is the number that tells them
        #: apart without a log line per frame.
        self.vetoed_sacks = 0
        self.model_version_name = primary.model_version_name
        self.set_categories(
            frozenset(ALL_CATEGORIES) if categories is None else frozenset(categories)
        )
        if self._human_veto_iou > 0.0 and context is None:
            # Said once, because a veto that cannot run is indistinguishable from a veto
            # that ran and found nothing — and the difference is whether workers are
            # being counted as sacks on this installation.
            log.warning(
                "human_veto_inert_without_context_model",
                iou=self._human_veto_iou,
                detail="model.context is unset, so there are no human boxes to veto against",
            )

    def set_categories(self, categories: frozenset[str]) -> None:
        """Follow the operator's checkboxes (SAC-41, FS-1202).

        The requirement is that an unselected category is *ignored completely* — not
        detected, not drawn, not counted — so this does not filter results afterwards:
        it decides which models run at all. That is the only version of the rule that is
        both true and worth having, because filtering after inference would still spend
        the frame time and would still put the boxes one bug away from the screen.

        The consequence worth stating: with **Sack** unselected the mill model does not
        run, and the mill model is the only source of the `vehicle` class that starts and
        ends loads automatically (FS-401). Loads then have to be started and ended by
        hand. That is not a loss on a fixed-bed calibration, which derives no vehicle
        anyway, and the dashboard says so beside the checkboxes rather than leaving an
        operator to discover it.
        """
        self._categories = frozenset(categories)
        wanted = {DETECTION_CLASS[c] for c in ALL_CATEGORIES if c in self._categories}
        if self._run_primary_for(self._categories):
            # The mill model's own `vehicle` class is kept whatever the checkboxes say.
            # It is not a counted category — `DETECTION_CLASS["vehicle"]` is
            # `road_vehicle` — it is how FS-401 knows a truck arrived and where its bed
            # is. Filtering it out because "Vehicle" is unticked would stop sacks being
            # counted, which is the opposite of what unticking Vehicle asks for.
            wanted.add("vehicle")
        self._wanted_classes = frozenset(wanted)
        # `sack` gates the mill model; anything else gates the context model. Recomputed
        # here rather than asked per frame, because it is answered once per selection
        # change and per-frame work in the detector is what costs the count its rate.
        self._run_primary = self._run_primary_for(self._categories)
        self._run_context = bool(self._categories - {"sack"})

    @staticmethod
    def _run_primary_for(categories: frozenset[str]) -> bool:
        return "sack" in categories

    @property
    def categories(self) -> frozenset[str]:
        return self._categories

    @property
    def _veto_active(self) -> bool:
        """Whether the human veto has anything to do this frame.

        It needs a threshold, a context model to get human boxes from, and sacks being
        counted — vetoing a class nobody is counting changes nothing and costs a frame.
        """
        return self._human_veto_iou > 0.0 and self._context is not None and self._run_primary

    def detect(self, image: np.ndarray) -> list[Detection]:
        # The mill model is skipped entirely when sacks are not being counted. This is
        # the whole speed argument for the checkboxes: it is ~750 ms of the frame budget
        # on the deployment VM, against ~95 ms for the context model.
        found = (
            [d for d in self._primary.detect(image) if d.class_name in self._wanted_classes]
            if self._run_primary
            else []
        )
        # The context model runs when its boxes will be DRAWN, and also when the veto
        # needs them even though they will not be. That second case is deliberate and it
        # is the whole reason `_veto_active` is separate from `_run_context`: with the
        # veto tied to the People checkbox, unticking People would change the count.
        # A checkbox documented as unable to affect the count must not affect it, so the
        # cost of the context model is paid whenever sacks are counted and the veto is on.
        if self._context is None or not (self._run_context or self._veto_active):
            return found
        try:
            extra = self._context.detect(image)
        except Exception as exc:  # noqa: BLE001 - context is decoration, counting is not
            log.warning("context_detector_failed", error=str(exc))
            return found
        if self._veto_active:
            found = self._veto_people(found, extra)
        # When the boxes were fetched only for the veto, `_admits` is what keeps them off
        # the screen: it refuses any class outside the selection, so FS-1202's rule that
        # an unselected category is not drawn holds here without a second guard. An
        # early return would have been that second guard, and a branch no test can
        # distinguish from its absence is a branch that will one day be wrong quietly.
        #
        # Context detections are otherwise appended, never merged or de-duplicated
        # against the primary's: a sack and a person legitimately overlap when a worker
        # carries one, and dropping either box would delete the very frame the operator
        # wants to look at. The veto above is narrower than that — see `HUMAN_VETO_IOU`
        # for the measured gap between "carrying a sack" and "is the sack".
        #
        # The per-class floor is applied HERE and not in the context detector, because
        # this class is already the boundary that decides what the context model is
        # allowed to contribute.
        return [*found, *(d for d in extra if self._admits(d))]

    def _veto_people(self, found: list[Detection], extra: list[Detection]) -> list[Detection]:
        """Drop primary detections that are a person the context model also found.

        Only `human` boxes that clear the same confidence floor used to decide whether a
        person is worth drawing count as evidence — one standard of proof for "there is a
        person there", not a laxer one because this use is invisible.

        Only the counted class is vetoed. The mill model's `vehicle` class drives the
        session lifecycle rather than a count, and a truck box legitimately contains
        every person in the bay.
        """
        floor = self._floors.get("human")
        if floor is None:
            return found
        people = [d.bbox for d in extra if d.class_name == "human" and d.confidence >= floor]
        if not people:
            return found
        kept: list[Detection] = []
        for detection in found:
            if detection.class_name == "sack":
                overlap = max(iou(detection.bbox, person) for person in people)
                if overlap >= self._human_veto_iou:
                    # Counted always, logged once. A worker standing in shot is vetoed
                    # on every frame he is in, so a line per veto is tens of thousands
                    # of identical lines an hour — the same reasoning as the unfloored
                    # class above, and filling the disk is worse than the fault it
                    # reports. `vetoed_sacks` is the honest total for anyone who asks.
                    self.vetoed_sacks += 1
                    if self.vetoed_sacks == 1:
                        log.info(
                            "sack_box_vetoed_as_person",
                            iou=round(overlap, 3),
                            confidence=round(detection.confidence, 3),
                            bbox=[round(v, 1) for v in detection.bbox],
                            detail="further vetoes are counted in vetoed_sacks, not logged",
                        )
                    continue
            kept.append(detection)
        return kept

    def _admits(self, detection: Detection) -> bool:
        """Whether one context detection is trustworthy enough to draw (FS-1204)."""
        if detection.class_name not in CONTEXT_CLASSES:
            return False
        # The selection is checked here as well as by `_run_context`, and that is not
        # redundant: `_run_context` is true when ANY of the three is selected, so with
        # only People ticked this is what stops an animal reaching the frame.
        if detection.class_name not in self._wanted_classes:
            return False
        floor = self._floors.get(detection.class_name)
        if floor is None:
            # A class nobody measured is a class nobody knows the false-positive rate
            # of, so it is not drawn — but it is SAID, once, because a detection that
            # vanishes for an unstated reason is indistinguishable from a model that
            # never found it, and whoever widened CONTEXT_CLASSES needs the clue.
            if detection.class_name not in _UNFLOORED_CLASSES:
                _UNFLOORED_CLASSES.add(detection.class_name)
                log.warning("context_class_has_no_confidence_floor", cls=detection.class_name)
            return False
        return detection.confidence >= floor


def build_context_detector(
    path: str | None,
    *,
    min_confidence: float,
    input_size: int = 640,
) -> Detector | None:
    """A COCO YOLO as the context detector, or None when it is switched off.

    `min_confidence` is only the MODEL-level floor — the point below which a box is not
    worth carrying at all. What actually reaches the screen is decided per class by
    `CONTEXT_MIN_CONFIDENCE`, because the classes are not equally trustworthy on this
    footage: people are found at 0.41-0.72 while every animal detection up to 0.59 was
    cargo in shadow. Set this to the LOWEST per-class floor, or the strictest class
    silently becomes the threshold for all of them.

    Worth stating alongside: this model also reported "boat" at 0.61 on a frame whose
    real truck scored 0.25. `boat` is absent from `COCO_CONTEXT_MAP` for that reason —
    a confident wrong label is worse than no label.
    """
    if not path:
        return None
    return YoloOnnxDetector(
        path,
        # From the filename, not a literal. It was hard-coded to "coco-yolov8n", so
        # switching `model.context` to any other file would have gone on reporting the
        # old name — a provenance string quietly describing a model nobody is running.
        model_version_name=Path(path).stem,
        input_size=input_size,
        min_confidence=min_confidence,
        class_map=dict(COCO_CONTEXT_MAP),
        has_objectness=False,
    )
