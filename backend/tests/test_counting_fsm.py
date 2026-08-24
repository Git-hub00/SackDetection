"""SAC-9 golden scenario table — every BR-01…BR-16 counting case is a test.

Pure FSM tests: scripted clock, synthetic observations, no video, no model,
no database. Frame cadence is 0.1 s. CI enforces 100% branch coverage on
app/vision/counting_fsm.py against exactly this file (plus geometry).
"""

from __future__ import annotations

import pytest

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
    FsmEvent,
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

    def __init__(
        self, params: FsmParams | None = None, *, vehicles: list[VehicleZone] | None = None
    ) -> None:
        self.fsm = CountingFsm(params or FsmParams())
        self.t = 0.0
        self.events: list = []
        self.alerts: list = []
        self.notes: list = []
        #: The zones a step uses when it does not name its own. Defaults to the
        #: vehicle-DERIVED zone, because that is the product's default mode: a test that
        #: needs a bed the operator traced has to say so, which is the whole restriction
        #: on `max_sack_bed_width_frac` made visible in every test that relies on it.
        self.vehicles = vehicles

    def step(
        self,
        sacks: list[SackObservation],
        vehicles: list[VehicleZone] | None = None,
        dt: float = DT,
    ) -> StepResult:
        self.t += dt
        if vehicles is None:
            vehicles = self.vehicles if self.vehicles is not None else [va()]
        result = self.fsm.step(FrameInput(ts=self.t, sacks=sacks, vehicles=vehicles))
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


#: Just clear of ZONE_A's top edge, reachable from IN_A without teleporting.
JUST_OUT_A = (150.0, 88.0)


def walk_out(h: Harness, track_id: int = 1, *, conf: float = 0.9, step: float = 10.0):
    """Carry the box out of ZONE_A the way a sack actually leaves: continuously.

    Most fixtures here jump straight from `IN_A` to `OUT`, which is 5 box-diagonals in
    one 0.1 s frame — convenient, and not a thing a sack can do. That was harmless while
    nothing looked at *how* a box left, and it is not any more: `_flag_exit_discontinuity`
    reads a jump as "the tracker put this id on something else" and flags the removal. So
    the two tests that assert an exact alert COUNT walk the box out instead, and keep
    their exact assertions rather than being loosened to accommodate the fixture.

    Returns the position it stopped at, which is outside every zone.
    """
    y = IN_A[1]
    while y > JUST_OUT_A[1]:
        y = max(JUST_OUT_A[1], y - step)
        h.step([sack(track_id, (IN_A[0], y), conf=conf)])
    return JUST_OUT_A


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
    # A first-inside load is carried into place, so it travels — which the moving-only rule
    # (min_load_travel_frac) requires of a sack never seen outside a vehicle zone. It stays
    # well inside ZONE_A (100-200) the whole time. (A sack that only ever sat still would be
    # at rest, not a load; that case is test_a_stationary_sack_first_seen_inside_... below.)
    for i in range(16):
        h.step([sack(1, (IN_A[0] + float(i), IN_A[1]))])
    assert len(h.loads()) == 1


def test_a_stationary_sack_first_seen_inside_does_not_count() -> None:
    """Moving-only rule (owner): count sacks being LOADED, not sacks at rest.

    A sack that is only ever seen sitting still inside the zone — a pre-existing stack, or
    one placed before the camera saw it, and NEVER seen outside — is at rest, not a load. It
    is held in INSIDE_PENDING no matter how long it dwells; it must not become a count.

    Before the moving-only guard this dwelled and counted (loaded==1), which is exactly the
    "it counts sacks at rest" the owner asked to stop — so this is the fail-before/pass-after.
    """
    h = Harness()
    for _ in range(30):  # far past the 1.5 s dwell threshold
        h.step([sack(1, IN_A)])  # same spot every frame; never outside a zone
    assert len(h.loads()) == 0
    assert h.state(1) == INSIDE_PENDING  # held, having earned its dwell but not moved


def test_the_same_at_rest_sack_counts_the_moment_it_moves() -> None:
    """...and the instant that at-rest sack is carried across the bed it commits, having
    already earned its dwell — proving the rule gates on MOVEMENT, not on more time."""
    h = Harness()
    for _ in range(30):
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 0  # still at rest, still uncounted
    for i in range(1, 6):  # now moves; crosses the half-width threshold within a few frames
        h.step([sack(1, (IN_A[0] + 3.0 * i, IN_A[1]))])
    assert len(h.loads()) == 1


# A box whose id teleports one frame (IoU 0 with its own previous box) — the tracker's
# re-identification branch landing a live id on a different object, the jump the
# `exit_continuity_iou` docstring measured at t=41.26 on clip 1. It is inside ZONE_A so
# `seen_outside` stays False (the moving-only rule applies) and the displacement, 30 px,
# clears the 10 px (0.5 x 20) threshold — so an all-time-max `max_travel` would be armed by
# this single frame. IoU((140,140,160,160),(170,140,190,160)) = 0: the boxes do not touch.
JUMP_A = (180.0, 150.0)


def test_a_single_box_jump_does_not_arm_the_moving_guard() -> None:
    """A one-frame identity jump is not the sack moving, and must not let an at-rest sack
    count. `max_travel` is an all-time max, so without the continuity gate one teleport frame
    would arm it forever; the gate rejects a frame that does not overlap its predecessor. The
    sack sits still apart from that one frame, so it must stay uncounted."""
    h = Harness()
    for _ in range(10):
        h.step([sack(1, IN_A)])  # at rest, inside the zone, never outside
    h.step([sack(1, JUMP_A)])  # ONE frame: the id teleports (IoU 0 with the previous box)
    for _ in range(20):
        h.step([sack(1, IN_A)])  # back at rest for the remainder
    assert len(h.loads()) == 0
    assert h.state(1) == INSIDE_PENDING  # held: the jump was not credited as travel


def test_without_the_continuity_gate_the_single_jump_would_count_it() -> None:
    """Fail-before control. `min_travel_continuity_iou=0` restores the raw all-time-max
    metric: the one teleport frame credits 30 px of 'travel', clears the 10 px threshold, and
    the resting sack books a +1 — the exact at-rest count the gate removes."""
    h = Harness(FsmParams(min_travel_continuity_iou=0.0))
    for _ in range(10):
        h.step([sack(1, IN_A)])
    h.step([sack(1, JUMP_A)])
    for _ in range(20):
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
    out = walk_out(h)
    for _ in range(4):
        h.step([sack(1, out)])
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
    out = walk_out(h, conf=0.5)
    for _ in range(35):  # two exit-decision cycles at low confidence
        h.step([sack(1, out, conf=0.5)])
    assert h.removes() == []
    assert "UNCERTAIN_EXIT" in h.alert_codes()
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(16):
        h.step([sack(1, out, conf=0.9)])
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


def test_adopting_preexisting_sacks_registers_them_as_ghosts() -> None:
    """FS-404's entry point, which had no production caller at all.

    `register_ghost` existed and was tested; nothing ever called it, so a truck
    arriving with sacks already aboard had every one of them counted again the first
    time it shifted. This is the method the worker calls when a session opens.
    """
    h = Harness()
    assert h.fsm.adopt_preexisting({9: "Vehicle A", 10: "Vehicle A"}, ts=0.0) == [9, 10]
    assert h.state(9) == GHOST_INSIDE and h.state(10) == GHOST_INSIDE

    for point in [(120.0, 120.0), (180.0, 180.0)]:
        h.step([sack(9, point), sack(10, point)])
    assert h.events == [], "sacks already on the bed contribute zero (FS-404)"


