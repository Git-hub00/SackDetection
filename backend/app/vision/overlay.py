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
  cyan    person / animal / road vehicle — seen and labelled, never counted (SAC-40)
  running NET count top-left; "+1"/"−1" flash for flash_ms at commit
  diagnostics (track ids, confidences) hidden unless enabled (FR-902)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import structlog

from app.vision.counting_fsm import (
    COUNTED_INSIDE,
    CROSSING,
    EXIT_PENDING,
    GHOST_EXIT_PENDING,
    GHOST_INSIDE,
    GHOST_OUTSIDE,
    INSIDE_PENDING,
    LOST_PREFIX,
    OUTSIDE,
    REMOVED,
)
from app.vision.geometry import BBox, Box
from app.vision.observations import TrackedObject

log = structlog.get_logger("overlay")


def bgr(hex_color: str) -> tuple[int, int, int]:
    """UX §2 token → OpenCV BGR. Deriving the tuples means the doc IS the source."""
    value = hex_color.lstrip("#")
    red, green, blue = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return (blue, green, red)


# UX §2 design tokens, verbatim. Hand-converted tuples had drifted from three of
# these hexes, so they are derived instead.
HEX_OK = "#16a34a"  # status-ok      green
HEX_PENDING = "#ea580c"  # status-warn    orange
HEX_COUNTED = "#2563eb"  # status-info    blue
HEX_CRITICAL = "#dc2626"  # status-critical red
HEX_CHROME = "#475569"  # status-neutral slate

COLOR_OK = bgr(HEX_OK)
COLOR_PENDING = bgr(HEX_PENDING)
COLOR_COUNTED = bgr(HEX_COUNTED)
COLOR_CRITICAL = bgr(HEX_CRITICAL)
COLOR_CHROME = bgr(HEX_CHROME)
COLOR_TEXT = (255, 255, 255)

#: SAC-40 context classes — a person, an animal, a passing road vehicle. One colour
#: for all three, not three new ones: the five tokens above each carry a *counting*
#: meaning, and a seven-colour frame makes "blue means counted" harder to read than
#: it makes "cyan means dog" easier. What the box is, is on the chip.
HEX_CONTEXT = "#0891b2"  # cyan-600 — outside the counting palette on purpose
COLOR_CONTEXT = bgr(HEX_CONTEXT)

#: What the operator is shown for each context class. The COCO vehicle class is
#: `road_vehicle` internally — never `vehicle`, which the session lifecycle consumes
#: (SAC-40) — but on screen a lorry is a vehicle, so the internal safety name does
#: not leak into the loading bay.
CONTEXT_LABELS: dict[str, str] = {
    "human": "Person",
    "animal": "Animal",
    "road_vehicle": "Vehicle",
}

#: FS-601 severity per banner: red for an outage or missing evidence, orange for
#: an advisory. Drawing every chip red made a critical outage indistinguishable
#: from "accuracy may be affected", which is the whole point of the colour.
_ORANGE_BANNER_MARKERS = (
    "Poor Camera View",
    "Below recommended quality",
    "Attention",
    # SAC-45's low-rate warning: accuracy is affected, the camera is not down. Red
    # would put it beside "Camera Offline" and make a real outage ordinary.
    "Analysing at",
    # SAC-48 will produce this once a supervisor tick can report it while no frames
    # are arriving; classified now so it cannot arrive later and default to red.
    "Waiting for the camera",
)


def banner_color(text: str) -> tuple[int, int, int]:
    """Orange for an advisory, red for an outage or missing evidence (FS-601).

    Named and exported so the rule can be asserted directly. It used to be an inline
    conditional inside the render loop, which meant the only way to check that a new
    banner had been classified was to render a frame and sample its pixels — so in
    practice nothing checked, and a new advisory would silently draw as red and make a
    real outage beside it look ordinary.
    """
    if any(marker in text for marker in _ORANGE_BANNER_MARKERS):
        return COLOR_PENDING
    return COLOR_CRITICAL


BANNER_BRING_UP = "Bring-up model — counts not production-valid"
BANNER_COUNT_NOT_DURABLE = "Count not saved — displayed total may be stale"
#: Vertical spacing between stacked banner chips.
BANNER_PITCH_PX = 26

