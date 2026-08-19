"""SAC-61 · FS-1401 — the detector catalogue: what is offered, and what is refused.

## The finding this exists to fix

Two sack detectors ship in this repository. The one that **runs** has no measured
precision and no measured recall — its own `.eval.json` says *"No precision, no recall, no
ground truth"*. The one fine-tuned on this site's own camera **has** them: precision
0.6851, recall 0.6760, mAP50 0.6659, on a held-out split of that camera's own frames.

Measured by `tools/compare_detectors.py` on 50 frames of the site's clip, one every three
seconds, confidence >= 0.35:

    cuval-v1 (the ACTIVE one)   112 boxes, 92 of them (82.1%) on the static background
                                stack, 83 (75.5%) reappearing in the same place three
                                seconds later, ~296 ms/frame
    north-out-v1 (site-tuned)   20 boxes, 0 on the stack, 0% reappearing, ~54 ms/frame

Neither of those two facts was visible anywhere in the product. That is this project's
defining failure shape — *a wrong or incomplete result, and nothing surfaces that fact* —
aimed at the model itself.

## What the tests below hold to

The valuable assertions here are the **refusals**, and one refusal above all: a COCO
export must never be offerable as a sack detector. It is a real file and a real ONNX, so a
`Path.is_file()` check accepts it — and its class 0 is `person`, so the camera would count
every worker on the bed as a sack, confidently, with "sack" drawn on each box and a
plausible number on the dashboard. Nothing downstream can catch that.

A test that only checked "the list is non-empty" or "a valid path is accepted" would pass
with that hole wide open, which is why most of what follows is about what is kept out.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.vision.model_catalog import (
    ACCURACY_FLOOR,
    UnknownDetector,
    available_detectors,
    resolve_choice,
)
from app.vision.model_meta import BadModelMeta, load_meta


def _settings(active: str = "", context: str = "") -> Any:
    return SimpleNamespace(model=SimpleNamespace(active=active, context=context))


@pytest.fixture()
def models_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A models/ directory of our own, so these tests do not depend on what ships.

    Patched in both modules that hold the constant: `model_catalog` imported it by value,
    so patching only `model_resolve` would leave the catalogue reading the real directory
    and quietly turn every assertion below into an assertion about the repository.
    """
    root = tmp_path / "models"
    root.mkdir()
    monkeypatch.setattr("app.vision.model_catalog.SHIPPED_MODELS", root)
    monkeypatch.setattr("app.vision.model_catalog.REPO_ROOT", tmp_path)
    return root


