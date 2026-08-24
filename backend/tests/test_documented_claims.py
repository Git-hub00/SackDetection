"""SAC-100: the load-bearing claims this release's documents make about this code.

Two claims, each of which has now been stated wrongly in a merged document and each of
which is cheap to assert. Both are here rather than in a comment because a comment
saying "do not do this again" was already present at both sites and did not hold.

1. **The `DATABASE_URL` `@` rule** — a document said a raw `@` parses correctly. It
   does not, and `app/core/db.py` has always said so.
2. **The SAC-91 derivation** — a document said `_on_commit_failed` is the only writer
   to `_retry_queue`. It is not, and the conclusion it was carrying has to rest on
   something else.

Neither half needs a database, a fixture or a network. The parts that read documents
skip when the file is absent; see `_read`.

## 1. `DATABASE_URL` and `rtsp://` split the userinfo at opposite ends

`DATABASE_URL` and a camera `rtsp://` URL are parsed by different libraries
that split the userinfo at *opposite* ends, so a rule measured on one is not a rule
about the other:

* ``sqlalchemy.engine.make_url`` splits at the **first** ``@``. A raw ``@`` in the
  password therefore lands inside the host name and produces
  ``failed to resolve host 'sack123@postgres'`` — the SAC-38 incident, and the reason
  ``app.core.db.check_database_url`` refuses a host containing ``@`` at all.
* ``urllib.parse.urlsplit`` splits at the **last** ``@``. A raw ``@`` in a camera
  password is harmless there, and it is ``/``, ``?`` and ``#`` that break the URL.

The RTSP measurement was correct and was then carried across to five ``DATABASE_URL``
sites, inverting all five — including a troubleshooting row whose symptom column can
only be produced by a raw ``@`` and whose cause column said a raw ``@`` parses
correctly, which sends an operator away from the fix.

So: the mechanism is asserted from the libraries themselves, and every operator-facing
site that states the DSN rule must state the *first*-``@`` version and may only say
"last ``@``" in the company of RTSP or ``urllib``.

## 2. A `refused` commit and a retried one are told apart by their wording

The seven pilot alerts reading *"session is not open"* cannot be retry rows, but not
for the reason first given: ``_drain_retry_queue`` writes ``_retry_queue`` too, and its
catch-all ``else`` re-queues a draft that comes back ``refused``, so "one refusal, one
alert" is not categorically true. What holds instead is that a queue entry requires a
``failed`` commit and every ``failed`` commit writes a *differently worded* alert. That
is what is pinned here.

## A note on what this file may depend on

Anything reading a file outside ``backend/`` **skips** rather than fails when it is
absent, so that a deployment bundle shipping only ``backend/`` does not acquire
``docs/`` and ``README.md`` as new load-bearing dependencies. The audit in
``docs/github-completeness.md`` lists which sibling directories the backend suite
already reaches into, and this file is not allowed to lengthen that list.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy.engine import make_url

from app.core.db import _UNESCAPED_CREDENTIAL, BadDatabaseUrl, check_database_url

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Verbatim from the operator's .env in SAC-38, and the shape of every case below.
RAW_AT = "postgresql+psycopg://user:Admin@sack123@postgres:5432/db"
ESCAPED_AT = "postgresql+psycopg://user:Admin%40sack123@postgres:5432/db"

#: Characters the corrected prose says parse *fine* inside a DSN password. Asserted,
#: because the previous round said the opposite and nothing caught it.
PARSES_FINE = {
    ":": "postgresql+psycopg://user:Admin:sack123@postgres:5432/db",
    "/": "postgresql+psycopg://user:Admin/sack123@postgres:5432/db",
    "?": "postgresql+psycopg://user:Admin?sack123@postgres:5432/db",
    "#": "postgresql+psycopg://user:Admin#sack123@postgres:5432/db",
}


class TestTheMechanism:
    """No files, no fixtures: what the two parsers actually do."""

    def test_make_url_splits_a_dsn_at_the_first_at(self) -> None:
        """The whole finding, in one assertion.

        If this ever passes with `host == 'postgres'`, SQLAlchemy changed its
        userinfo rule and every DSN paragraph in the tree needs rereading.
        """
        parsed = make_url(RAW_AT)
        assert parsed.host == "sack123@postgres", (
            "a raw '@' in a DSN password must land in the host — that is what makes "
            "`failed to resolve host` the symptom operators actually see"
        )
        assert parsed.password == "Admin", "the password is truncated at the first '@'"

    def test_the_escaped_form_parses_and_carries_the_whole_password(self) -> None:
        parsed = make_url(ESCAPED_AT)
        assert parsed.host == "postgres"
        assert parsed.password == "Admin@sack123"

    @pytest.mark.parametrize("char", sorted(PARSES_FINE))
    def test_the_other_delimiters_do_not_break_a_dsn_password(self, char: str) -> None:
        """`/`, `?`, `#` and `:` were asserted to break a DSN. They do not.

        This is the half of the previous correction that was measured on RTSP and
        does not transfer: in an rtsp:// URL these three end the authority.
        """
        parsed = make_url(PARSES_FINE[char])
        assert parsed.host == "postgres", f"{char!r} must not end a DSN authority"
        assert parsed.password == f"Admin{char}sack123"

    def test_make_url_percent_decodes_but_urllib_does_not(self) -> None:
        """Why the DSN advice has to name `%` -> `%25` and the RTSP advice must not.

        A literal '%' in a DSN password is silently rewritten; in an RTSP URL it is
        handed back untouched, and ffmpeg does the decoding.
        """
        assert make_url(ESCAPED_AT).password == "Admin@sack123"
        assert urlsplit("rtsp://user:Admin%40sack123@10.0.0.5:554/s1").password == (
            "Admin%40sack123"
        )

    def test_urllib_splits_an_rtsp_url_at_the_last_at(self) -> None:
        """The measurement the release note makes, kept in its own scheme."""
        parsed = urlsplit("rtsp://user:Admin@sack123@10.0.0.5:554/s1")
        assert parsed.hostname == "10.0.0.5"
        assert parsed.password == "Admin@sack123"

    def test_urllib_authority_really_does_end_at_a_slash(self) -> None:
        """The other half of the same contrast: what `/` does to an RTSP URL is
        what the previous round claimed it does to a DSN."""
        parsed = urlsplit("rtsp://user:Admin/sack123@10.0.0.5:554/s1")
        assert parsed.hostname == "user"
        assert parsed.password is None


class TestTheGuardMatchesTheMeasurement:
    """`check_database_url` must refuse exactly the URLs `make_url` mis-parses.

    Derived rather than listed, so the guard and the parser cannot drift apart:
    the expectation is computed from `make_url` at run time.
    """

    @pytest.mark.parametrize("url", [RAW_AT, ESCAPED_AT, *PARSES_FINE.values()])
    def test_refused_exactly_when_the_host_is_wrong(self, url: str) -> None:
        host = make_url(url).host or ""
        should_refuse = "@" in host
        try:
            check_database_url(url)
        except BadDatabaseUrl:
            assert should_refuse, (
                f"guard refused {url!r} although make_url parsed host={host!r} cleanly"
            )
        else:
            assert not should_refuse, f"guard accepted {url!r} although make_url read host={host!r}"

    def test_the_guards_own_message_states_the_first_at_rule(self) -> None:
        """The message an operator reads is prose too, and it is the one copy of
        this rule that has been right since `44b58d4`."""
        assert "FIRST" in _UNESCAPED_CREDENTIAL
        assert "LAST" not in _UNESCAPED_CREDENTIAL


#: "last" (or "LAST") followed closely by an '@' — the split-rule phrasing, not the
#: ordinary English word.
_LAST_AT = re.compile(r"(?is)\blast\b.{0,60}?`?@`?")
_FIRST_AT = re.compile(r"(?is)\bfirst\b.{0,60}?`?@`?")
#: A claim that a raw '@' is fine. True of RTSP, false of a DSN.
_RAW_AT_IS_FINE = re.compile(
    r"(?is)raw\s+`?@`?.{0,80}?(?:parses correctly|is harmless|does not break|do NOT break)"
)
_OTHER_SCHEME = re.compile(r"(?i)rtsp|urllib")
_DSN_MARKER = re.compile(r"(?i)DATABASE_URL|make_url|sqlalchemy")
#: The start of a Markdown list item, so a site's block does not run into its sibling.
_LIST_ITEM = re.compile(r"\s*(?:[-*+]\s|\d+\.\s)")

#: Every operator-facing *site* that states the DSN rule — five, across four files,
#: because `ops/DEPLOY.md` states it twice: the §2 warning blockquote and the §8
#: troubleshooting row. Round three pinned this per *file*, and a file passed as long
#: as either copy was right — so one site could quietly lose the rule (the other
#: covered for it) or state it wrongly under cover of the §2 RTSP sentence a couple of
#: sentences off, and the pin stayed green. Each site is pinned on its own block below.
#: The anchor is text that survives a revert of the rule itself, so the site can still
#: be located to prove the rule is gone. Each entry is ``(site, path, anchor)``.
DSN_SITES = [
    ("README", "README.md", "both carry the database password"),
    ("DEPLOY §2 warning", "ops/DEPLOY.md", "The database password is written twice"),
    ("DEPLOY §8 row", "ops/DEPLOY.md", "failed to resolve host '...@postgres'"),
    ("LOCAL-SETUP", "docs/LOCAL-SETUP.md", "The database password is written twice, and not"),
    (
        "alembic env.py",
        "backend/alembic/env.py",
        "A password containing `@` MUST be percent-encoded",
    ),
]


def _read(relative: str) -> str:
    path = REPO_ROOT / relative
    if not path.exists():
        pytest.skip(
            f"{relative} is not in this tree — the prose pin needs the whole "
            "repository, and is deliberately not a dependency of the backend suite"
        )
    return path.read_text(encoding="utf-8")


def _window(text: str, match: re.Match[str], radius: int = 300) -> str:
    return text[max(0, match.start() - radius) : match.end() + radius]


def _block(text: str, match: re.Match[str]) -> str:
    """The Markdown/source block `match` sits in — the one *site*.

    A table row is one line, so it is one site. Anything else is its run of
    non-blank lines, stopped before a sibling list item so two adjacent bullets do
    not merge. This is structural, not a character radius: the ±300 window it
    replaces is exactly what let a wrong claim borrow a neighbouring RTSP sentence
    as cover. Two sites in one file (DEPLOY's §2 and §8, ~290 lines apart) never
    share a block, so each is judged on its own text.
    """
    lines = text.splitlines(keepends=True)
    running = 0
    idx = len(lines) - 1
    for i, line in enumerate(lines):
        if running + len(line) > match.start():
            idx = i
            break
        running += len(line)
    if lines[idx].lstrip().startswith("|"):
        return lines[idx]
    start = idx
    while start > 0 and lines[start - 1].strip() and not _LIST_ITEM.match(lines[start]):
        start -= 1
    end = idx
    while end + 1 < len(lines) and lines[end + 1].strip() and not _LIST_ITEM.match(lines[end + 1]):
        end += 1
    return "".join(lines[start : end + 1])


def _site_region(relative: str, anchor: str) -> str:
    text = _read(relative)
    found = re.search(re.escape(anchor), text)
    assert found is not None, (
        f"{relative}: the site anchored on {anchor!r} was not found — it was renamed "
        "or removed, and the DSN rule can no longer be pinned at it"
    )
    return _block(text, found)


def _nearest(region: str, pattern: re.Pattern[str], pos: int) -> int | None:
    best: int | None = None
    for m in pattern.finditer(region):
        if m.start() <= pos <= m.end():
            distance = 0
        else:
            distance = min(abs(m.start() - pos), abs(m.end() - pos))
        if best is None or distance < best:
            best = distance
    return best


def _binds_to_rtsp(region: str, match: re.Match[str]) -> bool:
    """The nearest scheme marker to `match` is rtsp/urllib, not a DSN marker.

    Nearest, not merely present: a DSN 'last @' claim with an RTSP sentence a
    couple of sentences away is still a DSN claim. This is the check that tells a
    correct RTSP aside apart from a laundered DSN error.
    """
    pos = (match.start() + match.end()) // 2
    dsn = _nearest(region, _DSN_MARKER, pos)
    rtsp = _nearest(region, _OTHER_SCHEME, pos)
    return rtsp is not None and (dsn is None or rtsp <= dsn)


def _binds_to_dsn(region: str, match: re.Match[str]) -> bool:
    pos = (match.start() + match.end()) // 2
    dsn = _nearest(region, _DSN_MARKER, pos)
    rtsp = _nearest(region, _OTHER_SCHEME, pos)
    return dsn is not None and (rtsp is None or dsn <= rtsp)


class TestTheProseAgreesWithTheCode:
    """One check per *site*, not per file.

    `ops/DEPLOY.md` states the DSN rule at two sites and the round-three check
    passed the file if either was right — so deleting the rule from one, or
    inverting it under cover of the §2 RTSP sentence, went undetected. Here each
    site is read on its own block, and 'last @' / 'raw @ is fine' must bind to
    rtsp/urllib as their *nearest* scheme marker, so a neighbouring RTSP sentence
    is not cover for a wrong DSN claim.
    """

    @pytest.mark.parametrize("site", DSN_SITES, ids=lambda s: s[0])
    def test_the_site_states_the_first_at_rule(self, site: tuple[str, str, str]) -> None:
        """It is not enough to delete the wrong rule; the right one has to be at
        this site, or the operator gets a symptom with no cause."""
        name, relative, anchor = site
        region = _site_region(relative, anchor)
        assert any(_binds_to_dsn(region, m) for m in _FIRST_AT.finditer(region)), (
            f"{relative} ({name}) states no first-'@' rule bound to DATABASE_URL/make_url "
            "at this site. app/core/db.py refuses a host containing '@' precisely because "
            "SQLAlchemy splits there; the prose has to say so, here"
        )

    @pytest.mark.parametrize("site", DSN_SITES, ids=lambda s: s[0])
    def test_the_site_only_says_last_at_about_rtsp(self, site: tuple[str, str, str]) -> None:
        name, relative, anchor = site
        region = _site_region(relative, anchor)
        for match in _LAST_AT.finditer(region):
            assert _binds_to_rtsp(region, match), (
                f"{relative} ({name}) says the userinfo splits at the LAST '@' with a DSN "
                f"marker nearer than any rtsp/urllib:\n...{_window(region, match, 80)}...\n"
                "That is true of urllib and false of make_url; asserting it of a DSN is the "
                "SAC-100 defect. A nearby RTSP sentence is not cover."
            )

    @pytest.mark.parametrize("site", DSN_SITES, ids=lambda s: s[0])
    def test_the_site_never_says_a_raw_at_is_fine_in_a_dsn(
        self, site: tuple[str, str, str]
    ) -> None:
        name, relative, anchor = site
        region = _site_region(relative, anchor)
        for match in _RAW_AT_IS_FINE.finditer(region):
            assert _binds_to_rtsp(region, match), (
                f"{relative} ({name}) says a raw '@' is fine with a DSN marker nearer than "
                f"any rtsp/urllib:\n...{_window(region, match, 80)}...\n"
                "make_url reads it as part of the host; TestTheMechanism measures it."
            )

    def test_the_release_note_keeps_the_two_schemes_apart(self) -> None:
        """The one place that explains both. It has to name both parsers, so a
        reader cannot take either measurement for the other."""
        text = _read("docs/release-notes.md")
        assert [m for m in _FIRST_AT.finditer(text) if _DSN_MARKER.search(_window(text, m))], (
            "the release note must state the first-'@' rule for DSNs"
        )
        assert [m for m in _LAST_AT.finditer(text) if _OTHER_SCHEME.search(_window(text, m))], (
            "the release note must keep the last-'@' rule attached to rtsp/urllib"
        )


# --------------------------------------------------------------------------------------
# 2. The SAC-91 derivation: what makes seven rows mean seven refusals.
# --------------------------------------------------------------------------------------

APP = Path(__file__).resolve().parents[1] / "app"
PIPELINE_SRC = (APP / "vision" / "pipeline.py").read_text(encoding="utf-8")
EVENTS_SRC = (APP / "services" / "events.py").read_text(encoding="utf-8")

#: The string every one of the seven pilot rows carried.
REFUSED_TEXT = "session is not open"


def _enclosing_function(tree: ast.AST, predicate: Callable[[ast.AST], bool]) -> set[str]:
    """Names of the functions in `tree` containing a node satisfying `predicate`."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if any(predicate(child) for child in ast.walk(node)):
            found.add(node.name)
    return found


def _rebinds_retry_queue(node: ast.AST) -> bool:
    """An assignment to `self._retry_queue`, not a read of it.

    `AnnAssign` is included because `__init__` declares it that way, and a predicate
    that missed one assignment form is exactly how "the only writer" got believed.
    """
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, ast.AugAssign | ast.AnnAssign):
        targets = [node.target]
    return any(isinstance(t, ast.Attribute) and t.attr == "_retry_queue" for t in targets)


