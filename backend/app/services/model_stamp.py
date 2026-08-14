"""Which model produced a session's counts (OQ-19).

`sessions.model_version_id` exists in the schema and nothing wrote it, so
`get_session` fell back to *today's* active model for every historical session.
That fallback is wrong in the direction that matters: once a validated model is
activated, a session counted last month by a bring-up model renders with no
bring-up banner and names the validated model as its producer. The one question a
disputed count turns on — "what was actually counting when this truck was loaded?"
— became unanswerable, and answered confidently wrong.

Stamped at session open rather than at finalise: a model can be swapped mid-load,
and the model that started the count is the one whose behaviour explains it.
"""

from __future__ import annotations

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ModelVersion

log = structlog.get_logger(__name__)


def active_model_id(db: Session) -> int | None:
    """The id of the active model, or None if none is registered.

    None is honest and is not the same as "unknown": `get_session` treats a NULL
    stamp as "this session predates stamping" and falls back, while a stamped row is
    taken at its word.
    """
    try:
        return db.execute(
            select(ModelVersion.id).where(ModelVersion.is_active.is_(True)).limit(1)
        ).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001 - provenance must not block a load starting
        log.warning("active_model_lookup_failed", error=str(exc))
        return None
