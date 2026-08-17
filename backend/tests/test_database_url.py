"""SAC-38: a database password with a special character in it.

Both defects here were found by one operator on one VM, in sequence, and each was
caused by the fix for the previous one:

1. `.env` held ``DATABASE_URL=postgresql+psycopg://user:Admin@sack123@postgres:5432/db``.
   A '@' ends the credential part of a URL, so SQLAlchemy read the host as
   ``sack123@postgres`` and psycopg reported ``failed to resolve host``. That reads
   like DNS or a broken compose network. It is neither, and the message names no
   password. The session manager crash-looped; meanwhile the API reported itself
   healthy, because it is built to survive a dead database — so the dashboard came
   up and the stack looked fine.

2. Percent-encoding the '@' to ``%40`` — the correct fix — then crashed alembic
   with ``invalid interpolation syntax ... at position 36``, because
   ``config.set_main_option`` writes through a ConfigParser, which reads '%' as
   interpolation. So the escape that fixes the first error triggers the second, and
   the second message quotes the password back at the operator while naming a
   position in a string they never typed.

Neither was reachable from the test suite: every test here builds an engine from a
fixture URL with no special characters, and alembic is driven by the harness rather
than by a container's environment. These tests use the URLs that actually occurred.
"""

from __future__ import annotations

import configparser
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from app.core.db import BadDatabaseUrl, make_engine

BACKEND = Path(__file__).resolve().parents[1]

#: Verbatim from the operator's .env.
UNESCAPED = "postgresql+psycopg://sackcount:Admin@sack123@postgres:5432/sackcount"
ESCAPED = "postgresql+psycopg://sackcount:Admin%40sack123@postgres:5432/sackcount"
PLAIN = "postgresql+psycopg://sackcount:Adminsack123@postgres:5432/sackcount"


class TestTheUnescapedPasswordIsRefusedReadably:
    def test_it_is_refused(self) -> None:
        with pytest.raises(BadDatabaseUrl):
            make_engine(UNESCAPED)

    def test_the_message_names_the_actual_mistake(self) -> None:
        """`failed to resolve host` sent a real operator to the firewall and the
        migrations. The message has to say "escape the password"."""
        with pytest.raises(BadDatabaseUrl) as caught:
            make_engine(UNESCAPED)
        message = str(caught.value)
        assert "%40" in message, "the message must show the escape to apply"
        assert "POSTGRES_PASSWORD" in message, (
            "the message must say which of the two lines to leave alone; changing "
            "both trades this error for an authentication failure"
        )

    def test_the_message_quotes_no_part_of_the_password(self) -> None:
        """psycopg's version printed `sack123@postgres` — a fragment of a live
        password — to a console. Ours must not add a second copy."""
        with pytest.raises(BadDatabaseUrl) as caught:
            make_engine(UNESCAPED)
        message = str(caught.value)
        for secret in ("Admin", "sack123", "Adminsack123"):
            assert secret not in message, f"{secret!r} leaked into the error message"

    @pytest.mark.parametrize("url", [ESCAPED, PLAIN])
    def test_a_correct_url_is_accepted(self, url: str) -> None:
        """No connection is made here — create_engine is lazy — so this asserts
        only that the guard does not reject the fixed forms."""
        assert make_engine(url) is not None

    def test_the_escaped_form_really_carries_the_password(self) -> None:
        """The guard would be worthless if `%40` produced a different password:
        the operator would pass this check and fail authentication instead."""
        assert make_url(ESCAPED).password == "Admin@sack123"


class TestAlembicAcceptsAnEscapedPassword:
    """The percent sign, and alembic's ConfigParser.

    Asserted against the mechanism rather than by running alembic, because the
    failure is at import time of `env.py` inside a container and needs a live
    database to reach any further.
    """

    def test_configparser_is_what_rejects_it(self) -> None:
        """Establishes the cause rather than assuming it: this is the exact call
        `config.set_main_option` makes, and it fails on the escaped URL."""
        parser = configparser.ConfigParser()
        parser.add_section("alembic")
        with pytest.raises(ValueError, match="interpolation"):
            parser.set("alembic", "sqlalchemy.url", ESCAPED)

    @staticmethod
    def _called_names() -> set[str]:
        """Every function actually *called* in env.py.

        Read from the parse tree rather than the text, because the docstring in
        env.py names `set_main_option` and `engine_from_config` on purpose — to
        record why neither is used — and a substring search cannot tell an
        explanation from a call.
        """
        import ast

        tree = ast.parse((BACKEND / "alembic" / "env.py").read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute):
                names.add(func.attr)
            elif isinstance(func, ast.Name):
                names.add(func.id)
        return names

    def test_env_py_keeps_the_url_out_of_the_parser(self) -> None:
        assert "set_main_option" not in self._called_names(), (
            "set_main_option writes through a ConfigParser, which rejects any "
            "percent-encoded password with `invalid interpolation syntax`"
        )

    def test_env_py_builds_its_engine_from_the_url_directly(self) -> None:
        """`engine_from_config` reads the ini section, so it can only see a URL
        that went through the parser. The URL has to reach create_engine unread."""
        called = self._called_names()
        assert "engine_from_config" not in called
        assert "create_engine" in called
        source = (BACKEND / "alembic" / "env.py").read_text(encoding="utf-8")
        assert "create_engine(database_url()" in source

    def test_both_migration_modes_use_the_same_url(self) -> None:
        """Offline mode is what `alembic upgrade head --sql` uses. If only the
        online path were fixed, the operator would meet the same crash under a
        different command and no test would have covered it."""
        source = (BACKEND / "alembic" / "env.py").read_text(encoding="utf-8")
        assert source.count("database_url()") >= 2

    def test_alembic_gets_the_readable_refusal_too(self) -> None:
        """`alembic upgrade head` is the first command the setup guide gives, so
        it is the worst place to leave the driver's `failed to resolve host`. It
        builds its own engine, so the guard has to be called explicitly."""
        assert "check_database_url" in self._called_names()

    def test_the_environment_still_wins_over_the_ini(self) -> None:
        """The ini's URL points at localhost, which is wrong inside every
        container. If DATABASE_URL stopped taking precedence, migrations would
        quietly target a database that is not there."""
        source = (BACKEND / "alembic" / "env.py").read_text(encoding="utf-8")
        env_index = source.index('os.environ.get("DATABASE_URL")')
        ini_index = source.index('config.get_main_option("sqlalchemy.url"')
        assert env_index < ini_index, "the ini must only be the fallback"
