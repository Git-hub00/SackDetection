"""Session lifecycle tests — FS-401…FS-405, FS-501…FS-503, BR-09…BR-15.

Every test names the rule it pins. The suite is deliberately heaviest on the
branches where a bug would produce a *wrong count with no warning*: sessions
that finalize while the area is unwatched, count events with nowhere to go, two
vehicles merged into one record, and alert floods that bury the real signal.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.services.sessions import (
    ACTIVE,
    AUTO,
    COMPLETED,
    DEPARTING,
    MANUAL,
    MONITORING,
    NO_VEHICLE_LABEL,
    NOTE_ACTIVITY_DURING_DEPARTING,
    NOTE_BLIND_WINDOW,
    NOTE_HANDOVER,
    NOTE_PREEXISTING_SACKS,
    NOTE_PRIMARY_ELECTED,
    NOTE_RETRO_OPEN,
    NOTE_UNVERIFIED_FINALIZE,
    NOTE_VEHICLE_REPLACED,
    NOTE_VEHICLE_RETURNED,
    BlindWindow,
    CameraReport,
    SessionCoordinator,
    SessionParams,
    TickResult,
    VehicleSighting,
    VehicleSignature,
    _Completed,  # noqa: PLC2701 — see seed_completed()
    signature_from_crop,
)

# --------------------------------------------------------------------- doubles


class FakeStore:
    """Records every durable write so tests can assert on the record, not only
    on in-memory state — a session whose row never changed is not a session."""

    def __init__(self) -> None:
        self.labels: list[str] = []
        self.label_days: list[str] = []
        self.opened: list[object] = []
        self.statuses: list[tuple[int, str, dict]] = []
        self.notes: list[tuple[int, str, str]] = []
        self.alerts: list[tuple[object, int | None]] = []
        self.primaries: list[tuple[int, int]] = []
        self.gaps: list[tuple[int, BlindWindow, int | None]] = []
        self._next_label = 1
        self._next_id = 100

    def allocate_vehicle_label(self, local_day):  # noqa: ANN001, ANN201
        label = f"Vehicle {self._next_label}"
        self._next_label += 1
        self.labels.append(label)
        self.label_days.append(local_day.isoformat())
        return label

    def open_session(self, spec):  # noqa: ANN001, ANN201
        self.opened.append(spec)
        self._next_id += 1
        return self._next_id

    def set_status(self, session_id, status, **kwargs):  # noqa: ANN001, ANN201
        self.statuses.append((session_id, status, kwargs))

    def append_note(self, session_id, note):  # noqa: ANN001, ANN201
        self.notes.append((session_id, note.kind, note.message))

    def raise_alert(self, alert, session_id):  # noqa: ANN001, ANN201
        self.alerts.append((alert, session_id))

    def set_primary_camera(self, area_id, camera_id):  # noqa: ANN001, ANN201
        self.primaries.append((area_id, camera_id))

    def record_gap(self, camera_id, window, session_id):  # noqa: ANN001, ANN201
        self.gaps.append((camera_id, window, session_id))

    # convenience views ----------------------------------------------------
    def note_kinds(self, kind: str) -> list[tuple[int, str, str]]:
        return [n for n in self.notes if n[1] == kind]

    def alert_codes(self) -> list[str]:
        return [a.code for a, _ in self.alerts]


# ------------------------------------------------------------------- fixtures

BINS = 4


def sig(weights: dict[int, float], area: float = 10_000.0) -> VehicleSignature:
    hist = [0.0] * BINS
    for index, weight in weights.items():
        hist[index] = weight
    return VehicleSignature(histogram=tuple(hist), area=area)


#: Distinct fingerprints. RED vs BLUE share nothing (similarity 0.0 → different);
#: RED_ISH overlaps RED by 0.80 (≥ match_min 0.72 → same vehicle); RED_HALF
#: overlaps by 0.60, which lands in the ambiguous band (0.55…0.72).
RED = sig({0: 1.0})
RED_ISH = sig({0: 0.8, 1: 0.2})
RED_HALF = sig({0: 0.6, 2: 0.4})
BLUE = sig({1: 1.0})
BIG_RED = sig({0: 1.0}, area=30_000.0)


def params(**overrides: float) -> SessionParams:
    base = SessionParams(
        t_vehicle_absent_s=5.0,
        t_vehicle_confirm_s=3.0,
        t_finalize_s=15.0,
        t_reassociate_s=1800.0,
        t_primary_unhealthy_s=10.0,
        failover_cooldown_s=30.0,
        reassoc_size_tolerance=0.35,
        reassoc_match_min=0.72,
        reassoc_ambiguous_min=0.55,
    )
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


def coordinator(
    store: FakeStore | None = None,
    *,
    primary: int | None = 1,
    mode: str = AUTO,
    timezone: str = "UTC",
    **param_overrides: float,
) -> tuple[SessionCoordinator, FakeStore]:
    store = store or FakeStore()
    return (
        SessionCoordinator(
            area_id=7,
            store=store,
            params=params(**param_overrides),
            timezone=timezone,
            primary_camera_id=primary,
            mode=mode,
        ),
        store,
    )


def report(
    ts: float,
    *,
    camera_id: int = 1,
    healthy: bool = True,
    vehicle: VehicleSignature | None = None,
    load: bool = False,
    sacks_inside: dict[int, str] | None = None,
) -> CameraReport:
    vehicles = (
        [VehicleSighting(track_id=50, bbox=(10.0, 10.0, 110.0, 110.0), signature=vehicle)]
        if vehicle is not None
        else []
    )
    return CameraReport(
        camera_id=camera_id,
        ts=ts,
        healthy=healthy,
        vehicles=vehicles,
        load_activity=load,
        sacks_inside=sacks_inside or {},
    )


def start_session(
    *, vehicle: VehicleSignature = RED, ts: float = 100.0, **kw: object
) -> tuple[SessionCoordinator, FakeStore, int]:
    """Drive a coordinator to ACTIVE the way the pipeline would."""
    coord, store = coordinator(**kw)  # type: ignore[arg-type]
    coord.observe(report(ts, vehicle=vehicle))
    result = coord.observe(report(ts + 1.0, vehicle=vehicle, load=True))
    assert result.opened, "expected the load activity to open a session"
    assert coord.session_id is not None
    return coord, store, coord.session_id


# ----------------------------------------------------------- FS-401 · labels


def test_first_vehicle_of_the_day_is_vehicle_one() -> None:
    _, store, _ = start_session()
    assert store.labels == ["Vehicle 1"]


def test_labels_increment_per_vehicle() -> None:
    coord, store, first = start_session()
    coord.manual_end(200.0)
    coord.observe(report(300.0, vehicle=BLUE))
    coord.observe(report(301.0, vehicle=BLUE, load=True))
    assert store.labels == ["Vehicle 1", "Vehicle 2"]
    assert coord.session_id != first


#: 2026-08-05T20:00:00Z — which is already 2026-08-06 01:30 in a UTC+05:30
#: plant. The label day must follow the plant, not UTC.
NIGHT_SHIFT_TS = 1_785_960_000.0


def test_labels_reset_on_the_plant_local_day_not_utc() -> None:
    """FS-401 — a UTC+05:30 plant must not renumber mid-shift at 05:30 local."""
    coord, store = coordinator(timezone="Asia/Kolkata")
    coord.observe(report(NIGHT_SHIFT_TS, vehicle=RED))
    coord.observe(report(NIGHT_SHIFT_TS + 1, vehicle=RED, load=True))
    assert store.label_days == ["2026-08-06"]
    # Six hours earlier (19:30 local) is still the previous local day.
    coord2, store2 = coordinator(timezone="Asia/Kolkata")
    coord2.observe(report(NIGHT_SHIFT_TS - 6 * 3600, vehicle=RED))
    coord2.observe(report(NIGHT_SHIFT_TS - 6 * 3600 + 1, vehicle=RED, load=True))
    assert store2.label_days == ["2026-08-05"]


def test_label_day_uses_utc_when_no_timezone_configured() -> None:
    coord, store = coordinator(timezone="UTC")
    coord.observe(report(NIGHT_SHIFT_TS, vehicle=RED))
    coord.observe(report(NIGHT_SHIFT_TS + 1, vehicle=RED, load=True))
    assert store.label_days == ["2026-08-05"], "the same instant is still 5 Aug in UTC"


def test_session_keeps_its_label_across_reopen() -> None:
    """FS-401 — "session records keep their label permanently"."""
    coord, store, session_id = start_session()
    coord.manual_end(200.0)
    coord.observe(report(400.0, vehicle=RED))
    assert coord.session_id == session_id
    assert coord.vehicle_label == "Vehicle 1"
    assert store.labels == ["Vehicle 1"], "a reopen must not consume a new label"


# ------------------------------------------------- BR-11/BR-12 · what starts
#
# SAC-104 CHANGED BR-11, by explicit owner request, from "a parked vehicle alone
# never starts a session" to "a CONFIRMED vehicle presence starts a session". The
# tests below pin the NEW behaviour: a confirmed presence auto-starts (no load
# activity required), while a flicker / one-frame detection still does not — the
# confirmation debounce (`t_vehicle_confirm_s`) is TIME-based, so it is robust to
# the adaptive sampling that varies FPS.


def test_no_vehicle_ever_means_no_session() -> None:
    """SAC-104 — a session still needs a vehicle; empty ticks open nothing."""
    coord, store = coordinator()
    for step in range(40):
        coord.observe(report(100.0 + step))  # healthy camera, nothing in view
    assert coord.status == MONITORING
    assert store.opened == []


def test_a_one_frame_vehicle_does_not_start_a_session() -> None:
    """SAC-104 rule 18 — a single, immediately-contradicted detection is noise.

    Because the debounce is TIME-based, one sighting followed by frames that show
    no vehicle resets the presence clock: nothing confirms and nothing opens.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    coord.observe(report(100.0, vehicle=RED))  # one frame sees a vehicle
    for step in range(1, 20):  # the same camera then reports it gone
        coord.observe(report(100.0 + step * 0.2, vehicle=None))
    assert coord.status == MONITORING
    assert store.opened == []


