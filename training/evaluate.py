#!/usr/bin/env python3
"""Accuracy gate — NFR-204 requires precision AND recall ≥ 0.97 (TDD §14 step 3).

    python3 training/evaluate.py --weights training/artifacts/best.pt \
        --data training/dataset/synth/data.yaml --split test

**This script will not certify a model on synthetic data, and that is deliberate.**
NFR-204 is a claim about a real mill: "precision & recall ≥0.97 on held-out mill
test set". A figure measured on generated images says the model learned the
generator, which is a necessary step and not the same claim. When the dataset is
synthetic the verdict is `BRING_UP` however good the numbers are, and only a
dataset marked real can produce `PASS`.

A dataset is treated as real unless its path or its `data.yaml` says otherwise, so
the failure mode is a *harder* gate rather than an accidental pass.

**Real frames are not enough on their own.** `training/site_dataset.py` produces
real frames with *assisted* labels: a heuristic proposes the boxes and a reviewer
accepts or rejects whole tracks. Scoring a model against those measures agreement
with the proposal heuristic, and a detector that learned the same bias scores well
for the wrong reason. So NFR-204 needs both — real footage AND labels a person drew
or checked box by box (`label_provenance: human-verified`). Anything weaker is
`BRING_UP`, on the same fail-closed rule as `looks_synthetic`.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import yaml

PRECISION_FLOOR = 0.97
RECALL_FLOOR = 0.97

#: The only label provenance a dataset may declare and still certify NFR-204.
VERIFIED_LABELS = "human-verified"


def looks_synthetic(data: Path) -> bool:
    """Whether this dataset may NOT be used to clear the bring-up banner.

    NFR-204 is a claim about real footage from this mill, so a PASS verdict on
    generated scenes must be impossible. That makes this function a gate, and a gate
    has to fail **closed**.

    It used to fail open: the test was "does the path contain 'synth'", so
    `--out training/dataset/v2` made generated data eligible for PASS. The name of a
    directory is not evidence about what is in it.

    Now the generator stamps `synthetic: true` into `data.yaml`, and anything that
    cannot be read as an explicit `synthetic: false` is treated as synthetic. That is
    the conservative direction: mislabelling real data as synthetic costs a banner
    that stays up until someone corrects the file, while the other mistake ships an
    unvalidated model reported as production-valid.
    """
    if "synth" in str(data).lower():
        return True
    try:
        raw = yaml.safe_load(data.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        # Unreadable dataset descriptor: we cannot establish that this is real mill
        # footage, so we do not let it clear the banner.
        return True
    if "synth" in str(raw.get("path", "")).lower():
        return True
    declared = raw.get("synthetic")
    if declared is None:
        # Undeclared. Real mill datasets are assembled deliberately (DR-101) and can
        # carry one line saying so; silence is not a claim of authenticity.
        return True
    return bool(declared)


def label_provenance(data: Path) -> str:
    """How the boxes in this dataset were produced, read fail-closed.

    An unreadable or undeclared descriptor returns "undeclared", which is not
    `human-verified` and therefore cannot certify. A dataset whose labels really
    were drawn by hand says so in one line; silence is not that claim.
    """
    try:
        raw = yaml.safe_load(data.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return "undeclared"
    declared = raw.get("label_provenance")
    return str(declared) if declared else "undeclared"


def evaluate(weights: Path, data: Path, split: str, imgsz: int) -> dict:
    from ultralytics import YOLO

    model = YOLO(str(weights))
    metrics = model.val(
        data=str(data), split=split, imgsz=imgsz, device="cpu", plots=False
    )
    box = metrics.box
    per_class = {}
    for index, name in (metrics.names or {}).items():
        try:
            precision, recall, ap50, ap = box.class_result(int(index))
        except (IndexError, TypeError):  # pragma: no cover - class absent from split
            continue
        per_class[name] = {
            "precision": round(float(precision), 4),
            "recall": round(float(recall), 4),
            "mAP50": round(float(ap50), 4),
            "mAP50_95": round(float(ap), 4),
        }
    synthetic = looks_synthetic(data)
    provenance = label_provenance(data)
    certifiable = not synthetic and provenance == VERIFIED_LABELS
    precision, recall = float(box.mp), float(box.mr)
    meets_floor = precision >= PRECISION_FLOOR and recall >= RECALL_FLOOR
    return {
        "evaluated_at": datetime.now(UTC).isoformat(),
        "weights": str(weights),
        "data": str(data),
        "split": split,
        "imgsz": imgsz,
        "dataset_is_synthetic": synthetic,
        "label_provenance": provenance,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "mAP50": round(float(box.map50), 4),
        "mAP50_95": round(float(box.map), 4),
        "per_class": per_class,
        "floors": {"precision": PRECISION_FLOOR, "recall": RECALL_FLOOR},
        "meets_numeric_floor": meets_floor,
        # BRING_UP is not a soft PASS. It means: this model may run, the UI must
        # keep the "counts not production-valid" banner up, and NFR-204 is unmet.
        "verdict": ("PASS" if meets_floor else "FAIL") if certifiable else "BRING_UP",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--weights", type=Path, default=Path("training/artifacts/best.pt")
    )
    parser.add_argument(
        "--data", type=Path, default=Path("training/dataset/synth/data.yaml")
    )
    parser.add_argument("--split", default="test")
    parser.add_argument("--imgsz", type=int, default=512)
    parser.add_argument(
        "--report", type=Path, default=Path("training/artifacts/evaluation.json")
    )
    args = parser.parse_args()

    report = evaluate(args.weights, args.data, args.split, args.imgsz)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"precision {report['precision']:.4f}  recall {report['recall']:.4f}")
    print(f"mAP50 {report['mAP50']:.4f}  mAP50-95 {report['mAP50_95']:.4f}")
    for name, values in report["per_class"].items():
        print(f"  {name:<8} P {values['precision']:.4f}  R {values['recall']:.4f}")
    print(f"verdict: {report['verdict']}")
    if report["verdict"] == "BRING_UP":
        reason = (
            "synthetic dataset"
            if report["dataset_is_synthetic"]
            else f"labels are {report['label_provenance']}, not {VERIFIED_LABELS}"
        )
        print(
            f"  {reason} — NFR-204 is NOT met by this number. The bring-up banner\n"
            "  stays up until real footage with hand-checked labels clears the floors."
        )
    print(f"report -> {args.report}")
    return 0 if report["verdict"] in ("PASS", "BRING_UP") else 1


if __name__ == "__main__":
    raise SystemExit(main())
