"""SAC-130. The wiring, not the rule: the sentence has to reach the load's record.

A separate file from `test_line_placement.py` on purpose. That file proves the rule over
event streams in memory and needs no database; this one proves the ONE line in
`uploads._analyse` that calls it, against real `count_events` rows through the real
`UploadRunner`. The distinction matters because the last time this project added a detector
and wired it in, review deleted the wiring line and every one of ten test suites still
passed (SAC-92, blocker B3). A rule nothing calls is a rule that does not exist.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from app.core.db import make_session_factory
from app.models import CountEvent, MediaAsset, SessionRow, Upload
from app.services.line_placement import FAULT_ALONG_PATH, FAULT_WENT_BACKWARDS
from app.services.uploads import UploadRunner

#: The crossings MEASURED off the owner's clip through the shipping detector, tracker and
#: LineCrossingCounter on the line that camera is calibrated with — `Unload point North
#: out`, window 33-48 s, hand count 5 carries. `video_ts` is MEDIA time, which is what the
#: pairing must read; the `ts` column beside it is the wall clock (DR-104).
MEASURED = (
    ("REMOVE", 1, 36.66),
    ("LOAD", 1, 37.14),
    ("REMOVE", 4, 47.05),
)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


class _Calibration:
    """Only what `_line_notes` reads off it. `counting_line` is the whole switch."""

    def __init__(self, *, counting_line: object | None) -> None:
        self.counting_line = counting_line


class _Pipeline:
    """A pipeline that decodes nothing, because this test is about the notes.

    `_analyse` reads `retain`, `iter_frames` and `calibration` off it and nothing else on
    this path, and a run that yields no frames still reaches the note block — which is
    exactly the run that must still explain itself.
    """

    def __init__(self, *, counting_line: object | None, fsm_note: object | None = None) -> None:
        self.retain: object | None = None
        self.calibration = _Calibration(counting_line=counting_line)
        self._fsm_note = fsm_note

    def iter_frames(self, result: Any) -> Any:  # noqa: ANN401
        # `_analyse` composes its own per-track notes from `result.notes`. Contributing one
        # here is what makes the INSERTION POSITION of the line notes observable at all: with
        # an empty `result.notes` the ordering rationale in `_analyse` cannot be tested, and
        # review found the mutation `insert(0, note)` -> `extend(...)` surviving green.
        if self._fsm_note is not None:
            result.notes.append(self._fsm_note)
        return iter(())


def _seed(
    factory: Any,
    crossings: tuple[tuple[str, int, float], ...],
    tmp_path: Path,
    *,
    preexisting: bool = False,
) -> tuple:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"not really a video")
    with factory() as db:
        asset = MediaAsset(
            kind="UPLOAD_SRC",
            path=str(video),
            size_bytes=video.stat().st_size,
            ts_start=datetime.now(UTC),
            retention_until=None,
        )
        db.add(asset)
        db.flush()
        upload = Upload(
            filename=video.name,
            size_bytes=video.stat().st_size,
            status="PROCESSING",
            progress=0.0,
            total_frames=10,
            source_asset_id=asset.id,
            camera_id=None,
        )
        session = SessionRow(
            type="UPLOAD",
            vehicle_label="Vehicle 1",
            status="PROCESSING",
            started_at=datetime.now(UTC),
            notes=[],
            # The direction rule is gated on this: a truck that arrived part-loaded has a net
            # that is a legitimate delta. Set explicitly rather than left to the column
            # default, because which value this is decides the whole verdict.
            preexisting_sacks=preexisting,
        )
        db.add_all([upload, session])
        db.flush()
        for kind, track_id, media_ts in crossings:
            db.add(
                CountEvent(
                    session_id=session.id,
                    camera_id=None,
                    track_id=track_id,
                    vehicle_label="Vehicle 1",
                    type=kind,
                    ts=datetime.now(UTC),
                    confidence=0.9,
                    extra={"video_ts": media_ts, "vehicle_key": "counting-line"},
                )
            )
        db.commit()
        return int(upload.id), int(session.id), video


def _notes_after_analysis(
    factory: Any,
    tmp_path: Path,
    *,
    counting_line: object | None,
    crossings: tuple = MEASURED,
    preexisting: bool = False,
) -> list[dict]:
    upload_id, session_id, video = _seed(factory, crossings, tmp_path, preexisting=preexisting)
    runner = UploadRunner(
        factory,
        pipeline_factory=lambda **_: _Pipeline(counting_line=counting_line),
        progress_every=5,
    )
    runner._analyse(upload_id, session_id, video, 10, None)  # noqa: SLF001
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        return list(row.notes or [])


class TestTheSentenceReachesTheLoadsRecord:
    def test_both_faults_land_on_sessions_notes(self, factory: Any, tmp_path: Path) -> None:
        """`sessions.notes` is what `GET /api/sessions/{id}` returns.

        It is NOT by itself proof the sentence reaches a screen, and an earlier version of
        this docstring claimed it was. `Caveats.tsx` matches notes against explicit kind
        allowlists, so a note here with a kind on no list renders as nothing at all — which
        is what the first version of SAC-130 shipped. That correspondence is pinned by
        `test_alert_surface.py`'s
        `test_every_note_kind_the_server_writes_is_rendered_by_something`, and this test
        proves only the half it can see: the note is written.
        """
        kinds = [
            note["kind"]
            for note in _notes_after_analysis(factory, tmp_path, counting_line=object())
        ]
        assert FAULT_WENT_BACKWARDS in kinds
        assert FAULT_ALONG_PATH in kinds

    def test_the_inverted_note_carries_the_figure_and_the_screen(
        self, factory: Any, tmp_path: Path
    ) -> None:
        notes = _notes_after_analysis(factory, tmp_path, counting_line=object())
        said = next(n["message"] for n in notes if n["kind"] == FAULT_WENT_BACKWARDS)
        assert "-1" in said
        assert "Calibration" in said

    def test_a_camera_with_no_counting_line_gains_no_note(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The guard is load-bearing. A zone-counted camera's LOAD/REMOVE pattern means
        something else, and a sentence naming a line it has none of is worse than silence.
        """
        notes = _notes_after_analysis(factory, tmp_path, counting_line=None)
        assert [n for n in notes if n["kind"] in (FAULT_WENT_BACKWARDS, FAULT_ALONG_PATH)] == []

    def test_a_correctly_counted_load_gains_no_note(self, factory: Any, tmp_path: Path) -> None:
        """Six sacks carried on across a well-placed line. The record stays bare."""
        clean = tuple(("LOAD", i, 3.0 * i) for i in range(6))
        notes = _notes_after_analysis(factory, tmp_path, counting_line=object(), crossings=clean)
        assert [n for n in notes if n["kind"] in (FAULT_WENT_BACKWARDS, FAULT_ALONG_PATH)] == []

    def test_the_pairing_reads_media_time_and_not_the_wall_clock(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """Every row's `ts` column is written `datetime.now(UTC)` microseconds apart, so a
        pairing that read the column would find every load oscillating. These crossings are
        two minutes apart in MEDIA time and must pair as nothing.
        """
        spread = (("LOAD", 1, 0.0), ("REMOVE", 1, 120.0), ("LOAD", 2, 240.0))
        notes = _notes_after_analysis(factory, tmp_path, counting_line=object(), crossings=spread)
        assert [n for n in notes if n["kind"] == FAULT_ALONG_PATH] == []


class TestTheWiringMutationsREVIEWFoundSurviving:
    """Four mutations that left the suite green in the first version."""

    def test_the_track_id_column_reaches_the_pairing(self, factory: Any, tmp_path: Path) -> None:
        """`track_id=int(track_id)` -> `track_id=0` survived, so nothing proved the column
        was wired. Same-track pairing is the module's central rule: with every crossing
        collapsed onto track 0, two DIFFERENT sacks crossing opposite ways pair as one sack
        reversing, and the along-path fault fires on ordinary traffic.
        """
        two_sacks = (("LOAD", 11, 5.0), ("REMOVE", 22, 5.3), ("LOAD", 33, 20.0))
        notes = _notes_after_analysis(
            factory, tmp_path, counting_line=object(), crossings=two_sacks, preexisting=False
        )
        assert [n for n in notes if n["kind"] == FAULT_ALONG_PATH] == [], (
            "two different sacks are not one sack reversing; if track_id is not wired they "
            "all become track 0 and this fires"
        )

    def test_a_part_loaded_truck_gains_no_backwards_note(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """The `preexisting_sacks` read, end to end. Same crossings as the measured stream —
        net -1 — but the truck arrived with sacks on it, so the net is a delta and correct."""
        notes = _notes_after_analysis(factory, tmp_path, counting_line=object(), preexisting=True)
        assert [n for n in notes if n["kind"] == FAULT_WENT_BACKWARDS] == []

    def test_an_unreadable_count_events_leaves_the_analysis_alive_and_says_nothing(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """`except SQLAlchemyError: return []` was completely untested — mutating it to
        `except ZeroDivisionError:` left the suite green.

        Silence is the right answer here (the channel's default state is already no note, so
        nothing affirmative is fabricated) but losing the whole analysis is not, and that is
        what an uncaught error would do.
        """
        upload_id, session_id, video = _seed(factory, MEASURED, tmp_path)

        def exploding(*_args: Any, **_kwargs: Any) -> Any:
            raise SQLAlchemyError("count_events is unreadable")

        runner = UploadRunner(
            factory,
            pipeline_factory=lambda **_: _Pipeline(counting_line=object()),
            progress_every=5,
        )
        runner._factory = exploding  # noqa: SLF001
        assert runner._line_notes(_Pipeline(counting_line=object()), session_id) == []  # noqa: SLF001

    def test_the_notes_keep_the_shape_every_other_note_has(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """`Caveats.tsx` keys each rendered note on `note.at`, the archive JSON carries it, and
        the frontend type is `at?: string`.

        An earlier version wrote `"at": None`, copying `_analyse`'s per-track notes — the one
        writer in `services/` that does. Every other writer, `counting_region.note()`
        included, puts a real ISO timestamp there, and `tsc` rejected `null` against the
        declared type. So the value is pinned as a parseable timestamp, not merely present.
        """
        from datetime import datetime

        notes = _notes_after_analysis(factory, tmp_path, counting_line=object())
        ours = [n for n in notes if n["kind"] in (FAULT_WENT_BACKWARDS, FAULT_ALONG_PATH)]
        assert ours, "nothing to check"
        for note in ours:
            assert set(note) == {"kind", "message", "at"}, note
            assert isinstance(note["at"], str), note
            datetime.fromisoformat(note["at"])  # raises if it is not a real timestamp


class TestTheLineNotesComeBeforeThePerTrackNotes:
    def test_a_verdict_on_the_whole_load_is_read_before_a_note_about_one_track(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """`_analyse` inserts the line notes at position 0, ahead of the FSM's per-track
        notes, for the reason the region note gives: a reader scanning the record must not
        have to get past a list of per-track notes to reach the sentence that says whether
        the number above them means anything.

        Review found `insert(0, note)` -> `extend(...)` surviving green, because no test had a
        per-track note for the line notes to be ordered against.
        """
        from types import SimpleNamespace

        upload_id, session_id, video = _seed(factory, MEASURED, tmp_path)
        note = SimpleNamespace(kind="GHOST_EXIT", track_id=7, ts=12.0)
        runner = UploadRunner(
            factory,
            pipeline_factory=lambda **_: _Pipeline(counting_line=object(), fsm_note=note),
            progress_every=5,
        )
        runner._analyse(upload_id, session_id, video, 10, None)  # noqa: SLF001
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None
            kinds = [n["kind"] for n in (row.notes or [])]
        assert "GHOST_EXIT" in kinds, "the per-track note must be there or this proves nothing"
        assert kinds.index(FAULT_WENT_BACKWARDS) < kinds.index("GHOST_EXIT")
        assert kinds.index(FAULT_ALONG_PATH) < kinds.index("GHOST_EXIT")


class TestAnUnknownIsNotSpentAsAFact:
    """M-E. `preexisting_sacks is False` vs `is not True` — the SAC-92 distinction, executable.

    Review's mutation sweep found this one surviving: swapping `is False` for `is not True`
    left every test green, and the two differ exactly when the value is **unknown**. `is not
    True` would read an absent or unreadable row as "the truck arrived empty", which is the
    one value that buys the direction verdict — spending an unknown to tell an operator their
    calibration is wrong. That is SAC-92's mistake with a different subject.
    """

    def test_a_session_row_that_is_not_there_gains_no_backwards_note(
        self, factory: Any, tmp_path: Path
    ) -> None:
        """`preexisting_sacks` is NOT NULL, so the unknown is an ABSENT row, not a null value.

        `db.get` returns None and `getattr(None, "preexisting_sacks", None)` is None — which
        `is False` rejects and `is not True` would accept, and that difference is the whole
        test.

        The state is constructed with a stub rather than in the database, and honestly so: an
        earlier version of this test claimed crossings can outlive their session row "by
        design, because `count_events.camera_id` is nullable". That reasoning is about
        `camera_id`. `count_events.session_id` is a `ForeignKey("sessions.id")` with no
        `ondelete`, and nothing in the codebase deletes a `SessionRow`, so the state is
        UNREACHABLE through the product. It is still worth guarding: the guard is one
        comparison, and what it protects against is a future caller that reads the flag
        without a row — not a state the schema produces today.
        """
        upload_id, session_id, video = _seed(factory, MEASURED, tmp_path)
        runner = UploadRunner(
            factory,
            pipeline_factory=lambda **_: _Pipeline(counting_line=object()),
            progress_every=5,
        )
        notes = runner._line_notes(_Pipeline(counting_line=object()), session_id)  # noqa: SLF001
        assert [n for n in notes if n["kind"] == FAULT_WENT_BACKWARDS], (
            "with the row present the verdict must fire, or the assertion below proves nothing"
        )

        class _NoRow:
            """A factory whose session lookup finds nothing, everything else unchanged."""

            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def __call__(self) -> Any:
                session = self._inner()
                real_get = session.get

                def get(model: Any, ident: Any) -> Any:
                    return None if model is SessionRow else real_get(model, ident)

                session.get = get
                return session

        runner._factory = _NoRow(factory)  # noqa: SLF001
        notes = runner._line_notes(_Pipeline(counting_line=object()), session_id)  # noqa: SLF001
        assert [n for n in notes if n["kind"] == FAULT_WENT_BACKWARDS] == [], (
            "no session row means preexisting_sacks is UNKNOWN, not False. An unknown must "
            "not be read as 'the truck arrived empty' — that is the value that buys the "
            "verdict."
        )
        assert [n for n in notes if n["kind"] == FAULT_ALONG_PATH], (
            "the along-path fault needs no such flag and must still be reported"
        )
