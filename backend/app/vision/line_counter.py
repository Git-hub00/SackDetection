"""Line-crossing counter — an alternative counting engine to the zone FSM.

Some sites count a load the way a doorway people-counter does: a single line is
drawn across the picture where sacks pass, and a sack is counted the instant its
track crosses that line, in the direction of the truck. That is a different
measurement from :mod:`app.vision.counting_fsm`, which counts a sack once it has
*entered and settled inside* a traced bed zone. The line method trades the bed's
"is it really on the truck" certainty for immediacy: it never waits for a dwell,
so a sack carried briskly across is not missed for moving too fast.

This engine is deliberately a peer of ``CountingFsm``, not a mode inside it. It
exposes the same surface the pipeline drives (``step`` / ``states`` /
``set_nominal_interval`` / ``reset_timeline`` / ``rollback`` / ``adopt_preexisting``
/ ``params``) so ``pipeline.CameraPipeline`` can hold either one in ``self.fsm``
without knowing which. Keeping the zone FSM untouched is the point: line counting
is opt-in per camera (a line is calibrated), and a camera with no line keeps the
exact behaviour it has today.

How a crossing is decided (and why it does not double-count):

* Each sack's centroid has a *signed side* of the line — the sign of the 2-D cross
  product of the line vector with the vector to the centroid. One side is "in"
  (toward the truck); the operator fixes which when drawing the line.
* A track's side is only *confirmed* once the centroid is clear of the line by a
  hysteresis margin. A centroid sitting on the line keeps its last confirmed side,
  so jitter exactly at the line cannot oscillate a count.
* A ``+1`` (LOAD) is emitted only when a track's confirmed side flips from OUT to
  IN, and a ``-1`` (REMOVE) only on IN→OUT. A track first seen already on a side
  is seeded, not counted — it must be *observed crossing* to count. Because the
  decision compares consecutive positions of the SAME track id, a sack that jumps
  the line between two frames still flips sides and is still counted; the only
  requirement is that the tracker keep its id across the line, which is why the
  watched area must cover both sides of the line.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.vision.counting_fsm import (
    COUNTED_INSIDE,
    GHOST_OUTSIDE,
    OUTSIDE,
    REMOVED,
    FrameInput,
    FsmEvent,
    FsmParams,
    StepResult,
)
from app.vision.geometry import BBox, Point, center

#: The per-truck discriminator stored on every line-counted event. Line counting
#: watches one crossing, so there is one key; it exists because the event-write
#: path and FS-304 dedup key on ``vehicle_key`` and a missing one is not a valid
#: event. A camera counting on a line is by construction one loading point.
LINE_VEHICLE_KEY = "counting-line"

#: Default hysteresis band as a fraction of the frame diagonal. A centroid within
#: this perpendicular distance of the line keeps its previous confirmed side. ~1%
#: is a few pixels at CCTV resolution — enough to swallow detector jitter without
#: delaying a real crossing, which moves through the band in one or two frames.
DEFAULT_MARGIN_FRAC = 0.01


@dataclass(frozen=True)
class CountingLine:
    """A hand-drawn counting line in PIXELS, with the "in" side fixed.

    ``in_sign`` is the sign (+1 / -1) that :meth:`signed_distance` returns for a
    point on the loaded side. It is resolved once, when the line is built from the
    operator's tracing, so the counter never has to re-derive which way is in.
    """

    p1: Point
    p2: Point
    in_sign: int
    #: Perpendicular hysteresis half-band, in pixels.
    margin_px: float = 4.0

    @property
    def length(self) -> float:
        return math.hypot(self.p2[0] - self.p1[0], self.p2[1] - self.p1[1])

    def is_degenerate(self) -> bool:
        """A line whose two points coincide has no side and can never be crossed."""
        return self.length < 1e-6 or self.in_sign == 0

    def signed_distance(self, point: Point) -> float:
        """Signed perpendicular distance from ``point`` to the line, in pixels.

        Positive and negative pick out the two sides; ``in_sign`` says which is in.
        Returns the true perpendicular distance (the cross product divided by the
        line length) so the hysteresis margin can be expressed in pixels rather
        than in the length-scaled units of the raw cross product.
        """
        (x1, y1), (x2, y2) = self.p1, self.p2
        px, py = point
        cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)
        length = self.length
        if length < 1e-6:
            return 0.0
        return cross / length

    @classmethod
    def from_normalised(
        cls,
        p1: Point,
        p2: Point,
        inside_point: Point,
        *,
        width: int,
        height: int,
        margin_frac: float = DEFAULT_MARGIN_FRAC,
    ) -> CountingLine:
        """Build a pixel line from a 0-1 tracing plus a point on the "in" side.

        ``inside_point`` is any 0-1 point the operator marks as being toward the
        truck; its side of the line fixes ``in_sign``. Marking a side rather than
        ordering the endpoints keeps the drawing order of the two line points from
        silently deciding the count direction.
        """
        p1_px = (p1[0] * width, p1[1] * height)
        p2_px = (p2[0] * width, p2[1] * height)
        inside_px = (inside_point[0] * width, inside_point[1] * height)
        margin_px = margin_frac * math.hypot(width, height)
        provisional = cls(p1=p1_px, p2=p2_px, in_sign=1, margin_px=margin_px)
        raw = provisional.signed_distance(inside_px)
        # A marked side exactly on the line cannot orient anything, so leave in_sign at 0
        # rather than silently picking a direction: is_degenerate() then trips and
        # calibration validation rejects the line with the documented 422. Only a side
        # clearly to one side gives +1 / -1.
        in_sign = 0 if raw == 0 else (-1 if raw < 0 else 1)
        return cls(p1=p1_px, p2=p2_px, in_sign=in_sign, margin_px=margin_px)


@dataclass
class _Track:
    #: Last CONFIRMED side (+1 / -1); 0 until the centroid first clears the margin.
    side: int = 0
    #: True while the track is counted as currently loaded (on the "in" side).
    counted_in: bool = False
    #: Overlay state, mirroring the zone FSM's vocabulary so the overlay colours it.
    state: str = OUTSIDE
    #: A pre-existing sack adopted at session start (FS-404): never counted, hidden.
    ghost: bool = False
    #: Ever confirmed on the OUT side. This is the line's analogue of the zone FSM's
    #: ``_Track.seen_outside``: a sack observed out of the truck is being carried in, not
    #: cargo already aboard, so ``adopt_preexisting`` must never ghost it (that would drop
    #: its crossing). Set in ``step`` the moment the out side is confirmed.
    seen_out: bool = False
    #: Media time this track was last seen, for stale eviction so a long-lived live
    #: session's track table cannot grow without bound.
    last_seen: float = 0.0


class LineCrossingCounter:
    """Counts sacks crossing a single calibrated line. See the module docstring.

    Drop-in peer of :class:`app.vision.counting_fsm.CountingFsm`: the pipeline
    holds one or the other in ``self.fsm`` and calls the same methods.
    """

    def __init__(self, line: CountingLine, params: FsmParams) -> None:
        self.line = line
        #: Held so ``pipeline._maybe_adopt_preexisting`` can read
        #: ``params.t_confirm_in_s`` and ``conf_commit`` uniformly across engines.
        self.params = params
        self._tracks: dict[int, _Track] = {}
        #: Recorded for parity with the FSM; line counting has no dwell to rescale,
        #: so a rate change never alters a decision here.
        self._nominal_interval_s: float | None = None

    # ── Pipeline surface ────────────────────────────────────────────────────

    def set_nominal_interval(self, interval_s: float) -> None:
        """No-op beyond recording it: a crossing is instantaneous, not dwell-timed."""
        self._nominal_interval_s = interval_s

    def reset_timeline(self) -> None:
        """Deliberately keep every track's side across a gap.

        ``reset_timeline`` fires on an out-of-order or resumed stream. Forgetting
        sides here would let a sack that never moved be re-counted the next time it
        is seen on the in-side, so the safe reset is to keep them: a real crossing
        still flips a kept side, and a non-crossing still produces nothing.
        """

    def step(self, frame: FrameInput) -> StepResult:
        events: list[FsmEvent] = []
        if self.line.is_degenerate():
            return StepResult()
        conf_commit = getattr(self.params, "conf_commit", 0.0)
        for sack in frame.sacks:
            track = self._tracks.get(sack.track_id)
            if track is None:
                track = self._tracks[sack.track_id] = _Track()
            track.last_seen = frame.ts
            if track.ghost:
                continue  # pre-existing cargo takes no part in counting (FS-404)

            side = self._confirmed_side(sack.bbox, track.side)
            if side == -self.line.in_sign:
                # Confirmed out of the truck at least once: this sack is being carried in,
                # not cargo already aboard, so it must never be adopted as a ghost.
                track.seen_out = True
            if side == 0 or side == track.side:
                # Within the hysteresis band, or the same side as before: no crossing.
                track.side = side or track.side
                continue

            crossed_from_known_side = track.side != 0
            track.side = side
            if not crossed_from_known_side:
                # First time the track has a definite side — seed it, do not count.
                # A sack must be OBSERVED crossing, not merely appear on the in-side.
                track.state = COUNTED_INSIDE if side == self.line.in_sign else OUTSIDE
                track.counted_in = side == self.line.in_sign
                continue

            if side == self.line.in_sign and not track.counted_in:
                track.counted_in = True
                track.state = COUNTED_INSIDE
                if sack.confidence >= conf_commit:
                    events.append(self._event("LOAD", sack.track_id, frame.ts, sack))
            elif side != self.line.in_sign and track.counted_in:
                track.counted_in = False
                track.state = REMOVED
                if sack.confidence >= conf_commit:
                    events.append(self._event("REMOVE", sack.track_id, frame.ts, sack))

        self._evict_stale(frame.ts)
        return StepResult(events=events)

    def states(self) -> dict[int, str]:
        """Per-track overlay state, in the zone FSM's vocabulary so colours match."""
        return {tid: (GHOST_OUTSIDE if tr.ghost else tr.state) for tid, tr in self._tracks.items()}

    def rollback(self, event: FsmEvent) -> bool:
        """Undo the decision behind ``event`` so re-observation can re-earn it.

        Called when a commit fails. Flipping the track's counted flag and side back
        lets a later frame across the line re-emit; the pipeline's bounded retry
        queue is the durable guarantee, this is the best-effort in-tracker half.
        """
        track = self._tracks.get(event.track_id)
        if track is None:
            return False
        if event.kind == "LOAD":
            track.counted_in = False
            track.side = -self.line.in_sign
            track.state = OUTSIDE
        else:
            track.counted_in = True
            track.side = self.line.in_sign
            track.state = COUNTED_INSIDE
        return True

    def adopt_preexisting(self, inside: dict[int, str], ts: float) -> list[int]:
        """Mark sacks already present at session start as ghosts (FS-404).

        A sack sitting on the truck when counting begins must neither score +1 nor,
        when it later leaves, score -1. Ghosts are skipped in ``step`` and hidden in
        ``states``. Only newly ghosted tracks are returned, so the pipeline can call
        this every frame of its adoption window without re-reporting the same sack.

        The ``inside`` set the pipeline passes is membership of the WATCHED PART, which on
        a line camera is the whole frame — so it contains every visible sack, including one
        still being carried IN. Ghosting that sack would silently drop its crossing (the
        upload-undercount this guards against). So a sack is adopted only once this counter
        has itself confirmed it on the IN side and never on the out side — the line's
        analogue of ``CountingFsm`` refusing to adopt anything ``seen_outside``. Because the
        pipeline runs adoption every frame of the window (before ``step``), a genuinely
        pre-existing sack is confirmed in-side on an early frame and ghosted on the next.
        """
        newly: list[int] = []
        for track_id in inside:
            track = self._tracks.get(track_id)
            if track is None or track.ghost or track.seen_out:
                continue
            if track.side != self.line.in_sign:
                continue  # not (yet) confirmed on the truck side — a crossing may be underway
            track.ghost = True
            newly.append(track_id)
        return newly

    # ── Internals ───────────────────────────────────────────────────────────

    def _evict_stale(self, ts: float) -> None:
        """Drop tracks not seen for the retention horizon so a long-lived live session's
        table cannot grow without bound. Ghosts are kept (like the zone FSM): an evicted
        ghost would be rebuilt as a normal track and could then be counted. A dropped
        normal track is harmless — the tracker never reissues its id, so it cannot return
        and be double-counted."""
        horizon = getattr(self.params, "lost_retention_s", None)
        if not horizon:
            return
        for track_id, track in list(self._tracks.items()):
            if not track.ghost and (ts - track.last_seen) > horizon:
                del self._tracks[track_id]

    def _confirmed_side(self, bbox: BBox, previous: int) -> int:
        """+1 / -1 once the centroid is clear of the line by the margin, else 0.

        Returns the previous side while the centroid is inside the hysteresis band,
        so a track straddling the line does not flicker.
        """
        distance = self.line.signed_distance(center(bbox))
        if distance > self.line.margin_px:
            return 1
        if distance < -self.line.margin_px:
            return -1
        return previous

    def _event(self, kind: str, track_id: int, ts: float, sack) -> FsmEvent:  # noqa: ANN001
        return FsmEvent(
            kind=kind,  # type: ignore[arg-type]
            track_id=track_id,
            vehicle_key=LINE_VEHICLE_KEY,
            ts=ts,
            confidence=sack.confidence,
            bbox=sack.bbox,
        )
