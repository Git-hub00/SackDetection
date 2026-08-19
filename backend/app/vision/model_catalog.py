"""Which detectors are installed, and what is known about each — SAC-61 · FS-1401.

`resolve_model_path` answers "which weights for this install". `model_meta` answers "how
do I decode them". This answers the question an operator has: **what are my options, and
which of them has ever been measured?**

## Why this exists

The detector running by default (`models/sack-detector-cuval-v1.onnx`) has **no measured
precision and no measured recall** — its own `.eval.json` says so in those words. The
detector fine-tuned on this site's own camera does have them, 0.6851 / 0.6760, and it was
not the one running. Both facts were true for four days and neither was visible anywhere
in the product: the Settings screen showed one line, "Active model", and no way to change
it or to see what the alternative had scored.

That is this project's defining failure shape aimed at the model itself — the system was
producing counts from an unmeasured detector while a measured one sat unused beside it,
and nothing surfaced the fact. So the numbers travel with the choice. Every entry in this
catalogue carries its measured precision and recall or an explicit "never measured",
because an operator picking between two detectors on name alone is picking at random.

## Two rules

**A file this build cannot place is listed and refused, never silently dropped.** A
malformed sidecar, an unknown layout, a `role` this build does not know — each of those
puts a `problem` on the entry. Omitting it would leave an operator who has just installed
a model staring at a list that does not contain it, with nothing anywhere saying why.

**The context model is never offered as a counting detector.** COCO class 0 is `person`.
A camera pointed at a COCO export would count workers as sacks, at plausible confidence,
with "sack" drawn on every box — wrong, and invisible on any screen that shows only the
total. Two independent guards keep it out: the `role` in its sidecar, and the path
configured as `model.context`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from app.vision.model_meta import ROLE_COUNTING, BadModelMeta, ModelMeta, load_meta
from app.vision.model_resolve import REPO_ROOT, SHIPPED_MODELS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.core.settings import Settings

log = structlog.get_logger("model-catalog")

#: NFR-204. Both figures must clear this for a model to be production-valid.
ACCURACY_FLOOR = 0.97


@dataclass(frozen=True)
class DetectorChoice:
    """One installed detector, with its evidence attached.

    `path` is repo-relative and is the exact string that goes in `cameras.detect_model`
    and in `config.yaml`'s `model.active` — one spelling for all three, so a value can be
    moved between them without translation.
    """

    path: str
    name: str
    is_default: bool
    layout: str
    input_size: int
    classes: list[str]
    #: From `<weights>.eval.json`. None means nobody measured it, which is not the same
    #: as zero and must never be rendered as a number.
    precision: float | None
    recall: float | None
    map50: float | None
    #: `"none"`, `"assisted"`, `"synthetic"`, `"human"` — where the labels behind those
    #: figures came from. A precision measured against the model's own guesses is worth
    #: less than one measured against a person's count, and the difference is not
    #: visible in the number.
    label_provenance: str | None
    #: The sidecar's own sentence about what was NOT measured. Carried verbatim rather
    #: than summarised, because it is the honest half of the report.
    caveat: str | None
    #: Set when this build cannot use the file. Selectable is exactly `problem is None`.
    problem: str | None = None

    @property
    def measured(self) -> bool:
        return self.precision is not None and self.recall is not None

    @property
    def meets_floor(self) -> bool:
        """NFR-204, decided here so one rule decides it everywhere.

        Unmeasured is False, not unknown. A model nobody measured has not cleared a
        floor, and reporting anything else would let the bring-up banner come down for
        a model whose accuracy is still nobody's idea.
        """
        return (
            self.precision is not None
            and self.recall is not None
            and self.precision >= ACCURACY_FLOOR
            and self.recall >= ACCURACY_FLOOR
        )

    @property
    def selectable(self) -> bool:
        return self.problem is None


def _eval_sidecar(weights: Path) -> dict[str, Any]:
    """`<weights>.eval.json`, or an empty dict. Never raises.

    A model with no evaluation is the normal case for a third-party checkpoint, and an
    unreadable one must not remove the file from the list — it removes the *numbers*,
    which is what "never measured" already means.
    """
    path = weights.with_suffix(".eval.json")
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("detector_eval_unreadable", path=str(path), error=str(exc))
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _number(raw: dict[str, Any], *keys: str) -> float | None:
    """The first of `keys` present and numeric.

    Several keys because the two sidecars in this repository were written by different
    tools: `training/evaluate.py` writes `mAP50`, and a hand-written report may say
    `map50`. Accepting both beats normalising a file somebody else's script produces.
    """
    for key in keys:
        value = raw.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
    return None


def _caveat(raw: dict[str, Any]) -> str | None:
    for key in ("not_measured", "source", "note"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _relative(weights: Path) -> str:
    try:
        return str(weights.relative_to(REPO_ROOT))
    except ValueError:
        # A models directory outside the repo — the absolute path is then the honest
        # spelling, and it is what `resolve_model_path` accepts anyway.
        return str(weights)


def _describe(
    weights: Path, default_path: str, meta: ModelMeta | None, problem: str | None
) -> DetectorChoice:
    """One entry. `meta is None` iff `problem` is set — the file could not be placed."""
    report = _eval_sidecar(weights)
    relative = _relative(weights)
    return DetectorChoice(
        path=relative,
        name=weights.stem,
        is_default=relative == default_path,
        # Listed with the reason rather than dropped when the sidecar is bad. See the
        # module docstring: a file that vanishes teaches an operator nothing about
        # their typo.
        layout=meta.layout if meta else "unknown",
        input_size=meta.input_size if meta else 0,
        classes=[meta.classes[key] for key in sorted(meta.classes)] if meta else [],
        precision=_number(report, "precision"),
        recall=_number(report, "recall"),
        map50=_number(report, "mAP50", "map50"),
        label_provenance=(
            str(report["label_provenance"]) if report.get("label_provenance") else None
        ),
        caveat=_caveat(report),
        problem=problem,
    )


def available_detectors(settings: Settings) -> list[DetectorChoice]:
    """Every counting detector installed under `models/`, default first, then by name.

    Default first because it is the answer to "what am I running now", which is the
    question asked before "what else is there".
    """
    default_path = (settings.model.active or "").strip()
    context_path = (getattr(settings.model, "context", "") or "").strip()
    if not SHIPPED_MODELS.is_dir():
        return []

    out: list[DetectorChoice] = []
    for weights in sorted(SHIPPED_MODELS.glob("*.onnx")):
        if context_path and _relative(weights) == context_path:
            # Guard one of two: this install's own context model, whatever its sidecar
            # says. Belt and braces is deliberate here — the cost of a wrong entry in
            # this list is a camera counting people as sacks.
            continue
        meta: ModelMeta | None
        problem: str | None
        try:
            meta = load_meta(weights)
        except BadModelMeta as exc:
            meta, problem = None, str(exc)
        else:
            if meta.role != ROLE_COUNTING:
                continue  # Guard two: the file says it is not for counting.
            problem = None
        out.append(_describe(weights, default_path, meta, problem))
    out.sort(key=lambda c: (not c.is_default, c.name))
    return out


def resolve_choice(settings: Settings, path: str) -> DetectorChoice:
    """The catalogue entry for `path`, or raise `UnknownDetector`.

    This is what the API validates a `detect_model` against, and validating against the
    *catalogue* rather than against the filesystem is the point. `Path.is_file()` would
    accept `models/coco-context-yolov8m.onnx` — a real file, a real ONNX, and a camera
    that would count every worker on the bed as a sack. A typo caught here is a 422 the
    operator can read; the same typo accepted here is a worker that crash-loops hours
    later behind a red dot that says only OFFLINE.
    """
    wanted = (path or "").strip()
    catalogue = available_detectors(settings)
    for choice in catalogue:
        if choice.path == wanted:
            if choice.problem is not None:
                raise UnknownDetector(f"{wanted} is installed but cannot be used: {choice.problem}")
            return choice
    offered = ", ".join(c.path for c in catalogue if c.selectable) or "none installed"
    raise UnknownDetector(f"{wanted!r} is not an installed counting detector. Available: {offered}")


class UnknownDetector(ValueError):
    """A detector path that is not in the catalogue, or is in it and unusable."""