def test_a_sack_mid_crossing_is_not_adopted_as_preexisting() -> None:
    """The sack whose entry OPENED the session must still be counted.

    Adopting it would suppress the very load that started the session — the count
    would begin at zero and stay one short for the whole truck, with nothing on the
    record to explain the discrepancy.
    """
    h = Harness()
    h.step([sack(1, OUT)])
    h.step([sack(1, IN_A)])  # now CROSSING, not OUTSIDE
    assert h.state(1) == CROSSING

    assert h.fsm.adopt_preexisting({1: "Vehicle A"}, ts=1.0) == []
    assert h.state(1) == CROSSING

    for _ in range(17):  # finish the dwell it was already part-way through
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 1, "the sack that opened the session is still counted"


def test_a_sack_visible_on_the_bed_for_a_while_is_still_adopted() -> None:
    """The realistic case, and the one a state check gets wrong.

    A truck parks with sacks aboard. The camera sees them for several seconds before
    the session opens, so by then they are CROSSING or INSIDE_PENDING — exactly like a
    sack that just arrived. Skipping on state would count every one of them.
    """
    h = Harness()
    for _ in range(6):
        h.step([sack(9, IN_A)])  # only ever seen inside
    assert h.state(9) in (CROSSING, INSIDE_PENDING)

    assert h.fsm.adopt_preexisting({9: "Vehicle A"}, ts=1.0) == [9]
    for _ in range(20):
        h.step([sack(9, IN_A)])
    assert h.loads() == [], "it was already on the bed; it is not a load"


def test_adopting_an_already_counted_sack_does_not_erase_its_history() -> None:
    """A second session opening on the same camera must not rewrite counted tracks.

    Overwriting a COUNTED_INSIDE track with a ghost would also wipe its FS-304
    committed set, so the same sack could be counted a second time on any later
    re-entry.
    """
    h = Harness()
    drive_to_counted(h)
    counted_state = h.state(1)

    assert h.fsm.adopt_preexisting({1: "Vehicle A"}, ts=99.0) == []
    assert h.state(1) == counted_state


def test_adopting_an_empty_bed_adopts_nothing() -> None:
    h = Harness()
    assert h.fsm.adopt_preexisting({}, ts=0.0) == []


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


def test_ghost_loss_retains_ghost_identity() -> None:
    # A DELETED ghost is rebuilt as a fresh normal track on re-identification
    # and then counted — a phantom +1 for pre-existing cargo. It must be
    # retained as LOST_FROM_GHOST_* instead (FS-404).
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(30):
        h.step([])
    assert h.state(9) == "LOST_FROM_GHOST_INSIDE"
    assert h.alerts == [] and h.notes == []


def test_reidentified_ghost_is_never_counted() -> None:
    # The regression the blocker described: ghost occluded by cargo for longer
    # than track_buffer, then seen again still sitting in the bed.
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(30):  # 3 s of occlusion
        h.step([])
    assert h.state(9) == "LOST_FROM_GHOST_INSIDE"
    for _ in range(40):  # re-detected, dwelling well past t_confirm_in
        h.step([sack(9, IN_A)])
    assert h.loads() == []
    assert h.state(9) == GHOST_INSIDE


def test_register_ghost_refuses_to_clobber_a_live_track() -> None:
    h = Harness()
    drive_to_counted(h, track_id=1)
    assert h.fsm.register_ghost(1, "Vehicle A", ts=h.t) is False
    assert h.state(1) == COUNTED_INSIDE  # history intact
    assert h.fsm.register_ghost(77, "Vehicle A", ts=h.t) is True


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


def test_degenerate_owner_zone_is_not_evidence_of_exit() -> None:
    # A vehicle whose zone collapses this frame tells us NOTHING about the
    # sack; reading it as an exit would commit −1 on a detection dropout.
    h = Harness()
    drive_to_counted(h)
    degenerate = [VehicleZone(vehicle_key="Vehicle A", zone=DEGENERATE)]
    for _ in range(5):
        h.step([sack(1, IN_A)], degenerate)
    assert h.state(1) == COUNTED_INSIDE
    assert h.removes() == []


def test_missing_owner_zone_freezes_instead_of_removing() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(5):  # Vehicle A not detected for half a second
        h.step([sack(1, IN_A)], [vb()])
    assert h.state(1) == COUNTED_INSIDE  # count stands, no guess either way
    assert h.removes() == []
    h.step([sack(1, IN_A)], [va()])  # vehicle detected again
    assert h.state(1) == COUNTED_INSIDE
    assert len(h.events) == 1


def test_vehicle_dropout_never_removes_multiple_counted_sacks() -> None:
    # The blocker scenario: three counted sacks, vehicle bbox missed for 2 s.
    h = Harness()
    spots = [(120.0, 120.0), (150.0, 180.0), (185.0, 130.0)]
    starts = [(30.0, 30.0), (50.0, 60.0), (70.0, 40.0)]
    h.step([sack(i + 1, start) for i, start in enumerate(starts)])
    for _ in range(20):
        h.step([sack(i + 1, spots[i]) for i in range(3)])
    assert len(h.loads()) == 3
    for _ in range(20):  # 2 s with no vehicle detection at all
        h.step([sack(i + 1, spots[i]) for i in range(3)], [])
    assert h.removes() == []


def test_prolonged_unobservable_zone_raises_uncertain_exit() -> None:
    # Freezing is not silence: if the vehicle stays unobservable beyond
    # track_buffer the operator is told the count is unverified.
    h = Harness()
    drive_to_counted(h)
    for _ in range(40):  # 4 s > track_buffer
        h.step([sack(1, IN_A)], [])
    assert "UNCERTAIN_EXIT" in h.alert_codes()
    assert h.removes() == []
    assert h.state(1) == COUNTED_INSIDE


def test_exit_requires_the_owner_zone_to_be_observable() -> None:
    h = Harness()
    drive_to_counted(h)
    # Sack is outside, but the owner vehicle is not detected: the removal
    # cannot be verified, so it must not commit.
    for _ in range(17):
        h.step([sack(1, OUT)], [vb()])
    assert h.removes() == []
    # With the vehicle observable again, the exit completes normally.
    for _ in range(17):
        h.step([sack(1, OUT)], [va()])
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


# ── Threshold boundaries (mutation-resistant: each pins an exact edge) ─────


def test_dwell_boundary_is_inclusive_at_t_confirm_in() -> None:
    # AC1: the commit happens at exactly t_confirm_in, not one frame later.
    h = Harness(FsmParams(t_confirm_in_s=1.0))
    h.step([sack(1, OUT)])
    h.step([sack(1, IN_A)])  # CROSSING, dwell 0
    for _ in range(9):  # dwell 0.9
        h.step([sack(1, IN_A)])
    assert h.loads() == []
    h.step([sack(1, IN_A)])  # dwell exactly 1.0 → commit
    assert len(h.loads()) == 1


def test_confidence_exactly_at_commit_threshold_counts() -> None:
    # AC8's band is half-open [conf_display, conf_commit): AT conf_commit the
    # event MUST commit, so the boundary cannot be flipped to <=.
    h = Harness()
    h.step([sack(1, OUT, conf=0.65)])
    for _ in range(20):
        h.step([sack(1, IN_A, conf=0.65)])
    assert len(h.loads()) == 1
    assert h.alerts == []


def test_confidence_just_below_commit_threshold_does_not_count() -> None:
    h = Harness()
    h.step([sack(1, OUT, conf=0.6499)])
    for _ in range(20):
        h.step([sack(1, IN_A, conf=0.6499)])
    assert h.loads() == []
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]


