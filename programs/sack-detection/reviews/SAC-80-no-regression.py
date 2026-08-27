"""Prove detection and counting are unchanged by this branch.

Run in two trees over IDENTICAL inputs, then diff the two JSON outputs. Nothing here
imports anything the branch added, so the same file runs against `origin/main` and against
the working tree.

Two halves, because "unchanged" is two claims:

  A. DETECTION — the real ONNX inference path over fixed images, through the SHIPPED sack
     detector and through `model_meta.build_detector`, which is the one place either worker
     constructs a detector from a resolved path. Every box, score and class name, to full
     precision.

     An earlier version of this script loaded `coco-context-yolov8n.onnx` and this docstring
     claimed `models/sack-detector-cuval-v1.onnx` was absent from the container. **That was
     wrong** — the file is tracked and present at 83,484,305 bytes; a truncated `ls` was read
     as evidence of absence. Independent review caught it. Half A now runs the model that
     actually counts, with the confidence floor, input size, class map, objectness layout and
     `max_aspect` its own `.meta.json` specifies, because `build_detector` reads them.

  B. COUNTING — the real pipeline over real MP4 files, with the scenario suite's scripted
     detector so the counting outcome follows from known geometry. Every event, in order,
     with its kind, track, truck key and media time, plus the frame counters the zero-state
     diagnosis reads. This is the half that answers "does it still count the same".
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = Path(sys.argv[1]) / "backend"
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

VIDEO_DIR = Path("/tmp/noregress-videos")
#: Fixed inputs, from the working tree in both runs so the bytes are identical.
IMAGES = sorted(
    Path("/home/user/SackDetection").glob("training/dataset/synth/images/test/test_0000*.jpg")
)[:12]
MODEL = Path("/home/user/SackDetection/models/sack-detector-cuval-v1.onnx")


def detection_half() -> list[dict]:
    import cv2

    from app.vision.model_meta import build_detector

    # Through the factory both workers use, not a hand-built detector: the meta file decides
    # the input size, the class map, the objectness layout, `max_aspect` and the confidence
    # floor, so a change to any of those is inside what this comparison covers.
    detector = build_detector(MODEL)
    assert detector.model_version_name == "sack-detector-cuval-v1", detector.model_version_name
    out = []
    for path in IMAGES:
        image = cv2.imread(str(path))
        found = detector.detect(image)
        out.append(
            {
                "image": path.name,
                "boxes": [
                    {
                        "bbox": [round(float(v), 6) for v in d.bbox],
                        "confidence": round(float(d.confidence), 6),
                        "class_name": d.class_name,
                    }
                    for d in found
                ],
            }
        )
    return out


def counting() -> list[dict]:
    from app.vision.counting_fsm import CountingFsm, FsmParams
    from app.vision.pipeline import Calibration, CameraPipeline, ShadowSink
    from app.vision.stream import FileSource, Sampler
    from app.vision.tracker import TrackerBundle
    from tests.fixtures import scenarios as S

    named = [
        "CLEAN_LOAD", "EDGE_TOUCH", "DROP_OUTSIDE_THEN_LOAD", "LOAD_THEN_REMOVE",
        "REARRANGEMENT", "THREE_SIMULTANEOUS", "PREEXISTING_SACKS", "NO_VEHICLE",
        "LOW_CONFIDENCE", "TRACK_LOST_MID_ENTRY",
    ]
    out = []
    for name in named:
        scenario = getattr(S, name, None)
        if scenario is None:
            continue
        video = VIDEO_DIR / f"{name}.mp4"
        for calibration_name, calibration in (
            ("vehicle-derived", Calibration.from_normalised([], (0.35, 0.95), width=S.FRAME_W, height=S.FRAME_H)),
            (
                "fixed-bed",
                Calibration.from_normalised(
                    [(0.02, 0.02), (0.98, 0.02), (0.98, 0.98), (0.02, 0.98)],
                    (0.35, 0.95),
                    width=S.FRAME_W,
                    height=S.FRAME_H,
                    fixed_bed_zone=[(0.15, 0.30), (0.80, 0.30), (0.80, 0.85), (0.15, 0.85)],
                ),
            ),
        ):
            sampler = Sampler(pipeline_fps=S.FPS, may_shed=False)
            pipeline = CameraPipeline(
                camera_id=None,
                session_id=1,
                vehicle_label="Vehicle 1",
                source=FileSource(str(video), sampler=sampler),
                detector=scenario.detector(),
                tracker=TrackerBundle(),
                fsm=CountingFsm(FsmParams()),
                calibration=calibration,
                # Nothing is persisted: `result.events` is what is compared, and a database
                # in the loop would put a second variable between the two runs.
                sink=ShadowSink(),
                source_tag="UPLOAD",
                retain=None,
                measure_health=False,
                sampler=sampler,
            )
            # `preexisting` is registered by the camera worker, not by the pipeline, and
            # wiring it here would be a third copy of that. The scenarios that use it still
            # run; they simply run without the ghost adoption, identically in both trees.
            result = pipeline.run()
            out.append(
                {
                    "scenario": name,
                    "calibration": calibration_name,
                    "frames_processed": result.frames_processed,
                    "frames_with_region": result.frames_with_region,
                    "frames_with_sacks": result.frames_with_sacks,
                    "frames_with_sacks_outside_zone": result.frames_with_sacks_outside_zone,
                    "frames_with_vehicle_outside_zone": result.frames_with_vehicle_outside_zone,
                    "events": [
                        {
                            "kind": e.kind,
                            "track_id": e.track_id,
                            "vehicle_key": e.vehicle_key,
                            "confidence": round(float(e.confidence), 6),
                            "ts": round(float(e.ts), 4),
                        }
                        for e in result.events
                    ],
                    "alerts": sorted(f"{a.code}:{a.track_id}" for a in result.alerts),
                    "notes": sorted(f"{n.kind}:{n.track_id}" for n in result.notes),
                }
            )
    return out


def write_videos() -> None:
    from tests.fixtures import scenarios as S

    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    for name in dir(S):
        scenario = getattr(S, name)
        if isinstance(scenario, S.Scenario):
            path = VIDEO_DIR / f"{name}.mp4"
            if not path.exists():
                scenario.write_video(path)


if __name__ == "__main__":
    write_videos()
    payload = {"detection": detection_half(), "counting": counting()}
    # An empty payload compares "identical" to another empty payload, so the comparison is
    # worthless without this. Review named it as the method's one weakness; it is now a
    # precondition of the run rather than a caveat on the result.
    assert len(payload["detection"]) == 12, f"detection half ran {len(payload['detection'])} images"
    assert sum(len(x["boxes"]) for x in payload["detection"]) > 0, "no detections at all"
    assert len(payload["counting"]) == 20, f"counting half ran {len(payload['counting'])} runs"
    assert sum(len(r["events"]) for r in payload["counting"]) > 0, "no events at all"
    Path(sys.argv[2]).write_text(json.dumps(payload, indent=1, sort_keys=True))
    print(
        "wrote", sys.argv[2],
        "|", len(payload["detection"]), "images,",
        sum(len(x["boxes"]) for x in payload["detection"]), "boxes",
        "|", len(payload["counting"]), "runs,",
        sum(len(r["events"]) for r in payload["counting"]), "events",
    )
