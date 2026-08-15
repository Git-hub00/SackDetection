"""FS-901 first/final vehicle images (FR-1303).

What these tests are actually protecting:

* **The final image survives a truck that leaves between two samples.** Scoring runs
  at 2 Hz to stay inside the frame budget, so without the unscored fallback the
  "final state" picture would be a lottery on departure timing — and departure is
  precisely when it matters.
* **A missing image is stated, not merely absent.** "not captured" on the screen has
  four possible causes and an operator's next action differs for each. The session
  note names which one it was.
* **The stills never auto-expire.** `retention_until` is NULL by FS-904, and a
  regression here silently deletes evidence 90 days after the argument starts.
* **No picture is written twice under two labels.** A one-frame session writing the
  same image as both "first sighting" and "final state" implies two observations
  where there was one.
"""

from __future__ import annotations

import os
from typing import Any

import numpy as np
import pytest
import sqlalchemy as sa

from app.models import MediaAsset, SessionRow
from app.services.vehicle_images import (
    NOTE_NO_VEHICLE_IMAGE,
    VehicleImageCapture,
    score_frame,
    sharpness_of,
)
from app.vision.observations import TrackedObject
from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: sa.engine.Engine) -> Any:
    from app.core.db import make_session_factory

    return make_session_factory(engine)


@pytest.fixture()
def session_id(factory: Any) -> int:
    with factory() as db:
        row = SessionRow(type="LIVE", vehicle_label="Vehicle 1", status="ACTIVE")
        db.add(row)
        db.commit()
        return int(row.id)


def vehicle(bbox: tuple[float, float, float, float], confidence: float = 0.9) -> TrackedObject:
    return TrackedObject(track_id=1, class_name="vehicle", bbox=bbox, confidence=confidence)


def noisy(width: int = 320, height: int = 240, *, seed: int = 0) -> Any:
    """A frame with real texture — a flat colour has zero sharpness by definition."""
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (height, width, 3), dtype=np.uint8)


def blurred(width: int = 320, height: int = 240) -> Any:
    """A frame with almost no high-frequency content."""
    return np.full((height, width, 3), 128, dtype=np.uint8)


def assets(factory: Any, session_id: int) -> list[MediaAsset]:
    with factory() as db:
        return list(
            db.execute(
                sa.select(MediaAsset)
                .where(MediaAsset.session_id == session_id)
                .order_by(MediaAsset.kind)
            ).scalars()
        )


class TestScoring:
    def test_a_frame_with_no_vehicle_scores_nothing(self) -> None:
        assert score_frame(noisy(), []) is None

    def test_a_low_confidence_detection_is_not_worth_a_still(self) -> None:
        assert score_frame(noisy(), [vehicle((0, 0, 100, 100), confidence=0.10)]) is None

    def test_a_closer_vehicle_beats_a_distant_one(self) -> None:
        """Area matters: a truck filling the frame is the useful picture."""
        frame = noisy()
        near = score_frame(frame, [vehicle((10, 10, 310, 230))])
        far = score_frame(frame, [vehicle((10, 10, 60, 50))])
        assert near is not None and far is not None
        assert near.score > far.score

    def test_a_sharp_frame_beats_a_blurred_one_of_the_same_vehicle(self) -> None:
        box = (10, 10, 310, 230)
        sharp = score_frame(noisy(), [vehicle(box)])
        soft = score_frame(blurred(), [vehicle(box)])
        assert sharp is not None and soft is not None
        assert sharp.score > soft.score

    def test_sharpness_never_raises_on_something_that_is_not_an_image(self) -> None:
        """An unscorable frame must lose the comparison, not stop the capture."""
        assert sharpness_of("not an image") == 0.0

    def test_the_reason_a_frame_won_is_recorded(self) -> None:
        candidate = score_frame(noisy(), [vehicle((10, 10, 310, 230))])
        assert candidate is not None
        meta = candidate.as_meta()
        assert set(meta) == {"score", "confidence", "area_fraction", "sharpness", "scored"}
        assert meta["scored"] is True


