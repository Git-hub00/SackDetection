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


#: The class order the training data is written in (training/synth/scene.py). Named
#: here so the parity check reads the export through the SAME mapping production uses
#: — a swapped map turns every sack into a vehicle and counts nothing, with the boxes
#: in exactly the right places.
CLASS_MAP = {0: "sack", 1: "vehicle"}
CLASS_INDEX = {name: index for index, name in CLASS_MAP.items()}


def _production_detections(
    onnx_path: Path, images: list[np.ndarray], imgsz: int, conf: float
) -> tuple[list[list[tuple]], str | None]:
    """Detections as the SHIPPED code produces them, or a reason it could not.

    This runs `app.vision.detect.YoloOnnxDetector` — the class the camera worker
    actually instantiates — so the letterbox arithmetic, the output transpose, the NMS
    and the class map under test are the ones that will run at the mill. Comparing two
    ultralytics runtimes, as this script used to, cannot see a fault in any of them.

    A failure to load is returned rather than raised, and it is scored as zero
    agreement: an export the product cannot even open must fail parity, not skip it.
    """
    import sys

    backend = Path(__file__).resolve().parents[1] / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    try:
        from app.vision.detect import YoloOnnxDetector
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return [], f"the product's detector could not be imported: {exc}"

    try:
        detector = YoloOnnxDetector(
            str(onnx_path),
            model_version_name=onnx_path.stem,
            input_size=imgsz,
            min_confidence=conf,
            class_map=dict(CLASS_MAP),  # type: ignore[arg-type]
        )
    except Exception as exc:  # noqa: BLE001
        return [], f"the product's detector could not load the export: {exc}"

    out: list[list[tuple]] = []
    for image in images:
        try:
            detections = detector.detect(image)
        except Exception as exc:  # noqa: BLE001
            return [], f"the product's detector raised on a sample image: {exc}"
        out.append(
            sorted(
                (CLASS_INDEX.get(d.class_name, -1), *(float(v) for v in d.bbox))
                for d in detections
            )
        )
    return out, None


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
) -> tuple[float, list[float], dict[str, float | int]]:
    """How closely the candidate reproduces the reference, in BOTH directions.

    Greedy best-IoU matching, each candidate box used once.

    The score is ``min(recall, precision)`` and that is the entire point. An earlier
    version measured recall alone — the fraction of reference boxes the candidate
    reproduced — which is a check that cannot fail in the direction that matters most.
    An export whose NMS is lost emits the same box three or eight times: every
    reference box still finds a partner, so recall is 1.000, so the report said
    ``parity_ok: true`` for a model that would have tripled every sack count. Fifty
    invented detections scored 1.000 too.

    ``total == 0`` now scores 0.0 rather than 1.0. An empty reference means the check
    did not run — no images, a threshold nothing cleared, a model emitting nothing —
    and reporting a perfect score for "we measured nothing" is the worst answer
    available.

    **Both sides must be filtered the same way.** The two legs are measured against
    different candidate sets on purpose (see `main`): comparing a *confident*
    reference against an *at-threshold* candidate makes every legitimate borderline
    box an "invention", and precision is then capped by how many detections happen
    to sit in the margin. On a small sample that dominates — measured here, 5 of 9
    detections straddled, capping the score at 0.500 for an export whose matched
    boxes agreed to an IoU of 0.994. A gate that cannot pass is one somebody
    eventually turns down, and that is how a real export defect ships.
    """
    matched = 0
    reference_total = sum(len(frame) for frame in reference)
    candidate_total = sum(len(frame) for frame in candidate)
    ious: list[float] = []
    for want, got in zip(reference, candidate, strict=True):
        remaining = list(got)
        for box in want:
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

    recall = matched / reference_total if reference_total else 0.0
    #: Unmatched candidate boxes are inventions: duplicates a broken NMS left behind,
    #: or false positives a numeric regression introduced.
    precision = matched / candidate_total if candidate_total else 0.0
    breakdown: dict[str, float | int] = {
        "reference_boxes": reference_total,
        "candidate_boxes": candidate_total,
        "matched": matched,
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "unmatched_candidates": candidate_total - matched,
    }
    if reference_total == 0:
        breakdown["reason"] = (
            "the reference produced no detections, so nothing was compared"
        )
    return min(recall, precision), ious, breakdown


