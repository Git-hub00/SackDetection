#!/usr/bin/env python3
"""Turn a site's own CCTV footage into a labelled sack dataset (DR-101, FS-1002).

    # 1. propose — find candidate sacks and render review sheets
    python3 training/site_dataset.py propose --video site.mp4 --out work/site-a

    # 2. a human looks at work/site-a/review/*.png and writes decisions.json

    # 3. build — turn the accepted tracks into a YOLO dataset
    python3 training/site_dataset.py build --out work/site-a

**Why this exists.** The detector shipped from `training/synth` learned generated
scenes. It finds bag-shaped blobs in the abstract and it does not know what a jute
sack looks like at 352x288 through an H.265 encoder in a dark shed — which is what
a real mill camera produces. Closing that gap needs labelled frames from the site
itself, and the cost of producing them by hand is the reason sites do not have
them. DR-101 records the need; this is the tool that meets it.

**What makes it cheap.** Sacks are handled one at a time, so a sack moving through
the bay is a bright compact region that *translates* against a background which
does not. Differencing against a temporal median finds those regions, and linking
them across frames turns thousands of individual boxes into a few dozen tracks —
one per carrying event. A reviewer then makes a few dozen yes/no decisions instead
of drawing a few thousand rectangles, and one "yes" yields every frame of that
event as a label.

**What it is not.** These are *assisted* labels: a detector-free heuristic proposes
them and a human accepts or rejects whole tracks. Box edges come from a threshold,
not from a person's judgement, so they are looser than hand-drawn ground truth. The
dataset descriptor records that (`label_provenance: assisted`), and
`training/evaluate.py` refuses to certify NFR-204 against anything but
`human-verified` labels. Assisted labels are good enough to *train* on and not good
enough to *certify* with — treating those as the same thing is how a model gets
declared accurate against its own guesses.

The proposal heuristic is tuned for "light sack, darker surroundings", which is the
common mill case (woven polypropylene against a truck bed or a shed interior). A
site where sacks are darker than their background needs `--polarity dark`.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

REPO = Path(__file__).resolve().parents[1]

CLASS_SACK = 0
CLASS_VEHICLE = 1
CLASS_NAMES = ("sack", "vehicle")

#: Frames sampled to build the temporal-median background. Enough to out-vote any
#: single worker standing still for a few seconds, cheap enough to hold in memory.
BACKGROUND_SAMPLES = 240

#: A proposal must be this much brighter than the background AND this bright in
#: absolute terms. The second test is what keeps a pale shadow-edge out.
MIN_DELTA = 35
MIN_ABSOLUTE = 120

#: Plausible sack footprint as a fraction of frame area. The lower bound drops
#: sensor noise; the upper bound drops whole-stack regions and lighting changes.
MIN_AREA_FRAC = 0.0007
MAX_AREA_FRAC = 0.05
MIN_ASPECT, MAX_ASPECT = 0.3, 3.2

#: Track linking. A sack carried at walking pace moves a few px per frame at 25fps;
#: MAX_GAP lets a track survive a brief occlusion behind a stanchion.
MAX_LINK_DISTANCE = 22.0
MAX_GAP_FRAMES = 6
MIN_TRACK_OBSERVATIONS = 5
MIN_TRACK_PATH_PX = 25.0

REVIEW_ROWS_PER_SHEET = 10
REVIEW_SAMPLES_PER_TRACK = 5


@dataclass
class Track:
    """One candidate handling event: the same bright region, frame after frame."""

    index: int
    observations: list[tuple[int, tuple[int, int, int, int]]] = field(
        default_factory=list
    )

    @property
    def first_frame(self) -> int:
        return self.observations[0][0]

    @property
    def last_frame(self) -> int:
        return self.observations[-1][0]

    def centre(self, box: tuple[int, int, int, int]) -> tuple[float, float]:
        x, y, w, h = box
        return x + w / 2, y + h / 2

    def path_length(self) -> float:
        total = 0.0
        for (_, a), (_, b) in zip(self.observations, self.observations[1:]):
            ax, ay = self.centre(a)
            bx, by = self.centre(b)
            total += float(np.hypot(bx - ax, by - ay))
        return total

    def displacement(self) -> float:
        ax, ay = self.centre(self.observations[0][1])
        bx, by = self.centre(self.observations[-1][1])
        return float(np.hypot(bx - ax, by - ay))


# ── Proposal ───────────────────────────────────────────────────────────────


def read_frames(video: Path, stride: int = 1) -> tuple[list[np.ndarray], float]:
    """Decode the clip into memory, with the frame rate the container declares.

    Site bring-up clips are minutes, not hours: 3 700 CIF frames is ~1 GB, and
    holding them makes the temporal median and the track linking one pass each.
    A caller with a long clip passes a stride.
    """
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise SystemExit(f"cannot open {video}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    frames: list[np.ndarray] = []
    index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        if index % stride == 0:
            frames.append(frame)
        index += 1
    capture.release()
    if not frames:
        raise SystemExit(f"{video} decoded no frames")
    return frames, fps


def background_of(frames: list[np.ndarray]) -> np.ndarray:
    """Per-pixel temporal median: the bay with the traffic taken out."""
    step = max(1, len(frames) // BACKGROUND_SAMPLES)
    sample = np.stack(frames[::step])
    return np.median(sample, axis=0).astype(np.uint8)


def candidate_boxes(
    frame: np.ndarray,
    background_gray: np.ndarray,
    polarity: Literal["light", "dark"],
) -> list[tuple[int, int, int, int]]:
    """Bright (or dark) compact regions that are not part of the background."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.int16)
    if polarity == "light":
        mask = ((gray - background_gray) > MIN_DELTA) & (gray > MIN_ABSOLUTE)
    else:
        mask = ((background_gray - gray) > MIN_DELTA) & (gray < 255 - MIN_ABSOLUTE)

    binary = (mask.astype(np.uint8)) * 255
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

    height, width = gray.shape
    area = float(height * width)
    found = []
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (MIN_AREA_FRAC * area <= w * h <= MAX_AREA_FRAC * area):
            continue
        if not (MIN_ASPECT <= w / max(h, 1) <= MAX_ASPECT):
            continue
        found.append((x, y, w, h))
    return found


