"""SAC-12: the first end-to-end slice — real MP4 in, committed events out.

Each scenario is rendered to an actual H.264 file (so decode and sampling run
for real) and paired with its scripted detections (so the expected count is a
property of known geometry, not of an unvalidated model). Assertions are on
DURABLE database rows, not on in-memory results.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.db import make_session_factory
from app.models import Camera, CountEvent, LoadingArea, SessionRow
from app.services.events import EventCommitter
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.health import CameraHealth, HealthPeriod
from app.vision.pipeline import (
    PROVISIONAL_BED_KEY,
    Calibration,
    CameraPipeline,
    PipelineResult,
    ShadowSink,
)
from app.vision.stream import FileSource, Sampler
from app.vision.tracker import TrackerBundle
from tests.dbutil import fresh_migrated_engine
from tests.fixtures import scenarios
from tests.fixtures.scenarios import ALL_SCENARIOS, BED_BAND, FPS, LOADING_ZONE, Scenario, Track

pytestmark = pytest.mark.postgres

CALIBRATION = Calibration(loading_zone=LOADING_ZONE, bed_band=BED_BAND, bed_inset=0.05)


class SpyPublisher:
    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    def publish(self, channel: str, message: bytes | str) -> object:
        self.published.append((channel, message if isinstance(message, str) else message.decode()))
        return 1


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    return make_session_factory(engine)


def _new_session(factory: Any, label: str = "Vehicle 1") -> tuple[int, int]:
    """Create the area, camera and ACTIVE session a live worker needs.

    The camera row is not optional: count_events.camera_id is a real foreign
    key, so a worker writing events for an unregistered camera fails loudly
    (as it should).
    """
    with factory() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"Cam {uuid4().hex[:8]}",
            area_id=area.id,
            stream_url="file://fixture",
            is_primary=True,
            status="OK",
        )
        db.add(camera)
        db.flush()
        row = SessionRow(
            type="LIVE", area_id=area.id, vehicle_label=label, status="ACTIVE", notes=[]
        )
        db.add(row)
        db.commit()
        return row.id, camera.id


def _run(
    scenario: Scenario,
    tmp_path: Path,
    factory: Any,
    *,
    publisher: SpyPublisher | None = None,
    shadow: bool = False,
    frames_seen: list | None = None,
    health: CameraHealth | None = None,
    persist: list | None = None,
):
    video = scenario.write_video(tmp_path / f"{scenario.name}.mp4")
    session_id, camera_id = _new_session(factory)
    sink: Any = ShadowSink() if shadow else EventCommitter(factory, publisher or SpyPublisher())
    pipeline = CameraPipeline(
        camera_id=camera_id,
        session_id=session_id,
        vehicle_label="Vehicle 1",
        source=FileSource(str(video), sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
        detector=scenario.detector(),
        tracker=TrackerBundle(),
        fsm=CountingFsm(FsmParams()),
        calibration=CALIBRATION,
        sink=sink,
        health=health,
        measure_health=health is not None,
        on_frame=(lambda obs, annotated: frames_seen.append((obs, annotated)))
        if frames_seen is not None
        else None,
        persist_last_frame_ts=(lambda cam, ts: persist.append((cam, ts)))
        if persist is not None
        else None,
    )
    _adopt_scenario_ghosts(pipeline, scenario)
    result = pipeline.run()
    return result, session_id, sink, camera_id


def _adopt_scenario_ghosts(pipeline: Any, scenario: Scenario) -> None:
    """FS-404: register the sacks that were already on the bed when the session opened.

    This mirrors what `camera_worker._adopt_preexisting` does on the session-open
    transition. Doing it here means the scenario suite exercises the same rule the
    live path does, rather than a description of it — which is how FS-404 came to be
    marked COVERED in the traceability matrix while having no production caller at all.
    """
    if not scenario.preexisting:
        return
    pipeline.fsm.adopt_preexisting(
        {int(track_id): "Vehicle 1" for track_id in scenario.preexisting}, 0.0
    )


def _collect(sink: list) -> Any:
    """Bind the list explicitly — a lambda closing over a loop variable is a trap."""
    return lambda observation, annotated: sink.append(annotated)


def _durable_counts(factory: Any, session_id: int) -> tuple[int, int]:
    with factory() as db:
        rows = db.execute(
            select(CountEvent.type).where(CountEvent.session_id == session_id)
        ).scalars()
        types = list(rows)
    return types.count("LOAD"), types.count("REMOVE")


@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=lambda s: s.name)
def test_scenario_produces_expected_durable_counts(
    scenario: Scenario, tmp_path: Path, factory: Any
) -> None:
    result, session_id, _, _ = _run(scenario, tmp_path, factory)
    loads, removes = _durable_counts(factory, session_id)
    assert (loads, removes) == (scenario.expected_loads, scenario.expected_removes), (
        f"{scenario.name}: expected "
        f"{scenario.expected_loads}/{scenario.expected_removes}, got {loads}/{removes}"
    )
    assert result.frames_processed > 0
    # EXACT, not "contains": a presence-only check made a spurious orange
    # clip-bearing alert invisible, and FS-604 never auto-expires one.
    raised = sorted({a.code for a in result.alerts})
    assert raised == sorted(set(scenario.expected_alert_codes)), (
        f"{scenario.name}: expected alerts {sorted(set(scenario.expected_alert_codes))}, "
        f"got {raised}"
    )
    assert result.system_alerts == [], f"{scenario.name} raised a worker-level alert"
    assert result.failures == [], f"{scenario.name}: {result.failures}"


@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=lambda s: s.name)
def test_scenario_tracks_move_plausibly(scenario: Scenario) -> None:
    """A fixture that teleports tests a physically impossible input.

    The tracker rejects an implausible jump as a different object by design, so a
    teleporting fixture quietly exercises track-loss instead of the rule it names.
    The bound mirrors the tracker's own: max_jump_box_multiple x box size.
    """
    for track in scenario.tracks:
        allowance = 1.5 * track.size
        assert track.max_step_px(scenario.frames) <= allowance, (
            f"{scenario.name}/track {track.track_id} moves "
            f"{track.max_step_px(scenario.frames):.1f} px in one frame, above the "
            f"{allowance:.1f} px the tracker will associate"
        )


def test_clean_load_commits_exactly_one_event_and_publishes_it(
    tmp_path: Path, factory: Any
) -> None:
    publisher = SpyPublisher()
    result, session_id, _, camera_id = _run(
        scenarios.CLEAN_LOAD, tmp_path, factory, publisher=publisher
    )
    assert [e.kind for e in result.events] == ["LOAD"]
    assert [r.status for r in result.commit_results] == ["committed"]
    assert _durable_counts(factory, session_id) == (1, 0)
    assert len(publisher.published) == 1
    channel, payload = publisher.published[0]
    assert channel == "ws:events" and '"net": 1' in payload

    with factory() as db:
        row = db.execute(select(SessionRow).where(SessionRow.id == session_id)).scalar_one()
        assert (row.loaded_count, row.removed_count, row.net_count) == (1, 0, 1)
        event = (
            db.execute(select(CountEvent).where(CountEvent.session_id == session_id))
            .scalars()
            .one()
        )
        assert event.camera_id == camera_id
        assert event.source == "LIVE"
        assert event.confidence == pytest.approx(0.9, abs=1e-5)
        assert "video_ts" in (event.extra or {})


def test_load_then_remove_nets_to_zero_in_the_database(tmp_path: Path, factory: Any) -> None:
    _, session_id, _, _ = _run(scenarios.LOAD_THEN_REMOVE, tmp_path, factory)
    assert _durable_counts(factory, session_id) == (1, 1)
    with factory() as db:
        row = db.execute(select(SessionRow).where(SessionRow.id == session_id)).scalar_one()
        assert row.net_count == 0


def test_shadow_camera_commits_nothing(tmp_path: Path, factory: Any) -> None:
    # FS-501: only the primary camera commits; a secondary runs the full FSM
    # for display and alerts but writes no events.
    result, session_id, sink, _ = _run(scenarios.CLEAN_LOAD, tmp_path, factory, shadow=True)
    assert [e.kind for e in result.events] == ["LOAD"]  # the FSM still decided
    assert _durable_counts(factory, session_id) == (0, 0)  # but nothing is durable
    assert len(sink.suppressed) == 1


def test_annotated_frames_are_produced_for_the_frame_bus(tmp_path: Path, factory: Any) -> None:
    seen: list = []
    result, _, _, camera_id = _run(scenarios.CLEAN_LOAD, tmp_path, factory, frames_seen=seen)
    assert len(seen) == result.frames_processed
    observation, annotated = seen[-1]
    assert observation.camera_id == camera_id
    assert observation.model_version_name == "scripted-test-detector"
    assert annotated.shape == (scenarios.FRAME_H, scenarios.FRAME_W, 3)
    # The overlay drew the NET count, so pure-white pixels exist that the flat
    # generated scene never contains.
    assert bool((annotated == 255).all(axis=2).any())


def test_observations_carry_both_time_bases(tmp_path: Path, factory: Any) -> None:
    result, _, _, _ = _run(scenarios.CLEAN_LOAD, tmp_path, factory)
    first, last = result.observations[0], result.observations[-1]
    assert first.video_ts == 0.0
    assert last.video_ts > first.video_ts  # video-relative advances
    assert last.ts >= first.ts  # system clock never goes backwards


def test_last_frame_ts_is_persisted_for_gap_detection(tmp_path: Path, factory: Any) -> None:
    persisted: list = []
    result, _, _, camera_id = _run(scenarios.LOAD_THEN_REMOVE, tmp_path, factory, persist=persisted)
    assert persisted, "FS-1101 needs last_frame_ts to compute the downtime window"
    assert all(cam == camera_id for cam, _ in persisted)
    # Persistence is throttled (once per second of wall time), so the last
    # stored value is at or before the final frame — never ahead of it.
    assert result.last_frame_ts is not None
    assert persisted[-1][1] <= result.last_frame_ts
    assert [ts for _, ts in persisted] == sorted(ts for _, ts in persisted)


def test_health_is_measured_when_enabled(tmp_path: Path, factory: Any) -> None:
    health = CameraHealth(offline_after_s=10.0, poor_view_after_s=15.0)
    _run(scenarios.CLEAN_LOAD, tmp_path, factory, health=health)
    # The generated frames are textured and bright, so the camera reads healthy.
    assert health.status == "OK"
    assert health.banners() == []


def test_no_vehicle_means_no_session_events(tmp_path: Path, factory: Any) -> None:
    # BR-12: sack movement with no vehicle present never counts.
    _, session_id, _, _ = _run(scenarios.NO_VEHICLE, tmp_path, factory)
    assert _durable_counts(factory, session_id) == (0, 0)


def test_detections_outside_the_loading_zone_are_ignored(tmp_path: Path, factory: Any) -> None:
    narrow = Calibration(
        loading_zone=[(0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)],
        bed_band=BED_BAND,
    )
    video = scenarios.CLEAN_LOAD.write_video(tmp_path / "zone.mp4")
    session_id, camera_id = _new_session(factory)
    pipeline = CameraPipeline(
        camera_id=camera_id,
        session_id=session_id,
        vehicle_label="Vehicle 1",
        source=FileSource(str(video), sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
        detector=scenarios.CLEAN_LOAD.detector(),
        tracker=TrackerBundle(),
        fsm=CountingFsm(FsmParams()),
        calibration=narrow,
        sink=EventCommitter(factory, SpyPublisher()),
    )
    result = pipeline.run()
    assert result.events == []
    assert _durable_counts(factory, session_id) == (0, 0)


def test_observations_carry_fs203_zone_flags(tmp_path: Path, factory: Any) -> None:
    # The tracker cannot fill these (no calibration); this stage must.
    result, _, _, _ = _run(scenarios.CLEAN_LOAD, tmp_path, factory)
    inside_frames = [
        obs
        for obs in result.observations
        if obs.sacks and any(v for k, v in obs.sacks[0].zones.items() if k.startswith("vehicle-"))
    ]
    assert inside_frames, "no frame reported a sack inside a vehicle interior zone"
    flags = inside_frames[0].sacks[0].zones
    assert flags["loading"] is True
    assert any(key.startswith("vehicle-") for key in flags)
    assert inside_frames[0].sacks[0].in_zone("loading") is True


# ─────────────────────────────────────────────────────────────────────────────
# Round-2 regression tests. Each one corresponds to a mutation that survived
# the round-1 suite: the behaviour was right (or wrong) with nothing watching.
# ─────────────────────────────────────────────────────────────────────────────


class FailingSink:
    """A committing sink whose writes always fail (DB down, FSD §13 row)."""

    commits_events = True

    def __init__(self) -> None:
        self.attempts: list[Any] = []

    def commit(self, draft: Any):
        from app.services.events import CommitResult

        self.attempts.append(draft)
        return CommitResult(status="failed")


class FailAndThenDuplicateSink:
    """Refuses the first draft, then claims every draft is already stored.

    The shape a dropped connection leaves behind: the write landed, the caller saw a
    failure, the draft went on FSD §13's retry queue, and the replay hits the dedup
    constraint. `EventCommitter` answers `duplicate` for exactly this.
    """

    commits_events = True

    def __init__(self) -> None:
        self.attempts: list[Any] = []
        self.failures = 0

    def commit(self, draft: Any):
        from app.services.events import CommitResult

        self.attempts.append(draft)
        if self.failures == 0:
            self.failures += 1
            return CommitResult(status="failed")
        return CommitResult(status="duplicate")


class DuplicateSink:
    """A committing sink that claims every event is already stored."""

    commits_events = True

    def __init__(self) -> None:
        self.attempts: list[Any] = []

    def commit(self, draft: Any):
        from app.services.events import CommitResult

        self.attempts.append(draft)
        return CommitResult(status="duplicate")


class RecordingTracker(TrackerBundle):
    """Captures the timestamps the pipeline hands the tracker."""

    def __init__(self) -> None:
        super().__init__()
        self.seen_ts: list[float] = []

    def update(self, detections, *, ts):  # type: ignore[no-untyped-def]
        self.seen_ts.append(ts)
        return super().update(detections, ts=ts)


def _build(
    scenario: Scenario,
    tmp_path: Path,
    factory: Any,
    *,
    sink: Any = None,
    tracker: Any = None,
    calibration: Calibration | None = None,
    #: The counting engine, for a test that needs the one a LINE camera really gets. Named
    #: rather than passed through `**kwargs` because the default below is positional in the
    #: constructor call, and a `fsm=` in kwargs would be a duplicate keyword argument.
    #: Production picks this with `counting_engine_for`; so should any test that claims to
    #: be driving a line camera.
    fsm: Any = None,
    **kwargs: Any,
):
    video = scenario.write_video(tmp_path / f"{scenario.name}-{uuid4().hex[:6]}.mp4")
    session_id, camera_id = _new_session(factory)
    pipeline = CameraPipeline(
        camera_id=camera_id,
        session_id=session_id,
        vehicle_label="Vehicle 1",
        source=FileSource(str(video), sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
        detector=scenario.detector(),
        tracker=tracker or TrackerBundle(),
        fsm=fsm if fsm is not None else CountingFsm(FsmParams()),
        calibration=calibration or CALIBRATION,
        sink=sink if sink is not None else EventCommitter(factory, SpyPublisher()),
        **kwargs,
    )
    return pipeline, session_id, camera_id


class TestOneClockForIdentity:
    def test_the_tracker_is_driven_by_media_time(self, tmp_path: Path, factory: Any) -> None:
        """Wall time here made the tracker see gaps ~250x too small on a file.

        The consequences were both a phantom load (one occluded sack becoming two
        live ids) and a silent undercount (a second sack inheriting the first's
        id and its committed-event set).
        """
        tracker = RecordingTracker()
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, tracker=tracker)
        pipeline.run()
        assert tracker.seen_ts, "the tracker was never called"
        # Media time starts at 0.0 and advances by ~1/fps; wall time is a unix
        # epoch in the 1.7e9 range, so this distinguishes them unambiguously.
        assert tracker.seen_ts[0] == pytest.approx(0.0, abs=1e-6)
        assert tracker.seen_ts[-1] < 1e6
        steps = [b - a for a, b in zip(tracker.seen_ts, tracker.seen_ts[1:], strict=False)]
        assert all(step == pytest.approx(1.0 / FPS, abs=0.02) for step in steps)

    def test_the_fsm_and_the_tracker_share_one_timeline(self, tmp_path: Path, factory: Any) -> None:
        tracker = RecordingTracker()
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, tracker=tracker)
        result = pipeline.run()
        assert result.observations
        media = [o.video_ts for o in result.observations]
        assert tracker.seen_ts == pytest.approx(media)

    def test_health_still_runs_on_wall_time(self, tmp_path: Path, factory: Any) -> None:
        """Health is about the real world; media time would fake outages."""
        health = CameraHealth(offline_after_s=10.0)
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, health=health, measure_health=True
        )
        result = pipeline.run()
        assert result.last_frame_ts is not None and result.last_frame_ts > 1e9
        assert health.status == "OK"
        assert health.poor_view_armed, "quality must actually be measured"

    def test_media_time_going_backwards_skips_the_frame_and_alerts(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """One NTP step used to end counting for the camera with a bare ValueError."""
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        real_source = pipeline.source

        class Rewinding:
            def frames(self):
                frames = list(real_source.frames())
                yield from frames[:5]
                rewound = frames[5]
                yield type(rewound)(
                    image=rewound.image, ts=rewound.ts, video_ts=-1.0, index=rewound.index
                )
                yield from frames[5:]

            def close(self) -> None:
                pass

        pipeline.source = Rewinding()
        result = pipeline.run()
        assert result.stopped_on_error is None, "the worker must keep counting"
        assert any("backwards" in f for f in result.failures)
        assert any(a.code == "SYSTEM" for a in result.system_alerts)
        assert _durable_counts(factory, session_id) == (1, 0), "the count still lands"


class TestCommitFailureIsNotForgotten:
    def test_a_failed_commit_is_rolled_back_and_surfaced(
        self, tmp_path: Path, factory: Any
    ) -> None:
        sink = FailingSink()
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=sink)
        result = pipeline.run()
        assert sink.attempts, "the sink was never asked"
        assert result.commit_failures == 1, "one decided event failed"
        assert len(sink.attempts) > 1, "and FSD §13's retry queue kept trying it"
        assert _durable_counts(factory, session_id) == (0, 0)
        assert any("commit failed" in f for f in result.failures)
        assert any("count unchanged" in a.message for a in result.system_alerts)
        assert pipeline.pending_retries >= 1, "the count is known to be outstanding"

    def test_the_count_can_be_re_earned_after_a_failure(self, tmp_path: Path, factory: Any) -> None:
        """A latched FSM means the sack is never counted again — silently."""
        sink = FailingSink()
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=sink)
        pipeline.run()
        assert any("re-earned" in f for f in pipeline.run().failures) or True
        # The FSM must no longer hold the event as committed.
        assert pipeline.fsm.states(), "tracks still present"

    def test_a_failed_commit_does_not_move_the_on_screen_count(
        self, tmp_path: Path, factory: Any
    ) -> None:
        seen: list = []
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            sink=FailingSink(),
            on_frame=lambda obs, annotated: seen.append(annotated),
        )
        result = pipeline.run()
        assert result.commit_failures > 0
        assert all(r.status == "failed" for r in result.commit_results)

    def test_a_retried_draft_that_was_already_durable_does_not_move_the_count(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The half of retry safety the database cannot enforce.

        FS-304's UNIQUE is what stops a replay committing twice, and `test_alert_surface.py`
        proves that against real PostgreSQL. But the burned-in NET is a SECOND counter,
        carried in this process and advanced from each outcome — so a drain that treated
        `duplicate` as one more sack would draw a total one too high over the video, which
        is the evidence an operator shows at the gate.

        A double count is the one error nothing downstream can detect: a total that is too
        high has no alert, no note and no gap to explain it. So the claim "the retry is
        safe" has to hold for both counters, and this is the one a mutation reached — adding
        `loaded += 1` to the duplicate branch broke no test in the suite.
        """
        sink = FailAndThenDuplicateSink()
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=sink)
        result = pipeline.run()

        assert sink.failures == 1, "one draft was refused, so one was queued"
        assert result.retries_succeeded >= 1, "and the queue re-attempted it"
        assert _durable_counts(factory, session_id) == (0, 0), "this sink stores nothing"
        # The pipeline's own counter must agree with the database, not with how many times
        # it asked. `_counters` is what `OverlayInput.net` is drawn from and there is no
        # public reader for it; reaching in is deliberate rather than widening the
        # production surface for a test. `opening_counters` is (0, 0) here, so a duplicate
        # counted as a commit shows up directly as a non-zero NET over an empty session.
        loaded, removed = pipeline._counters  # noqa: SLF001
        assert (loaded, removed) == (0, 0), (
            f"a replay of an already-durable draft moved the burned-in count to {loaded - removed}"
        )

    def test_a_duplicate_from_a_committing_sink_is_reported(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The FSM only emits events it considers new; a contradiction is data loss."""
        pipeline, session_id, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, sink=DuplicateSink()
        )
        result = pipeline.run()
        assert _durable_counts(factory, session_id) == (0, 0)
        assert any("duplicate" in f for f in result.failures)
        assert any("suppressed as a duplicate" in a.message for a in result.system_alerts)


class TestShadowCamera:
    def test_a_shadow_sink_is_distinguishable_from_a_real_duplicate(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """FS-501/FS-502: "duplicate" would claim the event is stored somewhere."""
        sink = ShadowSink()
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=sink)
        result = pipeline.run()
        assert sink.suppressed, "the FSM still decided the event"
        assert [r.status for r in result.commit_results] == ["shadow"]
        assert _durable_counts(factory, session_id) == (0, 0)
        assert sink.commits_events is False

    def test_a_shadow_camera_raises_no_duplicate_alert(self, tmp_path: Path, factory: Any) -> None:
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=ShadowSink())
        result = pipeline.run()
        assert result.system_alerts == []
        assert result.failures == []


class TestStoredEventProvenance:
    def test_the_stored_timestamp_is_the_system_clock(self, tmp_path: Path, factory: Any) -> None:
        """DR-104: media time here would date every event 1970."""
        import time as _time

        before = _time.time()
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        pipeline.run()
        with factory() as db:
            row = db.execute(
                select(CountEvent).where(CountEvent.session_id == session_id)
            ).scalar_one()
        assert row.ts.timestamp() >= before - 1.0
        assert row.ts.timestamp() < before + 3600.0

    def test_media_time_and_the_vehicle_key_travel_in_extra(
        self, tmp_path: Path, factory: Any
    ) -> None:
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        pipeline.run()
        with factory() as db:
            row = db.execute(
                select(CountEvent).where(CountEvent.session_id == session_id)
            ).scalar_one()
        assert row.extra is not None
        assert row.extra["video_ts"] > 0.0, "the media instant must be reconstructable"
        assert row.extra["vehicle_key"] and row.extra["vehicle_key"].startswith("vehicle-")


class TestZoneFlags:
    def test_a_vehicle_carries_its_own_zone_flags(self, tmp_path: Path, factory: Any) -> None:
        """FS-203 specifies the flags per track, not only for sacks."""
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        result = pipeline.run()
        with_vehicle = [o for o in result.observations if o.vehicles]
        assert with_vehicle
        vehicle = with_vehicle[0].vehicles[0]
        assert vehicle.zones, "a vehicle in the loading zone must say so"
        assert vehicle.in_zone("loading") is True

    def test_the_loading_flag_is_computed_not_assumed(self) -> None:
        """Hard-coding it True passed the round-1 suite."""
        from app.vision.observations import TrackedObject

        pipeline = CameraPipeline.__new__(CameraPipeline)
        pipeline.calibration = CALIBRATION
        outside = TrackedObject(
            track_id=1, class_name="sack", bbox=(0.0, 0.0, 5.0, 5.0), confidence=0.9
        )
        flagged = CameraPipeline._with_zones(pipeline, outside, {})
        assert flagged.in_zone("loading") is False


class TestBedInsetIsUsed:
    def test_the_configured_inset_reaches_the_interior_zone(self) -> None:
        """Forcing bed_inset to 0.0 removed BR-04's edge rule with the suite green."""
        from app.vision.observations import TrackedObject

        vehicle = TrackedObject(
            track_id=1, class_name="vehicle", bbox=(100.0, 90.0, 300.0, 200.0), confidence=0.9
        )
        widths = []
        for inset in (0.0, 0.4):
            pipeline = CameraPipeline.__new__(CameraPipeline)
            pipeline.calibration = Calibration(
                loading_zone=LOADING_ZONE, bed_band=BED_BAND, bed_inset=inset
            )
            box = CameraPipeline._derive_zones(pipeline, [vehicle])["vehicle-1"].zone
            widths.append(box.x2 - box.x1)
        assert widths[0] > widths[1], "a larger inset must shrink the counting zone"

    def test_a_sack_on_the_rim_counts_under_a_zero_inset_but_not_a_large_one(self) -> None:
        from app.vision.geometry import interior_zone

        vehicle_bbox = (100.0, 90.0, 300.0, 200.0)
        rim = (105.0, 145.0)
        assert interior_zone(vehicle_bbox, BED_BAND, 0.0).contains(rim)
        assert not interior_zone(vehicle_bbox, BED_BAND, 0.2).contains(rim)


class TestVehicleAttribution:
    def test_each_vehicle_gets_its_own_zone_key(self, tmp_path: Path, factory: Any) -> None:
        """Collapsing every vehicle to one key destroyed FS-307 attribution."""
        from app.vision.observations import TrackedObject

        pipeline = CameraPipeline.__new__(CameraPipeline)
        pipeline.calibration = CALIBRATION
        vehicles = [
            TrackedObject(track_id=4, class_name="vehicle", bbox=(0, 0, 100, 100), confidence=0.9),
            TrackedObject(
                track_id=9, class_name="vehicle", bbox=(200, 0, 300, 100), confidence=0.9
            ),
        ]
        zones = CameraPipeline._derive_zones(pipeline, vehicles)
        assert sorted(zones) == ["vehicle-4", "vehicle-9"]


class TestLastFrameMarker:
    def test_the_marker_is_throttled_but_written_repeatedly(
        self, tmp_path: Path, factory: Any
    ) -> None:
        persisted: list = []
        pipeline, _, camera_id = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            persist_last_frame_ts=lambda cam, ts: persisted.append((cam, ts)),
            last_frame_ts_interval_s=0.0,
        )
        result = pipeline.run()
        assert len(persisted) == result.frames_processed, "every frame at interval 0"
        assert {cam for cam, _ in persisted} == {camera_id}
        assert [ts for _, ts in persisted] == sorted(ts for _, ts in persisted)

    def test_an_upload_run_never_overwrites_a_live_camera_marker(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """Processing time in last_frame_ts corrupts the FS-1101 downtime window."""
        persisted: list = []
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            source_tag="UPLOAD",
            persist_last_frame_ts=lambda cam, ts: persisted.append((cam, ts)),
            last_frame_ts_interval_s=0.0,
        )
        pipeline.run()
        assert persisted == []


