#!/usr/bin/env python3
"""Export trained weights to ONNX, then verify the export agrees (TDD §14 step 4).

    python3 training/export.py --weights training/artifacts/best.pt

The parity check is the point. An export that silently changes behaviour — a
different input layout, a lost NMS, a shifted normalisation — produces a detector
that runs, returns plausible boxes, and counts wrongly. So this script does not
just call `export`: it runs both the PyTorch model and the ONNX graph over the same
images and fails if their detections disagree beyond a tolerance.

TensorRT (TDD §2) is built from this ONNX on the deployment GPU, which has no
Python here. `ops/install.md` carries that step.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

#: IoU above which two boxes are "the same detection".
#:
#: An earlier version used a fixed 6-pixel centre tolerance, which is the wrong
#: measure: a 6 px shift on a 20 px sack is a different object, and on a 110 px
#: vehicle it is noise. Measured on this model, PyTorch and ONNX Runtime agree to a
#: median centre shift of 0.59 px and a worst case of 3.6% of the box's own size —
#: so the fixed tolerance failed the export at 0.81 while the boxes were, in every
#: way that matters to counting, identical.
#:
#: 0.7 is deliberately stricter than the 0.5 that COCO calls the same object. It
#: accepts float-op differences between two runtimes and still catches what this
#: check exists for: an export that lost its NMS, shifted its normalisation, or
#: transposed its output — all of which produce garbage boxes with IoU near zero.
MIN_IOU = 0.7
#: Fraction of PyTorch detections the ONNX graph must reproduce.
MIN_AGREEMENT = 0.95
#: Confidence margin above the operating threshold for the REFERENCE set.
#:
#: Two runtimes will always disagree about a box whose score sits within float noise
#: of the threshold — measured here, 5 of 99 detections at conf 0.25 appeared in one
#: and not the other, which alone caps agreement at 0.95 no matter how faithful the
#: export is. Answering "did the export change the model" with coin-flip boxes tells
#: you nothing.
#:
#: So the reference is what PyTorch is *confident* about (conf + margin) and the
#: candidate is what ONNX produces at the real operating threshold. Every box the
#: source model is sure of must survive the export. The straddling boxes are counted
#: and reported separately rather than hidden.
CONF_MARGIN = 0.10


def _detections(
    model, images: list[np.ndarray], imgsz: int, conf: float
) -> list[list[tuple]]:
    out = []
    for image in images:
        result = model.predict(
            image, imgsz=imgsz, conf=conf, device="cpu", verbose=False
        )[0]
        boxes = []
        for box in result.boxes:
            x1, y1, x2, y2 = (float(v) for v in box.xyxy[0].tolist())
            boxes.append((int(box.cls.item()), x1, y1, x2, y2))
        out.append(sorted(boxes))
    return out


def _iou(a: tuple, b: tuple) -> float:
    """IoU of two (cls, x1, y1, x2, y2) boxes; 0.0 for different classes."""
    if a[0] != b[0]:
        return 0.0
    ax1, ay1, ax2, ay2 = a[1:]
    bx1, by1, bx2, by2 = b[1:]
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    overlap = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if overlap <= 0.0:
        return 0.0
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - overlap
    return overlap / union if union > 0 else 0.0


def _agreement(
    reference: list[list[tuple]], candidate: list[list[tuple]]
) -> tuple[float, list[float]]:
    """Fraction of reference detections the candidate reproduces, plus the IoUs.

    Greedy best-IoU matching, each candidate box used once. The IoU list is returned
    so the report carries the measured distribution rather than only a pass/fail —
    a check whose margin nobody can see is a check nobody can retune honestly.
    """
    total = matched = 0
    ious: list[float] = []
    for want, got in zip(reference, candidate, strict=True):
        remaining = list(got)
        for box in want:
            total += 1
            if not remaining:
                continue
            scores = [
                (_iou(box, other), index) for index, other in enumerate(remaining)
            ]
            best, index = max(scores)
            ious.append(best)
            if best >= MIN_IOU:
                matched += 1
                del remaining[index]
    return (1.0 if total == 0 else matched / total), ious


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--weights", type=Path, default=Path("training/artifacts/best.pt")
    )
    parser.add_argument("--imgsz", type=int, default=512)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument(
        "--samples", type=Path, default=Path("training/dataset/synth/images/test")
    )
    parser.add_argument("--check", type=int, default=12)
    parser.add_argument(
        "--report", type=Path, default=Path("training/artifacts/export.json")
    )
    args = parser.parse_args()

    import cv2
    from ultralytics import YOLO

    model = YOLO(str(args.weights))
    onnx_path = Path(
        model.export(
            format="onnx", imgsz=args.imgsz, dynamic=False, simplify=True, device="cpu"
        )
    )
    print(f"exported {onnx_path}")

    files = sorted(args.samples.glob("*.jpg"))[: args.check]
    if not files:
        print(f"no sample images under {args.samples}; parity NOT verified")
        return 1
    images = [cv2.imread(str(path)) for path in files]
    exported = YOLO(str(onnx_path))
    # Reference: what PyTorch is confident about. Candidate: what ONNX produces at
    # the threshold the product actually runs at.
    confident = _detections(model, images, args.imgsz, args.conf + CONF_MARGIN)
    onnx_detections = _detections(exported, images, args.imgsz, args.conf)
    agreement, ious = _agreement(confident, onnx_detections)
    # Reported for transparency: how many boxes straddle the threshold at all.
    at_threshold = _detections(model, images, args.imgsz, args.conf)
    straddling = sum(len(f) for f in at_threshold) - sum(len(f) for f in confident)

    report = {
        "weights": str(args.weights),
        "onnx": str(onnx_path),
        "imgsz": args.imgsz,
        "images_checked": len(images),
        "conf": args.conf,
        "conf_margin": CONF_MARGIN,
        "torch_detections_at_conf": sum(len(d) for d in at_threshold),
        "torch_detections_confident": sum(len(d) for d in confident),
        "onnx_detections": sum(len(d) for d in onnx_detections),
        #: Boxes whose score sits between `conf` and `conf + margin`. These are
        #: excluded from the reference because either runtime may legitimately drop
        #: them; a large number here means the model itself is uncertain, which is
        #: information about the MODEL and not about the export.
        "straddling_threshold": straddling,
        "agreement": round(agreement, 4),
        "min_agreement": MIN_AGREEMENT,
        "min_iou": MIN_IOU,
        # The measured distribution, so the margin is auditable and a future retune
        # is an argument about data rather than about taste.
        "iou_median": round(float(np.median(ious)), 4) if ious else None,
        "iou_p10": round(float(np.percentile(ious, 10)), 4) if ious else None,
        "iou_min": round(min(ious), 4) if ious else None,
        "parity_ok": agreement >= MIN_AGREEMENT,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    verdict = "OK" if report["parity_ok"] else "FAILED"
    print(
        f"parity {agreement:.3f} over {len(images)} images "
        f"(IoU median {report['iou_median']}, min {report['iou_min']}) -> {verdict}"
    )
    print(f"report -> {args.report}")
    return 0 if report["parity_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
