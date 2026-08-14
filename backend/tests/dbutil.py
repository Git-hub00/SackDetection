"""Test database helpers: wipe schema, run Alembic to head, hand back an engine."""

from __future__ import annotations

import os
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy import text

from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]


def alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def wipe_schema(engine: sa.engine.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


def fresh_migrated_engine(database_url: str) -> sa.engine.Engine:
    """Clean schema + `alembic upgrade head` — the exact production bootstrap path.

    env.py prefers the DATABASE_URL env var, so it is forced into lockstep with
    the wiped database here — otherwise one database could be wiped while a
    different one is migrated.
    """
    os.environ["DATABASE_URL"] = database_url
    engine = sa.create_engine(database_url, future=True)
    wipe_schema(engine)
    command.upgrade(alembic_config(database_url), "head")
    return engine