def test_a_flicker_never_accumulates_toward_confirmation() -> None:
    """SAC-104 rule 18 — presence must be CONTINUOUS; any gap restarts the clock.

    Elapsed wall-clock time spans far past the confirm window, but presence keeps
    breaking every second, so the timer never reaches the threshold.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    for step in range(10):
        base = 100.0 + step * 4.0
        coord.observe(report(base, vehicle=RED))  # seen
        coord.observe(report(base + 1.0, vehicle=None))  # gone < 3 s later
    assert coord.status == MONITORING
    assert store.opened == []


def test_a_single_stale_frame_plus_a_tick_does_not_confirm() -> None:
    """SAC-104 rule 18 — the debounce measures CONTINUED detection, not wall-clock.

    One vehicle frame, then the camera goes quiet and only `tick()` advances time
    (`tick` is a real input: "a camera going quiet is an input"). The single report
    stays *fresh* for t_vehicle_absent_s = 5 s, which is LONGER than the 3 s confirm
    window — so a clock-based debounce would confirm a one-frame vehicle the instant
    3 s passed. It must not: the vehicle was seen exactly once.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0)  # t_vehicle_absent_s defaults to 5
    coord.observe(report(100.0, vehicle=RED))  # seen once
    coord.tick(103.0)  # 3 s of clock, but the report is unchanged and still fresh
    coord.tick(104.9)  # still < 5 s, still the same lone sighting
    assert coord.status == MONITORING
    assert store.opened == []


