from __future__ import annotations

import os
from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context
from app.core.db import check_database_url
from app.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def database_url() -> str:
    """The URL to migrate against. DATABASE_URL wins over the ini (TDD §13).

    Deliberately NOT routed through `config.set_main_option`. Alembic's `Config`
    wraps a `ConfigParser`, which reads `%` as interpolation syntax, so a URL
    carrying a percent-encoded password was rejected before it reached the
    driver::

        ValueError: invalid interpolation syntax in
        'postgresql+psycopg://user:Admin%40sack123@postgres:5432/db' at position 36

    That is not an edge case. A password containing `@` MUST be percent-encoded
    in a DATABASE_URL, because SQLAlchemy splits the credentials off at the FIRST
    `@`, so everything after it is read as the host: `make_url` on the URL above
    with a raw `@` instead of `%40` returns `host='sack123@postgres'`. `%` must be
    encoded as `%25` for the mirror-image reason -- `make_url` percent-DECODES
    what it returns, so a `%` followed by two hex digits arrives as a different
    character. `:`, `/`, `?` and `#` do parse correctly inside a DATABASE_URL
    password; encode them anyway, because one rule beats a rule with exceptions.
    (A camera RTSP URL is the opposite case, not this one: `urllib` splits at the
    LAST `@`, so a raw `@` parses correctly there while `/`, `?` and `#` end the
    authority. An earlier correction carried that RTSP measurement across to DSNs
    and was wrong; `check_database_url` below and
    `backend/tests/test_documented_claims.py` now pin the DSN rule so the two
    cannot drift apart again.) So every operator whose password has an `@` hits
    this, having been told by the previous error to add the escape that causes this
    one. The message names a position in a string they never typed, and it prints
    their password to the console.

    Escaping `%` to `%%` on the way in would also work, but then anything that
    reads the ini section directly gets a value that is wrong. Keeping the URL
    out of the parser is the version with no second copy to get wrong.
    """
    from_env = os.environ.get("DATABASE_URL")
    url = from_env if from_env else config.get_main_option("sqlalchemy.url", "")
    # `alembic upgrade head` is the first command the setup guide gives, so it is
    # the worst place to hand back the driver's `failed to resolve host` for what
    # is really an unescaped password.
    check_database_url(url)
    return url


target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(database_url(), poolclass=pool.NullPool, future=True)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