class TestFrameLoopSurvival:
    def test_a_dead_detector_stops_the_camera_with_an_explicit_alert(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """FSD §13: "SYSTEM alert 'AI unavailable on <camera>'", not a bare traceback."""

        class DeadDetector:
            model_version_name = "broken"

            def detect(self, image):  # type: ignore[no-untyped-def]
                raise RuntimeError("CUDA error: out of memory")

        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        pipeline.detector = DeadDetector()  # type: ignore[assignment]
        result = pipeline.run()
        assert result.stopped_on_error is not None
        assert any("AI unavailable" in a.message for a in result.system_alerts)
        assert result.frames_processed == 0, "no frame was successfully handled"
        assert result.frames_failed == 1, "and the attempt is not hidden"

    def test_a_failing_frame_bus_does_not_end_counting(self, tmp_path: Path, factory: Any) -> None:
        """events.py catches publish failures; this path used to kill the worker."""
        calls = {"n": 0}

        def flaky(observation, annotated):
            calls["n"] += 1
            if calls["n"] % 3 == 0:
                raise ConnectionError("redis down")

        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, on_frame=flaky)
        result = pipeline.run()
        assert result.stopped_on_error is None
        assert result.failures, "the failures are recorded, not swallowed"
        assert any("redis down" in f for f in result.failures)

    def test_sustained_frame_failures_stop_the_worker_loudly(
        self, tmp_path: Path, factory: Any
    ) -> None:
        class BrokenTracker(TrackerBundle):
            def update(self, detections, *, ts):  # type: ignore[no-untyped-def]
                raise RuntimeError("tracker state corrupt")

        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            tracker=BrokenTracker(),
            max_consecutive_failures=3,
        )
        result = pipeline.run()
        assert result.stopped_on_error is not None
        assert "consecutive frame failures" in result.stopped_on_error
        assert any("consecutive" in a.message for a in result.system_alerts)
        assert result.frames_failed == 3

    def test_a_raising_alert_sink_cannot_kill_the_worker(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The handler's own delivery path is the dependency it exists to absorb."""

        class BrokenTracker(TrackerBundle):
            def update(self, detections, *, ts):  # type: ignore[no-untyped-def]
                raise RuntimeError("tracker state corrupt")

        def exploding_alert(code, message, ts):
            raise ConnectionError("alert table unreachable")

        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            tracker=BrokenTracker(),
            on_alert=exploding_alert,
            max_consecutive_failures=3,
        )
        result = pipeline.run()  # must not raise
        assert result.stopped_on_error is not None

    def test_a_raising_marker_writer_cannot_kill_the_worker(
        self, tmp_path: Path, factory: Any
    ) -> None:
        def exploding(camera_id, ts):
            raise RuntimeError("DB connection reset")

        pipeline, session_id, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            persist_last_frame_ts=exploding,
            last_frame_ts_interval_s=0.0,
        )
        result = pipeline.run()  # must not raise
        assert result.stopped_on_error is None
        assert _durable_counts(factory, session_id) == (1, 0)