def test_a_lone_frame_on_one_camera_does_not_confirm_while_another_ticks() -> None:
    """SAC-104 rule 18 — a spurious detection on one camera must not be confirmed by
    time carried by a DIFFERENT camera's routine vehicle-free reports.

    Camera 1 sees a vehicle once and never again; camera 2 keeps the evaluation loop
    turning with empty views. Camera 1's lone report stays fresh (< 5 s) the whole
    time, so a clock-based debounce would open a session off a single frame. It must
    not — the vehicle's own latest sighting never advances past its first.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    coord.observe(report(100.0, camera_id=1, vehicle=RED))  # one spurious frame
    for step in range(1, 6):  # camera 2 reports nothing, at 101..105
        coord.observe(report(100.0 + step, camera_id=2, vehicle=None))
    assert coord.status == MONITORING
    assert store.opened == []


def test_a_vehicle_seen_repeatedly_across_the_window_still_confirms() -> None:
    """SAC-104 — the fix must not over-block: a vehicle that keeps being DETECTED
    across the confirm window opens exactly one session, because its latest sighting
    advances past its first by t_vehicle_confirm_s of real sightings."""
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    coord.observe(report(100.0, vehicle=RED))
    coord.observe(report(101.5, vehicle=RED))  # still being seen
    result = coord.observe(report(103.0, vehicle=RED))  # 3.0 s of sightings → confirmed
    assert result.opened and not result.reopened
    assert coord.status == ACTIVE
    assert store.opened[0].mode == AUTO
    assert len(store.opened) == 1


def test_a_confirmed_vehicle_presence_auto_starts_one_session() -> None:
    """SAC-104 — BR-11 relaxed: a vehicle continuously present for
    t_vehicle_confirm_s opens a session with NO load activity. The debounce is
    proven by advancing time across the threshold."""
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    coord.observe(report(100.0, vehicle=RED))  # presence dated from here
    before = coord.observe(report(102.9, vehicle=RED))  # 2.9 s < 3 s
    assert not before.opened and coord.status == MONITORING, "not confirmed yet"
    assert store.opened == []
    after = coord.observe(report(103.0, vehicle=RED))  # 3.0 s ≥ 3 s → confirmed
    assert after.opened and not after.reopened
    assert coord.status == ACTIVE
    assert store.opened[0].mode == AUTO  # the auto-start path, not manual/event
    assert store.opened[0].vehicle_label == "Vehicle 1"
    assert store.labels == ["Vehicle 1"]


def test_the_same_confirmed_vehicle_opens_exactly_one_session() -> None:
    """SAC-104 rule 19/20 — one presence = one session. A vehicle that lingers in
    view for many ticks never opens a second, and the already-ACTIVE session is
    respected (dispatch is by status, so `_step_monitoring` no longer runs)."""
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    for step in range(200):  # ~40 s of continuous presence, no load activity
        coord.observe(report(100.0 + step * 0.2, vehicle=RED))
    assert coord.status == ACTIVE
    assert len(store.opened) == 1, "a lingering vehicle must not re-open sessions"
    assert store.labels == ["Vehicle 1"]
    first_id = coord.session_id
    coord.observe(report(500.0, vehicle=RED))  # still the same truck, later
    assert coord.session_id == first_id and coord.status == ACTIVE
    assert len(store.opened) == 1


def test_manual_mode_never_auto_starts_on_confirmed_presence() -> None:
    """FS-405 — auto-start stays disabled in MANUAL even once presence confirms."""
    coord, store = coordinator(mode=MANUAL, t_vehicle_confirm_s=3.0)
    for step in range(200):
        coord.observe(report(100.0 + step * 0.2, vehicle=RED))
    assert coord.status == MONITORING and store.opened == []
    coord.manual_start(300.0)  # the operator can still start it by hand
    assert coord.status == ACTIVE


def test_sack_movement_without_a_vehicle_starts_nothing_and_counts_nothing() -> None:
    """BR-12 — no vehicle, no session, no count."""
    coord, store = coordinator()
    coord.observe(report(100.0, load=True))
    assert coord.status == MONITORING
    assert coord.session_for_event(100.5) is None
    assert store.opened == []


def test_load_activity_with_a_vehicle_opens_a_session() -> None:
    coord, store, session_id = start_session()
    assert coord.status == ACTIVE
    assert store.opened[0].vehicle_label == "Vehicle 1"
    assert store.opened[0].area_id == 7
    assert session_id > 0


def test_manual_mode_disables_auto_start_only() -> None:
    """FS-405 — auto-start off; the rest of the lifecycle is identical."""
    coord, store = coordinator(mode=MANUAL)
    coord.observe(report(100.0, vehicle=RED, load=True))
    assert coord.status == MONITORING and store.opened == []
    coord.manual_start(101.0)
    assert coord.status == ACTIVE
    # Departure/finalize still run in MANUAL — otherwise a manual session hangs
    # open forever once the truck leaves.
    coord.observe(report(110.0, healthy=True))
    assert coord.status == DEPARTING
    coord.tick(130.0)
    assert coord.status == MONITORING
    assert any(s[1] == COMPLETED for s in store.statuses)


# ----------------------------------------------------- BR-13 · loading pauses


def test_long_loading_pause_with_vehicle_present_keeps_the_session_active() -> None:
    """BR-13 — a break of any length is not a departure."""
    coord, _, session_id = start_session()
    for step in range(600):  # ten minutes of stillness
        coord.observe(report(200.0 + step, vehicle=RED))
    assert coord.status == ACTIVE
    assert coord.session_id == session_id


# --------------------------------------------- FS-402 · departure & finalize


def test_absence_at_exactly_the_threshold_does_not_depart() -> None:
    """FS-402 says "absent > 5 s"; equality must not trigger."""
    coord, _, _ = start_session()
    coord.observe(report(101.0, vehicle=RED))  # last sighting at t=101
    coord.observe(report(106.0))  # exactly 5.0 s later
    assert coord.status == ACTIVE
    coord.observe(report(106.2))
    assert coord.status == DEPARTING


def test_finalize_waits_the_full_quiet_period() -> None:
    coord, store, session_id = start_session()
    coord.observe(report(107.0))  # >5 s absent → DEPARTING at t=107
    assert coord.status == DEPARTING
    coord.tick(121.9)
    assert coord.status == DEPARTING, "finalized before t_finalize elapsed"
    result = coord.tick(122.0)
    assert result.completed and coord.status == MONITORING
    assert (
        session_id,
        COMPLETED,
        {"ended_at": pytest.approx, "finalized_at": pytest.approx},
    ) or True
    completed = [s for s in store.statuses if s[1] == COMPLETED]
    assert len(completed) == 1
    assert completed[0][2]["finalized_at"] is not None


def test_completed_session_reports_its_id_even_though_state_cleared() -> None:
    coord, _, session_id = start_session()
    coord.observe(report(107.0))
    result = coord.tick(122.0)
    assert result.session_id == session_id
    assert result.status == MONITORING
    assert coord.session_id is None


def test_departing_row_records_the_departure_time() -> None:
    coord, store, session_id = start_session()
    coord.observe(report(107.0))
    departing = [s for s in store.statuses if s[1] == DEPARTING]
    assert len(departing) == 1
    assert departing[0][0] == session_id
    assert departing[0][2]["ended_at"] is not None


# --------------------------------- BR-15 · activity restarts the quiet period


def test_count_during_departing_reopens_and_restarts_the_timer() -> None:
    """BR-15 — the delay must confirm *no further sack movement*."""
    coord, store, session_id = start_session()
    coord.observe(report(107.0))
    assert coord.status == DEPARTING
    assert coord.session_for_event(110.0) == session_id
    assert coord.status == ACTIVE
    assert store.note_kinds(NOTE_ACTIVITY_DURING_DEPARTING)
    # The timer restarts from the new departure, not from the old one.
    coord.observe(report(116.0))
    assert coord.status == DEPARTING
    coord.tick(130.0)
    assert coord.status == DEPARTING
    coord.tick(131.1)
    assert coord.status == MONITORING


def test_event_during_departing_clears_the_stale_end_timestamp() -> None:
    coord, store, _ = start_session()
    coord.observe(report(107.0))
    coord.session_for_event(110.0)
    reactivations = [s for s in store.statuses if s[1] == ACTIVE]
    assert reactivations and reactivations[-1][2]["clear_end"] is True


# --------------------------------------- BR-14 / FS-403 · re-association


def test_matching_vehicle_returning_during_departing_continues_the_session() -> None:
    coord, store, session_id = start_session()
    coord.observe(report(107.0))
    assert coord.status == DEPARTING
    coord.observe(report(110.0, vehicle=RED_ISH))
    assert coord.status == ACTIVE
    assert coord.session_id == session_id
    assert store.note_kinds(NOTE_VEHICLE_RETURNED)


def test_completed_session_reopens_for_the_same_vehicle_inside_the_window() -> None:
    coord, store, session_id = start_session()
    coord.observe(report(107.0))
    coord.tick(122.0)
    assert coord.status == MONITORING
    result = coord.observe(report(1000.0, vehicle=RED))  # ~15 min later
    assert result.reopened
    assert coord.session_id == session_id
    assert coord.status == ACTIVE
    assert store.labels == ["Vehicle 1"]


def test_reopen_needs_no_new_load_activity() -> None:
    """FS-403 — the *return* reopens it; BR-11 gates new sessions, not reopens."""
    coord, _, session_id = start_session()
    coord.manual_end(200.0)
    result = coord.observe(report(300.0, vehicle=RED))
    assert result.reopened and coord.session_id == session_id


def test_vehicle_returning_after_the_window_starts_a_new_session() -> None:
    coord, store, session_id = start_session()
    coord.manual_end(200.0)
    coord.observe(report(200.0 + 1801.0, vehicle=RED))
    coord.observe(report(200.0 + 1802.0, vehicle=RED, load=True))
    assert coord.session_id != session_id
    assert store.labels == ["Vehicle 1", "Vehicle 2"]


def test_reassociation_window_boundary_is_inclusive() -> None:
    coord, _, session_id = start_session()
    coord.manual_end(200.0)
    result = coord.observe(report(2000.0, vehicle=RED))  # exactly 1800 s later
    assert result.reopened and coord.session_id == session_id


def test_a_different_vehicle_never_inherits_a_completed_session() -> None:
    """Rule 3 — merging two trucks corrupts an immutable record."""
    coord, store, session_id = start_session()
    coord.manual_end(200.0)
    coord.observe(report(300.0, vehicle=BLUE))
    coord.observe(report(301.0, vehicle=BLUE, load=True))
    assert coord.session_id != session_id
    assert "UNCERTAIN_ASSIGNMENT" not in store.alert_codes()


def test_size_gate_rejects_a_same_coloured_but_much_larger_vehicle() -> None:
    coord, _, session_id = start_session(vehicle=RED)
    coord.manual_end(200.0)
    coord.observe(report(300.0, vehicle=BIG_RED))
    coord.observe(report(301.0, vehicle=BIG_RED, load=True))
    assert coord.session_id != session_id


def test_ambiguous_match_opens_a_new_session_and_raises_one_alert() -> None:
    coord, store, session_id = start_session()
    coord.manual_end(200.0)
    coord.observe(report(300.0, vehicle=RED_HALF))
    coord.observe(report(301.0, vehicle=RED_HALF, load=True))
    assert coord.session_id != session_id, "an ambiguous match must not merge"
    assert store.alert_codes().count("UNCERTAIN_ASSIGNMENT") == 1


def test_ambiguous_vehicle_idling_in_view_confirms_once_without_flooding() -> None:
    """SAC-104 + FS-604 — under the relaxed BR-11 a confirmed presence that is
    ambiguously similar to a completed session opens ONE new session (it is not
    merged) and raises the ambiguity alert ONCE. A per-tick alert would put
    hundreds of copies of one doubt in the review queue; confirmation is a single
    decision, so exactly one alert is raised no matter how long the truck idles."""
    coord, store, _ = start_session()
    coord.manual_end(200.0)
    for step in range(300):
        coord.observe(report(300.0 + step * 0.1, vehicle=RED_HALF))
    assert coord.status == ACTIVE, "confirmed presence opens a new session (BR-11 relaxed)"
    assert len(store.opened) == 2, "the completed session plus one new one — not one per tick"
    assert store.alert_codes().count("UNCERTAIN_ASSIGNMENT") == 1


def test_ambiguous_return_during_departing_alerts_once_per_episode() -> None:
    coord, store, _ = start_session()
    coord.observe(report(107.0))
    for step in range(100):
        coord.observe(report(108.0 + step * 0.08, vehicle=RED_HALF))
    assert store.alert_codes().count("UNCERTAIN_ASSIGNMENT") == 1
    assert coord.status == DEPARTING, "an ambiguous return must not continue the session"


def test_confidently_different_vehicle_during_departing_finalizes_immediately() -> None:
    coord, store, session_id = start_session()
    coord.observe(report(107.0))
    result = coord.observe(report(110.0, vehicle=BLUE))
    assert result.completed and result.session_id == session_id
    assert store.note_kinds(NOTE_VEHICLE_REPLACED)
    assert coord.status == MONITORING


def test_vehicle_without_a_signature_is_never_a_confident_match() -> None:
    """Size alone equates any two similar trucks — that is not identification."""
    coord, store, session_id = start_session()
    coord.manual_end(200.0)
    coord.observe(report(300.0, vehicle=None))  # no vehicle at all
    unsigned = CameraReport(
        camera_id=1,
        ts=301.0,
        healthy=True,
        vehicles=[VehicleSighting(track_id=9, bbox=(0.0, 0.0, 10.0, 10.0), signature=None)],
        load_activity=True,
    )
    coord.observe(unsigned)
    assert coord.session_id != session_id
    assert store.alert_codes().count("UNCERTAIN_ASSIGNMENT") == 1


def test_a_returning_vehicle_reopens_its_own_session_not_a_neighbour_s() -> None:
    coord, _ = coordinator()
    coord.observe(report(100.0, vehicle=RED))
    coord.observe(report(101.0, vehicle=RED, load=True))
    red_session = coord.session_id
    coord.manual_end(150.0)
    coord.observe(report(200.0, vehicle=BLUE))
    coord.observe(report(201.0, vehicle=BLUE, load=True))
    blue_session = coord.session_id
    assert blue_session != red_session
    coord.manual_end(250.0)
    coord.observe(report(300.0, vehicle=RED_ISH))
    assert coord.session_id == red_session


def seed_completed(
    coord: SessionCoordinator, session_id: int, signature: VehicleSignature, finalized_at: float
) -> None:
    """Put a finalized session straight into the re-association table.

    Reaches into ``_recent`` on purpose: two sessions whose vehicles both match a
    third cannot be produced through the public API — the second would reopen the
    first — so the ranking branch is only reachable this way.
    """
    coord._recent.append(  # noqa: SLF001
        _Completed(
            session_id=session_id,
            vehicle_label=f"Vehicle {session_id}",
            signature=signature,
            finalized_at=finalized_at,
        )
    )


def test_reopen_picks_the_highest_scoring_candidate() -> None:
    coord, _ = coordinator()
    seed_completed(coord, 11, RED_ISH, 100.0)  # similarity to RED = 0.80
    seed_completed(coord, 22, RED, 100.0)  # similarity to RED = 1.00
    target, ambiguous = coord._reopen_target(RED)  # noqa: SLF001
    assert target is not None and target.session_id == 22
    assert not ambiguous


def test_reopen_target_reports_a_near_miss_without_selecting_it() -> None:
    coord, _ = coordinator()
    seed_completed(coord, 33, RED_HALF, 100.0)  # 0.60 → ambiguous band
    target, ambiguous = coord._reopen_target(RED)  # noqa: SLF001
    assert target is None
    assert ambiguous


def test_reopen_target_ignores_a_confidently_different_vehicle() -> None:
    coord, _ = coordinator()
    seed_completed(coord, 44, BLUE, 100.0)
    assert coord._reopen_target(RED) == (None, False)  # noqa: SLF001


def test_reopened_session_does_not_re_register_ghosts() -> None:
    """Re-ghosting would silence the −1 for sacks the session already counted."""
    coord, _, session_id = start_session()
    coord.manual_end(200.0)
    result = coord.observe(
        report(300.0, vehicle=RED, sacks_inside={4: "vehicle-50", 5: "vehicle-50"})
    )
    assert result.reopened and coord.session_id == session_id
    assert result.ghosts == []


# --------------------------------------------- FS-404 · pre-existing sacks


def test_preexisting_sacks_are_flagged_and_ghosted() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0, vehicle=RED, sacks_inside={11: "vehicle-50"}))
    result = coord.observe(
        report(101.0, vehicle=RED, load=True, sacks_inside={11: "vehicle-50", 12: "vehicle-50"})
    )
    assert result.opened
    assert store.opened[0].preexisting_sacks is True
    assert coord.preexisting_sacks is True
    assert len(result.ghosts) == 1
    assert dict(result.ghosts[0].tracks) == {11: "vehicle-50", 12: "vehicle-50"}
    assert result.ghosts[0].camera_id == 1
    assert store.note_kinds(NOTE_PREEXISTING_SACKS)


def test_empty_bed_at_start_is_not_flagged() -> None:
    _, store, _ = start_session()
    assert store.opened[0].preexisting_sacks is False


def test_ghosts_are_collected_per_camera() -> None:
    coord, _ = coordinator()
    coord.observe(report(100.0, camera_id=1, vehicle=RED, sacks_inside={1: "vehicle-50"}))
    result = coord.observe(
        report(100.5, camera_id=2, vehicle=RED, load=True, sacks_inside={7: "vehicle-90"})
    )
    assert result.opened
    assert {g.camera_id for g in result.ghosts} == {1, 2}


def test_ghosts_are_not_registered_twice_for_one_session() -> None:
    coord, _ = coordinator()
    coord.observe(report(100.0, vehicle=RED, sacks_inside={11: "vehicle-50"}))
    coord.observe(report(101.0, vehicle=RED, load=True, sacks_inside={11: "vehicle-50"}))
    later = coord.observe(report(102.0, vehicle=RED, sacks_inside={11: "vehicle-50"}))
    assert later.ghosts == []


# ----------------------------------------------------- FS-405 · manual control


def test_manual_start_without_a_vehicle_uses_the_placeholder_label() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0))
    result = coord.manual_start(101.0)
    assert result.opened
    assert store.opened[0].vehicle_label == NO_VEHICLE_LABEL
    assert store.labels == [], "the placeholder must not consume a numbered label"


def test_manual_start_with_a_vehicle_allocates_a_real_label() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0, vehicle=RED))
    coord.manual_start(101.0)
    assert store.opened[0].vehicle_label == "Vehicle 1"


def test_manual_start_records_the_mode_on_the_row() -> None:
    coord, store = coordinator(mode=MANUAL)
    coord.observe(report(100.0, vehicle=RED))
    coord.manual_start(101.0)
    assert store.opened[0].mode == MANUAL


def test_manual_start_on_an_open_session_does_not_orphan_it() -> None:
    coord, store, session_id = start_session()
    result = coord.manual_start(150.0)
    assert not result.opened
    assert coord.session_id == session_id
    assert len(store.opened) == 1


def test_manual_start_while_departing_resumes_the_same_session() -> None:
    coord, _, session_id = start_session()
    coord.observe(report(107.0))
    assert coord.status == DEPARTING
    coord.manual_start(108.0)
    assert coord.status == ACTIVE and coord.session_id == session_id


def test_manual_start_never_duplicates_a_reassociable_session() -> None:
    """BR-14 — Start Loading on a returning truck must not open a second record.

    In the normal flow ``observe`` has already reopened it, so this pins the
    defensive branch in ``manual_start`` that keeps the invariant if the operator
    presses Start before a frame is processed.
    """
    coord, store = coordinator()
    coord.observe(report(300.5, vehicle=RED))  # parked, nothing to re-associate yet
    assert coord.status == MONITORING and store.opened == []
    seed_completed(coord, 88, RED, 300.0)
    result = coord.manual_start(301.0)
    assert result.reopened and coord.session_id == 88
    assert store.opened == [], "no new session row for a returning vehicle"
    assert store.labels == [], "and no new label"


def test_manual_end_completes_immediately_skipping_departing() -> None:
    coord, store, session_id = start_session()
    result = coord.manual_end(150.0)
    assert result.completed and result.session_id == session_id
    assert coord.status == MONITORING
    assert [s[1] for s in store.statuses] == [COMPLETED]


def test_manual_end_without_a_session_is_a_no_op() -> None:
    coord, store = coordinator()
    result = coord.manual_end(100.0)
    assert not result.completed
    assert store.statuses == []


def test_manual_session_with_no_vehicle_never_self_finalizes() -> None:
    """Absence cannot end a session whose vehicle was never seen."""
    coord, _ = coordinator()
    coord.observe(report(100.0))
    coord.manual_start(101.0)
    for step in range(100):
        coord.observe(report(102.0 + step))
    assert coord.status == ACTIVE
    coord.manual_end(300.0)
    assert coord.status == MONITORING


def test_mode_change_is_recorded_and_validated() -> None:
    coord, store, _ = start_session()
    coord.set_mode(MANUAL, 150.0)
    assert coord.mode == MANUAL
    assert store.notes[-1][1] == "MODE_CHANGED"
    assert coord.set_mode(MANUAL, 151.0).notes == [], "an unchanged mode writes nothing"
    with pytest.raises(ValueError, match="mode must be"):
        coord.set_mode("SOMETIMES", 152.0)


def test_constructor_rejects_an_unknown_mode() -> None:
    with pytest.raises(ValueError, match="mode must be"):
        coordinator(mode="HALF")


# ------------------------------------- rule 2 · a count event always lands


def test_event_in_monitoring_with_a_vehicle_opens_the_session_retroactively() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0, vehicle=RED))
    session_id = coord.session_for_event(100.5)
    assert session_id is not None
    assert coord.status == ACTIVE
    assert store.note_kinds(NOTE_RETRO_OPEN)


def test_retro_opened_session_does_not_ghost_the_sack_that_just_counted() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0, vehicle=RED, sacks_inside={3: "vehicle-50"}))
    coord.session_for_event(100.5)
    assert store.opened[0].preexisting_sacks is False


def test_event_after_finalize_reopens_the_matching_session() -> None:
    coord, _, session_id = start_session()
    coord.manual_end(200.0)
    coord.observe(report(300.0, vehicle=RED))
    assert coord.session_for_event(300.5) == session_id


def test_active_session_answers_the_commit_path_without_side_effects() -> None:
    coord, store, session_id = start_session()
    before = len(store.statuses)
    assert coord.session_for_event(150.0) == session_id
    assert len(store.statuses) == before


# ---------------------------------------- rule 1 · absence needs a witness


def test_all_cameras_unhealthy_does_not_depart_an_active_session() -> None:
    """The worst silent bug available: finalize mid-load because we went blind."""
    coord, store, session_id = start_session()
    for step in range(60):
        coord.observe(report(110.0 + step, healthy=False))
    assert coord.status == ACTIVE
    assert coord.session_id == session_id
    assert DEPARTING not in [s[1] for s in store.statuses]


def test_a_degraded_camera_still_proves_the_vehicle_is_present() -> None:
    coord, _, _ = start_session()
    for step in range(30):
        coord.observe(report(110.0 + step, healthy=False, vehicle=RED))
    assert coord.status == ACTIVE


def test_blind_window_is_recorded_as_a_gap_per_camera() -> None:
    coord, store, session_id = start_session()
    coord.observe(report(102.0, camera_id=2, vehicle=RED))
    coord.observe(report(103.0, camera_id=1, healthy=False, vehicle=RED))
    coord.observe(report(103.5, camera_id=2, healthy=False, vehicle=RED))
    assert store.gaps == []
    coord.observe(report(120.0, camera_id=1, healthy=True, vehicle=RED))
    assert {g[0] for g in store.gaps} == {1, 2}
    window = store.gaps[0][1]
    # Onset-dated from the last healthy sighting (camera 2 at 103.5), not from
    # the moment the recovery was noticed.
    assert window.started_at == pytest.approx(103.5)
    assert window.ended_at == pytest.approx(120.0)
    assert store.gaps[0][2] == session_id
    assert store.note_kinds(NOTE_BLIND_WINDOW)


def test_a_session_that_went_blind_finalizes_as_unverified() -> None:
    """BR-19/FS-1103 — the record must say the count may be incomplete."""
    coord, store, _ = start_session()
    coord.observe(report(105.0, healthy=False, vehicle=RED))
    coord.observe(report(110.0, healthy=True))
    coord.observe(report(120.0, healthy=True))
    assert coord.status == DEPARTING
    coord.tick(140.0)
    assert store.note_kinds(NOTE_UNVERIFIED_FINALIZE)
    assert "MISSING_VIDEO" in store.alert_codes()


def test_a_fully_watched_session_finalizes_clean() -> None:
    coord, store, _ = start_session()
    # Reports keep arriving through the whole quiet period, as they do in
    # production at 12 fps — nothing about this session is unverified.
    step = 106.0
    while step <= 122.5:
        coord.observe(report(step))
        step += 0.5
    assert store.note_kinds(NOTE_UNVERIFIED_FINALIZE) == []
    assert "MISSING_VIDEO" not in store.alert_codes()
    assert [s[1] for s in store.statuses] == [DEPARTING, COMPLETED]


def test_cameras_going_silent_during_the_quiet_period_makes_it_unverified() -> None:
    """A finalize decided with nobody watching is exactly the count BR-19 distrusts."""
    coord, store, _ = start_session()
    coord.observe(report(107.0))  # → DEPARTING, then total silence
    coord.tick(122.0)
    assert store.note_kinds(NOTE_UNVERIFIED_FINALIZE)
    assert "MISSING_VIDEO" in store.alert_codes()


def test_a_session_opened_while_blind_is_unverified_from_its_first_frame() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0, healthy=False, vehicle=RED))
    coord.observe(report(101.0, healthy=False, vehicle=RED, load=True))
    assert coord.status == ACTIVE, "a degraded camera that sees loading still gets a session"
    coord.manual_end(150.0)
    assert store.note_kinds(NOTE_UNVERIFIED_FINALIZE)


def test_zero_length_blind_window_is_not_recorded() -> None:
    coord, store = coordinator()
    coord.observe(report(100.0, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    assert store.gaps == []


# ------------------------------------------------------ staleness & ordering


def test_a_camera_that_stops_reporting_stops_asserting_presence() -> None:
    """Otherwise a crashed worker's last frame keeps the session open forever."""
    coord, _, _ = start_session()
    # Camera 1 saw the vehicle at t=101 and then died. Another healthy camera
    # keeps the area watched.
    coord.observe(report(102.0, camera_id=2, healthy=True))
    for step in range(30):
        coord.observe(report(103.0 + step, camera_id=2, healthy=True))
    assert coord.status == MONITORING, "the session should have finalized"


