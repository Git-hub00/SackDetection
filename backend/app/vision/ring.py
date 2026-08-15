"""Ring buffer and evidence-clip cutting — TDD §9, FS-603.

Evidence clips must cover ``clip_pre`` seconds BEFORE the moment that triggered
them, so the ring keeps a rolling window of recent segments on disk per camera.
The cutter selects the segments overlapping [trigger − clip_pre,
trigger + clip_post] and concatenates them into one MP4.

The overlay is burned in by re-rendering from stored observations, which is
exactly why the renderer is deterministic (SAC-11): the clip an operator
downloads shows what the live view showed, frame for frame.

ffmpeg is invoked with an argument LIST (never a shell string), and the concat
listing escapes quotes, because camera names are operator input and TDD §12 lays
media out per camera.

**The ring is time-bounded, not byte-bounded.** It keeps ``window_s`` of video
regardless of bitrate and never consults ``storage.stop_pct`` — the storage guard
lives in the retention worker (TDD §12). A very high-bitrate stream can therefore
exceed its expected footprint inside the same time window.

Two honesty rules shape the API:

* **A partial clip says it is partial.** :meth:`SegmentRing.coverage` merges
  overlapping segments before measuring, so overlap cannot inflate the figure to
  1.0 across a real hole, and :meth:`ClipCutter.cut` returns the coverage rather
  than leaving the caller to guess.
* **Seek offsets are computed on the concat timeline**, by accumulating the
  durations of the selected segments — not as a wall-clock difference, which
  assumes contiguity and silently shows the wrong frame as "the trigger moment"
  whenever a segment is missing.
"""

from __future__ import annotations

import subprocess
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Protocol

import structlog

log = structlog.get_logger("ring")


@dataclass(frozen=True)
class RingSegment:
    path: Path
    start_ts: float
    end_ts: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_ts - self.start_ts)

    def overlaps(self, from_ts: float, to_ts: float) -> bool:
        return self.start_ts < to_ts and self.end_ts > from_ts


class _RingCfgLike(Protocol):
    window_s: float
    segment_len_s: float


@dataclass(frozen=True)
class ClipResult:
    """A cut clip and how much of its requested window it actually contains."""

    path: Path
    coverage: float
    requested_s: float

    @property
    def partial(self) -> bool:
        # Strictly less than complete: a clip missing even part of its pre-roll
        # is not the evidence FS-603 promises, and the alert must say so.
        return self.coverage < 0.999


def merged_coverage(intervals: list[tuple[float, float]], from_ts: float, to_ts: float) -> float:
    """Fraction of [from_ts, to_ts] covered by the union of ``intervals``."""
    requested = to_ts - from_ts
    if requested <= 0:
        return 0.0
    clipped = sorted(
        (max(start, from_ts), min(end, to_ts))
        for start, end in intervals
        if min(end, to_ts) > max(start, from_ts)
    )
    covered = 0.0
    current_start: float | None = None
    current_end = 0.0
    for start, end in clipped:
        if current_start is None:
            current_start, current_end = start, end
            continue
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            covered += current_end - current_start
            current_start, current_end = start, end
    if current_start is not None:
        covered += current_end - current_start
    return max(0.0, min(1.0, covered / requested))


class SegmentRing:
    """Fixed-length rolling window of encoded segments for one camera."""

    def __init__(
        self,
        directory: Path,
        *,
        window_s: float,
        min_required_s: float = 0.0,
    ) -> None:
        if window_s <= 0:
            raise ValueError("ring window_s must be positive")
        if min_required_s and window_s < min_required_s:
            # A window shorter than pre+post+segment truncates every clip's
            # pre-roll: by the time the post-roll exists the pre-roll has aged
            # out, and FS-603's evidence is lost with no signal at all.
            raise ValueError(
                f"ring window_s={window_s} is shorter than the {min_required_s} s a clip "
                "needs (clips.pre_s + clips.post_s + one segment) — every clip would "
                "silently lose its pre-roll"
            )
        self.directory = directory
        self.window_s = window_s
        self._segments: list[RingSegment] = []
        self._pinned: Counter[Path] = Counter()

    @classmethod
    def from_config(
        cls, directory: Path, ring: _RingCfgLike, *, min_required_s: float = 0.0
    ) -> SegmentRing:
        return cls(directory, window_s=ring.window_s, min_required_s=min_required_s)

    def add(self, segment: RingSegment) -> list[RingSegment]:
        """Append a segment and delete any that fell out of the window.

        Returns the evicted segments (their files are removed). The segment being
        added is never evicted — a late or out-of-order segment would otherwise
        have the file it was just handed deleted underneath it — and neither is
        anything pinned by an in-flight cut.
        """
        self._segments.append(segment)
        newest_end = max(s.end_ts for s in self._segments)
        keep: list[RingSegment] = []
        evicted: list[RingSegment] = []
        for candidate in self._segments:
            expired = (newest_end - candidate.end_ts) > self.window_s
            protected = candidate is segment or self._pinned.get(candidate.path, 0) > 0
            if expired and not protected:
                evicted.append(candidate)
            else:
                keep.append(candidate)
        self._segments = keep
        for gone in evicted:
            gone.path.unlink(missing_ok=True)
        if any(s.end_ts > segment.end_ts for s in self._segments if s is not segment):
            log.warning(
                "ring_segment_out_of_order",
                segment=segment.path.name,
                start_ts=segment.start_ts,
            )
        return evicted

    def segments(self) -> list[RingSegment]:
        return list(self._segments)

    def select(self, trigger_ts: float, *, pre_s: float, post_s: float) -> list[RingSegment]:
        """Segments overlapping the evidence window, in chronological order."""
        from_ts, to_ts = trigger_ts - pre_s, trigger_ts + post_s
        return sorted(
            (s for s in self._segments if s.overlaps(from_ts, to_ts)),
            key=lambda s: s.start_ts,
        )

    @contextmanager
    def reserve(
        self, trigger_ts: float, *, pre_s: float, post_s: float
    ) -> Iterator[list[RingSegment]]:
        """Select segments and protect their files while the caller reads them.

        Without this, a segment can be evicted and unlinked between ``select``
        and the ffmpeg run, and the alert loses the evidence it exists to carry.
        """
        chosen = self.select(trigger_ts, pre_s=pre_s, post_s=post_s)
        # Reference COUNTED, not a set: two clips whose windows share segments is
        # the normal case at a 5 s alert cooldown, and with a set the first cut to
        # finish unpinned the segments the second was still reading, so the next
        # add() unlinked files ffmpeg had open.
        for segment in chosen:
            self._pinned[segment.path] += 1
        try:
            yield chosen
        finally:
            for segment in chosen:
                if self._pinned[segment.path] <= 1:
                    del self._pinned[segment.path]
                else:
                    self._pinned[segment.path] -= 1

    def coverage(self, trigger_ts: float, *, pre_s: float, post_s: float) -> float:
        """Fraction of the requested window actually on disk.

        Overlapping segments are merged first: summing per-segment overlaps and
        clamping to 1.0 reported COMPLETE evidence for a window with a real hole
        in it, which is precisely the claim BR-19 forbids.
        """
        from_ts, to_ts = trigger_ts - pre_s, trigger_ts + post_s
        return merged_coverage(
            [(s.start_ts, s.end_ts) for s in self.select(trigger_ts, pre_s=pre_s, post_s=post_s)],
            from_ts,
            to_ts,
        )


