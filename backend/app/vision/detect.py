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
from dataclasses import dataclass, field
from pathlib import Path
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


#: YOLOE V2 open-vocabulary prompts, and the ONE place a prompt is turned into a class the
#: rest of the app understands (FS-201). The detector is queried with several natural-language
#: aliases per physical object because open-vocabulary recall is uneven — "grain sack" fires on
#: frames "sack" alone misses — but the pipeline downstream knows only `sack` and `vehicle`, so
#: every alias is collapsed here and nothing past this module ever sees "lorry" or "rice sack".
#: A prompt with no entry is a configuration error surfaced loudly at detector build time
#: (`YoloEDetector.__init__` raises), because a prompt the app cannot map is a class that would
#: silently never be counted.
YOLOE_DEFAULT_PROMPTS: tuple[str, ...] = (
    "sack",
    "grain sack",
    "rice sack",
    "truck",
    "lorry",
    "car",
    "vehicle",
)
PROMPT_TO_CLASS: dict[str, ClassName] = {
    "sack": "sack",
    "grain sack": "sack",
    "rice sack": "sack",
    "truck": "vehicle",
    "lorry": "vehicle",
    "car": "vehicle",
    "vehicle": "vehicle",
}


@dataclass(frozen=True)
class Detection:
    """One candidate object in one frame, pixel coordinates (x1,y1,x2,y2).

    ``mask`` is an OPTIONAL per-detection segmentation mask (a 2D numpy array at the
    model's mask resolution) carried only by the segmenting V2 detector; every other
    detector leaves it ``None`` and nothing downstream reads it. It is excluded from
    equality and the hash (``compare=False``) so the contract every existing caller
    depends on — a `Detection` compares and hashes on its box, confidence and class —
    is unchanged, and a numpy array (unhashable, ambiguous under ``==``) can be attached
    without breaking a single frozen-dataclass use elsewhere.
    """

    bbox: tuple[float, float, float, float]
    confidence: float
    class_name: ClassName
    mask: Any | None = field(default=None, compare=False, repr=False)


class Detector(abc.ABC):
    """Frame in, candidates out. No state that survives a frame."""

    model_version_name: str = "unspecified"
    #: Whether this detector is the V1 fallback that was activated because the V2 primary
    #: (SAC-101) failed to build. A real class attribute — not a value monkey-patched on
    #: after construction — so `report_loaded_model` can read it off *any* detector (a bare
    #: `ScriptedDetector` in the offline path included) without an AttributeError, and so the
    #: default is the honest one: a detector nobody marked as a fallback is not a fallback.
    #: `build_counting_detector` overrides it to True only when V2 was tried and fell back.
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


def mask_iou(a: np.ndarray, b: np.ndarray) -> float:
    """IoU of two boolean segmentation masks of the same shape. 0.0 if either is empty."""
    ba = a.astype(bool)
    bb = b.astype(bool)
    union = int(np.logical_or(ba, bb).sum())
    if union == 0:
        return 0.0
    inter = int(np.logical_and(ba, bb).sum())
    return inter / union


def dedup_same_object(detections: list[Detection], iou_threshold: float) -> list[Detection]:
    """Collapse several boxes that are the SAME physical object into one (FS-201).

    The V2 detector is prompted with several aliases per object ("sack", "grain sack",
    "rice sack"), so one physical sack can be reported up to three times — same box, same
    normalized class, different alias. Left alone that is a threefold overcount of a real
    load, which is the exact failure this system refuses.

    The rule is per class and greedy from the most confident box down: a lower-confidence
    box that overlaps an already-kept box of the SAME class by more than ``iou_threshold``
    is that same object seen again and is dropped; anything below the threshold is a
    different object and is kept.

    Overlap is the box IoU — UNLESS both boxes carry a segmentation mask of the same shape,
    in which case the MASK IoU decides instead. The mask is the more precise signal and it
    is exactly what tells two touching sacks apart: their axis-aligned boxes can overlap
    heavily while their actual pixels barely do, so box IoU alone would merge two real sacks
    into an undercount. The alias case is unaffected — three aliases on ONE sack produce
    near-identical masks and still collapse.

    The threshold is the caller's (it lives in config, `model.v2.dedup_iou`), because it is
    the single number that decides "one object seen twice" versus "two objects touching":
    three aliases on one sack overlap almost completely, while two genuinely adjacent sacks
    overlap only a little, and the shipped value sits between the two so a real neighbouring
    sack survives.
    """
    from app.vision.geometry import iou as box_iou

    kept: list[Detection] = []
    for candidate in sorted(detections, key=lambda d: -d.confidence):
        duplicate = False
        for other in kept:
            if other.class_name != candidate.class_name:
                continue
            if (
                candidate.mask is not None
                and other.mask is not None
                and candidate.mask.shape == other.mask.shape
            ):
                # The mask is decisive when present: two boxes are the same physical object
                # only when their pixels overlap, not merely their bounding rectangles.
                overlap = mask_iou(candidate.mask, other.mask)
            else:
                overlap = box_iou(candidate.bbox, other.bbox)
            if overlap > iou_threshold:
                duplicate = True
                break
        if not duplicate:
            kept.append(candidate)
    return kept