IN_FLIGHT_STATES = frozenset({CROSSING, INSIDE_PENDING, EXIT_PENDING})
_BASE_GHOST_STATES = frozenset({GHOST_INSIDE, GHOST_EXIT_PENDING, GHOST_OUTSIDE})
# A ghost that goes missing becomes LOST_FROM_GHOST_*; without those variants a
# pre-existing sack would start drawing as this session's cargo (FS-404).
GHOST_STATES = _BASE_GHOST_STATES | frozenset(f"{LOST_PREFIX}{s}" for s in _BASE_GHOST_STATES)

#: States that legitimately render as "tracked, not yet counted" (green). An
#: unlisted state is a bug, and defaulting it to green would draw a COMMITTED
#: sack as uncounted — the overlay contradicting the count with no warning.
_OK_STATES = frozenset({OUTSIDE, REMOVED, f"{LOST_PREFIX}{OUTSIDE}", f"{LOST_PREFIX}{REMOVED}"})
_COUNTED_STATES = frozenset({COUNTED_INSIDE, f"{LOST_PREFIX}{COUNTED_INSIDE}"})
_PENDING_STATES = IN_FLIGHT_STATES | frozenset(f"{LOST_PREFIX}{s}" for s in IN_FLIGHT_STATES)


@dataclass(frozen=True)
class FlashEvent:
    """A committed event to flash on the frame ("+1" / "−1")."""

    kind: str  # "LOAD" | "REMOVE"
    ts: float
    bbox: BBox


@dataclass(frozen=True)
class ContextBox:
    """One person / animal / road vehicle to draw, and nothing else.

    Deliberately not a `TrackedObject`: it has no track id, because nothing about it
    is remembered between frames and nothing downstream may treat it as countable
    cargo. The type is the guarantee — you cannot hand one of these to the FSM.
    """

    bbox: BBox
    class_name: str
    confidence: float


@dataclass
class OverlayStyle:
    box_thickness: int = 2
    font_scale: float = 0.5
    count_font_scale: float = 1.4
    flash_ms: int = 800
    show_zones: bool = True
    show_diagnostics: bool = False  # FR-902: business info first
    #: Burn the running total and the "+1" flash into the frame. True everywhere that
    #: produces a KEPT artefact — an evidence clip or an annotated upload has to carry
    #: its own numbers, because it will be looked at away from this dashboard.
    #:
    #: False for the live view, where the dashboard shows the same figures beside the
    #: video in numbers an operator can read across a room (SAC-52). Two copies of one
    #: number in one glance is not reassurance, it is clutter — and the video copy is
    #: the one rendered at video resolution inside a moving picture.
    show_counters: bool = True
    #: Same reasoning for the degradation banners. They are NOT dropped from the live
    #: view — the dashboard renders them directly under the video, from the same
    #: server-built list — only from the pixels, so they appear once instead of twice.
    show_banners: bool = True
    #: The "+1" / "-1" that pops on the sack at the moment it is counted. Independent
    #: of `show_counters` on purpose (SAC-55): the running total is a figure the
    #: dashboard shows better, but the flash is not a duplicate of anything — it is the
    #: only thing that says WHICH sack was counted and WHEN, and the dashboard cannot
    #: show that because it is not attached to a place in the picture.
    #:
    #: Turning it off with the total was a mistake in SAC-52. It read as the system
    #: having stopped reacting: boxes moved, the number changed a second later, and
    #: nothing connected the two.
    show_flashes: bool = True
    #: Draw the people, animals and road vehicles the context model finds (SAC-40).
    #: On everywhere by default, including kept artefacts: "who was standing at the
    #: tailgate when that count happened" is exactly the question an evidence clip
    #: gets asked, and a clip that dropped the boxes could not answer it.
    show_context: bool = True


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
    #: SAC-40: raw detections of the context classes, untracked and never counted.
    #: Untracked on purpose — a person has no identity the count depends on, and
    #: giving them a track id would put them in the same list the FSM reasons over.
    context: list[ContextBox] = field(default_factory=list)
    bring_up_model: bool = False
    #: FR-1307 requires the session status on saved video, not only in the UI.
    session_status: str = ""
    #: False on a shadow (non-primary) camera, whose FSM legitimately counts
    #: while nothing commits (FS-501). Only a committing camera can be checked
    #: for count/state disagreement.
    commits_enabled: bool = True


