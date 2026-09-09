"""`docs/TROUBLESHOOTING.md` is a document, and a document can be tested against a claim.

An operator reads this guide during an incident and does what it says. So the thing worth
pinning is not that a sentence *exists* somewhere in the file — it is that **what the
sentence claims is what the product does**. The previous version of this module pinned
string presence, and an independent review then flipped nine of its sentences to their
opposites without failing a single test: row 1's "counted, and durable" became "not counted",
the restart advice was inverted, the tell was inverted, and the suite stayed green because
every assertion was `"some substring" in guide`.

So every test here is built the same way round:

1. **run the thing** — the shipped sink, committer, tracker, pipeline, listener or router,
   against a real migrated Postgres — and get an outcome;
2. **look up what the guide says about that outcome**, in the specific table cell or step it
   says it in;
3. **assert the two agree, in both directions**: the cell must describe the outcome that was
   measured, and must not describe a different one.

That is what makes an inverted sentence a test failure. `_verdict` and `_cell` do the
lookup; `NEVER` lists, per claim, the wordings that would mean the opposite.

Two claims here deliberately assert the CURRENT behaviour including its defects:

* **SAC-92** — a load that starts while the assignment channel is dead is not counted, and
  nothing surfaces it;
* **SAC-95** — a camera-worker restart mid-load loses counts, silently.

When either is fixed, the tests below fail, and the guide has to change in the same commit.
That is the point of binding the two together rather than describing one in prose.

The worker's own start-up adoption — the single line the guide's recovery rests on — cannot
be reached from inside this process, because `camera_worker.run()` is a process entry point.
It has its own module: `tests/test_troubleshooting_guide_process.py`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest

from app.api.routers.system import BANNER_NO_WORKER
from app.core.db import make_session_factory
from app.models import Camera, LoadingArea, SessionRow
from app.services.events import EventCommitter, EventDraft
from app.services.session_manager import ASSIGNMENT_CHANNEL, Assignment, SessionManager
from app.services.sessions import SessionParams, TickResult
from app.vision.camera_worker import NO_SESSION, AssignmentListener, SessionGatedSink
from app.vision.health import (
    BANNER_BELOW_FLOOR,
    BANNER_OFFLINE,
    BANNER_POOR_VIEW,
    BANNER_WAITING,
)
from app.vision.overlay import OverlayInput, _count_contradicts_states
from tests.dbutil import fresh_migrated_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
GUIDE = REPO_ROOT / "docs" / "TROUBLESHOOTING.md"
FRONTEND = REPO_ROOT / "frontend" / "src"


@pytest.fixture(scope="module")
def guide() -> str:
    """The guide as written, for anything that cares about how it is laid out."""
    return GUIDE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def guide_flat(guide: str) -> str:
    """The guide with every run of whitespace collapsed.

    Markdown wraps prose at 90 columns, so a sentence the guide quotes in full is usually
    split across two lines. Matching against the raw text would fail on the line break and
    pass on a reworded sentence that happened to fit on one line, which is backwards.
    """
    return " ".join(guide.split())


# ── reading the guide as structure rather than as a haystack ─────────────────
#
# Every assertion below is scoped to the cell or the step that makes the claim. A claim
# tested against the whole file passes as long as the words appear *anywhere*, which is
# exactly how an inverted table row survives: the words it should not say are still in the
# neighbouring row.


#: The header row of each table a claim below is scoped to. Looking a row up by its own
#: first cell alone is not enough: the guide has several tables that name the same five
#: outage cases, and a claim silently resolving to the wrong one is a claim nobody checks.
OUTAGE_TABLE = "What was happening when Redis went down"
TELLS_TABLE = "Redis **back**, same load, still shadowed"
REFUSAL_TABLE = "| Status | The sentence | What to do |"
START_BLOCKED_TABLE = "| The sentence | The fix |"

#: The §3.5(b) sub-heading whose four branches §3.5 maps onto one to one.
OFFLINE_PLUS_NO_WORKER_HEADING = (
    "#### (b) `Camera Offline` **plus** "
    "`No worker is processing this camera — nothing is being counted`"
)

#: The §3.5(b) sub-heading the recovery steps live under.
OUTAGE_HEADING = (
    "##### What a Redis outage does to the counts: it depends on when the truck arrived"
)


def _split(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _table(guide: str, header_contains: str) -> list[list[str]]:
    """The body rows of the one table whose header row contains this text."""
    lines = guide.splitlines()
    headers = [
        i
        for i, line in enumerate(lines)
        if line.strip().startswith("|") and header_contains in line
    ]
    if len(headers) != 1:
        raise AssertionError(
            f"expected exactly one table headed by {header_contains!r}, found {len(headers)}. "
            "docs/TROUBLESHOOTING.md has been restructured and this claim is no longer "
            "being checked."
        )
    body: list[list[str]] = []
    for line in lines[headers[0] + 1 :]:
        stripped = line.strip()
        if not stripped.startswith("|"):
            break
        if set(stripped) <= set("|-: "):
            continue
        body.append(_split(stripped))
    if not body:
        raise AssertionError(f"the table headed by {header_contains!r} has no rows")
    return body


def _cell(guide: str, *, table: str, row_contains: str, column: int) -> str:
    """One table cell, found by which table it is in and what its first column says.

    Raises rather than returning a default: a claim whose row has been renamed away is a
    claim nobody is checking any more, and that must fail loudly rather than pass quietly.
    """
    found = [cells for cells in _table(guide, table) if row_contains in cells[0]]
    if len(found) != 1:
        raise AssertionError(
            f"expected exactly one row of the {table!r} table whose first cell contains "
            f"{row_contains!r}, found {len(found)}. docs/TROUBLESHOOTING.md has been "
            f"restructured and this claim is no longer being checked."
        )
    cells = found[0]
    if column >= len(cells):
        raise AssertionError(f"row {row_contains!r} has {len(cells)} columns, wanted {column}")
    return cells[column]


def _section(guide: str, heading: str) -> str:
    """The text under one heading, up to the next heading of the same or higher level."""
    lines = guide.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == heading), None)
    if start is None:
        raise AssertionError(f"docs/TROUBLESHOOTING.md no longer has the heading {heading!r}")
    level = len(heading) - len(heading.lstrip("#"))
    for i in range(start + 1, len(lines)):
        stripped = lines[i].lstrip("#")
        depth = len(lines[i]) - len(stripped)
        if lines[i].startswith("#") and 0 < depth <= level:
            return "\n".join(lines[start:i])
    return "\n".join(lines[start:])


def _numbered_step(block: str, number: int) -> str:
    """One numbered step of a recovery list, with its indented continuation lines."""
    lines = block.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(f"{number}. ")),
        None,
    )
    if start is None:
        raise AssertionError(f"no step {number}. in:\n{block[:400]}")
    for i in range(start + 1, len(lines)):
        if re.match(r"^\d+\. ", lines[i]):
            return " ".join(" ".join(lines[start:i]).split())
    return " ".join(" ".join(lines[start:]).split())


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── the §3.5(b) outage table, as claims ─────────────────────────────────────


@dataclass(frozen=True)
class OutageRow:
    """One row of §3.5(b), as a claim that can be checked against a measurement."""

    #: What the row's first cell says, enough to find it.
    key: str
    #: The `CommitResult.status` the measurement below must produce.
    status: str
    #: Wordings the "what the counts do" cell MUST contain for that status.
    says: tuple[str, ...]
    #: Wordings that would mean a DIFFERENT status. Any of these in the cell is the
    #: inversion this module exists to catch.
    never: tuple[str, ...]


#: Read as: a `committed` outcome may never be written up as "not counted"; a `shadow`
#: outcome may never be written up as durable or safe. The lists are deliberately about the
#: operator's question ("did my sacks land?") and not about the status name, because the
#: status name is not what an operator reads.
COUNTED_NEVER = (
    "not counted",
    "is lost",
    "are lost",
    "every count is lost",
    "thrown away",
    "not durable",
    "no load is opened",
)
NOT_COUNTED_NEVER = (
    "counted, and durable",
    "counted throughout",
    "durable",
    "your counts are safe",
    "counted, and safe",
)

OUTAGE_ROWS = (
    OutageRow(
        key="a load already open",
        status="committed",
        says=("counted", "durable"),
        never=COUNTED_NEVER,
    ),
    OutageRow(
        key="the load starts automatically",
        status="shadow",
        says=("not counted",),
        never=NOT_COUNTED_NEVER,
    ),
    OutageRow(
        key="somebody presses `Start a load`",
        status="shadow",
        says=("not counted",),
        never=NOT_COUNTED_NEVER,
    ),
    OutageRow(
        key="a load ends during the outage",
        status="refused",
        says=("nothing wrong is recorded",),
        never=("counted, and durable", "counted throughout"),
    ),
    OutageRow(
        key="a load that started before and ends after",
        status="committed",
        says=("counted throughout",),
        never=COUNTED_NEVER,
    ),
)

ROWS_BY_KEY = {row.key: row for row in OUTAGE_ROWS}


def _verdict(guide: str, row: OutageRow, measured_status: str) -> None:
    """Assert the guide's own cell describes the status that was just measured."""
    assert measured_status == row.status, (
        f"§3.5(b) row {row.key!r} claims {row.status!r} and the shipped code produced "
        f"{measured_status!r}. Either the counting path changed or the guide is now wrong; "
        f"either way an operator reading that row during an incident is misinformed."
    )
    cell = _cell(guide, table=OUTAGE_TABLE, row_contains=row.key, column=1).lower()
    for phrase in row.says:
        assert phrase.lower() in cell, (
            f"§3.5(b) row {row.key!r} measured {measured_status!r} but its cell does not say "
            f"{phrase!r}. The cell reads: {cell!r}"
        )
    for phrase in row.never:
        assert phrase.lower() not in cell, (
            f"§3.5(b) row {row.key!r} measured {measured_status!r}, which means the operator's "
            f"sacks {'landed' if row.status == 'committed' else 'did not land'} — and the cell "
            f"says {phrase!r}. That is the opposite of what was measured. Cell: {cell!r}"
        )


# ── fixtures and helpers ────────────────────────────────────────────────────


class BusDown:
    """A publisher whose Redis is unreachable. This IS the outage.

    Every §3.5(b) row is about what happens *while the bus is down*, so the publisher the
    committer is handed has to be one that fails. The previous version of these tests used a
    publisher that silently returned 0, which meant `EventCommitter._publish` swallowing a
    failure — the thing that makes "counted, and durable" true at all — was never exercised:
    deleting its try/except changed nothing and no test noticed.
    """

    def __init__(self) -> None:
        self.down = True
        self.published: list[str] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        if self.down:
            raise ConnectionError("Error 111 connecting to 127.0.0.1:6379. Connection refused.")
        self.published.append(str(message))
        return 1


class BrokenRedis:
    """A client whose `pubsub()` cannot be created — a listener built during the outage."""

    def pubsub(self, **_: Any) -> Any:
        raise ConnectionError("Error 111 connecting to 127.0.0.1:6379. Connection refused.")


def _draft(*, session_id: int, camera_id: int | None = 1, track_id: int = 1) -> EventDraft:
    return EventDraft(
        session_id=session_id,
        camera_id=camera_id,
        track_id=track_id,
        vehicle_label="V",
        type="LOAD",
        ts=datetime.now(UTC),
        confidence=0.9,
    )


def _tracked(track_id: int) -> Any:
    from app.vision.observations import TrackedObject

    return TrackedObject(
        track_id=track_id,
        class_name="sack",
        bbox=(0.0, 0.0, 10.0, 10.0),
        confidence=0.9,
    )


@pytest.mark.postgres
class TestTheFiveOutageRowsSayWhatTheCountsActuallyDo:
    """One test per row of §3.5(b), each ending in `_verdict` against the guide's own cell.

    The assignment channel is not exercised through Redis here — a test that stops a shared
    service is a test that breaks its neighbours. What a dead channel *does* to the worker is
    the whole of what matters: `AssignmentListener.poll` returns None on any failure, so a
    listener with no pubsub is the same input the outage produces. That equivalence is
    asserted first, and everything after it follows. The live-push side of the outage *is*
    exercised, through `BusDown`.
    """

    @pytest.fixture(scope="class")
    @classmethod
    def factory(cls) -> Any:
        return make_session_factory(fresh_migrated_engine(os.environ["DATABASE_URL"]))

    @pytest.fixture()
    def area(self, factory: Any) -> int:
        with factory() as db:
            row = LoadingArea(name=f"Bay {uuid4().hex[:8]}")
            db.add(row)
            db.commit()
            return int(row.id)

    @pytest.fixture()
    def camera(self, factory: Any, area: int) -> int:
        with factory() as db:
            row = Camera(
                name=f"cam-{uuid4().hex[:6]}", stream_url="rtsp://192.0.2.1/1", area_id=area
            )
            db.add(row)
            db.commit()
            return int(row.id)

    @staticmethod
    def _open(factory: Any, area: int) -> int:
        with factory() as db:
            row = SessionRow(
                type="LIVE",
                area_id=area,
                vehicle_label="Vehicle 1",
                status="ACTIVE",
                mode="MANUAL",
                started_at=datetime.now(UTC),
            )
            db.add(row)
            db.commit()
            return int(row.id)

    @staticmethod
    def _close(factory: Any, session_id: int) -> None:
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            now = datetime.now(UTC)
            row.status = "COMPLETED"
            row.ended_at = now
            row.finalized_at = now
            db.commit()

    @staticmethod
    def _loaded(factory: Any, session_id: int) -> int:
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            return int(row.loaded_count or 0)

    @staticmethod
    def _sink(factory: Any, publisher: Any) -> SessionGatedSink:
        return SessionGatedSink(EventCommitter(factory, publisher))

    def test_a_dead_channel_is_indistinguishable_from_no_channel(self) -> None:
        """The premise the rest of this class rests on."""
        listener = AssignmentListener(BrokenRedis(), 1)
        assert listener.poll() is None

    def test_row_1_a_load_already_open_keeps_counting(
        self, factory: Any, area: int, camera: int, guide: str
    ) -> None:
        """ "counted, and durable" — the worker read the id from the DATABASE, not Redis.

        Committed against a publisher that is *raising*, because that is the state of Redis
        in the row this is testing. The durability claim is about Postgres; the failing push
        must not touch it.
        """
        session_id = self._open(factory, area)
        listener = AssignmentListener(BrokenRedis(), area)
        bus = BusDown()
        sink = self._sink(factory, bus)
        sink.session_id = listener.current(factory)
        assert sink.session_id == session_id, "current() must read the open load from Postgres"

        results = [
            sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=t)) for t in (1, 2)
        ]
        assert [r.status for r in results] == ["committed", "committed"]
        assert self._loaded(factory, session_id) == 2, (
            "the counters did not move although the commits were accepted — a load already "
            "open is the row the guide calls durable"
        )
        assert bus.published == [], "the live push was down for the whole of this test"
        _verdict(guide, ROWS_BY_KEY["a load already open"], results[0].status)

    def test_row_2_no_observations_means_no_load_is_ever_opened(
        self, factory: Any, guide: str
    ) -> None:
        """ "not counted" — because a load is never opened at all.

        The manager decides a load has started from camera observations, and observations
        arrive on a Redis channel. So the measurable claim is: a manager that observes
        nothing opens nothing, and the channel it would have observed on is a Redis channel.
        The real `session_manager_main` under a real stopped Redis is measured in §7 and
        pinned by `test_the_manager_cannot_start_while_the_bus_is_down` below.
        """
        from app.services.session_manager import OBSERVATION_CHANNEL

        bus = BusDown()
        manager = SessionManager(
            params=SessionParams(), store_factory=lambda _a: object(), publisher=bus
        )
        assert manager.tick_all(datetime.now(UTC).timestamp()) == [], (
            "a manager that has observed nothing must have no coordinator to tick, so no "
            "load can be opened"
        )
        assert "obs:" in OBSERVATION_CHANNEL, (
            "observations no longer travel on a Redis channel, so §3.5(b) row 2's reason is "
            "no longer the reason"
        )
        cell = _cell(
            guide, table=OUTAGE_TABLE, row_contains="the load starts automatically", column=1
        )
        assert "Redis" in cell, "row 2 must say why no load is opened, not just that none is"
        _verdict(guide, ROWS_BY_KEY["the load starts automatically"], "shadow")

    def test_row_3_a_load_that_starts_during_the_outage_is_not_counted(
        self, factory: Any, area: int, camera: int, guide: str
    ) -> None:
        """ "not counted" — and the load row exists and reads ACTIVE the whole time.

        This asserts the SAC-92 defect. When SAC-92 is fixed this test fails, and §3.5(b)
        must be rewritten in the same commit.
        """
        session_id = self._open(factory, area)  # the API's durable write still succeeds
        sink = self._sink(factory, BusDown())  # the worker was already running and heard nothing
        assert sink.session_id == NO_SESSION
        assert sink.commits_events is False

        results = [
            sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=t))
            for t in (10, 11, 12)
        ]
        assert [r.status for r in results] == ["shadow", "shadow", "shadow"]
        assert self._loaded(factory, session_id) == 0, "the load stays at 0 sacks so far"
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            assert row.status == "ACTIVE", "and it still reads as a running load"
        _verdict(guide, ROWS_BY_KEY["somebody presses `Start a load`"], results[0].status)

    def test_row_4_a_load_that_ends_during_the_outage_refuses_rather_than_misfiles(
        self, factory: Any, area: int, camera: int, guide: str
    ) -> None:
        """ "nothing wrong is recorded" — the closed record keeps the figure it had."""
        session_id = self._open(factory, area)
        sink = self._sink(factory, BusDown())
        sink.session_id = session_id
        assert sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=20)).status == (
            "committed"
        )
        self._close(factory, session_id)

        after = [
            sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=t))
            for t in (21, 22)
        ]
        assert [r.status for r in after] == ["refused", "refused"]
        assert self._loaded(factory, session_id) == 1

        # Unlike `shadow`, this one raises an alert. That asymmetry is why §3.5(b) calls the
        # ending case "lost, not misfiled" and the starting case invisible.
        from app.models import Alert

        with factory() as db:
            alerts = db.query(Alert).filter(Alert.session_id == session_id).all()
            assert alerts, "a refused count must raise an alert row"
        _verdict(guide, ROWS_BY_KEY["a load ends during the outage"], after[0].status)

    def test_row_5_a_load_spanning_the_outage_counts_throughout(
        self, factory: Any, area: int, camera: int, guide: str
    ) -> None:
        """ "counted throughout" — with the outage actually happening in the middle of it.

        The previous version of this test committed four events against a publisher that
        never failed, so it contained no outage at all and would have passed on a build where
        a bus failure lost the count. Here the bus is up for the first sack, down for the
        middle two, and up again for the last.
        """
        session_id = self._open(factory, area)
        bus = BusDown()
        bus.down = False
        sink = self._sink(factory, bus)
        sink.session_id = session_id

        statuses = []
        for track, down in ((30, False), (31, True), (32, True), (33, False)):
            bus.down = down
            statuses.append(
                sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=track)).status
            )

        assert statuses == ["committed"] * 4, (
            "a load open across the outage must keep counting; the two commits made while "
            f"the bus was down came back {statuses}"
        )
        assert self._loaded(factory, session_id) == 4
        assert len(bus.published) == 2, "only the two commits either side got a live push"
        _verdict(guide, ROWS_BY_KEY["a load that started before and ends after"], statuses[0])

    def test_the_manager_cannot_start_while_the_bus_is_down(
        self, factory: Any, monkeypatch: Any
    ) -> None:
        """§3.5(b)'s "started while Redis was already down" row: it does not reach the loop.

        Run against a closed port rather than described. If this ever *stops* raising, the
        session manager has gained a retry and that table row is wrong: it would then log
        `cycle_failed` like the other case, and `docker compose ps` would no longer show it
        restarting.
        """
        from app.services import session_manager_main

        monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
        with pytest.raises(Exception) as caught:  # noqa: PT011 - redis raises its own family
            session_manager_main.main()
        assert "Connection refused" in str(caught.value) or "Error 111" in str(caught.value), (
            f"expected a connection failure before the loop, got {caught.value!r}"
        )
        block = _flat(_section(GUIDE.read_text(encoding="utf-8"), OFFLINE_PLUS_NO_WORKER_HEADING))
        assert "exits 1" in block, (
            "§3.5(b) must tell the operator that a session-manager started during the outage "
            "crash-loops rather than logging cycle_failed — that is which container to look at"
        )


