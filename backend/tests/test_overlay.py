"""SAC-11 AC1/AC2: overlay grammar and deterministic rendering."""

from __future__ import annotations

import hashlib

import numpy as np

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
from app.vision.geometry import Box
from app.vision.observations import TrackedObject
from app.vision.overlay import (
    BANNER_BRING_UP,
    BANNER_COUNT_NOT_DURABLE,
    BANNER_PITCH_PX,
    COLOR_CHROME,
    COLOR_COUNTED,
    COLOR_CRITICAL,
    COLOR_OK,
    COLOR_PENDING,
    GHOST_STATES,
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
    def test_tokens_are_the_ux_design_hexes(self) -> None:
        """The BGR tuples hand-converted from UX §2 had drifted for three of five.

        Expected values are written out here rather than derived with the same
        helper the module uses — otherwise the assertion only proves the helper
        equals itself, and every colour could be changed with the suite green.
        """
        assert COLOR_OK == (74, 163, 22)  # #16a34a status-ok
        assert COLOR_PENDING == (12, 88, 234)  # #ea580c status-warn
        assert COLOR_COUNTED == (235, 99, 37)  # #2563eb status-info
        assert COLOR_CRITICAL == (38, 38, 220)  # #dc2626 status-critical
        assert COLOR_CHROME == (105, 85, 71)  # #475569 status-neutral

    def test_state_to_color_mapping(self) -> None:
        assert sack_color(OUTSIDE) == COLOR_OK
        assert sack_color(None) == COLOR_OK
        assert sack_color(CROSSING) == COLOR_PENDING
        assert sack_color(INSIDE_PENDING) == COLOR_PENDING
        assert sack_color(EXIT_PENDING) == COLOR_PENDING
        assert sack_color(COUNTED_INSIDE) == COLOR_COUNTED

    def test_a_counted_sack_that_went_missing_still_renders_as_counted(self) -> None:
        assert sack_color(f"{LOST_PREFIX}{COUNTED_INSIDE}") == COLOR_COUNTED
        assert sack_color(f"{LOST_PREFIX}{CROSSING}") == COLOR_PENDING
        assert sack_color(f"{LOST_PREFIX}{OUTSIDE}") == COLOR_OK

    def test_removed_renders_as_tracked_not_counted(self) -> None:
        assert sack_color(REMOVED) == COLOR_OK

    def test_an_unknown_state_is_never_drawn_as_uncounted(self) -> None:
        """Failing open to green would draw a committed sack as not counted."""
        assert sack_color("SOME_FUTURE_STATE") == COLOR_PENDING
        assert sack_color("") == COLOR_PENDING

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
        """The boxes OVERLAP and differ in colour, so draw order changes pixels.

        With disjoint boxes this test passes even with the sort removed, which is
        how it was written before — a determinism test that proved nothing.
        """
        states = {1: COUNTED_INSIDE, 2: CROSSING}
        overlapping = [obj(1, 60, 60), obj(2, 70, 70)]
        a = OverlayInput(frame=frame(), ts=0.0, sacks=list(overlapping), track_states=states)
        b = OverlayInput(
            frame=frame(), ts=0.0, sacks=list(reversed(overlapping)), track_states=states
        )
        assert digest(render(a)) == digest(render(b))

    def test_overlapping_boxes_in_different_states_do_change_pixels(self) -> None:
        """Guard for the test above: prove the overlap is actually order-sensitive."""
        first = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                sacks=[obj(1, 60, 60), obj(2, 70, 70)],
                track_states={1: COUNTED_INSIDE, 2: CROSSING},
            )
        )
        swapped_states = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                sacks=[obj(1, 60, 60), obj(2, 70, 70)],
                track_states={1: CROSSING, 2: COUNTED_INSIDE},
            )
        )
        assert digest(first) != digest(swapped_states)

    def test_vehicle_draw_order_is_normalised(self) -> None:
        vehicles = [obj(1, 40, 40, cls="vehicle"), obj(2, 50, 50, cls="vehicle")]
        a = OverlayInput(frame=frame(), ts=0.0, vehicles=list(vehicles))
        b = OverlayInput(frame=frame(), ts=0.0, vehicles=list(reversed(vehicles)))
        assert digest(render(a)) == digest(render(b))

    def test_zone_draw_order_is_normalised(self) -> None:
        """Zone labels differ in length, so their overlapping text does depend on
        draw order — with equal-length keys this test could not fail."""
        zones_a = {"vehicle-1": Box(30, 30, 150, 150), "vehicle-22-long": Box(34, 34, 154, 154)}
        zones_b = {"vehicle-22-long": Box(34, 34, 154, 154), "vehicle-1": Box(30, 30, 150, 150)}
        a = render(OverlayInput(frame=frame(), ts=0.0, zones=zones_a))
        b = render(OverlayInput(frame=frame(), ts=0.0, zones=zones_b))
        assert digest(a) == digest(b)
        single = render(
            OverlayInput(frame=frame(), ts=0.0, zones={"vehicle-1": Box(30, 30, 150, 150)})
        )
        assert digest(a) != digest(single), "both zones must actually be drawn"

    def test_banner_severity_follows_the_fs601_catalogue(self) -> None:
        """Red for an outage, orange for an advisory — UX §2 / FS-601."""
        offline = render(
            OverlayInput(
                frame=frame(), ts=0.0, banners=["Camera Offline — Sack Count May Be Incomplete"]
            )
        )
        poor = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                banners=["Poor Camera View — Counting Accuracy May Be Affected"],
            )
        )
        strip = slice(-30, None)
        assert np.all(offline[strip] == COLOR_CRITICAL, axis=2).any()
        assert np.all(poor[strip] == COLOR_PENDING, axis=2).any()
        assert not np.all(poor[strip] == COLOR_CRITICAL, axis=2).any()

    def test_a_single_banner_slot_still_shows_the_message(self) -> None:
        tiny = np.full((30, 320, 3), 128, np.uint8)
        rendered = render(OverlayInput(frame=tiny, ts=0.0, banners=["ALPHA", "BETA", "GAMMA"]))
        summary_only = render(OverlayInput(frame=tiny, ts=0.0, banners=["+3 more warnings"]))
        assert digest(rendered) != digest(summary_only), "a bare count hides every message"

    def test_flash_draw_order_is_normalised(self) -> None:
        """Evidence clips re-read flashes from the database; order is not promised."""
        flashes = [
            FlashEvent(kind="LOAD", ts=9.9, bbox=(100, 100, 140, 130)),
            FlashEvent(kind="REMOVE", ts=9.9, bbox=(105, 100, 145, 130)),
        ]
        a = OverlayInput(frame=frame(), ts=10.0, flashes=list(flashes))
        b = OverlayInput(frame=frame(), ts=10.0, flashes=list(reversed(flashes)))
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

    def test_flash_window_boundaries_are_inclusive(self) -> None:
        # Measured from 0.0 so the difference is exactly the configured 0.8 s;
        # 10.8 − 10.0 lands at 0.8000000000000007 in binary floating point and
        # would test the representation rather than the rule.
        assert self._has_flash(ts=0.8, event_ts=0.0)
        assert not self._has_flash(ts=0.81, event_ts=0.0)


