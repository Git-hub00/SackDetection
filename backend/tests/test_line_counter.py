"""LineCrossingCounter — the line method must count a crossing sack once, catch it
even when it moves fast, and never manufacture a count from jitter at the line.

The counter is pure (no DB, no clock), so these run without the postgres marker.
Positions are given as centroids; a 2px box around each keeps ``center`` exact.
"""

from __future__ import annotations

from types import SimpleNamespace

from app.vision.counting_fsm import (
    COUNTED_INSIDE,
    GHOST_OUTSIDE,
    OUTSIDE,
    REMOVED,
    FrameInput,
    SackObservation,
)
from app.vision.line_counter import LINE_VEHICLE_KEY, CountingLine, LineCrossingCounter


def _params(conf_commit: float = 0.0, lost_retention_s: float = 30.0) -> SimpleNamespace:
    # The counter reads conf_commit and lost_retention_s (and exposes t_confirm_in_s for
    # the pipeline). A generous retention horizon keeps short test paths from evicting.
    return SimpleNamespace(
        conf_commit=conf_commit, t_confirm_in_s=1.0, lost_retention_s=lost_retention_s
    )


def _vertical_line(*, inside_x: float = 0.9, margin_frac: float = 0.02) -> CountingLine:
    """A vertical line down the middle of a 100x100 frame; the truck is to one side."""
    return CountingLine.from_normalised(
        (0.5, 0.0), (0.5, 1.0), (inside_x, 0.5), width=100, height=100, margin_frac=margin_frac
    )


def _frame(ts: float, *tracks: tuple[int, float, float, float]) -> FrameInput:
    sacks = [
        SackObservation(track_id=tid, bbox=(cx - 1, cy - 1, cx + 1, cy + 1), confidence=conf)
        for tid, cx, cy, conf in tracks
    ]
    return FrameInput(ts=ts, sacks=sacks, vehicles=[])


def _run(counter: LineCrossingCounter, path: list[float], *, track_id: int = 1, conf: float = 0.9):
    """Walk one track along x=path (y fixed) and return every event emitted."""
    events = []
    for i, x in enumerate(path):
        events.extend(counter.step(_frame(float(i), (track_id, x, 50.0, conf))).events)
    return events


def test_a_sack_carried_across_the_line_counts_once() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = _run(counter, [20, 30, 45, 55, 70, 80])  # left -> right, truck side is right
    assert [e.kind for e in events] == ["LOAD"]
    assert events[0].track_id == 1
    assert events[0].vehicle_key == LINE_VEHICLE_KEY


def test_staying_on_the_in_side_does_not_recount() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = _run(counter, [20, 60, 65, 70, 75, 80, 85])  # cross once, then sit inside
    assert [e.kind for e in events] == ["LOAD"]


def test_a_sack_taken_back_out_scores_minus_one() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = _run(counter, [20, 70, 70, 20])  # in, then back out
    assert [e.kind for e in events] == ["LOAD", "REMOVE"]


def test_a_full_reversal_recounts_because_it_is_a_real_move() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = _run(counter, [20, 70, 20, 70])  # out-in-out-in
    assert [e.kind for e in events] == ["LOAD", "REMOVE", "LOAD"]


def test_jitter_on_the_line_never_counts() -> None:
    # A centroid hovering within the hysteresis band of the line must not oscillate a
    # count, even though its raw side flips every frame.
    counter = LineCrossingCounter(_vertical_line(margin_frac=0.05), _params())
    events = _run(counter, [49.5, 50.5, 49.5, 50.5, 50.0, 49.8, 50.2])
    assert events == []


def test_a_sack_first_seen_already_inside_is_not_counted() -> None:
    # Appearing on the in-side is not a crossing; only an observed OUT->IN move counts.
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = _run(counter, [80, 85, 90])
    assert events == []


def test_a_fast_jump_across_the_line_is_still_caught() -> None:
    # Two frames, far apart, no samples near the line: the side still flips, so a sack
    # that crossed between frames is not missed for moving quickly.
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = _run(counter, [5, 95])
    assert [e.kind for e in events] == ["LOAD"]


def test_two_tracks_count_independently() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    events = []
    events.extend(counter.step(_frame(0.0, (1, 20, 50, 0.9), (2, 20, 40, 0.9))).events)
    events.extend(counter.step(_frame(1.0, (1, 80, 50, 0.9), (2, 20, 40, 0.9))).events)  # 1 crosses
    events.extend(counter.step(_frame(2.0, (1, 80, 50, 0.9), (2, 80, 40, 0.9))).events)  # 2 crosses
    assert [(e.kind, e.track_id) for e in events] == [("LOAD", 1), ("LOAD", 2)]


def test_low_confidence_crossing_is_tracked_but_not_committed() -> None:
    # Below conf_commit the crossing is followed (continuity is kept) but no event is
    # emitted, mirroring the zone FSM's commit-confidence gate.
    counter = LineCrossingCounter(_vertical_line(), _params(conf_commit=0.5))
    assert _run(counter, [20, 80], conf=0.3) == []
    # And a confident track through the same counter still counts.
    assert [e.kind for e in _run(counter, [20, 80], track_id=2, conf=0.9)] == ["LOAD"]


