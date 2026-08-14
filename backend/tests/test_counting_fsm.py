"""SAC-9 golden scenario table — every BR-01…BR-16 counting case is a test.

Pure FSM tests: scripted clock, synthetic observations, no video, no model,
no database. Frame cadence is 0.1 s. CI enforces 100% branch coverage on
app/vision/counting_fsm.py against exactly this file (plus geometry).
"""

from __future__ import annotations

from app.vision.counting_fsm import (
    COUNTED_INSIDE,
    CROSSING,
    EXIT_PENDING,
    GHOST_INSIDE,
    GHOST_OUTSIDE,
    INSIDE_PENDING,
    OUTSIDE,
    CountingFsm,
    FrameInput,
    FsmParams,
    SackObservation,
    StepResult,
    VehicleZone,
)
from app.vision.geometry import Box

DT = 0.1
# Vehicle zones: A on the left, B overlapping A's right edge.
ZONE_A = Box(100.0, 100.0, 200.0, 200.0)
ZONE_B = Box(180.0, 100.0, 300.0, 200.0)
DEGENERATE = Box(150.0, 150.0, 150.0, 150.0)

OUT = (50.0, 50.0)  # a point in no zone
IN_A = (150.0, 150.0)
IN_B = (250.0, 150.0)
IN_BOTH = (190.0, 150.0)


def sack(track_id: int, at: tuple[float, float], conf: float = 0.9, size: float = 20.0):
    x, y = at
    half = size / 2
    bbox = (x - half, y - half, x + half, y + half)
    return SackObservation(track_id=track_id, bbox=bbox, confidence=conf)


def sack_bbox(track_id: int, bbox: tuple[float, float, float, float], conf: float = 0.9):
    return SackObservation(track_id=track_id, bbox=bbox, confidence=conf)


class Harness:
    """Drives the FSM with a scripted clock and collects outputs."""

    def __init__(self, params: FsmParams | None = None) -> None:
        self.fsm = CountingFsm(params or FsmParams())
        self.t = 0.0
        self.events: list = []
        self.alerts: list = []
        self.notes: list = []

    def step(
        self,
        sacks: list[SackObservation],
        vehicles: list[VehicleZone] | None = None,
        dt: float = DT,
    ) -> StepResult:
        self.t += dt
        result = self.fsm.step(FrameInput(ts=self.t, sacks=sacks, vehicles=vehicles or [va()]))
        self.events.extend(result.events)
        self.alerts.extend(result.alerts)
        self.notes.extend(result.notes)
        return result

    def run(self, n: int, sacks_fn, vehicles: list[VehicleZone] | None = None) -> None:
        for _ in range(n):
            self.step(sacks_fn(), vehicles)

    def state(self, track_id: int) -> str:
        return self.fsm.states()[track_id]

    def loads(self) -> list:
        return [e for e in self.events if e.kind == "LOAD"]

    def removes(self) -> list:
        return [e for e in self.events if e.kind == "REMOVE"]

    def alert_codes(self) -> list[str]:
        return [a.code for a in self.alerts]


def va(occl: float = 0.0) -> VehicleZone:
    return VehicleZone(vehicle_key="Vehicle A", zone=ZONE_A, occlusion_frac=occl)


def vb() -> VehicleZone:
    return VehicleZone(vehicle_key="Vehicle B", zone=ZONE_B)


def drive_to_counted(h: Harness, track_id: int = 1, at=IN_A, vehicles=None) -> None:
    """One frame outside, then inside long enough to complete the dwell."""
    h.step([sack(track_id, OUT)], vehicles)
    for _ in range(17):  # entry frame + 1.5 s dwell + margin
        h.step([sack(track_id, at)], vehicles)


# ── BR-01: clean load counts exactly once ─────────────────────────────────


