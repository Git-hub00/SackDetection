"""A restarted worker must not reissue track ids the load already stored (SAC-95).

`count_events` is unique on (session_id, camera_id, track_id, type) — FS-304 duplicate
suppression. A worker's tracker numbers from 1, and a RESTARTED worker builds a new
tracker that numbers from 1 again, so the first sack after a restart collided with the
first sack before it and was suppressed as a duplicate. Measured before the fix: eight
physical sacks, four stored, and the rollback took the session counter with it.

These tests pin the seeding that closes it, and — the part that matters more — pin the
thing the collision was accidentally protecting against. Ids that no longer collide mean
the constraint no longer blocks a re-count of a sack that is still sitting on the bed, so
the last test proves the moving-only guard (SAC-109) is what refuses it, on purpose,
rather than luck.
"""

from __future__ import annotations

from app.core.settings import load_settings
from app.vision.counting_fsm import (
    CountingFsm,
    FrameInput,
    FsmParams,
    SackObservation,
    VehicleZone,
)
from app.vision.geometry import Box
from app.vision.tracker import TrackerBundle


class TestTheIdFloorAfterARestart:
    def test_a_fresh_tracker_numbers_from_one(self) -> None:
        """The pre-condition of the bug, pinned so the fix is read against it."""
        assert TrackerBundle().sacks._next_id == 1

    def test_seeding_moves_the_next_id_past_what_is_stored(self) -> None:
        bundle = TrackerBundle()
        bundle.seed_next_id(4)
        assert bundle.sacks._next_id == 5

    def test_vehicles_are_seeded_too(self) -> None:
        """Not symmetry: in the vehicle-derived counting mode a truck's zone key is
        ``vehicle-{track_id}``, so a vehicle tracker restarting at 1 makes a different
        truck answer to a previous truck's key."""
        bundle = TrackerBundle()
        bundle.seed_next_id(7)
        assert bundle.vehicles._next_id == 8

    def test_a_stale_read_can_never_lower_the_floor(self) -> None:
        """`_max_stored_track_id` is read outside the counting loop, so it can be stale or
        race a commit. Lowering the counter onto ids this tracker has already handed out —
        and may still have live — would reissue a live id, which is worse than the bug."""
        bundle = TrackerBundle()
        bundle.seed_next_id(9)
        bundle.seed_next_id(2)
        assert bundle.sacks._next_id == 10

    def test_a_clock_jump_reset_keeps_the_raised_floor(self) -> None:
        """`reset` drops live tracks after a timeline discontinuity but documents that the
        counter keeps rising. A reset that dropped back to the seed would re-open the
        collision inside one worker's life."""
        bundle = TrackerBundle()
        bundle.seed_next_id(5)
        bundle.reset()
        assert bundle.sacks._next_id == 6

    def test_seeding_from_a_load_with_no_events_changes_nothing(self) -> None:
        """`_max_stored_track_id` returns 0 for a load with no stored events and for a
        failed read. Both must leave a fresh tracker numbering from 1."""
        bundle = TrackerBundle()
        bundle.seed_next_id(0)
        assert bundle.sacks._next_id == 1


class TestTheDoubleCountTheCollisionWasHiding:
    """The risk the fix takes on, and the guard that answers it.

    While ids collided, a sack already counted and still on the bed could not be counted
    again after a restart — the constraint refused the row. With ids seeded past the
    stored maximum that accident is gone, so something deliberate has to refuse it.
    """

    @staticmethod
    def _bed() -> VehicleZone:
        return VehicleZone(vehicle_key="bed", zone=Box(0.0, 0.0, 1000.0, 1000.0), bed_traced=True)

    def test_a_standing_sack_on_a_fresh_id_is_not_counted_again(self) -> None:
        # The restarted worker: a new FSM with an empty committed set, seeing a sack that
        # is already inside the bed and is not moving, on an id that no longer collides.
        fsm = CountingFsm(FsmParams())
        events = 0
        for frame in range(60):
            events += len(
                fsm.step(
                    FrameInput(
                        ts=frame * 0.2,
                        sacks=[
                            SackObservation(
                                track_id=99, bbox=(400.0, 400.0, 480.0, 480.0), confidence=0.9
                            )
                        ],
                        vehicles=[self._bed()],
                    )
                ).events
            )
        assert events == 0

    def test_a_sack_that_really_is_carried_in_still_counts(self) -> None:
        # The other half: the guard must refuse the standing sack WITHOUT refusing a real
        # carry, or the fix trades an undercount for a worse one.
        fsm = CountingFsm(FsmParams())
        events = 0
        for frame in range(60):
            left = 100.0 + frame * 20.0
            events += len(
                fsm.step(
                    FrameInput(
                        ts=frame * 0.2,
                        sacks=[
                            SackObservation(
                                track_id=100, bbox=(left, 400.0, left + 80.0, 480.0), confidence=0.9
                            )
                        ],
                        vehicles=[self._bed()],
                    )
                ).events
            )
        assert events >= 1

    def test_the_guard_is_actually_switched_on_in_the_shipped_config(self) -> None:
        """The two tests above prove the mechanism. This proves the mill has it: with
        `min_load_travel_frac` at 0 the standing-sack test would pass for no reason."""
        assert load_settings().fsm.min_load_travel_frac > 0
