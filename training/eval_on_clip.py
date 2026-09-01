"""Compare two sack detectors on the SAME clip, frame for frame.

Usage: eval_on_clip.py <label> <model-path|-> [fps] <video>
       `-` for the model means "the configured `model.active`", i.e. today's baseline.

MEASURED, 2026-08-31, on the owner's shoulder-carry clip at 12 fps (1850 frames):

    sack-detector-cuval-v1 (shipping)      2.19 boxes/frame, 18 tracks, 104 gaps>1 frame,
                                           longest gaps 26,26,26,26,25,25,21,21
    the same weights, max_aspect removed   2.27 boxes/frame, 157 tall boxes, 22 tracks,
                                           110 gaps, longest STILL 26
    sack-detector-hardpose-v1 (YOLO11n,    0.00 boxes/frame - it did not fire on this
    130 epochs on the Drive zip)           footage at all, though it scored mAP50 0.990 on
                                           its own test split. DELETED 2026-09-01 at the
                                           owner's instruction: it was a fresh YOLO11n
                                           rather than a continuation of the shipping
                                           detector, so it inherited none of what that
                                           model knows. Kept here as a measurement, not a
                                           file. The replacement work fine-tunes m6405Ri.pt
                                           - the actual source of sack-detector-cuval-v1.
    sack-detector-north-out-v1 (site)      0.54 boxes/frame, 12 tracks (all >=4 frames),
                                           59 gaps>1 frame, longest 13,13,13,10,9,9,7,7,
                                           131 tall boxes. Half the dropout length of the
                                           shipping model, on a fraction of the boxes.

The middle row is why the tall-box filter is not the whole story: dropping it returns 157
boxes and shortens nothing. The dropouts are recall during the carry, not a filter.


Written before the retrained weights exist, so the baseline is measured with the detector
that ships today and the new one is measured by the identical code path. The metrics are
chosen to be computable WITHOUT hand-labels — this clip has none — and to be the ones the
owner's complaint is about: a sack that is visible while a worker carries it on the shoulder
must keep producing a box, and must keep ONE track id.

  frames_with_no_sack   frames where the detector returned nothing at all. On a clip where a
                        sack is on screen almost throughout, this is straight missed recall.
  boxes_per_frame       mean detections per analysed frame.
  n_tracks              distinct track ids. Higher is WORSE here: one sack that fragments
                        into six ids is six tracks, and a line counter cannot count it.
  longest_gap           per track, the largest run of frames between consecutive sightings;
                        the tail of this distribution is what breaks a crossing.
  tall_boxes            boxes taller than 1.6x their width — the ones config's `max_aspect`
                        currently DROPS. A shouldered sack is upright, so this counts what
                        the filter is throwing away.

Usage: detcmp.py <label> [weights.onnx] [fps]
With no weights path it uses the configured detector (today's baseline).
"""

import json
import logging
import os
import sys
import time

# Set before the app imports: `load_settings` requires both, and this tool touches neither
# service — it needs the settings object only to build the detector the way a worker does.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@127.0.0.1/x")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
logging.disable(logging.WARNING)

import cv2  # noqa: E402

from app.core.settings import load_settings  # noqa: E402
from app.services.upload_worker_main import _detector  # noqa: E402
from app.vision.tracker import (  # noqa: E402
    SackTracker,
    TrackerBundle,
    VehicleTracker,
    params_from_config,
)

label = sys.argv[1]
# A MODEL NAME (a path relative to the repo, resolved exactly as SAC-61's per-camera
# override resolves it), not a bare weights file: the layout, input size, class map and
# `max_aspect` all come from the sidecar `<name>.meta.json`, and running the new weights
# through a different code path from the one production will use would measure something
# the product does not do.
model = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] != "-" else None
FPS = float(sys.argv[3]) if len(sys.argv) > 3 else 12.0
VIDEO = sys.argv[4] if len(sys.argv) > 4 else os.environ.get("EVAL_CLIP", "")
if not VIDEO:
    sys.exit("give a clip: eval_on_clip.py <label> <model|-> [fps] <video>  (or set EVAL_CLIP)")
OUT = os.environ.get("EVAL_OUT", ".")

settings = load_settings()
det = _detector(settings, factory=None, model=model)
tp = params_from_config(settings.tracker, settings.pipeline, settings.fsm)
tb = TrackerBundle(
    model_version_name=det.model_version_name,
    sacks=SackTracker(tp),
    vehicles=VehicleTracker(tp, t_vehicle_absent_s=settings.sessions.t_vehicle_absent_s),
)

cap = cv2.VideoCapture(VIDEO)
src_fps = cap.get(cv2.CAP_PROP_FPS)
step = max(1, round(src_fps / FPS))
seen: dict[int, list[int]] = {}  # tid -> the frames it was seen in
empty = boxes = tall = k = fi = 0
t0 = time.time()
while True:
    if not cap.grab():
        break
    if fi % step == 0:
        ok, frame = cap.retrieve()
        if not ok:
            break
        dets = det.detect(frame)
        raw = [d for d in dets if getattr(d, "label", "sack") == "sack"] or list(dets)
        boxes += len(raw)
        if not raw:
            empty += 1
        for d in raw:
            x1, y1, x2, y2 = d.bbox
            w = max(x2 - x1, 1e-6)
            h = y2 - y1
            if h > 1.6 * w:
                tall += 1
        sacks, _ = tb.update(dets, ts=k / FPS)
        for o in sacks:
            seen.setdefault(o.track_id, []).append(k)
        k += 1
    fi += 1
cap.release()

gaps = []
for v in seen.values():
    gaps.extend(b - a for a, b in zip(v, v[1:], strict=False))
gaps.sort(reverse=True)
out = {
    "label": label,
    "model": model or f"configured ({settings.model.active})",
    "model_version": det.model_version_name,
    "fps": FPS,
    "analysed_frames": k,
    "compute_s": round(time.time() - t0, 1),
    "frames_with_no_sack": empty,
    "frames_with_no_sack_pct": round(100 * empty / max(k, 1), 1),
    "boxes_per_frame": round(boxes / max(k, 1), 2),
    "tall_boxes_over_1p6": tall,
    "n_tracks": len(seen),
    "tracks_ge4_frames": sum(1 for v in seen.values() if len(v) >= 4),
    "gaps_over_1_frame": sum(1 for g in gaps if g > 1),
    "longest_gaps": gaps[:8],
}
print(json.dumps(out, indent=1))
open(f"{OUT}/eval_{label}.json", "w").write(json.dumps(out, indent=1))
