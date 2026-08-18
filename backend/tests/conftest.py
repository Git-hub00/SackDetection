"""Shared test environment.

DATABASE_URL/REDIS_URL are required by the settings loader (no silent
fallbacks); tests get explicit local defaults here, and individual tests
monkeypatch/delete them to prove the failure modes.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://sackcount:sackcount@localhost:5432/sackcount_test"
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


# ── The API client, shared ──────────────────────────────────────────────────
#
# `test_api.py` has defined its own `client` since SAC-14. Lifting it here rather than
# copying it into each new API test file: two fixtures that must configure the app the
# same way are two fixtures that will drift, and the one that drifts is the one testing
# against real config without saying so.
#
# `test_api.py`'s own definition still shadows this one (a module fixture wins over a
# conftest fixture), so that file is untouched by this and nothing about it changes.


@pytest.fixture(scope="module")
def api_engine() -> Any:
    import sqlalchemy as sa  # noqa: F401 - imported for the annotation's sake

    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def client(api_engine: Any, tmp_path: Any, monkeypatch: Any) -> Any:
    """A TestClient over a migrated database, with settings pointed at `tmp_path`.

    The override is keyed on the ORIGINAL `deps.get_settings` object because
    `Depends(...)` in the routers captured it at import time: keying on a monkeypatched
    replacement silently overrides nothing, and the tests would run against the real
    config file while appearing to be isolated.
    """
    import sqlalchemy as sa
    from fastapi.testclient import TestClient

    from app.api import deps
    from app.api.main import create_app
    from app.core.db import make_session_factory

    media = tmp_path / "media"
    media.mkdir(exist_ok=True)
    base = deps.load_settings()
    # `autoregister` off: constructing the app would otherwise register the shipped
    # detector, and "no active model" would be untestable.
    settings = base.model_copy(
        update={
            "media_root": str(media),
            "model": base.model.model_copy(update={"autoregister": False}),
        }
    )
    factory = make_session_factory(api_engine)
    with factory() as db:
        db.execute(sa.text("DELETE FROM model_versions"))
        db.commit()
    deps.get_settings.cache_clear()
    deps._session_factory.cache_clear()  # noqa: SLF001
    original_get_settings = deps.get_settings
    monkeypatch.setattr(deps, "_session_factory", lambda: factory)
    monkeypatch.setattr(deps, "get_settings", lambda: settings)
    app = create_app()
    app.dependency_overrides[original_get_settings] = lambda: settings
    with TestClient(app) as test_client:
        test_client.factory = factory  # type: ignore[attr-defined]
        test_client.media = media  # type: ignore[attr-defined]
        yield test_client