#: States already reported. An unknown state is a persistent condition, not a
#: transient, and `render` asks per sack per frame: 20 sacks at 12 fps on 4 cameras
#: is 3.4 million warnings an hour, which on an appliance with a 95% storage stop
#: can fill the disk and stop counting — worse than the mis-colouring it reports.
_REPORTED_UNKNOWN_STATES: set[str] = set()


def sack_color(state: str | None) -> tuple[int, int, int]:
    """UX §2 box colour for a counting state.

    An unrecognised state is logged and drawn as in-flight rather than green:
    "we are not sure about this one" is a safe thing to show an operator, while
    "tracked, not counted" on a sack that WAS counted is a lie about the count.
    """
    if state is None or state in _OK_STATES:
        return COLOR_OK
    if state in _COUNTED_STATES:
        return COLOR_COUNTED
    if state in _PENDING_STATES:
        return COLOR_PENDING
    if state not in _REPORTED_UNKNOWN_STATES:
        _REPORTED_UNKNOWN_STATES.add(state)
        log.warning("overlay_unknown_track_state", state=state)
    return COLOR_PENDING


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

    # 2. Context objects (SAC-40), UNDER the counting boxes. A worker leaning over
    #    the bed overlaps the sacks he is loading on almost every frame, and drawing
    #    him on top would hide the one colour the count depends on.
    if style.show_context:
        _draw_context(canvas, overlay, style, font)

    # 3. Vehicles with label chips.
    for vehicle in sorted(overlay.vehicles, key=lambda v: v.track_id):
        x1, y1, x2, y2 = (int(v) for v in vehicle.bbox)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), COLOR_CHROME, style.box_thickness)
        label = overlay.vehicle_labels.get(vehicle.track_id, f"Vehicle {vehicle.track_id}")
        _chip(canvas, label, (x1, max(0, y1 - 6)), COLOR_CHROME, style, font)

    # 4. Sacks, colored by counting state.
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
    #
    # Skipped for the live view, where the dashboard prints the same three figures
    # beside the video at a size an operator can read across a room (SAC-52). The
    # session status goes with them: it is FR-1307's requirement on SAVED video, and a
    # frame nobody keeps has a dashboard beside it saying the same thing.
    if style.show_counters:
        _draw_counters(canvas, overlay, style, font)

    # 5. Event flashes within the flash window. Sorted like every other
    # collection here: evidence clips are re-rendered from stored observations
    # (TDD §9), and a database read without ORDER BY would otherwise change the
    # bytes when two flashes overlap.
    if style.show_flashes:
        _draw_flashes(canvas, overlay, style, font)

    # 6. Degradation banners — always visible, never silent (NFR-701).
    if style.show_banners:
        _draw_banners(canvas, overlay, style, font)

    return canvas


def _draw_counters(canvas, overlay: OverlayInput, style: OverlayStyle, font) -> None:  # noqa: ANN001
    import cv2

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
    if overlay.session_status:
        # FR-1307: burned-in video must carry the session status too, so a
        # downloaded clip is self-describing months later.
        cv2.putText(
            canvas,
            overlay.session_status,
            (12, 84),
            font,
            style.font_scale,
            COLOR_TEXT,
            1,
            cv2.LINE_AA,
        )


def _draw_flashes(canvas, overlay: OverlayInput, style: OverlayStyle, font) -> None:  # noqa: ANN001
    import cv2

    window_s = style.flash_ms / 1000.0
    for flash in sorted(overlay.flashes, key=lambda f: (f.ts, f.kind, f.bbox)):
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