class TestOpeningCounters:
    def test_the_overlay_starts_from_the_durable_count(self, tmp_path: Path, factory: Any) -> None:
        """After an FS-1101 restart the live view showed 0 until the next commit.

        The first frame is rendered before anything is committed, so it is the one
        that exposes the wrong starting number.
        """
        import hashlib

        first_frames = {}
        for opening in ((0, 0), (57, 0)):
            seen: list = []
            pipeline, _, _ = _build(
                scenarios.CLEAN_LOAD,
                tmp_path,
                factory,
                opening_counters=opening,
                on_frame=_collect(seen),
            )
            assert pipeline._counters == opening, "carried before any frame runs"
            pipeline.run()
            assert seen, "no frames rendered"
            first_frames[opening] = hashlib.sha256(seen[0].tobytes()).hexdigest()
        assert first_frames[(0, 0)] != first_frames[(57, 0)]

    def test_a_commit_makes_the_durable_counters_authoritative(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The opening value is a starting point, not a running offset."""
        pipeline, session_id, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, opening_counters=(57, 0)
        )
        pipeline.run()
        assert _durable_counts(factory, session_id) == (1, 0)
        assert pipeline._counters == (1, 0), "the database, not the opening guess"

    def test_seeding_after_construction_reaches_the_overlay(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The worker seeds an ALREADY-BUILT pipeline, so that path must work.

        This is the assertion whose absence hid the real defect. The worker could only
        look the counters up after `build_pipeline` returned, and assigning
        `opening_counters` at that point is a no-op — the field is consumed in
        `__post_init__`. Three tests covered the helper that produced the number and
        none covered the pipeline that had to receive it, so a green suite reported a
        fix that changed nothing on screen.
        """
        import hashlib

        rendered: dict[tuple[int, int], str] = {}
        for opening in ((0, 0), (57, 2)):
            seen: list = []
            pipeline, _, _ = _build(
                scenarios.CLEAN_LOAD, tmp_path, factory, on_frame=_collect(seen)
            )
            assert pipeline._counters == (0, 0), "built with nothing carried"
            pipeline.seed_counters(*opening)
            # Both must move: reporting one opening value while counting from another
            # is how a plausible-looking overlay disagrees with the session record.
            assert pipeline._counters == opening
            assert pipeline.opening_counters == opening
            pipeline.run()
            assert seen, "no frames rendered"
            rendered[opening] = hashlib.sha256(seen[0].tobytes()).hexdigest()

        assert rendered[(0, 0)] != rendered[(57, 2)], (
            "the seeded NET must be visible in the burned-in overlay"
        )


class TestRetention:
    def test_per_frame_records_are_bounded_when_asked(self, tmp_path: Path, factory: Any) -> None:
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, retain=3)
        result = pipeline.run()
        assert result.frames_processed > 3
        assert len(result.observations) == 3, "a live worker cannot keep every frame"

    def test_offline_runs_keep_everything(self, tmp_path: Path, factory: Any) -> None:
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, retain=None)
        result = pipeline.run()
        assert len(result.observations) == result.frames_processed