def test_iou_exactly_at_ambiguity_threshold_is_not_ambiguous() -> None:
    # FS-303 says IoU > 0.6; at exactly 0.6 counting proceeds. Two 20x20 boxes
    # sharing 15 px of width have IoU 300/(400+400-300) = 0.6 exactly.
    h = Harness()
    a = (140.0, 140.0, 160.0, 160.0)
    b = (145.0, 140.0, 165.0, 160.0)
    assert abs(_iou_of(a, b) - 0.6) < 1e-9
    h.step([sack_bbox(1, a), sack_bbox(2, b)])
    # Both boxes travel together (a pure translation, so their mutual IoU stays exactly 0.6)
    # to satisfy the moving-only rule; they stay inside ZONE_A (100-200). The thing under
    # test is the ambiguity threshold, not stillness — two objects at IoU 0.6 are not the
    # same object and both count.
    for i in range(1, 21):
        dx = float(i)
        h.step(
            [
                sack_bbox(1, (a[0] + dx, a[1], a[2] + dx, a[3])),
                sack_bbox(2, (b[0] + dx, b[1], b[2] + dx, b[3])),
            ]
        )
    assert len(h.loads()) == 2
    assert h.alerts == []


def test_track_buffer_boundary_for_loss() -> None:
    # FS-302: loss is declared only AFTER track_buffer has been exceeded.
    h = Harness(FsmParams(track_buffer_s=1.0))
    h.step([sack(1, IN_A)])
    for _ in range(10):  # exactly 1.0 s absent — not yet lost
        h.step([])
    assert h.alerts == []
    h.step([])  # 1.1 s — now lost
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]


def test_repeated_sub_dwell_touches_never_accumulate_into_a_count() -> None:
    # BR-04's real content: five separate half-second touches are still zero.
    h = Harness()
    for _ in range(5):
        h.step([sack(1, OUT)])
        for _ in range(5):  # 0.5 s inside
            h.step([sack(1, IN_A)])
    assert h.loads() == []


def test_dwell_resumes_after_ambiguity_clears_within_buffer() -> None:
    # AC9's second half: 1.0 s clean + 1.0 s ambiguity + 0.5 s clean = commit,
    # because only real presence counts and none of it was forfeited.
    h = Harness()
    h.step([sack(1, OUT), sack(2, (60.0, 50.0))])
    for _ in range(10):  # 1.0 s clean dwell
        h.step([sack(1, IN_A), sack(2, OUT)])
    for _ in range(10):  # 1.0 s ambiguity (< track_buffer 2.5 s)
        h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, (141, 141, 161, 161))])
    assert h.loads() == []
    for _ in range(6):  # clean again — total real dwell reaches 1.5 s
        h.step([sack(1, IN_A), sack(2, OUT)])
    assert len(h.loads()) == 1


# ── An absence is never credited as presence (blocker 2) ───────────────────


def test_absence_is_not_credited_as_dwell() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    h.step([sack(1, IN_A)])  # CROSSING
    h.step([sack(1, IN_A)])  # INSIDE_PENDING, ~0.1 s dwell
    for _ in range(40):  # 4 s absent → lost + uncertainty
        h.step([])
    assert h.alert_codes() == ["UNCERTAIN_CROSSING"]
    h.step([sack(1, IN_A)])  # one re-identified frame must NOT commit
    assert h.loads() == []
    for _ in range(16):  # it has to re-earn the full dwell
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 1


def test_long_gap_between_frames_cannot_buy_a_removal() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(5):
        h.step([sack(1, OUT)])  # EXIT_PENDING with ~0.4 s
    h.step([sack(1, OUT)], dt=10.0)  # a 10 s jump must not complete the exit
    assert h.removes() == []


# ── Failed durable commits can be retried (major 6) ───────────────────────


def test_rollback_allows_a_failed_commit_to_be_re_earned() -> None:
    h = Harness()
    drive_to_counted(h)
    event = h.loads()[0]
    h.fsm.rollback(event)  # the durable write failed
    assert h.state(1) == INSIDE_PENDING
    for _ in range(17):
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 2  # emitted again, so nothing is silently lost


def test_rollback_of_an_unknown_track_is_a_noop() -> None:
    h = Harness()
    h.fsm.rollback(
        FsmEvent(kind="LOAD", track_id=999, vehicle_key="Vehicle A", ts=0.0, confidence=0.9)
    )


def test_rollback_of_a_removal_returns_to_exit_pending() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(17):
        h.step([sack(1, OUT)])
    removal = h.removes()[0]
    h.fsm.rollback(removal)
    assert h.state(1) == EXIT_PENDING
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 2


# ── Reload suppression is visible, not silent (major 4) ────────────────────


def test_suppressed_reload_emits_a_note() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 1
    for _ in range(20):  # physically reloaded under the same track id
        h.step([sack(1, IN_A)])
    assert len(h.loads()) == 1  # FS-304 suppression, per spec
    assert "RELOAD_SUPPRESSED" in [n.kind for n in h.notes]  # but never silent


# ── Alert flooding (major 7) ───────────────────────────────────────────────


def test_flickering_ambiguity_does_not_flood_alerts() -> None:
    # 3 s of IoU oscillating across the threshold used to raise ~28 alerts.
    h = Harness()
    close = (141.0, 141.0, 161.0, 161.0)
    far = (200.0, 141.0, 220.0, 161.0)
    h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, far)])
    for index in range(30):
        second = close if index % 2 == 0 else far
        h.step([sack_bbox(1, (140, 140, 160, 160)), sack_bbox(2, second)])
    assert h.alert_codes().count("UNCERTAIN_CROSSING") <= 2


# ── Input validation at the choke point (minor 10) ─────────────────────────


def test_non_monotonic_timestamp_is_rejected() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    with pytest.raises(ValueError, match="non-decreasing"):
        h.fsm.step(FrameInput(ts=h.t - 5.0, sacks=[], vehicles=[va()]))


def test_duplicate_vehicle_keys_are_rejected() -> None:
    h = Harness()
    with pytest.raises(ValueError, match="duplicate vehicle keys"):
        h.fsm.step(FrameInput(ts=1.0, sacks=[], vehicles=[va(), va()]))


def test_sub_display_confidence_is_rejected() -> None:
    h = Harness()
    with pytest.raises(ValueError, match="conf_display"):
        h.fsm.step(FrameInput(ts=1.0, sacks=[sack(1, IN_A, conf=0.05)], vehicles=[va()]))


# ── Unreachable-state guards are real, not coverage filler (minor 9) ──────


def test_unknown_track_state_raises_instead_of_being_reinterpreted() -> None:
    h = Harness()
    h.step([sack(1, OUT)])
    h.fsm.tracks[1].state = "SOMETHING_NEW"
    with pytest.raises(AssertionError, match="unreachable track state"):
        h.step([sack(1, IN_A)])


def test_unknown_ghost_state_raises() -> None:
    h = Harness()
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.fsm.tracks[9].state = "GHOST_SOMETHING"
    with pytest.raises(AssertionError, match="unreachable ghost state"):
        h.step([sack(9, IN_A)])


# ── Track table is bounded (minor 11) ─────────────────────────────────────


def test_lost_tracks_are_evicted_after_the_retention_horizon() -> None:
    h = Harness(FsmParams(lost_retention_s=10.0))
    h.step([sack(1, IN_A)])
    for _ in range(30):
        h.step([])
    assert h.state(1) == "LOST_FROM_CROSSING"
    h.step([], dt=11.0)
    assert 1 not in h.fsm.states()


