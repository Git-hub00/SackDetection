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


class TestTheTwoLineTestsAgree:
    """`camera_worker.LoadCoverage` restates `Calibration.counts_on_a_line`, so pin them.

    SAC-157 round 5. `LoadCoverage.__init__` reads
    `getattr(calibration, "counting_line", None) is not None` while `Calibration` answers the
    same question through `counts_on_a_line`, which is defined from `counting_line_in_use` and
    therefore rejects a degenerate line. Two homes for one condition, which
    `CameraPipeline.counting_line_in_use`'s own docstring warns against in as many words:
    "the condition then has two homes that can drift apart".

    **Round 4's review proposed removing one home and that broke NINE tests**, because
    `LoadCoverage` takes a calibration-LIKE object and `test_line_placement_live.py` passes a
    stub carrying only `counting_line`. The restatement is what makes the constructor
    duck-typed, so it stays — and the equality is asserted here instead, on the REAL
    `Calibration`, which is the only place the two could actually diverge.

    The interesting case is the third: a line whose two ends coincide has no side to cross,
    so `counting_line_in_use` refuses it and `counts_on_a_line` is False while the raw
    attribute is set. `Calibration.validate()` refuses such a line at construction, which is
    why the two agree in production — and this test is what says so out loud, so that
    relaxing `validate()` fails here rather than silently giving the live worker a different
    answer from the engine selector.
    """

    @staticmethod
    def _both(**kwargs: object) -> tuple[bool, bool]:
        """(`Calibration.counts_on_a_line`, the live worker's restatement of it)."""
        from app.vision.pipeline import Calibration

        cal = Calibration(
            loading_zone=[(10.0, 10.0), (310.0, 10.0), (310.0, 230.0), (10.0, 230.0)],
            bed_band=(100.0, 190.0),
            **kwargs,  # type: ignore[arg-type]
        )
        restated = getattr(cal, "counting_line", None) is not None
        return cal.counts_on_a_line, restated

    def test_no_line_at_all(self) -> None:
        assert self._both() == (False, False)

    def test_a_usable_line(self) -> None:
        from app.vision.pipeline import CountingLine

        line = CountingLine.from_normalised(
            (0.4, 0.05), (0.4, 0.95), (0.8, 0.5), width=320, height=240
        )
        assert self._both(counting_line=line) == (True, True)

    def test_the_one_input_they_could_disagree_on_cannot_BE_CONSTRUCTED(self) -> None:
        """Both ends in one place: no side to cross, so `counting_line_in_use` refuses it
        while the raw attribute is set — the single input on which the property and the live
        worker's restatement give different answers.

        **`Calibration` refuses it in its own constructor**, not merely in `validate()`, so
        the divergence cannot reach either reader. That is a stronger guarantee than the one
        this class was written expecting, and it is the reason the two homes are safe: they
        are not equal by coincidence, they are equal over every `Calibration` that can exist.

        If a later change moves the line check out of construction into `validate()` alone,
        this test fails and says why — which is the whole point of pinning an equality
        instead of removing one of its sides.
        """
        import pytest as _pytest

        from app.vision.pipeline import Calibration, CountingLine

        degenerate = CountingLine(p1=(100.0, 100.0), p2=(100.0, 100.0), in_sign=1, margin_px=8.0)
        assert degenerate.is_degenerate(), "precondition: this is the divergent input"

        with _pytest.raises(ValueError, match="two ends are in the same place"):
            Calibration(
                loading_zone=[(10.0, 10.0), (310.0, 10.0), (310.0, 230.0), (10.0, 230.0)],
                bed_band=(100.0, 190.0),
                counting_line=degenerate,
            )