def concat_offset(segments: list[RingSegment], from_ts: float) -> float:
    """Where ``from_ts`` falls on the concatenated timeline, in seconds.

    Accumulates segment durations rather than subtracting wall-clock times, so a
    gap between segments does not shift every later frame. Sorts its own input:
    unsorted segments silently returned the wrong seek, and the operator then saw
    the wrong frame as "the trigger moment".
    """
    offset = 0.0
    for segment in sorted(segments, key=lambda s: s.start_ts):
        if from_ts < segment.start_ts:
            return offset  # the requested instant is inside a hole: start here
        if from_ts <= segment.end_ts:
            return offset + (from_ts - segment.start_ts)
        offset += segment.duration_s
    return offset


def escape_concat_path(path: Path) -> str:
    """ffmpeg concat listing quoting: a single quote closes, escapes, reopens."""
    return path.as_posix().replace("'", "'\\''")


class ClipCutter:
    """Concatenates ring segments into one MP4 via ffmpeg's concat demuxer."""

    def __init__(self, *, ffmpeg: str | None = None, runner=subprocess.run) -> None:
        self.ffmpeg = ffmpeg or which("ffmpeg") or "ffmpeg"
        self._runner = runner

    def cut(
        self,
        segments: list[RingSegment],
        output: Path,
        *,
        from_ts: float | None = None,
        duration_s: float | None = None,
        coverage: float | None = None,
    ) -> ClipResult:
        """Write one MP4 and report how complete it is.

        ``coverage`` comes from :meth:`SegmentRing.coverage`; when omitted it is
        derived from the segments themselves so a caller cannot accidentally
        publish an unlabelled partial clip.
        """
        if not segments:
            raise ValueError("no ring segments cover the requested evidence window")
        ordered = sorted(segments, key=lambda s: s.start_ts)
        output.parent.mkdir(parents=True, exist_ok=True)
        listing = output.with_suffix(".concat.txt")
        listing.write_text(
            "".join(f"file '{escape_concat_path(s.path)}'\n" for s in ordered), encoding="utf-8"
        )
        command = [
            self.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
        ]
        window_from = from_ts if from_ts is not None else ordered[0].start_ts
        window_to = (
            window_from + duration_s if duration_s is not None else max(s.end_ts for s in ordered)
        )
        if from_ts is not None:
            command += ["-ss", f"{concat_offset(ordered, from_ts):.3f}"]
        if duration_s is not None:
            command += ["-t", f"{duration_s:.3f}"]
        # H.264 yuv420p for universal browser playback (TDD §9).
        command += [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output),
        ]
        try:
            completed = self._runner(command, capture_output=True, text=True)
        finally:
            # try/finally: a raising runner used to leave the listing behind, one
            # stray file per failed clip for the life of the deployment.
            listing.unlink(missing_ok=True)
        if completed.returncode != 0:
            raise RuntimeError(f"ffmpeg clip cut failed: {completed.stderr.strip()}")
        measured = (
            coverage
            if coverage is not None
            else merged_coverage([(s.start_ts, s.end_ts) for s in ordered], window_from, window_to)
        )
        result = ClipResult(
            path=output, coverage=measured, requested_s=max(0.0, window_to - window_from)
        )
        if result.partial:
            log.warning(
                "clip_partial_coverage",
                output=output.name,
                coverage=round(result.coverage, 3),
                requested_s=round(result.requested_s, 3),
            )
        return result
