"""SAC-48: "waiting for the camera to start" reaches the screen, without any frames.

SAC-47 taught the source to tell two states apart and exposed the flag. It did not carry
the distinction to the operator, and the reason it did not is the thing these tests exist
to pin: **the worker reports its health from `on_frame`, and this state is true exactly
when no frames are arriving.** Anything driven by a frame callback cannot report it, so a
test that feeds frames and then checks the banner would pass against a build where the
waiting state is never written at all.

So the source-side test drives the reconnect loop with a capture that never yields, and
the API-side tests write the row directly and read the endpoint — neither of them touches
a frame.
"""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

import pytest

from app.core.db import make_session_factory
from app.models import Camera, LoadingArea, SystemState
from app.services.recovery import WAITING_KEY
from app.vision.health import BANNER_OFFLINE, BANNER_WAITING
from app.vision.overlay import COLOR_CRITICAL, COLOR_PENDING, banner_color
from app.vision.stream import RtspSource, Sampler
from tests.dbutil import fresh_migrated_engine


class _NeverOpens:
    """A capture that opens and immediately yields nothing — a server with no publisher."""

    def __init__(self, *_: Any, **__: Any) -> None:
        self.released = False

    def isOpened(self) -> bool:  # noqa: N802 - OpenCV's name
        return True

    def read(self) -> tuple[bool, Any]:
        return False, None

    def get(self, _prop: int) -> float:
        return 0.0

    def set(self, *_: Any) -> bool:
        return True

    def release(self) -> None:
        self.released = True


class TestTheSourceReportsWaitingWithoutAnyFrames:
    def _drive(self, *, reachable: bool, max_reconnects: int = 2) -> list[bool]:
        seen: list[bool] = []
        source = RtspSource(
            "rtsp://camera.invalid/live",
            sampler=Sampler(pipeline_fps=10, may_shed=False),
            capture_factory=lambda *_a, **_k: _NeverOpens(),
            sleep=lambda _s: None,
            max_reconnects=max_reconnects,
            reachable=lambda: reachable,
            on_waiting=seen.append,
            spawn=_immediate_spawn,
        )
        list(source.frames())
        return seen

    def test_a_reachable_server_with_no_publisher_reports_waiting(self) -> None:
        # The whole point: not one frame was produced, and the state still reached the
        # caller. This is what SAC-47 left undone.
        assert self._drive(reachable=True)[:1] == [True]

    def test_an_unreachable_server_does_not_report_waiting(self) -> None:
        # "Cannot be reached" must stay "cannot be reached" — reporting the waiting
        # sentence here would send somebody to press start on a phone that is fine while
        # the network is not.
        assert self._drive(reachable=False) == []

    def test_it_is_reported_once_per_change_not_once_per_poll(self) -> None:
        """A camera left waiting all morning writes one row, not thousands.

        Edge-triggered on purpose. Level-triggered, this would be a database write every
        `idle_poll_s` for as long as somebody leaves the phone switched off — which on an
        appliance with a 95% storage stop is a way to fill a disk with the news that
        nothing is happening.
        """
        assert self._drive(reachable=True, max_reconnects=6) == [True]

    def test_the_log_line_is_also_edge_triggered(self, caplog: Any) -> None:
        """Observed on the deployed VM: one line every three seconds, for ever.

        SAC-47's guard was `if backoff == 0`, and `backoff` deliberately stays 0 for the
        whole wait — so the guard never closed. About 29,000 lines a day for a phone left
        switched off, which is the same disk-filling failure the edge trigger on
        `on_waiting` exists to avoid.
        """
        import logging

        with caplog.at_level(logging.INFO):
            self._drive(reachable=True, max_reconnects=6)
        lines = [r for r in caplog.records if "stream_waiting_for_publisher" in r.getMessage()]
        assert len(lines) <= 1, f"logged {len(lines)} times for one continuous wait"

    def test_a_reporting_failure_does_not_stop_the_stream(self) -> None:
        # The camera is the product; the banner is a description of it. A broken reporter
        # must not take the stream down with it.
        def boom(_waiting: bool) -> None:
            raise RuntimeError("redis is down")

        source = RtspSource(
            "rtsp://camera.invalid/live",
            sampler=Sampler(pipeline_fps=10, may_shed=False),
            capture_factory=lambda *_a, **_k: _NeverOpens(),
            sleep=lambda _s: None,
            max_reconnects=2,
            reachable=lambda: True,
            on_waiting=boom,
            spawn=_immediate_spawn,
        )
        assert list(source.frames()) == []


