"""SAC-79 — an FSM flag raised during an upload has to survive the run.

`on_uncertainty` was wired in exactly one place: `camera_worker.py`, primary camera,
session open. `uploads.py` persisted `result.notes` and never `result.alerts`. Measured on
the product owner's own clips, the replay raises **six uncertainties per clip** and both
upload records read `alert_count: 0`, `alerts: []`. Clip 1 books a phantom −1 at 42.78 s
for a sack that never left the bed, reports net 8 against 9 real carries, and carries
nothing anywhere saying which of the nine to doubt.

That is the worst surface for it to happen on. An upload is what somebody runs to settle a
disputed live count, so an unmarked wrong number here is the number that wins an argument.

## What is under test, and what deliberately is not

The shape chosen (see `app/services/upload_alerts.py`) is an alert ROW per flagged event
plus ONE note on `sessions.notes`. Both halves are tested against real values, and the
three ways this fix could go wrong are each pinned by a test that must fail:

1. **Nothing arrives** — the fault itself. Pinned by the rows and the note landing.
2. **Something arrives on every upload.** A mark on every completed analysis is a mark
   that means nothing, and the one that matters is invisible again for a new reason. The
   clean-upload tests below must fail for any change that forces a flag onto a run the FSM
   was confident about.
3. **It arrives looking like a live flag.** A flag with no clip behind it, presented as
   one that has, is a second and quieter false impression. Every row this path writes says
   why there is no footage, in words that are NOT the live path's words — the live rows say
   the product owner withdrew clips, these say a replayed file had nothing recording it.
   Both statements are true; only one is true here.

Every fixture below uses **distinct** codes, track ids and timestamps. A fixture where the
right answer and the wrong answer are the same value is the mistake this repository has
shipped most often, and every instance of it was found by a mutation that passed.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.models import Alert, MediaAsset, SessionRow, Upload
from app.services.alerts import AlertService
from app.services.upload_alerts import (
    FLAGGED_NOTE_KIND,
    MAX_LISTED,
    NO_CLIP_EVIDENCE,
    NO_CLIP_SENTENCE,
    UNKNOWN_WORDING,
    WORDING,
    alert_message,
    flagged_note,
)
from app.services.uploads import UploadRunner
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


# ── Fixtures ────────────────────────────────────────────────────────────────


class Flag:
    """One FSM uncertainty, shaped like `counting_fsm.FsmAlert`.

    Not the real dataclass: `FsmAlert` is behind the vision stack (numpy, cv2, the
    detector), and every field this path reads is on this object. The real one is what
    the acceptance run on clip 1 exercises.
    """

    def __init__(self, code: str, track_id: int, ts: float, detail: str = "") -> None:
        self.code = code
        self.track_id = track_id
        self.ts = ts
        self.detail = detail


#: Three flags, no two of which share a code, a track or a timestamp. Chosen that way so a
#: change that reports the first one three times, or a constant timestamp, or the wrong
#: field, is a failure rather than an identical pass.
THREE_FLAGS = [
    Flag("UNCERTAIN_CROSSING", 5, 35.34, "confidence 0.51 below commit threshold"),
    Flag("UNCERTAIN_EXIT", 12, 42.78, "track lost from EXIT_PENDING"),
    Flag("UNCERTAIN_ASSIGNMENT", 31, 118.06, "overlapping vehicle zones at commit"),
]


class FakePipeline:
    """Yields frames and hands the run whatever the FSM decided, or nothing.

    `alerts` is the list the fault dropped; `notes` is the list it kept. Both are supplied
    so a test can tell "the flag arrived" from "everything arrived".
    """

    def __init__(self, *, flags: list[Any] | None = None, frames: int = 30) -> None:
        self.frames = frames
        self.flags = flags or []
        self.retain: int | None = 512

    def iter_frames(self, result: Any) -> Any:
        for _ in range(self.frames):
            yield object()
        result.frames_processed = self.frames
        result.alerts.extend(self.flags)


class Exploding:
    """An alert sink that cannot write. The count must survive it."""

    def __init__(self) -> None:
        self.attempts = 0

    def raise_uncertainty(self, code: str, **_: Any) -> Any:
        self.attempts += 1
        raise RuntimeError(f"alerts table unavailable ({code})")


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    from app.core.db import make_session_factory

    return make_session_factory(engine)


def make_upload(factory: Any, tmp_path: Path) -> int:
    path = tmp_path / f"{uuid4().hex[:8]}.mp4"
    path.write_bytes(b"video-bytes")
    with factory() as db:
        asset = MediaAsset(
            kind="UPLOAD_SRC",
            path=str(path),
            size_bytes=11,
            ts_start=datetime.now(UTC),
            retention_until=None,
        )
        db.add(asset)
        db.flush()
        row = Upload(
            filename=path.name,
            size_bytes=11,
            status="QUEUED",
            progress=0.0,
            total_frames=100,
            source_asset_id=asset.id,
        )
        db.add(row)
        db.commit()
        return int(row.id)


def run_upload(factory: Any, tmp_path: Path, pipeline: Any, **kwargs: Any) -> int:
    upload_id = make_upload(factory, tmp_path)
    runner = UploadRunner(
        factory, pipeline_factory=lambda **_: pipeline, progress_every=10, **kwargs
    )
    return int(runner.run(upload_id))


def alerts_for(factory: Any, session_id: int) -> list[Alert]:
    with factory() as db:
        rows = list(
            db.execute(
                sa.select(Alert).where(Alert.session_id == session_id).order_by(Alert.id)
            ).scalars()
        )
        for row in rows:
            db.expunge(row)
        return rows


def notes_of(factory: Any, session_id: int, kind: str | None = None) -> list[dict]:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        notes = list(row.notes or []) if row is not None else []
    return [note for note in notes if kind is None or note.get("kind") == kind]


# ── The sentence, before any database is involved ───────────────────────────


class TestWhatAnUploadsFlagSays:
    """The wording, tested on its own because it is the whole deliverable.

    The rows are a machine record; the note is what the person arguing about the number
    reads. If the sentence does not name which moment to look at, the flag tells them
    only that something somewhere was doubtful — which on a nine-carry load is barely
    better than the silence it replaces.
    """

    def test_the_note_names_every_moment_it_flags(self) -> None:
        """Three distinct moments, three distinct tracks, all named.

        The timestamps are 35.3 / 42.8 / 118.1 — no two equal, and the second is clip 1's
        phantom −1. A change that lists the first flag three times, or reports a constant,
        fails here rather than passing on an accidental match.
        """
        note = flagged_note(THREE_FLAGS)

        assert note is not None
        assert note["kind"] == FLAGGED_NOTE_KIND
        message = note["message"]
        for flag in THREE_FLAGS:
            assert f"track {flag.track_id}" in message, message
            assert f"{flag.ts:.1f}s" in message, message
        # And the three are distinct in the sentence, not one moment repeated.
        assert "35.3s" in message and "42.8s" in message and "118.1s" in message

    def test_nothing_flagged_says_nothing(self) -> None:
        """AC4. The half of this feature most likely to be broken by over-eagerness.

        An upload the FSM was confident about all the way through gains no note. Compared
        against the test above, which is the same call with a non-empty list: the two
        differ only in the evidence, so a change that returns a note regardless has to
        fail one of them.
        """
        assert flagged_note([]) is None

    def test_the_missing_video_is_stated(self) -> None:
        """AC2. An upload flag with nothing to open must say so, not imply it."""
        note = flagged_note([THREE_FLAGS[1]])

        assert note is not None
        assert NO_CLIP_SENTENCE in note["message"]
        # The words, not just the constant: a sentence that said "no clip is available"
        # would read as a file that went missing. This says none was ever recorded.
        assert "no video to watch back" in NO_CLIP_SENTENCE
        assert "without anything recording it" in NO_CLIP_SENTENCE

    def test_the_number_in_the_sentence_is_the_number_flagged(self) -> None:
        """One is not "1 counts", and four is not "1 count". Two different values, and a
        hard-coded either way fails one of them."""
        one = flagged_note([THREE_FLAGS[0]])
        four = flagged_note([*THREE_FLAGS, Flag("UNCERTAIN_CROSSING", 44, 9.5)])

        assert one is not None and four is not None
        assert one["message"].startswith("1 count in this analysis was flagged as doubtful")
        assert four["message"].startswith("4 counts in this analysis were flagged as doubtful")

    def test_a_long_list_stops_and_says_how_many_it_did_not_name(self) -> None:
        """A two-hour file can flag dozens. A sentence naming forty of them is a sentence
        nobody finishes, which is the same failure as saying nothing, slower.

        The timestamps are one per second so `MAX_LISTED` boundary is a distinct value on
        each side: the last one listed is 10.0s and the first one dropped is 11.0s.
        """
        many = [Flag("UNCERTAIN_CROSSING", index, float(index)) for index in range(1, 15)]

        note = flagged_note(many)

        assert note is not None
        message = note["message"]
        assert message.startswith("14 counts in this analysis were flagged as doubtful")
        assert f"and {14 - MAX_LISTED} more" in message
        assert f"{float(MAX_LISTED):.1f}s" in message, "the last one it can name is named"
        assert f"{float(MAX_LISTED + 1):.1f}s" not in message, "the first one over the cap is not"

    def test_the_row_message_carries_the_position_in_the_file(self) -> None:
        """The only locator an upload has.

        A live flag is findable by its own wall-clock time; an upload's exists only at a
        point in the file somebody chose to upload. `on_uncertainty` is handed the wall
        clock (it is what a ring buffer is indexed by), which is why this path reads
        `FsmAlert.ts` instead.
        """
        message = alert_message(THREE_FLAGS[1])

        assert "42.8s into the uploaded video" in message
        assert "track 12" in message
        assert "track lost from EXIT_PENDING" in message, "the FSM's own detail is kept"
        # Not the same sentence as its neighbour: the code decides the words.
        assert alert_message(THREE_FLAGS[0]) != message

    def test_every_code_the_fsm_can_raise_has_operator_wording(self) -> None:
        """A new FSM code must not fall silently through to the vague default.

        Read off `counting_fsm.AlertCode` rather than listed here, so adding a fourth code
        to the FSM and not to `WORDING` fails this instead of shipping "a count could not
        be judged with confidence" for a specific, nameable event.
        """
        from typing import get_args

        from app.vision.counting_fsm import AlertCode

        codes = set(get_args(AlertCode))
        assert codes, "the literal is the source of this list"
        assert codes <= set(WORDING), f"no operator wording for {sorted(codes - set(WORDING))}"
        # And the words differ per code — one sentence reused for all three would tell an
        # operator nothing about which kind of doubt this is.
        used = [WORDING[code] for code in sorted(codes)]
        assert len(set(used)) == len(used)
        assert UNKNOWN_WORDING not in used

    def test_the_wording_carries_no_jargon(self) -> None:
        """The words the mill uses. Checked because every earlier attempt at a message in
        this project reached for the words in the code instead."""
        note = flagged_note(THREE_FLAGS)
        assert note is not None
        for word in ("FSM", "UNCERTAIN_", "zone", "bbox", "state", "FS-601", "buffer"):
            assert word.lower() not in note["message"].lower(), note["message"]


# ── The wiring: does it reach the record ────────────────────────────────────


class TestTheFlagReachesTheRecord:
    """AC1 and AC3, on the real database and through the real `UploadRunner.run`."""

    def test_an_upload_that_raised_uncertainties_writes_a_row_for_each(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The fault, directly. Three raised, three rows, and the codes are the FSM's."""
        session_id = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS))

        rows = alerts_for(factory, session_id)
        assert len(rows) == 3, f"three uncertainties raised, {len(rows)} rows written"
        assert [row.code for row in rows] == [flag.code for flag in THREE_FLAGS]
        # Point-in-time, like the live path: closed at once so a passed moment cannot pin
        # a banner to every screen, and unreviewed so it stays in the FS-604 queue.
        assert all(row.ended_at is not None for row in rows)
        assert all(row.reviewed_at is None for row in rows)
        # NULL camera, as every other upload write is: no camera produced these frames,
        # and 0 is a foreign key to a real camera row.
        assert all(row.camera_id is None for row in rows)

    def test_the_count_the_api_reports_stops_being_zero(self, factory: Any, tmp_path: Path) -> None:
        """AC3, in the number the load page actually shows.

        `alert_count` is this query, not the alerts list — asserting on the rows alone
        would pass while the figure on screen stayed 0 for a session-id or grouping
        mistake. Paired with a clean run in the same test so the two are different values
        rather than one number checked against itself.
        """
        from app.api.routers.sessions import _alert_counts

        flagged = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS))
        clean = run_upload(factory, tmp_path, FakePipeline(flags=[]))

        with factory() as db:
            counts = _alert_counts(db, [flagged, clean])

        assert counts.get(flagged, (0, 0)) == (3, 3), "three flagged, three unreviewed"
        assert clean not in counts, "a clean upload has no alert rows at all"

    def test_the_load_record_carries_the_sentence(self, factory: Any, tmp_path: Path) -> None:
        """AC1. The rows are not rendered on a load's own page; this note is."""
        session_id = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS))

        notes = notes_of(factory, session_id, FLAGGED_NOTE_KIND)
        assert len(notes) == 1, "one sentence, not one per flag"
        assert "42.8s" in notes[0]["message"]
        assert NO_CLIP_SENTENCE in notes[0]["message"]
        # And the record it lands on is the upload's own session, not a live one (FS-809).
        with factory() as db:
            assert db.get(SessionRow, session_id).type == "UPLOAD"

    def test_a_clean_upload_gains_nothing(self, factory: Any, tmp_path: Path) -> None:
        """AC4, on the real path.

        The same run as the tests above with one thing changed — the FSM raised nothing —
        so a fix that marks every completed upload cannot pass both. The upload's own
        bookkeeping note is asserted present in the same breath, because "no notes at all"
        would also satisfy a broken assertion and would mean something else had broken.
        """
        session_id = run_upload(factory, tmp_path, FakePipeline(flags=[]))

        assert alerts_for(factory, session_id) == []
        assert notes_of(factory, session_id, FLAGGED_NOTE_KIND) == []
        kinds = {note["kind"] for note in notes_of(factory, session_id)}
        assert "UPLOAD_SOURCE" in kinds, "the run still recorded which file it analysed"

    def test_the_coverage_note_still_comes_first(self, factory: Any, tmp_path: Path) -> None:
        """SAC-75/76 kept its place. That sentence can mean the number above it was never a
        measurement, so it stays at the top of the record; this one names a part of a
        measurement worth checking and sits after it."""
        session_id = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS))

        kinds = [note["kind"] for note in notes_of(factory, session_id)]
        assert kinds[0] == "UPLOAD_SOURCE", "written when the session opened"
        assert FLAGGED_NOTE_KIND in kinds
        assert kinds[-1] == FLAGGED_NOTE_KIND
        # And it is not one of the coverage kinds: a reader must be able to tell "there was
        # no truck bed" from "one of these nine carries is doubtful" (SAC-79 vs SAC-75/76).
        from app.services.counting_region import COUNT_COVERAGE_KINDS

        assert FLAGGED_NOTE_KIND not in COUNT_COVERAGE_KINDS

    def test_a_flag_that_cannot_be_written_does_not_lose_the_count(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The live path's rule, held here too: a flag failing must not cost the count.

        Somebody is waiting on the number. Losing it to a failed row would be a worse
        outcome than the row that could not be written — so the run completes, the attempt
        is made for every flag, and the note still says what was doubtful.
        """
        sink = Exploding()

        session_id = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS), alerts=sink)

        assert sink.attempts == 3, "it tried for each, rather than giving up on the first"
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.status == "COMPLETED"
        assert notes_of(factory, session_id, FLAGGED_NOTE_KIND), "the sentence still landed"


# ── The absent clip, on the row a reviewer reads ────────────────────────────


class TestTheAbsentClipIsStated:
    """AC2 and AC5 together, because they are the same assertion from two sides.

    Both paths write "there is no footage". They write it for **different reasons**, and a
    row that borrowed the other's reason would be false. The live rows say the product
    owner withdrew clips (SAC-57); an upload's say a replayed file had nothing recording
    it. These tests fail if either reason goes missing, and if the two ever become one.
    """

    @pytest.fixture()
    def live_session(self, factory: Any) -> int:
        from app.models import LoadingArea

        with factory() as db:
            area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            row = SessionRow(
                type="LIVE",
                area_id=area.id,
                vehicle_label="Vehicle 1",
                status="ACTIVE",
                started_at=datetime.now(UTC),
            )
            db.add(row)
            db.commit()
            return int(row.id)

    def test_every_upload_row_says_why_there_is_no_footage(
        self, factory: Any, tmp_path: Path
    ) -> None:
        session_id = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS))

        rows = alerts_for(factory, session_id)
        assert rows
        for row in rows:
            assert row.evidence_asset_id is None
            assert row.extra is not None
            assert row.extra["evidence"] == "not_recorded"
            assert row.extra["evidence_reason"] == NO_CLIP_EVIDENCE["evidence_reason"]
            assert "nothing recording it" in row.extra["evidence_reason"]

    def test_each_row_carries_its_own_position_in_the_file(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Three flags, three different `video_ts`. A single constant — or the last one
        written over all three — is what this catches, and it is the realistic mistake:
        the loop variable is right there."""
        session_id = run_upload(factory, tmp_path, FakePipeline(flags=THREE_FLAGS))

        stamps = [row.extra["video_ts"] for row in alerts_for(factory, session_id)]
        assert stamps == [35.34, 42.78, 118.06]

    def test_a_live_flag_keeps_the_live_reason(self, factory: Any, live_session: int) -> None:
        """AC5. `camera_worker` passes no `extra`, and its rows must be exactly what they
        were: the product owner's withdrawal, not an upload's missing recorder."""
        row = AlertService(factory).raise_uncertainty(
            "UNCERTAIN_ASSIGNMENT",
            session_id=live_session,
            camera_id=None,
            message="tie-break used between Vehicle 1 and Vehicle 2 (track 4)",
        )

        with factory() as db:
            stored = db.get(Alert, row.id)
            assert stored.extra["evidence"] == "not_recorded"
            assert "withdrawn by the product owner" in stored.extra["evidence_reason"]
            assert stored.extra["evidence_reason"] != NO_CLIP_EVIDENCE["evidence_reason"]
            assert "video_ts" not in stored.extra, "a live flag has no position in a file"

    def test_the_two_reasons_are_different_facts(self) -> None:
        """Stated as its own assertion because it is the design decision, and because a
        later tidy-up that made one of them reference the other would erase it silently."""
        assert AlertService.NO_EVIDENCE["evidence_reason"] != NO_CLIP_EVIDENCE["evidence_reason"]
        assert (
            AlertService.NO_EVIDENCE["evidence"] == NO_CLIP_EVIDENCE["evidence"] == "not_recorded"
        )

    def test_a_caller_with_something_to_add_cannot_drop_the_evidence(
        self, factory: Any, live_session: int
    ) -> None:
        """`extra` is merged over `NO_EVIDENCE`, never substituted for it.

        The mutation this exists for is one character: `extra or NO_EVIDENCE`. It passes
        every test above — the upload path supplies both keys itself — and it means the
        next caller that passes only a position writes a row with no evidence statement on
        it, which is the blank column the whole decision was made to avoid.
        """
        row = AlertService(factory).raise_uncertainty(
            "UNCERTAIN_CROSSING",
            session_id=live_session,
            camera_id=None,
            message="a crossing at 61.5s",
            extra={"video_ts": 61.5},
        )

        with factory() as db:
            stored = db.get(Alert, row.id)
            assert stored.extra["video_ts"] == 61.5
            assert stored.extra["evidence"] == "not_recorded"
            assert stored.extra["evidence_reason"], "merged, not replaced"


# ── The page that has to render it ──────────────────────────────────────────


class TestTheLoadPageRendersIt:
    """A kind the page does not match is a note nobody sees.

    Read out of the real files, in the manner of `test_unexplained_zero.py` and
    `test_palette_parity.py`: the weaker claim that the declarations agree, which catches
    the realistic mistake — editing one of them.
    """

    @staticmethod
    def _caveats() -> str:
        return (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Caveats.tsx"
        ).read_text(encoding="utf-8")

    @staticmethod
    def _declared(source: str, name: str) -> set[str]:
        body = source.split(f"{name} = [", 1)[1].split("]", 1)[0]
        return {value.strip().strip("'\"") for value in body.split(",") if value.strip()}

    def test_the_page_matches_the_kind_this_module_writes(self) -> None:
        rendered = self._declared(self._caveats(), "FLAGGED_EVENT_NOTE_KINDS")

        assert rendered == {FLAGGED_NOTE_KIND}, (
            f"the load page renders {sorted(rendered)} but this path writes {FLAGGED_NOTE_KIND}"
        )

    def test_the_load_page_actually_calls_the_renderer(self) -> None:
        """A second declaration nothing renders would satisfy the test above and show the
        operator nothing — the same fault as the discarded alert, one layer further out."""
        source = (
            Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "LoadDetail.tsx"
        ).read_text(encoding="utf-8")

        assert "<FlaggedCountNotes load={detail} />" in source
        assert "FlaggedCountNotes" in source.split("from '../components/Caveats'", 1)[0], (
            "the component is rendered but never imported"
        )

    def test_the_flagged_list_and_the_coverage_list_stay_apart(self) -> None:
        """SAC-79's distinction, pinned in the file that renders both.

        A coverage note explains why a count could not be attempted; this says an event
        inside a count is doubtful. One list holding both would render them in one voice
        and lose exactly what SAC-75/76 were about.
        """
        from app.services.counting_region import COUNT_COVERAGE_KINDS

        source = self._caveats()
        coverage = self._declared(source, "COUNT_NOTE_KINDS")
        flagged = self._declared(source, "FLAGGED_EVENT_NOTE_KINDS")

        assert coverage == set(COUNT_COVERAGE_KINDS), "the coverage list is unchanged"
        assert flagged & coverage == set(), f"{sorted(flagged & coverage)} is in both lists"


# ── The live path, which must be exactly where it was ───────────────────────


class TestTheLivePathIsUnchanged:
    """AC5. This ticket adds a consumer; it must not disturb the one that existed.

    `camera_worker.run()` wires `on_uncertainty` for a primary camera with a session open,
    and that wiring had no test at all — `grep -rn on_uncertainty tests/` found nothing
    before this. So the fix that closes the upload hole could have quietly broken the live
    one and every suite would still have been green.

    Driven in-process against the REAL `run()`, with only `build_pipeline` stubbed — the
    same seam `test_camera_worker_process.py` uses, and for the same reason: the real one
    loads two ONNX models and opens a capture, neither of which this question needs.
    Everything the wiring itself touches is real, including the database it writes to.
    """

    @pytest.fixture()
    def live_camera(self, factory: Any) -> tuple[int, int]:
        """A primary camera with a load open on its bay — the only state that wires it."""
        from app.models import Camera, LoadingArea

        with factory() as db:
            area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            camera = Camera(
                name=f"cam-{uuid4().hex[:6]}",
                area_id=area.id,
                stream_url="rtsp://fixture/1",
                is_primary=True,
                status="OK",
            )
            session = SessionRow(
                type="LIVE",
                area_id=area.id,
                vehicle_label="Vehicle 1",
                status="ACTIVE",
                started_at=datetime.now(UTC),
            )
            db.add_all([camera, session])
            db.commit()
            return int(camera.id), int(session.id)

    @staticmethod
    def _drive(monkeypatch: Any, factory: Any, camera_id: int, *, primary: bool) -> list[Any]:
        """Run the real worker over a stub pipeline; return what it wired, if anything."""
        import app.vision.camera_worker as worker

        wired: list[Any] = []

        class StubPipeline:
            """Only the surface `run()` touches."""

            def __init__(self) -> None:
                self.sink = None
                self.health = None
                self.source = object()  # no `on_waiting`, so run() leaves it alone
                # SAC-103: run() publishes pipeline.detector's model name at start-up; a
                # faithful stand-in for CameraPipeline carries a detector.
                self.detector = type(
                    "StubDetector",
                    (),
                    {"model_version_name": "scripted-test-detector", "fallback_active": False},
                )()
                self.session_id = worker.NO_SESSION
                self.opening_counters = (0, 0)
                self.retain = 512
                self.calibration = None
                self.on_uncertainty = None

            def seed_counters(self, loaded: int, removed: int) -> None:
                pass

            def iter_frames(self, result: Any) -> Any:
                # Captured HERE, inside the loop, because that is the only moment the
                # wiring is live: `run()` sets it just before this call.
                wired.append(self.on_uncertainty)
                return iter(())

        monkeypatch.setattr(worker, "_stop_on_sigterm", lambda: None)
        monkeypatch.setattr(worker, "build_pipeline", lambda *a, **k: StubPipeline())
        monkeypatch.setattr(worker, "make_session_factory", lambda _engine: factory)
        monkeypatch.setattr(worker, "make_engine", lambda _url: None)
        if not primary:
            with factory() as db:
                from app.models import Camera

                db.get(Camera, camera_id).is_primary = False
                db.commit()
        worker.run(camera_id)
        return wired

    def test_a_live_uncertainty_still_writes_a_row_with_its_evidence(
        self, factory: Any, monkeypatch: Any, live_camera: tuple[int, int]
    ) -> None:
        """The wiring, and then the row it produces. Both halves, because a callback that
        is present and writes nothing is the fault this ticket is about."""
        camera_id, session_id = live_camera

        wired = self._drive(monkeypatch, factory, camera_id, primary=True)

        assert wired and wired[0] is not None, "the primary lost its uncertainty wiring"
        wired[0]("UNCERTAIN_CROSSING", 7, "confidence 0.44 below commit threshold", 1_760_000_000.0)

        rows = alerts_for(factory, session_id)
        assert len(rows) == 1, "the live callback wrote no alert row"
        assert rows[0].code == "UNCERTAIN_CROSSING"
        assert rows[0].camera_id == camera_id, "a live flag names the camera that raised it"
        assert "track 7" in rows[0].message
        # Its own evidence statement, in the live path's words — the product owner's
        # withdrawal (SAC-57), NOT an upload's missing recorder. A test that only checked
        # for "some evidence key" would pass with the two swapped.
        assert rows[0].extra["evidence"] == "not_recorded"
        assert "withdrawn by the product owner" in rows[0].extra["evidence_reason"]
        assert rows[0].extra["evidence_reason"] != NO_CLIP_EVIDENCE["evidence_reason"]

    def test_a_secondary_camera_still_files_nothing(
        self, factory: Any, monkeypatch: Any, live_camera: tuple[int, int]
    ) -> None:
        """The other half of the live rule (FS-501): a secondary runs the same FSM for
        failover warmth, so wiring it too would file two rows per ambiguous crossing and
        double the review queue. Same fixture as the test above with one flag flipped, so
        the two answers are different values rather than one checked against itself."""
        camera_id, session_id = live_camera

        wired = self._drive(monkeypatch, factory, camera_id, primary=False)

        assert wired == [None], "a secondary was wired to raise uncertainties"
        assert alerts_for(factory, session_id) == []