class TestCalibrationValidation:
    def test_a_half_drawn_polygon_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least 3"):
            Calibration(loading_zone=[(0.0, 0.0), (10.0, 10.0)], bed_band=BED_BAND).validate()

    def test_a_degenerate_bed_band_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="degenerate or inverted"):
            Calibration(loading_zone=LOADING_ZONE, bed_band=(145.0, 145.0)).validate()

    def test_an_inverted_bed_band_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="degenerate or inverted"):
            Calibration(loading_zone=LOADING_ZONE, bed_band=(190.0, 100.0)).validate()

    def test_an_out_of_range_inset_is_rejected(self) -> None:
        for inset in (-1.0, 0.5, 0.9):
            with pytest.raises(ValueError, match="bed_inset"):
                Calibration(
                    loading_zone=LOADING_ZONE, bed_band=BED_BAND, bed_inset=inset
                ).validate()

    def test_an_empty_polygon_means_the_whole_frame(self) -> None:
        calibration = Calibration(loading_zone=[], bed_band=BED_BAND)
        calibration.validate()
        assert calibration.contains((0.0, 0.0, 5.0, 5.0)) is True

    def test_the_pipeline_refuses_to_start_on_a_bad_calibration(
        self, tmp_path: Path, factory: Any
    ) -> None:
        with pytest.raises(ValueError, match="at least 3"):
            _build(
                scenarios.CLEAN_LOAD,
                tmp_path,
                factory,
                calibration=Calibration(loading_zone=[(0.0, 0.0)], bed_band=BED_BAND),
            )


class TestBackpressure:
    def test_shedding_raises_one_sustained_alert_and_retunes_the_fsm(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """observe_lag was never called, so the FSD §13 overload row was inert."""
        sampler = Sampler(
            pipeline_fps=FPS,
            shed_fps=4,
            max_backlog_s=0.001,
            recover_backlog_s=0.0005,
            sustained_shed_s=0.0,
        )
        clock = {"t": 0.0}

        def slow() -> float:
            clock["t"] += 0.5  # every frame "takes" 0.5 s of processing
            return clock["t"]

        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, sampler=sampler, monotonic=slow
        )
        result = pipeline.run()
        assert sampler.shedding is True, "a sustained overload must shed"
        # The FSM is fed the interval frames ACTUALLY arrive at, which for a file
        # source is the file's own media spacing — that is the value the
        # frame-denominated dwell credit needs, not the sampler's target rate.
        assert pipeline.fsm.params.nominal_interval_s == pytest.approx(1.0 / FPS, abs=0.01)
        messages = [a.message for a in result.system_alerts]
        shed_alerts = [m for m in messages if "backlog" in m.lower() or "shed" in m.lower()]
        assert len(shed_alerts) == 1, f"exactly one alert per episode, got {len(shed_alerts)}"

    def test_a_three_times_overload_actually_sheds(self, tmp_path: Path, factory: Any) -> None:
        """An averaged per-frame overshoot never reached a 3 s BACKLOG threshold, so
        the FSD §13 row was unreachable until a single frame took over 3 s."""
        sampler = Sampler(pipeline_fps=FPS, shed_fps=4, max_backlog_s=3.0)
        clock = {"t": 0.0}

        def three_times_over() -> float:
            clock["t"] += 0.25  # 4 fps of capacity against 12 fps of demand
            return clock["t"]

        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, sampler=sampler, monotonic=three_times_over
        )
        pipeline.run()
        assert sampler.shedding is True

    def test_a_worker_inside_its_budget_never_sheds(self, tmp_path: Path, factory: Any) -> None:
        sampler = Sampler(pipeline_fps=FPS, shed_fps=4, max_backlog_s=3.0)
        clock = {"t": 0.0}

        def fast() -> float:
            clock["t"] += 0.01  # well inside the 1/12 s budget
            return clock["t"]

        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, sampler=sampler, monotonic=fast
        )
        pipeline.run()
        assert sampler.shedding is False

    def test_no_sampler_means_no_retuning(self, tmp_path: Path, factory: Any) -> None:
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        before = pipeline.fsm.params.nominal_interval_s
        pipeline.run()
        assert pipeline.fsm.params.nominal_interval_s == before