def _iou_of(a, b) -> float:
    from app.vision.geometry import iou

    return iou(a, b)


def test_owner_zone_vanishing_mid_exit_freezes_the_removal() -> None:
    # EXIT_PENDING with the owner vehicle observable, then the vehicle is
    # missed: the countdown must freeze rather than complete on no evidence.
    h = Harness()
    drive_to_counted(h)
    for _ in range(5):  # exit begins with the vehicle visible
        h.step([sack(1, OUT)], [va()])
    assert h.state(1) == EXIT_PENDING
    for _ in range(20):  # vehicle no longer detected
        h.step([sack(1, OUT)], [vb()])
    assert h.removes() == []
    assert h.state(1) == EXIT_PENDING


# ── Round-2 regressions: the fixes must not create new silent paths ────────


def test_dwell_credit_scales_with_the_sampling_rate() -> None:
    # An absolute credit cap inflates dwell once the pipeline sheds to a lower
    # fps, so short visits stop counting exactly when the system is degraded.
    def time_to_commit(fps: float) -> float:
        interval = 1.0 / fps
        params = FsmParams(nominal_interval_s=interval, t_confirm_in_s=1.5)
        h = Harness(params)
        h.step([sack(1, OUT)], dt=interval)
        for _ in range(200):
            h.step([sack(1, IN_A)], dt=interval)
            if h.loads():
                return h.loads()[0].ts
        raise AssertionError(f"never committed at {fps} fps")

    at_12 = time_to_commit(12.0)
    at_2 = time_to_commit(2.0)
    assert at_12 < 1.7
    # At 2 fps the irreducible floor is one entry frame plus t_confirm_in
    # rounded up to a frame boundary = 2.5 s. An absolute 0.25 s cap gave 3.5 s,
    # i.e. it silently added a whole second of required presence.
    assert at_2 <= 2.5


def test_absence_guard_still_holds_at_the_nominal_rate() -> None:
    h = Harness(FsmParams(nominal_interval_s=1.0 / 12))
    h.step([sack(1, OUT)])
    h.step([sack(1, IN_A)])
    h.step([sack(1, IN_A)])
    h.step([sack(1, IN_A)], dt=4.0)  # a 4 s stall must buy nothing
    assert h.loads() == []


def test_prolonged_dropout_alerts_once_not_once_per_cooldown() -> None:
    # 30 counted sacks × a 5-minute vehicle-detector outage used to produce
    # 1800 clip-bearing alerts (hours of burned-in video).
    h = Harness()
    drive_to_counted(h)
    for _ in range(600):  # 60 s of dropout
        h.step([sack(1, IN_A)], [])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    assert h.removes() == []


def test_freeze_alert_rearms_after_the_vehicle_returns() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(40):
        h.step([sack(1, IN_A)], [])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(5):  # vehicle observable again — episode over
        h.step([sack(1, IN_A)], [va()])
    for _ in range(40):  # a NEW outage is a new episode
        h.step([sack(1, IN_A)], [])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 2


def test_forfeited_dwell_is_always_recorded_even_when_the_alert_is_cooled() -> None:
    # A second, distinct ambiguity episode inside the cooldown still destroys
    # accumulated presence; the RECORD must not be suppressed with the alert,
    # or a miscount can land outside every flagged period (BR-16, M3).
    h = Harness()
    close_a = (140.0, 140.0, 160.0, 160.0)
    close_b = (141.0, 141.0, 161.0, 161.0)
    h.step([sack_bbox(1, close_a), sack(2, OUT)])
    for _ in range(4):  # episode 1 → alert
        h.step([sack_bbox(1, close_a), sack_bbox(2, close_b)])

    def alerts_for_track_one() -> int:
        return len([a for a in h.alerts if a.track_id == 1])

    assert alerts_for_track_one() == 1
    for _ in range(8):  # clears, banks real dwell
        h.step([sack_bbox(1, close_a), sack(2, OUT)])
    for _ in range(30):  # episode 2, inside the cooldown, > track_buffer
        h.step([sack_bbox(1, close_a), sack_bbox(2, close_b)])
    assert alerts_for_track_one() == 1  # alert cooled down
    assert "DWELL_FORFEITED" in [n.kind for n in h.notes]  # but recorded


def test_ghosts_are_never_evicted_by_the_retention_clock() -> None:
    # An evicted ghost is rebuilt as a normal track and counted — the phantom
    # the blocker fix exists to prevent, returning on a 30-minute clock.
    h = Harness(FsmParams(lost_retention_s=5.0))
    h.fsm.register_ghost(9, "Vehicle A", ts=0.0)
    h.step([sack(9, IN_A)])
    for _ in range(30):
        h.step([])
    h.step([], dt=10.0)  # well past lost_retention_s
    assert 9 in h.fsm.states()
    for _ in range(40):
        h.step([sack(9, IN_A)])
    assert h.loads() == []


def test_second_removal_suppression_is_recorded() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(17):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 1
    for _ in range(20):  # back in, then out again under the same track id
        h.step([sack(1, IN_A)])
    for _ in range(20):
        h.step([sack(1, OUT)])
    assert len(h.removes()) == 1
    assert "REMOVAL_SUPPRESSED" in [n.kind for n in h.notes]


def test_rollback_reports_whether_it_could_act() -> None:
    h = Harness()
    drive_to_counted(h)
    event = h.loads()[0]
    assert h.fsm.rollback(event) is True
    assert h.fsm.rollback(event) is False  # already rolled back
    unknown = FsmEvent(kind="LOAD", track_id=4242, vehicle_key="Vehicle A", ts=0.0, confidence=0.9)
    assert h.fsm.rollback(unknown) is False  # durably lost, engine has no memory


# ── Test-strength fixes the reviewer's mutation set exposed ────────────────


def test_loss_boundary_with_exact_arithmetic_timestamps() -> None:
    # Float accumulation made the previous version's "exactly 1.0 s" frame land
    # at 0.9999999999999999, so the comparison edge was never pinned.
    params = FsmParams(track_buffer_s=1.0)
    fsm = CountingFsm(params)
    fsm.step(FrameInput(ts=0.0, sacks=[sack(1, IN_A)], vehicles=[va()]))
    at_exact = fsm.step(FrameInput(ts=1.0, sacks=[], vehicles=[va()]))
    assert at_exact.alerts == []  # AT the buffer: not yet lost
    beyond = fsm.step(FrameInput(ts=1.0000001, sacks=[], vehicles=[va()]))
    assert [a.code for a in beyond.alerts] == ["UNCERTAIN_CROSSING"]


def test_degenerate_zone_guard_is_exercised_with_the_sack_elsewhere() -> None:
    # DEGENERATE = Box(150,150,150,150) CONTAINS (150,150), so a sack at IN_A
    # passed this test even without the is_degenerate() guard.
    h = Harness()
    drive_to_counted(h)
    degenerate = [VehicleZone(vehicle_key="Vehicle A", zone=DEGENERATE)]
    for _ in range(5):
        h.step([sack(1, (120.0, 120.0))], degenerate)
    assert h.removes() == []
    assert h.state(1) == COUNTED_INSIDE


def test_lost_resume_resets_a_large_pre_loss_dwell() -> None:
    # With only a 0.1 s pre-loss dwell the credit clamp alone would pass; a
    # 1.4 s pre-loss dwell proves the reset itself is load-bearing.
    h = Harness()
    h.step([sack(1, OUT)])
    for _ in range(15):  # ~1.4 s of real dwell
        h.step([sack(1, IN_A)])
    assert h.loads() == []
    for _ in range(30):  # lost
        h.step([])
    h.step([sack(1, IN_A)])  # re-identified: must NOT commit
    assert h.loads() == []


