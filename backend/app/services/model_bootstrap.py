"""Register the shipped detector so the dashboard names the model it is running.

**The bug this closes.** Nothing in the running product ever wrote a row into
`model_versions`. `training/register.py` exists but no service, no migration and no
compose command calls it. So on every install the table was empty, `active_model()`
returned `None`, and the dashboard reported **"Active model: none"** — while the
workers were quite happily counting with the shipped ONNX file, because
`resolve_model_path` falls back to `models/` when the registry is empty (SAC-29).

The dashboard was therefore saying "there is no model" about a system that had one
loaded and running. That is the failure this project exists to prevent, pointed at
the very banner meant to report it: an operator reading "none" cannot tell a
misconfigured install from a working one, and the bring-up banner said BRING_UP for
the "no model at all" reason rather than for the real reason.

**What it does not do.** It does not invent a verdict. The row's metrics come from
the `.eval.json` written beside the weights by `training/evaluate.py`, verbatim,
including `verdict: BRING_UP`. Registering a model makes the banner *accurate*; it
does not make it *disappear*. Suppressing it is a separate, explicit operator
decision (`model.banner`) so that hiding a warning can never be a side effect of
fixing a database row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select

from app.models import ModelVersion

log = structlog.get_logger("model-bootstrap")


def _sidecar(weights: Path) -> dict[str, Any] | None:
    """The evaluation recorded beside the weights, or None.

    Never raises. A malformed sidecar must not stop the service from starting — the
    model still loads, and a registered row with no metrics reads as "unmeasured",
    which `is_bring_up` already treats as bring-up.
    """
    path = weights.with_suffix(".eval.json")
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("model_eval_unreadable", path=str(path), error=str(exc))
        return None
    return loaded if isinstance(loaded, dict) else None


def ensure_registered(session_factory, configured: str) -> int | None:  # noqa: ANN001
    """Make sure exactly one model row is active. Returns its id, or None.

    Idempotent, and safe to call on every start:

    * An operator who has already activated a model keeps it. This function only
      acts when *nothing* is active, so `register.py --activate` and the Settings
      screen always win over the shipped default.
    * A row for the same `engine_path` is reused rather than duplicated, so
      restarting the API does not fill the table with copies.

    Failures are logged and swallowed. The API coming up matters more than the
    banner being right, and the resolver already guarantees the worker can find
    weights without this row existing.
    """
    from app.vision.model_resolve import NoModelAvailable, resolve_model_path

    try:
        with session_factory() as db:
            active = (
                db.execute(select(ModelVersion).where(ModelVersion.is_active.is_(True)))
                .scalars()
                .first()
            )
            if active is not None:
                log.info("model_already_active", model=active.name, model_id=active.id)
                return active.id

            weights = resolve_model_path(configured, session_factory)
            existing = (
                db.execute(select(ModelVersion).where(ModelVersion.engine_path == str(weights)))
                .scalars()
                .first()
            )
            if existing is not None:
                existing.is_active = True
                db.commit()
                log.info("model_reactivated", model=existing.name, model_id=existing.id)
                return existing.id

            metrics = _sidecar(weights)
            row = ModelVersion(
                name=weights.stem,
                engine_path=str(weights),
                metrics=metrics,
                is_active=True,
            )
            db.add(row)
            db.commit()
            log.info(
                "model_registered",
                model=row.name,
                model_id=row.id,
                # Logged so the reason the banner shows is in the record, not a guess.
                verdict=(metrics or {}).get("verdict", "unmeasured"),
            )
            return row.id
    except NoModelAvailable as exc:
        # Loud, because this is the fresh-clone-with-no-weights case and the operator
        # needs to know before they wonder why every camera counts zero.
        log.error("model_registration_no_weights", error=str(exc))
        return None
    except Exception as exc:  # noqa: BLE001 - the API must still start
        log.error("model_registration_failed", error=str(exc))
        return None