class TestCapture:
    def test_first_and_final_are_written_and_never_expire(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        capture.offer(0.0, noisy(seed=1), [vehicle((10, 10, 200, 180))])
        # Later, and a better view: a bigger vehicle box.
        capture.offer(30.0, noisy(seed=2), [vehicle((5, 5, 315, 235))])
        written = capture.session_closed(31.0)

        assert len(written) == 2
        rows = assets(factory, session_id)
        assert [row.kind for row in rows] == ["IMAGE_FINAL", "IMAGE_FIRST"]
        for row in rows:
            assert row.size_bytes > 0
            # FS-904: first/final images are never auto-expired.
            assert row.retention_until is None
            assert row.meta and "score" in row.meta

    def test_the_first_image_comes_from_the_arrival_window_only(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """A better view 30 s in is the *final* image, not the first sighting.

        Letting a late frame win "first sighting" would quietly answer a different
        question than the one the label asks.
        """
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=100.0)
        capture.offer(101.0, noisy(seed=3), [vehicle((10, 10, 120, 100))])  # in window
        capture.offer(130.0, noisy(seed=4), [vehicle((5, 5, 315, 235))])  # much better
        capture.session_closed(131.0)

        by_kind = {row.kind: row for row in assets(factory, session_id)}
        assert by_kind["IMAGE_FIRST"].meta["area_fraction"] < 0.6
        assert by_kind["IMAGE_FINAL"].meta["area_fraction"] > 0.9

    def test_a_departure_between_samples_still_leaves_a_final_image(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """The whole reason the unscored fallback exists.

        Scoring runs at 2 Hz. A truck that pulls away 0.1 s after the last sample
        would otherwise take the only frame of itself with it.
        """
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        # One scored frame at t=0, then a frame too soon after it to be scored, then
        # the session ends.
        capture.offer(0.0, noisy(seed=5), [vehicle((10, 10, 100, 90))])
        capture.offer(0.1, noisy(seed=6), [vehicle((10, 10, 300, 220))])
        capture.session_closed(0.2)

        kinds = {row.kind for row in assets(factory, session_id)}
        assert "IMAGE_FINAL" in kinds, "the fallback frame must be written"

    def test_one_frame_is_not_written_twice_under_two_labels(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        capture.offer(0.0, noisy(seed=7), [vehicle((10, 10, 300, 220))])
        capture.session_closed(1.0)

        rows = assets(factory, session_id)
        assert [row.kind for row in rows] == ["IMAGE_FIRST"], (
            "one observation must not be presented as two"
        )

    def test_a_session_that_never_saw_a_vehicle_says_so(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """The absence is written down; "not captured" on screen is ambiguous alone."""
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        capture.offer(1.0, noisy(seed=8), [])  # sacks only, no truck in view
        assert capture.session_closed(2.0) == []

        with factory() as db:
            notes = db.get(SessionRow, session_id).notes or []
        assert [note["kind"] for note in notes] == [NOTE_NO_VEHICLE_IMAGE]
        assert "no frame" in notes[0]["message"]

    def test_offers_before_a_session_opens_are_ignored(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """A camera runs long before any truck arrives; those frames belong to nothing."""
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.offer(1.0, noisy(seed=9), [vehicle((10, 10, 300, 220))])
        assert capture.session_closed(2.0) == []
        assert assets(factory, session_id) == []

    def test_closing_twice_does_not_write_a_second_pair(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """`run()`'s finally block can fire after a close on the assignment channel."""
        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        capture.offer(0.0, noisy(seed=10), [vehicle((10, 10, 300, 220))])
        first = capture.session_closed(1.0)
        second = capture.session_closed(2.0)

        assert first and second == []
        assert len(assets(factory, session_id)) == 1

    def test_a_new_session_does_not_inherit_the_previous_one_s_frames(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """Truck 2's arrival photo must not be a picture of truck 1."""
        with factory() as db:
            second = SessionRow(type="LIVE", vehicle_label="Vehicle 2", status="ACTIVE")
            db.add(second)
            db.commit()
            second_id = int(second.id)

        capture = VehicleImageCapture(factory, tmp_path, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        capture.offer(0.0, noisy(seed=11), [vehicle((10, 10, 300, 220))])
        capture.session_closed(1.0)

        capture.session_opened(second_id, ts=10.0)
        assert capture.session_closed(11.0) == [], "no carried-over frames"
        with factory() as db:
            notes = db.get(SessionRow, second_id).notes or []
        assert [note["kind"] for note in notes] == [NOTE_NO_VEHICLE_IMAGE]

    def test_an_unwritable_media_root_does_not_stop_the_worker(
        self, factory: Any, session_id: int, tmp_path: Any
    ) -> None:
        """Evidence capture is a side job. It must never take the camera down."""
        blocker = tmp_path / "blocked"
        blocker.write_text("this is a file, so mkdir underneath it must fail")
        capture = VehicleImageCapture(factory, blocker, camera_id=None)
        capture.session_opened(session_id, ts=0.0)
        capture.offer(0.0, noisy(seed=12), [vehicle((10, 10, 300, 220))])

        assert capture.session_closed(1.0) == []
        with factory() as db:
            notes = db.get(SessionRow, session_id).notes or []
        assert [note["kind"] for note in notes] == [NOTE_NO_VEHICLE_IMAGE]
