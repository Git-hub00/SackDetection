"""SAC-33: an upload shows the analysis happening instead of the word PROCESSING.

The frames were always being rendered — `AnnotatedWriter` has had every annotated
frame since FS-806 — but the MP4 only becomes watchable when `finish()` closes it.
So a fifteen-minute analysis showed a bar reading PROCESSING and nothing else, which
is indistinguishable from a stuck worker. It was reported as one.

These tests are about the failure modes of a *preview*: it must never cost the count,
and it must not leave a stale frame behind that reads as work still in progress.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from app.core.redisbus import upload_frames_key
from app.services.upload_preview import FRAME_TTL_S, MAX_PUBLISH_FPS, UploadPreview


class FakeRedis:
    def __init__(self, *, explode: bool = False) -> None:
        self.store: dict[str, bytes] = {}
        self.expiries: dict[str, int] = {}
        self.deleted: list[str] = []
        self.explode = explode
        self.sets = 0

    def set(self, key: str, value: bytes, ex: int | None = None) -> None:
        if self.explode:
            raise RuntimeError("redis is down")
        self.sets += 1
        self.store[key] = value
        if ex is not None:
            self.expiries[key] = ex

    def delete(self, key: str) -> None:
        self.deleted.append(key)
        self.store.pop(key, None)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def frame() -> Any:
    return np.zeros((48, 64, 3), dtype=np.uint8)


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


class TestPublishing:
    def test_a_frame_reaches_the_key_the_endpoint_reads(self, clock: FakeClock) -> None:
        """Producer and consumer must name the same key. `frames_key` vs a channel of
        the same name is exactly how the live view once streamed zero bytes under a
        green dot, so this asserts the shared helper rather than a literal."""
        redis = FakeRedis()
        UploadPreview(7, redis, clock=clock).on_frame(None, frame())
        assert upload_frames_key(7) in redis.store

    def test_what_lands_is_a_decodable_jpeg(self, clock: FakeClock) -> None:
        """A key holding bytes is not the same as a key holding a picture."""
        import cv2

        redis = FakeRedis()
        UploadPreview(1, redis, clock=clock).on_frame(None, frame())
        raw = redis.store[upload_frames_key(1)]
        decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert decoded is not None
        assert decoded.shape == (48, 64, 3)

    def test_the_key_expires_so_a_dead_worker_stops_looking_live(self, clock: FakeClock) -> None:
        redis = FakeRedis()
        UploadPreview(1, redis, clock=clock).on_frame(None, frame())
        assert redis.expiries[upload_frames_key(1)] == FRAME_TTL_S

    def test_an_upload_cannot_publish_onto_a_camera_s_key(self, clock: FakeClock) -> None:
        """`uframes:` not `frames:` — an upload has no camera (its events commit with
        camera_id NULL, FS-809), and sharing the namespace would put upload frames on
        a live camera's tile."""
        redis = FakeRedis()
        UploadPreview(3, redis, clock=clock).on_frame(None, frame())
        assert list(redis.store) == ["uframes:3"]

    def test_publishing_is_rate_limited(self, clock: FakeClock) -> None:
        """On a fast host, publishing every frame is megabytes a second into Redis
        for a preview no eye can follow."""
        redis = FakeRedis()
        preview = UploadPreview(1, redis, clock=clock)
        for _ in range(10):
            preview.on_frame(None, frame())  # all at the same instant
        assert redis.sets == 1

    def test_time_passing_lets_the_next_frame_through(self, clock: FakeClock) -> None:
        redis = FakeRedis()
        preview = UploadPreview(1, redis, clock=clock)
        preview.on_frame(None, frame())
        clock.now += (1.0 / MAX_PUBLISH_FPS) * 2
        preview.on_frame(None, frame())
        assert redis.sets == 2


class TestItNeverCostsTheCount:
    def test_a_broken_redis_does_not_raise(self, clock: FakeClock) -> None:
        """The preview is a convenience; the count is the product. This runs inside
        the frame loop, so a raise here would abort the analysis."""
        preview = UploadPreview(1, FakeRedis(explode=True), clock=clock)
        preview.on_frame(None, frame())  # must not raise
        assert preview.published == 0

    def test_a_broken_redis_warns_once_not_once_per_frame(self, clock: FakeClock) -> None:
        """Otherwise a 9 000-frame video writes 9 000 identical log lines and buries
        whatever else went wrong."""
        redis = FakeRedis(explode=True)
        preview = UploadPreview(1, redis, clock=clock)
        for _ in range(5):
            clock.now += 1.0
            preview.on_frame(None, frame())
        assert preview._warned is True  # noqa: SLF001 - the point of the test

    def test_a_missing_frame_is_ignored(self, clock: FakeClock) -> None:
        redis = FakeRedis()
        UploadPreview(1, redis, clock=clock).on_frame(None, None)
        assert redis.store == {}


class TestCleanup:
    def test_finishing_removes_the_key(self, clock: FakeClock) -> None:
        """A lingering last frame reads as an analysis still running. The finished
        session's annotated video is the thing to watch by then."""
        redis = FakeRedis()
        preview = UploadPreview(4, redis, clock=clock)
        preview.on_frame(None, frame())
        preview.close()
        assert upload_frames_key(4) in redis.deleted
        assert redis.store == {}

    def test_closing_a_broken_publisher_does_not_raise(self, clock: FakeClock) -> None:
        preview = UploadPreview(1, FakeRedis(explode=True), clock=clock)
        preview.close()  # the TTL cleans up regardless
