"""SAC-62 · FS-803, FS-804 — a count from an uploaded video has to reach the session row.

## The regression

`EventCommitter.commit` guards against writing into a closed session (SAC-50). It did that
by checking `OPEN_SESSION_STATUSES`, which is `("ACTIVE", "DEPARTING")` — the statuses of an
open **live** load. An UPLOAD session lives in **`PROCESSING`** (`uploads.py::_open_session`,
FS-803).

So every count from every uploaded video was refused. The upload ran to the end, reported
**COMPLETED**, and its session showed **zero**. The only trace was one ERROR line per
refused count in a container log nobody reads during an analysis.

Module M8 — the whole uploaded-video feature, including FS-804's promise that an upload can
settle a disputed live count — counted nothing and said nothing. It is this
project's defining failure shape, introduced by a fix for a neighbouring fault.

## Why 1,349 tests missed it

`tests/test_uploads.py` drives `UploadRunner` with `pipeline_factory=lambda **_: FakePipeline(...)`.
That is right for what those tests are about — status transitions, checkpoints, preemption,
recovery — and it means **`EventCommitter` never met a `PROCESSING` session in any test**.
The orchestration around the count was covered; the count was not.

That is the same anti-pattern this repository has hit before in other guises: *a test that
inspects a description of a thing rather than the thing itself passes while the thing is
broken.* So the last test in this file uses the **real** pipeline against a **real**
`EventCommitter` and asserts on the number in the table — the only assertion that could not
have passed while this was broken.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import CountEvent, LoadingArea, SessionRow
from app.services.events import (
    COUNTABLE_SESSION_STATUSES,
    OPEN_SESSION_STATUSES,
    EventCommitter,
    EventDraft,
)
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

AT = datetime(2026, 8, 19, 8, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


def _session(factory: Any, *, kind: str, status: str) -> int:
    with factory() as db:
        area = None
        if kind == "LIVE":
            area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
            db.add(area)
            db.flush()
        row = SessionRow(
            type=kind,
            area_id=area.id if area else None,
            vehicle_label="Vehicle 1",
            status=status,
            mode="AUTO",
            started_at=AT,
        )
        db.add(row)
        db.commit()
        return int(row.id)


def _draft(session_id: int, *, track: int, kind: str = "LOAD") -> EventDraft:
    return EventDraft(
        session_id=session_id,
        camera_id=None,
        track_id=track,
        vehicle_label="Vehicle 1",
        type=kind,
        ts=AT + timedelta(seconds=track),
        confidence=0.9,
    )


def _row(factory: Any, session_id: int) -> SessionRow:
    with factory() as db:
        row = db.get(SessionRow, session_id)
        assert row is not None
        db.expunge(row)
        return row


class TestAnUploadsCountsAreStored:
    def test_a_count_lands_on_an_upload_session(self, factory: Any) -> None:
        """The regression, as one assertion. This failed before SAC-62."""
        session_id = _session(factory, kind="UPLOAD", status="PROCESSING")
        result = EventCommitter(factory, publisher=None).commit(_draft(session_id, track=1))
        assert result.status == "committed"
        row = _row(factory, session_id)
        assert row.loaded_count == 1
        assert row.net_count == 1

    def test_the_event_row_is_written_too(self, factory: Any) -> None:
        """Counted-but-not-recorded would break DR-103: the count has to be
        reconstructable from the event log, and a counter without its event is a total
        nobody can audit."""
        session_id = _session(factory, kind="UPLOAD", status="PROCESSING")
        committer = EventCommitter(factory, publisher=None)
        for track in (11, 12, 13):
            committer.commit(_draft(session_id, track=track))
        with factory() as db:
            stored = db.execute(
                sa.select(sa.func.count())
                .select_from(CountEvent)
                .where(CountEvent.session_id == session_id)
            ).scalar_one()
        assert stored == 3
        assert _row(factory, session_id).loaded_count == 3

    def test_removals_and_categories_land_as_well(self, factory: Any) -> None:
        """Not only LOAD. The refusal was per-statement, so REMOVE and the presence
        categories were being dropped by the same guard — and a REMOVE that vanishes
        makes the net count too HIGH, which is the direction an operator disputes."""
        session_id = _session(factory, kind="UPLOAD", status="PROCESSING")
        committer = EventCommitter(factory, publisher=None)
        committer.commit(_draft(session_id, track=21))
        committer.commit(_draft(session_id, track=22))
        committer.commit(_draft(session_id, track=21, kind="REMOVE"))
        committer.commit(_draft(session_id, track=31, kind="HUMAN"))
        row = _row(factory, session_id)
        assert (row.loaded_count, row.removed_count, row.net_count) == (2, 1, 1)
        assert row.human_count == 1


class TestSac50sProtectionIsStillThere:
    """The fix must not reopen what SAC-50 closed."""

    @pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "MONITORING"])
    def test_a_count_is_refused_on_a_session_that_is_not_countable(
        self, factory: Any, status: str
    ) -> None:
        session_id = _session(factory, kind="UPLOAD", status=status)
        result = EventCommitter(factory, publisher=None).commit(_draft(session_id, track=41))
        assert result.status == "refused"
        assert _row(factory, session_id).loaded_count == 0

    def test_a_finalised_live_session_still_refuses(self, factory: Any) -> None:
        session_id = _session(factory, kind="LIVE", status="ACTIVE")
        committer = EventCommitter(factory, publisher=None)
        assert committer.commit(_draft(session_id, track=51)).status == "committed"
        with factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == session_id)
                .values(status="COMPLETED", ended_at=AT + timedelta(minutes=5))
            )
            db.commit()
        assert committer.commit(_draft(session_id, track=52)).status == "refused"
        assert _row(factory, session_id).loaded_count == 1

    def test_a_missing_session_refuses(self, factory: Any) -> None:
        assert (
            EventCommitter(factory, publisher=None).commit(_draft(10_000, track=61)).status
            == "refused"
        )


class TestTheTwoStatusSetsAreDeliberatelyDifferent:
    """The fault was one set answering two questions. That is what these pin."""

    def test_processing_counts_but_is_not_an_open_live_load(self) -> None:
        assert "PROCESSING" in COUNTABLE_SESSION_STATUSES
        assert "PROCESSING" not in OPEN_SESSION_STATUSES

    def test_an_upload_in_progress_does_not_pin_the_live_category_selection(
        self, factory: Any
    ) -> None:
        """The reason the sets are not merged.

        `resolve_selection` looks for the open load whose choice is in force. If an upload
        being analysed counted as that load, running an analysis would silently change what
        the live cameras were counting — a worse fault than the one being fixed, and harder
        to see.
        """
        from app.services.detection_settings import resolve_selection

        area = None
        with factory() as db:
            area = LoadingArea(name=f"bay-{uuid4().hex[:8]}")
            db.add(area)
            db.commit()
            area_id = int(area.id)
        upload_id = _session(factory, kind="UPLOAD", status="PROCESSING")
        with factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == upload_id)
                .values(detect_categories={"selected": ["sack"]})
            )
            db.commit()
        with factory() as db:
            selection = resolve_selection(db, area_id=area_id, camera_id=None)
        # Everything, i.e. the default — NOT the upload's sack-only choice.
        assert "human" in selection


class TestThroughTheRealPipeline:
    """The gap that let this ship: every upload test used a fake pipeline, and the one
    that used the real one asserted on `PipelineResult.events` rather than on the table.

    That distinction is the whole lesson. The pipeline reports an event when the FSM fires;
    whether the count was *stored* is the sink's answer. A test reading the pipeline's own
    report cannot tell a stored count from a refused one — so it passed for a month while
    every uploaded video counted zero.

    These read the `sessions` row, which is what the API returns and what an operator sees.
    """

    def _upload_session(self, factory: Any) -> int:
        return _session(factory, kind="UPLOAD", status="PROCESSING")

    def test_a_clean_load_reaches_the_session_row(self, factory: Any, tmp_path: Any) -> None:
        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory
        from app.vision.pipeline import PipelineResult
        from tests.fixtures import scenarios

        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "clean.mp4")
        session_id = self._upload_session(factory)
        pipeline = build_pipeline_factory(load_settings(), factory)(
            session_id=session_id, path=video
        )
        # Only the detector is swapped — the ONNX model is not the subject here. The
        # calibration, FSM, tracker and **sink** are the ones the worker builds.
        pipeline.detector = scenarios.CLEAN_LOAD.detector()

        result = PipelineResult(retain=None)
        for _ in pipeline.iter_frames(result):
            pass

        assert result.frames_processed > 0, "the fixture video must decode"
        row = _row(factory, session_id)
        assert row.loaded_count == 1, (
            "the count has to be IN THE TABLE. Asserting on result.events instead is what "
            "let every uploaded video report zero for a month"
        )
        assert row.net_count == 1

    def test_the_pipelines_own_report_and_the_table_agree(
        self, factory: Any, tmp_path: Any
    ) -> None:
        """Both, and equal. If they can differ, one of them is lying to somebody — and
        the pipeline's report is what `GET /api/uploads/{id}/result` is built from."""
        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory
        from app.vision.pipeline import PipelineResult
        from tests.fixtures import scenarios

        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "agree.mp4")
        session_id = self._upload_session(factory)
        pipeline = build_pipeline_factory(load_settings(), factory)(
            session_id=session_id, path=video
        )
        pipeline.detector = scenarios.CLEAN_LOAD.detector()
        result = PipelineResult(retain=None)
        for _ in pipeline.iter_frames(result):
            pass

        reported = [event.kind for event in result.events]
        row = _row(factory, session_id)
        assert reported == ["LOAD"]
        assert row.loaded_count == reported.count("LOAD")

    def test_a_finalised_upload_session_stores_nothing_and_says_so(
        self, factory: Any, tmp_path: Any
    ) -> None:
        """The other side of the same coin, and the reason the guard exists at all.

        Against a session that is NOT countable the real pipeline must leave the table
        alone. If this ever agrees with the test above, the guard has been removed rather
        than corrected.
        """
        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory
        from app.vision.pipeline import PipelineResult
        from tests.fixtures import scenarios

        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "closed.mp4")
        session_id = _session(factory, kind="UPLOAD", status="FAILED")
        pipeline = build_pipeline_factory(load_settings(), factory)(
            session_id=session_id, path=video
        )
        pipeline.detector = scenarios.CLEAN_LOAD.detector()
        result = PipelineResult(retain=None)
        for _ in pipeline.iter_frames(result):
            pass
        assert _row(factory, session_id).loaded_count == 0
