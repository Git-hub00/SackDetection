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


# ---------------------------------------------------------------------------------------
# SAC-100 AC2/AC3 — the audit's own citations, re-executed on every run.
#
# `docs/github-completeness.md` is measured against `origin/main` at `2d96fc7`. Every figure
# and line citation in it was re-derived against that tree and holds. Six of them had
# nevertheless gone stale against `main`, because `main` moved: SAC-86 landed the file the
# first finding says is missing, SAC-93 landed the check the second finding says nothing
# performs, four migrations were added, SAC-106 took the context model out of
# `config/config.yaml`, and two `settings.py` line numbers slid.
#
# A hand-written retirement rots exactly the way the claim did. These pin the corrections
# to the code, in both directions: the numbers are read *out of the document*, so the tests
# fail when the code moves under a correct citation AND when a citation is edited to a
# number the code is not at.
# ---------------------------------------------------------------------------------------

AUDIT = "docs/github-completeness.md"

#: ``(label, pattern over the audit capturing `N` or `N-M`, target file, tokens)``. The
#: tokens are what the sentence around the citation says is there: ``tokens[0]`` must be on
#: the **first** cited line and ``tokens[-1]`` on the **last**. A span asserted as one
#: window is not a pin. Measured: insert one line at the top of `settings.py` and the MinIO
#: pair moves to `463-464`, which makes the documented `settings.py:462-463` false — and a
#: window test still passed, because lines 462-463 then held the *old* 461/462 pair and
#: `MINIO_ACCESS_KEY` was still somewhere inside them. Anchoring each end kills that.
AUDIT_CITATIONS: list[tuple[str, str, str, tuple[str, ...]]] = [
    (
        "MinIO pair",
        r"on `53d2fef` the MinIO pair is `backend/app/core/settings\.py:([\d-]+)`",
        "backend/app/core/settings.py",
        ("MINIO_ACCESS_KEY", "MINIO_SECRET_KEY"),
    ),
    (
        "MinIO absent-message",
        r"`backend/app/services/object_store\.py:([\d-]+)` has not moved",
        "backend/app/services/object_store.py",
        ("MINIO_ACCESS_KEY",),
    ),
    (
        "config-not-found raise",
        r"the raise is `backend/app/core/settings\.py:([\d-]+)` on `53d2fef`",
        "backend/app/core/settings.py",
        ("config file not found",),
    ),
    (
        "training/ sys.path reach",
        r"still `backend/tests/test_export_parity\.py:([\d-]+)`",
        "backend/tests/test_export_parity.py",
        ("sys.path.insert",),
    ),
]

ALEMBIC_VERSIONS = REPO_ROOT / "backend" / "alembic" / "versions"

#: The audit's re-run figures for the migration chain, read back out of the row.
_ALEMBIC_ROW = re.compile(r"on `53d2fef` it is (\d+) migrations, one root, one head `([0-9a-f]+)`")
_REVISION = re.compile(r'^revision(?:\s*:[^=]+)?\s*=\s*"([0-9a-z_]+)"', re.M)
_DOWN_REVISION = re.compile(r'^down_revision(?:\s*:[^=]+)?\s*=\s*(?:"([0-9a-z_]+)"|None)', re.M)

#: Any `models/<name>.onnx` path.
_MODEL_PATH = re.compile(r"models/[A-Za-z0-9._-]+\.onnx")

#: `ops/deploy.sh`'s SAC-93 ingest gate: the markers `backend/tests/test_deploy_preflight.py`
#: extracts and RUNS, and the invocation inside them. Deliberately not the string
#: `mediamtx.yml` — that token is in `ops/deploy.sh` exactly once, on :295, inside the comment
#: that records the finding, so a test matching it asserts the *description* of the check.
#: Measured: deleting the whole marker block left such a test green; deleting the comment line
#: alone turned it red.
GATE_START = "# >>> preflight-ingest-gate"
GATE_END = "# <<< preflight-ingest-gate"
PREFLIGHT_CALL = '"${REPO_ROOT}/ops/preflight-ingest.sh"'


def _cited_span(text: str, span: str) -> tuple[int, int, list[str]]:
    """`(first line, last line, the file's lines)` for a `path:N` or `path:N-M` citation.

    The bounds are returned rather than the text between them so each END of a span can be
    asserted on its own line. Joining the span and searching the join is what let a stale
    citation pass: the window still contained the token, one line further down.
    """
    parts = span.split("-")
    start = int(parts[0])
    end = int(parts[-1])
    lines = text.splitlines()
    assert 1 <= start <= end <= len(lines), (
        f"the citation names lines {span}, but the file has {len(lines)}"
    )
    return start, end, lines


