"""Camera worker tests — the live path's own failure modes.

This module is new, and the two bugs it has already had are the reason it is tested
directly rather than only through the pipeline:

* `camera_id = 0` and `session_id = 0` are both foreign keys, so a placeholder makes
  every commit fail with a ForeignKeyViolation — and the SYSTEM alert that reports
  the failure fails too, on the same bad key. The result is a live camera that runs,
  reports healthy, and counts nothing.
* A worker that never learns its session id commits to a session that does not exist.

So what is asserted here is: no session means *decline*, not write-to-nowhere; an
assignment is followed; and a stale pipeline field cannot outvote the assignment.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from app.services.events import CommitResult, EventDraft
from app.services.session_manager import ASSIGNMENT_CHANNEL
from app.vision.camera_worker import (
    NO_SESSION,
    AssignmentListener,
    SessionGatedSink,
)


class Recorder:
    commits_events = True

    def __init__(self) -> None:
        self.drafts: list[EventDraft] = []

    def commit(self, draft: EventDraft) -> CommitResult:
        self.drafts.append(draft)
        return CommitResult(status="committed", event_id=len(self.drafts))


def a_draft(session_id: int = NO_SESSION, camera_id: int | None = 4) -> EventDraft:
    return EventDraft(
        session_id=session_id,
        camera_id=camera_id,
        track_id=7,
        vehicle_label="Vehicle 1",
        type="LOAD",
        ts=datetime.now(UTC),
        confidence=0.91,
    )


class TestSessionGate:
    def test_no_assignment_declines_rather_than_writing_to_a_missing_session(self) -> None:
        """session_id is a foreign key: 0 would fail every commit, invisibly."""
        inner = Recorder()
        sink = SessionGatedSink(inner)

        result = sink.commit(a_draft())

        assert result.status == "shadow", "nothing durable, and nothing to retry"
        assert inner.drafts == [], "the real committer must not see it"

    def test_shadow_not_failed_so_the_retry_queue_does_not_grow(self) -> None:
        """`failed` would queue events that can never land, and eventually alert on
        dropping them — noise about a condition that is not an error."""
        assert SessionGatedSink(Recorder()).commit(a_draft()).status != "failed"

    def test_an_assigned_session_commits(self) -> None:
        inner = Recorder()
        sink = SessionGatedSink(inner)
        sink.session_id = 42

        assert sink.commit(a_draft()).status == "committed"
        assert inner.drafts[0].session_id == 42

    def test_the_assignment_overrides_a_stale_draft(self) -> None:
        """The draft carries the pipeline's own field; the assignment is authoritative.

        Without the re-stamp, a session that closed and reopened would have counts
        written against the previous id — a count on the wrong truck's record.
        """
        inner = Recorder()
        sink = SessionGatedSink(inner)
        sink.session_id = 99

        sink.commit(a_draft(session_id=7))

        assert inner.drafts[0].session_id == 99

    def test_losing_the_session_stops_commits_again(self) -> None:
        inner = Recorder()
        sink = SessionGatedSink(inner)
        sink.session_id = 5
        sink.commit(a_draft())
        sink.session_id = NO_SESSION

        assert sink.commit(a_draft()).status == "shadow"
        assert len(inner.drafts) == 1

    def test_the_gate_reports_that_it_is_not_committing(self) -> None:
        # The pipeline reads `commits_events` to tell a deliberate suppression from a
        # real duplicate. A gated sink is a suppression.
        assert SessionGatedSink(Recorder()).commits_events is False


class FakePubSub:
    def __init__(self, messages: list[dict]) -> None:
        self._messages = list(messages)
        self.subscribed: list[str] = []

    def subscribe(self, channel: str) -> None:
        self.subscribed.append(channel)

    def get_message(self, timeout: float = 0) -> dict | None:
        return self._messages.pop(0) if self._messages else None


class FakeRedis:
    def __init__(self, messages: list[dict]) -> None:
        self._pubsub = FakePubSub(messages)

    def pubsub(self, **_: Any) -> FakePubSub:
        return self._pubsub


def assignment(area_id: int, session_id: int | None) -> dict:
    return {
        "type": "message",
        "data": json.dumps(
            {"t": "assign", "area_id": area_id, "session_id": session_id, "status": "ACTIVE"}
        ),
    }


class TestAssignmentListener:
    def test_it_subscribes_to_the_channel_the_manager_publishes_on(self) -> None:
        client = FakeRedis([])
        AssignmentListener(client, area_id=1)
        assert client._pubsub.subscribed == [ASSIGNMENT_CHANNEL]  # noqa: SLF001

    def test_an_assignment_for_this_area_is_returned(self) -> None:
        listener = AssignmentListener(FakeRedis([assignment(1, 77)]), area_id=1)
        assert listener.poll() == 77

    def test_another_area_s_assignment_is_ignored(self) -> None:
        """Two bays loading at once must not share a session id."""
        listener = AssignmentListener(FakeRedis([assignment(2, 77)]), area_id=1)
        assert listener.poll() is None

    def test_the_newest_assignment_wins(self) -> None:
        listener = AssignmentListener(FakeRedis([assignment(1, 10), assignment(1, 11)]), area_id=1)
        assert listener.poll() == 11

    def test_a_closed_session_is_reported_as_no_session_not_ignored(self) -> None:
        """The manager publishes session_id null when nothing is open.

        Ignoring it would leave the worker committing to a finalised session — which
        is how counts land on a record that has already been signed off.
        """
        listener = AssignmentListener(FakeRedis([assignment(1, None)]), area_id=1)
        assert listener.poll() == NO_SESSION

    def test_nothing_pending_returns_none(self) -> None:
        assert AssignmentListener(FakeRedis([]), area_id=1).poll() is None

    def test_a_malformed_message_does_not_raise(self) -> None:
        listener = AssignmentListener(
            FakeRedis([{"type": "message", "data": "not json"}]), area_id=1
        )
        assert listener.poll() is None

    def test_an_area_less_camera_never_subscribes(self) -> None:
        client = FakeRedis([assignment(1, 5)])
        listener = AssignmentListener(client, area_id=None)
        assert client._pubsub.subscribed == []  # noqa: SLF001
        assert listener.poll() is None

    def test_a_subscribe_failure_leaves_the_listener_inert_rather_than_crashing(self) -> None:
        class Broken:
            def pubsub(self, **_: Any) -> Any:
                raise RuntimeError("redis down")

        listener = AssignmentListener(Broken(), area_id=1)
        # Inert means no commits happen — which is the safe direction. The failure is
        # logged at error level, and the worker's heartbeat still reports it alive so
        # health shows the camera without counts rather than a green dot with none.
        assert listener.poll() is None


class TestCalibrationFromCamera:
    def test_an_uncalibrated_camera_monitors_the_whole_frame_in_pixels(self) -> None:
        from app.models import Camera
        from app.vision.camera_worker import _calibration

        camera = Camera(name="c", area_id=1, stream_url="rtsp://x/1", is_primary=True, status="OK")
        calibration = _calibration(camera, 1920, 1080)

        assert calibration.loading_zone == [], "no zone drawn means the whole frame"
        low, high = calibration.bed_band
        # Pixels for this frame, not the 0.35/0.95 fractions.
        assert (low, high) == pytest.approx((0.35 * 1080, 0.95 * 1080))

    def test_a_stored_normalised_calibration_becomes_pixels(self) -> None:
        from app.models import Camera
        from app.vision.camera_worker import _calibration

        camera = Camera(
            name="c",
            area_id=1,
            stream_url="rtsp://x/1",
            is_primary=True,
            status="OK",
            calibration={
                "current": {
                    # A rectangle, which is what an operator actually draws.
                    "loading_zone": [[0.1, 0.2], [0.9, 0.2], [0.9, 0.9], [0.1, 0.9]],
                    "bed_band": {"y1": 0.3, "y2": 0.8},
                }
            },
        )
        calibration = _calibration(camera, 1920, 1080)

        assert calibration.loading_zone[0] == pytest.approx((192.0, 216.0))
        assert calibration.bed_band == pytest.approx((324.0, 864.0))
        # And a sack in the middle of the frame is inside the drawn zone.
        assert calibration.contains((900.0, 600.0, 1000.0, 700.0)) is True