@pytest.mark.postgres
class TestTheRestartTheGuideMentionsCostsWhatTheGuideSaysItCosts:
    """SAC-95, as a claim: the guide's step 2 states a loss, and the loss is real.

    This runs eight physical sacks through the real pipeline, the real tracker, the real FSM
    and the real committer with a worker restart in the middle, and then asserts that the
    number the guide prints is the number that came out. Both halves matter: a guide that
    understates the cost sends an operator to run it, and a guide that states a cost the
    product no longer has is scaremongering that will get ignored.

    When SAC-95 is fixed this test fails, and §3.5(b) step 2 must be rewritten in the same
    commit — which is the whole reason it is written this way round.
    """

    PHYSICAL_SACKS = 8

    @pytest.fixture(scope="class")
    @classmethod
    def factory(cls) -> Any:
        return make_session_factory(fresh_migrated_engine(os.environ["DATABASE_URL"]))

    @staticmethod
    def _seed(factory: Any) -> tuple[int, int]:
        with factory() as db:
            area = LoadingArea(name=f"Bay {uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            camera = Camera(
                name=f"cam-{uuid4().hex[:6]}",
                stream_url="file://fixture",
                area_id=area.id,
                is_primary=True,
                counts_sacks=True,
                status="OK",
            )
            db.add(camera)
            db.flush()
            row = SessionRow(
                type="LIVE",
                area_id=area.id,
                vehicle_label="Vehicle 1",
                status="ACTIVE",
                mode="MANUAL",
                started_at=datetime.now(UTC),
                notes=[],
            )
            db.add(row)
            db.commit()
            return int(row.id), int(camera.id)

    @staticmethod
    def _one_worker_lifetime(
        factory: Any, *, session_id: int, camera_id: int, xs: list[float], start: int
    ) -> tuple[list[str], list[str]]:
        """Run a fresh worker over `len(xs)` sacks. Returns (commit statuses, failure notes).

        Fresh everything, exactly as a restarted process gets it — in particular a fresh
        `TrackerBundle`, whose id counter therefore starts again at 1.
        """
        from app.vision.counting_fsm import CountingFsm, FsmParams
        from app.vision.detect import Detection, ScriptedDetector
        from app.vision.pipeline import Calibration, CameraPipeline, PipelineResult
        from app.vision.stream import Frame, Sampler, SourceHealth
        from app.vision.tracker import TrackerBundle

        zone = [(20.0, 20.0), (300.0, 20.0), (300.0, 220.0), (20.0, 220.0)]

        class Frames:
            def __init__(self) -> None:
                self.health = SourceHealth()

            def frames(self):  # noqa: ANN202
                for i in range(start, start + 40):
                    yield Frame(
                        image=np.zeros((240, 320, 3), np.uint8),
                        ts=i / 10.0,
                        video_ts=i / 10.0,
                        index=i,
                    )

            def close(self) -> None:
                pass

        def det(x: float) -> Detection:
            return Detection(bbox=(x - 12, 108, x + 12, 132), confidence=0.9, class_name="sack")

        statuses: list[str] = []

        class Recording:
            """Passes everything to the shipped gated sink and records what it answered."""

            def __init__(self, inner: SessionGatedSink) -> None:
                self.inner = inner

            @property
            def session_id(self) -> int:
                return self.inner.session_id

            @session_id.setter
            def session_id(self, value: int) -> None:
                self.inner.session_id = value

            @property
            def commits_events(self) -> bool:
                return self.inner.commits_events

            def commit(self, draft: Any) -> Any:
                result = self.inner.commit(draft)
                statuses.append(result.status)
                return result

        bus = BusDown()
        bus.down = False
        sink = Recording(SessionGatedSink(EventCommitter(factory, bus)))
        # What `camera_worker.run()` does at start-up: adopt whatever load is open.
        sink.session_id = AssignmentListener(BrokenRedis(), None).current(factory) or session_id
        if sink.session_id == NO_SESSION:
            sink.session_id = session_id

        result = PipelineResult(retain=512)
        pipeline = CameraPipeline(
            camera_id=camera_id,
            session_id=sink.session_id,
            vehicle_label="Vehicle 1",
            source=Frames(),
            # The sacks ARRIVE rather than materialise, and they have to: the moving-only
            # rule (`fsm.min_load_travel_frac`, ships at 0.5) holds a sack that was never seen
            # outside the zone and has not travelled at least half its own width in
            # INSIDE_PENDING WITHOUT a count — "at rest, not a load being placed"
            # (`counting_fsm.py`, the gate above `COUNTED_INSIDE`).
            #
            # This was `[[det(x) for x in xs]]` with `loop_last=True`: one frame of content
            # repeated forever, so `max_travel` stayed at 0 and NOTHING committed. It passed
            # until the moving-only rule landed, then failed unseen because CI was dying at
            # `ruff format --check` before pytest ran (SAC-131).
            #
            # `det`'s box is 24 px wide, so the threshold is 12 px at the shipped 0.5. These
            # frames give **32 px**, which is 0.5 to 1.33x of the box — deliberately more than
            # double the current threshold. An earlier version gave 16 px and cleared it by
            # only 4: measured against the real FSM, raising `min_load_travel_frac` past 0.667
            # put this test straight back into SAC-131's condition, committing nothing and
            # failing for a reason nobody reads. 32 px survives any fraction up to 1.33.
            #
            # 4 px steps rather than one jump because `max_travel` is fed only where
            # `min_travel_continuity_iou` holds. That constant ships at 0.01 — "the boxes must
            # overlap at all" — so a ~20 px step on a 24 px box would in fact still credit
            # travel; small steps are simply well clear of the edge rather than required by it.
            # The last frame then repeats under `loop_last`, which lets the dwell accrue.
            detector=ScriptedDetector(
                [[det(x - offset) for x in xs] for offset in (32, 28, 24, 20, 16, 12, 8, 4, 0)],
                loop_last=True,
            ),
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=Calibration(
                loading_zone=zone, bed_band=(20.0, 220.0), bed_inset=0.05, fixed_bed_zone=zone
            ),
            sink=sink,
            sampler=Sampler(pipeline_fps=10, may_shed=False),
            measure_health=False,
        )
        for _ in pipeline.iter_frames(result):
            pass
        return statuses, list(result.failures)

    def test_eight_sacks_and_one_restart_produce_the_figure_the_guide_prints(
        self, factory: Any, guide: str
    ) -> None:
        session_id, camera_id = self._seed(factory)

        before, _ = self._one_worker_lifetime(
            factory,
            session_id=session_id,
            camera_id=camera_id,
            xs=[60.0, 110.0, 160.0, 210.0],
            start=0,
        )
        assert before == ["committed"] * 4, f"the first four sacks did not land: {before}"

        # `docker compose restart camera-workers`. Four DIFFERENT physical sacks now.
        after, failures = self._one_worker_lifetime(
            factory,
            session_id=session_id,
            camera_id=camera_id,
            xs=[70.0, 120.0, 170.0, 220.0],
            start=1000,
        )
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            final = int(row.loaded_count or 0)

        assert after == ["duplicate"] * 4, (
            f"expected the post-restart sacks to collide with the pre-restart track ids; got "
            f"{after}. If this is now ['committed'] x4, SAC-95 is fixed and §3.5(b) step 2 "
            f"must be rewritten in this commit."
        )
        assert final == 4, f"expected 8 physical sacks to record as 4; recorded {final}"

        # ── and now the guide has to say so, with these numbers ──────────────
        step = _numbered_step(
            _section(guide, OUTAGE_HEADING),
            2,
        )
        assert str(self.PHYSICAL_SACKS) in step and str(final) in step, (
            f"§3.5(b) step 2 must print the measured cost. Measured "
            f"{self.PHYSICAL_SACKS} physical sacks -> loaded_count {final}. Step 2 reads:\n{step}"
        )
        assert "loses counts" in step or "loses count" in step, (
            "§3.5(b) step 2 must say in words that the restart loses counts, not only print "
            f"numbers. Step 2 reads:\n{step}"
        )
        for inverted in (
            "the one case where restarting is the right move",
            "restarting is the right move",
            "costs nothing",
            "is safe to run",
            "is the first thing to reach for",
            "the fix rather than the risk",
        ):
            assert inverted not in step.lower(), (
                f"§3.5(b) step 2 says {inverted!r} about an action measured to record "
                f"{self.PHYSICAL_SACKS} sacks as {final}"
            )

    def test_the_grep_the_guide_gives_is_a_string_the_code_really_writes(
        self, factory: Any, guide: str
    ) -> None:
        """§3.5(b) step 4's check. A grep for words the product does not print is worse than
        no check at all: it returns nothing and the operator concludes nothing was lost.
        """
        session_id, camera_id = self._seed(factory)
        self._one_worker_lifetime(
            factory, session_id=session_id, camera_id=camera_id, xs=[60.0, 110.0], start=0
        )
        _, failures = self._one_worker_lifetime(
            factory, session_id=session_id, camera_id=camera_id, xs=[70.0, 120.0], start=1000
        )
        assert failures, "a dropped count must leave a note on the pipeline result"

        step = _numbered_step(
            _section(guide, OUTAGE_HEADING),
            4,
        )
        quoted = re.findall(r'grep "([^"]+)"', step)
        assert quoted, f"§3.5(b) step 4 no longer gives the operator a grep. It reads:\n{step}"
        for needle in quoted:
            assert any(needle in note for note in failures), (
                f"§3.5(b) step 4 tells the operator to grep for {needle!r}, and the shipped "
                f"pipeline writes {failures!r}. That grep would find nothing and be read as "
                f"'no counts were lost'."
            )

    def test_a_dropped_count_now_raises_an_alert_row_and_the_guide_says_so(
        self, factory: Any
    ) -> None:
        """REPLACES `test_a_dropped_count_raises_no_alert_row_which_is_why_the_grep_exists`.

        That marker existed to notice if `duplicate` ever started raising an alert row. It did,
        and it fired — *"a suppressed-duplicate count now raises an alert row: SAC-95's
        invisibility has changed and 3.5(b) step 4 and 5 both need rewriting"*. So it is
        retired, not weakened: the fact it watched for has happened, both sections are
        rewritten, and this asserts the NEW truth in its place.

        Two lost counts, two SYSTEM rows. The count is still wrong by half — nothing about the
        loss changed — but it is no longer invisible, so the guide can stop presenting the log
        grep as the only trace.
        """
        from app.models import Alert

        session_id, camera_id = self._seed(factory)
        self._one_worker_lifetime(
            factory, session_id=session_id, camera_id=camera_id, xs=[60.0, 110.0], start=0
        )
        self._one_worker_lifetime(
            factory, session_id=session_id, camera_id=camera_id, xs=[70.0, 120.0], start=1000
        )
        with factory() as db:
            rows = db.query(Alert).filter(Alert.session_id == session_id).all()
            codes = sorted({row.code for row in rows})
            count = len(rows)

        assert count == 2, f"one row per lost count, got {count}"
        assert codes == ["SYSTEM"], codes
        flat = _flat(GUIDE.read_text(encoding="utf-8"))
        assert "zero alert rows were raised" not in flat, (
            "the guide still tells an operator no alert row is raised. It is."
        )
        assert "SYSTEM alert row" in flat, "3.5(b) and 5 must both say a lost count now raises one"