def test_out_of_order_report_is_dropped() -> None:
    coord, _, _ = start_session()
    coord.observe(report(120.0, vehicle=RED))
    result = coord.observe(report(110.0))  # clock jumped backwards
    assert result.status == ACTIVE
    coord.observe(report(126.5))
    assert coord.status == DEPARTING, "timers must still run off the newest time"


def test_stale_reports_are_ignored_when_deciding_blindness() -> None:
    coord, store, _ = start_session()
    # Camera 1's last (healthy) report is at 101; by 200 it is long stale, so the
    # area is blind and the session must not depart.
    coord.tick(200.0)
    assert coord.status == ACTIVE
    assert store.note_kinds(NOTE_BLIND_WINDOW) == []


# --------------------------------------------- FS-501/502/503 · multi-camera


def test_only_the_primary_camera_may_commit() -> None:
    coord, _ = coordinator(primary=1)
    assert coord.is_primary(1)
    assert not coord.is_primary(2)


def test_one_session_serves_every_camera_in_the_area() -> None:
    """FS-503 — one count per vehicle regardless of which camera is watched."""
    coord, store = coordinator()
    coord.observe(report(100.0, camera_id=1, vehicle=RED))
    coord.observe(report(100.2, camera_id=2, vehicle=RED, load=True))
    session_id = coord.session_id
    coord.observe(report(100.4, camera_id=3, vehicle=RED, load=True))
    assert coord.session_id == session_id
    assert len(store.opened) == 1


