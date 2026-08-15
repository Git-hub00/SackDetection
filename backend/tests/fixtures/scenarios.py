"""Synthetic scenario generator — BRD §17 conditions, reproducibly.

Real mill footage cannot exist off-site (DR-101), so integration tests drive
the pipeline with generated videos plus the exact detection tracks that go
with them. Two things come out of one scenario definition:

- an MP4 (so decode, sampling, ring buffering and clip cutting are exercised
  for real), and
- a ``ScriptedDetector`` script (so the counting outcome is a function of
  known geometry, not of an unvalidated model).

That pairing is what makes an assertion like "this scenario must produce
exactly +1" meaningful rather than model-dependent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from app.vision.detect import Detection, ScriptedDetector

FRAME_W, FRAME_H = 320, 240
FPS = 12

# A vehicle parked on the right; its bed band matches the calibration below.
VEHICLE_BBOX = (150.0, 90.0, 300.0, 200.0)
BED_BAND = (100.0, 190.0)
LOADING_ZONE = [(10.0, 60.0), (315.0, 60.0), (315.0, 235.0), (10.0, 235.0)]

# Points well inside / well outside the derived interior zone.
INSIDE = (225.0, 145.0)
OUTSIDE = (60.0, 145.0)


@dataclass
class Track:
    """One sack's scripted path: (frame_index, position) waypoints.

    Between waypoints the sack GLIDES linearly over ``glide_frames`` rather
    than teleporting. That is not cosmetic: a real sack moves continuously, and
    the tracker deliberately refuses to identify an implausible jump as the
    same object (a 165 px hop by a 24 px sack is two objects, not one). A
    teleporting fixture would test a physically impossible input.

    ``disappear_at`` makes the sack vanish from that frame onward, which is how
    occlusion and track loss are scripted (FS-302).
    """

    track_id: int
    waypoints: list[tuple[int, tuple[float, float]]]
    confidence: float = 0.9
    size: float = 24.0
    disappear_at: int | None = None
    glide_frames: int = 8

    def position_at(self, index: int) -> tuple[float, float] | None:
        """Where the sack is on frame ``index``, gliding between waypoints.

        Each glide is anchored on the position actually *rendered* on the frame
        the waypoint lands, not on the previous waypoint's value. Anchoring on
        the waypoint value made a waypoint that interrupts an in-progress glide
        jump — a 62 px hop for a 24 px sack, which the tracker correctly refuses
        to call the same object, so the scenario silently exercised a
        track-loss-and-new-track path instead of the rule it was named for.
        """
        if self.disappear_at is not None and index >= self.disappear_at:
            return None
        if not self.waypoints:
            return None
        first_start, first_point = self.waypoints[0]
        if index < first_start:
            return None
        position = anchor = target = first_point
        target_started = first_start
        for frame in range(first_start, index + 1):
            for start, point in self.waypoints:
                if start == frame and point != target:
                    anchor, target, target_started = position, point, frame
            elapsed = frame - target_started
            if elapsed >= self.glide_frames:
                position = target
            else:
                ratio = elapsed / self.glide_frames
                position = (
                    anchor[0] + (target[0] - anchor[0]) * ratio,
                    anchor[1] + (target[1] - anchor[1]) * ratio,
                )
        return position

    def max_step_px(self, frames: int) -> float:
        """Largest single-frame movement over ``frames`` — a fixture self-check."""
        largest = 0.0
        previous: tuple[float, float] | None = None
        for index in range(frames):
            current = self.position_at(index)
            if current is not None and previous is not None:
                step = np.hypot(current[0] - previous[0], current[1] - previous[1])
                largest = max(largest, float(step))
            previous = current
        return largest


@dataclass
class Scenario:
    name: str
    frames: int
    tracks: list[Track] = field(default_factory=list)
    vehicle: bool = True
    expected_loads: int = 0
    expected_removes: int = 0
    expected_alert_codes: tuple[str, ...] = ()
    #: Track ids that were already on the bed when the session opened (FS-404). The
    #: runner registers these as ghosts before the first frame, which is what the
    #: camera worker does when a session is assigned. Without a scenario that uses
    #: this, FS-404 was claimed by the traceability matrix and exercised by nothing —
    #: and it turned out to be unwired in production.
    preexisting: tuple[int, ...] | list[int] = ()

    def detection_script(self) -> list[list[Detection]]:
        script: list[list[Detection]] = []
        for index in range(self.frames):
            frame: list[Detection] = []
            if self.vehicle:
                frame.append(Detection(bbox=VEHICLE_BBOX, confidence=0.95, class_name="vehicle"))
            for track in self.tracks:
                position = track.position_at(index)
                if position is None:
                    continue
                x, y = position
                half = track.size / 2
                frame.append(
                    Detection(
                        bbox=(x - half, y - half, x + half, y + half),
                        confidence=track.confidence,
                        class_name="sack",
                    )
                )
            script.append(frame)
        return script

    def detector(self) -> ScriptedDetector:
        return ScriptedDetector(self.detection_script())

    def write_video(self, path: Path) -> Path:
        """Render the scenario to an H.264 MP4 (real decode path in tests)."""
        import cv2

        path.parent.mkdir(parents=True, exist_ok=True)
        writer = cv2.VideoWriter(
            str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (FRAME_W, FRAME_H)
        )
        try:
            for index, frame_detections in enumerate(self.detection_script()):
                image = np.full((FRAME_H, FRAME_W, 3), 90, dtype=np.uint8)
                # Deterministic texture so blur/brightness checks see a real scene.
                image[::8, :, :] = 150
                image[:, ::8, :] = 120
                for detection in frame_detections:
                    x1, y1, x2, y2 = (int(v) for v in detection.bbox)
                    color = (180, 180, 180) if detection.class_name == "vehicle" else (60, 120, 200)
                    cv2.rectangle(image, (x1, y1), (x2, y2), color, -1)
                cv2.putText(
                    image, f"f{index}", (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1
                )
                writer.write(image)
        finally:
            writer.release()
        return path


def hold(point: tuple[float, float]) -> list[tuple[int, tuple[float, float]]]:
    return [(0, point)]


# ── The BRD §17 conditions expressible off-site ───────────────────────────
# Dwell needs t_confirm_in (1.5 s) at 12 fps ≈ 18 frames plus one entry frame.

CLEAN_LOAD = Scenario(
    name="clean_load",
    frames=36,
    tracks=[Track(track_id=1, waypoints=[(0, OUTSIDE), (2, INSIDE)])],
    expected_loads=1,
)

EDGE_TOUCH = Scenario(
    name="edge_touch_no_count",
    frames=36,
    tracks=[Track(track_id=1, waypoints=[(0, OUTSIDE), (2, INSIDE), (8, OUTSIDE)])],
    expected_loads=0,
)

DROP_OUTSIDE_THEN_LOAD = Scenario(
    name="drop_outside_then_load",
    frames=56,
    tracks=[
        Track(
            track_id=1,
            waypoints=[(0, OUTSIDE), (2, INSIDE), (8, OUTSIDE), (16, INSIDE)],
        )
    ],
    expected_loads=1,
)

LOAD_THEN_REMOVE = Scenario(
    name="load_then_remove",
    frames=80,
    tracks=[Track(track_id=1, waypoints=[(0, OUTSIDE), (2, INSIDE), (36, OUTSIDE)])],
    expected_loads=1,
    expected_removes=1,
)

REARRANGEMENT = Scenario(
    name="rearrangement_inside",
    frames=80,
    tracks=[
        Track(
            track_id=1,
            waypoints=[
                (0, OUTSIDE),
                (2, INSIDE),
                (36, (200.0, 130.0)),
                (46, (250.0, 160.0)),
                (56, INSIDE),
            ],
        )
    ],
    expected_loads=1,
    expected_removes=0,
)

THREE_SIMULTANEOUS = Scenario(
    name="three_simultaneous_loads",
    frames=40,
    tracks=[
        Track(track_id=1, waypoints=[(0, (40.0, 120.0)), (2, (185.0, 120.0))]),
        Track(track_id=2, waypoints=[(0, (40.0, 150.0)), (2, (225.0, 150.0))]),
        Track(track_id=3, waypoints=[(0, (40.0, 180.0)), (2, (265.0, 180.0))]),
    ],
    expected_loads=3,
)

PREEXISTING_SACKS = Scenario(
    name="preexisting_sacks_on_the_bed",
    frames=80,
    tracks=[
        # Never outside the bed: this sack was already aboard when the truck arrived,
        # and it shifts around during loading. FS-404 says it contributes 0, and its
        # movement must not be read as an entry.
        Track(track_id=1, waypoints=[(0, INSIDE), (30, (200.0, 130.0)), (60, INSIDE)]),
        # And one genuine load alongside it, so the scenario distinguishes "counts
        # nothing" from "counts nothing because the whole camera is broken". Landed
        # well clear of the pre-existing sack: two 24 px sacks 5 px apart overlap
        # enough to trip FS-303's ambiguity rule, which would be the fixture testing
        # occlusion handling under the name of pre-existing sacks.
        Track(track_id=2, waypoints=[(0, OUTSIDE), (4, (270.0, 172.0))]),
    ],
    preexisting=[1],
    expected_loads=1,
    expected_removes=0,
)

NO_VEHICLE = Scenario(
    name="sack_movement_without_vehicle",
    frames=36,
    tracks=[Track(track_id=1, waypoints=[(0, OUTSIDE), (2, INSIDE)])],
    vehicle=False,
    expected_loads=0,
)

LOW_CONFIDENCE = Scenario(
    name="low_confidence_uncertainty",
    frames=48,
    tracks=[Track(track_id=1, waypoints=[(0, OUTSIDE), (2, INSIDE)], confidence=0.5)],
    expected_loads=0,
    expected_alert_codes=("UNCERTAIN_CROSSING",),
)

TRACK_LOST_MID_ENTRY = Scenario(
    name="track_lost_mid_entry",
    frames=72,
    tracks=[
        Track(track_id=1, waypoints=[(0, OUTSIDE), (2, INSIDE)], disappear_at=8),
    ],
    expected_loads=0,
    expected_alert_codes=("UNCERTAIN_CROSSING",),
)

ALL_SCENARIOS = [
    CLEAN_LOAD,
    EDGE_TOUCH,
    DROP_OUTSIDE_THEN_LOAD,
    LOAD_THEN_REMOVE,
    REARRANGEMENT,
    THREE_SIMULTANEOUS,
    PREEXISTING_SACKS,
    NO_VEHICLE,
    LOW_CONFIDENCE,
    TRACK_LOST_MID_ENTRY,
]