def link_tracks(per_frame: dict[int, list[tuple[int, int, int, int]]]) -> list[Track]:
    """Greedy nearest-centre linking, one observation per track per frame.

    Deliberately simple. The output is reviewed by a human before it becomes a
    label, so a split track costs one extra yes/no and a merged one is visible on
    the review sheet as an event that changes shape half way through.
    """
    tracks: list[Track] = []
    for frame_index in sorted(per_frame):
        claimed: set[int] = set()
        for box in per_frame[frame_index]:
            cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
            best: Track | None = None
            best_distance = float("inf")
            for track in tracks:
                if frame_index - track.last_frame > MAX_GAP_FRAMES:
                    continue
                if id(track) in claimed:
                    continue
                lx, ly = track.centre(track.observations[-1][1])
                distance = float(np.hypot(lx - cx, ly - cy))
                if distance < best_distance:
                    best, best_distance = track, distance
            if best is not None and best_distance <= MAX_LINK_DISTANCE:
                best.observations.append((frame_index, box))
                claimed.add(id(best))
            else:
                tracks.append(
                    Track(index=len(tracks), observations=[(frame_index, box)])
                )

    keep = [
        track
        for track in tracks
        if len(track.observations) >= MIN_TRACK_OBSERVATIONS
        and track.path_length() >= MIN_TRACK_PATH_PX
    ]
    keep.sort(key=lambda track: -track.path_length())
    for position, track in enumerate(keep):
        track.index = position
    return keep


# ── Box refinement ─────────────────────────────────────────────────────────


