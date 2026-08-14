"""Shared test environment.

DATABASE_URL/REDIS_URL are required by the settings loader (no silent
fallbacks); tests get explicit local defaults here, and individual tests
monkeypatch/delete them to prove the failure modes.
"""

from __future__ import annotations

import os

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://sackcount:sackcount@localhost:5432/sackcount_test"
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
