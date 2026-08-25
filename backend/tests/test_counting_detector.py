"""build_counting_detector — the one place both workers construct the counting model.

Since the V2 (YOLOE) primary was removed (SAC-115) there is a single counting model: the
trained V1 sack-detector ONNX named by `model.active`, with the SAC-61 per-camera override.
These pin the behaviour that used to be tangled up with the V2-primary/V1-fallback branch:

* the normal path builds `model.active` and names it `sack-detector-cuval-v1`;
* a per-camera override (SAC-61) builds the NAMED model instead, for one camera;
* neither is flagged as a fallback — with one counting model, `fallback_active` is always
  False, so `/api/health` reads `model_fallback_active: false`;
* a settings object that still carries a `model.v2` section behaves identically — nothing
  reads it any more, so the section is inert rather than a second code path;
* if the model cannot be resolved the worker REFUSES to start rather than come up with no
  detector — a counter that silently never counts is the failure this whole project refuses.

Constructing a `YoloOnnxDetector` does not need onnxruntime — the runtime import is lazy in
`_load`, reached only when `detect()` runs — so these build-path assertions run in CI with no
inference runtime installed, exactly as the counting-logic tests do.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.vision.detect import YoloOnnxDetector
from app.vision.model_meta import build_counting_detector
from app.vision.model_resolve import NoModelAvailable

CUVAL = "models/sack-detector-cuval-v1.onnx"
NORTH_OUT = "models/sack-detector-north-out-v1.onnx"


def _settings(*, active: str = CUVAL) -> Any:
    """A settings object shaped like the real one, V1-only (no `.v2` section)."""
    return SimpleNamespace(model=SimpleNamespace(active=active))


class TestBuildsTheSingleCountingModel:
    def test_the_normal_path_builds_v1_and_names_it(self) -> None:
        built = build_counting_detector(_settings())
        assert isinstance(built, YoloOnnxDetector)
        assert built.model_version_name == "sack-detector-cuval-v1"

    def test_the_built_detector_is_not_a_fallback(self) -> None:
        """With one counting model there is nothing to fall back FROM: the flag the worker
        publishes is False, so /api/health reads `model_fallback_active: false`."""
        built = build_counting_detector(_settings())
        assert built.fallback_active is False

    def test_a_per_camera_override_builds_the_named_model_not_the_default(self) -> None:
        """SAC-61: one camera can name its own detector; it is built instead of `model.active`,
        and because it is a deliberate choice it is not flagged as a fallback."""
        built = build_counting_detector(_settings(), model=NORTH_OUT)
        assert built.model_version_name == "sack-detector-north-out-v1"
        assert built.fallback_active is False

    def test_a_blank_override_is_treated_as_unset(self) -> None:
        """A camera's model column edited to blank must resolve to `model.active`, not to a
        path of "" — an empty string is 'not set', the same as None."""
        built = build_counting_detector(_settings(), model="   ")
        assert built.model_version_name == "sack-detector-cuval-v1"

    def test_a_stray_v2_section_is_inert(self) -> None:
        """Nothing reads `model.v2` any more (SAC-115). A config that still carries the section
        builds V1 exactly as one without it — the section is never consulted, not a code path."""
        legacy = SimpleNamespace(
            model=SimpleNamespace(active=CUVAL, v2=SimpleNamespace(enabled=True, weights="x.pt"))
        )
        built = build_counting_detector(legacy)
        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is False


class TestRefusesRatherThanStartBlind:
    def test_an_unresolvable_model_refuses_to_start(self, tmp_path: Path) -> None:
        """If `model.active` cannot be resolved the worker must raise, not come up with no
        detector at all — a camera that reports healthy and counts zero for ever is the worst
        outcome here, so it is refused loudly instead."""
        with pytest.raises(NoModelAvailable):
            build_counting_detector(_settings(active=str(tmp_path / "gone.onnx")))