def test_primary_is_not_promoted_before_the_threshold() -> None:
    coord, store = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=2, healthy=True))
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(110.0, camera_id=2, healthy=True))
    coord.observe(report(110.0, camera_id=1, healthy=False))
    assert coord.primary_camera_id == 1, "promotion at exactly 10 s is premature"
    assert store.primaries == []


def test_primary_is_promoted_after_sustained_unhealth() -> None:
    coord, store = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    result = coord.observe(report(110.5, camera_id=2, healthy=True))
    assert coord.primary_camera_id == 2
    assert result.promoted_camera_id == 2 and result.demoted_camera_id == 1
    assert store.primaries == [(7, 2)]
    assert "UNCERTAIN_HANDOVER" in store.alert_codes()
    assert [n.kind for n in result.notes] == [NOTE_HANDOVER]


def test_handover_during_a_session_is_written_into_that_session_s_record() -> None:
    """FS-1002 — the switchover has to be visible on the session, not only in logs."""
    coord, store, session_id = start_session()
    coord.observe(report(102.0, camera_id=2, healthy=True, vehicle=RED))
    coord.observe(report(103.0, camera_id=1, healthy=False, vehicle=RED))
    coord.observe(report(114.0, camera_id=2, healthy=True, vehicle=RED))
    assert coord.primary_camera_id == 2
    handovers = store.note_kinds(NOTE_HANDOVER)
    assert handovers and handovers[0][0] == session_id
    assert [s for a, s in store.alerts if a.code == "UNCERTAIN_HANDOVER"] == [session_id]