def test_clean_load_counts_exactly_once() -> None:
    h = Harness()
    drive_to_counted(h)
    assert len(h.loads()) == 1
    assert h.loads()[0].vehicle_key == "Vehicle A"
    assert h.state(1) == COUNTED_INSIDE
    # Staying inside forever adds nothing.
    h.run(20, lambda: [sack(1, IN_A)])
    assert len(h.loads()) == 1
    assert h.alerts == []


def test_first_sighting_inside_zone_starts_crossing() -> None:
    h = Harness()
    h.step([sack(1, IN_A)])
    assert h.state(1) == CROSSING
    for _ in range(16):
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 1


def test_dwell_timing_is_exact() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    h.step([sack(1, IN_A)])  # CROSSING, dwell 0
    for _ in range(14):  # dwell reaches 1.4 s — not yet
        h.step([sack(1, IN_A)])
    assert h.loads() == []
    h.step([sack(1, IN_A)])  # 1.5 s — commit
    assert len(h.loads()) == 1


# ── BR-04: edge touch without dwell ───────────────────────────────────────


def test_edge_touch_no_count_from_inside_pending() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    for _ in range(6):  # 0.5 s inside
        h.step([sack(1, IN_A)])
    h.step([sack(1, OUT)])
    assert h.state(1) == OUTSIDE
    assert h.events == [] and h.alerts == []


def test_touch_single_frame_abandons_from_crossing() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    h.step([sack(1, IN_A)])  # CROSSING
    assert h.state(1) == CROSSING
    h.step([sack(1, OUT)])  # leaves before INSIDE_PENDING
    assert h.state(1) == OUTSIDE
    assert h.events == []


# ── BR-05: drop outside, later loaded → one count at final loading ───────


def test_drop_outside_then_load_counts_once_at_final_entry() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    for _ in range(8):  # partial approach
        h.step([sack(1, IN_A)])
    for _ in range(5):  # dropped outside
        h.step([sack(1, OUT)])
    assert h.events == []
    for _ in range(17):  # final loading
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 1


# ── BR-02 / BR-03: removal and edge re-entry ──────────────────────────────


def test_removal_counts_minus_one_after_dwell_out() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 1
    assert h.state(1) == "REMOVED"


def test_exit_reentry_before_confirm_is_rearrangement() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(6):  # out 0.5 s — below t_confirm_out
        h.step([sack(1, OUT)])
    assert h.state(1) == EXIT_PENDING
    h.step([sack(1, IN_A)])  # back in
    assert h.state(1) == COUNTED_INSIDE
    assert h.removes() == [] and len(h.events) == 1  # only the original LOAD


def test_movement_inside_zone_emits_nothing() -> None:
    h = Harness()
    drive_to_counted(h)
    before = len(h.events)
    for point in [(120.0, 120.0), (180.0, 190.0), (150.0, 150.0), (110.0, 180.0)]:
        h.step([sack(1, point)])
    assert len(h.events) == before


# ── BR-06: N simultaneous crossings ───────────────────────────────────────


def test_three_simultaneous_crossings_count_three() -> None:
    h = Harness()
    # Spread inside the zone so no pair overlaps (ambiguity is separate).
    spots = [(120.0, 120.0), (150.0, 180.0), (185.0, 130.0)]
    starts = [(30.0, 30.0), (50.0, 60.0), (70.0, 40.0)]
    h.step([sack(i + 1, start) for i, start in enumerate(starts)])
    for _ in range(17):
        h.step([sack(i + 1, spots[i]) for i in range(3)])
    assert len(h.loads()) == 3
    assert {e.track_id for e in h.loads()} == {1, 2, 3}


# ── FS-302: loss handling ─────────────────────────────────────────────────


def test_loss_from_inside_pending_raises_uncertainty_no_count() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    for _ in range(5):
        h.step([sack(1, IN_A)])
    for _ in range(30):  # absent > track_buffer (2.5 s)
        h.step([])
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]
    assert h.loads() == []
    assert h.state(1) == "LOST_FROM_INSIDE_PENDING"


