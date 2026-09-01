"""Raw-ONNX confidence probe: two detectors, the SAME frames, no pipeline, no threshold, no
`max_aspect`. Answers ONE question about a candidate model: has it learned to suppress the
thing it was trained to find, or does it still see it and merely score it below the threshold
the sidecar asks for?

**Why this exists.** SAC-128 fine-tuned the shipping detector on 23k supplied images. The
trainer reported mAP50 0.989 and the clip measurement showed 64% *fewer* dropouts, which
together read as a clear success. The model was in fact blind: it detected nothing in 79.9%
of frames, so it had almost no tracks left to drop out of. A per-clip metric could not tell
those apart. This can.

If the candidate's raw scores are simply shifted down, lowering `min_confidence` recovers the
model. If it emits no candidate at ANY threshold, it has learned background and no sidecar
value saves it — stop and look at the labels.

Usage:  python3 training/probe_confidence.py <video.mp4> [n_frames] [modelA] [modelB]
        (defaults compare sack-detector-cuval-v1 against sack-detector-cuval-v2)

Measured 1 September 2026 on the owner's clip 1, cuval-v1 vs the SAC-128 fine-tune:

    v1  best score/frame  mean 0.776  median 0.760  min 0.449  |  0/40 frames empty at conf>0.05
    ft  best score/frame  mean 0.198  median 0.039  min 0.009  | 23/40 frames empty at conf>0.05
"""
import sys
import numpy as np
import cv2
import onnxruntime as ort

VIDEO = sys.argv[1]
NFRAMES = int(sys.argv[2]) if len(sys.argv) > 2 else 40
MODELS = ({"A": sys.argv[3], "B": sys.argv[4]} if len(sys.argv) > 4 else
          {"v1": "models/sack-detector-cuval-v1.onnx", "v2": "models/sack-detector-cuval-v2.onnx"})
THRESHOLDS = [0.05, 0.10, 0.15, 0.25, 0.35, 0.50]

cap = cv2.VideoCapture(VIDEO)
n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
idxs = np.linspace(0, max(0, n - 1), NFRAMES).astype(int)
frames = []
for i in idxs:
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
    ok, f = cap.read()
    if ok:
        frames.append(f)
cap.release()
print(f"probing {len(frames)} frames sampled across {n}")

def letterbox(img, size):
    """Pad to a square of the MODEL's own input size, preserving aspect ratio.

    The size is read off the ONNX input shape, not hardcoded: the models in this repository
    are not all 640 (`sack-detector-north-out-v1` is 512), and a hardcoded size fails loudly
    on some models and — worse — would silently compare the wrong thing on any model whose
    input happens to be dynamic.
    """
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nh, nw = int(round(h * r)), int(round(w * r))
    out = np.full((size, size, 3), 114, np.uint8)
    out[(size - nh) // 2:(size - nh) // 2 + nh, (size - nw) // 2:(size - nw) // 2 + nw] = \
        cv2.resize(img, (nw, nh))
    return out


def scores_from(out):
    """Per-candidate confidence, whichever of the two export layouts this model uses.

    Getting this wrong does not crash, it returns plausible nonsense — which is the failure
    mode this whole script exists to catch, so it is worth the branch.

    * **YOLOv5** exports `(1, N, 5+nc)`: objectness at index 4, class scores after it, and
      the confidence is their product.
    * **YOLO11 / YOLOv8** export `(1, 4+nc, N)` — transposed, and with **no objectness
      channel at all**. Reading index 4 of a v8 export as objectness reads the *first class
      score* instead, and multiplying it by itself yields a number that is neither wrong
      enough to notice nor right.

    They are told apart by shape: the class axis of a v8 export is far smaller than its
    candidate axis, so whichever axis is longer is the candidate axis.
    """
    pred = out[0]
    if pred.shape[0] < pred.shape[1]:      # (4+nc, N) -> transposed v8/yolo11 layout
        pred = pred.T
        cls = pred[:, 4:]
        return cls.max(axis=1) if cls.shape[1] else np.zeros(len(pred))
    obj = pred[:, 4]                        # (N, 5+nc) -> v5 layout
    if pred.shape[1] <= 5:
        return obj
    return obj * pred[:, 5:].max(axis=1)


for name, path in MODELS.items():
    sess = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0]
    iname = inp.name
    dims = [d if isinstance(d, int) else 0 for d in inp.shape]
    size = next((d for d in dims[2:] if d), 640)   # dynamic axes report a string; fall back
    per_thresh = {t: [] for t in THRESHOLDS}
    all_top = []
    for f in frames:
        x = letterbox(f, size).astype(np.float32)[:, :, ::-1] / 255.0
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        score = scores_from(sess.run(None, {iname: x})[0])
        all_top.append(float(score.max()) if len(score) else 0.0)
        for t in THRESHOLDS:
            per_thresh[t].append(int((score > t).sum()))
    print(f"\n--- {name} ({path}), input {size}x{size} ---")
    print(f"  best score per frame: mean {np.mean(all_top):.3f}  median {np.median(all_top):.3f}  "
          f"min {np.min(all_top):.3f}  max {np.max(all_top):.3f}")
    print(f"  frames whose BEST score < 0.35: {sum(1 for s in all_top if s < 0.35)}/{len(all_top)}")
    for t in THRESHOLDS:
        c = per_thresh[t]
        print(f"  conf>{t:<5} candidates/frame mean {np.mean(c):8.1f}   "
              f"frames with none: {sum(1 for v in c if v == 0):>3}/{len(c)}")
