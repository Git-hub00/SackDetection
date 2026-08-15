#!/usr/bin/env python3
"""Train the sack/vehicle detector (TDD §14 step 2).

    python3 training/finetune.py --data training/dataset/synth/data.yaml

Two datasets, one command. Point ``--data`` at the synthetic set to get a working
detector today, or at a real labelled mill set to get the production one — the
recipe does not change, which is the whole point of building the chain before the
footage arrives.

**Model choice.** YOLO11 (AGPL-3.0 for the weights, so the *shipped* production
model must come from the Apache-2.0 RF-DETR path in TDD §2 — see the licence note
below). It is used here because it trains to a usable state on a CPU-only host in
hours rather than days, which is what makes a same-day working detector possible.
The detector interface in ``app/vision/detect.py`` takes either, so swapping the
architecture does not touch counting logic.

**Augmentation.** Deliberately weighted towards the variation a *mounted camera*
sees rather than the variation a photo dataset sees: rotation and perspective for
mount drift, scale for lens and distance, HSV for shed lighting, and horizontal
flip because a bay can be approached from either side. Vertical flip is off — no
camera is mounted upside down, and training for it wastes capacity.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# One definition of "may this dataset certify anything", shared with the evaluator.
# Two copies of a fail-closed rule is one copy that drifts open.
from evaluate import label_provenance, looks_synthetic  # noqa: E402

LICENCE_NOTE = """
YOLO11 weights are AGPL-3.0. That is fine for internal evaluation and for the
synthetic bring-up model, but a model distributed to a customer must come from the
Apache-2.0 path the TDD specifies (RF-DETR). This script trains either; the licence
of what you ship is decided by which weights you start from, and `--weights` records
that choice in the run metadata so it cannot be lost.
""".strip()


def train(
    data: Path,
    *,
    weights: str,
    epochs: int,
    imgsz: int,
    batch: int,
    workers: int,
    project: Path,
    name: str,
    patience: int,
    lr0: float,
) -> Path:
    from ultralytics import YOLO

    # Absolute: ultralytics resolves a relative `project` against its own settings
    # root, so `training/runs` landed under `runs/detect/training/runs/…` and the
    # artifacts were not where every other script and the install guide look for
    # them. Resolving here keeps one documented location.
    project = project.resolve()
    model = YOLO(weights)
    model.train(
        data=str(data),
        epochs=epochs,
        imgsz=imgsz,
        batch=batch,
        workers=workers,
        project=str(project),
        name=name,
        exist_ok=True,
        device="cpu",
        patience=patience,
        # Adapting a converged model to a new domain wants a smaller step than
        # training one from COCO weights: at the from-scratch rate the first epochs
        # move far enough to undo what the model already knows, and the run ends
        # worse than it started while every logged loss looks normal.
        lr0=lr0,
        # Mount-drift and shed-lighting augmentation (see module docstring).
        degrees=10.0,
        translate=0.12,
        scale=0.5,
        shear=3.0,
        perspective=0.0005,
        fliplr=0.5,
        flipud=0.0,
        hsv_h=0.015,
        hsv_s=0.7,
        hsv_v=0.5,
        mosaic=1.0,
        close_mosaic=5,
        erasing=0.2,
        plots=False,
        val=True,
        seed=17,
    )
    run = project / name
    best = run / "weights" / "best.pt"
    metadata = {
        "trained_at": datetime.now(UTC).isoformat(),
        "data": str(data),
        "start_weights": weights,
        # Recorded so a resumed run is not mistaken for a from-scratch one: the
        # epoch count below is this invocation's, not the total the weights have
        # seen, and reading it as the total would overstate how much training the
        # model has actually had.
        "continued_from_checkpoint": weights.endswith(("last.pt", "best.pt")),
        "epochs": epochs,
        "imgsz": imgsz,
        "licence_note": LICENCE_NOTE,
        # Read out of the dataset descriptor, not guessed from the path. The card is
        # what a later reader uses to decide whether this model may clear the
        # bring-up banner, and `"synth" in path` answers a question about a
        # directory name — `--data work/site-a/mixed.yaml` is not synthetic by that
        # test and half of it is. `evaluate.looks_synthetic` fails closed, so an
        # unreadable or undeclared descriptor is recorded as synthetic.
        "synthetic": looks_synthetic(data),
        "label_provenance": label_provenance(data),
    }
    (run / "model_card.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )
    return best


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data", type=Path, default=Path("training/dataset/synth/data.yaml")
    )
    parser.add_argument("--weights", default="yolo11n.pt")
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--imgsz", type=int, default=512)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--project", type=Path, default=Path("training/runs"))
    parser.add_argument("--name", default="sack-detector")
    parser.add_argument("--patience", type=int, default=12)
    parser.add_argument(
        "--lr0",
        type=float,
        default=0.01,
        help="initial learning rate; use ~0.002 when adapting an already-trained model",
    )
    parser.add_argument("--out", type=Path, default=Path("training/artifacts/best.pt"))
    args = parser.parse_args()

    best = train(
        args.data,
        weights=args.weights,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        workers=args.workers,
        project=args.project,
        name=args.name,
        patience=args.patience,
        lr0=args.lr0,
    )
    if best.is_file():
        args.out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(best, args.out)
        print(f"best weights -> {args.out}")
    else:  # pragma: no cover - only when training aborted
        print(f"no best.pt produced under {best.parent}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