def test_loss_from_crossing_raises_uncertainty() -> None:
    h = Harness()
    h.step([sack(1, IN_A)])  # CROSSING on first sighting
    for _ in range(30):
        h.step([])
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]
    assert h.state(1) == "LOST_FROM_CROSSING"


def test_loss_from_counted_inside_keeps_count_silently() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(30):
        h.step([])
    assert h.state(1) == "LOST_FROM_COUNTED_INSIDE"
    assert len(h.loads()) == 1
    assert h.alerts == []


def test_loss_from_exit_pending_raises_uncertain_exit_count_stands() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(5):
        h.step([sack(1, OUT)])
    for _ in range(30):
        h.step([])
    assert h.alert_codes() == ["UNCERTAIN_EXIT"]
    assert h.removes() == []  # count stands until reviewed
    assert h.state(1) == "LOST_FROM_EXIT_PENDING"


def test_loss_from_outside_drops_track_silently() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    for _ in range(30):
        h.step([])
    assert 1 not in h.fsm.states()
    assert h.events == [] and h.alerts == []


def test_loss_from_removed_drops_track() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert h.state(1) == "REMOVED"
    for _ in range(30):
        h.step([])
    assert 1 not in h.fsm.states()


def test_already_lost_track_stays_lost_without_new_alerts() -> None:
    h = Harness()
    h.step([sack(1, IN_A)])
    for _ in range(30):
        h.step([])
    assert h.state(1) == "LOST_FROM_CROSSING"
    h.run(10, lambda: [])  # further absent frames: no re-alert
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]


# ── FS-304: re-identification inherits history; dedup per (track, vehicle, type) ─


def test_reid_resumes_state_and_never_double_counts() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(30):  # lost while counted
        h.step([])
    assert h.state(1) == "LOST_FROM_COUNTED_INSIDE"
    h.step([sack(1, IN_A)])  # re-identified inside
    assert h.state(1) == COUNTED_INSIDE
    # Exit fully, re-enter, dwell again: LOAD is deduped, REMOVE still works.
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 1
    for _ in range(18):
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 1  # no second +1 for the same (track, vehicle)
    assert h.state(1) == COUNTED_INSIDE
    # And a second REMOVE for the same pair is suppressed too.
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 1


def test_second_load_allowed_for_a_different_vehicle() -> None:
    h = Harness()
    vehicles = [va(), vb()]
    h.step([sack(1, OUT)], vehicles)
    for _ in range(17):
        h.step([sack(1, IN_A)], vehicles)
    for _ in range(17):
        h.step([sack(1, OUT)], vehicles)
    assert len(h.removes()) == 1
    for _ in range(18):
        h.step([sack(1, IN_B)], vehicles)
    assert len(h.loads()) == 2
    assert h.loads()[1].vehicle_key == "Vehicle B"


# ── BR-16 / FS-303: confidence gating at decision time ────────────────────


def test_low_confidence_decision_raises_uncertainty_once_then_recovers() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    for _ in range(35):  # dwell completes TWICE at conf 0.5 (two decision cycles)
        h.step([sack(1, IN_A, conf=0.5)])
    assert h.loads() == []
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]  # once per attempt, not per decision
    for _ in range(16):  # confidence recovers
        h.step([sack(1, IN_A, conf=0.9)])
    assert len(h.loads()) == 1


def test_low_confidence_exit_raises_uncertain_exit_then_removes() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(35):  # two exit-decision cycles at low confidence
        h.step([sack(1, OUT, conf=0.5)])
    assert h.removes() == []
    assert "UNCERTAIN_EXIT" in h.alert_codes()
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(16):
        h.step([sack(1, OUT, conf=0.9)])
    assert len(h.removes()) == 1


# ── FS-303: overlap and occlusion pause the dwell ─────────────────────────


