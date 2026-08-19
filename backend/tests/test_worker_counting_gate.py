"""A `counts_sacks` secondary camera must actually be wired to commit — SAC-67 · FS-503.

This exists because the failure mode is invisible from every screen. Everything
downstream of this gate was built and verified in isolation — the `session_camera_counts`
table, the MAX resolution, `per_camera` and `consolidated` on the API, the load page that
names the gap between two cameras — and the worker still handed a non-Primary camera a
`ShadowSink`, which accepts a count and discards it.

The result would have been a cross-check that was visibly present and silently empty: the
load reports the Primary's figure, `consolidated` stays null because only one camera ever
wrote a tally, and nothing anywhere says the second camera was ignored. An operator who
had deliberately ticked a second camera would have had no way to discover it was doing
nothing.

Asserted on the pipeline the worker actually assembles, not on the source text of the
condition. A test that greps for `or camera.counts_sacks` passes the moment somebody
writes that string and keeps passing if they later wire it to the wrong sink.
"""

from __future__ import annotations

import pytest

from app.core.settings import load_settings
from app.models import Camera
from app.vision.camera_worker import build_pipeline
from app.vision.pipeline import ShadowSink


def _camera(*, is_primary: bool, counts_sacks: bool) -> Camera:
    return Camera(
        id=7,
        name="c",
        area_id=1,
        stream_url="rtsp://x/1",
        is_primary=is_primary,
        counts_sacks=counts_sacks,
        status="OK",
    )


def _sink(camera: Camera):  # noqa: ANN202
    return build_pipeline(load_settings(), lambda: None, camera, session_id=1).sink


@pytest.mark.parametrize(
    ("is_primary", "counts_sacks"),
    [(True, False), (False, True), (True, True)],
    ids=["the primary", "a counts_sacks secondary", "both flags"],
)
def test_a_camera_asked_to_count_is_wired_to_commit(is_primary: bool, counts_sacks: bool) -> None:
    sink = _sink(_camera(is_primary=is_primary, counts_sacks=counts_sacks))

    assert not isinstance(sink, ShadowSink), (
        "this camera was asked to count and its counts would be discarded"
    )
    # Deliberately NOT asserting `commits_events is True` here: on a SessionGatedSink it
    # is False until a session attaches (pinned by test_camera_worker.py), which is the
    # separate SAC-50 guard against counting into a closed load. The question this test
    # asks is only which sink the camera got.
    assert type(sink).__name__ == "SessionGatedSink"


def test_a_camera_asked_to_count_nothing_still_discards() -> None:
    """The other half of the rule. Widening the gate must not turn every extra view into
    a counter — two cameras on one truck is a deliberate cross-check, and a wide-angle
    second view that nobody ticked would otherwise start adding its own tally."""
    sink = _sink(_camera(is_primary=False, counts_sacks=False))

    assert isinstance(sink, ShadowSink)
    assert sink.commits_events is False
