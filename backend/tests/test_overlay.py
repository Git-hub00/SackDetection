"""SAC-11 AC1/AC2: overlay grammar and deterministic rendering."""

from __future__ import annotations

import hashlib

import numpy as np

from app.vision.counting_fsm import (
    COUNTED_INSIDE,
    CROSSING,
    EXIT_PENDING,
    GHOST_INSIDE,
    INSIDE_PENDING,
    OUTSIDE,
)
from app.vision.geometry import Box
from app.vision.observations import TrackedObject
from app.vision.overlay import (
    COLOR_COUNTED,
    COLOR_OK,
    COLOR_PENDING,
    FlashEvent,
    OverlayInput,
    OverlayStyle,
    render,
    sack_color,
)


def frame(width: int = 320, height: int = 240) -> np.ndarray:
    # Mid-grey so drawn colors are unambiguous against the background.
    return np.full((height, width, 3), 128, dtype=np.uint8)


def obj(track_id: int, x: float, y: float, *, cls: str = "sack", conf: float = 0.9):
    return TrackedObject(
        track_id=track_id, class_name=cls, bbox=(x, y, x + 40, y + 30), confidence=conf
    )


def digest(image: np.ndarray) -> str:
    return hashlib.sha256(image.tobytes()).hexdigest()


class TestColorGrammar:
    def test_state_to_color_mapping(self) -> None:
        assert sack_color(OUTSIDE) == COLOR_OK
        assert sack_color(None) == COLOR_OK
        assert sack_color(CROSSING) == COLOR_PENDING
        assert sack_color(INSIDE_PENDING) == COLOR_PENDING
        assert sack_color(EXIT_PENDING) == COLOR_PENDING
        assert sack_color(COUNTED_INSIDE) == COLOR_COUNTED

    def test_counted_and_pending_render_different_pixels(self) -> None:
        base = OverlayInput(frame=frame(), ts=0.0, sacks=[obj(1, 100, 100)])
        pending = render(OverlayInput(**{**base.__dict__, "track_states": {1: INSIDE_PENDING}}))
        counted = render(OverlayInput(**{**base.__dict__, "track_states": {1: COUNTED_INSIDE}}))
        assert digest(pending) != digest(counted)


class TestDeterminism:
    def test_identical_inputs_produce_identical_bytes(self) -> None:
        def build() -> OverlayInput:
            return OverlayInput(
                frame=frame(),
                ts=10.0,
                sacks=[obj(1, 50, 50), obj(2, 150, 90)],
                vehicles=[obj(9, 40, 40, cls="vehicle")],
                track_states={1: COUNTED_INSIDE, 2: CROSSING},
                zones={"Vehicle A": Box(60, 60, 200, 180)},
                net=7,
                loaded=9,
                removed=2,
                flashes=[FlashEvent(kind="LOAD", ts=9.8, bbox=(50, 50, 90, 80))],
                vehicle_labels={9: "Vehicle A"},
            )

        assert digest(render(build())) == digest(render(build()))

    def test_draw_order_is_independent_of_input_order(self) -> None:
        a = OverlayInput(
            frame=frame(),
            ts=0.0,
            sacks=[obj(1, 50, 50), obj(2, 150, 90)],
            track_states={1: COUNTED_INSIDE, 2: CROSSING},
        )
        b = OverlayInput(
            frame=frame(),
            ts=0.0,
            sacks=[obj(2, 150, 90), obj(1, 50, 50)],
            track_states={1: COUNTED_INSIDE, 2: CROSSING},
        )
        assert digest(render(a)) == digest(render(b))

    def test_input_frame_is_never_mutated(self) -> None:
        original = frame()
        before = digest(original)
        render(OverlayInput(frame=original, ts=0.0, sacks=[obj(1, 10, 10)]))
        assert digest(original) == before


