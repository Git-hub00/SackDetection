"""`docs/TROUBLESHOOTING.md` is a document, and a document can be tested.

Its whole value is in being true during an incident, so the two ways it can go quietly
false are the two things pinned here.

* **It quotes sentences an operator reads off a screen.** A sentence reworded in the code
  and left standing in the guide sends somebody looking for words the product no longer
  says. Every quotation is pinned in both directions: the string has to be in the guide
  *and* in the source that produces it, so either half drifting fails here.
* **It makes claims about what the counts do.** §3.5(b)'s five rows say which Redis-outage
  cases are safe and which are not, and each row is a claim about `CommitResult.status`.
  Those are asserted against the shipped sink and the shipped committer rather than
  described, because the reason that section had to be rewritten at all was a claim of
  safety that held only for the case its author had in mind.

The second group deliberately asserts on the CURRENT behaviour including the defect
(SAC-92): a load that starts while the assignment channel is dead is not counted, and
nothing surfaces it. When SAC-92 is fixed these tests are the ones that must be changed,
and the guide has to be changed in the same commit — which is the point of pinning both.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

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


class TestEverySentenceTheGuideQuotesStillExists:
    """A guide that drifts from the product is a guide that misdirects an incident.

    Pinned against the constant rather than against a copy of the string, so renaming the
    constant is fine and rewording the sentence is what fails.
    """

    #: Every operator-visible sentence the guide quotes from the backend, with the constant
    #: it comes from. `low_rate_banner` is excluded on purpose: it interpolates numbers, and
    #: its shape is already pinned by `test_health.py`.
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

    #: Sentences the guide quotes from the frontend, and the file it names as their source.
    #: The guide cites file and line for each of these; the line moves, the string is what
    #: has to hold.
    FRONTEND_SENTENCES = (
        ("components/CountingPill.tsx", "No count yet"),
        ("components/CountingPill.tsx", "Last count "),
        ("components/Caveats.tsx", "Some footage from this load is missing."),
        (
            "components/Caveats.tsx",
            "This truck already had sacks on it when the load started, so they are not in "
            "this count.",
        ),
        ("components/CameraPicture.tsx", "The camera stopped sending"),
        ("App.tsx", "That screen does not exist."),
    )

    @pytest.mark.parametrize(("relative_path", "sentence"), FRONTEND_SENTENCES)
    def test_the_guide_and_the_component_agree(
        self, relative_path: str, sentence: str, guide_flat: str
    ) -> None:
        source = (FRONTEND / relative_path).read_text(encoding="utf-8")
        assert sentence in source, f"{relative_path} no longer contains {sentence!r}"
        assert sentence in guide_flat, (
            f"the guide no longer quotes {sentence!r} from {relative_path}"
        )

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

    def test_the_defect_the_guide_points_at_is_named(self, guide: str) -> None:
        """§3.5(b) tells the operator the gap is known and tracked.

        Without the reference, the section reads as a description of how the product is
        meant to work rather than of a defect somebody is fixing.
        """
        assert "SAC-92" in guide
        assert guide.count("SAC-92") >= 3, "§3.5(b), §3.12 and §5 each need the reference"


class TestNothingOnScreenReportsAShadowedLoad:
    """§3.5(b): "There is no message for this." That claim is load-bearing."""

    def test_a_gated_sink_with_no_session_answers_shadow(self) -> None:
        class Boom:
            def commit(self, draft: EventDraft) -> Any:
                raise AssertionError("the inner sink must not be reached")

        sink = SessionGatedSink(Boom())
        assert sink.session_id == NO_SESSION
        assert sink.commit(_draft(session_id=1)).status == "shadow"

    def test_the_count_not_durable_banner_is_suppressed_for_exactly_this_case(self) -> None:
        """The one on-video warning that a displayed count is not stored does not apply.

        `commits_enabled` is `SessionGatedSink.commits_events`, which is False while the
        worker holds no load — so the overlay's disagreement check short-circuits and the
        operator is shown a rising NET with nothing beside it.
        """
        import numpy as np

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

    def test_a_lost_assignment_is_never_re_published(self) -> None:
        """§3.5(b)'s "no replay", in the manager rather than in Redis.

        `_after` records the assignment as published before trying to publish it, and
        `_publish` swallows the failure — so the transition that never went out is
        remembered as sent and the early return keeps it from being offered again. This is
        why the recovery in §3.5(b) is a worker restart and not simply waiting.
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
        assert sent == []
        assert manager._published[4] == Assignment(  # noqa: SLF001
            area_id=4,
            session_id=99,
            vehicle_label="T1",
            status="ACTIVE",
            primary_camera_id=None,
        )

        publisher.down = False
        manager._after(4, TickResult(session_id=99, status="ACTIVE", opened=True))  # noqa: SLF001
        assert sent == [], (
            "the manager re-published a transition it had already recorded as sent — if this "
            "is now the intended behaviour, §3.5(b) and SAC-92 both need rewriting"
        )