def _immediate_spawn(target: Any) -> Any:
    """Run the drainer inline so the loop is deterministic and nothing is left running."""

    class _Done:
        def join(self, timeout: float | None = None) -> None:  # noqa: ARG002
            return None

        def is_alive(self) -> bool:
            return False

    target()
    return _Done()


class TestTheBannerIsAnAdvisoryNotAnOutage:
    def test_waiting_is_orange_and_offline_is_red(self) -> None:
        # AC3. Asserted through `banner_color` — the function the renderer and the
        # dashboard both use — rather than by rendering a frame and sampling pixels, which
        # is why this classification went unchecked before SAC-45 extracted it.
        assert banner_color(BANNER_WAITING) == COLOR_PENDING
        assert banner_color(BANNER_OFFLINE) == COLOR_CRITICAL

    def test_the_two_sentences_are_different(self) -> None:
        # If these ever collapsed into one string the whole ticket would be undone while
        # every other test still passed.
        assert BANNER_WAITING != BANNER_OFFLINE
        assert "Waiting for the camera" in BANNER_WAITING


pytestmark_api = pytest.mark.postgres


@pytest.mark.postgres
class TestTheDashboardSaysWaitingRatherThanOffline:
    @pytest.fixture()
    def factory(self) -> Any:
        return make_session_factory(fresh_migrated_engine(os.environ["DATABASE_URL"]))

    def _camera(self, factory: Any, *, waiting: bool | None) -> int:
        with factory() as db:
            area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            camera = Camera(
                name=f"Cam {uuid4().hex[:8]}",
                area_id=area.id,
                stream_url="rtsp://camera.invalid/live",
                is_primary=True,
                status="OFFLINE",
            )
            db.add(camera)
            db.flush()
            if waiting is not None:
                db.add(
                    SystemState(
                        key=WAITING_KEY.format(camera_id=camera.id), value={"waiting": waiting}
                    )
                )
            db.commit()
            return int(camera.id)

    def _banners(self, factory: Any, camera_id: int) -> list[str]:
        from app.api.routers.system import _banners_for, _waiting_cameras
        from app.core.settings import load_settings

        settings = load_settings()
        with factory() as db:
            camera = db.get(Camera, camera_id)
            assert camera is not None
            waiting = _waiting_cameras(db, [camera_id])
            return _banners_for(camera, settings, waiting=camera_id in waiting)

    def test_a_waiting_camera_says_waiting(self, factory: Any) -> None:
        camera_id = self._camera(factory, waiting=True)
        banners = self._banners(factory, camera_id)
        assert BANNER_WAITING in banners
        # REPLACES rather than joins. Both at once reads as self-contradictory — "cannot be
        # reached" beside "press start on the phone" — and the operator has to guess.
        assert BANNER_OFFLINE not in banners

    def test_an_offline_camera_still_says_offline(self, factory: Any) -> None:
        camera_id = self._camera(factory, waiting=None)
        banners = self._banners(factory, camera_id)
        assert BANNER_OFFLINE in banners
        assert BANNER_WAITING not in banners

    def test_a_cleared_flag_goes_back_to_offline(self, factory: Any) -> None:
        # AC5. The worker writes False when frames arrive and when it stops, so a stale
        # "press start" must not outlive the state it describes.
        camera_id = self._camera(factory, waiting=False)
        assert BANNER_OFFLINE in self._banners(factory, camera_id)

    def test_a_malformed_row_is_treated_as_not_waiting(self, factory: Any) -> None:
        # The value comes out of a JSONB column a human can edit with psql. Anything
        # unrecognisable falls back to the truthful, less specific sentence rather than
        # raising and taking the camera list down with it.
        camera_id = self._camera(factory, waiting=None)
        with factory() as db:
            db.add(SystemState(key=WAITING_KEY.format(camera_id=camera_id), value={"junk": 1}))
            db.commit()
        assert BANNER_OFFLINE in self._banners(factory, camera_id)