def refine(
    frame: np.ndarray,
    seed: tuple[int, int, int, int],
    polarity: Literal["light", "dark"],
) -> tuple[int, int, int, int]:
    """Grow a seed box out to the whole sack.

    The proposal threshold is global, so on a sack that is only partly sunlit it
    latches onto the brightest patch — a box a third of the true size. Training on
    that teaches the detector to predict thirds of sacks, which then fails the
    zone-crossing test the FSM does on box centres.

    Re-thresholding inside a generous local window with Otsu fixes it: within the
    window the decision is only "sack or not-sack", which is close to the two-mode
    histogram Otsu assumes, and the component touching the seed is the sack.
    """
    height, width = frame.shape[:2]
    x, y, w, h = seed
    pad = int(max(w, h) * 1.6) + 6
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(width, x + w + pad), min(height, y + h + pad)
    window = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    if window.size == 0:
        return seed

    window = cv2.GaussianBlur(window, (3, 3), 0)
    mode = cv2.THRESH_BINARY if polarity == "light" else cv2.THRESH_BINARY_INV
    _, binary = cv2.threshold(window, 0, 255, mode | cv2.THRESH_OTSU)

    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if count <= 1:
        return seed
    # The component holding the seed centre; if the seed centre landed on a hole,
    # fall back to the largest component in the window.
    seed_x = int(np.clip(x + w // 2 - x0, 0, window.shape[1] - 1))
    seed_y = int(np.clip(y + h // 2 - y0, 0, window.shape[0] - 1))
    component = int(labels[seed_y, seed_x])
    if component == 0:
        component = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))

    cx, cy, cw, ch, area = stats[component]
    frame_area = float(height * width)
    if area <= 0 or not (
        MIN_AREA_FRAC * frame_area <= cw * ch <= MAX_AREA_FRAC * frame_area
    ):
        return seed
    if not (MIN_ASPECT <= cw / max(ch, 1) <= MAX_ASPECT):
        return seed
    # Never shrink: the seed already passed the size and shape tests, and a
    # refinement that only ever grows cannot turn a good box into a worse one.
    nx0, ny0 = min(x, x0 + cx), min(y, y0 + cy)
    nx1, ny1 = max(x + w, x0 + cx + cw), max(y + h, y0 + cy + ch)
    return (nx0, ny0, nx1 - nx0, ny1 - ny0)


# ── Review sheets ──────────────────────────────────────────────────────────


def review_sheets(
    frames: list[np.ndarray],
    tracks: list[Track],
    out: Path,
    polarity: Literal["light", "dark"],
) -> list[Path]:
    """One row per track, five moments along it, so a reviewer can judge the event.

    Judging a whole track rather than a single crop is the point: a sack being
    carried moves and changes aspect, a worker's pale shirt does neither, and that
    difference is only visible across time.
    """
    out.mkdir(parents=True, exist_ok=True)
    crop_px, tile_px, tag_px = 110, 150, 120
    rows = []
    for track in tracks:
        observations = track.observations
        picks = [
            int(round(k * (len(observations) - 1) / (REVIEW_SAMPLES_PER_TRACK - 1)))
            for k in range(REVIEW_SAMPLES_PER_TRACK)
        ]
        tiles = []
        for pick in picks:
            frame_index, box = observations[pick]
            image = frames[frame_index].copy()
            x, y, w, h = refine(image, box, polarity)
            cv2.rectangle(image, (x, y), (x + w, y + h), (0, 255, 0), 1)
            height, width = image.shape[:2]
            cx, cy = x + w // 2, y + h // 2
            x0 = max(0, min(width - crop_px, cx - crop_px // 2))
            y0 = max(0, min(height - crop_px, cy - crop_px // 2))
            crop = image[y0 : y0 + crop_px, x0 : x0 + crop_px]
            tiles.append(
                cv2.resize(crop, (tile_px, tile_px), interpolation=cv2.INTER_LANCZOS4)
            )
        tag = np.zeros((tile_px, tag_px, 3), np.uint8)
        cv2.putText(
            tag,
            f"T{track.index}",
            (6, 50),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (0, 255, 255),
            2,
        )
        cv2.putText(
            tag,
            f"n={len(observations)}",
            (6, 80),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (255, 255, 255),
            1,
        )
        cv2.putText(
            tag,
            f"f{track.first_frame}",
            (6, 104),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (200, 200, 200),
            1,
        )
        rows.append(np.hstack([tag] + tiles))

    written = []
    for start in range(0, len(rows), REVIEW_ROWS_PER_SHEET):
        path = out / f"tracks_{start // REVIEW_ROWS_PER_SHEET:02d}.png"
        cv2.imwrite(str(path), np.vstack(rows[start : start + REVIEW_ROWS_PER_SHEET]))
        written.append(path)
    return written


# ── Dataset assembly ───────────────────────────────────────────────────────


def split_of(frame_index: int, total: int) -> str:
    """Chronological split: first 70% train, next 15% val, last 15% test.

    Not random. Consecutive frames of one carrying event are near-duplicates, so a
    random split puts the same sack in train and test and reports a validation
    score that measures memorisation. Splitting on time keeps whole events on one
    side of the line.
    """
    position = frame_index / max(total - 1, 1)
    if position < 0.70:
        return "train"
    return "val" if position < 0.85 else "test"


def build_dataset(
    frames: list[np.ndarray],
    tracks: list[Track],
    accepted: set[int],
    out: Path,
    polarity: Literal["light", "dark"],
    every: int,
    verified: bool,
    source: str,
    reviewer: str,
) -> dict[str, object]:
    """Write a YOLO dataset from the accepted tracks.

    Only frames that carry at least one accepted box are written. A frame holding a
    *rejected* track and nothing else is skipped rather than emitted empty: the
    rejected region looks exactly like a sack to a threshold, and teaching the model
    "this bright blob is background" on a box we declined to label — rather than
    declared negative — would suppress real detections.
    """
    dataset = out / "dataset"
    if dataset.exists():
        shutil.rmtree(dataset)

    per_frame: dict[int, list[tuple[int, int, int, int]]] = {}
    rejected_frames: set[int] = set()
    for track in tracks:
        for frame_index, box in track.observations:
            if track.index in accepted:
                per_frame.setdefault(frame_index, []).append(box)
            else:
                rejected_frames.add(frame_index)

    counts = {"train": 0, "val": 0, "test": 0}
    boxes_written = 0
    for frame_index in sorted(per_frame):
        if frame_index % every:
            continue
        image = frames[frame_index]
        height, width = image.shape[:2]
        lines = []
        for box in per_frame[frame_index]:
            x, y, w, h = refine(image, box, polarity)
            cx, cy = (x + w / 2) / width, (y + h / 2) / height
            lines.append(
                f"{CLASS_SACK} {cx:.6f} {cy:.6f} {w / width:.6f} {h / height:.6f}"
            )
        if not lines:
            continue
        split = split_of(frame_index, len(frames))
        stem = f"{split}_{frame_index:06d}"
        (dataset / "images" / split).mkdir(parents=True, exist_ok=True)
        (dataset / "labels" / split).mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(dataset / "images" / split / f"{stem}.jpg"), image)
        (dataset / "labels" / split / f"{stem}.txt").write_text("\n".join(lines) + "\n")
        counts[split] += 1
        boxes_written += len(lines)

    # Every split must exist for Ultralytics, even when a short clip puts no
    # accepted event in the last 15% of its timeline.
    for split in counts:
        (dataset / "images" / split).mkdir(parents=True, exist_ok=True)
        (dataset / "labels" / split).mkdir(parents=True, exist_ok=True)

    descriptor = {
        "path": str(dataset.resolve()),
        "train": "images/train",
        "val": "images/val",
        "test": "images/test",
        "names": {CLASS_SACK: "sack", CLASS_VEHICLE: "vehicle"},
        # Provenance, read by training/evaluate.py. `synthetic: false` says these are
        # real frames; `label_provenance` says how trustworthy the boxes on them are.
        # Both must be favourable before a run can claim NFR-204.
        "synthetic": False,
        "label_provenance": "human-verified" if verified else "assisted",
        "reviewed_by": reviewer,
        "source_video": source,
        "accepted_tracks": sorted(accepted),
        "rejected_tracks": sorted({t.index for t in tracks} - accepted),
        "frames_written": counts,
        "boxes_written": boxes_written,
        "frames_skipped_rejected_only": len(rejected_frames - set(per_frame)),
    }
    (dataset / "data.yaml").write_text(
        "\n".join(
            [
                f"path: {descriptor['path']}",
                "train: images/train",
                "val: images/val",
                "test: images/test",
                "names:",
                f"  {CLASS_SACK}: sack",
                f"  {CLASS_VEHICLE}: vehicle",
                "synthetic: false",
                f"label_provenance: {descriptor['label_provenance']}",
                f"reviewed_by: {reviewer}",
                f"source_video: {source}",
                "",
            ]
        )
    )
    (out / "dataset.json").write_text(json.dumps(descriptor, indent=2) + "\n")
    return descriptor


# ── Commands ───────────────────────────────────────────────────────────────


def command_propose(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    frames, fps = read_frames(Path(args.video))
    background = background_of(frames)
    background_gray = cv2.cvtColor(background, cv2.COLOR_BGR2GRAY).astype(np.int16)
    cv2.imwrite(str(out / "background.png"), background)

    per_frame: dict[int, list[tuple[int, int, int, int]]] = {}
    for index, frame in enumerate(frames):
        boxes = candidate_boxes(frame, background_gray, args.polarity)
        if boxes:
            per_frame[index] = boxes

    tracks = link_tracks(per_frame)
    sheets = review_sheets(frames, tracks, out / "review", args.polarity)

    proposals = {
        "video": str(Path(args.video).resolve()),
        "frames": len(frames),
        "fps": fps,
        "polarity": args.polarity,
        "tracks": [
            {
                "index": track.index,
                "first_frame": track.first_frame,
                "last_frame": track.last_frame,
                "observations": len(track.observations),
                "path_px": round(track.path_length(), 1),
                "displacement_px": round(track.displacement(), 1),
                "boxes": [
                    [frame_index, *box] for frame_index, box in track.observations
                ],
            }
            for track in tracks
        ],
    }
    (out / "proposals.json").write_text(json.dumps(proposals) + "\n")

    print(f"{len(frames)} frames at {fps:.1f} fps · {len(tracks)} candidate tracks")
    for sheet in sheets:
        print(f"  review sheet {sheet}")
    print(f"\nNow look at the sheets and write {out / 'decisions.json'}:")
    print('  {"accepted": [0, 1, 2], "verified": false}')
    return 0


def command_build(args: argparse.Namespace) -> int:
    out = Path(args.out)
    proposals_path = out / "proposals.json"
    decisions_path = out / "decisions.json"
    if not proposals_path.is_file():
        raise SystemExit(f"{proposals_path} missing — run `propose` first")
    if not decisions_path.is_file():
        raise SystemExit(f"{decisions_path} missing — review the sheets and write it")

    proposals = json.loads(proposals_path.read_text())
    decisions = json.loads(decisions_path.read_text())
    accepted = set(decisions.get("accepted", []))
    if not accepted:
        raise SystemExit("decisions.json accepts no tracks — nothing to build")

    known = {track["index"] for track in proposals["tracks"]}
    unknown = accepted - known
    if unknown:
        # Loudly, not silently: a typo'd id would otherwise shrink the dataset with
        # no sign that a reviewer's decision was dropped.
        raise SystemExit(f"decisions.json accepts unknown track ids: {sorted(unknown)}")

    frames, _ = read_frames(Path(proposals["video"]))
    tracks = [
        Track(
            index=entry["index"],
            observations=[
                (row[0], (row[1], row[2], row[3], row[4])) for row in entry["boxes"]
            ],
        )
        for entry in proposals["tracks"]
    ]
    descriptor = build_dataset(
        frames,
        tracks,
        accepted,
        out,
        proposals["polarity"],
        args.every,
        bool(decisions.get("verified", False)),
        proposals["video"],
        str(decisions.get("reviewer", "unattributed")),
    )
    print(json.dumps(descriptor, indent=2))
    return 0


def command_mix(args: argparse.Namespace) -> int:
    """Write a data.yaml that trains on site frames *and* the synthetic set.

    Fine-tuning on site frames alone would be a downgrade dressed as an upgrade.
    This dataset labels sacks and nothing else — the site clip has no frame where a
    whole vehicle is visible — so a run over it teaches the model that the vehicle
    class never occurs, and FS-306's vehicle-derived counting region stops working
    at every *other* camera. Keeping the synthetic split in the mix preserves the
    class the site data cannot supply, which is exactly what it is good for.

    The mix is real-first: the site split is listed before the synthetic one, and
    validation runs on site frames only, so early stopping is decided by
    performance on real footage rather than on generated scenes.
    """
    site = Path(args.site).resolve()
    synthetic = Path(args.synthetic).resolve()
    for root in (site, synthetic):
        if not (root / "images" / "train").is_dir():
            raise SystemExit(f"{root} is not a YOLO dataset root")

    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "\n".join(
            [
                "# Generated by training/site_dataset.py mix — do not edit by hand.",
                "path: /",
                "train:",
                f"  - {site / 'images' / 'train'}",
                f"  - {synthetic / 'images' / 'train'}",
                "# Validation and test are site-only: a score dominated by generated",
                "# images would hide a model that got worse on the footage that matters.",
                f"val: {site / 'images' / 'val'}",
                f"test: {site / 'images' / 'test'}",
                "names:",
                f"  {CLASS_SACK}: sack",
                f"  {CLASS_VEHICLE}: vehicle",
                # Mixed provenance is reported as its weakest part. The test split is
                # real, but its labels are assisted, so this dataset still cannot
                # certify NFR-204 — see training/evaluate.py.
                "synthetic: false",
                "label_provenance: assisted",
                f"source_video: {args.source or 'mixed site + synthetic'}",
                "",
            ]
        )
    )
    print(f"wrote {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    propose = sub.add_parser(
        "propose", help="find candidate sack tracks in site footage"
    )
    propose.add_argument("--video", required=True)
    propose.add_argument("--out", required=True)
    propose.add_argument("--polarity", choices=("light", "dark"), default="light")
    propose.set_defaults(handler=command_propose)

    build = sub.add_parser("build", help="turn accepted tracks into a YOLO dataset")
    build.add_argument("--out", required=True)
    build.add_argument(
        "--every",
        type=int,
        default=2,
        help="keep every Nth labelled frame; consecutive frames are near-duplicates",
    )
    build.set_defaults(handler=command_build)

    mix = sub.add_parser(
        "mix", help="data.yaml combining a site dataset with the synthetic set"
    )
    mix.add_argument("--site", required=True, help="site dataset root (…/dataset)")
    mix.add_argument(
        "--synthetic", default=str(REPO / "training" / "dataset" / "synth")
    )
    mix.add_argument("--out", required=True, help="path of the data.yaml to write")
    mix.add_argument("--source", default="")
    mix.set_defaults(handler=command_mix)

    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