def _draw_banners(canvas, overlay: OverlayInput, style: OverlayStyle, font) -> None:  # noqa: ANN001
    """The degradation banners. Dropped from the LIVE pixels only — the dashboard
    renders the identical server-built list directly under the video, so they appear
    once rather than twice. A saved clip keeps them, because it is looked at away from
    any dashboard."""

    banners = list(overlay.banners)
    if overlay.bring_up_model:
        banners.append(BANNER_BRING_UP)
    if _count_contradicts_states(overlay):
        # FS-305 in reverse: the FSM says a sack is counted while no count is
        # durable. Silently drawing a blue box next to an unchanged NET is the
        # dashboard showing a number it cannot back up.
        banners.append(BANNER_COUNT_NOT_DURABLE)
    # Bottom-up, and never off the top of the frame: a banner drawn at a negative
    # y silently vanishes, which is the one thing a warning may not do.
    height = canvas.shape[0]
    room = max(1, (height - 12) // BANNER_PITCH_PX)
    if len(banners) <= room:
        visible = list(banners)
    elif room == 1:
        # Only one slot: show the most severe warning itself, not a bare count. A
        # summary chip alone tells the operator a number and hides every message.
        visible = [f"{banners[0]} (+{len(banners) - 1} more)"]
    else:
        visible = [*banners[: room - 1], f"+{len(banners) - room + 1} more warnings"]
    for index, text in enumerate(visible):
        colour = banner_color(text)
        _chip(canvas, text, (12, height - 12 - index * BANNER_PITCH_PX), colour, style, font)


def _count_contradicts_states(overlay: OverlayInput) -> bool:
    """True when a track is drawn as counted but nothing has been committed."""
    if not overlay.commits_enabled or overlay.loaded > 0:
        return False
    return any(overlay.track_states.get(sack.track_id) in _COUNTED_STATES for sack in overlay.sacks)


def _draw_context(
    canvas: np.ndarray,
    overlay: OverlayInput,
    style: OverlayStyle,
    font: int,
) -> None:
    """People, animals and road vehicles: seen, labelled, never counted (SAC-40).

    Thinner boxes than the counting grammar and one colour outside it, because the
    honest message is "the system can see this, and it is not cargo". A person drawn
    in the same weight as a sack invites the reading that it was counted, and the one
    thing this overlay must never do is imply a count that did not happen.

    Sorted, like everything else here: evidence clips are regenerated from stored
    observations and must come out byte-identical (TDD §9), so draw order cannot
    depend on whatever order the detector happened to return.
    """
    import cv2

    thickness = max(1, style.box_thickness - 1)
    for box in sorted(overlay.context, key=lambda b: (b.class_name, b.bbox)):
        x1, y1, x2, y2 = (int(v) for v in box.bbox)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), COLOR_CONTEXT, thickness)
        # An unmapped class still gets drawn under its own name rather than skipped:
        # "there is something here we did not expect" is information, and silently
        # dropping it would make a mis-mapped model look like a blind one.
        label = CONTEXT_LABELS.get(box.class_name, box.class_name)
        if style.show_diagnostics:
            label = f"{label} {box.confidence:.2f}"
        _chip(canvas, label, (x1, max(0, y1 - 6)), COLOR_CONTEXT, style, font)


def _chip(
    canvas: np.ndarray,
    text: str,
    origin: tuple[int, int],
    color: tuple[int, int, int],
    style: OverlayStyle,
    font: int,
) -> None:
    """Draw a filled label chip, truncating rather than running off the frame."""
    import cv2

    frame_h, frame_w = canvas.shape[:2]
    x, y = origin
    shown = text
    (width, height), _ = cv2.getTextSize(shown, font, style.font_scale, 1)
    while shown and x + width + 8 > frame_w:
        # A chip wider than the frame hides its own tail; an ellipsis at least
        # tells the operator there is more to read.
        shown = shown[:-1]
        (width, height), _ = cv2.getTextSize(f"{shown}…", font, style.font_scale, 1)
    if shown != text:
        shown = f"{shown}…"
        (width, height), _ = cv2.getTextSize(shown, font, style.font_scale, 1)
    y = max(height + 6, min(y, frame_h - 2))
    cv2.rectangle(canvas, (x, y - height - 6), (x + width + 8, y + 2), color, -1)
    cv2.putText(canvas, shown, (x + 4, y - 3), font, style.font_scale, COLOR_TEXT, 1, cv2.LINE_AA)