def _tracked(track_id: int) -> Any:
    from app.vision.observations import TrackedObject

    return TrackedObject(
        track_id=track_id,
        class_name="sack",
        bbox=(0.0, 0.0, 10.0, 10.0),
        confidence=0.9,
    )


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


@pytest.mark.postgres
class TestTheFiveOutageRowsOf35b:
    """One test per row of §3.5(b)'s table, against the real committer and a real database.

    The assignment channel is not exercised through Redis here — a test that stops a shared
    service is a test that breaks its neighbours. What a dead channel *does* to the worker is
    the whole of what matters: `AssignmentListener.poll` returns None on any failure (it
    catches and logs), so a listener with no pubsub is the same input the outage produces.
    That equivalence is asserted first, and everything after it follows.
    """

    @pytest.fixture(scope="class")
    def factory(self) -> Any:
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
    def _sink(factory: Any) -> SessionGatedSink:
        class Silent:
            def publish(self, channel: str, message: bytes | str) -> object:
                return 0

        return SessionGatedSink(EventCommitter(factory, Silent()))

    def test_a_dead_channel_is_indistinguishable_from_no_channel(self) -> None:
        """The premise the rest of this class rests on."""

        class Broken:
            def pubsub(self, **_: Any) -> Any:
                raise ConnectionError("Error 111 connecting to redis")

        listener = AssignmentListener(Broken(), 1)
        assert listener.poll() is None

    def test_row_1_a_load_already_open_keeps_counting(
        self, factory: Any, area: int, camera: int
    ) -> None:
        """ "counted, and durable" — the worker read the id from the DATABASE, not Redis."""
        session_id = self._open(factory, area)

        class Broken:
            def pubsub(self, **_: Any) -> Any:
                raise ConnectionError("Error 111 connecting to redis")

        listener = AssignmentListener(Broken(), area)
        sink = self._sink(factory)
        sink.session_id = listener.current(factory)
        assert sink.session_id == session_id, "current() must read the open load from Postgres"

        assert sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=1)).status == (
            "committed"
        )
        assert sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=2)).status == (
            "committed"
        )
        assert self._loaded(factory, session_id) == 2

    def test_row_3_a_load_that_starts_during_the_outage_is_not_counted(
        self, factory: Any, area: int, camera: int
    ) -> None:
        """ "not counted" — and the load row exists and reads ACTIVE the whole time."""
        session_id = self._open(factory, area)  # the API's durable write still succeeds
        sink = self._sink(factory)  # the worker was already running and heard nothing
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

    def test_row_3_recovery_is_a_worker_restart(self, factory: Any, area: int) -> None:
        """§3.5(b) step 2. A restarted worker reads the open load out of Postgres."""
        session_id = self._open(factory, area)

        class Broken:
            def pubsub(self, **_: Any) -> Any:
                raise ConnectionError("Error 111 connecting to redis")

        restarted = AssignmentListener(Broken(), area)
        assert restarted.current(factory) == session_id

    def test_row_4_a_load_that_ends_during_the_outage_refuses_rather_than_misfiles(
        self, factory: Any, area: int, camera: int
    ) -> None:
        """ "nothing wrong is recorded" — the closed record keeps the figure it had."""
        session_id = self._open(factory, area)
        sink = self._sink(factory)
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

    def test_row_5_a_load_spanning_the_outage_counts_throughout(
        self, factory: Any, area: int, camera: int
    ) -> None:
        session_id = self._open(factory, area)
        sink = self._sink(factory)
        sink.session_id = session_id
        for track in (30, 31, 32, 33):
            assert (
                sink.commit(_draft(session_id=session_id, camera_id=camera, track_id=track)).status
                == "committed"
            )
        assert self._loaded(factory, session_id) == 4
