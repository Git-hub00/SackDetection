"""Which weights file a worker actually loads (TDD §14 step 5).

`config.yaml` ships `model.active: auto`, documented as "resolved from
model_versions.is_active". Nothing resolved it: both workers passed the string
straight to `YoloOnnxDetector`, which tried to open a file called `auto`. So a
fresh install — the exact default in the repository — started every service,
turned every health dot green, and could not load a detector.

That is the failure this project exists to avoid, in the setup path: "counts
nothing" looked identical to "not configured yet", and neither the dashboard nor
the logs distinguished them.

Resolution order, and the reasoning for it:

1. **An explicit path in the config wins.** An operator who typed a path meant it,
   and silently preferring a database row over it would make the file they edited
   look broken.
2. **Then the active row in `model_versions`.** That is what `training/register.py
   --activate` writes and what the dashboard's banner is computed from, so the
   worker and the banner must agree about which model is running.
3. **Then the shipped bring-up model in `models/`.** A clone with no registry rows
   still counts, which is what makes `docker compose up` a real first run.

If none of those yields an existing file the worker raises, with the three places
it looked. Refusing to start is the honest outcome: a worker that comes up without
a detector is a camera that reports healthy and counts zero for ever.
"""

from __future__ import annotations

from pathlib import Path

import structlog

log = structlog.get_logger("model-resolve")

REPO_ROOT = Path(__file__).resolve().parents[3]
#: Where the committed bring-up detector lives. See models/README.md for why a
#: binary is in git at all.
SHIPPED_MODELS = REPO_ROOT / "models"
#: The config value meaning "work it out" rather than "load the file called auto".
AUTO = "auto"


class NoModelAvailable(RuntimeError):
    """No weights could be found. Raised rather than starting without a detector."""


def _shipped() -> Path | None:
    """The newest `.onnx` under `models/`, if any.

    Newest by name, not by mtime: a `git clone` gives every file the same
    checkout timestamp, so mtime would pick an arbitrary one. Version suffixes
    sort the way they read (`-v1`, `-v2`), which is the intent.
    """
    if not SHIPPED_MODELS.is_dir():
        return None
    candidates = sorted(SHIPPED_MODELS.glob("*.onnx"))
    return candidates[-1] if candidates else None


def _registered(session_factory) -> Path | None:  # noqa: ANN001
    """The engine path of the active `model_versions` row, if it names a real file."""
    if session_factory is None:
        return None
    try:
        from sqlalchemy import select

        from app.models import ModelVersion

        with session_factory() as db:
            row = (
                db.execute(select(ModelVersion).where(ModelVersion.is_active.is_(True)))
                .scalars()
                .first()
            )
    except Exception as exc:  # noqa: BLE001 - the database is not required to resolve
        # A worker must be able to start before the database is reachable; the
        # shipped model is a usable answer and the reason is logged rather than
        # swallowed.
        log.warning("model_registry_unreadable", error=str(exc))
        return None
    if row is None or not row.engine_path:
        return None
    path = Path(row.engine_path)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not path.is_file():
        # Registered but missing is worth saying out loud: somebody activated a
        # model and the file is not where the row says it is.
        log.error("active_model_file_missing", name=row.name, engine_path=row.engine_path)
        return None
    return path


def resolve_model_path(configured: str, session_factory=None) -> Path:  # noqa: ANN001
    """The weights file to load, or raise `NoModelAvailable` naming where we looked."""
    if configured and configured != AUTO:
        path = Path(configured)
        if not path.is_absolute():
            path = REPO_ROOT / path
        if path.is_file():
            return path
        raise NoModelAvailable(
            f"config model.active points at {path}, which does not exist. "
            "Fix the path, or set it to 'auto' to use the registered or shipped model."
        )

    registered = _registered(session_factory)
    if registered is not None:
        log.info("model_resolved", source="registry", path=str(registered))
        return registered

    shipped = _shipped()
    if shipped is not None:
        log.info("model_resolved", source="shipped", path=str(shipped))
        return shipped

    raise NoModelAvailable(
        "no detector weights found. Looked at: config model.active (set to 'auto'), "
        f"the active row in model_versions, and {SHIPPED_MODELS}. "
        "Train one (see ops/install.md §3a-bis) or register one with "
        "training/register.py --activate. Refusing to start without a detector, "
        "because a worker with no model reports healthy and counts nothing."
    )
