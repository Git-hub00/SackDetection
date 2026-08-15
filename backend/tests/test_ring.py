"""SAC-12 AC2: ring-buffer window math and evidence-clip cutting.

The clip is the evidence behind an uncertainty alert, so the tests that matter
most here are the ones that stop a clip from *claiming* to be complete evidence
when it is not: overlapping segments must not inflate coverage across a real
hole, and the seek offset must be computed on the concatenated timeline rather
than assuming the segments are contiguous.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.vision.ring import (
    ClipCutter,
    ClipResult,
    RingSegment,
    SegmentRing,
    concat_offset,
    escape_concat_path,
    merged_coverage,
)


def seg(directory: Path, start: float, end: float, name: str | None = None) -> RingSegment:
    path = directory / (name or f"seg-{start:.0f}-{end:.0f}.mp4")
    path.write_bytes(b"fake-segment")
    return RingSegment(path=path, start_ts=start, end_ts=end)


class TestOverlap:
    def test_overlapping_and_disjoint(self) -> None:
        segment = RingSegment(path=Path("x.mp4"), start_ts=10.0, end_ts=20.0)
        assert segment.overlaps(15.0, 25.0)
        assert segment.overlaps(5.0, 15.0)
        assert segment.overlaps(5.0, 25.0)  # window contains segment
        assert segment.overlaps(12.0, 18.0)  # segment contains window
        assert not segment.overlaps(20.0, 30.0)  # touching is not overlapping
        assert not segment.overlaps(0.0, 10.0)

    def test_duration(self) -> None:
        assert RingSegment(Path("x"), 10.0, 20.0).duration_s == 10.0
        assert RingSegment(Path("x"), 20.0, 10.0).duration_s == 0.0


class TestSegmentRing:
    def test_keeps_segments_inside_the_window(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=30.0)
        for start in range(0, 40, 10):
            ring.add(seg(tmp_path, float(start), float(start + 10)))
        assert len(ring.segments()) == 4  # 0-10 … 30-40, all within 30 s of 40

    def test_evicts_and_deletes_stale_segments(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=15.0)
        oldest = seg(tmp_path, 0.0, 10.0)
        ring.add(oldest)
        ring.add(seg(tmp_path, 10.0, 20.0))
        evicted = ring.add(seg(tmp_path, 20.0, 30.0))
        assert [e.start_ts for e in evicted] == [0.0]
        assert not oldest.path.exists()  # disk reclaimed, not just forgotten
        assert [s.start_ts for s in ring.segments()] == [10.0, 20.0]

    def test_a_late_segment_is_not_deleted_by_its_own_add(self, tmp_path: Path) -> None:
        """The ring must not unlink the file it was just handed."""
        ring = SegmentRing(tmp_path, window_s=10.0)
        ring.add(seg(tmp_path, 100.0, 105.0))
        late = seg(tmp_path, 80.0, 85.0, name="late.mp4")
        evicted = ring.add(late)
        assert late.path.exists()
        assert late not in evicted

    def test_a_reserved_segment_survives_eviction(self, tmp_path: Path) -> None:
        """A clip being cut must not have its inputs deleted underneath it."""
        ring = SegmentRing(tmp_path, window_s=10.0)
        old = seg(tmp_path, 0.0, 5.0)
        ring.add(old)
        with ring.reserve(2.5, pre_s=2.5, post_s=2.5) as reserved:
            assert [s.start_ts for s in reserved] == [0.0]
            ring.add(seg(tmp_path, 100.0, 105.0))
            assert old.path.exists(), "pinned while the cut is in flight"
        # Once released the next add may reclaim it.
        ring.add(seg(tmp_path, 110.0, 115.0))
        assert not old.path.exists()

    def test_select_returns_chronological_window(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=100.0)
        for start in range(0, 50, 10):
            ring.add(seg(tmp_path, float(start), float(start + 10)))
        selected = ring.select(35.0, pre_s=10.0, post_s=10.0)  # window 25–45
        assert [s.start_ts for s in selected] == [20.0, 30.0, 40.0]

    def test_rejects_a_window_too_short_to_hold_a_clip(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="shorter than"):
            SegmentRing(tmp_path, window_s=20.0, min_required_s=25.0)
        # Exactly enough is accepted.
        SegmentRing(tmp_path, window_s=25.0, min_required_s=25.0)

    def test_rejects_a_non_positive_window(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="positive"):
            SegmentRing(tmp_path, window_s=0.0)

    def test_from_config(self, tmp_path: Path) -> None:
        class Cfg:
            window_s = 60.0
            segment_len_s = 5.0

        ring = SegmentRing.from_config(tmp_path, Cfg(), min_required_s=25.0)
        assert ring.window_s == 60.0


class TestCoverage:
    def test_full_coverage_when_the_window_is_on_disk(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=100.0)
        for start in range(0, 60, 10):
            ring.add(seg(tmp_path, float(start), float(start + 10)))
        assert ring.coverage(30.0, pre_s=10.0, post_s=10.0) == pytest.approx(1.0)

    def test_partial_coverage_is_reported_honestly(self, tmp_path: Path) -> None:
        # Only 5 s of the requested 20 s window exists (the camera just started).
        ring = SegmentRing(tmp_path, window_s=100.0)
        ring.add(seg(tmp_path, 25.0, 30.0))
        assert ring.coverage(30.0, pre_s=10.0, post_s=10.0) == pytest.approx(0.25)

    def test_overlapping_segments_do_not_hide_a_hole(self, tmp_path: Path) -> None:
        """Summing per-segment overlaps reported 1.0 for a window missing 2 s."""
        ring = SegmentRing(tmp_path, window_s=100.0)
        ring.add(seg(tmp_path, 20.0, 32.0))
        ring.add(seg(tmp_path, 22.0, 34.0))  # overlaps the previous one
        ring.add(seg(tmp_path, 36.0, 40.0))  # 34–36 is a genuine hole
        assert ring.coverage(30.0, pre_s=10.0, post_s=10.0) == pytest.approx(0.9)

    def test_zero_coverage_when_nothing_overlaps(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=100.0)
        ring.add(seg(tmp_path, 0.0, 5.0))
        assert ring.coverage(100.0, pre_s=10.0, post_s=10.0) == 0.0

    def test_degenerate_window_is_zero(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=100.0)
        ring.add(seg(tmp_path, 0.0, 10.0))
        assert ring.coverage(5.0, pre_s=0.0, post_s=0.0) == 0.0

    def test_merged_coverage_unions_intervals(self) -> None:
        assert merged_coverage([(0.0, 5.0), (2.0, 10.0)], 0.0, 10.0) == pytest.approx(1.0)
        assert merged_coverage([(0.0, 4.0), (6.0, 10.0)], 0.0, 10.0) == pytest.approx(0.8)
        assert merged_coverage([], 0.0, 10.0) == 0.0
        assert merged_coverage([(0.0, 10.0)], 5.0, 5.0) == 0.0
        assert merged_coverage([(0.0, 100.0)], 10.0, 20.0) == pytest.approx(1.0)

    def test_a_window_too_short_for_the_clip_loses_the_pre_roll_visibly(
        self, tmp_path: Path
    ) -> None:
        """Why the config check exists: the pre-roll ages out before the post-roll exists.

        A 10 s ring cannot serve a 10 + 10 s clip. Nothing errors — the clip is
        simply half of what FS-603 promises — so the guard belongs at
        configuration time, and coverage is what makes it visible if it slips
        through.
        """
        ring = SegmentRing(tmp_path, window_s=10.0)
        for start in range(80, 115, 5):
            ring.add(seg(tmp_path, float(start), float(start + 5)))
        assert ring.coverage(100.0, pre_s=10.0, post_s=10.0) == pytest.approx(0.5)


class TestConcatOffset:
    def test_offset_inside_the_first_segment(self, tmp_path: Path) -> None:
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 10.0, 20.0)]
        assert concat_offset(segments, 5.0) == pytest.approx(5.0)

    def test_offset_inside_a_later_contiguous_segment(self, tmp_path: Path) -> None:
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 10.0, 20.0)]
        assert concat_offset(segments, 15.0) == pytest.approx(15.0)

    def test_offset_accounts_for_a_hole_between_segments(self, tmp_path: Path) -> None:
        """Wall-clock subtraction would put the trigger 6 s off on this timeline."""
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 16.0, 26.0)]
        # 20.0 is 4 s into the second segment, which starts 10 s into the concat.
        assert concat_offset(segments, 20.0) == pytest.approx(14.0)
        assert 20.0 - segments[0].start_ts == 20.0, "the naive answer, for contrast"

    def test_offset_of_an_instant_inside_a_hole_is_the_hole_boundary(self, tmp_path: Path) -> None:
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 16.0, 26.0)]
        assert concat_offset(segments, 13.0) == pytest.approx(10.0)

    def test_offset_before_everything_is_zero(self, tmp_path: Path) -> None:
        assert concat_offset([seg(tmp_path, 10.0, 20.0)], 0.0) == 0.0

    def test_offset_after_everything_is_the_total_duration(self, tmp_path: Path) -> None:
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 10.0, 20.0)]
        assert concat_offset(segments, 999.0) == pytest.approx(20.0)


class TestConcatEscaping:
    def test_a_quote_in_a_path_is_escaped(self) -> None:
        escaped = escape_concat_path(Path("/data/cam's ring/seg.mp4"))
        assert escaped == "/data/cam'\\''s ring/seg.mp4"

    def test_a_plain_path_is_unchanged(self) -> None:
        assert escape_concat_path(Path("/data/cam-1/seg.mp4")) == "/data/cam-1/seg.mp4"

    def test_the_listing_round_trips_a_quoted_path(self, tmp_path: Path) -> None:
        """The real invariant: unquoting the line must give back the exact path."""
        import shlex

        awkward = tmp_path / "cam's ring"
        awkward.mkdir()
        captured: list[str] = []

        def runner(command, **kwargs):
            listing = Path(command[command.index("-i") + 1])
            captured.append(listing.read_text(encoding="utf-8"))
            return TestClipCutter.FakeCompleted()

        segment = seg(awkward, 0.0, 10.0)
        ClipCutter(runner=runner).cut([segment], tmp_path / "clip.mp4")
        parsed = shlex.split(captured[0].strip())
        assert parsed == ["file", segment.path.as_posix()]


class TestClipCutter:
    class FakeCompleted:
        def __init__(self, returncode: int = 0, stderr: str = "") -> None:
            self.returncode = returncode
            self.stderr = stderr

    def test_builds_an_argument_list_never_a_shell_string(self, tmp_path: Path) -> None:
        calls: list = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return self.FakeCompleted()

        cutter = ClipCutter(ffmpeg="/usr/bin/ffmpeg", runner=runner)
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 10.0, 20.0)]
        result = cutter.cut(segments, tmp_path / "clip.mp4", from_ts=5.0, duration_s=20.0)

        command, kwargs = calls[0]
        assert isinstance(command, list)  # no shell interpolation, ever
        assert kwargs.get("shell") is not True
        assert command[0] == "/usr/bin/ffmpeg"
        assert "-ss" in command and command[command.index("-ss") + 1] == "5.000"
        assert "-t" in command and command[command.index("-t") + 1] == "20.000"
        assert "libx264" in command and "yuv420p" in command
        assert str(result.path) == command[-1]

    def test_seek_offset_is_on_the_concat_timeline(self, tmp_path: Path) -> None:
        calls: list = []
        cutter = ClipCutter(
            ffmpeg="/usr/bin/ffmpeg",
            runner=lambda command, **kwargs: (calls.append(command), self.FakeCompleted())[1],
        )
        # A hole between the segments: the naive answer would be 20.000.
        segments = [seg(tmp_path, 0.0, 10.0), seg(tmp_path, 16.0, 26.0)]
        cutter.cut(segments, tmp_path / "clip.mp4", from_ts=20.0, duration_s=5.0)
        command = calls[0]
        assert command[command.index("-ss") + 1] == "14.000"

    def test_a_complete_clip_is_not_flagged_partial(self, tmp_path: Path) -> None:
        cutter = ClipCutter(runner=lambda command, **kwargs: self.FakeCompleted())
        segments = [seg(tmp_path, 20.0, 30.0), seg(tmp_path, 30.0, 40.0)]
        result = cutter.cut(segments, tmp_path / "clip.mp4", from_ts=20.0, duration_s=20.0)
        assert result.coverage == pytest.approx(1.0)
        assert result.partial is False
        assert result.requested_s == pytest.approx(20.0)

    def test_a_clip_with_a_hole_reports_partial(self, tmp_path: Path) -> None:
        """FS-603 evidence that silently covers less than it claims is worse than none."""
        cutter = ClipCutter(runner=lambda command, **kwargs: self.FakeCompleted())
        segments = [seg(tmp_path, 20.0, 26.0), seg(tmp_path, 30.0, 40.0)]
        result = cutter.cut(segments, tmp_path / "clip.mp4", from_ts=20.0, duration_s=20.0)
        assert result.partial is True
        assert result.coverage == pytest.approx(0.8)

    def test_coverage_from_the_ring_is_carried_through(self, tmp_path: Path) -> None:
        ring = SegmentRing(tmp_path, window_s=100.0)
        ring.add(seg(tmp_path, 25.0, 30.0))
        cutter = ClipCutter(runner=lambda command, **kwargs: self.FakeCompleted())
        with ring.reserve(30.0, pre_s=10.0, post_s=10.0) as reserved:
            measured = ring.coverage(30.0, pre_s=10.0, post_s=10.0)
            result = cutter.cut(
                reserved,
                tmp_path / "clip.mp4",
                from_ts=20.0,
                duration_s=20.0,
                coverage=measured,
            )
        assert result.coverage == pytest.approx(0.25)
        assert result.partial

    def test_concat_listing_is_cleaned_up(self, tmp_path: Path) -> None:
        cutter = ClipCutter(runner=lambda command, **kwargs: self.FakeCompleted())
        output = tmp_path / "clip.mp4"
        cutter.cut([seg(tmp_path, 0.0, 10.0)], output)
        assert not output.with_suffix(".concat.txt").exists()

    def test_the_listing_is_cleaned_up_even_when_ffmpeg_raises(self, tmp_path: Path) -> None:
        def runner(command, **kwargs):
            raise OSError("ffmpeg vanished")

        cutter = ClipCutter(runner=runner)
        output = tmp_path / "clip.mp4"
        with pytest.raises(OSError, match="vanished"):
            cutter.cut([seg(tmp_path, 0.0, 10.0)], output)
        assert not output.with_suffix(".concat.txt").exists()

    def test_segments_are_concatenated_in_chronological_order(self, tmp_path: Path) -> None:
        captured: list[str] = []

        def runner(command, **kwargs):
            captured.append(Path(command[command.index("-i") + 1]).read_text(encoding="utf-8"))
            return self.FakeCompleted()

        cutter = ClipCutter(runner=runner)
        out_of_order = [seg(tmp_path, 10.0, 20.0), seg(tmp_path, 0.0, 10.0)]
        cutter.cut(out_of_order, tmp_path / "clip.mp4")
        lines = captured[0].strip().splitlines()
        assert "seg-0-10" in lines[0] and "seg-10-20" in lines[1]

    def test_empty_selection_raises_instead_of_producing_a_fake_clip(self, tmp_path: Path) -> None:
        cutter = ClipCutter(runner=lambda command, **kwargs: self.FakeCompleted())
        with pytest.raises(ValueError, match="no ring segments"):
            cutter.cut([], tmp_path / "clip.mp4")

    def test_ffmpeg_failure_is_raised_not_swallowed(self, tmp_path: Path) -> None:
        cutter = ClipCutter(
            runner=lambda command, **kwargs: self.FakeCompleted(1, "moov atom not found")
        )
        with pytest.raises(RuntimeError, match="moov atom not found"):
            cutter.cut([seg(tmp_path, 0.0, 10.0)], tmp_path / "clip.mp4")

    def test_real_ffmpeg_concatenates_generated_segments(self, tmp_path: Path) -> None:
        # End-to-end with the actual binary: two short clips → one playable MP4.
        import subprocess

        import cv2
        import numpy as np

        segments = []
        for index in range(2):
            path = tmp_path / f"src-{index}.mp4"
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 12, (64, 48))
            for frame_index in range(12):
                image = np.full((48, 64, 3), 40 * (index + 1), dtype=np.uint8)
                image[frame_index % 48, :, :] = 255
                writer.write(image)
            writer.release()
            segments.append(RingSegment(path=path, start_ts=index * 1.0, end_ts=(index + 1) * 1.0))

        result = ClipCutter().cut(segments, tmp_path / "evidence.mp4")
        assert isinstance(result, ClipResult)
        assert result.path.exists() and result.path.stat().st_size > 0
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "csv=p=0",
                str(result.path),
            ],
            capture_output=True,
            text=True,
        )
        assert probe.returncode == 0
        assert "h264" in probe.stdout