def _install(
    root: Path,
    name: str,
    *,
    meta: dict[str, Any] | None = None,
    evaluation: dict[str, Any] | None = None,
) -> Path:
    weights = root / f"{name}.onnx"
    weights.write_bytes(b"onnx")
    if meta is not None:
        weights.with_suffix(".meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if evaluation is not None:
        weights.with_suffix(".eval.json").write_text(json.dumps(evaluation), encoding="utf-8")
    return weights


# ── What must not be offered ───────────────────────────────────────────────


class TestTheContextModelIsNeverOfferedForCounting:
    def test_a_file_declaring_itself_context_is_excluded(self, models_dir: Path) -> None:
        """The single most important assertion in this file.

        COCO class 0 is `person`. A camera set to a COCO export would count workers as
        sacks — a wrong number, at plausible confidence, with the right word on every box.
        No later stage can detect it, so it has to be impossible to select.
        """
        _install(models_dir, "sack-real", meta={"classes": {"0": "sack"}})
        _install(models_dir, "coco-context", meta={"role": "context", "classes": {"0": "person"}})

        offered = [c.name for c in available_detectors(_settings())]
        assert offered == ["sack-real"]

    def test_the_configured_context_model_is_excluded_even_with_no_sidecar(
        self, models_dir: Path
    ) -> None:
        """The second of two independent guards, and it is not redundant.

        A context model whose sidecar has been deleted, or that predates the `role` field,
        would otherwise fall through to the "no sidecar means counting" default — which is
        the right default for every model that predates the field, and exactly wrong for
        this one.
        """
        _install(models_dir, "sack-real", meta={"classes": {"0": "sack"}})
        _install(models_dir, "coco-bare")  # no sidecar at all

        settings = _settings(context="models/coco-bare.onnx")
        assert [c.name for c in available_detectors(settings)] == ["sack-real"]

    def test_selecting_the_context_model_by_path_is_refused(self, models_dir: Path) -> None:
        """Not merely absent from the list — refused when named directly.

        A list the UI filters is a list an API caller can go around. The refusal has to be
        in the resolver, or the guard is a display preference.
        """
        _install(models_dir, "coco-context", meta={"role": "context", "classes": {"0": "person"}})
        with pytest.raises(UnknownDetector):
            resolve_choice(_settings(), "models/coco-context.onnx")


class TestATypoIsRefusedRatherThanStored:
    def test_a_path_that_is_not_installed_is_refused(self, models_dir: Path) -> None:
        _install(models_dir, "sack-real", meta={"classes": {"0": "sack"}})
        with pytest.raises(UnknownDetector):
            resolve_choice(_settings(), "models/sack-reel.onnx")

    def test_the_refusal_names_what_is_available(self, models_dir: Path) -> None:
        """Because the operator's next action is to pick a real one, and a bare
        "invalid" leaves them guessing at filenames on a machine they cannot see."""
        _install(models_dir, "sack-real", meta={"classes": {"0": "sack"}})
        with pytest.raises(UnknownDetector, match="models/sack-real.onnx"):
            resolve_choice(_settings(), "nonsense")

    def test_an_existing_file_outside_the_models_directory_is_refused(
        self, models_dir: Path, tmp_path: Path
    ) -> None:
        """`resolve_model_path` would happily load this; the catalogue will not offer it.

        The difference is deliberate. `model.active` is an operator editing a config file
        on the box, which is a decision. `detect_model` arrives in an HTTP request, and a
        request that can name any readable path on the filesystem is a request that can
        point a camera at anything at all.
        """
        stray = tmp_path / "elsewhere.onnx"
        stray.write_bytes(b"onnx")
        _install(models_dir, "sack-real", meta={"classes": {"0": "sack"}})
        with pytest.raises(UnknownDetector):
            resolve_choice(_settings(), str(stray))


# ── What is offered, and what is said about it ─────────────────────────────


class TestTheEvidenceTravelsWithTheChoice:
    def test_measured_figures_are_carried_from_the_evaluation(self, models_dir: Path) -> None:
        _install(
            models_dir,
            "site-tuned",
            meta={"classes": {"0": "sack"}},
            evaluation={
                "precision": 0.6851,
                "recall": 0.676,
                "mAP50": 0.6659,
                "label_provenance": "assisted",
            },
        )
        (choice,) = available_detectors(_settings())
        assert choice.precision == 0.6851
        assert choice.recall == 0.676
        assert choice.map50 == 0.6659
        assert choice.label_provenance == "assisted"
        assert choice.measured is True

    def test_an_unmeasured_model_reports_none_and_not_zero(self, models_dir: Path) -> None:
        """The distinction the whole feature turns on.

        `0.0` is a measurement that failed. `None` is a measurement nobody made. They are
        opposite claims and the first is the more confident of the two, so a catalogue that
        defaulted to 0.0 would be asserting something false about every third-party
        checkpoint.
        """
        _install(
            models_dir,
            "unmeasured",
            meta={"classes": {"0": "sack"}},
            evaluation={"verdict": "BRING_UP", "label_provenance": "none"},
        )
        (choice,) = available_detectors(_settings())
        assert choice.precision is None
        assert choice.recall is None
        assert choice.measured is False

    def test_an_unmeasured_model_does_not_meet_the_floor(self, models_dir: Path) -> None:
        """Unmeasured is False, not unknown. If it were unknown-and-permissive the
        bring-up banner could come down for a model whose accuracy is still nobody's
        idea."""
        _install(models_dir, "unmeasured", meta={"classes": {"0": "sack"}})
        (choice,) = available_detectors(_settings())
        assert choice.meets_floor is False

    def test_one_figure_short_of_the_floor_fails_the_floor(self, models_dir: Path) -> None:
        """NFR-204 needs BOTH. A model with perfect recall and poor precision counts
        sacks that are not there, which is the overcount half of the same problem."""
        _install(
            models_dir,
            "lopsided",
            meta={"classes": {"0": "sack"}},
            evaluation={"precision": 0.80, "recall": 0.99},
        )
        (choice,) = available_detectors(_settings())
        assert choice.measured is True
        assert choice.meets_floor is False

    def test_a_model_clearing_both_meets_the_floor(self, models_dir: Path) -> None:
        _install(
            models_dir,
            "good",
            meta={"classes": {"0": "sack"}},
            evaluation={"precision": ACCURACY_FLOOR, "recall": 0.985},
        )
        (choice,) = available_detectors(_settings())
        assert choice.meets_floor is True

    def test_the_evaluations_own_caveat_is_carried_verbatim(self, models_dir: Path) -> None:
        """Not summarised. "No precision, no recall, no ground truth" is the honest half
        of that report, and a percentage cannot express it."""
        words = "No precision, no recall, no ground truth."
        _install(
            models_dir,
            "unmeasured",
            meta={"classes": {"0": "sack"}},
            evaluation={"not_measured": words},
        )
        (choice,) = available_detectors(_settings())
        assert choice.caveat == words

    def test_a_missing_evaluation_is_not_an_error(self, models_dir: Path) -> None:
        _install(models_dir, "bare", meta={"classes": {"0": "sack"}})
        (choice,) = available_detectors(_settings())
        assert choice.measured is False
        assert choice.problem is None

    def test_an_unreadable_evaluation_removes_the_numbers_not_the_model(
        self, models_dir: Path
    ) -> None:
        """A corrupt report means "never measured", which is what no report already
        means. Dropping the model would make a bad JSON file look like a failed
        install."""
        weights = _install(models_dir, "bad-eval", meta={"classes": {"0": "sack"}})
        weights.with_suffix(".eval.json").write_text("{not json", encoding="utf-8")
        (choice,) = available_detectors(_settings())
        assert choice.measured is False
        assert choice.problem is None


class TestAnUnusableFileIsListedWithItsReason:
    def test_a_bad_sidecar_is_offered_and_marked_unusable(self, models_dir: Path) -> None:
        """Listed rather than dropped, and that is the whole judgement here.

        An operator who has just written a sidecar and typed the layout wrong would
        otherwise open the screen to a list that simply does not contain their model, with
        nothing anywhere saying why — the install looks broken and the typo is invisible.
        """
        _install(models_dir, "typo-layout", meta={"layout": "yolov9"})
        (choice,) = available_detectors(_settings())
        assert choice.selectable is False
        assert "yolov9" in (choice.problem or "")

    def test_an_unusable_file_cannot_be_chosen(self, models_dir: Path) -> None:
        _install(models_dir, "typo-layout", meta={"layout": "yolov9"})
        with pytest.raises(UnknownDetector, match="cannot be used"):
            resolve_choice(_settings(), "models/typo-layout.onnx")

    def test_a_malformed_sidecar_is_offered_and_marked_unusable(self, models_dir: Path) -> None:
        weights = _install(models_dir, "broken", meta={"classes": {"0": "sack"}})
        weights.with_suffix(".meta.json").write_text("{{{", encoding="utf-8")
        (choice,) = available_detectors(_settings())
        assert choice.selectable is False


class TestOrderingAndDefault:
    def test_the_default_is_flagged_and_comes_first(self, models_dir: Path) -> None:
        """First because "what am I running now" is asked before "what else is there"."""
        _install(models_dir, "zzz-general", meta={"classes": {"0": "sack"}})
        _install(models_dir, "aaa-site", meta={"classes": {"0": "sack"}})
        offered = available_detectors(_settings(active="models/zzz-general.onnx"))
        assert [c.name for c in offered] == ["zzz-general", "aaa-site"]
        assert offered[0].is_default is True
        assert offered[1].is_default is False

    def test_nothing_is_flagged_default_when_the_config_says_auto(self, models_dir: Path) -> None:
        """`auto` resolves at worker start from the registry or the newest file, so no
        entry here can honestly claim to be it. Marking one anyway would tell an operator
        their camera is running a model it may not be."""
        _install(models_dir, "a", meta={"classes": {"0": "sack"}})
        _install(models_dir, "b", meta={"classes": {"0": "sack"}})
        assert not any(c.is_default for c in available_detectors(_settings(active="auto")))

    def test_no_models_directory_is_an_empty_list_not_a_crash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("app.vision.model_catalog.SHIPPED_MODELS", tmp_path / "absent")
        assert available_detectors(_settings()) == []

    def test_the_path_is_the_value_the_config_and_the_api_both_use(self, models_dir: Path) -> None:
        """One spelling for `model.active`, `cameras.detect_model` and the API, so a
        value can be moved between the three without translation."""
        _install(models_dir, "sack-real", meta={"classes": {"0": "sack"}})
        (choice,) = available_detectors(_settings())
        assert choice.path == "models/sack-real.onnx"


# ── The files this repository actually ships ───────────────────────────────


class TestWhatShipsHere:
    """Against the real `models/` directory, not a fixture.

    Every assertion above could pass on a repository that shipped nothing usable, or that
    shipped the COCO model as its default. These are the ones that would not.
    """

    def test_the_shipped_context_models_declare_themselves_context(self) -> None:
        from app.vision.model_resolve import SHIPPED_MODELS

        for weights in sorted(SHIPPED_MODELS.glob("coco-context-*.onnx")):
            assert load_meta(weights).role == "context", weights.name

    def test_both_shipped_sack_detectors_are_offered_and_usable(self) -> None:
        from app.core.settings import load_settings

        offered = available_detectors(load_settings())
        names = [c.name for c in offered]
        assert "sack-detector-cuval-v1" in names
        assert "sack-detector-north-out-v1" in names
        assert all(c.selectable for c in offered)

    def test_no_coco_model_is_offered_by_this_repository(self) -> None:
        from app.core.settings import load_settings

        assert not any("coco" in c.name for c in available_detectors(load_settings()))

    def test_the_site_tuned_model_is_the_only_one_with_measured_accuracy(self) -> None:
        """The finding, as an assertion. If somebody measures the general model this test
        fails — and it should, because the sentence it protects ("only one of the two has
        ever been measured") would no longer be true and every document repeating it would
        need correcting."""
        from app.core.settings import load_settings

        measured = {c.name for c in available_detectors(load_settings()) if c.measured}
        assert measured == {"sack-detector-north-out-v1"}

    def test_neither_shipped_detector_clears_the_accuracy_floor(self) -> None:
        """NFR-204 is not met and the catalogue must not imply otherwise. The bring-up
        banner's whole justification is here."""
        from app.core.settings import load_settings

        assert not any(c.meets_floor for c in available_detectors(load_settings()))

    def test_the_shipped_sidecars_all_parse(self) -> None:
        """A sidecar this build refuses is a model an operator cannot select, and the
        symptom would be a dropdown entry greyed out on a fresh clone."""
        from app.vision.model_resolve import SHIPPED_MODELS

        for weights in sorted(SHIPPED_MODELS.glob("*.onnx")):
            try:
                load_meta(weights)
            except BadModelMeta as exc:  # pragma: no cover - a failure is the point
                pytest.fail(f"{weights.name}: {exc}")