def two_leg_parity(
    confident_reference: list[list[tuple]],
    candidate_at_threshold: list[list[tuple]],
    confident_candidate: list[list[tuple]],
    reference_at_threshold: list[list[tuple]],
) -> tuple[float, list[float], dict[str, object]]:
    """Compare two runtimes without letting borderline boxes decide the verdict.

    Two legs, each a pure directional-recall question against the side that is
    *confident*, because a box within float noise of the threshold is a coin flip in
    either runtime and says nothing about export fidelity:

      survival  — every box the reference is sure of must appear in what the
                  candidate serves at the real operating threshold.
      invention — every box the candidate is sure of must be a real one, present in
                  what the reference sees at the real operating threshold.

    The score is the worse of the two. Both are needed:

    * survival alone passes an export whose NMS is lost and which emits every box
      eight times — each reference box still finds a partner.
    * survival measured against an UNFILTERED candidate (the previous shape) counts
      every legitimate borderline detection as an invention, so the score is capped
      by whatever fraction happens to straddle. Measured on a real export: 5 of 9
      detections straddled, capping the score at 0.500 while the matched boxes
      agreed to an IoU of 0.994. A gate that cannot pass is one somebody eventually
      turns down, and that is how a real export defect ships.
    """
    _, survival_ious, survival = _agreement(confident_reference, candidate_at_threshold)
    _, invention_ious, invention = _agreement(
        confident_candidate, reference_at_threshold
    )
    score = min(float(survival.get("recall", 0.0)), float(invention.get("recall", 0.0)))
    return (
        score,
        survival_ious + invention_ious,
        {
            "survival": survival,
            "invention": invention,
            "recall": survival.get("recall", 0.0),
            "precision": invention.get("recall", 0.0),
        },
    )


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
    #
    # Two legs, each with the CONFIDENT set as its reference, because a box within
    # float noise of the threshold is a coin flip in either runtime and says nothing
    # about export fidelity:
    #
    #   survival — torch@conf+margin vs onnx@conf ....... did every box torch is
    #              sure of come through the export at all?
    #   invention — onnx@conf+margin vs torch@conf ...... is every box onnx is sure
    #              of a real one, or did a lost NMS duplicate it?
    #
    # The score is the worse of the two. Measuring only the first leg passes an
    # export that emits every box eight times; measuring the first leg against an
    # unfiltered candidate (the previous shape) makes every borderline box an
    # invention and caps the score at whatever fraction of detections happen to
    # straddle.
    confident = _detections(model, images, args.imgsz, args.conf + CONF_MARGIN)
    onnx_detections = _detections(exported, images, args.imgsz, args.conf)
    onnx_confident = _detections(exported, images, args.imgsz, args.conf + CONF_MARGIN)
    at_threshold = _detections(model, images, args.imgsz, args.conf)

    agreement, ious, breakdown = two_leg_parity(
        confident, onnx_detections, onnx_confident, at_threshold
    )
    # Reported for transparency: how many boxes straddle the threshold at all.
    straddling = sum(len(f) for f in at_threshold) - sum(len(f) for f in confident)

    # The leg that actually protects production. Everything above compares
    # ultralytics-torch against ultralytics-onnx — two runtimes neither of which ships.
    # The product loads the .onnx through `YoloOnnxDetector` and decodes it with
    # `postprocess_yolo`: its own letterbox arithmetic, its own transpose handling, its
    # own NMS, its own class map. A transposed output, an off-by-one in the padding, or
    # a class map that disagrees with the export would sail through the comparison
    # above and be wrong in the only runtime that counts sacks.
    served, served_error = _production_detections(
        onnx_path, images, args.imgsz, args.conf
    )
    served_confident, served_confident_error = _production_detections(
        onnx_path, images, args.imgsz, args.conf + CONF_MARGIN
    )
    served_error = served_error or served_confident_error
    if served_error is None:
        # Same two legs, same reason. This is the comparison that protects the
        # runtime the product actually loads, so it must not be the one graded on a
        # scale it cannot reach.
        served_agreement, served_ious, served_breakdown = two_leg_parity(
            confident, served, served_confident, at_threshold
        )
    else:
        served_agreement, served_ious, served_breakdown = (
            0.0,
            [],
            {"reason": served_error},
        )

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
        "agreement_breakdown": breakdown,
        "min_agreement": MIN_AGREEMENT,
        "min_iou": MIN_IOU,
        # The measured distribution, so the margin is auditable and a future retune
        # is an argument about data rather than about taste.
        "iou_median": round(float(np.median(ious)), 4) if ious else None,
        "iou_p10": round(float(np.percentile(ious, 10)), 4) if ious else None,
        "iou_min": round(min(ious), 4) if ious else None,
        #: The leg that covers the runtime that ships. Reported separately from
        #: `agreement` so a regression in the product's own decoder is not averaged
        #: away against a healthy ultralytics-to-ultralytics comparison.
        "served_agreement": round(served_agreement, 4),
        "served_breakdown": served_breakdown,
        "served_iou_median": round(float(np.median(served_ious)), 4)
        if served_ious
        else None,
        "served_error": served_error,
        # BOTH legs must clear the floor. Either one failing means the number the
        # dashboard shows would differ from the number this model was measured at.
        "parity_ok": agreement >= MIN_AGREEMENT and served_agreement >= MIN_AGREEMENT,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    verdict = "OK" if report["parity_ok"] else "FAILED"
    print(
        f"parity {agreement:.3f} (ultralytics) / {served_agreement:.3f} (as served) "
        f"over {len(images)} images "
        f"(IoU median {report['iou_median']}, min {report['iou_min']}) -> {verdict}"
    )
    if served_error:
        print(f"  the product's own decoder could not be exercised: {served_error}")
    print(f"report -> {args.report}")
    return 0 if report["parity_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
