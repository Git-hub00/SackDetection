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
    UNCERTAINTY_MESSAGES,
    AssignmentListener,
    FrameHandler,
    SessionGatedSink,
)


class TestEveryEngineAlertReachesTheOperator:
    """The seam that makes a refused count visible on a LIVE camera.

    `pipeline._process` hands every `FsmAlert` to `on_uncertainty`, which looks the code
    up here and asks `AlertService.raise_uncertainty` for a row. `raise_uncertainty`
    refuses a code that is not in the FS-601 catalogue — and `on_uncertainty` catches
    everything, so the refusal would become one `uncertainty_alert_failed` log line and
    no alert. An operator would see nothing at all.

    That matters most for `max_sack_bed_width_frac`, the one rule in this product that
    removes a sack from somebody's count. Its refusal is recorded twice: a note, which
    only `services/uploads.py` reads, and an alert, which is the live path's ONLY record
    of it — `camera_worker` reads `result.notes` nowhere and `PipelineResult._trim`
    discards them. So this route is the whole visibility guarantee on a real camera, and
    a code the engine can emit but this path cannot raise would silently remove it.
    """

    def test_no_code_the_engine_can_emit_is_unraisable(self) -> None:
        from typing import get_args

        from app.services.alerts import CATALOGUE
        from app.vision.counting_fsm import AlertCode

        for code in get_args(AlertCode):
            assert code in CATALOGUE, f"{code} would raise ValueError in raise_uncertainty"
            assert code in UNCERTAINTY_MESSAGES, f"{code} would reach an operator unexplained"

    def test_the_width_refusal_uses_a_code_this_path_can_raise(self) -> None:
        """Named separately from the loop above, because this is the code that carries a
        count REMOVAL to an operator and a rename that lost it would pass the loop."""
        from app.services.alerts import CATALOGUE

        assert "UNCERTAIN_CROSSING" in CATALOGUE
        assert UNCERTAINTY_MESSAGES["UNCERTAIN_CROSSING"] == (
            "A sack crossing could not be judged with confidence"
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


class TestAMissedAssignmentSelfHealsFromTheDatabase:
    """SAC-92: a load that opened while Redis was down was counted into nowhere.

    `session:assign` is the only thing that tells a running worker which load to commit
    against, it is pub/sub, and pub/sub has no replay. A missed message left
    `SessionGatedSink.session_id` at `NO_SESSION`, so every commit for that whole load
    returned `shadow` — computed by the FSM and thrown away. `shadow` is what a
    non-primary camera returns when declining *by design*, so no alert fired, and the
    "count not durable" overlay is suppressed while commits are disabled. The load read
    ACTIVE at `0 sacks so far` — indistinguishable from a truck nobody has loaded yet.

    `current()` already knew how to read the durable row, but it ran once, at start-up, so
    restarting the worker process was the only recovery. The database row is the truth;
    pub/sub is only the fast path. `reconcile` re-reads the truth on a timer.
    """

    class Factory:
        """A `session_factory` that answers `current()` with whatever is open now."""

        def __init__(self, open_session: int | None) -> None:
            self.open_session = open_session
            self.queries = 0
            self.raise_on_query = False

        def __call__(self) -> Any:
            return self

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_: Any) -> bool:
            return False

        def execute(self, _statement: Any) -> Any:
            self.queries += 1
            if self.raise_on_query:
                raise RuntimeError("database down")
            open_session = self.open_session
            return type(
                "Result", (), {"scalar_one_or_none": staticmethod(lambda: open_session)}
            )()

    @staticmethod
    def _listener(messages: list[dict]) -> AssignmentListener:
        # Zero interval: the rate limit is asserted separately, and every other test here
        # is about the decision, not the clock.
        return AssignmentListener(FakeRedis(messages), area_id=1, reconcile_every_s=0.0)

    def test_the_missed_assignment_is_recovered_without_a_restart(self) -> None:
        """THE defect. Pub/sub never delivered session 42; the row says 42 is open."""
        listener = self._listener([])
        factory = self.Factory(open_session=None)
        # Start-up: nothing open, so the worker adopts NO_SESSION. This is the baseline
        # `reconcile` compares against.
        assert listener.current(factory) == NO_SESSION
        # A load opens while Redis is unreachable: the row exists, the message never came.
        factory.open_session = 42
        assert listener.poll() is None, "pub/sub has nothing - that is the outage"
        assert listener.reconcile(factory, now=100.0) == 42

    def test_it_stays_quiet_when_the_database_agrees(self) -> None:
        """The guard against a fix that re-announces the session on every frame, which
        would re-run adoption and re-seed counters continuously."""
        listener = self._listener([])
        factory = self.Factory(open_session=7)
        assert listener.current(factory) == 7
        assert listener.reconcile(factory, now=100.0) is None
        assert listener.reconcile(factory, now=200.0) is None

    def test_a_live_message_becomes_the_baseline_so_it_is_not_undone(self) -> None:
        """Pub/sub is the fast path and must win. If a message moves the worker to 9 and
        the row already says 9, reconcile must not report a change."""
        listener = self._listener([assignment(1, 9)])
        factory = self.Factory(open_session=9)
        assert listener.poll() == 9
        assert listener.reconcile(factory, now=100.0) is None

    def test_a_closed_load_is_recovered_too_not_only_an_opened_one(self) -> None:
        """The opposite direction, and the more dangerous one: a worker still holding a
        finalised session id writes counts onto a record that has been signed off."""
        listener = self._listener([])
        factory = self.Factory(open_session=5)
        assert listener.current(factory) == 5
        factory.open_session = None
        assert listener.reconcile(factory, now=100.0) == NO_SESSION

    def test_with_no_baseline_at_all_an_open_load_is_still_reported(self) -> None:
        """A missing baseline is not a reason for silence — it means the worker is holding
        NO_SESSION, so an open load in the database IS a disagreement. The earlier version
        of this test asserted silence here and did not check the call after it, which is how
        blocker 2 hid: the first call moved the baseline and reported nothing, so every
        later call agreed with itself."""
        listener = self._listener([])
        factory = self.Factory(open_session=3)
        assert listener.reconcile(factory, now=100.0) == 3
        # And nothing open really is silence.
        quiet = self._listener([])
        assert quiet.reconcile(self.Factory(open_session=None), now=100.0) is None

    def test_the_database_is_not_queried_once_per_frame(self) -> None:
        """It is called from the frame loop, so an unthrottled query would put the
        database on the counting path."""
        listener = AssignmentListener(FakeRedis([]), area_id=1, reconcile_every_s=5.0)
        factory = self.Factory(open_session=None)
        listener.current(factory)
        baseline = factory.queries
        for frame in range(20):
            listener.reconcile(factory, now=100.0 + frame * 0.08)  # ~12 fps for ~1.6 s
        assert factory.queries == baseline + 1, "one re-read, not one per frame"
        # ...and it does run again once the interval has passed.
        listener.reconcile(factory, now=200.0)
        assert factory.queries == baseline + 2

    def test_an_unreadable_database_is_NO_INFORMATION_not_a_closed_load(self) -> None:
        """The defect the first version of this fix shipped, and an independent review
        caught. It is worth stating at length because the wrong answer looks safe.

        This test previously asserted `reconcile` returns `NO_SESSION` on a failed query,
        with the comment "NO_SESSION is the safe direction: decline to commit rather than
        commit wrongly". That is wrong twice over.

        `NO_SESSION` from `poll` is a FACT: the manager says nothing is open here. From a
        failed query it is the ABSENCE of a fact — and the frame hook cannot tell them
        apart, so it executes it as *the load closed*: coverage note written for a live
        load, final stills cut, video finished, **an in-progress load archived**, and
        `gate.session_id = NO_SESSION` so every remaining commit becomes `shadow`. That is
        SAC-92's own symptom, re-created by SAC-92's fix and reachable from one Postgres
        blip.

        It also could not recover, because `_last` still held the real id, so the next
        healthy read agreed with itself for ever.
        """
        listener = self._listener([])
        factory = self.Factory(open_session=8)
        assert listener.current(factory) == 8
        factory.raise_on_query = True
        assert listener.reconcile(factory, now=100.0) is None, (
            "an unreadable database must report NOTHING, not a closed load"
        )

    def test_the_worker_recovers_after_the_database_comes_back(self) -> None:
        """The second half of the same defect: the baseline must not move on a failed read,
        or the next healthy read agrees with itself and the worker is stranded for ever."""
        listener = self._listener([])
        factory = self.Factory(open_session=8)
        assert listener.current(factory) == 8
        factory.raise_on_query = True
        assert listener.reconcile(factory, now=100.0) is None
        factory.raise_on_query = False
        factory.open_session = 8
        # Still on 8 and the database still says 8, so there is genuinely nothing to report...
        assert listener.reconcile(factory, now=200.0) is None
        # ...and a REAL change after the outage is still seen.
        factory.open_session = 9
        assert listener.reconcile(factory, now=300.0) == 9

    def test_a_worker_that_booted_with_the_database_down_still_finds_its_load(self) -> None:
        """Blocker 2. `_last` was left at None when the start-up read failed, and the
        `previous is None` guard then swallowed the first correct discovery while still
        moving the baseline — so the one case `reconcile` exists for was the one it missed.
        """
        listener = self._listener([])
        factory = self.Factory(open_session=77)
        factory.raise_on_query = True
        assert listener.current(factory) == NO_SESSION, "boot with the database unreachable"
        factory.raise_on_query = False
        assert listener.reconcile(factory, now=100.0) == 77, (
            "the load opened before this worker booted must still be found"
        )

    def test_an_area_less_camera_never_touches_the_database(self) -> None:
        listener = AssignmentListener(FakeRedis([]), area_id=None, reconcile_every_s=0.0)
        factory = self.Factory(open_session=1)
        assert listener.reconcile(factory, now=100.0) is None
        assert factory.queries == 0