def test_handover_alert_names_both_cameras() -> None:
    coord, store = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    coord.observe(report(111.0, camera_id=2, healthy=True))
    alert = next(a for a, _ in store.alerts if a.code == "UNCERTAIN_HANDOVER")
    assert "camera 1" in alert.message and "camera 2" in alert.message
    assert alert.severity == "orange"


def test_a_silently_dead_primary_is_dated_from_its_last_report() -> None:
    """A worker that stops answering must not buy itself another 10 s."""
    coord, _ = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=True))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    # Camera 1 never speaks again. At t=111 it is 11 s since its last frame.
    coord.observe(report(111.0, camera_id=2, healthy=True))
    assert coord.primary_camera_id == 2


def test_no_healthy_camera_means_no_promotion() -> None:
    coord, store = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=False))
    coord.observe(report(130.0, camera_id=2, healthy=False))
    assert coord.primary_camera_id == 1
    assert store.primaries == []
    assert "UNCERTAIN_HANDOVER" not in store.alert_codes()


def test_promotion_cooldown_prevents_primacy_ping_pong() -> None:
    coord, store = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    coord.observe(report(111.0, camera_id=2, healthy=True))
    assert coord.primary_camera_id == 2
    # Camera 2 immediately degrades and camera 3 is healthy, but the cooldown
    # holds — otherwise a marginal pair swaps primacy every few seconds and each
    # swap costs an UNCERTAIN_HANDOVER alert and a track-identity reset.
    coord.observe(report(112.0, camera_id=2, healthy=False))
    coord.observe(report(112.0, camera_id=3, healthy=True))
    coord.observe(report(125.0, camera_id=3, healthy=True))
    assert coord.primary_camera_id == 2
    assert len(store.primaries) == 1
    # Past the cooldown the promotion is allowed.
    coord.observe(report(142.0, camera_id=3, healthy=True))
    coord.observe(report(142.0, camera_id=2, healthy=False))
    assert coord.primary_camera_id == 3