def test_adopt_preexisting_ghosts_a_sack_confirmed_on_the_in_side() -> None:
    # Cargo already aboard: seen on the truck (in) side, never out. Adopting it makes it a
    # ghost that scores nothing, even when the truck later pulls out and it crosses the line.
    counter = LineCrossingCounter(_vertical_line(), _params())
    counter.step(_frame(0.0, (1, 80, 50, 0.9)))  # confirmed on the in side
    assert counter.adopt_preexisting({1: "counting-line"}, ts=0.0) == [1]
    events = []
    for i, x in enumerate([80, 20, 80], start=1):  # would otherwise REMOVE then LOAD
        events.extend(counter.step(_frame(float(i), (1, x, 50, 0.9))).events)
    assert events == []
    assert counter.states()[1] == GHOST_OUTSIDE


def test_adopt_preexisting_refuses_a_sack_seen_on_the_out_side() -> None:
    # BLOCKER regression: the pipeline offers EVERY sack in the watched part (the whole
    # frame on a line camera) for adoption, including one still being carried in. Ghosting
    # that sack would silently drop its crossing — the upload-undercount this guards against.
    counter = LineCrossingCounter(_vertical_line(), _params())
    counter.step(_frame(0.0, (1, 20, 50, 0.9)))  # seen mid-carry, on the OUT side
    assert counter.adopt_preexisting({1: "counting-line"}, ts=0.0) == []
    events = counter.step(_frame(1.0, (1, 80, 50, 0.9))).events  # completes the crossing IN
    assert [e.kind for e in events] == ["LOAD"]


def test_a_never_placed_sack_is_not_adopted_then_still_counts() -> None:
    # On the very first frame a sack appears, adoption runs BEFORE step (its side is still
    # unknown), so it must not be ghosted on faith — otherwise a fresh carry is lost.
    counter = LineCrossingCounter(_vertical_line(), _params())
    assert counter.adopt_preexisting({1: "counting-line"}, ts=0.0) == []  # side unknown -> skip
    events = []
    for i, x in enumerate([20, 80]):  # out -> in
        events.extend(counter.step(_frame(float(i), (1, x, 50, 0.9))).events)
    assert [e.kind for e in events] == ["LOAD"]


def test_pile_is_ghosted_while_a_concurrent_carry_still_counts() -> None:
    # The pipeline composition the BLOCKER lived in: every frame of the adoption window it
    # offers ALL visible sacks (whole-frame watched part) for adoption BEFORE stepping.
    # Track 1 sits on the truck (pile); track 2 is carried in from the out side meanwhile.
    counter = LineCrossingCounter(_vertical_line(), _params())
    paths = {1: [80, 80, 80, 80], 2: [20, 20, 55, 85]}
    events = []
    for i in range(4):
        frame = _frame(float(i), (1, paths[1][i], 50, 0.9), (2, paths[2][i], 50, 0.9))
        counter.adopt_preexisting({1: "counting-line", 2: "counting-line"}, ts=float(i))
        events.extend(counter.step(frame).events)
    kinds = [(e.kind, e.track_id) for e in events]
    assert ("LOAD", 2) in kinds  # the real carry counted
    assert all(track_id != 1 for _, track_id in kinds)  # the pile never produced an event
    assert counter.states()[1] == GHOST_OUTSIDE  # and the pile was adopted as a ghost


def test_stale_tracks_are_evicted_but_ghosts_are_kept() -> None:
    # A long-lived live line camera must not accumulate a _Track per id forever. A normal
    # track unseen past the retention horizon is dropped; a ghost is kept (rebuilding it
    # would let its sack be counted).
    counter = LineCrossingCounter(_vertical_line(), _params(lost_retention_s=5.0))
    counter.step(_frame(0.0, (1, 20, 50, 0.9)))  # normal track
    counter.step(_frame(0.0, (2, 80, 50, 0.9)))
    counter.adopt_preexisting({2: "counting-line"}, ts=0.0)  # 2 becomes a ghost
    counter.step(_frame(100.0, (9, 20, 50, 0.9)))  # long after: 1 is stale, 2 is a ghost
    tracks = counter.states()
    assert 1 not in tracks  # evicted
    assert tracks.get(2) == GHOST_OUTSIDE  # kept


def test_states_report_overlay_vocabulary() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    counter.step(_frame(0.0, (1, 20, 50, 0.9)))
    assert counter.states()[1] == OUTSIDE
    counter.step(_frame(1.0, (1, 80, 50, 0.9)))
    assert counter.states()[1] == COUNTED_INSIDE
    counter.step(_frame(2.0, (1, 20, 50, 0.9)))
    assert counter.states()[1] == REMOVED


def test_direction_follows_the_marked_inside_side() -> None:
    # Mark the LEFT as the truck side: now a right->left move is the LOAD.
    counter = LineCrossingCounter(_vertical_line(inside_x=0.1), _params())
    assert [e.kind for e in _run(counter, [80, 20])] == ["LOAD"]
    assert [e.kind for e in _run(counter, [20, 80], track_id=2)] == ["REMOVE"]


def test_a_degenerate_line_counts_nothing() -> None:
    line = CountingLine(p1=(50.0, 50.0), p2=(50.0, 50.0), in_sign=1)
    counter = LineCrossingCounter(line, _params())
    assert _run(counter, [20, 80, 20]) == []


def test_rollback_lets_a_load_be_reearned() -> None:
    counter = LineCrossingCounter(_vertical_line(), _params())
    first = counter.step(_frame(0.0, (1, 20, 50, 0.9)))
    assert first.events == []
    second = counter.step(_frame(1.0, (1, 80, 50, 0.9)))
    (load,) = second.events
    assert counter.rollback(load) is True
    # After rollback the track is back on the out-side; crossing in again re-earns it.
    again = counter.step(_frame(2.0, (1, 80, 50, 0.9)))
    assert [e.kind for e in again.events] == ["LOAD"]