class TestTheReconcileIsWIREDIntoTheFrameLOOP:
    """SAC-92, blocker 3: every other test here calls `reconcile` directly.

    An independent review deleted the ONE line in `FrameHandler.__call__` that calls it and
    ran all ten affected suites: **identical results, nothing failed.** The whole fix could
    be disconnected from the frame loop with the suite green — which is the failure mode
    `FrameHandler`'s own docstring names, having shipped once already (`5f0d204`, the
    SIGTERM handler).

    Worse, the absence of a test at this level is *why* the first version of the fix
    shipped a silent wrong count: the damage is done by what `__call__` DOES with
    `reconcile`'s answer, and nothing exercised that.

    So these go through the real `FrameHandler.__call__` with recording collaborators.
    """

    class Listener:
        """Pub/sub silent, database scripted — the outage `reconcile` exists for."""

        def __init__(self, open_session: int | None) -> None:
            self.open_session = open_session
            self.raise_on_query = False
            self._last: int | None = None
            self.reconciled = 0

        def poll(self) -> int | None:
            return None

        def reconcile(self, factory, now: float) -> int | None:  # noqa: ANN001, ARG002
            self.reconciled += 1
            from app.vision.camera_worker import AssignmentListener as Real

            real = Real.__new__(Real)
            real._area_id = 1  # noqa: SLF001
            real._last = self._last  # noqa: SLF001
            real._next_reconcile = 0.0  # noqa: SLF001
            real._reconcile_every_s = 0.0  # noqa: SLF001
            outcome = real.reconcile(self._factory_for(), now)
            self._last = real._last  # noqa: SLF001
            return outcome

        def _factory_for(self):  # noqa: ANN202
            listener = self

            class Factory:
                def __call__(self) -> Any:
                    return self

                def __enter__(self) -> Any:
                    return self

                def __exit__(self, *_: Any) -> bool:
                    return False

                def execute(self, _statement: Any) -> Any:
                    if listener.raise_on_query:
                        raise RuntimeError("connection to server failed")
                    value = listener.open_session
                    return type(
                        "R", (), {"scalar_one_or_none": staticmethod(lambda: value)}
                    )()

            return Factory()

    class Pipeline:
        def __init__(self) -> None:
            self.session_id = NO_SESSION
            self.calibration = None
            self.uses_provisional_region = False

        def seed_track_ids(self, *_: Any, **__: Any) -> None:
            return None

    class Gate:
        def __init__(self) -> None:
            self.session_id = NO_SESSION

    class Spy:
        def __init__(self) -> None:
            self.calls: list[tuple[str, Any]] = []

        def __getattr__(self, name: str):  # noqa: ANN204
            def record(*args: Any, **__: Any) -> None:
                self.calls.append((name, args))

            return record

    def _handler(self, listener: Any, spies: dict[str, Any]) -> Any:
        handler = FrameHandler(
            pipeline=self.Pipeline(),
            gate=self.Gate(),
            factory=lambda: None,
            camera_id=1,
            assignments=listener,
            result=object(),
            images=spies["images"],
            recorder=spies["recorder"],
            archiver=spies["archiver"],
        )
        handler.coverage = spies["coverage"]
        return handler

    @staticmethod
    def _spies() -> dict[str, Any]:
        return {k: TestTheReconcileIsWIREDIntoTheFrameLOOP.Spy() for k in
                ("images", "recorder", "archiver", "coverage")}

    @staticmethod
    def _obs(ts: float) -> Any:
        return type("Obs", (), {"ts": ts, "frame_index": 0, "sacks": [], "vehicles": []})()

    def test_a_missed_assignment_reaches_the_pipeline_THROUGH_the_frame_hook(self) -> None:
        """The wiring itself. Delete the reconcile call in `__call__` and this fails."""
        listener = self.Listener(open_session=None)
        listener._last = NO_SESSION  # noqa: SLF001
        spies = self._spies()
        handler = self._handler(listener, spies)

        listener.open_session = 42  # a load opened; pub/sub never said so
        handler(self._obs(1.0), None)

        assert listener.reconciled >= 1, "the frame hook never consulted reconcile at all"
        assert handler._pipeline.session_id == 42, (  # noqa: SLF001
            "the recovered load never reached the pipeline - the fix is not wired in"
        )
        assert handler._gate.session_id == 42, (  # noqa: SLF001
            "the commit gate still holds NO_SESSION, so every count is still discarded"
        )

    def test_a_database_BLIP_does_not_close_a_running_load(self) -> None:
        """Blocker 1, at the level where the damage actually happens.

        Measured before the fix, from ONE failed query on ONE frame: coverage note written
        for a live load, final stills cut, video finished, the in-progress load ARCHIVED,
        and the gate dropped to NO_SESSION so every remaining commit became `shadow`.
        """
        listener = self.Listener(open_session=42)
        listener._last = 42  # noqa: SLF001
        spies = self._spies()
        handler = self._handler(listener, spies)
        handler._pipeline.session_id = 42  # noqa: SLF001
        handler._gate.session_id = 42  # noqa: SLF001

        listener.raise_on_query = True
        handler(self._obs(1.0), None)

        assert handler._pipeline.session_id == 42, (  # noqa: SLF001
            "a database blip closed a running load on the worker"
        )
        assert handler._gate.session_id == 42, (  # noqa: SLF001
            "the gate dropped to NO_SESSION, so every remaining count of this load is "
            "discarded as `shadow` with no alert - SAC-92's symptom, caused by its fix"
        )
        # Only the SESSION-BOUNDARY calls must be absent. `recorder.on_frame` fires on
        # every frame by design, so asserting "no calls at all" would fail for the wrong
        # reason and hide a regression later.
        boundary = {"session_closed", "session_opened", "archive", "follow"}
        for name, spy in spies.items():
            fired = sorted({call for call, _ in spy.calls} & boundary)
            assert fired == [], (
                f"a database blip drove session-boundary work on {name}: {fired} - before "
                "the fix this cut the final stills, finished the video, wrote a coverage "
                "note for a live load and archived a load that was still running"
            )

        # ...and it still recovers afterwards.
        listener.raise_on_query = False
        listener.open_session = None
        handler(self._obs(2.0), None)
        assert handler._pipeline.session_id == NO_SESSION, (  # noqa: SLF001
            "after the blip the worker must still follow a real close"
        )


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


