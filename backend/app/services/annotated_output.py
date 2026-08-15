"""FS-806/FS-807 — the annotated copy of an analysed upload.

An operator uploads a video precisely because a live count is in dispute. The
numbers alone do not settle it: what settles it is watching the system's own boxes
and running total over the footage and seeing where the disagreement is. That is
FR-806 (a Must) and FR-807 (the download), and neither existed — the overlay
renderer ran on every frame and the rendered frames were thrown away.

Two decisions worth stating.

**Written from the same frames the count came from.** The pipeline's `on_frame` hook
hands over the image the overlay was drawn on, so the video and the events cannot
disagree: if the box is in the wrong place on screen, it was in the wrong place when
the sack was counted. Re-rendering afterwards from the source file would produce a
prettier artefact that proves nothing.

**A failure is recorded, not swallowed.** If the codec is missing or the disk fills,
no asset row is written and the session gets a note saying so. The alternative — a
row pointing at a truncated or absent file — gives the Session detail screen a
"Download annotated video" button that fails when clicked, which is worse than not
offering one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from app.models import MediaAsset, SessionRow

log = structlog.get_logger(__name__)

NOTE_NO_ANNOTATED_VIDEO = "NO_ANNOTATED_VIDEO"
#: mp4v rather than H.264: it is in every OpenCV build, and this file is played by
#: the dashboard over the LAN rather than streamed to the internet. A missing codec
#: would mean no annotated output at all, which is the failure this closes.
FOURCC = "mp4v"


class AnnotatedWriter:
    """Collects annotated frames into one MP4 and registers it on the session.

    The writer opens lazily on the first frame because the frame size is not known
    until then — an upload can be any resolution, and guessing would produce a file
    the player renders squashed.
    """

    def __init__(
        self,
        factory,  # noqa: ANN001
        media_root: Path | str,
        session_id: int,
        *,
        fps: float = 12.0,
    ) -> None:
        self._factory = factory
        self._root = Path(media_root)
        self._session_id = session_id
        self._fps = max(1.0, float(fps))
        self._writer: Any = None
        self._path: Path | None = None
        self._frames = 0
        self._failed: str | None = None

    def on_frame(self, observation: Any, annotated: Any) -> None:
        """Pipeline hook. Never raises — a lost video must not lose the count."""
        if self._failed is not None or annotated is None:
            return
        try:
            import cv2

            if self._writer is None:
                height, width = int(annotated.shape[0]), int(annotated.shape[1])
                directory = self._root / "sessions" / str(self._session_id)
                directory.mkdir(parents=True, exist_ok=True)
                self._path = directory / "annotated.mp4"
                # `cv2.VideoWriter.fourcc`, not the module-level alias: the alias is
                # absent from the typed stubs and from some builds.
                fourcc = cv2.VideoWriter.fourcc(*FOURCC)
                self._writer = cv2.VideoWriter(str(self._path), fourcc, self._fps, (width, height))
                if not self._writer.isOpened():
                    self._fail("the video writer could not be opened for this frame size")
                    return
            self._writer.write(annotated)
            self._frames += 1
        except Exception as exc:  # noqa: BLE001 - evidence is never worth the count
            self._fail(str(exc))

    def finish(self) -> int | None:
        """Close the file and register it. Returns the asset id, or None."""
        if self._writer is not None:
            try:
                self._writer.release()
            except Exception as exc:  # noqa: BLE001
                self._fail(f"the video could not be closed cleanly: {exc}")
            self._writer = None

        if self._failed is not None or self._path is None or self._frames == 0:
            self._note_unavailable(
                self._failed or ("no frames were rendered, so there is nothing to play back"),
            )
            return None
        if not self._path.is_file() or self._path.stat().st_size == 0:
            # An empty file is the shape a missing codec leaves behind, and a row
            # pointing at it gives the operator a download button that fails.
            self._note_unavailable("the annotated video came out empty")
            return None

        try:
            with self._factory() as db:
                asset = MediaAsset(
                    kind="UPLOAD_ANNOTATED",
                    path=str(self._path),
                    size_bytes=self._path.stat().st_size,
                    session_id=self._session_id,
                    ts_start=datetime.now(UTC),
                    # FS-808: upload media is exempt from the retention sweep. The
                    # operator uploaded it deliberately and is the one who removes it.
                    retention_until=None,
                    meta={"frames": self._frames, "fps": self._fps, "codec": FOURCC},
                )
                db.add(asset)
                db.commit()
                db.refresh(asset)
                asset_id = int(asset.id)
        except Exception as exc:  # noqa: BLE001
            log.warning("annotated_row_failed", session_id=self._session_id, error=str(exc))
            return None

        log.info(
            "annotated_video_written",
            session_id=self._session_id,
            asset_id=asset_id,
            frames=self._frames,
        )
        return asset_id

    # ── Internals ──────────────────────────────────────────────────────────

    def _fail(self, reason: str) -> None:
        if self._failed is None:
            self._failed = reason
            log.warning("annotated_video_failed", session_id=self._session_id, reason=reason)

    def _note_unavailable(self, reason: str) -> None:
        """Say why there is no annotated video, rather than leaving its absence bare.

        FS-806 promises playback. When it cannot be delivered the operator needs to
        know whether to retry the upload or look elsewhere, and a silently missing
        panel answers neither question.
        """
        try:
            with self._factory() as db:
                row = db.get(SessionRow, self._session_id)
                if row is None:
                    return
                row.notes = [
                    *(row.notes or []),
                    {
                        "kind": NOTE_NO_ANNOTATED_VIDEO,
                        "message": (
                            "no annotated playback video was produced for this "
                            f"analysis: {reason}. The counts and the event list are "
                            "unaffected."
                        ),
                        "at": datetime.now(UTC).isoformat(),
                    },
                ]
                db.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("annotated_note_failed", session_id=self._session_id, error=str(exc))