def _read_repo_file(relative: str) -> str:
    """Like `_read`, but for a file inside `backend/` that must be there."""
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def _alembic_chain() -> tuple[int, list[str], list[str]]:
    """`(migration count, roots, heads)` read from the versions directory itself."""
    revisions: list[str] = []
    parents: set[str] = set()
    roots: list[str] = []
    for path in sorted(ALEMBIC_VERSIONS.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        revision = _REVISION.search(source)
        assert revision is not None, f"{path.name} declares no revision"
        revisions.append(revision.group(1))
        down = _DOWN_REVISION.search(source)
        assert down is not None, f"{path.name} declares no down_revision"
        if down.group(1) is None:
            roots.append(revision.group(1))
        else:
            parents.add(down.group(1))
    heads = [rev for rev in revisions if rev not in parents]
    return len(revisions), sorted(roots), sorted(heads)


class TestTheAuditsCitationsStillResolve:
    """Every `path:line` the audit states for `53d2fef` points at what it names."""

    @pytest.mark.parametrize("citation", AUDIT_CITATIONS, ids=lambda c: c[0])
    def test_the_cited_lines_contain_what_the_sentence_says(
        self, citation: tuple[str, str, str, tuple[str, ...]]
    ) -> None:
        label, pattern, relative, tokens = citation
        audit = _read(AUDIT)
        found = re.search(pattern, audit)
        assert found is not None, (
            f"{AUDIT}: the {label} citation was reworded or removed, so nothing in this "
            "tree re-runs it any more. Keep the citation or delete the claim."
        )
        span = found.group(1)
        start, end, lines = _cited_span(_read_repo_file(relative), span)
        # Both ENDS, not the window: a span citation is a claim about where it starts and
        # where it stops, and only an assertion on each boundary line can go false when the
        # span slides. See AUDIT_CITATIONS for the mutation that made the point.
        for line_number, token in ((start, tokens[0]), (end, tokens[-1])):
            assert token in lines[line_number - 1], (
                f"{AUDIT} cites {relative}:{span} for {label}, which puts {token!r} on "
                f"{relative}:{line_number}. That line reads:\n"
                f"    {lines[line_number - 1].strip()[:180]}\n"
                "The code moved under the citation; correct the document in the same commit."
            )


class TestTheAlembicRowMatchesTheVersionsDirectory:
    """The row's shape claim and its two figures, re-derived from the migrations."""

    def test_the_chain_still_has_one_root_and_one_head(self) -> None:
        count, roots, heads = _alembic_chain()
        assert count > 0, "no migrations found — the versions directory moved"
        assert len(roots) == 1, f"the audit says one root; the chain has {roots}"
        assert len(heads) == 1, f"the audit says one head; the chain has {heads}"

    def test_the_rows_figures_are_the_chains_figures(self) -> None:
        audit = _read(AUDIT)
        row = _ALEMBIC_ROW.search(audit)
        assert row is not None, (
            f"{AUDIT}: the Alembic row no longer states a re-run count and head for "
            "`53d2fef`, so the figures in it are unpinned again"
        )
        count, _roots, heads = _alembic_chain()
        assert int(row.group(1)) == count, (
            f"{AUDIT} says {row.group(1)} migrations; there are {count}"
        )
        assert row.group(2) == heads[0], f"{AUDIT} says head {row.group(2)}; it is {heads[0]}"


class TestTheDetectorRowNamesWhatTheConfigNames:
    """The audit's model-path row against `config/config.yaml`, both sides derived.

    Neither side is a literal in this file, so nothing here depends on *which* detector
    ships. Swap the model in `config/config.yaml` and this fails until the audit row is
    corrected — which is the staleness it exists to catch, not a dependency on a name.
    """

    def test_the_row_lists_exactly_the_model_paths_the_config_lists(self) -> None:
        audit = _read(AUDIT)
        rows = [line for line in audit.splitlines() if "Both detectors" in line]
        assert len(rows) == 1, f"{AUDIT}: expected one detector row, found {len(rows)}"
        rerun = rows[0].split("Re-run 6 Sep 2026:", 1)
        assert len(rerun) == 2, (
            f"{AUDIT}: the detector row states no re-run against `53d2fef`, so the model "
            "paths it names are unpinned again"
        )
        documented = set(_MODEL_PATH.findall(rerun[1]))
        actual = set(_MODEL_PATH.findall(_read("config/config.yaml")))
        assert documented == actual, (
            f"{AUDIT} says config/config.yaml names {sorted(documented)}; it names {sorted(actual)}"
        )

    def test_every_model_path_the_config_names_is_a_committed_file(self) -> None:
        """The row's actual check: a name in the config resolves to a blob in the tree."""
        if not (REPO_ROOT / "models").is_dir():
            pytest.skip("models/ is not in this tree; the committed-blob claim needs it")
        for relative in sorted(_MODEL_PATH.findall(_read("config/config.yaml"))):
            assert (REPO_ROOT / relative).is_file(), (
                f"config/config.yaml names {relative}, which is not committed — a fresh "
                "clone starts a stack whose detector has nothing to load"
            )


class TestAClosedFindingIsNotStillStatedAsOpen:
    """The two findings that have since been fixed must read as fixed.

    Both are stated in the present tense in the original text. Once the fix lands, that
    text is false, and "recorded so nobody re-investigates" is an instruction to stop
    looking — which is the lesson the audit's own not-a-defect table keeps re-teaching.
    """

    def test_the_sac13_finding_is_retired_now_that_the_file_is_in_the_tree(self) -> None:
        verification = REPO_ROOT / "programs/sack-detection/reviews/SAC-13-verification.md"
        if not verification.exists():
            pytest.skip("the SAC-13 verification pass is not in this tree; the finding stands")
        audit = _read(AUDIT)
        anchor = re.search(r"`GATES.md`'s link was still dangling", audit)
        assert anchor is not None, f"{AUDIT}: the SAC-13 finding's block was reworded"
        block = _block(audit, anchor)
        assert "RETIRED" in block, (
            f"{AUDIT}: {verification.name} is in the tree, so the finding that says it is "
            "not must carry a retirement"
        )
        stale = "It is **not** on `origin/main`"
        if stale in block:
            assert block.index("RETIRED") < block.index(stale), (
                f"{AUDIT}: the present-tense claim is stated before the retirement, so a "
                "reader meets it as current"
            )

    def test_the_deploy_sh_finding_is_retired_now_that_the_grep_returns_a_line(self) -> None:
        deploy = REPO_ROOT / "ops/deploy.sh"
        if not deploy.exists():
            pytest.skip("ops/ is not in this tree; the deploy.sh claim cannot be re-run")
        deploy_text = deploy.read_text(encoding="utf-8")
        # The check, then the claim about it. This half is the code side: SAC-93 was the
        # finding that nothing verified ops/mediamtx.yml exists, and the gate below is what
        # closed it. It is asserted by its markers and by the invocation between them, not
        # by the string `mediamtx.yml` — see GATE_START for why, and
        # backend/tests/test_deploy_preflight.py for the coverage that EXTRACTS this block
        # and runs it against prepared trees, which is the only test that can tell the
        # invocation from a `true ||` standing in for it.
        assert GATE_START in deploy_text and GATE_END in deploy_text, (
            "ops/deploy.sh has lost the preflight-ingest-gate markers, so the SAC-93 check "
            "is gone (and backend/tests/test_deploy_preflight.py has nothing to extract). "
            "Without it port 1935 goes up with MediaMTX's built-in defaults again — "
            "anonymous publish, any IP"
        )
        gate = deploy_text.split(GATE_START, 1)[1].split(GATE_END, 1)[0]
        assert PREFLIGHT_CALL in gate, (
            f"ops/deploy.sh's ingest gate no longer runs {PREFLIGHT_CALL}, so a deploy that "
            "selects the ingest profile never checks the rendered config exists"
        )
        # And this half is the claim side: the audit retires the finding on the ground that
        # the grep now returns a line, so the grep is re-run here rather than believed.
        hits = [
            f"{n}:{line}"
            for n, line in enumerate(deploy_text.splitlines(), 1)
            if "mediamtx.yml" in line
        ]
        audit = _read(AUDIT)
        anchor = re.search(r"grep -n mediamtx\.yml", audit)
        assert anchor is not None, f"{AUDIT}: the deploy.sh finding's block was reworded"
        block = _block(audit, anchor)
        assert hits, (
            f"{AUDIT} retires the SAC-93 finding on the ground that "
            "`grep -n mediamtx.yml ops/deploy.sh` no longer returns nothing. It returns "
            "nothing again, so the retirement states something untrue"
        )
        assert "RETIRED" in block, (
            f"{AUDIT}: `grep -n mediamtx.yml ops/deploy.sh` returns {len(hits)} line(s) now, "
            "so the finding that says it returns nothing must carry a retirement"
        )
        assert "returns nothing" not in block, (
            f"{AUDIT}: the block still states in the present tense that the grep returns "
            "nothing, and it does not"
        )


#: The superseded SAC-91 figure. `docs/release-notes.md` retracts it in terms; `GATES.md`
#: carried it as a *correction* until SAC-100's re-review, which is worse than carrying it as
#: a claim. Wherever it still appears it must appear inside a retraction.
SAC91_RANGE = "between 2 and 7"
#: Any wording that tells a reader the range is not the answer.
_RETRACTED = re.compile(r"(?i)RETIRED|it is seven|the change was\s+\n?\s*wrong|figure is \*\*7\*\*")
#: Wording that actually names the figure as the corrected value, as opposed to only
#: disowning the range. A bare ``\bseven\b`` is NOT one of these, and that is the whole
#: point: `GATES.md`'s block opens on the quoted false claim's own headline — `* **"Seven
#: lost sacks"** in the pilot.` — so a word match anywhere in the block matched the headline
#: whatever the retraction underneath it said. Measured: with the bare alternative in place,
#: rewriting the retraction to disown the range and name no figure left all five green, and
#: only editing the headline as well turned it red. That is the same borrowed-from-neighbours
#: defect `_block` was written to kill, one scope further in — inside the block, not across
#: the document. Each alternative below is a *statement of the figure*.
_STATES_SEVEN = re.compile(r"(?i)\bit is seven\b|\bfigure is \*{0,2}(?:7|seven)\*{0,2}|\bis 7\b")
#: Every shipped document that has ever stated the pilot's SYSTEM-alert figure.
SAC91_DOCUMENTS = ["GATES.md", "docs/release-notes.md"]


class TestTheSac91FigureIsNotStatedAsARangeAnywhere:
    """Seven, not a range — at every site, not just the one that was corrected.

    SAC-100's fix commit corrected this figure in the audit and the release note and left
    `GATES.md` stating the range as the *corrected* value, under a heading about claims that
    were false. A figure corrected at one site and not another is the same defect as a figure
    never corrected: the reader who lands on the other site is told the wrong thing.
    """

    @pytest.mark.parametrize("relative", SAC91_DOCUMENTS)
    def test_the_range_only_ever_appears_inside_a_retraction(self, relative: str) -> None:
        text = _read(relative)
        for match in re.finditer(re.escape(SAC91_RANGE), text):
            block = _block(text, match)
            assert _RETRACTED.search(block), (
                f"{relative} states the SAC-91 figure as {SAC91_RANGE!r} with nothing in the "
                "same block saying it is seven. The range was the flattering answer and it "
                "was measured wrong; see docs/release-notes.md for the derivation."
            )

    @pytest.mark.parametrize("relative", SAC91_DOCUMENTS)
    def test_the_retraction_names_the_number_rather_than_only_disowning_the_range(
        self, relative: str
    ) -> None:
        """A block that says "wrong" and stops leaves the reader with no figure at all.

        Scoped to the block, not the document: `docs/release-notes.md` is 1,900 lines and
        matches `\\bseven\\b` 15 times, so a document-wide search here would pass whatever
        the retraction said.

        Scoped to the *wording* too, not just the block — see `_STATES_SEVEN`. Narrowing
        the search to one block was not enough for `GATES.md`, where the block is a bullet
        quoting the false claim in its own headline, so `seven` was in scope before the
        retraction started. Two rounds of the same defect: a match borrowed from
        neighbouring text, first across the document, then inside the block.
        """
        text = _read(relative)
        for match in re.finditer(re.escape(SAC91_RANGE), text):
            block = _block(text, match)
            assert _STATES_SEVEN.search(block), (
                f"{relative}: the block retracting {SAC91_RANGE!r} does not say what the "
                "figure is. Disowning a number is not correcting it."
            )

    def test_every_document_in_the_sweep_still_names_the_range(self) -> None:
        """The two tests above are `for` loops, so a document that stops naming the range
        silently stops being checked — per parameter, not just in bulk. `assert present`
        was not enough: removing the whole retraction from `docs/release-notes.md` left the
        `GATES.md` mention carrying the sweep and all five tests green. Measured.

        Reads through `_read` like every sibling, so a tree without the shipped documents
        skips. Reading them inside the comprehension and skipping afterwards raised
        `FileNotFoundError` instead — a tripwire that fails where it means to stand aside.
        """
        present = [relative for relative in SAC91_DOCUMENTS if SAC91_RANGE in _read(relative)]
        assert present == SAC91_DOCUMENTS, (
            f"{sorted(set(SAC91_DOCUMENTS) - set(present))} no longer name "
            f"{SAC91_RANGE!r}, so the checks above are loops over nothing for them. Either "
            "the range is genuinely gone from those documents — narrow SAC91_DOCUMENTS and "
            "say why — or the wording moved and the constant needs updating."
        )
