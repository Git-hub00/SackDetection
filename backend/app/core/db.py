"""Database engine/session factory. PostgreSQL 16 is the durable truth (TDD §1)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker


class BadDatabaseUrl(ValueError):
    """DATABASE_URL cannot be used as given, and the driver's own message would not say why."""


#: Deliberately quotes no part of the URL. The driver's message does — `failed to
#: resolve host 'sack123@postgres'` printed a fragment of a real operator's password
#: to a shared console — and the operator can read their own .env.
_UNESCAPED_CREDENTIAL = """DATABASE_URL is malformed: the host name contains an '@'.

A '@' ends the credential part of a URL, so everything after the FIRST one is read
as the host. If the password contains a '@' the host becomes nonsense and the
driver reports it as an unknown machine, which reads like a networking fault and
is not one.

Percent-encode the special characters in the password *inside DATABASE_URL only*:

    @ -> %40    : -> %3A    / -> %2F    # -> %23    ? -> %3F    % -> %25

POSTGRES_PASSWORD is not a URL. Leave that line exactly as it is, or the two stop
matching and you trade this error for an authentication failure."""


def check_database_url(database_url: str) -> None:
    """Refuse a URL whose own failure mode would not say what is wrong.

    Called from every engine built here *and* from `alembic/env.py`, which builds
    its own — `alembic upgrade head` is the command an operator runs first, so it
    is the worst place to leave the unreadable version.

    From one live incident: a password containing '@' made every service report
    `failed to resolve host 'sack123@postgres'`. Nothing in that message says
    "your password needs escaping"; the API kept reporting itself healthy because
    it survives a dead database on purpose; and the session manager crash-looped
    while the cause was hunted in the firewall and the migrations.
    """
    try:
        parsed = make_url(database_url)
    except Exception as exc:  # pragma: no cover - SQLAlchemy's own message is clear
        raise BadDatabaseUrl(f"DATABASE_URL could not be parsed: {exc}") from exc
    if parsed.host and "@" in parsed.host:
        raise BadDatabaseUrl(_UNESCAPED_CREDENTIAL)


def make_engine(database_url: str, *, echo: bool = False) -> Engine:
    check_database_url(database_url)
    return create_engine(database_url, echo=echo, pool_pre_ping=True, future=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """One transaction: commit on success, rollback on any error."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
