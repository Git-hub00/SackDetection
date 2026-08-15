"""Which weights a worker loads on a fresh clone (TDD §14 step 5).

The shipped `config.yaml` says `model.active: auto`, documented as "resolved from
model_versions.is_active". Nothing resolved it — both workers handed the literal
string to `YoloOnnxDetector`, which tried to open a file called `auto`. A clone
therefore started every service, went green, and could not load a detector.

Every case here is a way that can go wrong quietly, so the assertions are about
*which* file comes back and about failing loudly when none does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.vision import model_resolve
from app.vision.model_resolve import AUTO, NoModelAvailable, resolve_model_path


@pytest.fixture()
def shipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for the committed `models/` directory."""
    root = tmp_path / "models"
    root.mkdir()
    monkeypatch.setattr(model_resolve, "SHIPPED_MODELS", root)
    monkeypatch.setattr(model_resolve, "REPO_ROOT", tmp_path)
    return root


class _Row:
    def __init__(self, engine_path: str, name: str = "registered") -> None:
        self.engine_path = engine_path
        self.name = name


def factory_returning(row: Any) -> Any:
    """A session factory whose one query yields `row` (or raises, if it is one)."""

    class _Session:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, _statement: Any) -> Any:
            if isinstance(row, Exception):
                raise row

            class _Result:
                def scalars(self) -> Any:
                    class _Scalars:
                        def first(self) -> Any:
                            return row

                    return _Scalars()

            return _Result()

    return _Session


class TestResolution:
    def test_an_explicit_path_wins(self, shipped: Path, tmp_path: Path) -> None:
        """An operator who typed a path meant it. Preferring a database row would
        make the file they edited look broken."""
        (shipped / "bundled.onnx").write_bytes(b"x")
        chosen = tmp_path / "mine.onnx"
        chosen.write_bytes(b"x")
        assert resolve_model_path(str(chosen), factory_returning(_Row("ignored"))) == chosen

    def test_an_explicit_path_that_does_not_exist_is_an_error(self, shipped: Path) -> None:
        """Not a silent fallback: the operator's intent was that file, and quietly
        running a different model is how the wrong version gets blamed."""
        (shipped / "bundled.onnx").write_bytes(b"x")
        with pytest.raises(NoModelAvailable, match="does not exist"):
            resolve_model_path("/nowhere/absent.onnx")

    def test_the_registered_model_beats_the_shipped_one(
        self, shipped: Path, tmp_path: Path
    ) -> None:
        """`register.py --activate` is also what the dashboard's banner reads, so the
        worker and the banner must name the same model."""
        (shipped / "bundled.onnx").write_bytes(b"x")
        registered = tmp_path / "trained.onnx"
        registered.write_bytes(b"x")
        got = resolve_model_path(AUTO, factory_returning(_Row(str(registered))))
        assert got == registered

    def test_a_relative_registered_path_resolves_against_the_repo(
        self, shipped: Path, tmp_path: Path
    ) -> None:
        (shipped / "bundled.onnx").write_bytes(b"x")
        got = resolve_model_path(AUTO, factory_returning(_Row("models/bundled.onnx")))
        assert got == shipped / "bundled.onnx"

    def test_a_registered_row_pointing_at_a_missing_file_falls_back(self, shipped: Path) -> None:
        """Somebody activated a model and the file is not where the row says. The
        shipped one is a usable answer, and the mismatch is logged as an error."""
        (shipped / "bundled.onnx").write_bytes(b"x")
        got = resolve_model_path(AUTO, factory_returning(_Row("/gone/missing.onnx")))
        assert got == shipped / "bundled.onnx"

    def test_an_unreachable_database_falls_back_rather_than_failing(self, shipped: Path) -> None:
        """A worker must start before PostgreSQL is up. Counting with the shipped
        model beats not starting."""
        (shipped / "bundled.onnx").write_bytes(b"x")
        got = resolve_model_path(AUTO, factory_returning(RuntimeError("connection refused")))
        assert got == shipped / "bundled.onnx"

    def test_a_clone_with_no_registry_at_all_uses_the_shipped_model(self, shipped: Path) -> None:
        """The `docker compose up` case: no database rows, no configured path."""
        (shipped / "bundled.onnx").write_bytes(b"x")
        assert resolve_model_path(AUTO, None) == shipped / "bundled.onnx"

    def test_the_newest_shipped_version_is_chosen_by_name(self, shipped: Path) -> None:
        """By name, not mtime: `git clone` stamps every file with the same time, so
        mtime would pick an arbitrary one of two shipped models."""
        for name in ("sack-v1.onnx", "sack-v2.onnx", "sack-v10.onnx"):
            (shipped / name).write_bytes(b"x")
        # Lexicographic, which is what the version suffix convention assumes.
        assert resolve_model_path(AUTO, None).name == "sack-v2.onnx"

    def test_no_model_anywhere_refuses_to_start(self, shipped: Path) -> None:
        """The whole point. A worker that comes up without a detector is a camera
        that reports healthy and counts zero for ever, so this must raise."""
        with pytest.raises(NoModelAvailable) as caught:
            resolve_model_path(AUTO, None)
        message = str(caught.value)
        # The message has to say where it looked, or the operator is guessing.
        assert "model.active" in message
        assert "model_versions" in message
        assert str(shipped) in message


class TestTheShippedModelIsActuallyThere:
    """A resolver that finds nothing on this repository would be a fresh clone that
    cannot count, which is the condition all of the above exists to prevent."""

    def test_the_repository_ships_a_loadable_model(self) -> None:
        found = resolve_model_path(AUTO, None)
        assert found.is_file()
        assert found.suffix == ".onnx"
        # Big enough to be weights rather than a stray placeholder.
        assert found.stat().st_size > 1_000_000

    def test_it_comes_with_the_evidence_for_its_verdict(self) -> None:
        """models/README.md promises an evaluation beside every model, because a
        model whose accuracy nobody recorded cannot be told from a validated one."""
        found = resolve_model_path(AUTO, None)
        assert found.with_suffix(".eval.json").is_file()