def test_overlapping_tracks_pause_dwell_and_alert_once() -> None:
    h = Harness()
    h.step([sack(1, OUT), sack(2, (60.0, 50.0))])
    # Both enter; boxes near-identical → IoU > 0.6 → ambiguity for both.
    for _ in range(16):
        h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, (141, 141, 161, 161))])
    assert h.loads() == []  # dwell paused the whole time
    assert h.alert_codes().count("UNCERTAIN_CROSSING") == 2  # once per track
    # Separate: sack 2 leaves; sack 1 completes a fresh dwell.
    for _ in range(17):
        h.step([sack(1, IN_A), sack(2, OUT)])
    assert len(h.loads()) == 1
    assert h.loads()[0].track_id == 1


def test_zone_occlusion_pauses_dwell_until_cleared() -> None:
    h = Harness()
    # Arm the occlusion first: the zone is >50% person-occluded for >3 s
    # while the sack is still outside (FS-303's trigger is "sustained").
    for _ in range(35):
        h.step([sack(1, OUT)], [va(occl=0.8)])
    # The sack enters under sustained occlusion → dwell paused from the start.
    for _ in range(20):
        h.step([sack(1, IN_A)], [va(occl=0.8)])
    assert h.loads() == []
    assert h.alert_codes().count("UNCERTAIN_CROSSING") == 1
    # Occlusion clears → a fresh dwell completes and the count commits.
    for _ in range(17):
        h.step([sack(1, IN_A)], [va(occl=0.0)])
    assert len(h.loads()) == 1


def test_ambiguity_beyond_track_buffer_resets_dwell() -> None:
    h = Harness()
    h.step([sack(1, OUT), sack(2, (60.0, 50.0))])
    for _ in range(10):  # 1.0 s clean dwell
        h.step([sack(1, IN_A), sack(2, OUT)])
    # Overlap ambiguity for > track_buffer (2.5 s → 26 frames).
    for _ in range(30):
        h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, (141, 141, 161, 161))])
    assert h.loads() == []
    # Ambiguity clears: the old 1.0 s is forfeited; needs a fresh full dwell.
    for _ in range(14):  # 1.4 s — not enough if dwell was reset
        h.step([sack(1, IN_A), sack(2, OUT)])
    assert h.loads() == []
    for _ in range(3):
        h.step([sack(1, IN_A), sack(2, OUT)])
    assert len(h.loads()) == 1


def test_ambiguity_from_first_frame_with_zero_dwell() -> None:
    # Covers the persist-beyond-buffer path when there is no dwell to reset.
    h = Harness()
    h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, (141, 141, 161, 161))])
    for _ in range(30):
        h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, (141, 141, 161, 161))])
    assert h.loads() == []
    assert h.alert_codes().count("UNCERTAIN_CROSSING") == 2


def test_exit_overlap_pauses_removal() -> None:
    h = Harness()
    drive_to_counted(h)
    # Exits, but overlapped by another sack outside the zone.
    h.step([sack(2, (52.0, 50.0))])  # second track appears outside
    for _ in range(20):
        h.step([sack_bbox(1, (40, 40, 60, 60)), sack_bbox(2, (41, 41, 61, 61))])
    assert h.removes() == []
    assert "UNCERTAIN_EXIT" in h.alert_codes()
    for _ in range(17):
        h.step([sack(1, OUT), sack(2, (52.0, 250.0))])
    assert len(h.removes()) == 1


# ── FS-404: ghosts (pre-existing sacks) ───────────────────────────────────


def test_ghost_movement_inside_is_ignored() -> None:
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    for point in [(120.0, 120.0), (180.0, 180.0), (150.0, 150.0)]:
        h.step([sack(9, point)])
    assert h.events == [] and h.alerts == [] and h.notes == []
    assert h.state(9) == GHOST_INSIDE


def test_ghost_full_exit_emits_info_note_never_minus_one() -> None:
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(17):
        h.step([sack(9, OUT)])
    assert h.removes() == []
    assert [n.kind for n in h.notes] == ["GHOST_EXIT"]
    assert h.state(9) == GHOST_OUTSIDE