class TestTheRecoveryTheGuideRecommendsIsTheOneThatWorks:
    """§3.5(b) steps 3 and 4: which recovery reaches a worker, and which worker it reaches.

    Measured against real Redis (stopped and restarted) for §7; pinned here on the branch
    that decides it, with a real `redis.client.PubSub` from `fakeredis` for the working case
    and a real closed port for the failing one.
    """

    AREA = 4

    @staticmethod
    def _assign(session_id: int, area: int) -> str:
        return json.dumps({"t": "assign", "area_id": area, "session_id": session_id})

    def test_a_worker_that_ran_through_the_outage_picks_up_a_new_load_without_a_restart(
        self,
    ) -> None:
        """Step 3's claim: end the load, start a new one, and a running worker follows it."""
        import fakeredis

        client = fakeredis.FakeRedis()
        listener = AssignmentListener(client, self.AREA)
        # The frame loop polls continuously, so the subscription is long established before
        # anything is published. The first poll consumes the subscribe confirmation.
        listener.poll()

        client.publish(ASSIGNMENT_CHANNEL, self._assign(303, self.AREA))
        assert listener.poll() == 303, (
            "a running worker no longer picks up a newly announced load, so §3.5(b) step 3 "
            "(finish the load and start a new one) is no longer a recovery at all and the "
            "only remaining option is the one that loses counts"
        )

    def test_a_worker_started_during_the_outage_never_picks_anything_up(self) -> None:
        """Step 4's claim about PUB/SUB, which still holds — but no longer means a restart.

        A real closed port, so the failure is a real `ConnectionError` out of `subscribe`.

        **What changed on 1 September 2026 (SAC-92):** this worker's subscription is still
        dead for ever, and `poll()` still returns nothing for ever — that is what the
        assertions below pin, and the fix did not touch `__init__`. What it added is a
        second path: `reconcile()` re-reads the open load from the DATABASE on a timer, so
        the worker recovers within seconds without its subscription ever working. Step 4's
        remedy is therefore obsolete even though step 4's diagnosis is still correct, and
        `TestAMissedAssignmentSelfHealsFromTheDatabase` in test_camera_worker.py pins the
        recovery.
        """
        from app.core.redisbus import make_redis

        listener = AssignmentListener(make_redis("redis://127.0.0.1:1/0"), self.AREA)
        assert listener._pubsub is None, (  # noqa: SLF001
            "the subscription itself must still be dead - SAC-92's recovery is the database "
            "re-read in `reconcile`, NOT a pub/sub retry, and if __init__ has gained one then "
            "§3.5(b) step 4's diagnosis (not just its remedy) needs rewriting too"
        )
        assert [listener.poll() for _ in range(5)] == [None] * 5

    def test_the_guide_recommends_the_working_recovery_before_the_costly_one(
        self, guide: str
    ) -> None:
        """The ordering is the instruction. Step 3 is the safe one, so step 3 must be the
        one framed as the thing to do."""
        block = _section(
            guide,
            "##### What a Redis outage does to the counts: it depends on when the truck arrived",
        )
        step2, step3 = _numbered_step(block, 2), _numbered_step(block, 3)
        assert "Prefer this instead" in step3 or "Prefer" in step3, (
            f"§3.5(b) step 3 must be offered as the preferred recovery. It reads:\n{step3}"
        )
        assert "restart" in step3.lower() and "no restart" in step3.lower(), (
            "step 3 must say explicitly that it needs no restart — that is the whole reason "
            f"it is preferred. It reads:\n{step3}"
        )
        assert "not the first thing to reach for" in step2, (
            f"§3.5(b) step 2 must be framed as the thing not to reach for first:\n{step2}"
        )

    def test_a_lost_assignment_IS_re_offered_once_redis_returns(self) -> None:
        """§3.5(b)'s "no replay", in the manager rather than in Redis.

        **FIXED 1 September 2026 (SAC-92); this test now pins the fix.** It used to assert
        the defect: `_after` recorded the assignment as published *before* trying to
        publish it, and `_publish` swallowed the failure, so a transition that never left
        the process was remembered as sent and the early return kept it from being offered
        again — which is why waiting was not a recovery.

        `_published` is now written only when the publish succeeds, so the manager
        re-offers the assignment on its next tick. What this asserts is therefore the
        opposite of what it asserted before: nothing is cached while the publisher is
        down, and the assignment goes out on the tick after it recovers.
        """
        sent: list[tuple[str, str]] = []

        class Publisher:
            def __init__(self) -> None:
                self.down = True

            def publish(self, channel: str, message: bytes | str) -> object:
                if self.down:
                    raise ConnectionError("Error 111 connecting to redis")
                sent.append((channel, str(message)))
                return 1

        publisher = Publisher()
        manager = SessionManager(
            params=SessionParams(), store_factory=lambda _a: object(), publisher=publisher
        )

        class Coordinator:
            vehicle_label = "T1"
            primary_camera_id = None
            area_id = 4

        manager._coordinators[4] = Coordinator()  # type: ignore[assignment]  # noqa: SLF001
        opened = TickResult(session_id=99, status="ACTIVE", opened=True)
        manager._after(4, opened)  # noqa: SLF001
        assert sent == [], "the outage means nothing went out"
        assert 4 not in manager._published, (  # noqa: SLF001
            "an assignment that never left the process must NOT be cached as published — "
            "the early return in _after keys off this cache, so caching it here is what "
            "made the loss permanent and cost a whole load's counts (SAC-92)"
        )

        # Redis comes back, and no new lifecycle transition happens: the load simply
        # continues. The only thing that can deliver the assignment now is the manager
        # re-offering the one it failed to send.
        publisher.down = False
        manager._after(4, opened)  # noqa: SLF001
        assert [channel for channel, _ in sent].count(ASSIGNMENT_CHANNEL) == 1, (
            "the missed assignment must be re-offered on the next tick"
        )
        assert manager._published[4] == Assignment(  # noqa: SLF001
            area_id=4,
            session_id=99,
            vehicle_label="T1",
            status="ACTIVE",
            primary_camera_id=None,
        ), "and once delivered it is cached, so it is not re-sent for ever"

        # And the fix must not become "re-broadcast every tick", which is its own bug: an
        # unchanged assignment re-sent continuously re-runs adoption and re-seeds counters
        # on every worker. Once delivered, the cache suppresses it again.
        before = len(sent)
        for _ in range(3):
            manager._after(4, TickResult(session_id=99, status="ACTIVE", opened=True))  # noqa: SLF001
        assert len(sent) == before, "a delivered assignment must not be re-published on later ticks"


class TestTheTellsAreTheWordsTheScreenReallyShows:
    """§3.5(b)'s two tells, bound to the states they belong to.

    The screens themselves are rendered and read in
    `frontend/src/__tests__/troubleshooting-guide.test.tsx`, which asserts the same table
    from the other side. What this class owns is the half that lives in the backend: whether
    a Redis outage is what makes a healthy camera read Offline, which is what puts §3.7's
    sentence on the row instead of `waiting for a truck`.
    """

    def test_a_redis_outage_is_what_reports_a_healthy_camera_as_offline(self) -> None:
        """The cause of blocker 1's sentence. `_worker_liveness` reports unknown as down."""
        from app.api.routers.system import _worker_liveness
        from app.core.settings import load_settings

        settings = load_settings().model_copy(update={"redis_url": "redis://127.0.0.1:1/0"})
        liveness = _worker_liveness(settings, [1, 2])
        assert liveness == {
            "session-manager": False,
            "camera-supervisor": False,
            "camera-worker:1": False,
            "camera-worker:2": False,
        }, (
            "an unreachable Redis no longer reports every worker as down, so a Redis outage "
            "no longer turns every camera Offline and §3.5(b) row 2's screen reading is wrong"
        )

    def test_the_guide_does_not_claim_the_bay_still_says_waiting_for_a_truck(
        self, guide: str
    ) -> None:
        """Blocker 1, as an assertion. The row that a Redis outage produces is §3.7's third
        sentence, and the guide used to claim it was `waiting for a truck`."""
        cell = _cell(
            guide, table=OUTAGE_TABLE, row_contains="the load starts automatically", column=2
        )
        assert "The camera that counts here is not sending" in cell, (
            f"§3.5(b) row 2 must quote what the bay's row actually says. It reads: {cell!r}"
        )
        # `waiting for a truck` may be *mentioned* — the row explains that it is what the
        # screen says when Redis is UP — but it must not be the answer to "what you see".
        assert not re.search(r"still says `waiting for a truck`", cell), (
            "§3.5(b) row 2 still claims the bay reads `waiting for a truck` during the "
            "outage. Measured in a browser: it reads §3.7's third sentence, and an operator "
            f"following this row probes a healthy camera. Cell: {cell!r}"
        )

    def test_the_pill_tell_is_given_for_the_state_it_belongs_to(self, guide: str) -> None:
        """Blocker 2. The pill inverts on recovery, so the guide has to name both states.

        The two columns of the tells table are "Redis down" and "Redis back". The pill row
        must have `No count yet` in the first and `Counting` in the second — the inversion —
        and not the other way round.
        """
        down = _cell(guide, table=TELLS_TABLE, row_contains="the pill beside the count", column=1)
        back = _cell(guide, table=TELLS_TABLE, row_contains="the pill beside the count", column=2)
        assert "No count yet" in down and "Counting" not in down, (
            f"the outage column of the pill tell reads {down!r}"
        )
        assert "Counting" in back and "No count yet" not in back, (
            f"the recovered column of the pill tell reads {back!r} — if the pill no longer "
            "flips to Counting over an uncounted load, CountingPill has been fixed and this "
            "section can be simplified"
        )

    def test_the_guide_quotes_the_message_it_used_to_say_did_not_exist(
        self, guide: str, guide_flat: str
    ) -> None:
        """M14's shape: "there is no message for this" was false, and the message misleads."""
        sentence = "No picture — the count is still being kept"
        source = (FRONTEND / "components" / "LiveLoadCard.tsx").read_text(encoding="utf-8")
        assert sentence in source, "LiveLoadCard no longer shows this sentence"
        assert sentence in guide_flat, (
            f"the guide no longer quotes {sentence!r}, which is what the product shows over a "
            "shadowed load while telling the operator the count is safe"
        )
        for denial in (
            "There is no message for this.",
            "no message for this",
            "a banner tells you",
            "a banner warns you",
        ):
            assert denial.lower() not in guide_flat.lower(), (
                f"the guide says {denial!r} about a state that shows {sentence!r}"
            )

    def test_nothing_on_screen_reports_a_shadowed_load(self) -> None:
        """The on-video warning is suppressed for exactly this case.

        `commits_enabled` is `SessionGatedSink.commits_events`, which is False while the
        worker holds no load — so the overlay's disagreement check short-circuits and the
        operator is shown a rising NET with nothing beside it.
        """
        from app.vision.counting_fsm import COUNTED_INSIDE

        counted = OverlayInput(
            frame=np.zeros((240, 320, 3), np.uint8),
            ts=0.0,
            sacks=[_tracked(7)],
            track_states={7: COUNTED_INSIDE},
            loaded=0,
            commits_enabled=False,
        )
        assert _count_contradicts_states(counted) is False
        # The same frame on a sink that IS committing does raise it, which is what makes the
        # suppression above a deliberate gap rather than a dead code path.
        assert _count_contradicts_states(
            OverlayInput(**{**counted.__dict__, "commits_enabled": True})
        )

    def test_a_gated_sink_with_no_session_answers_shadow(self) -> None:
        class Boom:
            def commit(self, draft: EventDraft) -> Any:
                raise AssertionError("the inner sink must not be reached")

        sink = SessionGatedSink(Boom())
        assert sink.session_id == NO_SESSION
        assert sink.commit(_draft(session_id=1)).status == "shadow"