FLASH_BBOX = (100.0, 100.0, 140.0, 130.0)


def flash_reference(text: str, color: tuple[int, int, int], ts: float = 10.0) -> np.ndarray:
    """What ``render`` must draw for one in-window flash, built from the spec.

    Comparing digests of two *renders* only proves LOAD and REMOVE differ — which
    they do via colour alone, so the "+1"/"−1" glyphs could be swapped, or every
    load drawn as a decrement, with the suite green. This reference pins the
    glyph, the colour and the position together.
    """
    import cv2

    canvas = render(OverlayInput(frame=frame(), ts=ts))  # everything except the flash
    fx1, fy1, fx2, _ = (int(v) for v in FLASH_BBOX)
    cv2.putText(
        canvas,
        text,
        (fx1 + (fx2 - fx1) // 2 - 10, max(20, fy1 - 10)),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.0,
        color,
        2,
        cv2.LINE_AA,
    )
    return canvas


class TestFlashGlyph:
    def test_a_load_draws_plus_one_in_the_counted_colour(self) -> None:
        rendered = render(
            OverlayInput(frame=frame(), ts=10.0, flashes=[FlashEvent("LOAD", 10.0, FLASH_BBOX)])
        )
        assert digest(rendered) == digest(flash_reference("+1", COLOR_COUNTED))

    def test_a_removal_draws_minus_one_in_the_critical_colour(self) -> None:
        rendered = render(
            OverlayInput(frame=frame(), ts=10.0, flashes=[FlashEvent("REMOVE", 10.0, FLASH_BBOX)])
        )
        assert digest(rendered) == digest(flash_reference("-1", COLOR_CRITICAL))

    def test_a_load_is_not_drawn_as_a_decrement(self) -> None:
        rendered = render(
            OverlayInput(frame=frame(), ts=10.0, flashes=[FlashEvent("LOAD", 10.0, FLASH_BBOX)])
        )
        assert digest(rendered) != digest(flash_reference("-1", COLOR_COUNTED))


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

    def test_every_ghost_state_is_excluded_including_the_lost_variants(self) -> None:
        """A ghost that goes missing must not start drawing as this session's cargo."""
        blank = digest(render(OverlayInput(frame=frame(), ts=0.0)))
        for state in (
            GHOST_INSIDE,
            GHOST_EXIT_PENDING,
            GHOST_OUTSIDE,
            f"{LOST_PREFIX}{GHOST_INSIDE}",
            f"{LOST_PREFIX}{GHOST_EXIT_PENDING}",
            f"{LOST_PREFIX}{GHOST_OUTSIDE}",
        ):
            assert state in GHOST_STATES
            rendered = render(
                OverlayInput(
                    frame=frame(), ts=0.0, sacks=[obj(9, 100, 100)], track_states={9: state}
                )
            )
            assert digest(rendered) == blank, f"{state} was drawn"


class TestCountStateAgreement:
    """MINOR-9 — the overlay must not contradict the durable count in silence."""

    def test_a_counted_track_with_no_committed_load_raises_a_banner(self) -> None:
        rendered = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                sacks=[obj(1, 100, 100)],
                track_states={1: COUNTED_INSIDE},
                loaded=0,
                net=0,
            )
        )
        plain = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                sacks=[obj(1, 100, 100)],
                track_states={1: COUNTED_INSIDE},
                loaded=1,
                net=1,
            )
        )
        assert digest(rendered) != digest(plain)
        assert BANNER_COUNT_NOT_DURABLE == "Count not saved — displayed total may be stale"

    def test_a_shadow_camera_is_exempt(self) -> None:
        """FS-501: a secondary's FSM counts by design while nothing commits."""
        shadow = OverlayInput(
            frame=frame(),
            ts=0.0,
            sacks=[obj(1, 100, 100)],
            track_states={1: COUNTED_INSIDE},
            loaded=0,
            commits_enabled=False,
        )
        primary_ok = OverlayInput(
            frame=frame(),
            ts=0.0,
            sacks=[obj(1, 100, 100)],
            track_states={1: COUNTED_INSIDE},
            loaded=1,
            commits_enabled=False,
        )
        # Neither renders the warning, so only the count text differs.
        assert digest(render(shadow)) != digest(render(primary_ok))
        contradicting = OverlayInput(**{**shadow.__dict__, "commits_enabled": True})
        assert digest(render(shadow)) != digest(render(contradicting))

    def test_no_banner_when_nothing_is_counted_yet(self) -> None:
        """An in-flight track with no committed count is not a contradiction."""
        crossing = render(
            OverlayInput(
                frame=frame(), ts=0.0, sacks=[obj(1, 100, 100)], track_states={1: CROSSING}
            )
        )
        counted_with_nothing_durable = render(
            OverlayInput(
                frame=frame(),
                ts=0.0,
                sacks=[obj(1, 100, 100)],
                track_states={1: COUNTED_INSIDE},
                loaded=0,
            )
        )
        # Only the second raises the warning banner, so the two must differ in the
        # banner strip rather than merely somewhere.
        assert digest(crossing[-30:, :]) != digest(counted_with_nothing_durable[-30:, :])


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

    def test_loaded_and_removed_are_not_interchangeable(self) -> None:
        """Swapping the two operands must not be invisible."""
        a = render(OverlayInput(frame=frame(), ts=0.0, net=5, loaded=9, removed=4))
        b = render(OverlayInput(frame=frame(), ts=0.0, net=5, loaded=4, removed=9))
        assert digest(a) != digest(b)

    def test_the_count_block_is_rendered_from_the_spec(self) -> None:
        """The largest number on the frame, pinned against a reference render.

        Digest-difference tests could not catch a negated NET or operands swapped
        inside the format string — both change nothing about *which* inputs differ.
        """
        import cv2

        canvas = frame()
        font = cv2.FONT_HERSHEY_SIMPLEX
        style = OverlayStyle()
        cv2.putText(
            canvas, "NET 7", (12, 40), font, style.count_font_scale, (255, 255, 255), 3, cv2.LINE_AA
        )
        cv2.putText(
            canvas,
            "loaded 9  removed 2",
            (12, 64),
            font,
            style.font_scale,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        rendered = render(OverlayInput(frame=frame(), ts=0.0, net=7, loaded=9, removed=2))
        assert digest(rendered) == digest(canvas)

    def test_a_negated_net_would_be_caught(self) -> None:
        import cv2

        wrong = frame()
        cv2.putText(
            wrong,
            "NET -7",
            (12, 40),
            cv2.FONT_HERSHEY_SIMPLEX,
            OverlayStyle().count_font_scale,
            (255, 255, 255),
            3,
            cv2.LINE_AA,
        )
        cv2.putText(
            wrong,
            "loaded 9  removed 2",
            (12, 64),
            cv2.FONT_HERSHEY_SIMPLEX,
            OverlayStyle().font_scale,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        rendered = render(OverlayInput(frame=frame(), ts=0.0, net=7, loaded=9, removed=2))
        assert digest(rendered) != digest(wrong)

    def test_net_is_top_left_and_larger_than_the_breakdown(self) -> None:
        """UX principle 1 — net is the number the operator reads first."""
        rendered = render(OverlayInput(frame=frame(), ts=0.0, net=7, loaded=9, removed=2))
        white = np.argwhere(np.all(rendered == 255, axis=2))
        assert white.size > 0
        height, width = rendered.shape[:2]
        assert white[:, 0].max() < height // 2, "count block must stay in the top half"
        # The headline row (the large NET, drawn with its baseline at y=40) is what must sit
        # in the top-left corner where the eye lands first. The breakdown beneath it —
        # "loaded 9  removed 2" — is smaller but longer and legitimately runs past the
        # horizontal midline, so the left-half rule is asserted on the headline alone.
        headline = white[white[:, 0] < 48]
        assert headline.size > 0, "the NET headline must be drawn"
        assert headline[:, 1].max() < width // 2, "the NET headline must stay in the left half"
        default = OverlayStyle()
        assert default.count_font_scale > default.font_scale

    def test_banners_stack_upwards_from_the_bottom(self) -> None:
        one = render(OverlayInput(frame=frame(), ts=0.0, banners=["ALPHA"]))
        two = render(OverlayInput(frame=frame(), ts=0.0, banners=["ALPHA", "BETA"]))
        height = one.shape[0]
        bottom_band = slice(height - BANNER_PITCH_PX, height)
        above_band = slice(height - 2 * BANNER_PITCH_PX, height - BANNER_PITCH_PX)
        # The first banner keeps its place when a second is added…
        assert digest(one[bottom_band]) == digest(two[bottom_band])
        # …and the second one lands directly above it, not off the frame.
        assert digest(one[above_band]) != digest(two[above_band])

    def test_more_banners_than_fit_are_summarised_not_dropped(self) -> None:
        tall_enough = 12
        many = [f"WARNING {index}" for index in range(tall_enough)]
        small = render(
            OverlayInput(frame=np.full((120, 320, 3), 128, np.uint8), ts=0.0, banners=many)
        )
        # Nothing may be drawn above the top edge; the summary chip replaces the tail.
        assert small.shape == (120, 320, 3)
        room = max(1, (120 - 12) // BANNER_PITCH_PX)
        assert room < tall_enough, "the fixture must actually overflow"
        fewer = render(
            OverlayInput(frame=np.full((120, 320, 3), 128, np.uint8), ts=0.0, banners=many[:room])
        )
        assert digest(small) != digest(fewer), "the overflow must be visible as a summary"

    def test_a_long_banner_is_truncated_rather_than_running_off_the_frame(self) -> None:
        """Asserted on the chip's own rows: a whole-column check can never fail,
        because a chip is ~23 rows of a 240-row frame."""
        narrow = np.full((240, 200, 3), 128, np.uint8)
        rendered = render(OverlayInput(frame=narrow, ts=0.0, banners=["A" * 400]))
        assert rendered.shape == (240, 200, 3)
        painted = np.all(rendered[-30:, :] == COLOR_CRITICAL, axis=2)
        assert painted.any(), "the chip must be drawn at all"
        # The discriminating evidence is the text, not the chip fill: on a canvas
        # wide enough to need no truncation the same banner renders different
        # pixels in the same columns. Without truncation OpenCV would clip the
        # rectangle to the frame and these would match.
        untruncated = render(
            OverlayInput(frame=np.full((240, 900, 3), 128, np.uint8), ts=0.0, banners=["A" * 400])
        )
        assert digest(rendered[-30:, :200]) != digest(untruncated[-30:, :200])

    def test_bring_up_banner_text_is_pinned(self) -> None:
        assert BANNER_BRING_UP == "Bring-up model — counts not production-valid"

    def test_session_status_is_burned_in(self) -> None:
        """FR-1307 lists session status among the required overlay elements."""
        plain = render(OverlayInput(frame=frame(), ts=0.0))
        with_status = render(OverlayInput(frame=frame(), ts=0.0, session_status="ACTIVE"))
        assert digest(plain) != digest(with_status)
        other = render(OverlayInput(frame=frame(), ts=0.0, session_status="DEPARTING"))
        assert digest(with_status) != digest(other)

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


class TestTheLiveViewDoesNotDuplicateTheDashboard:
    """SAC-52: the running total and the banners leave the LIVE pixels.

    The dashboard prints the same three figures beside the video, at a size readable
    across a room, and the same server-built banner list directly under it. Two copies
    of one number in one glance is clutter, and the pixel copy is the one rendered at
    video resolution inside a moving picture.

    Only the live path. An evidence clip or an annotated upload is looked at away from
    any dashboard months later, so it must carry its own numbers (FR-1307) — which is
    why these are style flags rather than a change to the renderer.
    """

    @staticmethod
    def _frame():  # noqa: ANN205
        import numpy as np

        return np.zeros((240, 320, 3), dtype=np.uint8)

    def _render(self, **style_kwargs):  # noqa: ANN003, ANN202
        from app.vision.overlay import OverlayInput, OverlayStyle, render

        overlay = OverlayInput(
            frame=self._frame(),
            ts=10.0,
            net=7,
            loaded=9,
            removed=2,
            banners=["Poor Camera View — Counting Accuracy May Be Affected"],
        )
        return render(overlay, OverlayStyle(**style_kwargs))

    def test_by_default_everything_is_burned_in(self) -> None:
        """The default has to stay the full overlay: a saved artefact that silently lost
        its numbers would be undiagnosable months later."""
        assert self._render().any(), "nothing was drawn at all"

    def test_the_live_style_draws_less_than_the_default(self) -> None:
        """Compared as PIXELS, not by inspecting flags. A test that asserted the flag
        was False would pass while the renderer ignored it."""
        full = self._render()
        live = self._render(show_counters=False, show_banners=False)
        assert int(live.astype(int).sum()) < int(full.astype(int).sum())

    def test_the_top_left_is_clear_without_the_counters(self) -> None:
        """Where `NET 7` is drawn. An empty region there is the assertion that the text
        is genuinely absent rather than merely different."""
        live = self._render(show_counters=False)
        assert not live[0:70, 0:200].any(), "the counter block is still drawn"

    def test_the_bottom_is_clear_without_the_banners(self) -> None:
        live = self._render(show_banners=False)
        assert not live[200:240, 0:320].any(), "a banner chip is still drawn"

    def test_the_live_worker_asks_for_the_stripped_style(self) -> None:
        """The flags are worthless if the one caller that needs them does not pass them.

        Asserted on the pipeline the live worker actually builds, not on a hand-made
        style object — the same trap as SAC-25's `may_shed`, where a correct flag went
        unused because nothing checked the caller.
        """
        from app.core.settings import load_settings
        from app.models import Camera
        from app.vision.camera_worker import build_pipeline

        camera = Camera(
            id=1,
            name="live",
            area_id=1,
            stream_url="rtsp://phone/live",
            is_primary=True,
            status="OK",
            below_floor=False,
        )
        pipeline = build_pipeline(load_settings(), lambda: None, camera, session_id=0)
        assert pipeline.overlay_style is not None
        assert pipeline.overlay_style.show_counters is False
        assert pipeline.overlay_style.show_banners is False
        # Boxes and the counting zone STAY: they are what makes the picture worth
        # watching, and the operator asked to see the detection.
        assert pipeline.overlay_style.show_zones is True

    def test_the_upload_worker_keeps_them(self) -> None:
        """The other side of the same coin: an annotated download must be
        self-describing, so it keeps its burned-in totals."""
        from pathlib import Path

        from app.core.settings import load_settings
        from app.services.upload_worker_main import build_pipeline_factory

        pipeline = build_pipeline_factory(load_settings(), lambda: None)(
            session_id=1, path=Path("unused.mp4")
        )
        style = pipeline.overlay_style
        assert style is None or (style.show_counters and style.show_banners)


class TestTheCountFlashStaysOnTheVideo:
    """SAC-55: the "+1" pops on the sack even though the total moved to the dashboard.

    SAC-52 turned the flash off along with the running total, treating both as
    duplicates of what the dashboard shows. The total is a duplicate. The flash is not:
    it is the only thing that says WHICH sack was counted and WHEN, attached to a place
    in the picture, and no figure printed beside the video can say that.

    The operator's report was exactly that loss — "it detects but nothing shows the +1".
    """

    @staticmethod
    def _render(**style_kwargs):  # noqa: ANN003, ANN205
        import numpy as np

        from app.vision.overlay import FlashEvent, OverlayInput, OverlayStyle, render

        overlay = OverlayInput(
            frame=np.zeros((240, 320, 3), dtype=np.uint8),
            ts=10.0,
            net=3,
            loaded=3,
            flashes=[FlashEvent(kind="LOAD", ts=9.9, bbox=(100.0, 120.0, 180.0, 200.0))],
        )
        return render(overlay, OverlayStyle(**style_kwargs))

    def test_the_flash_survives_switching_the_total_off(self) -> None:
        """The whole point. Both off draws nothing; the flash alone must still draw."""
        stripped = self._render(show_counters=False, show_banners=False, show_flashes=False)
        with_flash = self._render(show_counters=False, show_banners=False, show_flashes=True)
        assert int(with_flash.astype(int).sum()) > int(stripped.astype(int).sum())

    def test_it_is_drawn_at_the_sack_not_in_a_corner(self) -> None:
        """Above the box it belongs to. A "+1" in a corner is just another counter."""
        frame = self._render(show_counters=False, show_banners=False)
        # The flash is written just above the bbox top (y=120), around its centre x.
        assert frame[95:125, 110:180].any(), "nothing was drawn near the counted sack"

    def test_the_total_can_be_off_while_the_flash_is_on(self) -> None:
        """The two flags are independent, which is the fix. Asserted on pixels: the
        top-left counter block must be empty while the flash region is not."""
        frame = self._render(show_counters=False, show_flashes=True)
        assert not frame[0:70, 0:200].any(), "the running total came back with the flash"
        assert frame[95:125, 110:180].any()

    def test_the_live_worker_keeps_the_flash_and_widens_its_window(self) -> None:
        """At ~1.8 fps a 0.8 s flash can fall entirely between two analysed frames and
        never be drawn — the flash would be "enabled" and invisible, which is the same
        outcome the operator reported."""
        from app.core.settings import load_settings
        from app.models import Camera
        from app.vision.camera_worker import build_pipeline

        camera = Camera(
            id=1,
            name="live",
            area_id=1,
            stream_url="rtsp://phone/live",
            is_primary=True,
            status="OK",
            below_floor=False,
        )
        style = build_pipeline(load_settings(), lambda: None, camera, session_id=0).overlay_style
        assert style is not None
        assert style.show_flashes is True
        assert style.show_counters is False, "the total belongs to the dashboard now"
        # Two analysed frames at the deployed rate is ~1.1 s; the window has to exceed
        # that or a flash lands in the gap.
        assert style.flash_ms >= 1500, style.flash_ms
