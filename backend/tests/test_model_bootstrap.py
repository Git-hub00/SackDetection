"""SAC-34: the dashboard names the model the workers are actually running.

`model_versions` was never written to by anything in the product. `active_model()`
read an empty table, the dashboard reported **"Active model: none"**, and the workers
counted anyway off the shipped ONNX because `resolve_model_path` falls back to
`models/` (SAC-29). The UI contradicted the running system, on the very surface whose
job is to report what model produced a number.

The tests that matter here are the ones about *not* overreaching: registration must
never overwrite an operator's choice, never invent a verdict, and never stop the API
from starting.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.models import ModelVersion
from app.services.model_bootstrap import ensure_registered
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    made = sessionmaker(bind=engine, expire_on_commit=False)
    with made() as db:
        db.execute(sa.text("DELETE FROM model_versions"))
        db.commit()
    return made


@pytest.fixture()
def weights(tmp_path: Path) -> Path:
    path = tmp_path / "sack-detector-test-v1.onnx"
    path.write_bytes(b"not really a model")
    path.with_suffix(".eval.json").write_text(
        json.dumps({"verdict": "BRING_UP", "precision": 0.68, "recall": 0.67}), encoding="utf-8"
    )
    return path


def _active(factory: Any) -> ModelVersion | None:
    with factory() as db:
        return (
            db.execute(sa.select(ModelVersion).where(ModelVersion.is_active.is_(True)))
            .scalars()
            .first()
        )


class TestRegistration:
    def test_an_empty_registry_gets_the_resolved_model(self, factory: Any, weights: Path) -> None:
        """The whole point: after this, the dashboard has a name to show."""
        model_id = ensure_registered(factory, str(weights))
        assert model_id is not None
        row = _active(factory)
        assert row is not None
        assert row.name == "sack-detector-test-v1"
        assert row.engine_path == str(weights)

    def test_the_recorded_verdict_travels_with_it(self, factory: Any, weights: Path) -> None:
        """Registering must not launder a model into looking validated. The sidecar
        says BRING_UP and that is what lands in the row, so the banner keeps showing
        for the real reason instead of the "no model at all" reason."""
        ensure_registered(factory, str(weights))
        row = _active(factory)
        assert row is not None
        assert row.metrics is not None
        assert row.metrics["verdict"] == "BRING_UP"

    def test_an_operator_s_active_model_is_never_overwritten(
        self, factory: Any, weights: Path
    ) -> None:
        """`register.py --activate` and the Settings screen outrank the shipped
        default. Silently swapping the active model under an operator would make a
        count attributable to the wrong weights."""
        with factory() as db:
            db.add(
                ModelVersion(name="operators-own", engine_path="/opt/theirs.onnx", is_active=True)
            )
            db.commit()
        ensure_registered(factory, str(weights))
        row = _active(factory)
        assert row is not None
        assert row.name == "operators-own"

    def test_restarting_does_not_pile_up_duplicate_rows(self, factory: Any, weights: Path) -> None:
        """The API restarts often. One row per model, not one per boot."""
        first = ensure_registered(factory, str(weights))
        with factory() as db:
            db.execute(
                sa.update(ModelVersion).where(ModelVersion.id == first).values(is_active=False)
            )
            db.commit()
        second = ensure_registered(factory, str(weights))
        assert second == first
        with factory() as db:
            assert db.execute(sa.select(sa.func.count(ModelVersion.id))).scalar_one() == 1

    def test_a_model_with_no_evaluation_beside_it_is_still_registered(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Unmeasured is a state worth naming. `is_bring_up` already treats missing
        metrics as bring-up, so recording the model with `metrics=None` is both
        honest and safe — and better than reporting no model at all."""
        bare = tmp_path / "unmeasured-v1.onnx"
        bare.write_bytes(b"x")
        assert ensure_registered(factory, str(bare)) is not None
        row = _active(factory)
        assert row is not None
        assert row.metrics is None

    def test_a_corrupt_evaluation_does_not_stop_registration(
        self, factory: Any, tmp_path: Path
    ) -> None:
        weights = tmp_path / "broken-eval-v1.onnx"
        weights.write_bytes(b"x")
        weights.with_suffix(".eval.json").write_text("{not json", encoding="utf-8")
        assert ensure_registered(factory, str(weights)) is not None
        assert _active(factory) is not None

    def test_no_weights_anywhere_returns_none_rather_than_raising(
        self, factory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A fresh clone with no model must not stop the API booting. The resolver
        already refuses to give the WORKER a phantom model; the API's job here is to
        log loudly and carry on serving, so the operator can reach the screen that
        tells them what is wrong."""
        from app.vision import model_resolve

        monkeypatch.setattr(model_resolve, "SHIPPED_MODELS", tmp_path / "empty")
        assert ensure_registered(factory, "auto") is None
        assert _active(factory) is None

    def test_an_unusable_database_does_not_stop_the_api(self, weights: Path) -> None:
        """Registration is a convenience. Serving is not."""

        def exploding() -> Any:
            raise RuntimeError("connection refused")

        assert ensure_registered(exploding, str(weights)) is None


class TestTheShippedModelRegistersOnThisRepository:
    """The real case, not a fixture: `model.active: auto` on a clone of this repo."""

    def test_auto_resolves_and_registers_the_shipped_detector(self, factory: Any) -> None:
        model_id = ensure_registered(factory, "auto")
        assert model_id is not None
        row = _active(factory)
        assert row is not None
        assert row.engine_path.endswith(".onnx")
        # And it is honest about itself — the shipped model has not been validated.
        assert row.metrics is not None
        assert row.metrics.get("verdict") == "BRING_UP"