def test_hysteresis_alone_prevents_flapping_with_no_cooldown() -> None:
    # Isolate hysteresis from the cooldown: 20x20 boxes offset by dx have
    # IoU = (20-dx)/(20+dx), so dx=4 gives 0.667 (above iou_ambig 0.6, enters)
    # and dx=6 gives 0.538 — below the entry threshold but ABOVE the 0.5 exit
    # mark, which is exactly the flicker hysteresis exists to absorb.
    h = Harness(FsmParams(alert_cooldown_s=0.0))
    a = (140.0, 140.0, 160.0, 160.0)
    over = (144.0, 140.0, 164.0, 160.0)
    under = (146.0, 140.0, 166.0, 160.0)
    h.step([sack_bbox(1, a), sack_bbox(2, over)])
    for index in range(30):
        h.step([sack_bbox(1, a), sack_bbox(2, over if index % 2 == 0 else under)])
    # Without hysteresis this is a new episode every other frame (15 alerts).
    assert len([alert for alert in h.alerts if alert.track_id == 1]) <= 2


def test_occlusion_becomes_ambiguous_only_past_occl_secs() -> None:
    # FS-303 says "> 3 s". The implementation uses >=, i.e. it becomes
    # ambiguous AT the threshold — the safer side (it pauses the dwell one
    # frame sooner rather than counting through). Pinned here so the choice
    # cannot drift silently either way.
    params = FsmParams(occl_secs=1.0, occl_frac=0.5, alert_cooldown_s=0.0)
    fsm = CountingFsm(params)
    fsm.step(FrameInput(ts=0.0, sacks=[sack(1, IN_A)], vehicles=[va(occl=0.8)]))
    just_before = fsm.step(FrameInput(ts=0.999, sacks=[sack(1, IN_A)], vehicles=[va(occl=0.8)]))
    assert just_before.alerts == [], "not yet sustained: must not be ambiguous"
    at_threshold = fsm.step(FrameInput(ts=1.0, sacks=[sack(1, IN_A)], vehicles=[va(occl=0.8)]))
    assert [a.code for a in at_threshold.alerts] == ["UNCERTAIN_CROSSING"]


def test_params_are_built_from_configuration() -> None:
    # TDD §13: every threshold must be tunable from config.yaml without a code
    # change, so the repo's own config has to produce working params.
    from app.core.settings import DEFAULT_CONFIG_PATH, load_settings

    settings = load_settings(DEFAULT_CONFIG_PATH)
    params = FsmParams.from_config(settings.fsm, settings.pipeline)
    assert params.t_confirm_in_s == settings.fsm.t_confirm_in_s
    assert params.conf_commit == settings.pipeline.conf_commit
    assert params.nominal_interval_s == 1.0 / settings.pipeline.fps
    assert params.max_dwell_credit_s == (
        settings.fsm.max_dwell_credit_frames / settings.pipeline.fps
    )
    assert params.lost_retention_s == settings.fsm.lost_retention_s
    # And the engine runs on them.
    fsm = CountingFsm(params)
    fsm.step(FrameInput(ts=0.0, sacks=[], vehicles=[va()]))


def test_config_mapping_is_asserted_not_coincidence() -> None:
    # The repo config happens to be 12 fps, so comparing against it would pass
    # even if from_config hardcoded 1/12. Use synthetic values instead.
    class Fsm:
        t_confirm_in_s = 2.0
        t_confirm_out_s = 3.0
        track_buffer_s = 4.0
        iou_ambig = 0.7
        occl_frac = 0.4
        occl_secs = 2.0
        max_dwell_credit_frames = 3.0
        iou_ambig_exit_margin = 0.2
        alert_cooldown_s = 9.0
        lost_retention_s = 60.0
        ghost_footprint_iou = 0.42
        exit_continuity_iou = 0.31

    class Pipeline:
        fps = 5
        conf_display = 0.3
        conf_commit = 0.55
        max_sack_bed_width_frac = 0.62

    params = FsmParams.from_config(Fsm(), Pipeline())
    assert params.nominal_interval_s == pytest.approx(0.2)
    assert params.max_dwell_credit_s == pytest.approx(0.6)
    assert params.t_confirm_in_s == 2.0 and params.t_confirm_out_s == 3.0
    assert params.conf_commit == 0.55 and params.conf_display == 0.3
    assert params.iou_ambig == 0.7 and params.iou_ambig_exit_margin == 0.2
    assert params.alert_cooldown_s == 9.0 and params.lost_retention_s == 60.0
    assert params.ghost_footprint_iou == 0.42
    assert params.exit_continuity_iou == 0.31
    assert params.max_sack_bed_width_frac == 0.62


def test_nominal_interval_can_be_updated_when_the_sampler_sheds() -> None:
    # The clamp must follow the ACTUAL rate: a stale value re-inflates dwell.
    h = Harness(FsmParams(nominal_interval_s=1.0 / 12, t_confirm_in_s=1.5))
    h.fsm.set_nominal_interval(0.5)  # the sampler shed to 2 fps
    assert h.fsm.params.max_dwell_credit_s == pytest.approx(1.5)
    h.step([sack(1, OUT)], dt=0.5)
    for _ in range(4):  # 4 frames x 0.5 s of presence after the entry frame
        h.step([sack(1, IN_A)], dt=0.5)
    assert len(h.loads()) == 1  # counted at the quantization floor, not later


def test_nominal_interval_rejects_nonsense() -> None:
    h = Harness()
    for bad in (0.0, -1.0):
        with pytest.raises(ValueError, match="must be positive"):
            h.fsm.set_nominal_interval(bad)


def test_freeze_latch_rearms_after_a_track_loss() -> None:
    # The latch cleared on the vehicle's return but NOT on a track loss, so a
    # second unverified-exit episode went unflagged.
    h = Harness()
    drive_to_counted(h)
    for _ in range(40):  # vehicle undetected -> first UNCERTAIN_EXIT
        h.step([sack(1, IN_A)], [])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(30):  # the sack is lost too
        h.step([], [])
    for _ in range(80):  # re-identified, vehicle STILL undetected
        h.step([sack(1, IN_A)], [])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 2


class TestResetTimeline:
    """A clock discontinuity clears the monotonicity bound and nothing else.

    Covered in the gated suite because it is a counting-core decision: dropping
    track state here would forget which sacks are already inside a vehicle and
    which have already been committed, so the next frame would re-count them.
    """

    def test_the_bound_is_cleared_but_track_state_survives(self) -> None:
        fsm = CountingFsm(FsmParams())
        zone = VehicleZone(vehicle_key="v1", zone=Box(100.0, 100.0, 300.0, 200.0))
        for step in range(6):
            fsm.step(
                FrameInput(
                    ts=100.0 + step * 0.25,
                    sacks=[
                        SackObservation(
                            track_id=1, bbox=(180.0, 130.0, 220.0, 170.0), confidence=0.9
                        )
                    ],
                    vehicles=[zone],
                )
            )
        before = dict(fsm.tracks)
        assert before, "the track must exist for this test to mean anything"

        fsm.reset_timeline()

        assert fsm.tracks.keys() == before.keys(), "a clock jump is not evidence of exit"
        assert fsm._last_step_ts is None  # noqa: SLF001

    def test_a_step_after_reset_is_accepted_however_far_the_clock_moved(self) -> None:
        """The point of clearing the bound: the next frame must not be rejected as
        out of order, which would stop this camera counting permanently."""
        fsm = CountingFsm(FsmParams())
        zone = VehicleZone(vehicle_key="v1", zone=Box(100.0, 100.0, 300.0, 200.0))
        fsm.step(FrameInput(ts=5_000.0, sacks=[], vehicles=[zone]))
        fsm.reset_timeline()

        # A timestamp far in the past — exactly what an NTP step backwards produces.
        result = fsm.step(FrameInput(ts=10.0, sacks=[], vehicles=[zone]))

        assert result is not None
        assert fsm._last_step_ts == 10.0  # noqa: SLF001

    def test_reset_on_a_fresh_fsm_is_harmless(self) -> None:
        fsm = CountingFsm(FsmParams())
        fsm.reset_timeline()
        assert fsm._last_step_ts is None  # noqa: SLF001
        assert fsm.tracks == {}