def _appends_to_retry_queue(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "append"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_retry_queue"
    )


class TestTheRetryQueueHasMoreThanOneWriter:
    """The sentence this replaced: "`_on_commit_failed` is the only writer".

    It was false, and a derivation resting on it proved nothing. Asserted in the
    direction that keeps the *replacement* argument honest: if `_drain_retry_queue`
    ever stops writing the queue, the correction in `docs/release-notes.md` needs
    rereading too.
    """

    def test_two_methods_mutate_it_not_one(self) -> None:
        tree = ast.parse(PIPELINE_SRC)

        def mutates(node: ast.AST) -> bool:
            return _rebinds_retry_queue(node) or _appends_to_retry_queue(node)

        # Minus the initialiser, which creates the list rather than adding to it.
        mutators = _enclosing_function(tree, mutates) - {"__init__", "__post_init__"}
        assert mutators == {"_on_commit_failed", "_drain_retry_queue"}, (
            f"_retry_queue is mutated by {sorted(mutators)}. The release note's SAC-91 "
            "section rests on there being exactly these two, one of which re-queues a "
            "draft that came back refused — the reason 'one refusal, one alert' is not "
            "categorically true"
        )

    def test_only_on_commit_failed_appends_to_it(self) -> None:
        """This is the half the derivation *does* rest on: a draft can reach the
        queue only through the `failed` branch, so a queue entry implies a `failed`
        commit."""
        appenders = _enclosing_function(ast.parse(PIPELINE_SRC), _appends_to_retry_queue)
        assert appenders == {"_on_commit_failed"}, (
            f"drafts enter _retry_queue from {sorted(appenders)}; the SAC-91 argument "
            "requires that route to be _on_commit_failed alone"
        )

    def test_on_commit_failed_is_reached_only_from_the_failed_branch(self) -> None:
        tree = ast.parse(PIPELINE_SRC)
        guards: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            calls_it = any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "_on_commit_failed"
                for statement in node.body
                for child in ast.walk(statement)
            )
            if calls_it:
                guards.append(ast.unparse(node.test))
        assert guards, "no branch calls _on_commit_failed any more"
        assert all("'failed'" in g or '"failed"' in g for g in guards), guards


