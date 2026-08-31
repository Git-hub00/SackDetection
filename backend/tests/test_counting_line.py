"""The counting line as it travels from a stored 0-1 calibration to the engine choice.

No database: these exercise the pure conversion (`Calibration.from_normalised` and
`calibration_from_stored`) and the engine selector (`counting_engine_for`). The API
round-trip through the store is covered under the postgres marker in
test_per_camera_calibration.py.
"""

from __future__ import annotations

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