def test_ghost_brief_exit_and_return_is_silent() -> None:
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(5):  # below t_confirm_out
        h.step([sack(9, OUT)])
    h.step([sack(9, IN_A)])
    assert h.state(9) == GHOST_INSIDE
    assert h.notes == []


def test_ghost_outside_can_return_and_stay_uncounted() -> None:
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(17):
        h.step([sack(9, OUT)])
    assert h.state(9) == GHOST_OUTSIDE
    h.step([sack(9, OUT)])  # stays outside: no-op branch
    assert h.state(9) == GHOST_OUTSIDE
    h.step([sack(9, IN_A)])  # returns
    assert h.state(9) == GHOST_INSIDE
    assert h.events == []


def test_ghost_loss_drops_silently() -> None:
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(30):
        h.step([])
    assert 9 not in h.fsm.states()
    assert h.alerts == [] and h.notes == []


# ── FS-307: vehicle attribution at commit ─────────────────────────────────


def test_overlapping_zones_tiebreak_by_bbox_overlap_with_alert() -> None:
    h = Harness()
    vehicles = [va(), vb()]
    h.step([sack(1, OUT)], vehicles)
    # Center in both zones; bbox reaches further right → more overlap with B.
    for _ in range(17):
        h.step([sack_bbox(1, (185, 140, 215, 160))], vehicles)
    assert len(h.loads()) == 1
    assert h.loads()[0].vehicle_key == "Vehicle B"
    assert h.alert_codes().count("UNCERTAIN_ASSIGNMENT") == 1


def test_two_vehicles_independent_attribution() -> None:
    h = Harness()
    vehicles = [va(), vb()]
    h.step([sack(1, OUT), sack(2, (60.0, 250.0))], vehicles)
    for _ in range(17):
        h.step([sack(1, IN_A), sack(2, IN_B)], vehicles)
    assert len(h.loads()) == 2
    by_track = {e.track_id: e.vehicle_key for e in h.loads()}
    assert by_track == {1: "Vehicle A", 2: "Vehicle B"}


# ── Degenerate zones (vehicle not reaching the bed band) ──────────────────


def test_degenerate_zone_never_contains() -> None:
    h = Harness()
    vehicles = [VehicleZone(vehicle_key="Vehicle A", zone=DEGENERATE)]
    h.step([sack(1, IN_A)], vehicles)
    for _ in range(17):
        h.step([sack(1, IN_A)], vehicles)
    assert h.events == []
    assert h.state(1) == OUTSIDE


def test_owner_zone_degenerating_moves_counted_track_to_exit() -> None:
    h = Harness()
    drive_to_counted(h)
    degenerate = [VehicleZone(vehicle_key="Vehicle A", zone=DEGENERATE)]
    h.step([sack(1, IN_A)], degenerate)
    assert h.state(1) == EXIT_PENDING


def test_owner_zone_missing_from_frame_moves_counted_track_to_exit() -> None:
    h = Harness()
    drive_to_counted(h)
    h.step([sack(1, IN_A)], [vb()])  # Vehicle A absent this frame
    assert h.state(1) == EXIT_PENDING
    # It re-enters when A's zone is back — rearrangement semantics, no events.
    h.step([sack(1, IN_A)], [va()])
    assert h.state(1) == COUNTED_INSIDE
    assert len(h.events) == 1


def test_exit_pending_with_owner_zone_missing_counts_down() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(17):
        h.step([sack(1, OUT)], [vb()])  # owner zone gone; still exits
    assert len(h.removes()) == 1


# ── State snapshot ────────────────────────────────────────────────────────


def test_states_snapshot_reflects_lifecycle() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    assert h.state(1) == OUTSIDE
    h.step([sack(1, IN_A)])
    assert h.state(1) == CROSSING
    h.step([sack(1, IN_A)])
    assert h.state(1) == INSIDE_PENDING