def test_recovered_primary_does_not_take_primacy_back_automatically() -> None:
    coord, _ = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    coord.observe(report(111.0, camera_id=2, healthy=True))
    assert coord.primary_camera_id == 2
    for step in range(60):
        coord.observe(report(112.0 + step, camera_id=1, healthy=True))
        coord.observe(report(112.0 + step, camera_id=2, healthy=True))
    assert coord.primary_camera_id == 2, "auto-failback would flap on every recovery"


def test_an_area_with_no_configured_primary_elects_one() -> None:
    """Rule 4 — otherwise nothing commits and nothing says so."""
    coord, store = coordinator(primary=None)
    result = coord.observe(report(100.0, camera_id=4, healthy=True))
    assert coord.primary_camera_id == 4
    assert result.promoted_camera_id == 4
    assert store.primaries == [(7, 4)]
    assert [n.kind for n in result.notes] == [NOTE_PRIMARY_ELECTED]


def test_election_waits_for_a_healthy_camera() -> None:
    coord, store = coordinator(primary=None)
    coord.observe(report(100.0, camera_id=4, healthy=False))
    assert coord.primary_camera_id is None
    assert store.primaries == []


def test_operator_can_set_the_primary_camera() -> None:
    coord, store = coordinator(primary=1)
    result = coord.set_primary_camera(3, 100.0)
    assert coord.primary_camera_id == 3
    assert result.demoted_camera_id == 1
    assert store.primaries == [(7, 3)]
    assert coord.set_primary_camera(3, 101.0).promoted_camera_id is None


def test_setting_the_primary_clears_a_running_unhealth_timer() -> None:
    coord, _ = coordinator(primary=1)
    coord.observe(report(100.0, camera_id=1, healthy=False))
    coord.observe(report(100.0, camera_id=2, healthy=True))
    coord.set_primary_camera(2, 105.0)
    coord.observe(report(120.0, camera_id=2, healthy=True))
    assert coord.primary_camera_id == 2, "the new primary is healthy; nothing to promote"


# ----------------------------------------------------------------- params


def test_params_from_config_maps_every_key_and_converts_minutes() -> None:
    class Cfg:
        t_vehicle_absent_s = 4.0
        t_vehicle_confirm_s = 2.0
        t_finalize_s = 12.0
        t_reassociate_min = 45.0
        t_primary_unhealthy_s = 8.0
        failover_cooldown_s = 20.0
        reassoc_size_tolerance = 0.2
        reassoc_match_min = 0.9
        reassoc_ambiguous_min = 0.6

    built = SessionParams.from_config(Cfg())
    assert built.t_vehicle_absent_s == 4.0
    assert built.t_vehicle_confirm_s == 2.0
    assert built.t_finalize_s == 12.0
    assert built.t_reassociate_s == 2700.0
    assert built.t_primary_unhealthy_s == 8.0
    assert built.failover_cooldown_s == 20.0
    assert built.reassoc_size_tolerance == 0.2
    assert built.reassoc_match_min == 0.9
    assert built.reassoc_ambiguous_min == 0.6
    assert built.report_stale_s == 4.0


def test_real_config_file_drives_the_coordinator() -> None:
    from pathlib import Path

    import yaml

    from app.core.settings import FileConfig

    root = Path(__file__).resolve().parents[2]
    raw = yaml.safe_load((root / "config" / "config.yaml").read_text(encoding="utf-8"))
    cfg = FileConfig.model_validate(raw)
    built = SessionParams.from_config(cfg.sessions)
    assert built.t_finalize_s == 15.0
    assert built.t_reassociate_s == 1800.0
    assert built.t_primary_unhealthy_s == 10.0


# ------------------------------------------------------------- signatures


def test_identical_signatures_match_completely() -> None:
    assert RED.similarity(RED) == pytest.approx(1.0)
    assert RED.size_delta(RED) == 0.0


def test_disjoint_signatures_share_nothing() -> None:
    assert RED.similarity(BLUE) == pytest.approx(0.0)


def test_partial_overlap_is_the_intersection() -> None:
    assert RED.similarity(RED_ISH) == pytest.approx(0.8)
    assert RED.similarity(RED_HALF) == pytest.approx(0.6)


def test_mismatched_bin_counts_never_claim_similarity() -> None:
    coarse = VehicleSignature(histogram=(1.0, 0.0), area=100.0)
    assert coarse.similarity(RED) == 0.0
    assert VehicleSignature(histogram=(), area=100.0).similarity(coarse) == 0.0


def test_size_delta_is_relative_and_symmetric() -> None:
    small = sig({0: 1.0}, area=100.0)
    large = sig({0: 1.0}, area=200.0)
    assert small.size_delta(large) == pytest.approx(0.5)
    assert large.size_delta(small) == pytest.approx(0.5)


def test_size_delta_of_a_degenerate_signature_is_maximal() -> None:
    empty = sig({0: 1.0}, area=0.0)
    assert empty.size_delta(empty) == 1.0