# ── The observation payload (R2-B1) ────────────────────────────────────────


class FakeRedisSink:
    """Captures what the worker publishes."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    def set(self, *_: Any, **__: Any) -> None:
        return None

    def publish(self, channel: str, payload: bytes | str) -> None:
        self.published.append((channel, payload if isinstance(payload, str) else payload.decode()))

    def pubsub(self, **_: Any) -> Any:  # pragma: no cover - not used here
        return FakePubSub([])


def a_reporter(
    monkeypatch: pytest.MonkeyPatch, area_id: int | None = 3
) -> tuple[Any, FakeRedisSink]:
    from app.core.settings import load_settings
    from app.models import Camera
    from app.vision import camera_worker

    client = FakeRedisSink()
    monkeypatch.setattr(camera_worker, "make_redis", lambda _url: client)
    camera = Camera(
        name="c", area_id=area_id, stream_url="rtsp://x/1", is_primary=True, status="OK"
    )
    camera.id = 4
    return camera_worker.LiveReporter(load_settings(), None, camera), client


def tracked(track_id: int, zones: dict[str, bool]) -> Any:
    from app.vision.observations import TrackedObject

    return TrackedObject(
        track_id=track_id, class_name="sack", bbox=(1.0, 2.0, 3.0, 4.0), confidence=0.9, zones=zones
    )


def observation(sacks: list[Any], vehicles: list[Any] | None = None) -> Any:
    from app.vision.observations import FrameObservation

    return FrameObservation(
        camera_id=4,
        ts=1_770_000_000.0,
        video_ts=1.0,
        model_version_name="m",
        sacks=sacks,
        vehicles=vehicles or [],
    )


class TestObservationPayload:
    """The message the entire lifecycle depends on, and it had no test.

    `load_activity` was read from a `flags` attribute `TrackedObject` does not have,
    so it was always False: no session opened, no assignment was published, and the
    gate declined every commit. Cameras decoded, dots were green, nothing counted.
    """

    def _payload(self, reporter: Any, client: FakeRedisSink, obs: Any) -> dict:
        reporter._publish_observation(obs)  # noqa: SLF001
        assert client.published, "an observation must be published every frame"
        return json.loads(client.published[0][1])

    def test_a_sack_inside_a_vehicle_sets_load_activity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reporter, client = a_reporter(monkeypatch)
        body = self._payload(
            reporter, client, observation([tracked(7, {"loading": True, "vehicle-a": True})])
        )
        assert body["load_activity"] is True, "BR-11's auto-start trigger"
        assert body["sacks_inside"] == {"7": "vehicle-a"}

    def test_a_sack_only_in_the_loading_zone_does_not_start_a_session(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ "loading" is not a vehicle. A sack on the floor is not a load (BR-11)."""
        reporter, client = a_reporter(monkeypatch)
        body = self._payload(reporter, client, observation([tracked(7, {"loading": True})]))
        assert body["load_activity"] is False
        assert body["sacks_inside"] == {}

    def test_no_sacks_means_no_load_activity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        reporter, client = a_reporter(monkeypatch)
        assert self._payload(reporter, client, observation([]))["load_activity"] is False

    def test_the_payload_parses_back_into_a_camera_report(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End to end: what the worker writes must be what the manager can read.

        Asserting the shape on its own would not catch a field the consumer names
        differently, which is the class of bug that produced R2-B1.
        """
        from app.services.session_manager import parse_observation

        reporter, client = a_reporter(monkeypatch)
        vehicle = tracked(11, {})
        object.__setattr__(vehicle, "class_name", "vehicle")
        body = self._payload(
            reporter,
            client,
            observation([tracked(7, {"loading": True, "vehicle-a": True})], [vehicle]),
        )

        parsed = parse_observation(json.dumps(body))
        assert parsed is not None
        assert parsed.load_activity is True
        assert parsed.sacks_inside == {7: "vehicle-a"}
        assert parsed.camera_id == 4
        assert [v.track_id for v in parsed.vehicles] == [11]

    def test_an_area_less_camera_publishes_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        reporter, client = a_reporter(monkeypatch, area_id=None)
        reporter._publish_observation(observation([tracked(7, {"vehicle-a": True})]))  # noqa: SLF001
        assert client.published == []


# ── Status mapping (R2-B5) ─────────────────────────────────────────────────


class TestStatusMapping:
    def test_a_system_alert_does_not_mark_the_camera_degraded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A declined commit raises SYSTEM. Mapping that to POOR_VIEW pinned a
        healthy camera degraded forever: false banner, frozen-frame tile,
        `healthy: False` in every observation, and sessions that never finalised."""
        reporter, _ = a_reporter(monkeypatch)
        reporter.on_alert("SYSTEM", "event write failed", 1.0)
        assert reporter._status == "OK"  # noqa: SLF001

    def test_camera_codes_map_to_their_status(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.vision.camera_worker import LiveReporter

        assert LiveReporter.STATUS_FROM_ALERT == {
            "CAMERA_OFFLINE": "OFFLINE",
            "POOR_VIEW": "POOR_VIEW",
        }

    def test_a_delivered_frame_clears_a_degraded_status(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The path back to OK, which did not exist."""
        import numpy as np

        reporter, _ = a_reporter(monkeypatch)
        reporter._status = "POOR_VIEW"  # noqa: SLF001
        reporter.set_status = lambda status: setattr(reporter, "_status", status)  # type: ignore[method-assign]

        reporter.on_frame(observation([]), np.zeros((4, 4, 3), np.uint8))

        assert reporter._status == "OK"  # noqa: SLF001


class TestGateReportsCommitState:
    def test_commits_events_tracks_the_assignment(self) -> None:
        """The pipeline reads this for the burned-in "count not durable" banner.

        Pinned False, it suppressed that warning on every committing primary camera.
        """
        sink = SessionGatedSink(Recorder())
        assert sink.commits_events is False
        sink.session_id = 12
        assert sink.commits_events is True
        sink.session_id = NO_SESSION
        assert sink.commits_events is False


class TestOpeningCounters:
    """A restart mid-load must not burn NET 0 into the evidence video.

    `count_events` is the truth and survives the restart, so the count itself is
    safe — but the overlay is rendered from the pipeline's own tally, and a fresh
    worker starting that tally at zero writes "NET 0" over a truck with 57 sacks
    already on it. The evidence clip is the artefact a dispute is settled with, so
    it is the one place the display being wrong costs something real.
    """

    def test_the_stored_counters_seed_the_overlay(self) -> None:
        from app.vision.camera_worker import _durable_counters

        class Row:
            loaded_count = 57
            removed_count = 2

        assert _durable_counters(_factory_returning(Row()), 12) == (57, 2)

    def test_a_session_with_no_row_starts_from_zero(self) -> None:
        from app.vision.camera_worker import _durable_counters

        assert _durable_counters(_factory_returning(None), 999) == (0, 0)

    def test_an_unreadable_database_does_not_stop_the_worker_counting(self) -> None:
        """A display detail must never be the thing that takes the camera down.

        Returning (0, 0) here is wrong on the overlay for one clip; raising would
        stop the worker, and then nothing is counted at all.
        """
        from app.vision.camera_worker import _durable_counters

        class Broken:
            def __enter__(self) -> Any:
                raise RuntimeError("connection refused")

            def __exit__(self, *args: Any) -> None:
                return None

        assert _durable_counters(lambda: Broken(), 12) == (0, 0)


def _factory_returning(row: Any):  # noqa: ANN202
    class Result:
        def one_or_none(self) -> Any:
            return row

    class Db:
        def execute(self, *args: Any, **kwargs: Any) -> Result:
            return Result()

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    return Db


class TestStoppingSaysSo:
    """SAC-68 · AC6. A worker that is stopped must write OFFLINE on its way out.

    `run()`'s `finally` is the only place `Camera.status` is set to OFFLINE when a worker
    ends — "a stale OK is what this module exists to prevent" — and under SIGTERM it did
    not run at all. Python's default action for SIGTERM is to end the process there and
    then, and SIGTERM is what every stop this product has sends: `docker stop`,
    `compose down`, systemd, and the supervisor's own `terminate()` for a removed camera.

    Measured before the fix: SIGTERM to a live worker produced no `camera_worker_stopped`
    line and left the row on OK, so the dashboard's dot stayed green until the heartbeat
    TTL (20 s) expired — and, because an `<img>` on a multipart stream fires no `error`
    when the relay ends the response, the picture stayed on screen with it.
    """

    def test_sigterm_becomes_an_exception_the_shutdown_path_can_run_on(self) -> None:
        import signal

        from app.vision.camera_worker import _stop_on_sigterm

        previous = signal.getsignal(signal.SIGTERM)
        try:
            _stop_on_sigterm()
            handler = signal.getsignal(signal.SIGTERM)
            assert callable(handler), "SIGTERM was left on its default action"
            with pytest.raises(KeyboardInterrupt):
                handler(signal.SIGTERM, None)  # type: ignore[operator]
        finally:
            signal.signal(signal.SIGTERM, previous)

    def test_what_it_raises_cannot_be_swallowed_by_a_broad_except(self) -> None:
        """The pipeline and its sinks catch `Exception` broadly on purpose, so one bad
        frame cannot kill a camera. A stop those handlers can absorb is not a stop."""
        import signal

        from app.vision.camera_worker import _stop_on_sigterm

        previous = signal.getsignal(signal.SIGTERM)
        try:
            _stop_on_sigterm()
            handler = signal.getsignal(signal.SIGTERM)
            raised: BaseException | None = None
            try:
                handler(signal.SIGTERM, None)  # type: ignore[operator]
            except BaseException as exc:  # noqa: BLE001 - the point is what class it is
                raised = exc
            assert raised is not None
            assert not isinstance(raised, Exception)
        finally:
            signal.signal(signal.SIGTERM, previous)
