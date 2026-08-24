"""How to *read* a model file, recorded beside it rather than inferred from it.

`resolve_model_path` answers "which weights". This answers "and how do I run them",
which used to be assumed: input size 512, no objectness column, classes
`{0: sack, 1: vehicle}` — true of every model the synthetic pipeline produced, and
true of nothing else.

That assumption became wrong the moment a second family of model shipped. A YOLOv5
export has an objectness column between the box and the class scores, so on a
single-class model its output is `(N, 6)` where a YOLO11 two-class output is `(N, 6)`
too. **No shape distinguishes them.** Reading one as the other does not raise: column
4 (objectness) is taken for a class score and the detector returns confident,
plausible, wrong boxes — the failure this project exists to refuse, arriving through
a silent default.

So the facts travel with the file, in `<weights>.meta.json`:

    {"layout": "yolov5", "input_size": 640, "classes": {"0": "sack"}, "max_aspect": 1.6}

A model with no sidecar keeps the historical defaults, because that is what every
model produced before this file existed actually is.

`role` (SAC-61) says whether a file is a **counting** detector or the **context** model
run beside it. It exists because `models/` holds both and nothing in the filename or the
tensor shapes separates them: a COCO export offered as a camera's sack detector would
count *people* as sacks, confidently, with a plausible number on the dashboard and
"sack" written on every box. The default is `counting`, because that is what every model
predating this field is; the two COCO context files carry an explicit sidecar saying
otherwise.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger("model-meta")

#: What the synthetic pipeline has always produced. A model with no sidecar is one of
#: those, so these defaults are a statement of fact rather than a hopeful guess.
DEFAULT_LAYOUT = "yolo11"
DEFAULT_INPUT_SIZE = 512
DEFAULT_CLASSES: dict[int, str] = {0: "sack", 1: "vehicle"}
#: Layouts this codebase can decode. An unknown one is refused rather than coerced.
KNOWN_LAYOUTS = frozenset({"yolo11", "yolov5"})
#: What a file is for. `counting` feeds the trackers; `context` is drawn and nothing more.
ROLE_COUNTING = "counting"
ROLE_CONTEXT = "context"
KNOWN_ROLES = frozenset({ROLE_COUNTING, ROLE_CONTEXT})
#: Absence means counting — see the note in the module docstring.
DEFAULT_ROLE = ROLE_COUNTING


@dataclass(frozen=True)
class ModelMeta:
    layout: str = DEFAULT_LAYOUT
    input_size: int = DEFAULT_INPUT_SIZE
    classes: dict[int, str] = field(default_factory=lambda: dict(DEFAULT_CLASSES))
    #: Drop boxes taller than this multiple of their width; 0 disables. Only useful
    #: for a sack-only model, which has no class for the upright worker it will
    #: otherwise fire on.
    max_aspect: float = 0.0
    min_confidence: float | None = None
    #: `counting` or `context`. Only ever read when *offering* a file as a camera's
    #: detector (SAC-61); it does not change how a chosen file is decoded.
    role: str = DEFAULT_ROLE

    @property
    def has_objectness(self) -> bool:
        return self.layout == "yolov5"


class BadModelMeta(RuntimeError):
    """The sidecar exists and is wrong. Louder than a missing one, deliberately."""


def load_meta(weights: Path) -> ModelMeta:
    """Read `<weights>.meta.json`, or return the historical defaults.

    A **missing** sidecar is normal and silent. A **malformed** one raises: somebody
    wrote it intending something, and running the defaults instead would ignore their
    intent while looking like it worked.
    """
    path = weights.with_suffix(".meta.json")
    if not path.is_file():
        return ModelMeta()
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BadModelMeta(f"{path} could not be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise BadModelMeta(f"{path} must contain a JSON object")

    layout = str(raw.get("layout", DEFAULT_LAYOUT))
    if layout not in KNOWN_LAYOUTS:
        raise BadModelMeta(
            f"{path} names layout {layout!r}, which this build cannot decode. "
            f"Known layouts: {sorted(KNOWN_LAYOUTS)}"
        )
    role = str(raw.get("role", DEFAULT_ROLE))
    if role not in KNOWN_ROLES:
        raise BadModelMeta(
            f"{path} names role {role!r}. Known roles: {sorted(KNOWN_ROLES)}. "
            "A file whose purpose this build cannot place is refused rather than "
            "guessed at, because guessing 'counting' would offer a COCO export as a "
            "sack detector."
        )
    classes = raw.get("classes")
    if classes is None:
        mapped = dict(DEFAULT_CLASSES)
    else:
        if not isinstance(classes, dict) or not classes:
            raise BadModelMeta(f"{path}: 'classes' must be a non-empty object")
        try:
            mapped = {int(k): str(v) for k, v in classes.items()}
        except (TypeError, ValueError) as exc:
            raise BadModelMeta(f"{path}: 'classes' keys must be integers") from exc

    meta = ModelMeta(
        layout=layout,
        input_size=int(raw.get("input_size", DEFAULT_INPUT_SIZE)),
        classes=mapped,
        max_aspect=float(raw.get("max_aspect", 0.0)),
        min_confidence=(
            float(raw["min_confidence"]) if raw.get("min_confidence") is not None else None
        ),
        role=role,
    )
    if meta.input_size <= 0:
        raise BadModelMeta(f"{path}: 'input_size' must be positive")
    log.info(
        "model_meta_loaded",
        weights=weights.name,
        layout=meta.layout,
        input_size=meta.input_size,
        classes=meta.classes,
        role=meta.role,
    )
    return meta


def build_detector(weights: Path, *, min_confidence: float | None = None) -> Any:
    """The one place a detector is constructed from a resolved path.

    Both workers call this, so live and upload cannot end up decoding the same file
    two different ways — which would make an upload disagree with the live count for
    a reason no screen could show.
    """
    from app.vision.detect import YoloOnnxDetector

    meta = load_meta(weights)
    confidence = min_confidence if min_confidence is not None else meta.min_confidence
    kwargs: dict[str, Any] = {
        "model_version_name": weights.stem,
        "input_size": meta.input_size,
        "class_map": dict(meta.classes),
        "has_objectness": meta.has_objectness,
        "max_aspect": meta.max_aspect,
    }
    if confidence is not None:
        kwargs["min_confidence"] = confidence
    return YoloOnnxDetector(str(weights), **kwargs)


def build_counting_detector(settings, factory=None, *, model=None):  # noqa: ANN001, ANN201
    """The detector both workers run: the mill model, plus the context model if set.

    One function because the live worker and the upload worker each had their own
    `_detector` doing the same three steps — and the whole point of the sidecar is that
    a file decodes identically wherever it is opened. A second place to wrap the
    detector is a second place for them to drift, and the symptom of that drift is an
    upload and its own live camera disagreeing about the same footage.

    The context model is additive and cannot affect counting: the trackers consume only
    `sack` and `vehicle`, so `human`, `animal` and `road_vehicle` are drawn and nothing
    more (SAC-40). A failure to load it is logged and ignored — losing the extra boxes
    is a cosmetic regression, while refusing to start the worker would stop the count.

    `model` (SAC-61) overrides the sack detector for ONE camera. Passing None means "use
    `model.active`", which is what every camera without its own model does. The override
    exists because a detector fine-tuned on one camera is sharper there and close to blind
    elsewhere — so the global default has to stay the general model, and the camera that
    has its own has to be able to say so.

    **The override reaches the upload path too, whenever an upload names a camera.** FS-804
    promises an uploaded file is analysed by the identical pipeline, and an upload analysed
    with a different detector from the camera it came from would disagree with the live
    count about the same footage — which is the one thing the upload feature exists to
    settle.
    """
    from app.vision.detect import CompositeDetector, YoloEDetector, build_context_detector
    from app.vision.model_resolve import resolve_model_path

    # An empty string is treated as "not set" alongside None: a column edited to blank
    # in a form must not resolve to a path of "".
    override = (model or "").strip()

    # ── V2 primary (FS-201) ────────────────────────────────────────────────────────────
    #
    # YOLOE is tried FIRST, and only on the default path: a per-camera `model` override is an
    # explicit request for a specific V1 counting model (SAC-61) and is honoured as before,
    # not silently replaced by V2. The decision is made ONCE here, per process — there is no
    # frame-by-frame flapping between V2 and V1. On ANY failure to build V2 (missing weights,
    # unreadable checkpoint, an ultralytics/torch import error, a set_classes/MobileCLIP
    # failure) it is logged loudly and V1 takes over below. When V2 loads, it alone provides
    # sack+vehicle: the COCO context model is NOT run beside it — that model exists for the
    # human/animal context V2 is not being asked to add.
    v2cfg = getattr(settings.model, "v2", None)
    if v2cfg is not None and not override:
        try:
            detector = YoloEDetector(
                _repo_path(v2cfg.weights),
                text_encoder=_repo_path(v2cfg.text_encoder),
                prompts=list(v2cfg.prompts),
                dedup_iou=v2cfg.dedup_iou,
                imgsz=v2cfg.imgsz,
            )
            detector.fallback_active = False
            log.info("counting_model_v2_active", model=detector.model_version_name)
            return detector
        except Exception as exc:  # noqa: BLE001 - a V2 failure must not stop the count
            log.error(
                "yoloe_v2_init_failed",
                error=str(exc),
                message=(
                    f"YOLOE V2 initialization failed. Reason: {exc}. "
                    "Activating V1 sack-detector-cuval-v1 fallback."
                ),
            )

    # ── V1 (the automatic fallback, and the per-camera override path) ───────────────────
    chosen = override or settings.model.active
    primary = build_detector(resolve_model_path(chosen, factory))
    if chosen != settings.model.active:
        log.info("counting_model_overridden", model=chosen, default=settings.model.active)
    context = None
    configured = getattr(settings.model, "context", "") or ""
    if configured:
        try:
            context = build_context_detector(
                str(resolve_model_path(configured, None)),
                min_confidence=settings.model.context_confidence,
            )
        except Exception as exc:  # noqa: BLE001 - context is decoration, counting is not
            log.warning("context_model_unavailable", path=configured, error=str(exc))
    built = CompositeDetector(primary, context)
    # True only when V2 was configured, attempted, and failed — so a worker can report that
    # it is running the fallback. A deliberate per-camera V1 override is not a "fallback".
    built.fallback_active = bool(v2cfg is not None and not override)
    return built


def _repo_path(configured: str) -> str:
    """Resolve a V2 asset path against the repo root when it is relative.

    The V2 weights and text encoder are written in config as `models/...`, which is relative
    to the repository, not to whatever directory a worker happens to run from.
    """
    from app.vision.model_resolve import REPO_ROOT

    path = Path(configured)
    return str(path if path.is_absolute() else REPO_ROOT / path)