class TestASackCountsWithoutSettling:
    """SAC-55: at the deployed frame rate a sack must not have to sit still to count.

    `t_confirm_in_s` was 1.5 s, chosen against the configured 12 fps where it is 18
    frames of evidence. On the CPU-only deployment the real analysed rate is ~1.8 fps,
    so 1.5 s was barely three frames — and a sack thrown onto a pile is usually
    distinguishable for one or two before it merges into the stack behind it. Detected,
    tracked, never counted: the operator's report was "it detects but the count does not
    move".

    The dwell is denominated in FRAMES from `nominal_interval_s`, so what matters is the
    behaviour at each rate, not the number in the file. Both directions are asserted: it
    must count on the evidence a slow camera can offer, and it must NOT collapse to
    "count on first sight" on hardware that can actually see.
    """

    @staticmethod
    def _params(interval_s: float) -> FsmParams:
        from dataclasses import replace

        from app.core.settings import load_settings

        settings = load_settings()
        shipped = FsmParams.from_config(settings.fsm, settings.pipeline)
        return replace(shipped, nominal_interval_s=interval_s)

    def test_two_frames_inside_count_at_the_deployed_rate(self) -> None:
        """~1.8 fps is a 0.55 s interval: one frame entering, one inside."""
        interval = 0.55
        h = Harness(self._params(interval))
        h.step([sack(1, OUT)], dt=interval)
        h.step([sack(1, IN_A)], dt=interval)
        h.step([sack(1, IN_A)], dt=interval)
        assert h.loads(), (
            "a sack seen inside for two frames at 1.8 fps did not count — the defect "
            "the operator reported as 'it detects but the count does not move'"
        )

    def test_a_fast_camera_still_wants_more_than_one_frame(self) -> None:
        """The relaxation must not become count-on-first-sight where frames are cheap.
        At 12 fps the same 0.5 s is six frames of real evidence."""
        interval = 1 / 12
        h = Harness(self._params(interval))
        h.step([sack(1, OUT)], dt=interval)
        h.step([sack(1, IN_A)], dt=interval)
        assert not h.loads(), "one frame at 12 fps counted — the dwell has collapsed"

    def test_a_single_touch_still_does_not_count_at_either_rate(self) -> None:
        """The property that keeps this honest: something that appears inside for one
        frame and leaves is not a load, however slow the camera."""
        for interval in (0.55, 1 / 12):
            h = Harness(self._params(interval))
            h.step([sack(1, OUT)], dt=interval)
            h.step([sack(1, IN_A)], dt=interval)
            h.step([sack(1, OUT)], dt=interval)
            h.step([sack(1, OUT)], dt=interval)
            assert not h.loads(), f"a one-frame touch counted at interval {interval}"


# ── The exit whose box jumped: flagged, and not blocked ────────────────────
#
# Measured on the owner's clip 1. A sack counted at t=35.3 s had its id jump at t=41.26
# from a box centred (218,161) to one centred (315,210) — the NEXT sack, still being
# carried up outside the bed, zero overlap, one frame apart. The engine read that as the
# counted sack leaving and booked −1 at t=42.8, and FS-304 then refused the second
# sack's +1 as a duplicate. LOAD stayed right at 9; NET came out 8 against a true 9.
#
# The rule below flags that −1 and lets it stand. Blocking it was implemented and
# measured first: it fixes clip 1's NET exactly, and it rests on an overlap distribution
# taken on the UPLOAD path at 12 fps while the deployed live path analyses at about 1.8,
# where a genuine exit can legitimately have no overlap between looks — and neither clip
# contains one genuine removal to check that against. See `_flag_exit_discontinuity`.


def test_a_jumped_exit_is_flagged_and_the_count_still_stands() -> None:
    h = Harness()
    drive_to_counted(h)
    for _ in range(20):
        h.step([sack(1, OUT)])  # a teleport: 5 box-diagonals in one frame
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    assert len(h.removes()) == 1, "flagged, not blocked"


def test_a_continuous_exit_is_not_flagged() -> None:
    h = Harness()
    drive_to_counted(h)
    out = walk_out(h)
    for _ in range(20):
        h.step([sack(1, out)])
    assert h.alert_codes() == []
    assert len(h.removes()) == 1


#: Two more points in no zone, far from each other and from OUT, so a box moving
#: between them has zero overlap with where it just was.
OUT_FAR = (50.0, 250.0)
OUT_FARTHER = (330.0, 250.0)


def test_the_flag_is_raised_once_per_episode_not_once_per_cooldown() -> None:
    """One clip-bearing alert per EPISODE, the same promise `exit_frozen_alerted`
    makes. An id that bounces between objects raises a fresh alert — and a fresh
    evidence clip — every cooldown without the latch, for one unresolved doubt.

    `t_confirm_out_s` is set past the run so the episode cannot end by the removal
    completing; the point under test is what happens while it is still open.
    """
    h = Harness(FsmParams(t_confirm_out_s=1000.0))
    drive_to_counted(h)
    for _ in range(40):  # 12 s of bouncing, well past alert_cooldown_s = 5
        h.step([sack(1, OUT)])
        h.step([sack(1, OUT_FAR)])
        h.step([sack(1, OUT_FARTHER)])
    assert h.removes() == []
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1


def test_an_exit_at_exactly_the_continuity_threshold_is_not_flagged() -> None:
    """The boundary, pinned with geometry rather than a round number: the small box is
    wholly inside the large one and a fifth of its area, so the overlap is exactly
    0.2 — and its CENTRE is above the zone, which is what makes it an exit at all.

    Run at a threshold of 0.2 rather than the shipped 0.01, because it is the comparison
    that is under test and not the default. What the default is, and why it is not 0.2,
    is `test_a_fast_but_continuous_exit_is_not_flagged` below."""
    h = Harness(FsmParams(exit_continuity_iou=0.2))
    tall = (140.0, 60.0, 160.0, 160.0)  # centre (150,110): inside ZONE_A
    slice_ = (140.0, 60.0, 160.0, 80.0)  # centre (150,70): outside, 1/5 of the area
    from app.vision.geometry import iou as _iou

    assert _iou(slice_, tall) == pytest.approx(0.2)
    h.step([sack_bbox(1, (40.0, 40.0, 60.0, 60.0))])
    for _ in range(17):
        h.step([sack_bbox(1, tall)])
    assert len(h.loads()) == 1
    h.step([sack_bbox(1, slice_)])
    assert h.alert_codes() == []


