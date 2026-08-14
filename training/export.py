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

#: Centre-distance below which two boxes are "the same detection", in pixels of
#: the export resolution. Generous on purpose: the check is for a broken export,
#: not for sub-pixel drift.
MATCH_TOLERANCE_PX = 6.0
#: Fraction of PyTorch detections the ONNX graph must reproduce.
MIN_AGREEMENT = 0.95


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
            boxes.append((int(box.cls.item()), (x1 + x2) / 2, (y1 + y2) / 2))
        out.append(sorted(boxes))
    return out


def _agreement(reference: list[list[tuple]], candidate: list[list[tuple]]) -> float:
    total = matched = 0
    for want, got in zip(reference, candidate, strict=True):
        remaining = list(got)
        for cls, cx, cy in want:
            total += 1
            for index, (other_cls, ox, oy) in enumerate(remaining):
                if (
                    other_cls == cls
                    and abs(ox - cx) <= MATCH_TOLERANCE_PX
                    and abs(oy - cy) <= MATCH_TOLERANCE_PX
                ):
                    matched += 1
                    del remaining[index]
                    break
    return 1.0 if total == 0 else matched / total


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
    torch_detections = _detections(model, images, args.imgsz, args.conf)
    onnx_detections = _detections(YOLO(str(onnx_path)), images, args.imgsz, args.conf)
    agreement = _agreement(torch_detections, onnx_detections)

    report = {
        "weights": str(args.weights),
        "onnx": str(onnx_path),
        "imgsz": args.imgsz,
        "images_checked": len(images),
        "torch_detections": sum(len(d) for d in torch_detections),
        "onnx_detections": sum(len(d) for d in onnx_detections),
        "agreement": round(agreement, 4),
        "min_agreement": MIN_AGREEMENT,
        "parity_ok": agreement >= MIN_AGREEMENT,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    verdict = "OK" if report["parity_ok"] else "FAILED"
    print(f"parity {agreement:.3f} over {len(images)} images -> {verdict}")
    print(f"report -> {args.report}")
    return 0 if report["parity_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
