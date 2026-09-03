"""The counting line as it travels from a stored 0-1 calibration to the engine choice.

No database: these exercise the pure conversion (`Calibration.from_normalised` and
`calibration_from_stored`) and the engine selector (`counting_engine_for`). The API
round-trip through the store is covered under the postgres marker in
test_per_camera_calibration.py.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.vision.calibration_store import calibration_from_stored
from app.vision.counting_fsm import CountingFsm, FsmParams
from app.vision.line_counter import LineCrossingCounter
from app.vision.pipeline import Calibration, counting_engine_for

_WATCHED = [(0.02, 0.02), (0.98, 0.02), (0.98, 0.98), (0.02, 0.98)]
_BAND = (0.30, 0.95)


def _params() -> FsmParams:
    from app.core.settings import load_settings

    settings = load_settings()
    return FsmParams.from_config(settings.fsm, settings.pipeline)


def _calibration_with_line(line: dict | None) -> Calibration:
    return Calibration.from_normalised(_WATCHED, _BAND, width=636, height=360, counting_line=line)


def test_a_drawn_line_scales_to_pixels_and_fixes_the_in_side() -> None:
    cal = _calibration_with_line({"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]})
    assert cal.counts_on_a_line
    assert cal.counting_line.p1 == (318.0, 0.0)
    assert cal.counting_line.p2 == (318.0, 360.0)
    # The right side was marked "in"; on this vertical line that is in_sign -1.
    assert cal.counting_line.in_sign == -1
    assert cal.counting_line.margin_px > 0


def test_no_line_keeps_the_camera_on_bed_counting() -> None:
    cal = _calibration_with_line(None)
    assert cal.counting_line is None
    assert cal.counts_on_a_line is False


def test_a_line_with_coincident_ends_is_refused() -> None:
    with pytest.raises(ValueError, match="counting line"):
        _calibration_with_line({"a": [0.5, 0.5], "b": [0.5, 0.5], "inside": [0.9, 0.5]})


def test_a_marked_side_that_lies_on_the_line_is_refused() -> None:
    # The inside point sits exactly on a valid two-ended line, so it picks out neither
    # side. That must be refused (in_sign 0 -> degenerate), not silently defaulted to a
    # direction — otherwise the count direction is arbitrary and the documented 422 is dead.
    with pytest.raises(ValueError, match="counting line"):
        _calibration_with_line({"a": [0.4, 0.5], "b": [0.6, 0.5], "inside": [0.5, 0.5]})


def test_stored_calibration_round_trips_the_line() -> None:
    stored = {
        "current": {
            "loading_zone": _WATCHED,
            "bed_band": {"y1": _BAND[0], "y2": _BAND[1]},
            "fixed_bed_zone": None,
            "counting_line": {"a": [0.4, 0.0], "b": [0.6, 1.0], "inside": [0.95, 0.5]},
        }
    }
    cal = calibration_from_stored(stored, 636, 360)
    assert cal.counts_on_a_line
    # A calibration saved before the line option existed simply has none.
    older = calibration_from_stored(
        {"current": {"loading_zone": _WATCHED, "bed_band": {"y1": 0.3, "y2": 0.95}}}, 636, 360
    )
    assert older.counts_on_a_line is False


def test_engine_selector_picks_the_line_counter_only_when_a_line_is_drawn() -> None:
    params = _params()
    with_line = _calibration_with_line({"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]})
    without = _calibration_with_line(None)
    assert isinstance(counting_engine_for(with_line, params), LineCrossingCounter)
    assert isinstance(counting_engine_for(without, params), CountingFsm)


class TestTheLineInUseAndTheBooleanCannotDisagree:
    """SAC-133. `counts_on_a_line` used to be the only answer, and it is the wrong shape.

    A caller that needs the line itself learned nothing usable from a boolean: `counting_line`
    reads `CountingLine | None` on the very next line, and no checker can see that a boolean
    property already excluded the None. Both call sites in `pipeline.py` did exactly that and
    both were type errors — three of the six that had `mypy app` failing on main.

    `counting_line_in_use` returns the line, and `counts_on_a_line` is now defined FROM it, so
    the two answer one question rather than two that can drift. These pin that they agree on
    every case there is, because "defined from it" is a property of today's four lines of code
    and nothing else enforces it.
    """

    def test_a_drawn_line_is_the_line_in_use(self) -> None:
        cal = _calibration_with_line({"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]})
        assert cal.counting_line_in_use is cal.counting_line
        assert cal.counts_on_a_line is True

    def test_no_line_means_no_line_in_use(self) -> None:
        cal = _calibration_with_line(None)
        assert cal.counting_line_in_use is None
        assert cal.counts_on_a_line is False

    def test_a_degenerate_line_is_not_a_line_in_use(self) -> None:
        """The half of the condition that `from_normalised` can never reach — SAC-133 round 1.

        Review dropped `is_degenerate()` from `counting_line_in_use` and nothing failed, and
        that is not a gap in the tests so much as a fact about the type: `Calibration.validate`
        refuses a degenerate counting line outright (`pipeline.py:318`, "the counting line's
        two ends are in the same place"), so no constructor and no `replace()` can produce one.
        The clause was equally unreachable in the `counts_on_a_line` it replaced.

        It is kept rather than deleted because deleting it would be a behaviour change smuggled
        into a typing fix, and it is pinned here rather than left as dead code that reads as
        covered. The state is built by going around the frozen dataclass, which is the only way
        to build it at all — and is the point: if validation is ever relaxed, this clause is
        what stops a zero-length line being counted on, and this test is what keeps it.
        """
        cal = _calibration_with_line({"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]})
        assert cal.counting_line is not None
        collapsed = replace(cal.counting_line, p2=cal.counting_line.p1)
        assert collapsed.is_degenerate()
        object.__setattr__(cal, "counting_line", collapsed)  # validation forbids this state

        assert cal.counting_line_in_use is None
        assert cal.counts_on_a_line is False
        assert isinstance(counting_engine_for(cal, _params()), CountingFsm)

    def test_validation_is_what_makes_that_state_unbuildable(self) -> None:
        """And the reason the test above needs a bypass, so it cannot rot into a mystery."""
        with pytest.raises(ValueError, match="counting line"):
            _calibration_with_line({"a": [0.5, 0.5], "b": [0.5, 0.5], "inside": [0.9, 0.5]})

    def test_the_boolean_is_the_line_in_use_being_present_in_both_directions(self) -> None:
        """The agreement itself, so redefining either one apart from the other fails here."""
        for line in (
            None,
            {"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]},
            {"a": [0.4, 0.0], "b": [0.6, 1.0], "inside": [0.95, 0.5]},
        ):
            cal = _calibration_with_line(line)
            assert cal.counts_on_a_line == (cal.counting_line_in_use is not None), line

    def test_the_engine_selector_reads_the_line_in_use(self) -> None:
        """The behaviour that the narrowing had to leave untouched: which engine is chosen."""
        params = _params()
        with_line = _calibration_with_line({"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]})
        assert isinstance(counting_engine_for(with_line, params), LineCrossingCounter)
        assert isinstance(counting_engine_for(_calibration_with_line(None), params), CountingFsm)

    def test_the_engine_is_handed_the_same_line_object_the_property_reports(self) -> None:
        """Not merely the right CLASS — the right line, or the overlay and the counter differ."""
        cal = _calibration_with_line({"a": [0.5, 0.0], "b": [0.5, 1.0], "inside": [0.9, 0.5]})
        engine = counting_engine_for(cal, _params())
        assert isinstance(engine, LineCrossingCounter)
        assert engine.line is cal.counting_line_in_use
