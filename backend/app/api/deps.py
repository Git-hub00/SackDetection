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
from app.services.object_store import ObjectStore, build_object_store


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


#: FS-1301. What an operator reads when object storage is switched on and cannot be built.
#:
#: The store's own sentence names the setting and the two variables; this adds the two ways
#: out, because "these are not set" is a diagnosis and not yet an instruction — and one of the
#: two ways out is the right answer for a mill that does not want archives at all, which
#: nothing was telling anybody.
STORE_UNCONFIGURED_HINT = (
    "Set them in .env (see .env.example) and restart, or set object_store.enabled to false "
    "in config.yaml if this mill does not keep session archives. Counting is unaffected "
    "either way — only the downloadable copy of a load is."
)


def get_object_store() -> ObjectStore | None:
    """The configured session-archive store, or None when object storage is off.

    A dependency rather than a call inside the route, for one reason: it is the seam a
    test overrides. Constructing the client in the handler would mean the only way to
    exercise the archive endpoints was to have a MinIO running, and the endpoints'
    interesting behaviour — a 409 that names what is missing, a 404 that names the POST
    that fixes it — has nothing to do with MinIO being up.

    Not cached. A store that was unreachable at process start must not stay unreachable
    in this process's memory once the operator has fixed it.

    **A refused construction is translated here, and it was not.** `build_object_store`
    raises when `object_store.enabled` is true and the MinIO credentials are unset — which is
    the shipped `config.yaml` against a `.env` whose placeholders were never replaced, so it
    is the first thing a new installation hits. A dependency raising anything that is not an
    `HTTPException` is a 500, and measured, that is what it was: **`500`, with the body
    `Internal Server Error` and not even JSON** — while `_store_or_409` sat twenty lines away
    holding the sentence FS-1301 specifies, unreachable.

    A 409 and not a 503, and the same status as `_store_or_409`'s, because it is the same
    kind of answer: nothing is broken, this installation has not been given a store. The
    SENTENCE is what differs, and it has to — "not configured" and "configured with half the
    settings missing" send somebody to different files.
    """
    from fastapi import HTTPException

    from app.services.object_store import ObjectStoreError

    try:
        return build_object_store(get_settings())
    except ObjectStoreError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"{exc} — {STORE_UNCONFIGURED_HINT}",
        ) from exc


DbSession = Depends(get_db)
AppSettings = Depends(get_settings)
MaybeObjectStore = Depends(get_object_store)


def active_model(db: Session) -> ModelVersion | None:
    return (
        db.execute(select(ModelVersion).where(ModelVersion.is_active.is_(True))).scalars().first()
    )


#: NFR-204's floor, and the only bar that clears the bring-up banner.
ACCURACY_FLOOR = 0.97
#: Any of these in a metrics blob means "measured on data that cannot certify".
SYNTHETIC_MARKERS = ("synthetic", "synth", "simulated")


def is_bring_up(model: ModelVersion | None) -> bool:
    """True while no model has cleared NFR-204.

    The rule, in priority order:

    1. No model at all is bring-up.
    2. **A recorded verdict is final.** `PASS` clears the banner; anything else —
       `BRING_UP`, `FAIL`, or a value nobody recognises — keeps it. This ordering is
       the point of the function: the evaluation harness refuses to certify a model
       trained on synthetic scenes *however good its numbers are*, and a rule that
       consulted the numbers first would let a 0.99/0.98 synthetic score suppress
       the one banner telling the operator those figures are not warranted.
    3. With no verdict recorded, the numeric floor decides, and a dataset that names
       itself synthetic still cannot pass.
    4. Anything unmeasured is bring-up. The cautious default is deliberate: a
       missing metrics blob must never read as a validated model.
    """
    if model is None:
        return True
    metrics = model.metrics or {}

    verdict = metrics.get("verdict")
    if verdict is not None:
        return str(verdict).upper() != "PASS"

    if metrics.get("dataset_is_synthetic"):
        return True
    dataset = str(metrics.get("dataset", "")).lower()
    if any(marker in dataset for marker in SYNTHETIC_MARKERS):
        return True

    precision, recall = metrics.get("precision"), metrics.get("recall")
    if isinstance(precision, (int, float)) and isinstance(recall, (int, float)):
        return not (precision >= ACCURACY_FLOOR and recall >= ACCURACY_FLOOR)
    return True


def show_bring_up_banner(model: ModelVersion | None, settings: Settings | None = None) -> bool:
    """Whether the dashboard should *display* the bring-up warning.

    Kept separate from `is_bring_up`, which stays the question of fact: has any model
    cleared NFR-204. This is the question of display, and the two must not be the
    same function — every other caller of `is_bring_up` (the model list's `validated`
    column, the evaluation harness, the tests) needs the truth regardless of what an
    operator has chosen to put on screen.

    `model.banner: false` in config.yaml suppresses it. That is deliberately an
    explicit, named, operator-owned setting rather than something a code path can
    switch off as a side effect: it hides a warning about numbers without changing a
    single number, and `GET /api/system/settings` continues to report the model's
    real recorded verdict either way.
    """
    if not is_bring_up(model):
        return False
    if settings is None:
        settings = get_settings()
    return bool(settings.model.banner)