class TestFlashWindow:
    def _has_flash(self, ts: float, event_ts: float) -> bool:
        plain = render(OverlayInput(frame=frame(), ts=ts))
        flashed = render(
            OverlayInput(
                frame=frame(),
                ts=ts,
                flashes=[FlashEvent(kind="LOAD", ts=event_ts, bbox=(100, 100, 140, 130))],
            )
        )
        return digest(plain) != digest(flashed)

    def test_flash_visible_inside_window(self) -> None:
        assert self._has_flash(ts=10.0, event_ts=10.0)
        assert self._has_flash(ts=10.7, event_ts=10.0)  # within 800 ms

    def test_flash_gone_after_window(self) -> None:
        assert not self._has_flash(ts=11.0, event_ts=10.0)

    def test_future_event_does_not_flash(self) -> None:
        assert not self._has_flash(ts=9.0, event_ts=10.0)

    def test_remove_flash_differs_from_load_flash(self) -> None:
        common = {"frame": frame(), "ts": 10.0}
        load = render(
            OverlayInput(**common, flashes=[FlashEvent("LOAD", 10.0, (100, 100, 140, 130))])
        )
        remove = render(
            OverlayInput(**common, flashes=[FlashEvent("REMOVE", 10.0, (100, 100, 140, 130))])
        )
        assert digest(load) != digest(remove)


class TestToggles:
    def test_diagnostics_hidden_by_default(self) -> None:
        overlay = OverlayInput(
            frame=frame(), ts=0.0, sacks=[obj(1, 100, 100)], track_states={1: COUNTED_INSIDE}
        )
        plain = render(overlay, OverlayStyle(show_diagnostics=False))
        diagnostic = render(overlay, OverlayStyle(show_diagnostics=True))
        assert digest(plain) != digest(diagnostic)

    def test_zone_outline_can_be_toggled_off(self) -> None:
        overlay = OverlayInput(frame=frame(), ts=0.0, zones={"Vehicle A": Box(20, 20, 200, 180)})
        assert digest(render(overlay, OverlayStyle(show_zones=True))) != digest(
            render(overlay, OverlayStyle(show_zones=False))
        )

    def test_degenerate_zone_is_not_drawn(self) -> None:
        degenerate = OverlayInput(frame=frame(), ts=0.0, zones={"Vehicle A": Box(50, 50, 50, 50)})
        assert digest(render(degenerate)) == digest(render(OverlayInput(frame=frame(), ts=0.0)))

    def test_ghost_tracks_are_not_drawn(self) -> None:
        with_ghost = OverlayInput(
            frame=frame(), ts=0.0, sacks=[obj(9, 100, 100)], track_states={9: GHOST_INSIDE}
        )
        assert digest(render(with_ghost)) == digest(render(OverlayInput(frame=frame(), ts=0.0)))


class TestCountsAndBanners:
    def test_net_count_changes_pixels(self) -> None:
        a = render(OverlayInput(frame=frame(), ts=0.0, net=7))
        b = render(OverlayInput(frame=frame(), ts=0.0, net=8))
        assert digest(a) != digest(b)

    def test_banners_are_drawn(self) -> None:
        plain = render(OverlayInput(frame=frame(), ts=0.0))
        bannered = render(
            OverlayInput(
                frame=frame(), ts=0.0, banners=["Camera Offline — Sack Count May Be Incomplete"]
            )
        )
        assert digest(plain) != digest(bannered)

    def test_bring_up_model_banner_is_added(self) -> None:
        plain = render(OverlayInput(frame=frame(), ts=0.0))
        bring_up = render(OverlayInput(frame=frame(), ts=0.0, bring_up_model=True))
        assert digest(plain) != digest(bring_up)

    def test_multiple_banners_stack(self) -> None:
        one = render(OverlayInput(frame=frame(), ts=0.0, banners=["a"]))
        two = render(OverlayInput(frame=frame(), ts=0.0, banners=["a", "b"]))
        assert digest(one) != digest(two)

    def test_vehicle_label_chip_uses_supplied_label(self) -> None:
        default = render(
            OverlayInput(frame=frame(), ts=0.0, vehicles=[obj(3, 20, 20, cls="vehicle")])
        )
        labelled = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                vehicles=[obj(3, 20, 20, cls="vehicle")],
                vehicle_labels={3: "Vehicle 12"},
            )
        )
        assert digest(default) != digest(labelled)