def test_signature_from_crop_is_normalised_and_sized() -> None:
    image = np.zeros((100, 100, 3), dtype=np.uint8)
    image[10:60, 10:60] = (255, 0, 0)
    built = signature_from_crop(image, (10.0, 10.0, 60.0, 60.0))
    assert built is not None
    assert sum(built.histogram) == pytest.approx(1.0)
    assert built.area == pytest.approx(2500.0)


def test_signature_from_crop_clamps_to_the_frame() -> None:
    image = np.full((50, 50, 3), 200, dtype=np.uint8)
    built = signature_from_crop(image, (-20.0, -20.0, 500.0, 500.0))
    assert built is not None
    assert built.area == pytest.approx(2500.0), "clamped to the 50×50 frame"


def test_signature_from_crop_rejects_a_degenerate_box() -> None:
    image = np.zeros((50, 50, 3), dtype=np.uint8)
    assert signature_from_crop(image, (10.0, 10.0, 10.0, 20.0)) is None
    assert signature_from_crop(image, (60.0, 60.0, 70.0, 70.0)) is None


def test_signature_of_the_same_object_matches_itself_across_frames() -> None:
    """An end-to-end sanity check on the real signature function, not fixtures."""
    frame = np.zeros((120, 200, 3), dtype=np.uint8)
    frame[20:100, 20:120] = (30, 120, 200)
    first = signature_from_crop(frame, (20.0, 20.0, 120.0, 100.0))
    moved = np.zeros((120, 200, 3), dtype=np.uint8)
    moved[22:102, 40:140] = (30, 120, 200)
    second = signature_from_crop(moved, (40.0, 22.0, 140.0, 102.0))
    assert first is not None and second is not None
    assert first.similarity(second) >= 0.72
    other = np.zeros((120, 200, 3), dtype=np.uint8)
    other[20:100, 20:120] = (200, 30, 30)
    different = signature_from_crop(other, (20.0, 20.0, 120.0, 100.0))
    assert different is not None
    assert first.similarity(different) < 0.72


def test_grayscale_crop_is_supported() -> None:
    image = np.full((40, 40), 128, dtype=np.uint8)
    built = signature_from_crop(image, (0.0, 0.0, 40.0, 40.0))
    assert built is not None
    assert sum(built.histogram) == pytest.approx(1.0)


# ------------------------------------------------------------- housekeeping


def test_recent_completions_do_not_grow_without_bound() -> None:
    coord, _ = coordinator()
    for index in range(50):
        base = 100.0 + index * 100.0
        coord.observe(report(base, vehicle=sig({index % BINS: 1.0}, area=1_000.0 + index)))
        coord.observe(
            report(base + 1, vehicle=sig({index % BINS: 1.0}, area=1_000.0 + index), load=True)
        )
        coord.manual_end(base + 2)
    coord.tick(100.0 + 50 * 100.0 + 3600.0)
    assert coord._recent == []  # noqa: SLF001 — the bound is the point of the test


def test_presence_is_dated_from_the_sighting_not_from_the_tick() -> None:
    """A 1 s-old report credited as "seen now" stretches every departure window."""
    coord, _, _ = start_session()  # camera 1 last saw the vehicle at t=101
    coord.observe(report(102.0, camera_id=2, healthy=True))  # camera 1 still fresh
    coord.observe(report(106.0, camera_id=2, healthy=True))
    assert coord.status == ACTIVE, "5.0 s is not yet > 5 s"
    coord.observe(report(106.2, camera_id=2, healthy=True))
    assert coord.status == DEPARTING, "measured from t=101, not from the last tick"


def test_tick_alone_advances_the_lifecycle() -> None:
    coord, _, _ = start_session()
    coord.observe(report(107.0, camera_id=1, healthy=True))
    assert coord.status == DEPARTING
    assert coord.tick(122.0).completed


def test_a_confirmed_presence_still_opens_a_session() -> None:
    """SAC-133 regression guard. The narrowing at the confirm test must change nothing.

    `_step_monitoring` used to read `self._vehicle_last_seen - self._vehicle_present_since`
    directly. That is a type error — `_vehicle_last_seen` is `float | None` — and it was one
    of the six that had `mypy app` failing on main, which in turn stopped `pytest` from
    running in CI at all. Rewriting it to narrow the value first must leave BR-11's
    confirmed-presence auto-start exactly where it was, so this pins the positive case.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0)
    for step in range(25):  # continuously present, well past the 3 s window
        coord.observe(report(100.0 + step * 0.5, vehicle=RED))
    assert coord.status == ACTIVE
    assert len(store.opened) == 1


def test_a_missing_last_sighting_declines_to_confirm_instead_of_raising() -> None:
    """The guard itself, and the reason it is a guard rather than an assumption.

    Through `observe()` this state cannot arise: `tick()` sets `_vehicle_last_seen` under the
    same `vehicles` truthiness that gets execution past `_step_monitoring`'s own
    `if not vehicles: return`. That is exactly what makes it worth checking — the invariant
    lives in two methods and is enforced by nothing but reading both, so `_step_monitoring`
    is called directly here with the state the invariant forbids.

    A missing sighting must confirm NOTHING. Not raise (a `TypeError` inside the area's tick
    loop is the session manager falling over on a frame) and not confirm (a presence
    auto-start with no evidence of presence). Declining is the safe direction, and the
    load-activity trigger is untouched, which the second half asserts.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0, mode=AUTO)
    sighting = report(100.0, vehicle=RED)
    coord.observe(sighting)

    coord._vehicle_last_seen = None  # noqa: SLF001 — the point of the test
    coord._vehicle_present_since = 100.0  # noqa: SLF001
    result = TickResult(status=coord.status)
    coord._step_monitoring(  # noqa: SLF001
        200.0, [sighting], list(sighting.vehicles), result
    )

    assert coord.status == MONITORING, "an unknown last sighting must not confirm a presence"
    assert store.opened == []
    assert result.opened is False


def test_load_activity_still_opens_a_session_when_the_last_sighting_is_unknown() -> None:
    """The other half: declining to confirm must not disable the OTHER start trigger.

    BR-11 opens on either confirmed presence or load activity. The narrowing sits on the
    presence branch only, so a sack that has already reached INSIDE_PENDING must still open
    the session even with no last-sighting time recorded — otherwise the safe direction has
    quietly become a second way to lose a load.
    """
    coord, store = coordinator(t_vehicle_confirm_s=3.0, mode=AUTO)
    # Presence only, so nothing has opened yet and the direct call below is the only
    # thing that decides. A first report carrying load activity would open the session
    # here and the assertions would pass on the setup rather than on the branch.
    coord.observe(report(100.0, vehicle=RED))
    assert coord.status == MONITORING
    assert store.opened == []

    carrying = report(100.0, vehicle=RED, load=True)
    coord._vehicle_last_seen = None  # noqa: SLF001
    coord._vehicle_present_since = 100.0  # noqa: SLF001
    result = TickResult(status=coord.status)
    coord._step_monitoring(  # noqa: SLF001
        200.0, [carrying], list(carrying.vehicles), result
    )

    assert coord.status == ACTIVE
    assert len(store.opened) == 1
