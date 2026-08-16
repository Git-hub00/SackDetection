"""Publish an upload's annotated frames so the browser can watch it being counted.

**Why this exists.** An upload used to show a progress bar reading PROCESSING and
nothing else, for as long as the analysis took — minutes on a CPU host. The
annotated video with the boxes on it was being produced the whole time, but
`AnnotatedWriter.finish()` is what closes and registers the MP4, so there was no
moment before completion when anything was watchable. Fifteen minutes of a bar that
says PROCESSING is indistinguishable from fifteen minutes of a stuck worker, and the
operator's own reasonable reading of it was "this is broken".

The frames already exist; the only thing missing was somewhere to put them. This
writes the newest one to Redis under `uframes:{upload_id}` and the API relays it as
MJPEG, reusing the transport the live camera tiles already use.

**Deliberately lossy.** One key, overwritten, with a short TTL — not a queue. A
viewer joining halfway sees the current frame rather than replaying from the start,
and an analysis nobody is watching costs one `SET` per published frame and no
growing backlog. The TTL is what lets the endpoint tell "finished" from "died":
when writes stop, the key evaporates.
"""

from __future__ import annotations

from typing import Any

import structlog

from app.core.redisbus import upload_frames_key

log = structlog.get_logger("upload-preview")

#: Seconds a published frame stays readable. Comfortably longer than the gap between
#: frames on a slow host, short enough that a dead worker's last frame does not sit
#: there looking live.
FRAME_TTL_S = 15
#: Cap on published frames per second of wall clock. Analysis on a CPU host runs far
#: slower than this, so in practice every frame is published; the cap only matters if
#: someone runs an upload on a fast GPU, where publishing every frame would push
#: megabytes a second into Redis for a preview no eye can follow.
MAX_PUBLISH_FPS = 12.0


class UploadPreview:
    """Pipeline frame hook that mirrors the newest annotated frame into Redis.

    Never raises. A preview is a convenience; the count and the saved video are the
    product, and neither may be lost because a Redis write failed.
    """

    def __init__(
        self,
        upload_id: int,
        publisher: Any,
        *,
        jpeg_quality: int = 70,
        clock: Any = None,
    ) -> None:
        self._key = upload_frames_key(upload_id)
        self._upload_id = upload_id
        self._publisher = publisher
        self._quality = max(1, min(100, int(jpeg_quality)))
        if clock is None:
            import time

            clock = time.monotonic
        self._clock = clock
        self._last_at: float | None = None
        self._published = 0
        #: Logged once rather than per frame: a broken Redis would otherwise write one
        #: line per frame for the length of the video.
        self._warned = False

    @property
    def published(self) -> int:
        return self._published

    def on_frame(self, observation: Any, annotated: Any) -> None:  # noqa: ANN401
        if annotated is None:
            return
        now = self._clock()
        if self._last_at is not None and (now - self._last_at) < (1.0 / MAX_PUBLISH_FPS):
            return
        try:
            import cv2

            ok, buffer = cv2.imencode(
                ".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality]
            )
            if not ok:
                return
            self._publisher.set(self._key, buffer.tobytes(), ex=FRAME_TTL_S)
            self._last_at = now
            self._published += 1
        except Exception as exc:  # noqa: BLE001 - see the class docstring
            if not self._warned:
                self._warned = True
                log.warning("upload_preview_unavailable", upload_id=self._upload_id, error=str(exc))

    def close(self) -> None:
        """Drop the key when the run ends.

        Without this the last frame lingers for the TTL, and a viewer who opens the
        finished upload sees a still image that looks like an analysis still running.
        The completed session's annotated video is the thing to watch by then.
        """
        try:
            self._publisher.delete(self._key)
        except Exception:  # noqa: BLE001 - the TTL cleans up anyway
            pass