#: SAC-157 round 6. Every citation this feature's prose makes of another file's CONTENT,
#: as (citing file, cited file, the text that must be there). A tuple rather than a
#: line-number table on purpose — see `TestEveryCitationResolvesByContent` below.
CONTENT_CITATIONS = (
    (
        "tests/test_pipeline.py",
        "app/services/uploads.py",
        'counts_on_a_line=bool(getattr(calibration, "counts_on_a_line", False)),',
    ),
    (
        "tests/test_pipeline.py",
        "app/vision/camera_worker.py",
        'self._counts_on_a_line = getattr(calibration, "counting_line", None) is not None',
    ),
    (
        "tests/test_live_zero_note.py",
        "app/vision/camera_worker.py",
        'provisional_region=bool(getattr(pipeline, "uses_provisional_region", False)),',
    ),
    (
        "tests/test_live_zero_note.py",
        "app/services/counting_region.py",
        "a clause that changes no note anybody reads is a clause a suite that only",
    ),
    (
        "app/services/counting_region.py",
        "app/services/counting_region.py",
        "Only their wording drifts, and that is SAC-158.",
    ),
    (
        "tests/test_line_placement_wiring.py",
        "app/vision/pipeline.py",
        "has two homes that can drift apart",
    ),
    (
        "app/services/counting_region.py",
        "app/services/counting_region.py",
        'return f"the truck bed marked out for this camera covers nothing on {self.PICTURE}"',
    ),
    (
        "docs/TROUBLESHOOTING.md",
        "frontend/src/pages/Cameras.tsx",
        "counts_sacks: first,",
    ),
    (
        "ops/first-camera.md",
        "frontend/src/components/LoadTable.tsx",
        '<th className="r">Sacks</th>',
    ),
    # SAC-157 round 9. The eight citations this feature's prose still made BY LINE NUMBER,
    # now covered by content as well. Review found them under the docstring below claiming
    # this gate covered everything that depends on a citation: they are not "elsewhere in the
    # tree", they are in this feature's own prose and this PR added them. Every one resolved
    # correctly when review checked — the exposure was that nothing would notice when one
    # stopped, which is precisely how rounds 3, 4 and 5 each shipped a rotten one.
    (
        "app/vision/pipeline.py",
        "app/services/counting_region.py",
        "zero makes somebody investigate; a confidently wrong explanation",
    ),
    (
        "tests/test_pipeline.py",
        "app/services/counting_region.py",
        "zero makes somebody investigate; a confidently wrong explanation",
    ),
    (
        "app/vision/pipeline.py",
        "app/models/tables.py",
        "preexisting_sacks: Mapped[bool] = mapped_column(",
    ),
    (
        "tests/test_pipeline.py",
        "app/vision/camera_worker.py",
        "fsm=counting_engine_for(",
    ),
    (
        "tests/test_live_zero_note.py",
        "app/vision/line_counter.py",
        'LINE_VEHICLE_KEY = "counting-line"',
    ),
    (
        "tests/test_pipeline.py",
        "app/services/line_placement.py",
        "*zone* costs recall, a misplaced *line* can invert the sign",
    ),
    (
        "tests/test_pipeline.py",
        "app/services/upload_worker_main.py",
        "adopt_preexisting_on_start=True,",
    ),
)


#: SAC-157 round 10. The same rows as `CONTENT_CITATIONS`, as an exhaustive pin. Round 9's
#: derived row count (`len(...) >= len(pair set)`) was 16 >= 14 and caught nothing: four rows
#: share a (citing, cited) pair, and review deleted one of those four with the module still
#: green. A second literal is the price of an exhaustive assertion, and it is the right price:
#: the alternative is a gate silenced by dropping a row instead of fixing a citation.
EXPECTED_CITATIONS = (
    (
        "tests/test_pipeline.py",
        "app/services/uploads.py",
        'counts_on_a_line=bool(getattr(calibration, "counts_on_a_line", False)),',
    ),
    (
        "tests/test_pipeline.py",
        "app/vision/camera_worker.py",
        'self._counts_on_a_line = getattr(calibration, "counting_line", None) is not None',
    ),
    (
        "tests/test_live_zero_note.py",
        "app/vision/camera_worker.py",
        'provisional_region=bool(getattr(pipeline, "uses_provisional_region", False)),',
    ),
    (
        "tests/test_live_zero_note.py",
        "app/services/counting_region.py",
        "a clause that changes no note anybody reads is a clause a suite that only",
    ),
    (
        "app/services/counting_region.py",
        "app/services/counting_region.py",
        "Only their wording drifts, and that is SAC-158.",
    ),
    (
        "tests/test_line_placement_wiring.py",
        "app/vision/pipeline.py",
        "has two homes that can drift apart",
    ),
    (
        "app/services/counting_region.py",
        "app/services/counting_region.py",
        'return f"the truck bed marked out for this camera covers nothing on {self.PICTURE}"',
    ),
    ("docs/TROUBLESHOOTING.md", "frontend/src/pages/Cameras.tsx", "counts_sacks: first,"),
    (
        "ops/first-camera.md",
        "frontend/src/components/LoadTable.tsx",
        '<th className="r">Sacks</th>',
    ),
    (
        "app/vision/pipeline.py",
        "app/services/counting_region.py",
        "zero makes somebody investigate; a confidently wrong explanation",
    ),
    (
        "tests/test_pipeline.py",
        "app/services/counting_region.py",
        "zero makes somebody investigate; a confidently wrong explanation",
    ),
    (
        "app/vision/pipeline.py",
        "app/models/tables.py",
        "preexisting_sacks: Mapped[bool] = mapped_column(",
    ),
    ("tests/test_pipeline.py", "app/vision/camera_worker.py", "fsm=counting_engine_for("),
    (
        "tests/test_live_zero_note.py",
        "app/vision/line_counter.py",
        'LINE_VEHICLE_KEY = "counting-line"',
    ),
    (
        "tests/test_pipeline.py",
        "app/services/line_placement.py",
        "*zone* costs recall, a misplaced *line* can invert the sign",
    ),
    (
        "tests/test_pipeline.py",
        "app/services/upload_worker_main.py",
        "adopt_preexisting_on_start=True,",
    ),
)