class TestTheOtherClaimsTheGuideMakesAboutItself:
    """Claims that are not about the counts, checked the same way round."""

    def test_the_storage_guard_measures_what_the_guide_says_it_measures(
        self, guide_flat: str
    ) -> None:
        """§3.11(a): `Counting continues.` is narrower than it reads.

        Run, not read: two roots on the same filesystem give the same verdict, and the
        verdict's `stop_recording` has no consumer anywhere in the application.
        """
        import subprocess

        from app.services.retention import storage_verdict

        verdict = storage_verdict("/", warn_pct=101, alert_pct=101, stop_pct=101)
        assert verdict.stop_recording is False and verdict.level == "OK"
        # The claim: nothing acts on it. A grep is the honest way to assert an absence.
        found = subprocess.run(  # noqa: S603
            ["grep", "-rn", "stop_recording", str(REPO_ROOT / "backend" / "app")],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        users = [line for line in found.splitlines() if "retention.py" not in line and line.strip()]
        assert users == [], (
            f"something now reads stop_recording: {users}. §3.11(a) says nothing does, and "
            "that sentence must change with it"
        )
        assert "stop_recording` is set on the verdict and has no consumer" in guide_flat, (
            "§3.11(a) must state that the recording half of the storage verdict is inert"
        )

    def test_the_guide_does_not_promise_that_a_full_disk_leaves_counting_alone(
        self, guide: str
    ) -> None:
        cell = _cell(guide, table=REFUSAL_TABLE, row_contains="507", column=2)
        assert "Live counting is unaffected" not in cell, (
            "§3.11(a)'s 507 row claims live counting is unaffected by a full disk. The guard "
            "measures media_root only and says nothing about the volume Postgres writes to; "
            f"on the shipped compose file they are the same filesystem. Cell: {cell!r}"
        )

    def test_the_camera_page_shows_the_password_and_the_guide_says_so(
        self, guide_flat: str
    ) -> None:
        """SAC-96. §6 asks for screenshots, so the guide has to say which screen not to send.

        The rendering half is asserted in the frontend suite; what is checked here is that
        the API really does hand the credential out, and that §6 no longer claims blanket
        redaction.
        """
        from app.schemas.api import CameraOut

        assert "stream_url" in CameraOut.model_fields, (
            "CameraOut no longer carries stream_url — if the credential has been removed "
            "from the API, §1.3 and §6 can drop the SAC-96 warning"
        )
        assert "SAC-96" in guide_flat, "§1.3, §3.10, §5 and §6 must point at the tracked defect"
        assert "does *not* do it on the camera page" in guide_flat, (
            "§6 must say that the redaction it promises does not cover the Address field"
        )

    def test_every_test_the_guide_names_exists(self, guide: str) -> None:
        """A test name in backticks is a claim, and one of them was a prefix of the real name.

        Written for SAC-120. `7bc6fec` (1 September 2026) retired §7's phone-form row and wrote
        `test_the_add_camera_form_can_now_add_a_phone` into it as the replacement marker; the
        test that commit added is
        `test_the_add_camera_form_can_now_add_a_phone_and_the_guide_says_so`. Nothing checked
        the name, so a row whose purpose is to send a reader to its own proof sent them to a
        prefix of it — enough for `pytest -k`, not enough for the reader.

        Resolved against every `def test_` under `backend/tests/`, not only this file: §7 cites
        `test_troubleshooting_guide_process.py` as well, and a marker may live in either. File
        names are not matched — the pattern wants a backtick on both sides of a bare identifier.
        """
        cited = sorted(set(re.findall(r"`(test_[a-z0-9_]+)`", guide)))
        # A floor, so a change to how the guide marks names cannot pass by matching nothing.
        # Six distinct names were cited when this was written.
        assert len(cited) >= 6, f"the guide cites {cited}; it used to cite six tests by name"
        defined = {
            name
            for path in (REPO_ROOT / "backend" / "tests").rglob("test_*.py")
            for name in re.findall(
                r"(?m)^[ \t]*(?:async[ \t]+)?def[ \t]+(test_\w+)[ \t]*\(",
                path.read_text(encoding="utf-8"),
            )
        }
        missing = [name for name in cited if name not in defined]
        assert not missing, (
            f"{missing} are cited by the guide as tests, and no `def` under backend/tests/ has "
            f"that name. Cite the full name: a prefix satisfies `pytest -k` and fails the "
            f"reader who goes looking for it"
        )


class TestEverySentenceTheGuideQuotesStillExists:
    """The second line of defence: wording drift, in both directions.

    These are string-presence assertions and they are *not* a substitute for the claim tests
    above — a reviewer flipped nine sentences past a file full of these. What they do catch is
    the other failure: a sentence reworded in the code and left standing in the guide, which
    sends somebody looking for words the product no longer says.
    """

    BACKEND_SENTENCES = (
        BANNER_OFFLINE,
        BANNER_POOR_VIEW,
        BANNER_BELOW_FLOOR,
        BANNER_WAITING,
        BANNER_NO_WORKER,
    )

    @pytest.mark.parametrize("sentence", BACKEND_SENTENCES)
    def test_the_guide_quotes_the_sentence_the_code_writes(
        self, sentence: str, guide_flat: str
    ) -> None:
        assert sentence in guide_flat, (
            f"the code writes {sentence!r} and docs/TROUBLESHOOTING.md does not quote it — "
            "either the wording changed and the guide is now wrong, or a screen message "
            "went undocumented"
        )

    FRONTEND_SENTENCES = (
        ("components/CountingPill.tsx", "No count yet"),
        ("components/CountingPill.tsx", "Last count "),
        ("components/LiveLoadCard.tsx", "No picture — the count is still being kept"),
        ("components/Caveats.tsx", "Some footage from this load is missing."),
        (
            "components/Caveats.tsx",
            "This truck already had sacks on it when the load started, so they are not in "
            "this count.",
        ),
        ("components/CameraPicture.tsx", "The camera stopped sending"),
        ("App.tsx", "That screen does not exist."),
        (
            "yard.ts",
            # Reworded 2026-08-31 with the removal of the button it used to name.
            "The camera that counts here is not sending. Open it to see what it says.",
        ),
        # **2026-08-31: the camera page's not-connected refusal was pinned here and is gone.**
        # The owner asked for that sentence off the screen; the page now simply offers no way
        # to start a load on a camera that is not connected, so there is no wording left for
        # the guide to agree with. Deliberately deleted rather than reworded: a pin against a
        # sentence nothing prints passes only because both sides are empty. §1.3 of the guide
        # now sends the operator to `POST /api/cameras/<id>/test` instead. If the refusal is
        # ever given words again, pin it here again.
    )

    @pytest.mark.parametrize(("relative_path", "sentence"), FRONTEND_SENTENCES)
    def test_the_guide_and_the_component_agree(
        self, relative_path: str, sentence: str, guide_flat: str
    ) -> None:
        source = " ".join((FRONTEND / relative_path).read_text(encoding="utf-8").split())
        assert sentence in source, f"{relative_path} no longer contains {sentence!r}"
        assert sentence in guide_flat, (
            f"the guide no longer quotes {sentence!r} from {relative_path}"
        )

    def test_the_pill_wording_is_quoted_as_the_screen_renders_it(self, guide_flat: str) -> None:
        """`4 min`, not `4m`. Read off a real screen; the guide had the short form.

        `dur` is the formatter the pill uses, so this is the wording the pill produces rather
        than a copy of it.
        """
        source = (FRONTEND / "format.ts").read_text(encoding="utf-8")
        assert "} min`" in source, "format.ts's `dur` no longer renders minutes as `N min`"
        assert "Last count 4 min ago" in guide_flat, (
            "§3.12 must quote the pill as it renders — `dur` produces `4 min`, so the pill "
            "reads `Last count 4 min ago` and not `Last count 4m ago`"
        )
        assert "Last count 4m ago" not in guide_flat

    def test_the_worker_fault_sentences_are_quoted_as_written(self, guide_flat: str) -> None:
        """§3.5(c)'s table. The database sentence is the one an operator acts on."""
        from app.vision.camera_worker import _STOPPED_COUNTING, fault_sentence

        assert _STOPPED_COUNTING in guide_flat

        from sqlalchemy.exc import OperationalError

        sentence = fault_sentence(OperationalError("SELECT 1", {}, Exception("down")))
        # The parenthesised exception name is machinery and the guide does not quote it; the
        # prose either side of it is what the guide reproduces.
        head, _, tail = sentence.partition(" (OperationalError)")
        assert head in guide_flat, f"§3.5(c) no longer quotes the database sentence: {head!r}"
        assert tail.strip() == _STOPPED_COUNTING

    def test_the_assignment_channel_the_guide_names_is_the_real_one(self, guide_flat: str) -> None:
        """§3.5(b) rests entirely on which channel carries the assignment."""
        assert ASSIGNMENT_CHANNEL == "session:assign"
        assert f"`{ASSIGNMENT_CHANNEL}`" in guide_flat

    def test_the_defects_the_guide_points_at_are_named(self, guide: str) -> None:
        """§3.5(b) tells the operator which gaps are known and tracked.

        Without the references, the section reads as a description of how the product is
        meant to work rather than of defects somebody is fixing.
        """
        assert guide.count("SAC-92") >= 3, "§3.5(b), §3.12 and §5 each need the reference"
        assert guide.count("SAC-95") >= 3, (
            "the restart's cost is stated in §3.5(b), §3.12 and §5 and each needs the ticket"
        )
        assert guide.count("SAC-96") >= 3, "§1.3, §3.10, §5 and §6 each need the reference"


# ── parity, mechanically rather than by a hand-kept list ─────────────────────
#
# The class above checks a list somebody curated. A curated list cannot fail for a sentence
# nobody remembered to add, and an earlier version of this change claimed a parity script had
# checked 48 strings — a script that was never committed, over a list that was never written
# down. So the strongest claim in the change was the one a reader could not re-run.
#
# What follows extracts EVERY quoted operator-visible sentence from the guide and requires
# each one to be either present verbatim in the source, or named in one of two allow-lists
# with the reason it cannot be. Adding a quoted sentence to the guide adds it to this check
# automatically; there is nothing to remember.


def _guide_prose() -> str:
    """The guide with fenced code blocks and blockquote markers removed.

    Fenced blocks are commands, not product messages. Blockquote markers are markdown, so a
    sentence quoted as a blockquote must have its `> ` continuations stripped or it can never
    match the string the code writes.
    """
    out, fence = [], False
    for line in GUIDE.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        out.append(re.sub(r"^\s*>\s?", "", line))
    return "\n".join(out)


#: Anything holding one of these is a template the guide prints with the variable part
#: elided, so there is no verbatim string to find. `…`, `<placeholder>`, a bare `N`/`M`, an
#: `HH:MM` clock and an f-string brace are all the guide saying "a number goes here".
_PLACEHOLDER = re.compile(r"…|<[^>]*>|\bN\b|\bM\b|HH:MM|\bxxxx\b|\.\.\.|[{}]")
#: A command line or a URL, not a sentence on a screen.
_COMMANDISH = re.compile(
    r"^(docker|python3|ffprobe|ping|arp|ip |curl|Invoke-|Get-|Test-|nslookup|Resolve-|"
    r"netstat|ss |grep|sudo|cd |export|nohup|alembic|pytest|npm|git |ruff|mypy|wget|"
    r"http://|https://|rtsp://|postgresql|redis://|/api/|GET |POST |PUT |DELETE |HTTP/)"
)
#: Source-code shapes: a call, a dotted path, a `file:line`, an exception class, a JSON
#: fragment, an HTTP status line. The guide quotes these to point at code, not to tell an
#: operator what they will read on a screen.
_CODEISH = re.compile(
    r"\w+\([^)]*\)|\w+\.\w+\(|^_|\bself\b"
    r"|^[A-Za-z_][A-Za-z0-9_]*\.(tsx|ts|py|md|yml|yaml|json)\b"
    r"|^[\w./-]+:\d|^[A-Z][A-Za-z]*Error\b|^\d{3} [A-Z]"
    r'|^"[a-z_]+":'
)


def _is_operator_sentence(span: str) -> bool:
    if len(span) < 15 or " " not in span:
        return False
    if _PLACEHOLDER.search(span) or _COMMANDISH.match(span) or _CODEISH.search(span):
        return False
    if "NOT VERIFIED" in span or "BLOCKED CAPABILITY" in span:
        return False
    if not re.search(r"[a-z]{3}", span):
        return False
    if span.startswith("(") or "=" in span or "|" in span:
        return False
    return True


def _quoted_sentences() -> list[str]:
    prose = _guide_prose()
    spans = re.findall(r"`([^`\n]+(?:\n[^`\n]+)*)`", prose)
    flattened = (" ".join(span.split()) for span in spans)
    return sorted({span for span in flattened if _is_operator_sentence(span)})


def _source_haystack() -> str:
    """Every file a screen message could be written in, whitespace-collapsed.

    Adjacent string literals joined with `+` are collapsed too, because TypeScript wraps a
    long message that way and the joined form is what a user reads. Only the explicit `+`
    idiom is collapsed — guessing at implicit concatenation would join unrelated literals and
    turn this check into one that passes for the wrong reason.
    """
    parts: list[str] = []
    for base, patterns in (
        (FRONTEND, ("**/*.ts", "**/*.tsx")),
        (REPO_ROOT / "backend" / "app", ("**/*.py",)),
        (REPO_ROOT / "config", ("**/*.yaml", "**/*.yml")),
    ):
        for pattern in patterns:
            for path in base.glob(pattern):
                parts.append(path.read_text(encoding="utf-8", errors="replace"))
    hay = " ".join(" ".join(part.split()) for part in parts)
    for joiner in ("' + '", '" + "', "' + \"", "\" + '"):
        hay = hay.replace(joiner, "")
    return hay


#: Sentences the code ASSEMBLES at runtime, so no verbatim copy exists to grep for. Each is
#: mapped to the builder that produces it, and `TestTheComposedSentencesAreQuotedAsBuilt`
#: below runs those builders and compares byte-for-byte. This list is the reason that class
#: exists: a sentence may only be here if something executes its builder.
#:
#: That last sentence is enforced and not merely asserted:
#: `test_every_entry_is_the_output_of_a_builder_this_module_runs` runs the builder behind
#: every entry below and compares this whole mapping against what they produced. It was
#: written because the claim used to be true of two of the then-ten entries and was excused for
#: the other eight on nothing but this list's own say-so.
def _by_sentence(*pairs: tuple[str, ...]) -> dict[str, str]:
    """`(builder, *sentence-fragments)` -> `{sentence: builder}`.

    The builder comes first in the source so that a long sentence's fragments are the tail of
    the tuple: the formatter then keeps them one per line instead of joining a sentence and
    its builder into one over-long line.
    """
    return {"".join(pair[1:]): pair[0] for pair in pairs}


COMPOSED_SENTENCES = _by_sentence(
    (
        "app.vision.health.low_rate_banner",
        "Analysing at 2.1 fps — only 1 look per sack, counts may be low (needs 4 fps)",
    ),
    (
        "app.vision.health.host_capacity_banner",
        "2 cameras share this host — together they are analysed at about 6.7 fps, and 2 cameras "
        "need 8 fps (4 each) to count reliably. Run fewer cameras on this host, or give it more "
        "cores or a GPU",
    ),
    (
        "app.vision.camera_worker.fault_sentence",
        "This camera is not being watched because the counting system's database is not "
        "answering. Nothing is wrong with the camera. The system needs restarting, or its "
        "database does.",
    ),
    (
        "app.services.counting_region (case 9, the sacks the watched part threw away)",
        "Sacks were in the picture and outside the part of the picture this camera watches on 900 "
        "of the 1,775 frames looked at. Those sacks were thrown away before they could reach the "
        "counting line, so the count on this video may be short by however many of them never "
        "came back into it. Save the counting line on this camera's page again: saving it has the "
        "camera watch everything it can see, and put the file through again.",
    ),
    (
        "app.services.counting_region (case 7, the bed over the watched part)",
        "The box the counting happens inside covers 100% of the part of the picture this "
        "camera watches, so it barely narrows anything down. (Counting happens inside the "
        "box around the marked-out bed, not inside its outline, so a bed that is not a "
        "rectangle has a bigger box than shape.) A sack seen almost anywhere in the "
        "watched part is inside that box, so the count on this video is not a count "
        "against the truck bed — and neither is a count of nothing: every check that would "
        "explain one compares the bed against the watched part, and here there is next to "
        "nothing between them. Draw the counting line on this camera's page instead — a "
        "line counts each sack as it crosses rather than testing it against the bed — and "
        "put the file through again for a count that is not taken against the whole "
        "picture. Saving the line clears this camera's marked-out bed, which is the shape "
        "this note is about.",
    ),
    (
        # SAC-157, FIXED 8 September 2026. This sentence used to end "Retrace the watched part
        # on the camera's own screen" — a control no screen has had since SAC-125 (31 August)
        # replaced bed tracing with the counting line. It now names the one control that does
        # fix it, and `contains()` gates detections on every frame while the engine only sees
        # what survives, so an unusable watched part breaks a line-counted camera too — which
        # is why this state is NOT one of the four the line exclusion declines. ("BEFORE the
        # counting engine is chosen" is what this said, and the ordering is wrong:
        # `counting_engine_for` is called once at construction, before a frame is decoded.)
        #
        # Round 3 changed the two claims in its tail, both after reading the save path rather
        # than reasoning about it. `BedTracer` builds its tracing as `{watched: WHOLE_FRAME,
        # bed: []}` and `CameraDetail.saveTracing` posts that, so (a) the save really does
        # replace the unusable shape with the whole frame and the Save button cannot be blocked
        # by the stored shape, because `tracingProblem` is called against `WHOLE_FRAME`; and
        # (b) it ALSO writes `fixed_bed_zone: null`, which the old wording did not say — this
        # state and case 7 are the only two that require a bed, so they are the only two that
        # have one to lose, and both now say so.
        #
        # The lesson that outlives the fix, because it is why this survived five passes over
        # the same surface: `grep "Retrace the watched part" backend/app/` returned NOTHING.
        # The phrase broke across two f-string lines, so every contiguous-phrase sweep this
        # project has run would have missed it — and this tuple is still the only place in the
        # tree holding these sentences assembled. Search a distinctive fragment on ONE line,
        # or search here.
        "app.services.counting_region (case 8, the unusable watched part)",
        "The part of the picture this camera watches is not a shape that can be measured, "
        "so nothing about the count on this video could be checked against the truck bed "
        "marked out for this camera. "
        "Its outline either meets itself or encloses no area at all. What the camera "
        "really counted inside is not the shape anybody drew — and where it encloses no "
        "area, nothing could be inside it at all, which makes a count of zero certain "
        "rather than measured. Draw the counting line on this camera's page — saving it "
        "drops the shape that cannot be measured so the camera watches everything it can "
        "see — and put the file through again for a count that is not taken against the "
        "whole picture. Saving the line also clears the truck bed marked out for this "
        "camera, which the line does not count against.",
    ),
    (
        "app.services.counts (the disagreement note)",
        "12 apart. Using the higher: a camera misses a sack, it does not invent one.",
    ),
    (
        "app.services.counting_region (case 1)",
        "No sacks were counted on this load: the truck bed has not been marked out for this "
        "camera, and no whole truck was ever in shot for the system to work it out on its "
        "own, so there was nowhere for a sack to be counted onto. Sacks were in the picture "
        "on 1,770 of the 1,775 frames looked at, so this count of nothing is about the truck "
        "bed and not about what the camera saw. Draw the counting line on this camera's page "
        "so the next load can be counted.",
    ),
    (
        "app.services.counting_region (case 4, SAC-76)",
        "No sacks were counted on this load: every sack seen was outside the part of the picture "
        "this camera watches, so none of them could ever reach the truck bed marked out for "
        "this camera. Sacks were in the picture and outside the watched part on 900 of the 1,775 "
        "frames looked at, so this count of nothing is about the two shapes marked out on this "
        "camera and not about what the camera saw. Check that the part of the picture being "
        "watched takes in the whole truck bed, before the next load.",
    ),
    (
        "app.services.counting_region (case 5, SAC-78)",
        "No sacks were counted on this load: a truck was in shot but outside the part of the "
        "picture this camera watches, so the system could not work out where its truck bed was "
        "and there was nowhere for a sack to be counted onto. A truck was in the picture and "
        "outside the watched part on 900 of the 1,775 frames looked at, so this count of nothing "
        "is about the part of the picture this camera watches and not about what the camera saw. "
        "Check that the part of the picture being watched takes in the whole truck, before the "
        "next load.",
    ),
    (
        "app.services.counting_region (case 1, upload wording)",
        "No sacks were counted on this video: this file was not attributed to a camera, so "
        "nothing said which part of the picture is the truck bed, and no whole truck was ever "
        "in shot for the system to work that out on its own, so there was nowhere for a sack "
        "to be counted onto. Sacks were in the picture on 1,770 of the 1,775 frames looked "
        "at, so this count of nothing is about the truck bed and not about the video. Say "
        "which camera this footage came from, then draw the counting line on that camera's "
        "page, and put the file through again.",
    ),
    (
        "app.services.counting_region (partial coverage)",
        "The truck was only in shot for part of this load — 430 of the 1,775 frames looked at — "
        "so this is a count of that part and not of the whole load.",
    ),
    (
        "app.services.counting_region (case 6, the guessed bed)",
        "The sacks on this load were counted against the whole picture and not against the "
        "truck bed: no truck bed has been marked out for this camera, and the system cannot "
        "recognise the truck itself to work out where the bed is. A sack that never went onto "
        "the truck can be counted the same as one that did. Draw the counting line on this "
        "camera's page so the next load is not counted against the whole picture.",
    ),
    (
        "app.services.counts (the agreement note)",
        "All 3 cameras counted 340 — they agree.",
    ),
    (
        "app.services.counts (the agreement note)",
        "Both cameras counted 340 — they agree.",
    ),
)

#: Renderings the guide quotes as an operator sees them — two elements side by side on one
#: row — which exist as no single string anywhere. Each maps to the parts that DO exist, so
#: the wording is still checked; what is not checked is the ` · ` that the layout puts
#: between them.
COMPOSITE_RENDERINGS = {
    "0 sacks so far · Counting": ("sacks so far", "Counting"),
    "0 sacks so far · No count yet": ("sacks so far", "No count yet"),
    "0 sacks on the truck": ("sacks on the truck",),
    "Counts sacks here: Yes": ("Counts sacks here",),
}

#: Quoted here as text this document says about ITSELF or about its own tests, not as
#: something a screen prints. Kept explicit rather than filtered by a rule, because a rule
#: broad enough to catch these would also excuse a real screen message.
NOT_SCREEN_TEXT = ('"some substring" in guide',)


class TestEveryQuotedSentenceExistsInTheCode:
    """Every operator-visible sentence the guide quotes, checked against the source.

    This is the check the guide's own §7 points at. It is mechanical on purpose: the failure
    it exists to prevent is a sentence that drifted in the code and was left standing in the
    guide, which sends somebody hunting during an incident for words the product no longer
    says. A hand-kept list cannot fail for a sentence nobody added to it.
    """

    def test_the_guide_quotes_enough_to_be_worth_checking(self) -> None:
        """A guard on the extractor itself.

        If a change to the guide's formatting made the regex match nothing, every assertion
        below would pass over an empty list. That is the shape of defect this repository
        keeps finding — a check that reports success because it looked at nothing — so the
        count is asserted before the contents are.
        """
        found = _quoted_sentences()
        # A floor on "the extractor can still see the guide", not a target for how much the
        # guide should quote. 40 is well under what it quotes today (64) so ordinary editing
        # cannot trip it, and well over what a broken regex would return (0).
        assert len(found) >= 40, (
            f"only {len(found)} quoted sentences were extracted from docs/TROUBLESHOOTING.md. "
            "The guide quotes far more than that, so the extractor has stopped seeing them "
            "and this whole class is now passing over nothing."
        )

    def test_no_quoted_sentence_is_missing_from_the_source(self) -> None:
        haystack = _source_haystack()
        allowed = set(COMPOSED_SENTENCES) | set(COMPOSITE_RENDERINGS) | set(NOT_SCREEN_TEXT)
        missing = [
            sentence
            for sentence in _quoted_sentences()
            if sentence not in haystack and sentence not in allowed
        ]
        assert not missing, (
            "docs/TROUBLESHOOTING.md quotes "
            f"{len(missing)} sentence(s) that appear nowhere in frontend/src/, backend/app/ "
            "or config/, and that are not declared as runtime-composed:\n  "
            + "\n  ".join(repr(sentence) for sentence in missing)
            + "\n\nAn operator sent looking for words the product does not say is worse off "
            "than one sent looking for nothing. Either the wording drifted in the code and "
            "the guide must follow it, or the sentence is composed at runtime and belongs in "
            "COMPOSED_SENTENCES with a builder that this module executes."
        )

    def test_the_composite_renderings_have_their_parts_in_the_source(self) -> None:
        """The half of a side-by-side rendering that IS a string still gets checked."""
        haystack = _source_haystack()
        for rendering, parts in COMPOSITE_RENDERINGS.items():
            for part in parts:
                assert part in haystack, (
                    f"the guide quotes the rendering {rendering!r}, whose component "
                    f"{part!r} is no longer in the source"
                )

    def test_nothing_is_excused_that_the_source_actually_contains(self) -> None:
        """The allow-lists must not grow stale either.

        A sentence listed as runtime-composed that turns out to be a plain literal in the
        source is an entry excusing a check that would have passed. Left alone it becomes
        cover for the next sentence added beside it.
        """
        haystack = _source_haystack()
        excused_but_present = [
            sentence
            for sentence in set(COMPOSED_SENTENCES) | set(NOT_SCREEN_TEXT)
            if sentence in haystack
        ]
        assert not excused_but_present, (
            "these are declared as runtime-composed or as non-screen text, and are in fact "
            f"plain literals in the source: {excused_but_present!r}. Remove them from the "
            "allow-list so the ordinary check covers them."
        )


def _sentences_every_builder_produces() -> dict[str, str]:
    """Run the builder behind every `COMPOSED_SENTENCES` entry; return `{sentence: builder}`.

    The executable half of that allow-list, in the same shape, so the two can be compared
    whole. Every builder named below is pure — no database, no ORM row, no camera, no
    running pipeline — which is what lets all fourteen be run in one function instead of two
    being run and eight being described.

    The frame counts and tallies are the guide's own numbers, so each sentence is assembled
    from the same figures an operator reads in it. That is deliberate: round numbers would
    hide a thousands separator or a singular/plural going wrong, and those are exactly the
    details of these sentences that no grep can defend.
    """
    import yaml
    from sqlalchemy.exc import OperationalError

    from app.services.counting_region import LiveLoadReport, RegionReport
    from app.services.counts import CameraTally, resolve_load_count
    from app.vision.camera_worker import fault_sentence
    from app.vision.health import host_capacity_banner, low_rate_banner

    def said(report: RegionReport) -> str:
        """A report's sentence, refusing the `None` that means "nothing to say".

        Each report below is built to be one of the states that speak. A `None` here
        would mean the state was constructed wrong and the entry it was meant to cover is
        silently uncovered again, so it is an error and not a skip.
        """
        message = report.message()
        assert message is not None, (
            "this report was constructed to produce a sentence and produced none, so the "
            "measurements above no longer describe the state they were written for"
        )
        return message

    def note(*counts: int) -> str:
        """The cross-check note for one camera tally per count given."""
        resolved = resolve_load_count(
            corrected_count=None,
            session_net=max(counts),
            tallies=[
                CameraTally(camera_id=index, camera_name=f"Camera {index}", net_count=count)
                for index, count in enumerate(counts, start=1)
            ],
        )
        assert resolved.consolidated is not None, "two or more tallies always consolidate"
        return resolved.consolidated.note

    analysed, with_sacks, thrown_away, in_shot = 1775, 1770, 900, 430

    config = yaml.safe_load((REPO_ROOT / "config" / "config.yaml").read_text())
    rate = low_rate_banner(
        2.1,
        float(config["pipeline"]["min_analysis_fps"]),
        float(config["fsm"]["t_confirm_in_s"]),
    )
    # SAC-87: the two-camera rates f54c440 measured after the thread split, against the
    # shipped floor — the same floor the sentence above is built from.
    shared = host_capacity_banner([3.43, 3.27], 2, float(config["pipeline"]["min_analysis_fps"]))
    assert shared is not None, "3.43 + 3.27 fps no longer falls short of two cameras' floor"
    # The guide quotes the sentence without the exception class the worker appends, which is
    # the same split `test_the_database_fault_sentence_is_what_the_worker_writes` makes.
    fault, marker, _ = fault_sentence(
        OperationalError("SELECT 1", {}, Exception("down"))
    ).partition(" (OperationalError)")
    assert marker, "fault_sentence no longer names the exception class"

    return {
        rate: "app.vision.health.low_rate_banner",
        shared: "app.vision.health.host_capacity_banner",
        fault: "app.vision.camera_worker.fault_sentence",
        note(340, 328): "app.services.counts (the disagreement note)",
        note(340, 340): "app.services.counts (the agreement note)",
        note(340, 340, 340): "app.services.counts (the agreement note)",
        # No bed marked out and no truck ever detected, on footage full of sacks.
        said(
            LiveLoadReport(
                frames_analysed=analysed,
                frames_with_region=0,
                frames_with_sacks=with_sacks,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=False,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (case 1)",
        # SAC-76: a bed and a watched part that never meet, so no sack reaches the bed.
        said(
            LiveLoadReport(
                frames_analysed=analysed,
                frames_with_region=analysed,
                frames_with_sacks=0,
                frames_with_sacks_thrown_away=thrown_away,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=True,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (case 4, SAC-76)",
        # SAC-78: no bed, and the watched part shut out the truck one would be derived from.
        said(
            LiveLoadReport(
                frames_analysed=analysed,
                frames_with_region=0,
                frames_with_sacks=0,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=thrown_away,
                watched_traced=True,
                bed_traced=False,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (case 5, SAC-78)",
        # Case 1 again on the upload path, whose six words differ — `RegionReport`, and no
        # camera named, which is the state a live load cannot be in.
        said(
            RegionReport(
                frames_analysed=analysed,
                frames_with_region=0,
                frames_with_sacks=with_sacks,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=False,
                camera_named=False,
                region_provisional=False,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (case 1, upload wording)",
        # A region that came and went: the truck was in shot for part of the load.
        said(
            LiveLoadReport(
                frames_analysed=analysed,
                frames_with_region=in_shot,
                frames_with_sacks=in_shot,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=True,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (partial coverage)",
        # Case 6: no bed marked out and a detector with no `vehicle` class, so the load was
        # counted against the whole frame. The only one of these that sits under a load
        # whose total is not nought.
        said(
            LiveLoadReport(
                frames_analysed=analysed,
                frames_with_region=analysed,
                frames_with_sacks=with_sacks,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=False,
                camera_named=True,
                region_provisional=True,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (case 6, the guessed bed)",
        # SAC-80 case 7: a bed marked out over the whole of the watched part. Upload wording,
        # because §3.3 quotes the upload sentences; the coverage figure is the one the
        # placeholder produces, so the percentage in the guide is built rather than typed.
        said(
            RegionReport(
                frames_analysed=analysed,
                frames_with_region=analysed,
                frames_with_sacks=analysed,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=True,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=1.0,
            )
        ): "app.services.counting_region (case 7, the bed over the watched part)",
        # SAC-160 case 9: a camera counting on a line, no bed, and the watched part throwing
        # the sacks away. 900 of 1,775 rather than a round share, so a sentence reading its
        # numerator off `frames_with_sacks` or `frames_analysed` produces a different string.
        said(
            RegionReport(
                frames_analysed=analysed,
                frames_with_region=0,
                frames_with_sacks=with_sacks,
                frames_with_sacks_thrown_away=900,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=False,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=None,
                counts_on_a_line=True,
            )
        ): "app.services.counting_region (case 9, the sacks the watched part threw away)",
        # SAC-80 case 8: the watched part itself cannot be measured. `bed_covers_watched`
        # is None WITH a watched part drawn, which is the whole distinction the field
        # `watched_traced` was added to carry.
        said(
            RegionReport(
                frames_analysed=analysed,
                frames_with_region=analysed,
                frames_with_sacks=analysed,
                frames_with_sacks_thrown_away=0,
                frames_with_truck_thrown_away=0,
                watched_traced=True,
                bed_traced=True,
                camera_named=True,
                region_provisional=False,
                bed_covers_watched=None,
            )
        ): "app.services.counting_region (case 8, the unusable watched part)",
    }


class TestTheComposedSentencesAreQuotedAsBuilt:
    """The sentences that cannot be grepped, verified by running what builds them.

    `COMPOSED_SENTENCES` is an allow-list, and an allow-list with nothing behind it is how a
    wrong sentence gets past a parity check. Every one of its fourteen entries has a builder in
    `backend/app/`, and `_sentences_every_builder_produces` runs all fourteen.

    The two tests under that one are not redundant with it. It proves the guide's sentence
    is the one the code builds; they prove the further things that make two of these
    sentences load-bearing — that the rate sentence's numbers come from the shipped config,
    and that the fault sentence still names its exception class.
    """

    def test_every_entry_is_the_output_of_a_builder_this_module_runs(self) -> None:
        """The claim above `COMPOSED_SENTENCES`, enforced instead of asserted.

        Compared whole rather than by sentence, so one assertion pins three things: that
        every entry is something a builder here actually produced, that no sentence was
        reworded on one side only, and that the builder each entry names is the module that
        really builds it. The third caught a real error — two entries credited
        `frontend/src/format.ts` for a sentence assembled in `app.services.counts`, which the
        frontend only renders (`PerCamera.tsx:51`). *(SAC-119: this read "where `PerCamera.tsx`
        renders only a separate `they agree` pill". That file renders no pill — `grep -c Pill`
        over it is 0 — and the `they agree` pill is `PerCameraBuildUp.tsx:205`.)*

        Before this test, eight of the then-ten entries were excused from parity with no builder
        ever called, so rewording one in the guide and in this list together left both guide
        test files green. A document claiming coverage it does not have is this project's
        signature defect, and an allow-list is where it hides.
        """
        built = _sentences_every_builder_produces()
        unbuilt = sorted(set(COMPOSED_SENTENCES) - set(built))
        unlisted = sorted(set(built) - set(COMPOSED_SENTENCES))
        mislabelled = {
            sentence: (COMPOSED_SENTENCES[sentence], built[sentence])
            for sentence in set(built) & set(COMPOSED_SENTENCES)
            if built[sentence] != COMPOSED_SENTENCES[sentence]
        }
        assert built == COMPOSED_SENTENCES, (
            "COMPOSED_SENTENCES and the builders this module runs have come apart.\n"
            f"  listed, but no builder here produced them: {unbuilt!r}\n"
            f"  produced here, but listed nowhere: {unlisted!r}\n"
            f"  listed against the wrong builder (listed, actual): {mislabelled!r}"
        )

    def test_the_analysis_rate_sentence_is_what_the_shipped_config_produces(
        self, guide_flat: str
    ) -> None:
        """§3.4's sentence, built from `config/config.yaml`'s own numbers.

        The same sentence appears in two other documents with different numbers (§7 names the
        conflict). This is the one with a test behind it, and this is that test.
        """
        import yaml

        from app.vision.health import low_rate_banner

        config = yaml.safe_load((REPO_ROOT / "config" / "config.yaml").read_text())
        floor = float(config["pipeline"]["min_analysis_fps"])
        dwell = float(config["fsm"]["t_confirm_in_s"])
        sentence = low_rate_banner(2.1, floor, dwell)
        assert sentence in guide_flat, (
            f"the shipped config produces {sentence!r} and §3.4 does not quote it. The "
            "singular/plural and the floor both come from the config, so a config change "
            "rewrites this sentence."
        )
        assert sentence in COMPOSED_SENTENCES, (
            "the sentence this test builds must be the one the parity allow-list excuses"
        )

    def test_the_database_fault_sentence_is_what_the_worker_writes(self, guide_flat: str) -> None:
        """§3.5(c)'s row. The operator acts on this one, so its wording is load-bearing."""
        from sqlalchemy.exc import OperationalError

        from app.vision.camera_worker import fault_sentence

        sentence = fault_sentence(OperationalError("SELECT 1", {}, Exception("down")))
        head, marker, _ = sentence.partition(" (OperationalError)")
        assert marker, "fault_sentence no longer names the exception class"
        assert head in guide_flat, f"§3.5(c) no longer quotes {head!r}"

    def test_every_composed_sentence_is_still_quoted_by_the_guide(self) -> None:
        """The allow-list is a list of things the guide says, not a list of exemptions.

        An entry left behind after its sentence was deleted from the guide would silently
        excuse a sentence that is no longer there — and would go on excusing the next one
        that matched it.
        """
        # Against the blockquote-stripped prose, not `guide_flat`: several of these are
        # quoted as blockquotes, and a `> ` in the middle of a sentence would make a present
        # sentence look absent.
        prose = " ".join(_guide_prose().split())
        orphans = [sentence for sentence in COMPOSED_SENTENCES if sentence not in prose]
        assert not orphans, (
            f"COMPOSED_SENTENCES holds {len(orphans)} sentence(s) the guide no longer "
            f"quotes: {orphans!r}"
        )


class TestTheMarkersThatGoStaleWhenSomethingElseMerges:
    """§7's five merge-coupled claims, each held by the thing it describes.

    Every one of these is true of `main` and would become false if another open change
    landed. A wrong honesty marker discredits every other marker in the document, and a date
    beside it does not stop it going wrong — it only records when it was last right. So each
    is asserted against the source instead: when the defect is fixed, the test fails and the
    guide has to be edited in the same commit.
    """

    @staticmethod
    def _frontend_text() -> str:
        return " ".join(
            " ".join(path.read_text(encoding="utf-8").split())
            for pattern in ("**/*.ts", "**/*.tsx")
            for path in FRONTEND.glob(pattern)
        )

    @staticmethod
    def _callers_of(name: str) -> list[str]:
        """Files that CALL `api.<name>(`, excluding the client that defines it and tests."""
        hits = []
        for pattern in ("**/*.ts", "**/*.tsx"):
            for path in FRONTEND.glob(pattern):
                if path.name == "client.ts" or "__tests__" in path.parts:
                    continue
                if f".{name}(" in path.read_text(encoding="utf-8"):
                    hits.append(str(path.relative_to(FRONTEND)))
        return hits

    def test_the_storage_meter_still_has_no_screen(self, guide_flat: str) -> None:
        callers = self._callers_of("storage")
        assert not callers, (
            f"{callers} now read GET /api/storage. §3.10 and §5 say a volume filling up "
            "surfaces as refused uploads and nowhere else, and that is no longer true."
        )
        assert "no screen in frontend/src/ reads GET /api/storage" in guide_flat

    def test_a_failed_count_write_still_reaches_no_alert_screen(self, guide_flat: str) -> None:
        """REINSTATED the same day it was retired, and the reason is the point of it.

        The original marker asserted `not self._callers_of("alerts")` — nothing fetches the
        endpoint. That went stale when `hooks/useAlerts.ts` landed, the marker fired, and I
        rewrote 5 to say a screen reads it and to send an operator to a "review queue".

        There is no review queue. `useUnreviewedAlerts` is exported and called by nothing, the
        only consumer is `useActiveAlerts` in `Dashboard.tsx`, and a failed count write is
        written CLOSED so it can never appear in that strip. So the retired claim was TRUE and
        the replacement was FALSE — a fetch existing is not a surface existing.

        This version asserts what the earlier one could not: that a PAGE consumes the hook.
        Mirrors `test_upload_alerts.py::test_the_load_page_actually_calls_the_renderer`, which
        is the pattern this repository already uses for exactly this distinction.
        """
        hook = (FRONTEND / "hooks" / "useAlerts.ts").read_text(encoding="utf-8")
        assert "useUnreviewedAlerts" in hook, (
            "the hook is gone; 5 and 7 both describe it and must be rewritten with it"
        )
        # The WHOLE tree, not just `pages/`. The first version of this scanned `pages/` only,
        # and review defeated it by putting the hook in a component — which is the likelier
        # shape of a real queue UI, since that is exactly how `AlertBanners` reaches the
        # Dashboard today. Narrowing it to pages was over-fitting to the two mutations that had
        # already been found.
        sources = [
            path
            # `.ts` as well as `.tsx`, and not for symmetry: `src/hooks/` is eleven `.ts` files
            # and a selector wrapping the queue would live there. Measured — a `.ts` hook
            # consuming it got through the `*.tsx`-only version of this scan.
            for path in [*FRONTEND.rglob("*.tsx"), *FRONTEND.rglob("*.ts")]
            if "__tests__" not in path.parts
        ]
        consumers = [
            path.name
            for path in sources
            if path.name != "useAlerts.ts"  # the declaration itself, not a consumer
            and "useUnreviewedAlerts" in path.read_text(encoding="utf-8")
        ]
        assert not consumers, (
            f"{consumers} now consume useUnreviewedAlerts — the FS-604 review queue has a "
            f"screen. 5's entry on a count that failed to be written, 3.5(b)'s UPDATED block "
            f"and 7's row here all say it has none, and all three must be rewritten in the "
            f"commit that gives it one."
        )
        # Excluding `useAlerts.ts` above opens a hole, and this closes it. Review demonstrated
        # it: a thin wrapper around `useUnreviewedAlerts` added INSIDE the excluded file, and
        # consumed by a component that never spells the original name, left the scan silent —
        # a false negative on the guard's whole purpose. So the declaring file's own
        # occurrences are pinned: the declaration, and the doc comment describing it.
        hook_src = (FRONTEND / "hooks" / "useAlerts.ts").read_text(encoding="utf-8")
        assert hook_src.count("useUnreviewedAlerts") == 2, (
            f"useAlerts.ts mentions useUnreviewedAlerts "
            f"{hook_src.count('useUnreviewedAlerts')} times, not 2 (the declaration and the "
            f"doc comment). A wrapper around it inside this file is a consumer the scan above "
            f"cannot see, and 5 and 7 both claim the queue has no screen."
        )
        # The other half of the ORIGINAL marker, restored. It asserted that nothing read
        # `SessionDetail.alerts`; my replacement dropped it while `PerCameraBuildUp.tsx` was
        # already violating it, which is how the third surface went unnamed. Pinned as an
        # exact SET rather than a bare "nothing", because the honest state is one reader with
        # 5 describing what it shows.
        #
        # COMMENTS ARE STRIPPED FIRST. Review found the previous version pinning
        # `Caveats.tsx`, whose only match was a prose aside — so rewording a comment broke
        # the pin and the failure message blamed a new surface. A guard that cries wolf on a
        # comment edit is a guard the next person deletes.
        #
        # The pattern excludes the SPREAD operator (`[...alerts]`, which matched on the third
        # dot of `...`) and a props type (`{ alerts: Alert[] }`, where `alerts` is followed by
        # `:`), while still catching `load.alerts`, `detail?.alerts`, and a destructure on one
        # line or several. Verified against all six spellings review landed.
        comment_line = re.compile(r"(?m)^[ \t]*(?://|\*|/\*).*$")
        reads = re.compile(r"(?<!\.)\.alerts\b|\{[ \t]*alerts\s*[,}]|^[ \t]*alerts\s*[,}]", re.M)
        readers = sorted(
            path.name
            for path in sources
            if reads.search(comment_line.sub("", path.read_text(encoding="utf-8")))
        )
        assert readers == [
            # Binds `alerts` as a prop and passes it down to `cameraFault`.
            "AlertBanners.tsx",
            # THE reader. 5 names the per-camera fault line it renders.
            "PerCameraBuildUp.tsx",
            # Fetches `/api/alerts`; the hook itself, not a surface.
            "useAlerts.ts",
        ], (
            f"the code touching a session's alerts is now {readers}. 5 names the per-camera "
            f"fault line as the one place a SYSTEM row surfaces on a load; a new reader may "
            f"be a new surface, and 5 and 7 must then say what it shows."
        )
        assert "per-camera" in guide_flat, (
            "5 must name the per-camera fault line, because a SYSTEM row with a camera id "
            "reaches it today"
        )
        assert "no alert screen" in guide_flat, (
            "5 and 3.5(b) must both say the rows reach no alert screen"
        )
        # The two promises I actually wrote and had to withdraw, forbidden by name rather than
        # by the words "review queue" — the correction itself has to be able to say what it is
        # correcting, and a blanket check on those two words catches the correction.
        for promise in ("review queue renders them", "the place that says so is the review"):
            assert promise not in guide_flat, (
                f"the guide promises a surface that does not exist: {promise!r}. "
                f"useUnreviewedAlerts has no consumer."
            )

    def test_nothing_calls_the_health_endpoint(self, guide_flat: str) -> None:
        """Stated as 'nothing calls it', not 'nothing fetches it'.

        `client.ts` is itself in `frontend/src/` and does define the fetch, so the looser
        wording was false on its own terms. §4.4 now matches the standard §3.11 already used.
        """
        assert not self._callers_of("health")
        assert "nothing calls it" in guide_flat, (
            "§4.4's marker must say nothing *calls* /api/health — the client function that "
            "fetches it is itself in frontend/src/"
        )

    def test_find_camera_still_reports_one_camera(self, guide_flat: str) -> None:
        """§3.8 describes both twins as they ship, including the defaults they ship with."""
        for name in ("find-camera.sh", "find-camera.ps1"):
            source = (REPO_ROOT / "ops" / name).read_text(encoding="utf-8")
            assert "--all" not in source, (
                f"ops/{name} has grown an all-devices mode; §3.8 documents it as reporting "
                "one camera at a time and must be updated"
            )
        assert "hard-coded default MAC" in guide_flat

    def test_the_camera_address_is_still_redacted_in_the_api(self, guide_flat: str) -> None:
        """SAC-132. §5 said the OPPOSITE of this for two days, and §3.10 said it correctly.

        This marker exists because that is the defect it guards against in reverse: if the
        redaction is ever removed, §5 must go back to warning that the address on screen
        carries the password, and it must fail here rather than quietly become true again.

        Asserted from BOTH ends, as `test_the_add_camera_form_can_now_add_a_phone…` is: the
        function has to actually remove a credential, AND the response path has to call it.
        Either half alone can pass while the operator-facing behaviour is wrong — a called
        function that redacts nothing, or a working function nobody calls.
        """
        from app.vision.urlsafe import looks_redacted, redacted

        hidden = redacted("rtsp://admin:s3cr3t@192.0.2.10:554/Streaming/Channels/101")
        assert "s3cr3t" not in hidden, (
            f"`redacted()` no longer removes the credential: {hidden!r}. §5 and §3.10 both "
            "tell an operator the displayed address is safe to paste into a ticket."
        )
        assert looks_redacted(hidden), f"the marker is gone from {hidden!r}"

        source = (REPO_ROOT / "backend" / "app" / "api" / "routers" / "system.py").read_text(
            encoding="utf-8"
        )
        assert "camera.stream_url = redacted(row.stream_url)" in source, (
            "the camera response no longer redacts `stream_url`, so §3.10's 'safe to read "
            "out and to paste into a ticket' is false and §5 has to warn again"
        )
        assert "safe to read out" in guide_flat, (
            "§3.10 must still say the displayed address is safe to share"
        )
        # NOT an absence check on the old claim: this document retires rather than deletes,
        # so §5 quotes the retired sentence inside its own correction. Asserting the
        # correction is present is the only form of this that can hold.
        assert "The camera address you can SEE is safe to share" in guide_flat, (
            "§5's retired password bullet has been reverted or removed; SAC-132 requires the "
            "corrected claim, and the stored-value caveat with it"
        )
        assert "STORED `stream_url` still carries the password" in guide_flat, (
            "§5 lost the caveat that is still true and is the reason the entry was not deleted"
        )

    def test_there_is_still_no_category_detection_to_be_silent_about(self, guide_flat: str) -> None:
        """SAC-132. `8ed5971` (SAC-106) removed it and left TWO documents promising it.

        §5 said a person could be "seen but not recorded", and `PACKAGING.md` §5 told an
        installer that `config/config.yaml` shipped a context detector whose categories were
        per-camera tick-boxes — sending them to untick something that does not exist. That
        one errs in the UNSAFE direction, which is why this marker covers both documents
        rather than only this one.
        """
        names = ("counts_people", "counts_animals", "counts_vehicles")
        offenders = []
        for root in (REPO_ROOT / "backend" / "app", FRONTEND, REPO_ROOT / "config"):
            for path in root.rglob("*"):
                if not path.is_file() or path.suffix not in {".py", ".ts", ".tsx", ".yaml", ".yml"}:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                if any(name in text for name in names):
                    offenders.append(str(path.relative_to(REPO_ROOT)))
        assert not offenders, (
            f"category detection is back in {offenders}. §5 and PACKAGING.md §5 both now "
            "state that this system counts sacks and nothing else, and both must be edited "
            "in the same commit that reintroduces it."
        )

        packaging = (REPO_ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
        assert "counts sacks and nothing else" in packaging, (
            "PACKAGING.md §5 no longer states the single-category truth"
        )
        for promise in ("need no extra setup", "per-camera\ntick-boxes"):
            assert promise not in packaging, (
                f"PACKAGING.md §5 promises a removed feature again: {promise!r}"
            )
        # Same reason as the marker above: the retirement note quotes the retired half, so
        # the assertion is that the retirement is there, not that the words are gone.
        assert "RETIRED, and was false from 25 August 2026" in guide_flat, (
            "§5's 'a person seen but not recorded' half is no longer marked retired"
        )

    def test_the_add_camera_form_can_now_add_a_phone_and_the_guide_says_so(
        self, guide_flat: str
    ) -> None:
        """REPLACES `test_the_add_camera_form_still_cannot_add_a_phone`.

        That marker's own row in 7 predicted its death — *"PR #22 changes this surface, so of
        the five this is the one most likely to go stale on a merge"* — and it was right. The
        merge landed, the marker fired, and nothing was listening because CI was dying at
        `ruff format --check` before pytest ran (SAC-131).

        The replacement asserts the new truth from both ends, as the old one did: the form must
        send a `kind`, AND the API must still default to `RTSP` for a caller that omits it,
        because 3.1 explains what an omitted kind does and that explanation goes stale
        independently of the form.
        """
        from app.schemas.api import CameraIn

        assert CameraIn.model_fields["kind"].default == "RTSP", (
            "CameraIn.kind no longer defaults to RTSP, so 3.1's explanation of what an omitted "
            "kind does is wrong"
        )
        form = (FRONTEND / "pages" / "Cameras.tsx").read_text(encoding="utf-8")
        assert "kind" in form, (
            "the Add a camera form no longer sends `kind`, so a phone cannot be added from the "
            "dashboard again and 3.1 and 7 must both go back to saying so"
        )
        assert "cannot be added from the dashboard" not in guide_flat, (
            "3.1 still states a limitation that has been lifted"
        )
        assert "CAN now add a phone" in guide_flat, "3.1 must say what the form actually does now"


class TestTheGuideIsGenericRatherThanThisSitesCopy:
    """One site's values in everybody's copy is an active defect class on this project.

    R-24 was a camera password committed as a default. SAC-84 was a hard-coded MAC. The
    `192.168.137` default in both `find-camera` twins was the Windows Internet Connection
    Sharing gateway of the one laptop the tool was written on, and it made the tool sweep
    somewhere nothing lives and tell the operator their camera was broken.

    A troubleshooting guide is the easiest place for that to happen again, because every
    example wants a concrete address. So the examples are held to documentation ranges, and
    the check is mechanical rather than a promise in §7.
    """

    #: RFC 5737 documentation ranges, plus RFC 1918 private space. A private range is
    #: allowed because an operator's camera really is on one and a made-up documentation
    #: address would not illustrate the shape; what is not allowed is a range specific
    #: enough to be somebody's.
    ALLOWED_PREFIXES = (
        "192.0.2.",  # RFC 5737 TEST-NET-1
        "198.51.100.",  # RFC 5737 TEST-NET-2
        "203.0.113.",  # RFC 5737 TEST-NET-3
        "10.0.0.",
        "192.168.1.",
        "127.0.0.1",
    )

    #: The one that actually shipped, and the reason this class exists.
    KNOWN_BAD = ("192.168.137",)

    #: Passwords that are not placeholders and are still not credentials: each one exists to
    #: demonstrate a parsing rule and needs its exact characters to do it.
    #:
    #: `Mill/North` is §3.1(c). A `/` inside a password makes `urlsplit` read the username as
    #: the host and raise on the port, which is the error an operator actually meets and
    #: cannot otherwise be shown. It is not any site's password.
    ILLUSTRATIVE_PASSWORDS = ("Mill/North",)

    def test_no_address_belongs_to_one_site(self, guide: str) -> None:
        addresses = set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", guide))
        strays = sorted(
            address for address in addresses if not address.startswith(self.ALLOWED_PREFIXES)
        )
        assert not strays, (
            f"docs/TROUBLESHOOTING.md carries {strays!r}, which are neither documentation "
            "ranges (RFC 5737) nor the generic private examples. One site's address in "
            "every site's copy is what R-24 and the 192.168.137 default were."
        )

    def test_the_subnet_that_shipped_is_not_in_here(self, guide: str) -> None:
        for bad in self.KNOWN_BAD:
            assert bad not in guide, (
                f"{bad} is the range the operator scripts shipped with and swept by "
                "mistake. It must not be an example anywhere."
            )

    def test_every_hardware_address_is_locally_administered(self, guide: str) -> None:
        """A MAC with the locally-administered bit set cannot be a real vendor's device.

        The second-least-significant bit of the first octet says so, which makes `02:`,
        `06:`, `0a:` and `0e:` the safe first octets for an example.
        """
        macs = re.findall(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b", guide)
        assert macs, "the guide's §3.8 examples use hardware addresses; none was found"
        for mac in macs:
            first = int(mac[:2], 16)
            assert first & 0b10, (
                f"{mac} does not have the locally-administered bit set, so it may belong to "
                "a real device. SAC-84 was exactly this."
            )

    def test_no_password_is_written_out(self, guide: str) -> None:
        """Credentials in a URL are shown as a shape, never as a value.

        §3.1(c) and §6 both have to talk about passwords in RTSP URLs. They may name the
        field and they may show the redaction the product does; they may not carry something
        that would work.
        """
        urls = re.findall(r"rtsp://([^\s`)]+)", guide)
        for url in urls:
            userinfo, sep, _ = url.partition("@")
            if not sep:
                continue
            _, colon, password = userinfo.partition(":")
            if not colon:
                continue
            placeholder = password.isupper() or password in ("", "…", "xxxx")
            assert placeholder or password in self.ILLUSTRATIVE_PASSWORDS, (
                f"an RTSP example in the guide carries the password {password!r}, which is "
                "neither a placeholder nor a declared illustration. Examples show the "
                "shape; a value that would work is what R-24 is. If this one is teaching a "
                "parsing rule, declare it in ILLUSTRATIVE_PASSWORDS with the reason."
            )

    def test_the_browser_route_is_the_documented_one(self, guide_flat: str) -> None:
        """Adding a camera by RTSP link must not require a terminal.

        A standing instruction, and the guide is where it would quietly break: every
        diagnostic in §4 is a command, so the temptation is to make the fix a command too.
        §3.1's fixes are screen actions, and `ffprobe` appears there as a way to *confirm* a
        cause rather than as a step in adding a camera.
        """
        assert "Add camera" in guide_flat or "Add one in Settings" in guide_flat, (
            "the guide no longer names the screen an operator adds a camera on"
        )
        for command in ("docker compose exec", "psql", "alembic"):
            assert (
                f"{command} " not in guide_flat.split("## 3. The observations")[1].split("## 4.")[0]
            ), (
                f"§3 tells an operator to run `{command}`. §3 is the section they read first "
                "and its fixes are meant to be screen actions; a command belongs in §4 with "
                "its three platform forms beside it."
            )


class TestFourHealthyServicesProveNothing:
    """§4.3's warning, held against the compose file it describes.

    The guide tells an operator that `healthy` on four containers is the normal appearance of
    a dead product. That is only worth saying while it is true of the shipped compose file,
    and it stops being true the moment a healthcheck starts asking a question about something
    other than its own container.
    """

    @staticmethod
    def _compose() -> str:
        return (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    def test_the_frontend_healthcheck_does_not_test_the_api(self, guide_flat: str) -> None:
        """The specific claim: `frontend` healthy means the SPA is served, nothing more."""
        import yaml

        compose = yaml.safe_load(self._compose())
        test = compose["services"]["frontend"]["healthcheck"]["test"]
        probe = " ".join(test) if isinstance(test, list) else str(test)
        assert "127.0.0.1/" in probe or "localhost/" in probe, (
            f"the frontend healthcheck is now {probe!r}; §4.3 describes it as fetching the "
            "dashboard's own index"
        )
        assert "/api/" not in probe, (
            "the frontend healthcheck now reaches through to the API, so §4.3's warning that "
            "`frontend` healthy says nothing about the API is no longer true and must change"
        )
        assert "healthy` on a container is not `working` on the product" in guide_flat

    def test_the_health_endpoint_reports_rather_than_fails(self) -> None:
        """§4.3's second bullet. `db` is a field, so a dead database is answered, not raised."""
        from app.schemas.api import HealthOut

        for field in ("db", "redis", "workers"):
            assert field in HealthOut.model_fields, (
                f"/api/health no longer carries `{field}`; §4.3 says it reports these as "
                "fields rather than failing, and that is why it cannot be used as a "
                "pass/fail check"
            )


class TestTheRevertAdviceInSection310IsSafeInTheDirectionItClaims:
    """§3.10's caveat on deleting the two keys the running images do not know.

    Both halves of that caveat are code facts with a number in them, and a caveat with a
    wrong number in it is worse than none: it is the sentence an operator reads at the point
    they are deciding whether to edit a production config. An earlier review of this document
    had the direction backwards — it said removal would silently disable a bed-width
    measurement and the exit-continuity check — so the direction is pinned here, both ways
    round, rather than left to be reasoned about again.
    """

    def test_removal_is_behaviour_neutral_on_the_images_that_predate_the_keys(self) -> None:
        """The shipped values ARE the old builds' defaults, so nothing is switched off.

        This is the half that makes the advice usable at all. If a shipped value ever
        diverges from the dataclass default beside it, deleting the key stops being
        behaviour-neutral and §3.10 has to say so.
        """
        import yaml

        from app.core.settings import DEFAULT_CONFIG_PATH
        from app.vision.counting_fsm import FsmParams

        config = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
        for section, key in (
            ("pipeline", "max_sack_bed_width_frac"),
            ("fsm", "exit_continuity_iou"),
        ):
            shipped = float(config[section][key])
            default = FsmParams.__dataclass_fields__[key].default
            assert shipped == default, (
                f"config.yaml ships {section}.{key} = {shipped}, and the FsmParams default "
                f"an image predating the key would use is {default}. §3.10 tells an operator "
                "that deleting the key is behaviour-neutral on those images, and with these "
                "two numbers apart that is now false."
            )

    def test_removal_stops_a_rebuilt_image_loudly(self) -> None:
        """The other half: required fields, so the next deploy refuses to boot and says why.

        Asserted by loading the shipped config with both keys removed, because "required" is
        a property of the schema the process actually validates against — not of the comment
        above the field.
        """
        import yaml

        from app.core.settings import DEFAULT_CONFIG_PATH, SettingsError, load_settings

        raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
        del raw["pipeline"]["max_sack_bed_width_frac"]
        del raw["fsm"]["exit_continuity_iou"]
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            yaml.safe_dump(raw, handle)
            edited = handle.name
        try:
            with pytest.raises(SettingsError) as refusal:
                load_settings(edited)
        finally:
            os.unlink(edited)
        message = str(refusal.value)
        for key in ("max_sack_bed_width_frac", "exit_continuity_iou"):
            assert key in message, (
                f"a config missing {key} was refused without naming it. §3.10 promises the "
                "refusal names both keys, which is what makes it actionable after a deploy "
                f"fails; the message was {message!r}"
            )


class TestTheDoubledCountSectionSaysWhatTheCodeDoes:
    """§3.14 (SAC-118/SAC-130). The one section in §3 that had no test at all.

    Review found its operator threshold arithmetically wrong — "offsets differing by more
    than about 0.25 s" cannot produce the symptom, because the cliff is at the reconcile
    window and 0.25 s is inside it. The number an operator chases has to be the number that
    causes the fault, so both halves are pinned here against the real `reconcile`.
    """

    @staticmethod
    def _section(guide: str) -> str:
        block = guide[guide.index('### 3.14 "The count reads about double') :]
        return block[: block.index("\n---\n")]

    def test_the_cliff_the_section_quotes_is_the_cliff_reconcile_produces(self) -> None:
        """The two rows in §3.14's table, re-measured rather than trusted."""
        from app.services.reconcile import CrossingEvent, reconcile

        def net(skew_s: float) -> int:
            events = []
            for i in range(40):
                at = 3.0 * i
                events.append(CrossingEvent(camera_id=1, type="LOAD", ts=at, confidence=0.9))
                events.append(
                    CrossingEvent(camera_id=2, type="LOAD", ts=at + skew_s, confidence=0.9)
                )
            return reconcile(events, window_s=0.5).loaded

        assert net(0.5) == 40, "§3.14's first row: a 0.5 s skew is absorbed"
        assert net(0.6) == 80, "§3.14's second row: a 0.6 s skew reports exactly double"

    def test_the_offset_difference_the_section_tells_an_operator_to_look_for_is_the_one_that_bites(
        self,
    ) -> None:
        """A 0.25 s offset difference provably cannot cause this, so §3.14 must not name it.

        The earlier wording did, and it would have sent an operator to fix a clock that was
        already fine while the real skew went on doubling the count.
        """
        guide = GUIDE.read_text(encoding="utf-8")
        section = self._section(guide)
        assert "more than about 0.25 s" not in section, (
            "0.25 s is INSIDE the 0.5 s window; a difference that small reconciles correctly, "
            "measured. §3.14 must name the window itself."
        )
        assert "more than 0.5 s" in _flat(section), (
            "§3.14 has to give the operator the threshold that actually produces the cliff"
        )
        assert "chronyc tracking" in section, "and the command that reads it"


class TestTheBedPillTheGuideOnceDescribed:
    """§5 said a camera holding a whole-frame bed shows *bed covers everything* on its page.

    True from 27 August 2026 (SAC-80, `568453a`) and false from 31 August (SAC-125, `d69feb5`),
    which deleted `tracingState` and `TRACING_PILL` from `CameraDetail.tsx` and put `LINE_PILL`
    in their place; §5 here and §5 of `ops/first-camera.md` went on saying it for the six days
    to 6 September. Held the way §7's markers are held — against the source, not against a
    date. Two claims, because the retirements make two: no screen NAMES a bed state, and the
    card can no longer MAKE one. If either becomes false again, this fails and both
    retirements have to be rewritten in the same commit.
    """

    RETIREMENT = (
        "RETIRED 6 September 2026: both went stale on 31 August 2026 when the counting line "
        "replaced bed tracing (SAC-125, `d69feb5`)"
    )

    def test_no_screen_calls_tracing_state_and_both_documents_say_so(self, guide_flat: str) -> None:
        callers = [
            str(path.relative_to(FRONTEND))
            for pattern in ("**/*.ts", "**/*.tsx")
            for path in FRONTEND.glob(pattern)
            if path.name != "BedTracer.tsx"
            and "__tests__" not in path.parts
            and "tracingState(" in path.read_text(encoding="utf-8")
        ]
        assert not callers, (
            f"{callers} now call tracingState: a screen names a bed state again, so the "
            "retirement of *bed covers everything* in §5 and in ops/first-camera.md §5 is false"
        )
        assert self.RETIREMENT in guide_flat
        runbook = (REPO_ROOT / "ops" / "first-camera.md").read_text(encoding="utf-8")
        assert self.RETIREMENT in " ".join(runbook.split())

    def test_the_card_saves_no_bed_at_all_and_the_page_stores_that(self) -> None:
        """The other half of both retirements, and the stronger half.

        "No pill names a bed state" would still allow a screen that quietly SAVED one. What
        the two documents now say is that the card cannot make a placeholder at all, so the
        claim to hold is about what it hands to `onSave`: one `Traced`, with an empty bed,
        which the page turns into an explicit `fixed_bed_zone: null`. The API end of that
        sentence — that null is what gets stored, and that it lifts the auto-start
        consequence — is run against a real database by
        `test_per_camera_calibration.TestTheCameraThatAlreadyHoldsThePlaceholder`.
        """
        tracer = (FRONTEND / "components" / "BedTracer.tsx").read_text(encoding="utf-8")
        saved = re.findall(r"const\s+traced\s*:\s*Traced\s*=\s*\{([^}]*)\}", tracer)
        assert len(saved) == 1, (
            f"{len(saved)} tracings are built in BedTracer.tsx; the retirement's claim that "
            "the card saves no bed is about the one it hands to onSave, so more than one "
            "means this test is no longer reading the thing it names"
        )
        assert re.search(r"\bbed:\s*\[\s*\]", saved[0]), (
            f"the card now builds a bed ({saved[0].strip()!r}), so it CAN create a "
            "placeholder again and both retirements are false"
        )
        page = (FRONTEND / "pages" / "CameraDetail.tsx").read_text(encoding="utf-8")
        assert "fixed_bed_zone: traced.bed.length >= MIN_POINTS ? traced.bed : null" in page, (
            "the camera page no longer sends an explicit null for a bed it was not given, so "
            '"the page sends fixed_bed_zone: null with every save" is false'
        )


def _without_comments(source: str) -> str:
    """`source` with its comments removed, so a claim about CODE is read from code.

    `CameraTile.tsx` names `CameraBanners` and `camera.banners` five times in its own
    docstring, to record that it stopped rendering them on 2026-08-31. A plain substring
    check over the file therefore cannot tell "this tile mounts the component" from "this
    tile explains that it does not", and would fail on the file as it stands.
    """
    return re.sub(r"(?<!:)//[^\n]*", "", re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL))


class TestTheOneScreenThatRendersTheHealthBanners:
    """`09dd9af` (SAC-145) corrected fifteen places that said a camera TILE renders them.

    Fifteen prose corrections guarded nothing: no test asserted where the component is
    mounted, so adding a second render site, or removing the only one, broke nothing. That
    is how the fifteen accumulated, and it is what these three tests close.

    Held against the SOURCE, in the direction that catches drift: the render sites are found
    by searching for `<CameraBanners` under `frontend/src/`, never by matching a sentence
    that talks about one. The guide's own citations are then checked against what that search
    measured, because a citation is a claim with a line number in it and line numbers move —
    `09dd9af` had to move `CameraBanners.tsx:49` to `:52` for exactly that reason, after a
    docstring edit that added no executable line.

    The natural home for this is a vitest file next to the component; `frontend/node_modules`
    is absent from these worktrees, so SAC-145 could not prove such a test load-bearing and
    correctly did not add it unproven. SAC-148 puts it here instead, in the module that
    already reads frontend sources as text and runs in CI without node.
    """

    #: What a render site looks like. The opening tag, not the identifier: an import, a type
    #: annotation and a sentence about the component all mention the name without mounting it.
    RENDER = "<CameraBanners"

    #: The one screen, relative to `frontend/src/`. Named here so a failure says which file
    #: the guide, `CameraTile.tsx`'s docstring and `docs/failure-messages.md` §1.2 are about.
    SITE = "pages/CameraDetail.tsx"

    def _render_sites(self) -> list[tuple[str, int]]:
        """Every `frontend/src/` line that mounts the component, `__tests__/` excluded.

        A component rendered only from a test file reaches no operator, which is the state
        SAC-145's own commit message describes as the one before `68058ac`.
        """
        return [
            (path.relative_to(FRONTEND).as_posix(), number)
            for pattern in ("**/*.ts", "**/*.tsx")
            for path in sorted(FRONTEND.glob(pattern))
            if "__tests__" not in path.parts
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if self.RENDER in line
        ]

    def test_exactly_one_screen_mounts_the_component(self) -> None:
        assert [path for path, _ in self._render_sites()] == [self.SITE], (
            f"{self._render_sites()} mount {self.RENDER}>; the camera's own page "
            f"({self.SITE}) is the only screen that may, and fifteen places in docs/, "
            "frontend/src/ and ops/ say so — TROUBLESHOOTING §1.1b, §1.2, §1.3 and §3.4(a), "
            "failure-messages.md §1.2a-e, ux-design.md, CameraTile.tsx's docstring and "
            "CameraBanners.tsx's. Every one of them is now false: correct them in this commit "
            "or take the new render site out"
        )

    def test_the_camera_tile_neither_imports_it_nor_reads_the_banners(self) -> None:
        """The half that is about the screen the fifteen wrong sentences named.

        Two claims, because a tile could regain the sentences either way round: by mounting
        the component again, as it did from `68058ac` (2026-08-22) to `2dfea65` (2026-08-31),
        or by printing `camera.banners` itself without it.
        """
        code = _without_comments((FRONTEND / "components" / "CameraTile.tsx").read_text("utf-8"))
        assert "CameraBanners" not in code, (
            "CameraTile.tsx imports or mounts CameraBanners again. It last did at 2dfea65 "
            "(2026-08-31), when the owner asked the health sentences off the grid; §1.2 of "
            "TROUBLESHOOTING and of failure-messages.md, and both retirements in this tile's "
            "own docstring, say a tile carries no health sentence at all"
        )
        assert "banners" not in code, (
            "CameraTile.tsx reads camera.banners directly, so the grid prints health "
            "sentences again without going through CameraBanners — the same claims are false, "
            "and the two surfaces can now word one camera's fault differently"
        )

    #: A citation of the render site: `pages/CameraDetail.tsx:356` or the bare `:356` §1.3
    #: uses after naming the file. The lookbehind drops a number bound to a DIFFERENT file
    #: (`CameraBanners.tsx:52`, `health.py:57-72`); the lookahead drops line ranges
    #: (`:346-357`), which cite a strip of markup rather than the render itself.
    CITE = re.compile(r"(?<![\w.])(?:CameraDetail\.tsx)?:(\d+)(?![\d-])")

    def test_the_guide_cites_the_render_site_by_the_line_it_is_actually_on(
        self, guide: str, guide_flat: str
    ) -> None:
        """§1.1b, §1.3 and §3.4(a) give the operator a file and a line. Both re-derived here.

        Not trusted from the document: `09dd9af` shipped `CameraBanners.tsx:49` as "verified
        correct and left alone" in a change that had itself moved the render to `:52`.
        """
        sites = self._render_sites()
        assert len(sites) == 1, f"{sites}: pinned by test_exactly_one_screen_mounts_the_component"
        path, number = sites[0]
        assert f"{path}:{number}" in guide_flat, (
            f"the guide cites no {path}:{number}, and {self.RENDER}> is on line {number} of "
            "it. §1.1b sends the operator to the file and line that renders every sentence "
            "about a camera's health; a wrong line is a wrong sentence"
        )
        misplaced = {
            lineno: cited
            for lineno, line in enumerate(guide.splitlines(), 1)
            if "CameraBanners" in line
            for cited in self.CITE.findall(line)
            if int(cited) != number
        }
        assert not misplaced, (
            f"{misplaced} (guide line: cited line) name the component and a line of "
            f"{path} that is not {number}, where it is mounted"
        )

    def test_the_guide_cites_the_component_line_that_prints_each_sentence(self, guide: str) -> None:
        """§3.4(a) cites the render inside the component, which is a second moving line.

        This is the one `09dd9af` got wrong twice — 49 was right until that commit's own
        docstring edit pushed the body down three lines, and nothing failed.
        """
        source = (FRONTEND / "components" / "CameraBanners.tsx").read_text(encoding="utf-8")
        printed = [n for n, line in enumerate(source.splitlines(), 1) if ".map(" in line]
        assert len(printed) == 1, (
            f"{printed}: CameraBanners.tsx maps more than one list, so the line the guide "
            "should cite as the one that prints each sentence is no longer unambiguous"
        )
        cited = {int(n) for n in re.findall(r"CameraBanners\.tsx:(\d+)(?![\d-])", guide)}
        assert cited == {printed[0]}, (
            f"§3.4(a) cites CameraBanners.tsx{sorted(cited)} for the line that renders the "
            f"low-rate sentence; it is on line {printed[0]}"
        )


class TestNoRunbookNamesAControlTheScreenDoesNotRender:
    """SAC-149, and SAC-147's third ask, which is the same guard.

    Two operator runbooks spent seven days telling the installer to open a card called
    **What this camera watches** and press **Save this tracing**. SAC-125 replaced that
    screen on 31 August 2026. Neither string had been rendered since, and
    `docs/TROUBLESHOOTING.md` §7 recorded the replacement on 6 September — so from that day
    the file contained the instruction and its own refutation, 1,384 lines apart.

    SAC-125, SAC-142, SAC-145 and SAC-147 each read this surface and each left it standing.
    Four readings is the argument for an assertion rather than a fifth. The direction that
    matters is `CONTROLS`: a control a runbook tells somebody to press must exist. `RETIRED`
    guards the other direction — a removed control must not come back unannounced, and must
    not be quoted as live prose.

    Deliberately a list rather than a scrape. A scrape of every bolded phrase in these two
    files matches hundreds of things that are not controls, and a guard that fires on
    ordinary prose gets deleted rather than fixed — this repository's `ops-scripts` gate
    uses `^[^#]*` for exactly that reason, and an earlier test-name gate of mine fired on
    its own explanation of the mistake it existed to catch. The cost of a list is that a new
    control needs a row; `test_every_control_named_here_is_still_named_by_a_runbook` is what
    stops the list rotting in the other direction.
    """

    #: Every string the operator runbooks tell somebody to look for or press, read off
    #: `CameraDetail.tsx` (the card head) and `BedTracer.tsx` (the four buttons). Named
    #: CONTROLS because all but one are; the exception is noted at its own entry, and it is
    #: here for the same reason as the rest — a string a runbook tells an operator to read
    #: has to be a string some screen still renders.
    CONTROLS = (
        "The counting line",
        "Draw the counting line",
        "Redraw the counting line",
        "Flip the in/out direction",
        "Undo the last point",
        "Save the counting line",
        # SAC-159 round 5. The control that replaced the deleted "Sacks" tick, added here
        # because the round that wrote it into two runbooks left it covered by nothing —
        # which is how the tick it replaced survived two sweeps. `CameraDetail.tsx` renders
        # it as the card-head button.
        "Count sacks on this camera",
        # NOT a control: this is the read-only KV row above that button, which the runbook
        # tells the operator to READ ("reads `No — extra view only`"). It is covered here
        # because a runbook naming a row no screen renders fails an operator exactly as
        # badly as one naming a deleted button, and this tuple is the only gate that checks.
        "Counts sacks here",
    )

    #: Removed from the screen by SAC-125 (`d69feb5`, 31 August 2026). A runbook may mention
    #: these only inside a strikethrough retirement note.
    RETIRED = ("What this camera watches", "Save this tracing")

    #: The shipped operator documents. `docs/PACKAGING.md` is included because its
    #: first-camera list carried the same dead instruction at step 4, and it ships inside the
    #: bundle, where nobody can look at the screen to discover the difference.
    #: Round 2's review found `docs/LOCAL-SETUP.md` and `HANDOVER.md` carrying the parallel
    #: instruction and outside this tuple, so the sweep that corrected three documents left
    #: two saying the old thing. A document that tells an operator to press something belongs
    #: here; one that only mentions the feature does not.
    RUNBOOKS = (
        Path("docs") / "TROUBLESHOOTING.md",
        Path("ops") / "first-camera.md",
        Path("docs") / "PACKAGING.md",
        Path("docs") / "LOCAL-SETUP.md",
        Path("HANDOVER.md"),
    )

    #: `~~…~~` spanning newlines. Markdown strikethrough is this project's retirement mark:
    #: quote the old claim, date it, say what is true. A dead string inside one is a record;
    #: outside one it is an instruction.
    STRUCK = re.compile(r"~~.*?~~", re.DOTALL)

    #: No retirement note is longer than this. The span cap exists because `STRUCK` fails in
    #: the PASS direction: round 2's review added two stray literal `~~` to ordinary prose,
    #: one either side of a live `Save this tracing`, and the mispaired span swallowed the
    #: violation while keeping the file's `~~` count even. A single stray mark swallowed
    #: 26,391 characters — lines 701-1132 of `ops/first-camera.md` — measured, not estimated.
    #:
    #: **The cap NARROWS that; it does not close it.** Round 3's review defeated the capped
    #: version with two stray marks 807 characters apart — even parity, well under the cap.
    #: The positive check below narrowed it again and did not close it either: round 4
    #: defeated THAT by placing the strays just above a genuine note, so the mispaired span
    #: borrowed the next note's RETIRED through the trailer window.
    #:
    #: **This is NOT closed, and the four rules below do not make it so.** They move the
    #: guard's idea of "struck" closer to a reader's — GFM strikethrough cannot cross a
    #: paragraph break, and its delimiters must be flanking, so `~~ x ~~` with inner spaces is
    #: not strikethrough at all — but `~~.*?~~` remains an APPROXIMATION OF GFM, and the
    #: residual class is known rather than guessed:
    #:
    #:   * a paragraph break **inside a blockquote**, written `>` on a line of its own, which
    #:     contains no `\n\n` and so passes the blank-line rule. This is the house style's own
    #:     shape — retirement notes live in blockquotes — and it is the most plausible way this
    #:     reopens.
    #:   * a retired string inside a **fenced code block**, which renders literally.
    #:   * a marker landing in a later paragraph of the same blockquote.
    #:
    #: Four rounds of review took the word "closed" out of this comment three times, and the
    #: version that replaced it said a fourth defeat should remove the word again rather than
    #: add a fourth special case. Round 5 found three more, so the word is out. **The move
    #: that would actually end it is to stop approximating and render the document**, which is
    #: a real dependency decision — `markdown_it` is importable here only transitively through
    #: `rich`, not as a declared backend dependency — and so is its own change, not a rider.
    #:
    #: What the four rules DO buy is worth keeping: every construction that defeated an
    #: earlier version fails against this one, and all 32 struck spans across the five
    #: runbooks were rendered and confirmed to produce a real `<s>`. The guard catches the
    #: failure it was built for — prose left behind by a renamed control — and it is not a
    #: proof that no such prose can hide.
    #: Measured on the five runbooks at the time of writing — struck share 0.04% to 2.16%,
    #: longest genuine note 336 characters. An earlier version of this comment said "all
    #: three runbooks strike under 1.2%", which was stale in its own commit: the same commit
    #: made RUNBOOKS five entries and two of the five exceed it.
    LONGEST_RETIREMENT_NOTE = 2_000

    #: How far past a struck span to look for its RETIRED/REMOVED marker. The house style
    #: puts the marker immediately after the closing `~~`, so this only has to span the
    #: em-dash and the bolded word; 200 characters is generous for that and far short of the
    #: 807 that round 3's planted violation needed.
    MARKER_WINDOW = 200

    @staticmethod
    def _rendered() -> str:
        """Every PRODUCTION `.tsx` under `frontend/src`, comments stripped.

        Comments must go: `BedTracer.tsx` quotes both retired strings in its own header to
        record that it stopped rendering them, so a plain substring check cannot tell a
        screen that renders a control from a screen that explains it does not.

        `__tests__` must go for a sharper reason, found by trying to break this class rather
        than by reading it. The first version globbed every `.tsx`, and renaming the button
        in `BedTracer.tsx` did not fail the test: `cameras.test.tsx` and
        `bed-tracer.test.tsx` both name **Save the counting line** in their own assertions,
        so eleven test files were being counted as screens. It measured "some `.tsx`
        mentions this string" and not "a screen renders it" — a control could be deleted
        from the component and the guard would stay green on the strength of the test that
        used to exercise it. That is the exact substitution this class was written to catch,
        so it is worth naming here.

        **What this still measures, stated exactly, because the fix above narrowed the gap
        rather than closing it:** *the string appears somewhere in production `.tsx` source
        with comments stripped.* It is a proxy for "a screen renders it", not a proof. Round
        2's review broke the narrowed version in one line — rename the real button AND add
        `const DEAD_NEVER_RENDERED = 'Save the counting line'` to `CameraDetail.tsx`, and all
        four assertions pass while no screen renders the control. A stale constant, an unused
        prop default, an `aria-label` or a `{false && …}` branch defeats it the same way.

        Closing that needs the string's *position* — a JSX text node or a mounted attribute —
        which means parsing TSX, and the reason this class lives in a Python suite at all is
        that `frontend/node_modules` is absent in CI's backend job and in every agent
        worktree. The proxy is kept because the failure it actually guards is prose drifting
        from a renamed or deleted control, and for that it is load-bearing. It is not a
        guarantee that every named control is reachable, and no prose anywhere should claim
        it is.
        """
        return "\n".join(
            _without_comments(path.read_text("utf-8"))
            for path in sorted(FRONTEND.rglob("*.tsx"))
            if "__tests__" not in path.parts
        )

    def test_every_control_a_runbook_names_is_rendered(self) -> None:
        rendered = self._rendered()
        missing = [control for control in self.CONTROLS if control not in rendered]
        assert not missing, (
            f"{missing}: a runbook tells the operator to use these and no screen renders "
            "them. This is SAC-149 again — an installer stuck at the step "
            "ops/first-camera.md §5 calls 'the step that decides everything', with no way "
            "to discover what the control is really called."
        )

    def test_every_control_named_here_is_still_named_by_a_runbook(self) -> None:
        """Keeps `CONTROLS` from rotting into a list of things nothing depends on.

        Without this, a control dropped from every runbook stays asserted here forever and
        the list stops describing anything. A row that no runbook names should be deleted,
        not left passing.
        """
        prose = "\n".join((REPO_ROOT / runbook).read_text("utf-8") for runbook in self.RUNBOOKS)
        orphans = [control for control in self.CONTROLS if control not in prose]
        assert not orphans, (
            f"{orphans}: named in CONTROLS but in none of {[str(r) for r in self.RUNBOOKS]}. "
            "Delete the row, or say which runbook it is for."
        )

    def test_a_retired_control_is_never_rendered_again(self) -> None:
        rendered = self._rendered()
        back = [dead for dead in self.RETIRED if dead in rendered]
        assert not back, (
            f"{back}: rendered again by a screen. These were removed by SAC-125. If a "
            "screen really does show them now, the runbooks' retirement notes are the lie "
            "and both have to be rewritten together — which is the whole failure this "
            "class exists to prevent."
        )

    def test_no_strikethrough_swallows_more_than_a_retirement_note(self) -> None:
        """A mispaired `~~` blanks the rest of the file, and blanking passes.

        This guards the guard below rather than the documents: every assertion that reads
        "outside a strikethrough" is only as good as where the strikethroughs are agreed to
        end. An unmatched mark makes the next one close it, and everything between two
        unrelated notes stops being scanned — silently, and in the direction that reports
        success.
        """
        for runbook in self.RUNBOOKS:
            text = (REPO_ROOT / runbook).read_text("utf-8")
            assert text.count("~~") % 2 == 0, (
                f"{runbook} has an odd number of `~~` marks, so one strikethrough runs to "
                "the next unrelated note and everything between them stops being checked"
            )
            for span in self.STRUCK.finditer(text):
                assert len(span.group()) <= self.LONGEST_RETIREMENT_NOTE, (
                    f"{runbook} has a struck span of {len(span.group()):,} characters, past "
                    f"the {self.LONGEST_RETIREMENT_NOTE:,} a retirement note takes. Either a "
                    "`~~` is mispaired and is swallowing live prose, or a genuine note grew "
                    f"— it begins: {span.group()[:120]!r}"
                )

    def test_no_runbook_instructs_a_retired_control_outside_a_retirement_note(self) -> None:
        for runbook in self.RUNBOOKS:
            text = (REPO_ROOT / runbook).read_text("utf-8")
            # The house style is `~~quote~~ — **RETIRED <date> (<ticket>)**`, so the marker
            # sits AFTER the closing `~~`, not inside it. A span therefore excuses a retired
            # control only if RETIRED or REMOVED appears in the span or in the prose that
            # immediately follows it. Two stray marks bracketing live text have neither.
            live = text
            for span in self.STRUCK.finditer(text):
                # A span crossing a blank line is not strikethrough to the READER. GFM
                # strikethrough is an inline construct and cannot span a paragraph break,
                # while `~~.*?~~` with DOTALL happily does — so without this the guard
                # exempts text the operator reads as a live instruction. Both breaks review
                # found needed exactly that crossing to stay invisible on the page. No
                # genuine note is touched: measured across the five runbooks, 32 struck
                # spans, none containing a blank line.
                if "\n\n" in span.group():
                    continue
                # GFM delimiters must be FLANKING: `~~` followed by whitespace does not open
                # and `~~` preceded by whitespace does not close. `~~ old text ~~` — the way
                # a person naturally types a strikethrough — is therefore not one, and round
                # 4's review defeated the blank-line rule with a single extra space, in one
                # paragraph, leaving the instruction live on the page. Measured: 32 genuine
                # spans across the five runbooks, none rejected by this.
                if span.group()[2:3].isspace() or span.group()[-3:-2].isspace():
                    continue
                trailer = text[span.end() : span.end() + self.MARKER_WINDOW]
                if any(mark in span.group() + trailer for mark in ("RETIRED", "REMOVED")):
                    live = live.replace(span.group(), "")
            for dead in self.RETIRED:
                assert dead not in live, (
                    f"{runbook} names '{dead}' outside a RETIREMENT note. No screen renders "
                    "it. Retire it in the house style — strike the quote, date it, mark "
                    "RETIRED, then say what the control is really called. A struck span that "
                    "does not say RETIRED does not excuse it: round 3's review hid a live "
                    "instruction between two stray `~~` marks 807 characters apart, and the "
                    "span cap alone let it through."
                )
