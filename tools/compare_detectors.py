#!/usr/bin/env python3
"""Compare two detectors on real footage, when there are no labels — SAC-61.

A developer tool, deliberately without an FS id: `tools/` sits outside the traceability
audit's code roots, so an id here could only ever report as a gap. FSD §12c records it as
an unnumbered note under FS-1401, whose finding it produced.

## Why this exists rather than just running `training/evaluate.py`

`evaluate.py` needs labels. On this site there is one labelled split, of one camera, and
the detector that ships as the *default* has no labels at all: its own `.eval.json` says
"No precision, no recall, no ground truth". So the question "is the running model any
good?" could not be answered by the tool built to answer it.

What CAN be measured without labels is **whether a detector is behaving like something
that finds sacks being loaded**. Three signals, and each of them is a property no correct
detector on this footage should have:

1. **Detections on the static background.** This camera looks at a bed with a wall of
   stacked sacks behind it. A box on that wall is not wrong about there being a sack — it
   is wrong about the *question*, which is what is being carried. `--static-top` is the
   fraction of frame height that wall occupies.
2. **Detections that reappear in the same place.** A carried sack moves. A box at the same
   coordinates three seconds later is furniture. This is the signal that turns "it detects
   a lot" into "it detects the same non-event over and over" — and detection RATE, which is
   all the default model's report contains, cannot tell those apart.
3. **Time per frame.** Not accuracy, but it decides accuracy on this hardware: the counting
   FSM needs consecutive looks above the floor, so a detector at ~296 ms/frame and one at
   ~54 ms/frame are not the same detector run slower (SAC-45, NFR-205).

**None of this is precision or recall and it must not be reported as either.** It cannot
say which detector counts sacks correctly. It can say when one of them is spending most of
its output on a wall, which is what it was written to find out and what it did find out.

## Usage

    python3 tools/compare_detectors.py work/analyse-media/uploads/<clip>.mp4 \
        models/sack-detector-cuval-v1.onnx models/sack-detector-north-out-v1.onnx

Add `--json report.json` to keep the numbers, and `--render out.mp4` to watch the two
disagree — which is worth doing once, because the tables below are believable in a way the
video is not: cuval's two persistent boxes on the sack wall are obvious in one glance and
took three separate measurements to establish from numbers alone.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))


@dataclass
class Reading:
    """What one detector did on one clip."""

    name: str
    boxes: int = 0
    frames: int = 0
    frames_with_a_box: int = 0
    on_static: int = 0
    repeated: int = 0
    #: Denominator for `repeated` — boxes that had a following frame to reappear in.
    comparable: int = 0
    areas: list[float] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)
    ms: list[float] = field(default_factory=list)

    def report(self) -> dict[str, object]:
        return {
            "model": self.name,
            "frames_sampled": self.frames,
            "frames_with_a_detection": self.frames_with_a_box,
            "boxes": self.boxes,
            "boxes_on_static_background": self.on_static,
            "pct_on_static_background": _pct(self.on_static, self.boxes),
            "boxes_repeating_in_place": self.repeated,
            "pct_repeating_in_place": _pct(self.repeated, self.comparable),
            "median_box_pct_of_frame": round(statistics.median(self.areas) * 100, 3)
            if self.areas
            else None,
            "median_score": round(statistics.median(self.scores), 3) if self.scores else None,
            "median_ms_per_frame": round(statistics.median(self.ms), 1) if self.ms else None,
        }


def _pct(part: int, whole: int) -> float | None:
    return round(100.0 * part / whole, 1) if whole else None


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / union if union > 0 else 0.0


def _detector(path: str, confidence: float):
    """Built through `build_detector`, so each file is decoded by its own sidecar.

    The whole reason this script is trustworthy: reading a YOLOv5 export as a YOLO11 one
    silently takes the objectness column for a class score and produces confident wrong
    boxes, which would make this a comparison between one detector and a bug.
    """
    from app.vision.model_meta import build_detector

    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = REPO_ROOT / resolved
    return build_detector(resolved, min_confidence=confidence)


def compare(
    clip: Path,
    models: list[str],
    *,
    every_s: float,
    confidence: float,
    static_top: float,
    repeat_iou: float,
    render: Path | None,
) -> list[dict[str, object]]:
    import cv2

    capture = cv2.VideoCapture(str(clip))
    if not capture.isOpened():
        raise SystemExit(f"could not open {clip}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, round(fps * every_s))

    built = [(name, _detector(name, confidence)) for name in models]
    readings = {name: Reading(name=Path(name).stem) for name, _ in built}
    previous: dict[str, list[tuple[float, float, float, float]]] = {name: [] for name, _ in built}
    writer = None
    # Distinct per model, and only two are needed here. Cyan and magenta because they are
    # the two the overlay does NOT use for sacks, so a burned-in count cannot be mistaken
    # for one of these.
    colours = [(255, 255, 0), (255, 0, 255), (0, 255, 255)]

    index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        if index % step:
            index += 1
            continue
        height, width = frame.shape[:2]
        canvas = frame.copy() if render else None

        for slot, (name, detector) in enumerate(built):
            reading = readings[name]
            reading.frames += 1
            started = time.perf_counter()
            detections = detector.detect(frame)
            reading.ms.append((time.perf_counter() - started) * 1000.0)

            current: list[tuple[float, float, float, float]] = []
            for det in detections:
                if det.class_name != "sack":
                    continue
                x1, y1, x2, y2 = det.bbox
                reading.boxes += 1
                reading.scores.append(float(det.confidence))
                reading.areas.append(max(0.0, (x2 - x1) * (y2 - y1)) / (width * height))
                # The wall of stacked sacks. Judged on the box CENTRE: a tall box that
                # starts in the stack and reaches the bed is a real carry and must not be
                # counted against the detector.
                if (y1 + y2) / 2 < height * static_top:
                    reading.on_static += 1
                box = (float(x1), float(y1), float(x2), float(y2))
                current.append(box)
                if previous[name]:
                    reading.comparable += 1
                    if any(_iou(box, old) > repeat_iou for old in previous[name]):
                        reading.repeated += 1
                if canvas is not None:
                    colour = colours[slot % len(colours)]
                    cv2.rectangle(canvas, (int(x1), int(y1)), (int(x2), int(y2)), colour, 1)
                    cv2.putText(
                        canvas,
                        f"{det.confidence:.2f}",
                        (int(x1), max(9, int(y1) - 2)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.3,
                        colour,
                        1,
                    )
            if current:
                reading.frames_with_a_box += 1
            previous[name] = current

        if canvas is not None:
            if writer is None:
                writer = cv2.VideoWriter(
                    str(render), cv2.VideoWriter_fourcc(*"mp4v"), 2.0, (width, height)
                )
            for slot, (name, _) in enumerate(built):
                cv2.putText(
                    canvas,
                    Path(name).stem,
                    (4, 12 + slot * 12),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.35,
                    colours[slot % len(colours)],
                    1,
                )
            writer.write(canvas)
        index += 1

    capture.release()
    if writer is not None:
        writer.release()
    print(
        f"clip: {clip.name}  {total} frames @ {fps:.1f} fps, sampled every {every_s}s", flush=True
    )
    return [readings[name].report() for name, _ in built]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clip", type=Path)
    parser.add_argument("models", nargs="+")
    parser.add_argument("--every-s", type=float, default=3.0)
    parser.add_argument("--confidence", type=float, default=0.35)
    parser.add_argument(
        "--static-top",
        type=float,
        default=0.22,
        help="fraction of frame height the static sack wall occupies (default 0.22, "
        "measured on this site's north-out camera)",
    )
    parser.add_argument("--repeat-iou", type=float, default=0.5)
    parser.add_argument("--render", type=Path, default=None)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()

    reports = compare(
        args.clip,
        args.models,
        every_s=args.every_s,
        confidence=args.confidence,
        static_top=args.static_top,
        repeat_iou=args.repeat_iou,
        render=args.render,
    )
    columns = [
        ("model", "model", 30),
        ("boxes", "boxes", 7),
        ("pct_on_static_background", "on wall %", 11),
        ("pct_repeating_in_place", "repeat %", 10),
        ("median_box_pct_of_frame", "box % frame", 13),
        ("median_score", "score", 7),
        ("median_ms_per_frame", "ms/frame", 10),
    ]
    print()
    print("".join(head.ljust(width) for _, head, width in columns))
    for report in reports:
        print("".join(str(report.get(key)).ljust(width) for key, _, width in columns))
    print(
        "\nNot precision or recall. These say whether a detector is spending its output on "
        "the static background — see this file's docstring."
    )
    if args.json:
        args.json.write_text(json.dumps(reports, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