def test_the_latch_clears_when_the_sack_is_seen_back_on_the_bed() -> None:
    h = Harness(FsmParams(alert_cooldown_s=0.0))
    drive_to_counted(h)
    h.step([sack(1, OUT)])  # jump out: flagged
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(3):
        h.step([sack(1, IN_A)])  # back on the bed: the latch clears
    for _ in range(20):
        h.step([sack(1, OUT)])  # a second jump must be flagged again
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 2


def test_the_latch_clears_when_the_sack_is_loaded_again() -> None:
    """The route that carried a stale latch. A −1 completes, the same sack is put back
    on and earns a fresh +1, and then leaves again on a jumped box: that second removal
    is a new doubt and has to be flagged as one."""
    h = Harness(FsmParams(alert_cooldown_s=0.0))
    drive_to_counted(h)
    for _ in range(20):
        h.step([sack(1, OUT)])  # flagged, and the −1 completes
    assert len(h.removes()) == 1
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(17):
        h.step([sack(1, IN_B)], vehicles=[vb()])  # re-loaded onto another vehicle
    assert len(h.loads()) == 2
    for _ in range(20):
        h.step([sack(1, OUT)], vehicles=[vb()])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 2


def test_the_latch_clears_after_a_track_loss() -> None:
    """A re-identification is the tracker vouching for the identity again, and the
    dwell is re-earned from zero — so the next jump is a new episode."""
    h = Harness(FsmParams(alert_cooldown_s=0.0))
    drive_to_counted(h)
    h.step([sack(1, OUT)])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 1
    for _ in range(30):
        h.step([])  # lost from EXIT_PENDING (raises its own UNCERTAIN_EXIT)
    assert h.state(1) == "LOST_FROM_EXIT_PENDING"
    # Re-identified while still OUTSIDE, and somewhere else again. Coming back INSIDE
    # would clear the latch by the other route and prove nothing about this one.
    h.step([sack(1, OUT_FAR)])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 3


def test_the_alert_cooldown_still_applies_to_the_flag() -> None:
    """A clip-bearing alert per track per cooldown, like every other one. The doubt is
    latched either way, so a cooled-down flag is silent rather than deferred."""
    h = Harness(FsmParams(alert_cooldown_s=100.0))
    drive_to_counted(h)
    h.step([sack(1, IN_A, conf=0.5)])
    for _ in range(14):
        h.step([sack(1, IN_A)])
    h.fsm.tracks[1].last_alert_ts = h.t  # something alerted just now
    for _ in range(20):
        h.step([sack(1, OUT)])
    assert h.alert_codes().count("UNCERTAIN_EXIT") == 0
    assert h.fsm.tracks[1].exit_unverified is True


def test_zero_disables_the_flag() -> None:
    h = Harness(FsmParams(exit_continuity_iou=0.0))
    drive_to_counted(h)
    for _ in range(20):
        h.step([sack(1, OUT)])
    assert h.alert_codes() == []
    assert len(h.removes()) == 1


def test_the_flag_names_the_overlap_it_measured() -> None:
    """A reviewer opening the alert has to be able to tell this apart from the two
    other things that raise UNCERTAIN_EXIT."""
    h = Harness()
    drive_to_counted(h)
    h.step([sack(1, OUT)])
    detail = h.alerts[0].detail
    assert "jumping" in detail and "0.00" in detail


def test_the_config_default_enables_the_flag() -> None:
    from app.core.settings import load_settings

    assert load_settings().fsm.exit_continuity_iou > 0.0


# ── A box too wide to be one sack, on a bed somebody measured ──────────────
#
# Measured on the owner's two cameras: the boxes that counted CORRECTLY span 0.23-0.36
# (clip 1) and 0.47-0.65 (clip 2) of the operator's traced bed at the frame they commit
# on, while the standing pile spans 0.85-1.00 and the widest tracked box ever seen inside
# clip 2's bed spans 1.043. Two of clip 2's wrong counts were the pile boxed as one sack.
#
# The rule applies to a TRACED bed and to nothing else, so every test here has to say so
# — `traced_a()` rather than `va()`. That is the point: the default FS-306 zone is 0.9 x
# a detected truck box, and a rule that declines counts is not allowed a denominator the
# detector chose.
#
# TRACED_A is 100 px wide, so a box's width in pixels IS its percentage of the bed.


def traced_a(occl: float = 0.0) -> VehicleZone:
    """ZONE_A as a bed the operator drew (FS-103), not one derived from a detection."""
    return VehicleZone(vehicle_key="Traced bed", zone=ZONE_A, occlusion_frac=occl, bed_traced=True)


def traced_b() -> VehicleZone:
    """ZONE_B, 120 px wide against ZONE_A's 100, also traced."""
    return VehicleZone(vehicle_key="Traced bed B", zone=ZONE_B, bed_traced=True)


#: 0.85 of TRACED_A: the standing pile. Centre (150,150), inside.
WIDE = (107.5, 140.0, 192.5, 160.0)
#: 0.30 of TRACED_A: one sack. Same centre, so it is the same approach.
NARROW = (135.0, 140.0, 165.0, 160.0)
#: Somewhere in no zone, to break an attempt off.
AWAY = (40.0, 40.0, 60.0, 60.0)


def approach(h: Harness, bbox, *, frames: int, conf: float = 0.9, vehicles=None) -> None:
    """One frame outside, then `frames` frames on this box inside the bed."""
    h.step([sack_bbox(1, AWAY)], vehicles)
    for _ in range(frames):
        h.step([sack_bbox(1, bbox, conf=conf)], vehicles)


def test_a_box_spanning_most_of_the_bed_is_not_counted() -> None:
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=20)
    assert h.loads() == []


def test_the_decline_is_recorded_on_the_session_record() -> None:
    """The note is what an upload keeps: `services/uploads.py` is the only reader of
    `result.notes` in the tree. It names the bed the refusal was measured against,
    because a record that cannot say which truck it is about is not a record."""
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=20)
    assert [(n.kind, n.track_id, n.vehicle_key) for n in h.notes] == [
        ("TOO_WIDE_FOR_ONE_SACK", 1, "Traced bed")
    ]


def test_the_decline_is_also_raised_as_an_alert() -> None:
    """The alert is what a LIVE camera keeps, and nothing else on that path does.

    `camera_worker.py` wires `on_uncertainty` to the alert service and reads
    `result.notes` nowhere; `PipelineResult._trim` then discards them. So a note alone
    would mean a refused +1 on a real camera produced no note, no alert and no log line
    — a rule that removes a sack from an operator's count in silence, on the one path
    that is not a test. The detail names the measurement so a reviewer can tell it from
    the confidence gate's alert, which shares the code.
    """
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=20)
    assert [a.code for a in h.alerts] == ["UNCERTAIN_CROSSING"]
    assert h.alerts[0].vehicle_key == "Traced bed"
    assert "0.85 of the traced bed" in h.alerts[0].detail
    assert "confidence" not in h.alerts[0].detail


def test_the_record_is_once_per_attempt_not_once_per_frame() -> None:
    """The pile sits in the bed for minutes. One record per attempt, like the
    confidence gate, or the review queue fills with the same box."""
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=60)
    assert len(h.notes) == 1
    assert len(h.alerts) == 1


def test_a_second_attempt_leaves_a_second_record() -> None:
    """The latch is per ATTEMPT, and it was never cleared when one ended.

    Two approaches, broken apart by the box leaving the bed. A pile refused on the first
    and a real sack refused on the second are two refusals about two different objects,
    and a record that mentioned only the first would hide the one that cost a count.
    """
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=20)
    assert len(h.notes) == 1
    for _ in range(3):
        h.step([sack_bbox(1, AWAY)])  # out of the bed: the attempt is abandoned
    for _ in range(20):
        h.step([sack_bbox(1, WIDE)])
    assert len(h.notes) == 2
    assert len(h.alerts) == 2