class TestARefusalAndARetryAreDistinguishableByWording:
    """The evidence the seven rows actually carry.

    All seven read *"Event write failed — count unchanged: session is not open"*. If a
    `failed` commit could produce that same text, the count would prove nothing — so
    the wordings have to stay distinct.
    """

    def test_the_refused_text_is_produced_at_exactly_one_site(self) -> None:
        assert EVENTS_SRC.count(REFUSED_TEXT) == 1, (
            "more than one site can now write the string the seven pilot rows carry"
        )

    def test_that_site_returns_refused_and_not_failed(self) -> None:
        after = EVENTS_SRC.split(REFUSED_TEXT, 1)[1]
        assert 'status="refused"' in after[:200], (
            "the alert naming 'session is not open' must be the refused path; if it "
            "started returning 'failed' those rows would become retry-queue entries"
        )

    def test_events_py_is_the_only_module_that_returns_failed(self) -> None:
        """The scope the prose claims, asserted rather than assumed.

        "Every `failed` commit writes a differently worded alert" is only true while
        `events.py` is the one place that returns `failed`. A second sink that
        returned it without raising an alert would let a draft reach the retry queue
        silently, and the SAC-91 argument would stop holding.
        """
        offenders = sorted(
            path.relative_to(APP).as_posix()
            for path in APP.rglob("*.py")
            if 'status="failed"' in path.read_text(encoding="utf-8")
        )
        assert offenders == ["services/events.py"], (
            f"modules returning a failed CommitResult: {offenders}. The release note's "
            "SAC-91 argument requires every one of them to raise an alert first"
        )

    def test_no_failed_return_can_carry_the_refused_text(self) -> None:
        """Each `status="failed"` return is preceded by its own alert, and none of
        them names a closed session."""
        segments = EVENTS_SRC.split('status="failed"')
        assert len(segments) - 1 == 3, f"{len(segments) - 1} failed returns, expected 3"
        for segment in segments[:-1]:
            tail = segment[-600:]
            assert "_raise_system_alert" in tail, (
                "a failed commit that writes no alert would break the SAC-91 argument"
            )
            assert REFUSED_TEXT not in tail

    def test_the_pipeline_alerts_are_worded_differently_again(self) -> None:
        """`_on_commit_failed` and `_drain_retry_queue` each raise their own SYSTEM
        alert. Neither wording appears among the seven rows, which is what says no
        draft was ever in the queue during that window."""
        assert "commit failed for" in PIPELINE_SRC
        assert "still unwritten" in PIPELINE_SRC
        assert REFUSED_TEXT not in PIPELINE_SRC
