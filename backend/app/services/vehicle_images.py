"""FS-901 first/final vehicle images (FR-1303).

Two stills per session: the vehicle as it arrives, and the vehicle loaded, just
before it leaves. They are the cheapest evidence the system produces and the one an
operator reaches for first — "is that the truck we're arguing about, and did it
leave looking full?" — which is why FR-1303 is a Must even though nothing about the
count depends on them.

Three things here are deliberate rather than incidental.

**"Best" needs a definition, not a vibe.** The FSD asks for the *best* vehicle frame
in the first 10 s and the *last clear* frame before departure. A frame with a
confidently-detected, large, sharp vehicle is worth more than one where the truck is
a blur at the edge, so the score is ``confidence x relative area x sharpness`` and
the components are stored on the chosen candidate. When somebody later asks why
*that* frame, the answer is in the row.

**Scoring cannot cost a frame budget.** Sharpness is a Laplacian variance, which is
several milliseconds on a 1080p frame — real money against an 83 ms budget across
four cameras. So candidates are scored at ``sample_interval_s`` (2 Hz by default),
and the most recent vehicle-bearing frame is *always* retained unscored as a
fallback. That fallback is what makes "last clear frame before departure" work: a
truck that pulls away between two samples still leaves a final image behind.

**A missing image is stated, never merely absent.** If no frame in the whole session
contained a vehicle, the session gets a note saying so. Otherwise Session detail
renders "not captured" and a reader cannot tell whether the camera never saw a
truck, the capture failed, or the file was deleted — three different situations with
three different follow-ups.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from app.models import MediaAsset, SessionRow

log = structlog.get_logger(__name__)

#: FS-901's window for the arrival still. After this, offers only update the final
#: candidate — the truck is being loaded, so it is no longer "the first sighting".
FIRST_WINDOW_S = 10.0
#: How often a frame is scored. Everything in between still updates the unscored
#: fallback, so the final image is never lost to sampling.
SAMPLE_INTERVAL_S = 0.5
#: Below this, a "vehicle" detection is not worth keeping a still of.
MIN_CONFIDENCE = 0.35

NOTE_NO_VEHICLE_IMAGE = "NO_VEHICLE_IMAGE"


@dataclass
class Candidate:
    """A frame worth keeping, and why it was kept."""

    ts: float
    #: The frame itself. Typed loosely (`Any`) so this module needs no numpy import —
    #: it is handed straight back to cv2 and never inspected here.
    image: Any
    score: float
    confidence: float
    area_fraction: float
    sharpness: float
    scored: bool = True

    def as_meta(self) -> dict[str, float | bool]:
        return {
            "score": round(self.score, 4),
            "confidence": round(self.confidence, 4),
            "area_fraction": round(self.area_fraction, 4),
            "sharpness": round(self.sharpness, 2),
            "scored": self.scored,
        }


def sharpness_of(image) -> float:  # noqa: ANN001
    """Variance of the Laplacian — the standard cheap focus measure.

    Returns 0.0 rather than raising if the frame is not an image this can measure:
    an unscorable frame should lose the comparison, not stop the capture.
    """
    try:
        import cv2

        grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        return float(cv2.Laplacian(grey, cv2.CV_64F).var())
    except Exception as exc:  # noqa: BLE001 - a display detail, never a stopper
        log.debug("sharpness_unavailable", error=str(exc))
        return 0.0


def score_frame(image, vehicles) -> Candidate | None:  # noqa: ANN001
    """Score one frame on its best vehicle, or None if it holds no usable one."""
    usable = [v for v in vehicles if v.confidence >= MIN_CONFIDENCE]
    if not usable:
        return None
    try:
        height, width = int(image.shape[0]), int(image.shape[1])
    except Exception:  # noqa: BLE001 - not an image we can measure
        return None
    if height <= 0 or width <= 0:
        return None
    frame_area = float(height * width)

    best = max(usable, key=lambda v: _bbox_area(v.bbox) * v.confidence)
    area_fraction = min(1.0, _bbox_area(best.bbox) / frame_area)
    sharp = sharpness_of(image)
    # Sharpness is unbounded, so it is folded in as a saturating factor rather than
    # multiplied raw: otherwise one very crisp frame of a distant truck beats a
    # slightly softer frame of the truck filling the view, which is the wrong answer.
    sharp_factor = sharp / (sharp + 100.0)
    return Candidate(
        ts=0.0,
        image=image,
        score=best.confidence * area_fraction * (0.5 + 0.5 * sharp_factor),
        confidence=float(best.confidence),
        area_fraction=area_fraction,
        sharpness=sharp,
    )


def _bbox_area(bbox: tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = bbox
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


class VehicleImageCapture:
    """Collects candidates for one camera and writes them when a session closes.

    One instance per camera worker. It holds at most three frames in memory (the
    first-window best, the scored final best, and the unscored fallback), so it costs
    a bounded amount however long a session runs.
    """

    def __init__(
        self,
        factory,  # noqa: ANN001
        media_root: Path | str,
        camera_id: int | None,
        *,
        first_window_s: float = FIRST_WINDOW_S,
        sample_interval_s: float = SAMPLE_INTERVAL_S,
        jpeg_quality: int = 90,
    ) -> None:
        self._factory = factory
        self._root = Path(media_root)
        self._camera_id = camera_id
        self._first_window_s = first_window_s
        self._sample_interval_s = sample_interval_s
        self._quality = int(jpeg_quality)
        self._session_id: int | None = None
        self._opened_ts: float | None = None
        #: None, not 0.0. A media-relative timeline starts at 0.0, so a zero sentinel
        #: made the very first frame of a session look like one already sampled — and
        #: for a session whose only vehicle frame is its first, that meant no image at
        #: all.
        self._last_sample_ts: float | None = None
        self._first: Candidate | None = None
        self._final: Candidate | None = None
        self._fallback: Candidate | None = None

    # ── Lifecycle ──────────────────────────────────────────────────────────

    def session_opened(self, session_id: int, ts: float) -> None:
        """Start collecting for a new session, discarding anything from the last one."""
        self._session_id = session_id
        self._opened_ts = ts
        self._last_sample_ts = None
        self._first = self._final = self._fallback = None

    def offer(self, ts: float, image, vehicles) -> None:  # noqa: ANN001
        """Consider this frame. Cheap on the frames it does not score."""
        if self._session_id is None or self._opened_ts is None:
            return
        if not vehicles:
            return
        # The unscored fallback is updated on EVERY vehicle-bearing frame. This is what
        # survives a truck that departs between two samples, so the final image is not
        # a hostage to the sampling rate.
        self._fallback = Candidate(
            ts=ts,
            image=image,
            score=0.0,
            confidence=max(float(v.confidence) for v in vehicles),
            area_fraction=0.0,
            sharpness=0.0,
            scored=False,
        )
        if self._last_sample_ts is not None and ts - self._last_sample_ts < self._sample_interval_s:
            return
        self._last_sample_ts = ts

        candidate = score_frame(image, vehicles)
        if candidate is None:
            return
        candidate.ts = ts
        if ts - self._opened_ts <= self._first_window_s:
            if self._first is None or candidate.score > self._first.score:
                self._first = candidate
        # The final candidate keeps the best frame seen at ANY point, not only late
        # ones: "the last clear frame of the loaded vehicle" is about clarity, and a
        # session whose last 30 s are a dust cloud should not hand over the dust.
        if self._final is None or candidate.score >= self._final.score:
            self._final = candidate

    def _pick_final(self, first: Candidate | None) -> Candidate | None:
        """The "final state" still: the best frame from AFTER the first sighting.

        Two constraints pull against each other. It must be *later* than the first
        image — writing one frame under both labels reads as two independent
        observations of a truck at two different times, and that is a picture lying
        about what it shows. But it should also be the *clearest* late frame, because
        a session whose last thirty seconds are a dust cloud should not hand over the
        dust.

        So: the best scored candidate that came after the first sighting, and failing
        that the unscored fallback — the most recent vehicle-bearing frame of all. The
        fallback is what covers a truck that pulls away between two 2 Hz samples,
        which is exactly when the final picture matters most.
        """
        if first is None:
            return self._final or self._fallback
        if self._final is not None and self._final.ts > first.ts:
            return self._final
        if self._fallback is not None and self._fallback.ts > first.ts:
            return self._fallback
        return None

    def session_closed(self, ended_ts: float | None = None) -> list[int]:
        """Write both stills for the session that is closing. Returns the asset ids."""
        session_id = self._session_id
        if session_id is None:
            return []
        first = self._first
        final = self._pick_final(first)

        written: list[int] = []
        for kind, candidate in (("IMAGE_FIRST", first), ("IMAGE_FINAL", final)):
            if candidate is None:
                continue
            asset_id = self._write(session_id, kind, candidate)
            if asset_id is not None:
                written.append(asset_id)
        if not written:
            self._note_nothing_captured(session_id)
        self._session_id = None
        self._opened_ts = None
        self._last_sample_ts = None
        self._first = self._final = self._fallback = None
        log.info("vehicle_images_written", session_id=session_id, assets=written)
        return written

    # ── Writing ────────────────────────────────────────────────────────────

    def _write(self, session_id: int, kind: str, candidate: Candidate) -> int | None:
        try:
            import cv2

            directory = self._root / "sessions" / str(session_id)
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{kind.lower()}.jpg"
            ok = cv2.imwrite(
                str(path), candidate.image, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality]
            )
            if not ok or not path.is_file():
                log.warning("vehicle_image_encode_failed", session_id=session_id, kind=kind)
                return None
        except Exception as exc:  # noqa: BLE001 - evidence failure must not stop the worker
            log.warning(
                "vehicle_image_write_failed", session_id=session_id, kind=kind, error=str(exc)
            )
            return None

        stamp = datetime.fromtimestamp(candidate.ts, UTC) if candidate.ts else datetime.now(UTC)
        try:
            with self._factory() as db:
                asset = MediaAsset(
                    kind=kind,
                    path=str(path),
                    size_bytes=path.stat().st_size,
                    camera_id=self._camera_id,
                    session_id=session_id,
                    ts_start=stamp,
                    ts_end=stamp,
                    # FS-904: first/final images NEVER auto-expire. NULL is what says
                    # so, and retention.PROTECTED_KINDS enforces it independently.
                    retention_until=None,
                    meta=candidate.as_meta(),
                )
                db.add(asset)
                db.commit()
                db.refresh(asset)
                return int(asset.id)
        except Exception as exc:  # noqa: BLE001
            log.warning("vehicle_image_row_failed", session_id=session_id, error=str(exc))
            return None

    def _note_nothing_captured(self, session_id: int) -> None:
        """Say that no vehicle image exists, rather than leaving a silent absence.

        "not captured" on the screen is ambiguous between four different situations.
        This note names which one it was, and it is the difference between an operator
        checking the camera and an operator assuming the file was lost.
        """
        try:
            with self._factory() as db:
                row = db.get(SessionRow, session_id)
                if row is None:
                    return
                row.notes = [
                    *(row.notes or []),
                    {
                        "kind": NOTE_NO_VEHICLE_IMAGE,
                        "message": (
                            "no frame of this session contained a vehicle clear enough "
                            "to keep, so FS-901's first/final images are absent"
                        ),
                        "at": datetime.now(UTC).isoformat(),
                    },
                ]
                db.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("vehicle_image_note_failed", session_id=session_id, error=str(exc))