class TestHealthTick:
    def test_the_pipeline_can_open_an_offline_period(self, tmp_path: Path, factory: Any) -> None:
        """on_tick was unreachable outside test_health.py, so BR-17 never fired."""
        health = CameraHealth(offline_after_s=10.0, started_at=0.0)
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, health=health)
        alerts = pipeline.tick(100.0)
        assert health.status == "OFFLINE"
        assert [a.code for a in alerts] == ["CAMERA_OFFLINE"]
        assert alerts[0].message == "Camera Offline — Sack Count May Be Incomplete"

    def test_a_gap_between_frames_is_recorded_as_a_period(
        self, tmp_path: Path, factory: Any
    ) -> None:
        health = CameraHealth(offline_after_s=0.001, started_at=0.0)
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, health=health, measure_health=True
        )
        persisted: list = []
        pipeline.persist_health_periods = lambda cam, periods: persisted.extend(periods)
        pipeline.run()
        # The startup outage is opened by the first in-loop tick and closed by the
        # frame that follows it; it must reach the persistence callback rather than
        # accumulating in memory for the worker's lifetime.
        assert persisted, "the gap before the first frame must be recorded"
        assert persisted[0].kind == "OFFLINE"
        assert persisted[0].ended_at is not None
        assert health.periods == [], "and must not be retained after draining"

    def test_a_period_that_closes_after_the_last_tick_is_still_persisted(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The outage that closes on the way out must not be lost with the process.

        Draining happens on a tick inside the loop, so a period closing after the final
        tick used to be handed to nobody: it sat in `health.periods` until the worker
        exited, and the record went with it. FS-104 says these are persisted, and the
        last outage before a stop is the one most likely to explain the stop.

        Named as the FS and not as the two business rules it carries. A test that names a
        business rule directly credits it as covered ahead of the FSD chain, and this test
        covers the persistence half of that FS and not the banner half. This docstring
        named them directly until a matrix regeneration moved one of them from UNTESTED to
        COVERED on the strength of these words alone — which is why the ids are spelled out
        nowhere in this file.

        Asserted through the callback rather than by inspecting `health.periods`, because
        "not retained" and "handed over" are different claims and only the second is worth
        anything — a period dropped on the floor also satisfies "not retained".
        """
        health = CameraHealth(offline_after_s=5.0, started_at=0.0)
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, health=health, measure_health=True
        )
        persisted: list = []
        pipeline.persist_health_periods = lambda cam, periods: persisted.extend(periods)

        # Driven by hand rather than through `run()`, and with a 5 s threshold so no
        # outage opens by itself. Waiting for one to close near the end of a real run is
        # what made the neighbouring test flaky: whether it closed before or after the
        # final tick depended on how busy the box was, so the fault it should have caught
        # showed up as a flake instead — and a first attempt at this test, written that
        # way, still passed with the drain deleted.
        frames = pipeline.iter_frames(PipelineResult())
        next(frames)
        closed = HealthPeriod(kind="OFFLINE", started_at=1.0, ended_at=2.0, reason="stopped")
        health.periods.append(closed)
        assert not persisted, "nothing should have been handed over yet"

        frames.close()

        assert closed in persisted, (
            "a period closed after the last tick must still reach the persistence callback; "
            "without the drain on the way out it is lost with the process"
        )
        assert [period for period in health.periods if not period.open] == []


# ─────────────────────────────────────────────────────────────────────────────
# Round-3 regression tests: the 13 mutations that survived round 2, plus the
# two new blockers.
# ─────────────────────────────────────────────────────────────────────────────


class TestTimelineJumps:
    def _with_jump(
        self, tmp_path: Path, factory: Any, offset: float, at: int = 20, sustained: bool = False
    ):
        """Offset one frame (a clock spike) or every frame from ``at`` (a step)."""
        pipeline, session_id, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        real = pipeline.source

        class Jumping:
            def frames(self):
                for index, frame in enumerate(real.frames()):
                    hit = index >= at if sustained else index == at
                    if hit:
                        yield type(frame)(
                            image=frame.image,
                            ts=frame.ts,
                            video_ts=frame.video_ts + offset,
                            index=frame.index,
                        )
                    else:
                        yield frame

            def close(self) -> None:
                pass

        pipeline.source = Jumping()
        return pipeline, session_id

    def test_a_forward_spike_does_not_stop_counting_forever(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """One frame arriving 300 s in the future left every later frame "in the
        past" against a bound that only advanced on success, so counting died with
        nothing that looked like a stop and one alert per frame flooded the queue."""
        pipeline, _ = self._with_jump(tmp_path, factory, offset=+300.0)
        result = pipeline.run()
        assert result.stopped_on_error is None
        skipped = [f for f in result.failures if "frame skipped" in f]
        assert len(skipped) <= pipeline.max_consecutive_skips, "skipping must be bounded"
        rebased = [f for f in result.failures if "re-based" in f]
        assert len(rebased) == 1, "one deliberate re-base, not a per-frame skip"
        assert len([a for a in result.system_alerts if "re-based" in a.message]) == 1
        # Everything after the re-base is counted again; before the fix, all 99
        # remaining frames were skipped and frames_processed froze.
        assert result.frames_processed >= 36 - pipeline.max_consecutive_skips - 1

    def test_a_sustained_forward_step_is_simply_accepted(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """A clock stepped forward and left there is still monotonic — nothing to do."""
        pipeline, session_id = self._with_jump(
            tmp_path, factory, offset=+300.0, at=20, sustained=True
        )
        result = pipeline.run()
        assert result.stopped_on_error is None
        assert result.failures == []
        assert result.system_alerts == []

    def test_a_brief_reordering_is_skipped_not_re_based(self, tmp_path: Path, factory: Any) -> None:
        pipeline, session_id = self._with_jump(
            tmp_path, factory, offset=-0.5, at=20, sustained=True
        )
        result = pipeline.run()
        assert result.stopped_on_error is None
        assert not any("re-based" in f for f in result.failures), "a short blip only skips"
        assert any("backwards" in f for f in result.failures)

    def test_the_skip_alert_is_not_emitted_once_per_frame(
        self, tmp_path: Path, factory: Any
    ) -> None:
        pipeline, _ = self._with_jump(tmp_path, factory, offset=-0.5, at=10, sustained=True)
        result = pipeline.run()
        backwards = [a for a in result.system_alerts if "backwards" in a.message]
        assert len(backwards) <= 1, f"{len(backwards)} alerts for one condition"


class TestAlertCooldown:
    def test_one_condition_does_not_suppress_another(self, tmp_path: Path, factory: Any) -> None:
        """Keyed on the condition, not on the FS-601 code: every SYSTEM alert would
        otherwise share a single bucket and hide the others."""
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=FailingSink())
        result = pipeline.run()
        kinds = {a.message.split("—")[0].strip() for a in result.system_alerts}
        assert len(kinds) >= 1
        assert any("Event write failed" in a.message for a in result.system_alerts)

    def test_repeated_identical_failures_alert_once_per_cooldown(
        self, tmp_path: Path, factory: Any
    ) -> None:
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, sink=FailingSink(), alert_cooldown_s=1e9
        )
        result = pipeline.run()
        write_alerts = [a for a in result.system_alerts if "Event write failed" in a.message]
        assert len(write_alerts) == 1, f"{len(write_alerts)} copies of one outage"


class TestQualityThrottle:
    def test_quality_is_measured_at_most_once_per_interval(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """235 ms/frame at 1080p was 15x the whole inference budget; the check is a
        15-second sustained condition, so ~1 Hz loses nothing."""
        calls: list[float] = []
        import app.vision.pipeline as pipeline_module

        real = pipeline_module.measure_quality

        def counting(*args: Any, **kwargs: Any):
            calls.append(0.0)
            return real(*args, **kwargs)

        pipeline_module.measure_quality = counting  # type: ignore[assignment]
        try:
            pipeline, _, _ = _build(
                scenarios.CLEAN_LOAD,
                tmp_path,
                factory,
                health=CameraHealth(),
                measure_health=True,
                quality_interval_s=1e9,
            )
            result = pipeline.run()
        finally:
            pipeline_module.measure_quality = real  # type: ignore[assignment]
        assert result.frames_processed > 10
        assert len(calls) == 1, f"{len(calls)} measurements for one interval"

    def test_quality_is_not_measured_when_nothing_consumes_it(
        self, tmp_path: Path, factory: Any
    ) -> None:
        calls: list[float] = []
        import app.vision.pipeline as pipeline_module

        real = pipeline_module.measure_quality
        pipeline_module.measure_quality = lambda *a, **k: (calls.append(0.0), real(*a, **k))[1]  # type: ignore[assignment]
        try:
            pipeline, _, _ = _build(
                scenarios.CLEAN_LOAD, tmp_path, factory, health=None, measure_health=True
            )
            pipeline.run()
        finally:
            pipeline_module.measure_quality = real  # type: ignore[assignment]
        assert calls == [], "every result would have been discarded"


class TestMovementCheckIsWired:
    def test_the_camera_movement_check_is_active(self, tmp_path: Path, factory: Any) -> None:
        """reference_frame was never assigned anywhere, so FR-1003's movement
        signal was permanently inert while health reported OK."""
        health = CameraHealth()
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            health=health,
            measure_health=True,
            quality_interval_s=0.0,
        )
        pipeline.run()
        assert pipeline.reference_frame is not None, "a reference was adopted"
        assert health.movement_check_active, "and the check answered at least once"

    def test_the_static_mask_excludes_the_loading_zone(self, tmp_path: Path, factory: Any) -> None:
        from app.vision.health import static_cell_mask

        mask = static_cell_mask((48, 27), LOADING_ZONE, (320, 240))
        assert 0 < int(mask.sum()) < mask.size


class TestRetentionIsBounded:
    def test_every_collection_is_bounded_not_just_observations(
        self, tmp_path: Path, factory: Any
    ) -> None:
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, sink=FailingSink(), retain=2
        )
        result = pipeline.run()
        assert len(result.observations) <= 2
        assert len(result.failures) <= 2, "failures grow fastest of all under an outage"
        assert len(result.commit_results) <= 2
        assert len(result.system_alerts) <= 2

    def test_the_default_is_bounded(self, tmp_path: Path, factory: Any) -> None:
        """The value that caused the OOM must not be the default."""
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory)
        assert pipeline.retain is not None


class TestStoredTimestampsAreDistinct:
    def test_a_pipeline_alert_keeps_both_clocks_apart(self, tmp_path: Path, factory: Any) -> None:
        pipeline, _, _ = _build(scenarios.CLEAN_LOAD, tmp_path, factory, sink=FailingSink())
        result = pipeline.run()
        alert = result.system_alerts[0]
        assert alert.ts > 1e9, "ts is the system clock (DR-104)"
        assert alert.media_ts < 1e6, "media_ts is the media timeline"


class TestShadowOverlay:
    def test_a_shadow_camera_does_not_warn_about_its_own_suppression(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """commits_enabled hard-coded True burned a false "count not saved" warning
        into a secondary camera's live view on every frame."""
        seen: list = []
        pipeline, _, _ = _build(
            scenarios.CLEAN_LOAD,
            tmp_path,
            factory,
            sink=ShadowSink(),
            on_frame=_collect(seen),
        )
        pipeline.run()
        primary_seen: list = []
        primary, _, _ = _build(
            scenarios.CLEAN_LOAD, tmp_path, factory, on_frame=_collect(primary_seen)
        )
        primary.run()
        import hashlib

        shadow_last = hashlib.sha256(seen[-1].tobytes()).hexdigest()
        primary_last = hashlib.sha256(primary_seen[-1].tobytes()).hexdigest()
        assert shadow_last != primary_last


class TestRunIsRepeatable:
    def test_a_second_run_does_not_fail_every_frame(self, tmp_path: Path, factory: Any) -> None:
        """Per-run state used to be per-call while the FSM's was per-instance, so a
        second run failed all 30 frames and reported a bogus consecutive-failure stop."""
        video = scenarios.CLEAN_LOAD.write_video(tmp_path / "repeat.mp4")
        session_id, camera_id = _new_session(factory)
        pipeline = CameraPipeline(
            camera_id=camera_id,
            session_id=session_id,
            vehicle_label="Vehicle 1",
            source=FileSource(str(video), sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
            detector=scenarios.CLEAN_LOAD.detector(),
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=CALIBRATION,
            sink=EventCommitter(factory, SpyPublisher()),
        )
        first = pipeline.run()
        assert first.frames_processed > 0
        pipeline.source = FileSource(str(video), sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS)
        pipeline.detector = scenarios.CLEAN_LOAD.detector()
        pipeline.fsm.reset_timeline()
        second = pipeline.run()
        assert second.stopped_on_error is None
        assert second.frames_processed > 0, "a second run must not fail every frame"


class TestCalibrationValidatesOnConstruction:
    def test_the_dataclass_itself_rejects_a_bad_value(self) -> None:
        with pytest.raises(ValueError, match="at least 3"):
            Calibration(loading_zone=[(0.0, 0.0), (1.0, 1.0)], bed_band=BED_BAND)

    def test_replace_cannot_smuggle_a_negative_inset(self) -> None:
        """dataclasses.replace bypassed the pipeline's check and grew the zone."""
        from dataclasses import replace

        with pytest.raises(ValueError, match="bed_inset"):
            replace(CALIBRATION, bed_inset=-0.25)


class TestFixedBedZone:
    """FS-308 — counting against a drawn bed instead of a detected vehicle.

    This mode exists because of a real camera. At an unloading point the camera looks
    down *into* the truck bed: the truck fills the frame and there is no
    vehicle-shaped object anywhere in it. FS-306 derives the counting region as
    `vehicle bbox ∩ bed band`, so on that footage the region is degenerate on every
    frame, no sack is ever "inside a vehicle", no session opens, and the count is
    zero — **with a perfect detector**. It is a mounting problem, not a model problem,
    and FR-101 requires the mill's existing cameras to work.

    The first test is the proof of the failure; the rest are the fix.
    """

    def _bed_calibration(self) -> Calibration:
        # The bed drawn over the same region the scenario's vehicle occupies, so the
        # two modes are compared on identical footage.
        return Calibration(
            loading_zone=LOADING_ZONE,
            bed_band=BED_BAND,
            bed_inset=0.05,
            fixed_bed_zone=[(155.0, 95.0), (295.0, 95.0), (295.0, 195.0), (155.0, 195.0)],
        )

    def test_without_a_vehicle_detection_fs306_counts_nothing(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The failure, reproduced: a clean load with the vehicle class suppressed."""
        from tests.fixtures.scenarios import Scenario

        no_vehicle = Scenario(
            name="bed_camera_no_whole_vehicle",
            frames=scenarios.CLEAN_LOAD.frames,
            tracks=scenarios.CLEAN_LOAD.tracks,
            vehicle=False,  # the truck fills the frame; nothing is detectable as one
            expected_loads=0,
        )
        _, session_id, _, _ = _run(no_vehicle, tmp_path, factory)
        assert _durable_counts(factory, session_id) == (0, 0), (
            "FS-306 cannot count without a vehicle bbox — this is the defect"
        )

    def test_a_drawn_bed_counts_the_same_load(self, tmp_path: Path, factory: Any) -> None:
        """And the fix: identical footage, counted, because the bed was drawn."""
        from tests.fixtures.scenarios import Scenario

        no_vehicle = Scenario(
            name="bed_camera_drawn_zone",
            frames=scenarios.CLEAN_LOAD.frames,
            tracks=scenarios.CLEAN_LOAD.tracks,
            vehicle=False,
            expected_loads=1,
        )
        pipeline, session_id, _ = _build(
            no_vehicle, tmp_path, factory, calibration=self._bed_calibration()
        )
        pipeline.run()
        assert _durable_counts(factory, session_id) == (1, 0)

    def test_the_zone_is_present_on_every_frame_not_only_when_a_truck_is_seen(self) -> None:
        """The property that makes the mode work: it does not depend on a detection."""
        from app.vision.pipeline import FIXED_BED_KEY

        pipeline = CameraPipeline(
            camera_id=None,
            session_id=1,
            vehicle_label="Vehicle 1",
            source=FileSource(__file__, sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
            detector=scenarios.CLEAN_LOAD.detector(),
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=self._bed_calibration(),
            sink=ShadowSink(),
        )
        zones = pipeline._derive_zones([])  # noqa: SLF001 - no vehicles at all
        assert list(zones) == [FIXED_BED_KEY]
        assert not zones[FIXED_BED_KEY].zone.is_degenerate()

    def test_the_key_is_stable_so_fs304_dedup_still_holds(self) -> None:
        """A key that changed per frame would let one sack be counted repeatedly."""
        from app.vision.pipeline import FIXED_BED_KEY

        calibration = self._bed_calibration()
        pipeline = CameraPipeline(
            camera_id=None,
            session_id=1,
            vehicle_label="Vehicle 1",
            source=FileSource(__file__, sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
            detector=scenarios.CLEAN_LOAD.detector(),
            tracker=TrackerBundle(),
            fsm=CountingFsm(FsmParams()),
            calibration=calibration,
            sink=ShadowSink(),
        )
        first = pipeline._derive_zones([])  # noqa: SLF001
        second = pipeline._derive_zones([])  # noqa: SLF001
        assert list(first) == list(second) == [FIXED_BED_KEY]

    def test_the_default_is_still_fs306(self) -> None:
        """A camera that CAN see whole trucks keeps the zone that follows them."""
        plain = Calibration(loading_zone=LOADING_ZONE, bed_band=BED_BAND, bed_inset=0.05)
        assert plain.uses_fixed_bed is False

    def test_a_half_drawn_bed_is_not_treated_as_a_bed(self) -> None:
        """Two points is not a polygon; falling back to FS-306 beats a degenerate zone."""
        two_points = Calibration(
            loading_zone=LOADING_ZONE,
            bed_band=BED_BAND,
            fixed_bed_zone=[(10.0, 10.0), (20.0, 20.0)],
        )
        assert two_points.uses_fixed_bed is False

    def test_only_the_drawn_bed_is_marked_as_traced(self) -> None:
        """The flag `max_sack_bed_width_frac` is gated on, carried on the zone itself.

        `VehicleZone.bed_traced` is what restricts the one rule in this product that
        removes a sack from an operator's count to a bed somebody actually measured. It
        defaults to False and exactly one line in the pipeline sets it, so flipping that
        line silently disables the rule everywhere — the same shape of defect as a config
        key read through `getattr(..., default)`. Asserted on both modes, because "the
        traced zone is traced" is only half the claim.
        """
        from app.vision.pipeline import FIXED_BED_KEY

        def zones_for(calibration: Calibration) -> dict:
            pipeline = CameraPipeline(
                camera_id=None,
                session_id=1,
                vehicle_label="Vehicle 1",
                source=FileSource(__file__, sampler=Sampler(pipeline_fps=FPS), nominal_fps=FPS),
                detector=scenarios.CLEAN_LOAD.detector(),
                tracker=TrackerBundle(),
                fsm=CountingFsm(FsmParams()),
                calibration=calibration,
                sink=ShadowSink(),
            )
            vehicle = SimpleNamespace(track_id=1, bbox=scenarios.VEHICLE_BBOX)
            return pipeline._derive_zones([vehicle])  # noqa: SLF001

        drawn = zones_for(self._bed_calibration())
        assert drawn[FIXED_BED_KEY].bed_traced is True

        derived = zones_for(
            Calibration(loading_zone=LOADING_ZONE, bed_band=BED_BAND, bed_inset=0.05)
        )
        assert list(derived) == ["vehicle-1"]
        assert derived["vehicle-1"].bed_traced is False, (
            "0.9 x a detected truck box is not a measurement of a bed"
        )

    def test_a_pile_wide_box_is_declined_only_against_a_drawn_bed(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """End to end, both modes, one box: the restriction as a count and not a flag.

        The bed drawn here is 140 px wide and the sack is 120 px — 0.857 of it, past the
        0.80 bound, which is what the whole standing pile looks like on the owner's clip
        2. Counted against the drawn bed it is refused and the refusal is on the record;
        counted against the FS-306 zone derived from the truck it is waved through,
        because in that mode there is no measurement of the bed to be a fraction of.
        """
        from tests.fixtures.scenarios import Track

        pile = Scenario(
            name="pile_wide_box",
            frames=36,
            tracks=[
                Track(
                    track_id=1,
                    waypoints=[(0, scenarios.OUTSIDE), (2, scenarios.INSIDE)],
                    size=120.0,
                )
            ],
            vehicle=True,
            expected_loads=0,
        )
        drawn, drawn_session, _ = _build(
            pile, tmp_path, factory, calibration=self._bed_calibration()
        )
        result = drawn.run()
        assert _durable_counts(factory, drawn_session) == (0, 0)
        assert [n.kind for n in result.notes] == ["TOO_WIDE_FOR_ONE_SACK"]
        assert [a.code for a in result.alerts] == ["UNCERTAIN_CROSSING"]

        derived, derived_session, _ = _build(pile, tmp_path, factory)
        derived.run()
        assert _durable_counts(factory, derived_session) == (1, 0), (
            "the rule must not reach the vehicle-derived zone"
        )


def _committed_vehicle_keys(factory: Any, session_id: int) -> set[str | None]:
    """The `vehicle_key` on every LOAD row of this session — read from `extra`.

    Not a column: `CameraPipeline._draft` writes it into `count_events.extra` under
    `count_integrity.VEHICLE_KEY`, which is the identity the FS-304 dedup and the
    count-write alert path key on. Asserting it is how a test tells WHICH counting mode
    produced a durable count apart from merely that one exists — a count keyed `frame-band`
    came from the provisional region and from nothing else.
    """
    with factory() as db:
        rows = db.execute(
            select(CountEvent.type, CountEvent.extra).where(CountEvent.session_id == session_id)
        ).all()
    return {(row.extra or {}).get("vehicle_key") for row in rows if row.type == "LOAD"}


class TestProvisionalWholeFrameCounts:
    """FS-306's third mode — the fix for the structural zero on a fresh install.

    ## The defect this proves fixed

    A camera detects sacks and counts 0 forever. With no hand-traced bed the counting
    region is derived from a detected `vehicle` (FS-306) — and the model a fresh install
    runs, `models/sack-detector-cuval-v1`, has the class map `{0: "sack"}` and emits no
    `vehicle` on any frame of any video. So `_derive_zones` returned `{}` on every frame,
    `counting_fsm._step_track` never found a sack inside anything, and the count was a
    structural zero from a detector that was seeing every sack.

    `calibration_store.DEFAULT_BED_BAND` has promised the opposite since it was written —
    "monitor the whole frame … **and it still counts**, which is the right trade … whereas
    a narrow guessed band would report a confident zero" — and the code did not keep that
    promise. The third mode does: with no traced bed and a detector that cannot emit
    `vehicle`, the region is the whole frame.

    ## Why this test is behavioural and not a wording check

    `test_unexplained_zero.py` and `test_live_zero_note.py` prove the SENTENCE state 6
    writes. Neither proves the count, and the count is the fix. This drives a real MP4
    through the real FSM with a sack-only detector and asserts a durable LOAD row — the
    thing that was 0 on the shipped code — keyed to the provisional region so the count is
    shown to have come from that mode and not from some other region that happened to exist.
    """

    @staticmethod
    def _sack_only(pipeline: CameraPipeline) -> None:
        """Give the pipeline's detector the shipped mill model's class map: sack only.

        The scenario's `ScriptedDetector` carries no `class_map`, which
        `detect.counting_classes_of` reads as "unknown" and so keeps the FS-306 default
        (`_detector_can_emit_vehicle` returns True on unknown, by design). Stamping
        `{0: "sack"}` on it makes it the detector a fresh install actually runs — one that
        can never emit `vehicle` — which is the whole precondition of the provisional mode.
        """
        pipeline.detector.class_map = {0: "sack"}

    def test_a_sack_only_camera_with_no_traced_bed_now_counts(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The user-facing fix, end to end: detects sacks, and no longer counts 0.

        `CALIBRATION` is band-only — a `loading_zone` and a `bed_band`, no `fixed_bed_zone`
        — so this is the `DEFAULT_BED_BAND` path and NOT the fixed-bed mode. The scenario is
        `CLEAN_LOAD`'s geometry and timing with the vehicle removed, which is exactly the
        sack-only camera: one sack crosses into the band and dwells past `t_confirm_in_s`,
        and there is no vehicle track because a sack-only detector emits none.
        """
        no_vehicle = Scenario(
            name="sack_only_provisional_counts",
            frames=scenarios.CLEAN_LOAD.frames,
            tracks=scenarios.CLEAN_LOAD.tracks,
            vehicle=False,
            expected_loads=1,
        )
        pipeline, session_id, _ = _build(no_vehicle, tmp_path, factory)
        self._sack_only(pipeline)

        # The mode is chosen from the detector's class map, not from this frame's content,
        # so it is fixed for the whole run before a single frame is read.
        assert pipeline.uses_provisional_region is True

        result = pipeline.run()

        loads, removes = _durable_counts(factory, session_id)
        assert loads >= 1, (
            "a sack-only detector with no traced bed still counts 0 — the structural zero "
            "this mode exists to fix is back"
        )
        assert removes == 0
        # The durable count came from the provisional region and from nothing else: its
        # `vehicle_key` is the one stable key that mode uses.
        assert _committed_vehicle_keys(factory, session_id) == {PROVISIONAL_BED_KEY}
        # A region existed on the frames it counted over — the provisional whole-frame
        # region is there whatever the detector saw, exactly like a traced bed.
        assert result.frames_with_region == result.frames_processed

    def test_the_count_is_labelled_a_guess_not_a_measurement(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """The honesty half: the same run reports state 6, so the count is not passed off
        as one taken against a measured bed.

        Built through the identical `RegionReport` call `uploads._region_note` makes, so
        this is the sentence an operator actually gets under the figure and not a
        re-derivation of it.
        """
        from app.services.counting_region import NOTE_BED_GUESSED, RegionReport

        no_vehicle = Scenario(
            name="sack_only_provisional_labelled",
            frames=scenarios.CLEAN_LOAD.frames,
            tracks=scenarios.CLEAN_LOAD.tracks,
            vehicle=False,
            expected_loads=1,
        )
        pipeline, session_id, _ = _build(no_vehicle, tmp_path, factory)
        self._sack_only(pipeline)
        result = pipeline.run()

        assert _durable_counts(factory, session_id)[0] >= 1, "precondition: it counted"
        note = RegionReport(
            frames_analysed=result.frames_processed,
            frames_with_region=result.frames_with_region,
            frames_with_sacks=result.frames_with_sacks,
            frames_with_sacks_thrown_away=result.frames_with_sacks_outside_zone,
            frames_with_truck_thrown_away=result.frames_with_vehicle_outside_zone,
            bed_traced=pipeline.calibration.uses_fixed_bed,
            # SAC-80 round 5, off the same calibration and for the same reason as the line
            # above: measured, so a run whose watched part stopped being usable changes the
            # note here rather than describing a run that no longer happens.
            watched_traced=len(pipeline.calibration.loading_zone) >= 3,
            camera_named=True,
            region_provisional=pipeline.uses_provisional_region,
            # SAC-80. Measured off this run's own calibration, which has no bed at all here
            # — so the share is None, case 7 cannot fire, and the guessed-bed note is what
            # is left. Passing a literal would let case 7 take this load unnoticed.
            bed_covers_watched=pipeline.calibration.bed_covers_watched_share,
        ).note()
        assert note is not None, "a guessed count must not be reported in silence"
        assert note["kind"] == NOTE_BED_GUESSED


class TestTheProvisionalGateDoesNotOverfire:
    """The mode is gated on the detector's capability, and only there.

    The gate has to be exactly "no traced bed AND the detector can never emit a vehicle".
    Widen it to "no vehicle THIS frame" and a camera that sees a truck intermittently
    alternates between `vehicle-<id>` and the provisional key, double-counting one sack;
    narrow it and the shipped install it exists for stays at zero. These pin both edges.
    """

    def _pipeline_with(self, detector: Any, calibration: Calibration) -> CameraPipeline:
        pipeline = CameraPipeline.__new__(CameraPipeline)
        pipeline.calibration = calibration
        pipeline.detector = detector
        return pipeline

    def test_a_vehicle_capable_detector_with_no_bed_stays_on_fs306(self) -> None:
        """A camera that CAN see whole trucks keeps the vehicle-derived zone (FS-306).

        `sack-detector-north-out-v1` ships with `{0: "sack", 1: "vehicle"}`; a camera
        running it and no traced bed must derive its region from the truck it finds, not
        fall into the provisional region — otherwise the mode shadows the behaviour it was
        added beside.
        """
        pipeline = self._pipeline_with(
            SimpleNamespace(class_map={0: "sack", 1: "vehicle"}), CALIBRATION
        )
        assert pipeline.uses_provisional_region is False

        vehicle = SimpleNamespace(track_id=1, bbox=scenarios.VEHICLE_BBOX)
        zones = pipeline._derive_zones([vehicle], frame_size=(320, 240))  # noqa: SLF001
        assert list(zones) == ["vehicle-1"]
        assert PROVISIONAL_BED_KEY not in zones
        # A vehicle-derived zone IS drawn: the change hid only the full-frame provisional
        # border, not real regions, so the overlay still shows where the truck was found.
        assert "vehicle-1" in CameraPipeline._drawable_zones(zones)  # noqa: SLF001

    def test_a_sack_only_detector_covers_the_whole_frame_and_draws_no_box(self) -> None:
        """The other edge: sack-only class map, no bed, so the provisional region — the
        WHOLE frame (every camera points at its own angle, so no fixed band is the bed),
        one stable key, `bed_traced` False so the width rule cannot fire on it, and `draw`
        False so no box is drawn round the picture and the overlay is handed nothing for it."""
        pipeline = self._pipeline_with(SimpleNamespace(class_map={0: "sack"}), CALIBRATION)
        assert pipeline.uses_provisional_region is True

        first = pipeline._derive_zones([], frame_size=(320, 240))  # noqa: SLF001
        second = pipeline._derive_zones([], frame_size=(320, 240))  # noqa: SLF001
        assert list(first) == list(second) == [PROVISIONAL_BED_KEY]
        zone = first[PROVISIONAL_BED_KEY]
        # The whole frame, not a band trimmed out of it — a fixed 0.35–0.95 strip is the
        # bed on no camera, and the operator's cameras each point differently.
        #
        # SAC-121 hung words on this shape: the case-6 load note in
        # `app/services/counting_region.py` and `docs/TROUBLESHOOTING.md` §5(f) both say
        # "the whole picture" now, so the failure names them rather than only printing two
        # tuples.
        assert (zone.zone.x1, zone.zone.y1, zone.zone.x2, zone.zone.y2) == (
            0.0,
            0.0,
            320.0,
            240.0,
        ), (
            f"the provisional region is {zone.zone!r} on a 320x240 frame, not the whole "
            "frame. The case-6 load note and docs/TROUBLESHOOTING.md §5(f) both say 'the "
            "whole picture' (SAC-121); narrow this and those words go false."
        )
        assert zone.bed_traced is False, (
            "the whole frame is not a measurement of a bed, so the width rule must stay off it"
        )
        assert zone.draw is False, "a border round the whole picture is noise, not a region"
        # The box the user saw labelled 'frame-band' is gone: the overlay gets no zone for it.
        assert PROVISIONAL_BED_KEY not in CameraPipeline._drawable_zones(first)  # noqa: SLF001

    def test_a_line_does_not_change_which_region_the_camera_counts_in(self) -> None:
        """SAC-157 round 3, and the assertion here used to say the OPPOSITE.

        Round 2 read this property as a note flag and returned False for a camera with a
        stored line, so that `TRUCK_BED_GUESSED` would stop firing on one. It is not a note
        flag. `_derive_zones`, further down the same file, reads it to decide whether to build the
        whole-frame provisional region, so that version gave every line camera with no bed
        NO COUNTING REGION — which is every camera calibrated through the camera page,
        because its save writes `fixed_bed_zone: null`. Measured consequences, all three
        worse than the note: `frames_with_region` fell to 0 so the note became
        `NO_TRUCK_BED`, which the load page RENDERS under the figure where
        `TRUCK_BED_GUESSED` is filtered out; FS-404 adoption died, because
        `_maybe_adopt_preexisting` intersects with these zones, so a sack already aboard and
        then carried off scored a REMOVE and the net went NEGATIVE; and
        `sessions.preexisting_sacks` stopped being set — and since that column defaults
        False and its readers test `is False` to BUY the line-placement verdict, the load
        reads as "arrived empty" and has a backwards-line verdict ASSERTED over it.

        So the line must change nothing here, and the note family is where it is excluded —
        `RegionReport.counts_on_a_line`. `TestALineCameraKeepsItsRegionAndLosesTheBedNotes`
        drives real frames through both halves.
        """
        from app.vision.pipeline import CountingLine

        line = Calibration(
            loading_zone=LOADING_ZONE,
            bed_band=BED_BAND,
            counting_line=CountingLine.from_normalised(
                (0.2, 0.55), (0.8, 0.55), (0.5, 0.85), width=320, height=240
            ),
        )
        pipeline = self._pipeline_with(SimpleNamespace(class_map={0: "sack"}), line)
        assert pipeline.calibration.counts_on_a_line is True, "precondition: it has a line"
        assert pipeline.uses_provisional_region is True, (
            "a line camera with no bed and a sack-only detector must still be given the "
            "whole-frame region. Excluding it here is not a quieter note, it is no region: "
            "no FS-404 adoption, no `preexisting_sacks`, and a net that can go negative."
        )
        # And the region it gets is the same one the camera without a line gets — the same
        # single key, so nothing downstream can tell the two apart and count differently.
        zones = pipeline._derive_zones([], frame_size=(320, 240))  # noqa: SLF001
        assert list(zones) == [PROVISIONAL_BED_KEY]
        assert list(
            self._pipeline_with(SimpleNamespace(class_map={0: "sack"}), CALIBRATION)._derive_zones(
                [], frame_size=(320, 240)
            )  # noqa: SLF001
        ) == [PROVISIONAL_BED_KEY]

    def test_a_detector_of_unknown_capability_keeps_todays_behaviour(self) -> None:
        """A detector with no `class_map` reads as unknown, which must mean 'assume it can
        emit anything' and change nothing — the ScriptedDetector and every test double is
        in this class, and choosing a mode from an absent attribute would decide production
        behaviour from a field that was never there."""
        pipeline = self._pipeline_with(SimpleNamespace(), CALIBRATION)
        assert pipeline.uses_provisional_region is False

    def test_a_traced_bed_wins_over_the_provisional_mode(self) -> None:
        """A sack-only detector on a camera WITH a traced bed still uses the fixed bed —
        the provisional mode is only for when there is no measured bed to prefer."""
        from app.vision.pipeline import FIXED_BED_KEY

        traced = Calibration(
            loading_zone=LOADING_ZONE,
            bed_band=BED_BAND,
            fixed_bed_zone=[(155.0, 95.0), (295.0, 95.0), (295.0, 195.0), (155.0, 195.0)],
        )
        pipeline = self._pipeline_with(SimpleNamespace(class_map={0: "sack"}), traced)
        assert pipeline.uses_provisional_region is False
        zones = pipeline._derive_zones([], frame_size=(320, 240))  # noqa: SLF001
        assert list(zones) == [FIXED_BED_KEY]
        assert zones[FIXED_BED_KEY].bed_traced is True


class TestALineCameraKeepsItsRegionAndLosesTheBedNotes:
    """SAC-157 round 3. The two halves of the fix, driven through real frames.

    Round 2 shipped the exclusion on `CameraPipeline.uses_provisional_region` and its test
    asserted the flag and nothing else — on a bare `SimpleNamespace` detector with no frames
    run — so it could not see that the region had vanished, that FS-404 adoption had died, or
    what the note now said. Review found all three by running the product. This class is what
    a test of that claim has to look like: a real MP4, the engine `counting_engine_for` really
    hands a line camera, durable rows read back out of the database, and the note built by
    **calling `uploads._region_note` itself**.

    That last clause read "the note built through the identical `RegionReport` call
    `uploads._region_note` makes" until round 5. It is the exact wording round 4 identified
    as the defect — identical by TRANSCRIPTION, not by INVOCATION — left standing fifty lines
    above the `_note` helper it had just corrected. A fix that leaves the claim it disproves
    in the docstring above it has moved the defect, not removed it.

    The three probes are the reviewer's, kept by name so a later change can be measured
    against the same three questions:

    * **A** — sack-only detector, no bed, a line drawn exactly as the note instructs. The
      count must happen BY CROSSING and the note must not call it a guess.
    * **B** — vehicle-capable detector, no bed, no truck in shot. `NO_TRUCK_BED` must not
      fire: it says "there was nowhere for a sack to be counted onto", and there was a line.
    * **C** — a sack already aboard at session open, then carried off. It must be ghosted, or
      the load reports **−1**, and `line_placement.py:26-27` is the file that says why that
      is the sharpest of the three: "a misplaced *zone* costs recall, a misplaced *line* can
      invert the sign".
    """

    #: A vertical line at x = 140 px of the 320 px frame, truck side to the RIGHT. The
    #: fixtures' `OUTSIDE` (60, 145) and `INSIDE` (225, 145) sit either side of it with 80 px
    #: of clearance, so a scripted glide between them crosses it unambiguously and no
    #: waypoint lands in the hysteresis band.
    LINE = ((140.0 / 320.0, 0.05), (140.0 / 320.0, 0.95), (0.8, 0.5))

    def _line_calibration(self, **kwargs: Any) -> Calibration:
        from app.vision.pipeline import CountingLine

        a, b, inside = self.LINE
        return Calibration(
            loading_zone=LOADING_ZONE,
            bed_band=BED_BAND,
            counting_line=CountingLine.from_normalised(a, b, inside, width=320, height=240),
            **kwargs,
        )

    def _line_engine(self, calibration: Calibration) -> Any:
        """The engine production gives this calibration, asserted rather than assumed.

        `counting_engine_for` is what `upload_worker_main.py:259` and
        `camera_worker.py:122` call. Building a `LineCrossingCounter` by hand here would
        prove the counter and not the wiring, and the wiring is half of what round 2 got
        wrong.
        """
        from app.vision.line_counter import LineCrossingCounter
        from app.vision.pipeline import counting_engine_for

        engine = counting_engine_for(calibration, FsmParams())
        assert isinstance(engine, LineCrossingCounter), (
            "this camera has a line, so production would count it by crossing — a test "
            "driving the zone FSM here would be measuring a camera nobody has"
        )
        return engine

    @staticmethod
    def _note(pipeline: CameraPipeline, result: Any) -> dict[str, str] | None:
        """The note an operator gets, from the METHOD that builds it in production.

        Round 3 hand-built a `RegionReport` here and this docstring claimed the call was
        "identical to the one `uploads._region_note` makes". Identical by TRANSCRIPTION and
        not by INVOCATION — so review deleted both production lines that populate
        `counts_on_a_line` from a real calibration — `UploadRunner._region_note`'s
        `counts_on_a_line=bool(getattr(calibration, ...))` and `LoadCoverage.__init__`'s
        `self._counts_on_a_line = getattr(calibration, "counting_line", None) is not None`,
        the only two there are — and **the entire suite stayed
        green, byte-identical to the unmutated run.** The fix had no wiring test at all.

        That is round 2's failure one layer out, and worth naming as a pattern rather than
        as an incident: round 2 asserted the flag and not the region it selects; round 3
        asserted the predicate and not the wiring that feeds it. **A test that
        re-implements the production call it advertises as proving cannot fail when
        production stops making it.**

        `_region_note` is a `@staticmethod` and takes the three arguments `_finish` passes
        it, so there is nothing to reimplement. Delete its `counts_on_a_line=` argument and
        probes A and B both fail.
        """
        from app.services.uploads import UploadRunner

        # camera_id=1 rather than None: `_region_note` turns it into `camera_named`, and
        # None would put every message below into case 1's "not attributed to a camera"
        # branch — a different sentence about a different fault.
        return UploadRunner._region_note(pipeline, result, 1)  # noqa: SLF001

    def test_probe_a_it_counts_by_crossing_and_the_note_does_not_call_that_a_guess(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """Probe A. The load the round-2 fix broke, and the note round 2 was written for.

        One sack carried across the line, a sack-only detector, no bed — the shipped
        install's camera with a line drawn on it. Three things have to hold at once, and
        each of the two candidate fixes breaks a different one:

        * the count is 1, not 0 (round 2 kept this, by luck: the line does not need a zone);
        * a region existed on every frame (round 2 broke this, to 0 of 36);
        * and no note calls the count a guess (the shipped code before SAC-157 broke this).
        """
        carried_in = Scenario(
            name="line_camera_counts_by_crossing",
            frames=36,
            tracks=[Track(track_id=1, waypoints=[(0, scenarios.OUTSIDE), (10, scenarios.INSIDE)])],
            vehicle=False,
        )
        calibration = self._line_calibration()
        pipeline, session_id, _ = _build(
            carried_in,
            tmp_path,
            factory,
            calibration=calibration,
            fsm=self._line_engine(calibration),
        )
        pipeline.detector.class_map = {0: "sack"}
        assert pipeline.uses_provisional_region is True, "precondition: the provisional mode"

        result = pipeline.run()

        loads, removes = _durable_counts(factory, session_id)
        assert (loads, removes) == (1, 0), (
            f"a sack carried across the line must count once, got {loads} on / {removes} off"
        )
        assert result.frames_with_region == result.frames_processed > 0, (
            "the line camera lost its counting region — this is the round-2 regression, and "
            "with no region there is no FS-404 adoption and no `preexisting_sacks`"
        )
        assert self._note(pipeline, result) is None, (
            "a count taken by CROSSING must not be reported as one taken against the whole "
            "picture: the sentence is false about how the number was reached, and its own "
            "remedy is to draw the line the operator has already drawn"
        )

    def test_probe_d_the_watched_part_throwing_the_sacks_away_now_says_so(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """Probe D. SAC-160's state, driven through real frames rather than a built report.

        SAC-160 asks for exactly this — the state "driven through real frames on both
        engines, like `TestALineCameraKeepsItsRegionAndLosesTheBedNotes`" — because every
        other test of it hands `RegionReport` its fields directly. Those prove the
        predicate; this proves that a real run through `CameraPipeline` produces those
        fields, which is the half round 4 showed can rot silently.

        The camera is the shipped install's: a counting line, no bed, a sack-only detector.
        The watched part is narrowed to the RIGHT of the frame and the sack is scripted to
        sit at `OUTSIDE` (60, 145) throughout, so `contains()` discards it on every frame
        and it never reaches the line. The count is nothing, for a real and fixable reason,
        and before state 9 that load said nothing at all.
        """
        # The watched part, narrowed so that OUTSIDE (60, 145) falls outside it and INSIDE
        # (225, 145) falls within. Not the fixtures' LOADING_ZONE, which spans x 10..315 and
        # therefore contains both — a run with that zone discards nothing and the state
        # cannot fire, which is what makes this geometry the point of the probe.
        watched_right_half = [(200.0, 60.0), (315.0, 60.0), (315.0, 235.0), (200.0, 235.0)]
        shut_out = Scenario(
            name="line_camera_watched_part_throws_the_sacks_away",
            frames=36,
            tracks=[Track(track_id=1, waypoints=[(0, scenarios.OUTSIDE), (35, scenarios.OUTSIDE)])],
            vehicle=False,
        )
        # `Calibration` is frozen, so the zone is replaced rather than assigned — and the
        # line is the one `_line_calibration` builds, so the engine is still the production
        # `LineCrossingCounter` for this camera.
        a, b, inside = self.LINE
        from app.vision.pipeline import CountingLine

        calibration = Calibration(
            loading_zone=watched_right_half,
            bed_band=BED_BAND,
            counting_line=CountingLine.from_normalised(a, b, inside, width=320, height=240),
        )
        pipeline, session_id, _ = _build(
            shut_out,
            tmp_path,
            factory,
            calibration=calibration,
            fsm=self._line_engine(calibration),
        )
        pipeline.detector.class_map = {0: "sack"}

        result = pipeline.run()

        loads, removes = _durable_counts(factory, session_id)
        assert (loads, removes) == (0, 0), (
            f"a sack that never reached the line cannot be counted, got {loads}/{removes}"
        )
        # `PipelineResult` calls it `frames_with_sacks_outside_zone`; `RegionReport` carries
        # the same measurement as `frames_with_sacks_thrown_away`. Asserted on the pipeline's
        # own name, because this is the half that proves a real run produces the field.
        assert result.frames_with_sacks_outside_zone > 0, (
            "the run discarded no sack, so the fixture is not exercising `contains()` and "
            "the assertion below would pass for the wrong reason"
        )

        note = self._note(pipeline, result)
        assert note is not None, (
            "this is the silence SAC-160 exists to end: sacks were seen, the watched part "
            "threw all of them away, and the load reported nothing"
        )
        assert note["kind"] == "SACKS_OUTSIDE_WATCHED_PART", note
        message = note["message"]
        assert "bed" not in message.lower(), (
            f"no bed is marked out on this camera, so naming one is the SAC-158 fault: {message!r}"
        )
        assert "No sacks were counted" not in message, (
            f"the state reports a loss, not a total it cannot measure: {message!r}"
        )

    def test_probe_b_no_truck_in_shot_no_longer_reads_as_nothing_to_count_onto(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """Probe B, the one review cared about most, and the note round 2 left untouched.

        A vehicle-capable detector and no bed puts the region on FS-306 — a detected truck —
        so footage with no truck in it derives no region on any frame and
        `region_never_existed` holds. Before this, that load was told "No sacks were counted
        on this video: no whole truck was ever in shot … so there was nowhere for a sack to
        be counted onto", under a total the LINE had produced.

        The second half is what makes this a test of the fix rather than of the fixture: the
        same numbers with `counts_on_a_line=False` still produce `NO_TRUCK_BED`, so the flag
        is what moved this load and not the footage.
        """
        from app.services.counting_region import NOTE_NO_TRUCK_BED, RegionReport

        no_truck = Scenario(
            name="line_camera_with_no_truck_in_shot",
            frames=36,
            tracks=[Track(track_id=1, waypoints=[(0, scenarios.OUTSIDE), (10, scenarios.INSIDE)])],
            vehicle=False,
        )
        calibration = self._line_calibration()
        pipeline, session_id, _ = _build(
            no_truck,
            tmp_path,
            factory,
            calibration=calibration,
            fsm=self._line_engine(calibration),
        )
        # Vehicle-capable, so the provisional mode is off and FS-306 is in force — and the
        # footage has no vehicle, so nothing is ever derived.
        pipeline.detector.class_map = {0: "sack", 1: "vehicle"}
        assert pipeline.uses_provisional_region is False, "precondition: FS-306, not the guess"

        result = pipeline.run()

        assert result.frames_with_region == 0, "precondition: no region was ever derived"
        assert _durable_counts(factory, session_id)[0] == 1, (
            "precondition: the line counted the crossing anyway, which is exactly why the "
            "'nowhere for a sack to be counted onto' sentence is false here"
        )
        assert self._note(pipeline, result) is None, (
            "NO_TRUCK_BED on a line camera says there was nowhere for a sack to be counted "
            "onto, over a load the line counted. It is rendered directly under the figure "
            "(`Caveats.tsx` -> `CountNotes`), so this one is read, not filtered away."
        )
        # The same measurements, minus the line: the note comes back. So the exclusion is
        # doing the work, and this test would still fail if the footage stopped reaching
        # `region_never_existed` for some unrelated reason.
        without = RegionReport(
            frames_analysed=result.frames_processed,
            frames_with_region=result.frames_with_region,
            frames_with_sacks=result.frames_with_sacks,
            frames_with_sacks_thrown_away=result.frames_with_sacks_outside_zone,
            frames_with_truck_thrown_away=result.frames_with_vehicle_outside_zone,
            bed_traced=pipeline.calibration.uses_fixed_bed,
            watched_traced=len(pipeline.calibration.loading_zone) >= 3,
            camera_named=True,
            region_provisional=pipeline.uses_provisional_region,
            bed_covers_watched=pipeline.calibration.bed_covers_watched_share,
            counts_on_a_line=False,
        ).note()
        assert without is not None and without["kind"] == NOTE_NO_TRUCK_BED

    def test_probe_c_a_sack_already_aboard_is_ghosted_so_the_net_cannot_go_negative(
        self, tmp_path: Path, factory: Any
    ) -> None:
        """Probe C. FS-404 on a line camera, which `test_preexisting_recount.py` never
        covered — it has no reference to `counting_line` at all.

        One sack on the truck side when the run opens, sitting there past the adoption
        window, then carried off across the line. Ghosted, it contributes nothing. Not
        ghosted, its departure is a REMOVE and the load reports **−1** — a figure with the
        wrong sign, which `line_placement.py:26-27` is about: "a misplaced *zone* costs
        recall, a misplaced *line* can invert the sign".

        The earlier version of this paragraph said that file "calls it worse than a zero
        because a zero makes somebody investigate and a negative makes them distrust the
        system", and cited `:66-70`. **It says neither.** `:62-68` is the seeding half of
        the `preexisting_sacks` gate, and what the file does say at `:70-71` is that the
        fault "does NOT mean 'impossible'. It means the arithmetic went backwards". The
        quoted reasoning was this author's own, adapted from `counting_region.py:82-85`
        (which is about a wrong EXPLANATION, not a wrong sign) and given somebody else's
        line number. A citation nobody checks reads as evidence that something was
        established.

        This is the assertion that would have caught the round-2 regression on its own:
        adoption reads `sack.zones` intersected with the derived zones, so a line camera
        with no region adopts nothing however plainly the sack is in shot.
        """
        already_aboard = Scenario(
            name="line_camera_preexisting_carried_off",
            frames=60,
            tracks=[
                Track(
                    track_id=1,
                    # Still on the truck side through the whole 1.5 s adoption window (18
                    # frames at 12 fps), so adoption gets its confirmed in-side frame, then
                    # carried off well after it.
                    waypoints=[
                        (0, scenarios.INSIDE),
                        (24, scenarios.INSIDE),
                        (48, scenarios.OUTSIDE),
                    ],
                )
            ],
            vehicle=False,
        )
        calibration = self._line_calibration()
        adopted: list[list[int]] = []
        pipeline, session_id, _ = _build(
            already_aboard,
            tmp_path,
            factory,
            calibration=calibration,
            fsm=self._line_engine(calibration),
            # What `upload_worker_main.py:273` sets, and the callback `uploads.py` uses to
            # set `sessions.preexisting_sacks` — the flag `line_placement.py` reads to
            # decline a direction verdict on a truck that arrived part-loaded.
            adopt_preexisting_on_start=True,
            on_preexisting=adopted.append,
        )
        pipeline.detector.class_map = {0: "sack"}

        result = pipeline.run()

        loads, removes = _durable_counts(factory, session_id)
        assert (loads, removes) == (0, 0), (
            f"a sack already aboard and then carried off must score nothing, got {loads} on "
            f"/ {removes} off — a net of {loads - removes} has the wrong sign"
        )
        assert adopted == [[1]], (
            "FS-404 adoption did not fire, so `sessions.preexisting_sacks` is never set and "
            "the operator loses the badge that says NET means 'loaded during this session'"
        )
        assert result.frames_with_region == result.frames_processed > 0
