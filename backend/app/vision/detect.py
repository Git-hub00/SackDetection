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

ClassName = Literal["sack", "vehicle"]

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
