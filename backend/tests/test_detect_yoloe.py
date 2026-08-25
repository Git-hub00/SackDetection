"""FS-201 — the V2 (YOLOE) primary: alias→class normalization, same-object dedup, and the
V1 automatic fallback.

Three things could each be wrong in a way that produces a plausible-looking wrong count, so
each has its own class below:

1. **Alias collapse.** V2 is prompted with several aliases per object ("sack", "grain sack",
   "rice sack"), and one physical sack can be reported under all three. Left alone that is a
   threefold overcount of a real load. The test proves the three aliases become one AND that
   two genuinely adjacent sacks are NOT merged — the failure would be a silent undercount,
   which nobody can see.
2. **Normalization.** Nothing past the detector understands "lorry" or "rice sack"; every
   prompt must map to `sack`/`vehicle`, and a prompt that cannot is a class that would never
   be counted, so it must fail loudly at build time rather than silently.
3. **Fallback.** V2 is primary; V1 is the automatic startup fallback. A V2 build failure must
   activate V1 (with V1's own model_version_name), decided once, and the normal path must
   return V2 — neither direction can be assumed, so both are tested.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from app.vision.detect import (
    PROMPT_TO_CLASS,
    Detection,
    YoloEDetector,
    dedup_same_object,
    mask_iou,
)
from app.vision.model_meta import build_counting_detector
from app.vision.model_resolve import NoModelAvailable

CUVAL = "models/sack-detector-cuval-v1.onnx"


def _sack(bbox: tuple[float, float, float, float], conf: float, mask: Any | None = None) -> Detection:
    return Detection(bbox=bbox, confidence=conf, class_name="sack", mask=mask)


# ── 1. Same-object dedup: three aliases → one; two real sacks → two ──────────────────────


class TestDuplicateSackSuppression:
    def test_three_alias_boxes_on_one_sack_collapse_to_one(self) -> None:
        """The overcount failure, with the fail-before/pass-after in one assertion.

        Three boxes on ONE physical sack — what "sack", "grain sack" and "rice sack" produce
        together: near-identical boxes, all normalized to `sack`. Before dedup there are three
        (a 3x overcount of one load); after, exactly one, and it is the highest-confidence box.
        """
        aliases = [
            _sack((100.0, 100.0, 160.0, 175.0), 0.35),  # "sack"
            _sack((101.0, 99.0, 161.0, 176.0), 0.59),  # "rice sack" — most confident
            _sack((99.0, 101.0, 159.0, 174.0), 0.21),  # "grain sack"
        ]
        # Fail-before: the raw detections really are a threefold count of one object.
        assert len(aliases) == 3

        kept = dedup_same_object(aliases, iou_threshold=0.6)

        # Pass-after: one detection, and the one kept is the most confident of the three.
        assert len(kept) == 1
        assert kept[0].confidence == 0.59

    def test_two_genuinely_adjacent_sacks_stay_two(self) -> None:
        """The undercount failure the dedup must NOT cause.

        Two real sacks resting against each other: their boxes touch and overlap a little,
        but they are two objects and a count of one would be a sack that vanished. Same
        threshold as the collapse test above — the point is that one number tells the two
        cases apart, and it does.
        """
        two = [
            _sack((100.0, 100.0, 160.0, 175.0), 0.40),
            _sack((150.0, 100.0, 210.0, 175.0), 0.38),  # abuts the first, small overlap
        ]
        kept = dedup_same_object(two, iou_threshold=0.6)
        assert len(kept) == 2

    def test_mask_iou_keeps_two_objects_whose_boxes_overlap_but_pixels_do_not(self) -> None:
        """The whole reason the mask is carried: two real sacks stay two even when their
        axis-aligned boxes overlap heavily.

        The two boxes below overlap at IoU 0.75 — box IoU alone would merge them into an
        undercount. Their masks are disjoint (IoU 0.0), and because the mask is decisive when
        present, the two survive.
        """
        m1 = np.zeros((20, 20), dtype=bool)
        m1[:, :8] = True
        m2 = np.zeros((20, 20), dtype=bool)
        m2[:, 12:] = True
        assert mask_iou(m1, m2) == 0.0
        two = [
            _sack((0.0, 0.0, 20.0, 20.0), 0.5, mask=m1),  # box IoU with the next is 0.75
            _sack((5.0, 0.0, 20.0, 20.0), 0.4, mask=m2),
        ]
        assert len(dedup_same_object(two, iou_threshold=0.6)) == 2

    def test_two_masks_of_one_object_merge_on_mask_iou(self) -> None:
        """The mask can also MERGE what boxes alone would keep: two aliases whose boxes are
        offset but whose masks are the same object collapse to one."""
        m = np.zeros((20, 20), dtype=bool)
        m[4:16, 4:16] = True
        dets = [
            _sack((0.0, 0.0, 18.0, 18.0), 0.6, mask=m.copy()),
            _sack((2.0, 2.0, 20.0, 20.0), 0.3, mask=m.copy()),
        ]
        assert len(dedup_same_object(dets, iou_threshold=0.5)) == 1

    def test_a_sack_and_a_vehicle_are_never_merged(self) -> None:
        """Dedup is per class: a sack sitting on a truck bed overlaps it heavily and the two
        must both survive, or the frame the operator wants loses one of its objects."""
        dets = [
            _sack((100.0, 100.0, 200.0, 200.0), 0.5),
            Detection(bbox=(100.0, 100.0, 205.0, 205.0), confidence=0.6, class_name="vehicle"),
        ]
        assert len(dedup_same_object(dets, iou_threshold=0.6)) == 2


# ── 2. Prompt normalization ─────────────────────────────────────────────────────────────


class TestPromptNormalization:
    def test_every_default_prompt_maps_to_a_counting_class(self) -> None:
        from app.vision.detect import YOLOE_DEFAULT_PROMPTS

        for prompt in YOLOE_DEFAULT_PROMPTS:
            assert PROMPT_TO_CLASS[prompt] in {"sack", "vehicle"}

    def test_sack_aliases_all_become_sack(self) -> None:
        assert {PROMPT_TO_CLASS[p] for p in ("sack", "grain sack", "rice sack")} == {"sack"}

    def test_vehicle_aliases_all_become_vehicle(self) -> None:
        assert {PROMPT_TO_CLASS[p] for p in ("truck", "lorry", "car", "vehicle")} == {"vehicle"}

    def test_a_prompt_with_no_mapping_is_refused_at_build_time(self, tmp_path: Path) -> None:
        """A prompt the app cannot place would silently produce uncountable detections, so
        the detector refuses to build — before it ever loads a model."""
        with pytest.raises(ValueError, match="no entry in PROMPT_TO_CLASS"):
            YoloEDetector(
                tmp_path / "irrelevant.pt",
                text_encoder=tmp_path / "irrelevant.ts",
                prompts=["sack", "unmappable-thing"],
            )


# ── 3. V2-primary-with-V1-fallback in build_counting_detector ───────────────────────────


def _v2_settings(
    *,
    weights: str,
    text_encoder: str,
    active: str = CUVAL,
    context: str = "",
    enabled: bool = True,
) -> Any:
    return SimpleNamespace(
        model=SimpleNamespace(
            active=active,
            context=context,
            context_confidence=0.40,
            v2=SimpleNamespace(
                enabled=enabled,
                weights=weights,
                text_encoder=text_encoder,
                prompts=["sack", "grain sack", "rice sack", "truck", "lorry", "car", "vehicle"],
                dedup_iou=0.6,
                imgsz=640,
            ),
        )
    )


class TestV2PrimaryWithV1Fallback:
    def test_the_normal_path_returns_the_v2_detector(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """V2 is primary. Stubbed so the wiring is tested without loading the 68 MB model —
        the real load and inference are exercised end-to-end during manual verification."""
        import app.vision.detect as detect_mod

        class _StubYoloE:
            def __init__(self, weights: Any, **kwargs: Any) -> None:
                self.model_version_name = "yoloe-26m-seg-v2"
                self.weights = weights
                self.kwargs = kwargs

            def detect(self, image: Any) -> list[Detection]:
                return []

        monkeypatch.setattr(detect_mod, "YoloEDetector", _StubYoloE)
        built = build_counting_detector(
            _v2_settings(weights="models/yoloe-26m-seg.pt", text_encoder="models/mobileclip2_b.ts")
        )
        assert built.model_version_name == "yoloe-26m-seg-v2"
        assert built.fallback_active is False

    def test_the_real_v2_default_version_name_is_26m(self) -> None:
        """Guard the REAL default, not the stub above (SAC-113): the shipped YoloEDetector must
        name itself `yoloe-26m-seg-v2`, because `build_counting_detector` passes no name and the
        health endpoint + logs report whatever this default is. Inspects the signature default so
        it runs in CI without loading the 68 MB checkpoint — closing the gap where the name was
        only ever guarded by a stub or a manual run."""
        import inspect

        from app.vision.detect import YoloEDetector

        default = inspect.signature(YoloEDetector.__init__).parameters["model_version_name"].default
        assert default == "yoloe-26m-seg-v2"

    def test_disabling_v2_in_config_runs_v1_as_a_choice_not_a_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SAC-114: `model.v2.enabled=false` runs V1 as the primary counting model — as before V2
        existed. Because it is a DELIBERATE deploy choice the result is NOT flagged as a fallback
        (`fallback_active=False` → /api/health reports `sack-detector-cuval-v1`,
        `model_fallback_active: false`), and V2 is not even ATTEMPTED — it logs
        `counting_model_v2_disabled_by_config`, never `yoloe_v2_init_failed`. The log is captured off
        the module logger directly (structlog's `cache_logger_on_first_use` defeats
        `capture_logs`)."""
        import app.vision.model_meta as model_meta

        events: list[str] = []
        real_log = model_meta.log

        class _Recorder:
            def info(self, event: str, **kw: Any) -> None:
                events.append(event)

            def error(self, event: str, **kw: Any) -> None:
                events.append(event)

            def __getattr__(self, name: str) -> Any:
                return getattr(real_log, name)

        monkeypatch.setattr(model_meta, "log", _Recorder())
        built = build_counting_detector(
            _v2_settings(
                weights="models/yoloe-26m-seg.pt",
                text_encoder="models/mobileclip2_b.ts",
                enabled=False,
            )
        )
        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is False
        assert "counting_model_v2_disabled_by_config" in events
        assert "yoloe_v2_init_failed" not in events  # V2 was not attempted, so it did not fail

    def test_a_v2_config_without_the_enabled_key_still_runs_v2(self, tmp_path: Path) -> None:
        """SAC-114 back-compat: an older config whose v2 section predates the `enabled` key must
        still run V2 — the runtime reads it with `getattr(v2cfg, "enabled", True)`. Pointing that
        V2 at a bad checkpoint proves it was ATTEMPTED (it falls back with `fallback_active=True`),
        rather than being silently skipped as if disabled."""
        bad = tmp_path / "broken.pt"
        bad.write_bytes(b"not a real torch checkpoint")
        settings = SimpleNamespace(
            model=SimpleNamespace(
                active=CUVAL,
                context="",
                context_confidence=0.40,
                v2=SimpleNamespace(  # deliberately NO `enabled` attribute — an old-shape config
                    weights=str(bad),
                    text_encoder="models/mobileclip2_b.ts",
                    prompts=["sack"],
                    dedup_iou=0.6,
                    imgsz=640,
                ),
            )
        )
        built = build_counting_detector(settings)
        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is True  # V2 was attempted (getattr default True), then failed

    def test_a_v2_build_failure_activates_the_v1_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Point V2 at a bad checkpoint (never the real model) and confirm V1 takes over.

        The garbage file makes ultralytics' load raise, exactly as an unreadable checkpoint
        would; the returned detector must be the working V1 with V1's own version name, and
        it must say loudly that it fell back.

        The loud message is captured off `model_meta.log` directly rather than through
        `structlog.testing.capture_logs`: the app configures structlog with
        `cache_logger_on_first_use`, so the module-level logger binds its processor chain the
        first time anything logs and `capture_logs`' global swap no longer intercepts it —
        which made this assertion pass alone and fail after any earlier test had logged.
        Recording the real logger's own `error` calls is deterministic and still proves the
        except branch spoke."""
        import app.vision.model_meta as model_meta

        errors: list[tuple[str, dict[str, Any]]] = []
        real_log = model_meta.log

        class _Recorder:
            def error(self, event: str, **kw: Any) -> None:
                errors.append((event, kw))

            def __getattr__(self, name: str) -> Any:
                return getattr(real_log, name)  # info/warning/etc. behave normally

        monkeypatch.setattr(model_meta, "log", _Recorder())

        bad = tmp_path / "broken.pt"
        bad.write_bytes(b"not a real torch checkpoint")

        built = build_counting_detector(
            _v2_settings(weights=str(bad), text_encoder="models/mobileclip2_b.ts")
        )

        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is True
        # Said out loud, with the fallback named — a silent switch is the failure this refuses.
        assert any(
            event == "yoloe_v2_init_failed"
            and "YOLOE V2 initialization failed" in str(kw.get("message", ""))
            for event, kw in errors
        )

    def test_a_missing_text_encoder_also_falls_back(self, tmp_path: Path) -> None:
        """The MobileCLIP-not-found path (the proxy-download failure this deployment hits)
        must land on V1 too, not crash the worker."""
        built = build_counting_detector(
            _v2_settings(
                weights="models/yoloe-26m-seg.pt",
                text_encoder=str(tmp_path / "no-such-encoder.ts"),
            )
        )
        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is True

    def test_a_per_camera_override_uses_v1_and_is_not_a_fallback(self, tmp_path: Path) -> None:
        """A per-camera model override (SAC-61) is an explicit V1 choice, so V2 is skipped and
        the result is not flagged as a fallback."""
        built = build_counting_detector(
            _v2_settings(weights="models/yoloe-26m-seg.pt", text_encoder="models/mobileclip2_b.ts"),
            model=CUVAL,
        )
        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is False

    def test_settings_without_a_v2_section_use_v1_unchanged(self, tmp_path: Path) -> None:
        """Backward compatibility: a settings object predating the v2 config never attempts
        V2 and behaves exactly as before."""
        legacy = SimpleNamespace(
            model=SimpleNamespace(active=CUVAL, context="", context_confidence=0.40)
        )
        built = build_counting_detector(legacy)
        assert built.model_version_name == "sack-detector-cuval-v1"
        assert built.fallback_active is False

    def test_a_v2_failure_with_no_v1_still_refuses_to_start(self, tmp_path: Path) -> None:
        """If V2 fails AND V1 cannot be resolved, the worker must refuse rather than come up
        with no detector at all."""
        bad = tmp_path / "broken.pt"
        bad.write_bytes(b"nope")
        with pytest.raises(NoModelAvailable):
            build_counting_detector(
                _v2_settings(
                    weights=str(bad),
                    text_encoder="models/mobileclip2_b.ts",
                    active=str(tmp_path / "gone.onnx"),
                )
            )
