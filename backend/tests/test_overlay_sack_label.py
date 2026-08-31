"""The box label — the operator asked to see the class word ("sack") on each box,
the way a line-crossing demo tags what it is tracking.

``_sack_label`` owns that rule: a class tag by default, the engineering state added
only when diagnostics are also on, and the old id/conf/state form kept for anyone
who turns class labels off.
"""

from __future__ import annotations

import numpy as np

from app.vision.counting_fsm import COUNTED_INSIDE
from app.vision.observations import TrackedObject
from app.vision.overlay import (
    COLOR_COUNTING_LINE,
    OverlayInput,
    OverlayStyle,
    _sack_label,
    render,
)


def _sack(track_id: int = 7, conf: float = 0.8) -> TrackedObject:
    return TrackedObject(
        track_id=track_id, class_name="sack", bbox=(10, 10, 40, 40), confidence=conf
    )


def test_default_shows_the_class_word_and_confidence() -> None:
    assert _sack_label(_sack(), COUNTED_INSIDE, OverlayStyle()) == "#7 sack 0.80"


def test_diagnostics_append_the_state_after_the_class() -> None:
    style = OverlayStyle(show_class_labels=True, show_diagnostics=True)
    assert _sack_label(_sack(), COUNTED_INSIDE, style) == "#7 sack 0.80 COUNTED_INSIDE"


def test_class_labels_off_keeps_the_old_diagnostics_form() -> None:
    style = OverlayStyle(show_class_labels=False, show_diagnostics=True)
    assert _sack_label(_sack(), COUNTED_INSIDE, style) == "#7 0.80 COUNTED_INSIDE"


def test_both_off_draws_no_label() -> None:
    style = OverlayStyle(show_class_labels=False, show_diagnostics=False)
    assert _sack_label(_sack(), COUNTED_INSIDE, style) == ""


def test_render_draws_the_label_pixels_above_the_box() -> None:
    # A black frame with one sack: the default style must put white label text on it.
    canvas = np.zeros((80, 120, 3), dtype=np.uint8)
    out = render(
        OverlayInput(frame=canvas, ts=0.0, sacks=[_sack()], track_states={7: COUNTED_INSIDE})
    )
    assert out.shape == canvas.shape
    # Text is drawn white; with no counters/flashes here the only white is the label.
    assert np.any(np.all(out == 255, axis=2)), "expected the sack label to be drawn"


def test_render_draws_the_counting_line_when_present() -> None:
    # The tripwire is drawn down the middle column; that column must stop being black.
    # Counters off so the only ink on this frame is the line itself.
    style = OverlayStyle(show_counters=False)
    canvas = np.zeros((80, 120, 3), dtype=np.uint8)
    out = render(
        OverlayInput(frame=canvas, ts=0.0, counting_line=((60.0, 0.0), (60.0, 80.0))), style
    )
    assert np.any(out[:, 58:63].sum(axis=2) > 0), "expected the counting line to be drawn"
    # And a bed-zone camera (no line) leaves the frame black.
    blank = render(OverlayInput(frame=np.zeros((80, 120, 3), dtype=np.uint8), ts=0.0), style)
    assert blank.sum() == 0


def _line_frame() -> np.ndarray:
    return np.zeros((240, 320, 3), dtype=np.uint8)


def _digest(image: np.ndarray) -> bytes:
    import hashlib

    return hashlib.sha256(image.tobytes()).digest()


def test_a_line_camera_headlines_in_and_out_not_net() -> None:
    """The operator's ask, pinned against a reference render: a camera counting on a line
    burns ``IN <loaded>   OUT <removed>`` where a bed-zone camera would burn ``NET``.

    A digest-difference test could not catch ``IN`` and ``OUT`` drawn with the operands
    swapped, or the headline still reading ``NET`` — both leave *which* inputs differ
    unchanged. So this renders the exact strings at the exact positions and pins the bytes.
    """
    import cv2

    expected = _line_frame()
    font = cv2.FONT_HERSHEY_SIMPLEX
    style = OverlayStyle()
    # The tripwire is drawn first, under the counters, exactly as `render` orders them.
    cv2.line(expected, (160, 0), (160, 240), COLOR_COUNTING_LINE, 2, cv2.LINE_AA)
    cv2.putText(
        expected,
        "IN 9   OUT 2",
        (12, 40),
        font,
        style.count_font_scale,
        (255, 255, 255),
        3,
        cv2.LINE_AA,
    )
    cv2.putText(
        expected, "net 7", (12, 64), font, style.font_scale, (255, 255, 255), 1, cv2.LINE_AA
    )
    rendered = render(
        OverlayInput(
            frame=_line_frame(),
            ts=0.0,
            net=7,
            loaded=9,
            removed=2,
            counting_line=((160.0, 0.0), (160.0, 240.0)),
        )
    )
    assert _digest(rendered) == _digest(expected)


def test_in_and_out_are_not_interchangeable_on_a_line_camera() -> None:
    """Swapping how many went in for how many went out must not be invisible — the whole
    value of a directional counter is that the two numbers mean different things."""
    line = ((160.0, 0.0), (160.0, 240.0))
    a = render(
        OverlayInput(frame=_line_frame(), ts=0.0, net=5, loaded=9, removed=4, counting_line=line)
    )
    b = render(
        OverlayInput(frame=_line_frame(), ts=0.0, net=5, loaded=4, removed=9, counting_line=line)
    )
    assert _digest(a) != _digest(b)


def test_a_bed_camera_still_headlines_net() -> None:
    """The line headline is opt-in on the presence of a line; a camera with no line must
    keep the NET headline unchanged, so this whole change is invisible to bed cameras."""
    import cv2

    expected = _line_frame()
    font = cv2.FONT_HERSHEY_SIMPLEX
    style = OverlayStyle()
    cv2.putText(
        expected, "NET 7", (12, 40), font, style.count_font_scale, (255, 255, 255), 3, cv2.LINE_AA
    )
    cv2.putText(
        expected,
        "loaded 9  removed 2",
        (12, 64),
        font,
        style.font_scale,
        (255, 255, 255),
        1,
        cv2.LINE_AA,
    )
    rendered = render(OverlayInput(frame=_line_frame(), ts=0.0, net=7, loaded=9, removed=2))
    assert _digest(rendered) == _digest(expected)