class TestEveryCitationResolvesByContent:
    """SAC-157 round 6 (blocker 2). **A line number is not a citation of a moving file.**

    Rounds 3, 4 and 5 each shipped a citation of a file position that had moved, and the
    rot compounded: round 4 fabricated one, round 5's fix for it named a second wrong range
    because round 5 had inserted thirteen lines above the sentence in the same commit, and
    review then found three more that round 5's own +18-line comment block had displaced —
    all in prose about `counts_on_a_line`, and each landing on a blank line, a decorator, a
    docstring delimiter or an unrelated `return`.

    Nothing caught any of them. `test_every_test_name_cited_in_shipped_prose_exists` checks
    `test_*` names in `ops/` and `docs/` only; no gate has ever read a `file.py:NN`.

    A line-number table would not fix it either — that was `CITED_LINES` in
    `test_packaging.py`, whose four numbers were re-derived five times in two days and broke
    a sixth time in this round. SAC-161 retired it in the same commit as this class, for the
    same reason and to the same shape: `CITED_TOKENS` cites a token and its count. So both
    gates now cite by CONTENT — here the enclosing property or method by name plus the text
    itself. Content moves with the line, and this asserts the text is still there.

    Scope is this feature's prose, which is what the rotten rounds were — and round 9 had to
    widen it, because the claim that used to stand here was false. It said the remaining
    line-number citations were "elsewhere in the tree"; eight of them were in this feature's
    own prose, added by this PR, resolving correctly and covered by nothing. Every citation
    this PR makes is now a row above, whether the prose gives a line number beside it or not.

    Line numbers are still written next to some of them, and deliberately: a reader following
    a citation wants somewhere to start, and a number that is right today earns its place as
    long as the CONTENT is what the gate holds. What must never happen again is a citation
    whose only anchor is a position in a file that moves.
    """

    def test_no_row_can_be_deleted_instead_of_fixed(self) -> None:
        """The gap review found: silencing this gate by deleting the row, not the citation.

        A parametrized test over a tuple reports one case per row, so removing a row removes
        a passing test rather than failing one: the collected count drops and nothing goes
        red. That is the same escape `test_packaging.py` closes for
        `SITE_SPECIFIC_EXEMPTIONS`, whose comment says why — "the assertion is on the exact
        set, so leaving a stale exemption behind fails too" — and does the same for
        `EXPECTED_UNRESOLVABLE`. **Round 8 closed it for `CITED_TOKENS` as well**, which
        round 7 left open in the sibling tuple from the same commit while writing this test.

        No before-and-after test count here. Round 7's version gave one and the same commit
        falsified it, by adding this test.

        Asserted on the SET and not only the length, because a length alone is satisfied by
        swapping a load-bearing row for a trivial one. Deleting a citation from the prose is
        a legitimate change; it just has to be a deliberate one, made here as well.
        """
        assert {(c, d) for c, d, _ in CONTENT_CITATIONS} == {
            ("app/services/counting_region.py", "app/services/counting_region.py"),
            ("app/vision/pipeline.py", "app/models/tables.py"),
            ("app/vision/pipeline.py", "app/services/counting_region.py"),
            ("docs/TROUBLESHOOTING.md", "frontend/src/pages/Cameras.tsx"),
            ("ops/first-camera.md", "frontend/src/components/LoadTable.tsx"),
            ("tests/test_line_placement_wiring.py", "app/vision/pipeline.py"),
            ("tests/test_live_zero_note.py", "app/services/counting_region.py"),
            ("tests/test_live_zero_note.py", "app/vision/camera_worker.py"),
            ("tests/test_live_zero_note.py", "app/vision/line_counter.py"),
            ("tests/test_pipeline.py", "app/services/counting_region.py"),
            ("tests/test_pipeline.py", "app/services/line_placement.py"),
            ("tests/test_pipeline.py", "app/services/upload_worker_main.py"),
            ("tests/test_pipeline.py", "app/services/uploads.py"),
            ("tests/test_pipeline.py", "app/vision/camera_worker.py"),
        }, (
            "a (citing, cited) pair has been added or removed. If the prose really stopped "
            "citing that file, update this set in the same commit; if it did not, restore "
            "the row rather than deleting the row to silence the gate."
        )
        # SAC-157 round 10. The pair set above does NOT catch every deletion: four rows share
        # a (citing, cited) pair with another row — the same file cited for two different
        # sentences. Round 9 replaced an exact row count with `len(...) >= len(pair set)`,
        # which is 16 >= 14 and true whatever you delete; review dropped one of those four
        # and the module stayed green, re-opening the hole round 7 closed for this tuple and
        # round 8 for its sibling.
        #
        # So the pin is on the full TRIPLES. Both assertions earn their place: the pair set
        # above fails with the file names in the message, and this one is exhaustive.
        assert {(c, d, t) for c, d, t in CONTENT_CITATIONS} == set(EXPECTED_CITATIONS), (
            "a CONTENT_CITATIONS row has been added, removed or reworded. If the prose "
            "really changed, update EXPECTED_CITATIONS in the same commit; if it did not, "
            "restore the row rather than deleting it to silence the gate."
        )
        assert len(CONTENT_CITATIONS) == len({(c, d, t) for c, d, t in CONTENT_CITATIONS}), (
            "CONTENT_CITATIONS holds a duplicate row. Two identical citations assert one "
            "fact twice and hide a deletion: remove the duplicate."
        )

    @pytest.mark.parametrize(("citing", "cited", "text"), CONTENT_CITATIONS)
    def test_the_cited_text_is_in_the_cited_file(self, citing: str, cited: str, text: str) -> None:
        root = Path(__file__).resolve().parents[2]
        backend = root / "backend"
        cited_path = (backend / cited) if (backend / cited).exists() else (root / cited)
        assert cited_path.exists(), f"{cited} does not exist"
        body = cited_path.read_text(encoding="utf-8")
        assert text in body, f"{citing} cites {cited} for text that is no longer there: {text!r}"

    @pytest.mark.parametrize(("citing", "cited", "text"), CONTENT_CITATIONS)
    def test_and_the_citing_file_still_makes_the_citation(
        self, citing: str, cited: str, text: str
    ) -> None:
        """The other half, without which the table rots the opposite way.

        A row whose citing file no longer mentions the cited one is a row asserting a fact
        about nothing — the same liability as a wrong line number, wearing the costume of a
        passing test. This checks the citing side by the cited file's basename, which is
        what the prose actually names.
        """
        root = Path(__file__).resolve().parents[2]
        backend = root / "backend"
        citing_path = (backend / citing) if (backend / citing).exists() else (root / citing)
        assert citing_path.exists(), f"{citing} does not exist"
        basename = Path(cited).name
        body = citing_path.read_text(encoding="utf-8")
        assert basename in body, (
            f"{citing} no longer cites {basename}; drop the row or fix the prose"
        )