def test_a_box_at_exactly_the_bound_still_counts() -> None:
    """Inclusive at the bound: 80 px of a 100 px bed is 0.80, which is allowed."""
    h = Harness(vehicles=[traced_a()])
    at_bound = (110.0, 140.0, 190.0, 160.0)
    from app.vision.geometry import width_fraction

    assert width_fraction(at_bound, ZONE_A) == pytest.approx(0.80)
    approach(h, at_bound, frames=20)
    assert len(h.loads()) == 1
    assert h.notes == []
    assert h.alerts == []


def test_a_box_that_resolves_into_one_sack_is_counted_after_all() -> None:
    """Declining, not deleting. The pile box sometimes shrinks onto a single sack, and
    that sack has not been counted — refusing it forever would be a lost load. The box
    stays in tracking throughout, which is why the same track can carry a refusal and a
    count minutes apart; clip 2's track 15 does exactly that."""
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=20)
    assert h.loads() == []
    for _ in range(20):
        h.step([sack_bbox(1, NARROW)])
    assert len(h.loads()) == 1


def test_the_retry_has_to_earn_a_fresh_dwell() -> None:
    """A refusal resets the dwell, and the difference is a whole rule.

    Without the reset the dwell stays parked past `t_confirm_in_s`, so the first narrow
    frame after a refusal commits instantly — turning "one sack was in the bed for 1.5 s"
    into "a pile was there for 1.5 s and then a sack appeared". The pile shrinking onto
    one sack for a single frame would count it.
    """
    h = Harness(vehicles=[traced_a()])
    # Exactly to the decision, so the refusal lands on the last frame of the approach and
    # the dwell that follows is the one under test rather than whatever was left over.
    approach(h, WIDE, frames=16)
    assert [n.kind for n in h.notes] == ["TOO_WIDE_FOR_ONE_SACK"], "the refusal just fired"
    for _ in range(14):
        h.step([sack_bbox(1, NARROW)])
    assert h.loads() == [], "1.4 s on a narrow box is not yet 1.5 s of presence"
    h.step([sack_bbox(1, NARROW)])
    assert len(h.loads()) == 1, "the dwell was re-earned from zero, and then it counts"


def test_the_box_judged_is_the_one_this_frame_not_the_one_before() -> None:
    """Which frame's box is on trial, pinned.

    `_step_track` updates `track.last_bbox` at the END of the step, so during the
    decision it still holds the PREVIOUS frame's box. A rule reading that would decide
    about one box and count another: here the dwell is earned on a narrow box and the
    frame the decision lands on is the pile, which is precisely the sequence a sack being
    set down on top of the pile produces.
    """
    h = Harness(vehicles=[traced_a()])
    h.step([sack_bbox(1, AWAY)])
    for _ in range(15):
        h.step([sack_bbox(1, NARROW)])
    assert h.loads() == [], "not yet at the dwell — the decision has not been made"
    h.step([sack_bbox(1, WIDE)])
    assert h.loads() == [], "the decision frame's box is the pile, so nothing counts"
    assert [n.kind for n in h.notes] == ["TOO_WIDE_FOR_ONE_SACK"]


def test_the_rule_is_judged_against_the_traced_bed_not_the_first_zone() -> None:
    """Selected by provenance, never by position in the list.

    The box is inside both zones. It is 0.90 of ZONE_A and 0.75 of the wider ZONE_B, so
    the two answers differ: against A it is refused, against B it counts. Only B is
    traced, and A is first — so "the first zone containing the box" and "the bed somebody
    measured" give opposite verdicts here, and the code has to mean the second.
    """
    from app.vision.geometry import width_fraction

    box = (145.0, 140.0, 235.0, 160.0)  # 90 px, centre (190,150): in ZONE_A and ZONE_B
    assert width_fraction(box, ZONE_A) == pytest.approx(0.90)
    assert width_fraction(box, ZONE_B) == pytest.approx(0.75)
    h = Harness(vehicles=[va(), traced_b()])
    approach(h, box, frames=20, vehicles=[va(), traced_b()])
    assert len(h.loads()) == 1
    assert h.notes == []


def test_a_derived_vehicle_zone_is_never_judged() -> None:
    """The restriction, measured rather than promised.

    Same box, same width, same bound — and no refusal, because this zone is
    `interior_zone(truck_bbox, ...)` and not a bed anybody drew. In that mode the bound
    would mean 0.8 x 0.9 = 0.72 of whatever box the detector put round the truck this
    frame, on footage where nothing was measured. Both config files claimed the rule was
    restricted this way before anything enforced it.
    """
    h = Harness(vehicles=[va()])
    approach(h, WIDE, frames=20)
    assert len(h.loads()) == 1
    assert h.notes == []
    assert h.alerts == []


def test_the_width_check_comes_before_the_confidence_gate() -> None:
    """A box that is both the whole pile and badly detected is reported as the pile.

    They are different objections with different fixes — one is "your bed is traced
    wrong or that is not a sack", the other is "the model is unsure" — and a reviewer
    sent to the second for a case of the first looks at the wrong thing.
    """
    h = Harness(vehicles=[traced_a()])
    approach(h, WIDE, frames=20, conf=0.5)
    assert h.loads() == []
    assert [n.kind for n in h.notes] == ["TOO_WIDE_FOR_ONE_SACK"]
    assert "of the traced bed" in h.alerts[0].detail


def test_zero_disables_the_width_bound() -> None:
    h = Harness(FsmParams(max_sack_bed_width_frac=0.0), vehicles=[traced_a()])
    approach(h, WIDE, frames=20)
    assert len(h.loads()) == 1
    assert h.notes == []


def test_a_degenerate_zone_never_declines_a_count() -> None:
    """`width_fraction` returns 0 for an unmeasurable zone, so the rule abstains. It
    could not decline anyway — the FSM does not treat a degenerate zone as containing
    anything — and this pins the abstention rather than leaving it to that."""
    from app.vision.geometry import width_fraction

    assert width_fraction((0.0, 0.0, 500.0, 20.0), DEGENERATE) == 0.0


def test_the_config_default_enables_the_width_bound() -> None:
    from app.core.settings import load_settings

    assert load_settings().pipeline.max_sack_bed_width_frac > 0.0


def test_a_fast_but_continuous_exit_is_not_flagged() -> None:
    """The case that moved the default off the tracker's own `min_iou`.

    The scenario table's `load_then_remove` glides a 24 px sack 20.6 px a frame, so
    consecutive boxes overlap at 0.076 — twenty times faster, relative to its size, than
    anything measured on the owner's cameras, and a legitimate exit. At 0.2 it was
    flagged. The shipped rule asks only that the boxes touch.
    """
    from app.vision.geometry import iou as _iou

    step = 20.6
    a = (100.0, 100.0, 124.0, 124.0)
    b = (100.0 - step, 100.0, 124.0 - step, 124.0)
    assert _iou(a, b) == pytest.approx(0.076, abs=0.002)
    assert _iou(a, b) > FsmParams().exit_continuity_iou

    h = Harness()
    drive_to_counted(h)
    x = IN_A[0]
    while x > 60.0:
        x = max(60.0, x - step)
        h.step([sack(1, (x, IN_A[1]), size=24.0)])
    for _ in range(20):
        h.step([sack(1, (60.0, IN_A[1]), size=24.0)])
    assert len(h.removes()) == 1
    assert h.alert_codes() == []
