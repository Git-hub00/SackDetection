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

    That is not an edge case. A password containing `/`, `?` or `#` MUST be
    percent-encoded, because those characters end the URL authority. `@` and `:`
    are worth encoding too but do NOT break it -- the authority splits at the LAST
    `@`, measured. An earlier version of this comment said `@` breaks it; that was
    wrong, and this comment was one of six sites still carrying the disproven
    version after a release note claimed all of them had been corrected. So every
    operator whose password has one hits it, having been told by the previous
    error to add the escape that causes this one. The message names a position in
    a string they never typed, and it prints their password to the console.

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
