#!/usr/bin/env python3
"""Write a YOLO-format dataset of synthetic loading scenes.

    python3 training/synth/generate.py --train 3000 --val 600 --test 600

Splits are separated by seed range, not by shuffling one pool, so a val or test
scene can never be a near-duplicate of a training scene with a different crop.
That matters more than usual here: every image comes from one generator, and a
leaky split would report an accuracy the model has not earned.
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from synth.scene import CLASS_NAMES, SceneParams, render

#: Seed blocks per split. Disjoint by construction.
SEED_BASE = {"train": 1_000_000, "val": 5_000_000, "test": 9_000_000}


def _one(args: tuple[Path, str, int, int, int, int]) -> int:
    root, split, index, seed, width, height = args
    scene = render(seed, SceneParams(width=width, height=height))
    stem = f"{split}_{index:06d}"
    cv2.imwrite(str(root / "images" / split / f"{stem}.jpg"), scene.image)
    lines = [
        f"{cls} {x:.6f} {y:.6f} {w:.6f} {h:.6f}" for cls, x, y, w, h in scene.labels
    ]
    (root / "labels" / split / f"{stem}.txt").write_text(
        "\n".join(lines), encoding="utf-8"
    )
    return len(scene.labels)


def build(
    root: Path, counts: dict[str, int], width: int, height: int, workers: int
) -> dict:
    for split in counts:
        (root / "images" / split).mkdir(parents=True, exist_ok=True)
        (root / "labels" / split).mkdir(parents=True, exist_ok=True)
    summary: dict[str, int] = {}
    for split, count in counts.items():
        jobs = [
            (root, split, index, SEED_BASE[split] + index, width, height)
            for index in range(count)
        ]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            boxes = list(pool.map(_one, jobs, chunksize=16))
        summary[split] = sum(boxes)
        print(f"  {split}: {count} images, {sum(boxes)} labelled objects")
    data = {
        "path": str(root.resolve()),
        "train": "images/train",
        "val": "images/val",
        "test": "images/test",
        "names": dict(enumerate(CLASS_NAMES)),
        # The generator STAMPS its own output. `evaluate.py` refuses a PASS verdict on
        # synthetic data (NFR-204 is about this mill's real footage), and it used to
        # decide that by looking for "synth" in the path — so `--out dataset/v2` made
        # computer-generated scenes eligible to clear the bring-up banner. A dataset
        # should declare what it is rather than be guessed at by its filename.
        "synthetic": True,
        "generator": "training/synth/generate.py",
    }
    (root / "data.yaml").write_text(
        yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="training/dataset/synth", type=Path)
    parser.add_argument("--train", type=int, default=3000)
    parser.add_argument("--val", type=int, default=600)
    parser.add_argument("--test", type=int, default=600)
    parser.add_argument("--width", type=int, default=960)
    parser.add_argument("--height", type=int, default=540)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    counts = {"train": args.train, "val": args.val, "test": args.test}
    print(f"generating {sum(counts.values())} scenes at {args.width}x{args.height}")
    build(args.out, counts, args.width, args.height, args.workers)
    print(f"wrote {args.out}/data.yaml")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
