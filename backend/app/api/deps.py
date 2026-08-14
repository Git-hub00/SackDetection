"""Shared API dependencies — settings, database session, Redis, model state.

Deliberately tiny. The API's job is to read the durable truth and stream it; it
holds no counting state of its own, because a second source of truth for a count is
how two screens end up disagreeing about the same load.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import make_engine, make_session_factory
from app.core.settings import Settings, load_settings
from app.models import ModelVersion


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()


@functools.lru_cache(maxsize=1)
def _session_factory():  # noqa: ANN202 - sessionmaker generic is noisy here
    settings = get_settings()
    return make_session_factory(make_engine(settings.database_url))


def get_db() -> Iterator[Session]:
    factory = _session_factory()
    with factory() as session:
        yield session


DbSession = Depends(get_db)
AppSettings = Depends(get_settings)


def active_model(db: Session) -> ModelVersion | None:
    return (
        db.execute(select(ModelVersion).where(ModelVersion.is_active.is_(True))).scalars().first()
    )


def is_bring_up(model: ModelVersion | None) -> bool:
    """True while no model has cleared NFR-204.

    Absence of a model counts as bring-up, and so does a model whose metrics do
    not record a pass. The default is the cautious one on purpose: a missing
    metrics blob must not read as a validated model, because the banner it
    suppresses is the only thing telling an operator the count is not warranted.
    """
    if model is None:
        return True
    metrics = model.metrics or {}
    if metrics.get("verdict") == "PASS":
        return False
    precision, recall = metrics.get("precision"), metrics.get("recall")
    if isinstance(precision, (int, float)) and isinstance(recall, (int, float)):
        return not (
            precision >= 0.97 and recall >= 0.97 and not metrics.get("dataset_is_synthetic")
        )
    return True