def ensure_text_encoder_local(text_encoder_path: str | Path) -> Path:
    """Put the MobileCLIP text encoder where ultralytics finds it WITHOUT a download.

    `YOLOE.get_text_pe` builds the text embeddings through
    `attempt_download_asset("mobileclip2_b.ts")`, which — before reaching for the network —
    checks the process CWD and then `SETTINGS['weights_dir']`. In this deployment the
    download is blocked by the proxy, so the file has to already be at one of those two
    places or `set_classes` fails. The weight ships in `models/`, so this links it into both
    lookup locations. Idempotent: an existing correct entry is left untouched, and a link
    that cannot be made (e.g. a read-only mount) is copied instead, and a copy that also
    fails is logged rather than raised — the next lookup location may still succeed.
    """
    import shutil

    from ultralytics.utils import SETTINGS

    src = Path(text_encoder_path)
    if not src.is_file():
        raise FileNotFoundError(f"YOLOE text encoder not found: {src}")
    src = src.resolve()

    weights_dir = Path(SETTINGS["weights_dir"])
    if not weights_dir.is_absolute():
        weights_dir = Path.cwd() / weights_dir
    for target in (Path.cwd() / src.name, weights_dir / src.name):
        try:
            if target.exists() and target.resolve() == src:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                try:
                    target.symlink_to(src)
                except OSError:
                    shutil.copy2(src, target)
        except OSError as exc:  # a read-only location must not sink the whole load
            log.warning("yoloe_text_encoder_link_failed", target=str(target), error=str(exc))
    return src


class YoloEDetector(Detector):
    """Ultralytics YOLOE open-vocabulary segmenter — the V2 PRIMARY detector (FS-201).

    One model finds both sacks and vehicles from natural-language prompts, replacing the
    trained-ONNX + COCO-context pair on the default path. Ultralytics is imported lazily in
    `__init__`, exactly as onnxruntime is in the ONNX detectors, so importing this module
    costs nothing until a worker actually builds a V2 detector.

    The prompts carry several aliases per object; `detect` normalizes each hit to `sack` or
    `vehicle` through `PROMPT_TO_CLASS`, then `dedup_same_object` collapses the aliases that
    landed on one physical object. Boxes come back in PIXEL space, and the segmentation mask
    rides along on each `Detection` for the dedup's mask-IoU tie-break.
    """

    def __init__(
        self,
        weights: str | Path,
        *,
        text_encoder: str | Path,
        prompts: list[str] | tuple[str, ...] = YOLOE_DEFAULT_PROMPTS,
        dedup_iou: float = 0.6,
        imgsz: int = 640,
        model_version_name: str = "yoloe-26m-seg-v2",  # SAC-113: lighter 26m is the primary
    ) -> None:
        from ultralytics import YOLOE  # lazy, like onnxruntime in the ONNX detectors

        self.model_version_name = model_version_name
        self.imgsz = imgsz
        self.dedup_iou = dedup_iou
        self._prompts = list(prompts)
        # Map each prompt index to its normalized class up front, so a prompt the app cannot
        # place fails HERE (loud, at build time, where the V1 fallback catches it) rather than
        # silently producing detections that never reach a counter.
        try:
            self._class_of: list[ClassName] = [PROMPT_TO_CLASS[p] for p in self._prompts]
        except KeyError as exc:
            raise ValueError(
                f"YOLOE prompt {exc.args[0]!r} has no entry in PROMPT_TO_CLASS; every prompt "
                "must normalize to a known class or its detections could never be counted"
            ) from exc

        # Make MobileCLIP resolvable locally BEFORE set_classes reaches for it.
        ensure_text_encoder_local(text_encoder)
        self._model = YOLOE(str(weights))
        self._model.set_classes(self._prompts, self._model.get_text_pe(self._prompts))

    def detect(self, image: np.ndarray) -> list[Detection]:
        results = self._model.predict(image, imgsz=self.imgsz, verbose=False)
        result = results[0]
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return []
        xyxy = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        class_idx = boxes.cls.cpu().numpy().astype(int)
        masks = result.masks.data.cpu().numpy() if result.masks is not None else None

        out: list[Detection] = []
        for i in range(len(boxes)):
            idx = int(class_idx[i])
            if not (0 <= idx < len(self._class_of)):
                continue  # an index outside the prompt set has no class to name
            x1, y1, x2, y2 = (float(v) for v in xyxy[i])
            if x2 <= x1 or y2 <= y1:
                continue
            mask = masks[i] if masks is not None and i < len(masks) else None
            out.append(
                Detection(
                    bbox=(x1, y1, x2, y2),
                    confidence=float(confs[i]),
                    class_name=self._class_of[idx],
                    mask=mask,
                )
            )
        return dedup_same_object(out, self.dedup_iou)
