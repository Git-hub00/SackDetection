"""Annotated frame rendering — FS-703, FR-1307, UX §2 overlay grammar.

One renderer for three destinations: the live MJPEG stream, burned-in evidence
clips, and annotated upload output. That is deliberate — an operator resolving
a dispute must see exactly what the live view showed.

Determinism is a requirement, not a nicety: evidence clips are regenerated
from stored observations (TDD §9), so identical observations must produce
byte-identical frames. Nothing here reads a clock or randomizes.

Overlay grammar (UX §2):
  green   tracked sack (OUTSIDE)
  orange  CROSSING / INSIDE_PENDING / EXIT_PENDING (in-flight)
  blue    COUNTED_INSIDE
  vehicle box + label chip; toggleable interior-zone outline
  running NET count top-left; "+1"/"−1" flash for flash_ms at commit
  diagnostics (track ids, confidences) hidden unless enabled (FR-902)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from app.vision.counting_fsm import (
    COUNTED_INSIDE,
    CROSSING,
    EXIT_PENDING,
    GHOST_EXIT_PENDING,
    GHOST_INSIDE,
    GHOST_OUTSIDE,
    INSIDE_PENDING,
)
from app.vision.geometry import BBox, Box
from app.vision.observations import TrackedObject

# BGR (OpenCV order) — the UX §2 tokens.
COLOR_OK = (74, 162, 22)  # green  #16a34a
COLOR_PENDING = (22, 88, 234)  # orange #ea580c
COLOR_COUNTED = (235, 99, 37)  # blue   #2563eb
COLOR_CRITICAL = (38, 38, 220)  # red    #dc2626
COLOR_CHROME = (89, 85, 71)  # slate  #475569
COLOR_TEXT = (255, 255, 255)

IN_FLIGHT_STATES = frozenset({CROSSING, INSIDE_PENDING, EXIT_PENDING})
GHOST_STATES = frozenset({GHOST_INSIDE, GHOST_EXIT_PENDING, GHOST_OUTSIDE})


@dataclass(frozen=True)
class FlashEvent:
    """A committed event to flash on the frame ("+1" / "−1")."""

    kind: str  # "LOAD" | "REMOVE"
    ts: float
    bbox: BBox


@dataclass
class OverlayStyle:
    box_thickness: int = 2
    font_scale: float = 0.5
    count_font_scale: float = 1.4
    flash_ms: int = 800
    show_zones: bool = True
    show_diagnostics: bool = False  # FR-902: business info first


@dataclass
class OverlayInput:
    """Everything needed to draw one frame — no hidden state, no clock."""

    frame: np.ndarray
    ts: float
    sacks: list[TrackedObject] = field(default_factory=list)
    vehicles: list[TrackedObject] = field(default_factory=list)
    track_states: dict[int, str] = field(default_factory=dict)
    zones: dict[str, Box] = field(default_factory=dict)
    net: int = 0
    loaded: int = 0
    removed: int = 0
    flashes: list[FlashEvent] = field(default_factory=list)
    banners: list[str] = field(default_factory=list)
    vehicle_labels: dict[int, str] = field(default_factory=dict)
    bring_up_model: bool = False


def sack_color(state: str | None) -> tuple[int, int, int]:
    if state == COUNTED_INSIDE:
        return COLOR_COUNTED
    if state in IN_FLIGHT_STATES:
        return COLOR_PENDING
    return COLOR_OK


def render(overlay: OverlayInput, style: OverlayStyle | None = None) -> np.ndarray:
    """Draw the overlay onto a COPY of the frame; the input is never mutated."""
    import cv2

    style = style or OverlayStyle()
    canvas = overlay.frame.copy()
    font = cv2.FONT_HERSHEY_SIMPLEX

    # 1. Interior zones (behind everything else).
    if style.show_zones:
        for key, zone in sorted(overlay.zones.items()):
            if zone.is_degenerate():
                continue
            cv2.rectangle(
                canvas,
                (int(zone.x1), int(zone.y1)),
                (int(zone.x2), int(zone.y2)),
                COLOR_CHROME,
                1,
            )
            cv2.putText(
                canvas,
                key,
                (int(zone.x1) + 4, int(zone.y1) + 16),
                font,
                style.font_scale,
                COLOR_CHROME,
                1,
                cv2.LINE_AA,
            )

    # 2. Vehicles with label chips.
    for vehicle in sorted(overlay.vehicles, key=lambda v: v.track_id):
        x1, y1, x2, y2 = (int(v) for v in vehicle.bbox)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), COLOR_CHROME, style.box_thickness)
        label = overlay.vehicle_labels.get(vehicle.track_id, f"Vehicle {vehicle.track_id}")
        _chip(canvas, label, (x1, max(0, y1 - 6)), COLOR_CHROME, style, font)

    # 3. Sacks, colored by counting state.
    for sack in sorted(overlay.sacks, key=lambda s: s.track_id):
        state = overlay.track_states.get(sack.track_id)
        if state in GHOST_STATES:
            continue  # pre-existing cargo is not this session's business (FS-404)
        x1, y1, x2, y2 = (int(v) for v in sack.bbox)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), sack_color(state), style.box_thickness)
        if style.show_diagnostics:
            cv2.putText(
                canvas,
                f"#{sack.track_id} {sack.confidence:.2f} {state or ''}".strip(),
                (x1, max(10, y1 - 4)),
                font,
                style.font_scale,
                sack_color(state),
                1,
                cv2.LINE_AA,
            )

    # 4. Running net count, top-left and largest (UX principle 1).
    cv2.putText(
        canvas,
        f"NET {overlay.net}",
        (12, 40),
        font,
        style.count_font_scale,
        COLOR_TEXT,
        3,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        f"loaded {overlay.loaded}  removed {overlay.removed}",
        (12, 64),
        font,
        style.font_scale,
        COLOR_TEXT,
        1,
        cv2.LINE_AA,
    )

    # 5. Event flashes within the flash window.
    window_s = style.flash_ms / 1000.0
    for flash in overlay.flashes:
        if not (0 <= overlay.ts - flash.ts <= window_s):
            continue
        text = "+1" if flash.kind == "LOAD" else "-1"
        color = COLOR_COUNTED if flash.kind == "LOAD" else COLOR_CRITICAL
        fx1, fy1, fx2, _ = (int(v) for v in flash.bbox)
        cv2.putText(
            canvas,
            text,
            (fx1 + (fx2 - fx1) // 2 - 10, max(20, fy1 - 10)),
            font,
            1.0,
            color,
            2,
            cv2.LINE_AA,
        )

    # 6. Degradation banners — always visible, never silent (NFR-701).
    banners = list(overlay.banners)
    if overlay.bring_up_model:
        banners.append("Bring-up model — counts not production-valid")
    for index, text in enumerate(banners):
        y = canvas.shape[0] - 12 - index * 26
        _chip(canvas, text, (12, y), COLOR_CRITICAL, style, font)

    return canvas


def _chip(
    canvas: np.ndarray,
    text: str,
    origin: tuple[int, int],
    color: tuple[int, int, int],
    style: OverlayStyle,
    font: int,
) -> None:
    import cv2

    (width, height), _ = cv2.getTextSize(text, font, style.font_scale, 1)
    x, y = origin
    cv2.rectangle(canvas, (x, y - height - 6), (x + width + 8, y + 2), color, -1)
    cv2.putText(canvas, text, (x + 4, y - 3), font, style.font_scale, COLOR_TEXT, 1, cv2.LINE_AA)
