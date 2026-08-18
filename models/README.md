# models/ — the detector a fresh clone starts with

| File | What it is |
|---|---|
| `sack-detector-cuval-v1.onnx` | **The default.** YOLOv5m, 1 class (`sack`), 640×640. Imported from the reference implementation's `m6405Ri.pt` — a detector trained on a general sack dataset, so it transfers to cameras this project has never seen. |
| `sack-detector-cuval-v1.meta.json` | How to *decode* it: layout, input size, class map, people-filter. |
| `sack-detector-cuval-v1.eval.json` | What is and is not known about its accuracy. Read this before quoting a number. |
| `sack-detector-north-out-v1.onnx` | The site-tuned detector. YOLO11n, 2 classes (`sack`, `vehicle`), 512×512. Sharper on the North-out camera it was fine-tuned on, effectively blind elsewhere. |
| `sack-detector-north-out-v1.eval.json` | Its measured accuracy, and the verdict computed from it. |
| `sack-detector-north-out-v1.export.json` | Proof the ONNX behaves like the weights it came from — including as `YoloOnnxDetector` serves it. |
| `coco-context-yolov8m.onnx` | **The context model, and not a counting model.** COCO-pretrained YOLOv8m, 640x640, run BESIDE the sack detector so the video also shows people, vehicles and animals, each with its own counter (SAC-40/41). Nothing it outputs can increment the sack count. |
| `coco-context-yolov8n.onnx` | The same job, 8x smaller and 3x faster, and — measured on this camera — it counts **nothing**: no people, no vehicles, at any frame rate. Kept only because the numbers below are the reason not to use it. |

## The context model counts nothing, and that is enforced, not intended

`coco-context-yolov8n.onnx` exists because the operator asked to see people, animals
and vehicles as well as sacks. It is stock COCO weights — never fine-tuned on this site
— and it is wired in as a second detector whose output is drawn and then dropped.

The guarantee is structural rather than careful: the classes it emits are `human`,
`animal` and `road_vehicle`, and both trackers filter on `sack` / `vehicle`, so a
context detection has no path to the counting FSM. `CompositeDetector` also refuses a
`sack` or `vehicle` coming *from* this model, so a mis-written class map cannot inject
countable cargo either.

**`road_vehicle`, never `vehicle`.** COCO's truck maps to `road_vehicle` on purpose. A
`vehicle` detection drives the session lifecycle — a vehicle leaving ends the load — so
feeding intermittent 0.25-confidence truck detections into that name would close an
operator's open session under them. The screen still says "Vehicle"; the internal name
is a safety boundary, not a label.

### Which context model, decided by measurement

81 frames sampled across the site's own 352x288 clip ("Unload point North out"):

| | people found | lorry found | false animals | ms/frame\* |
|---|---|---|---|---|
| yolov8n | 4 (top 0.72) | **0 — none at all** | 32 (top 0.59) | 137 |
| yolov8s | 40 (top 0.84) | 12 (top 0.30) | 47 (top 0.69) | 274 |
| **yolov8m** | **55 (top 0.82)** | **59 (top 0.55)** | 24 (top 0.53) | 408 |

\* on the build host. **Measured on the deployment VM** after resizing it to 16 vCPU
(Standard_D16as_v5), inside the running api container on a 1280x720 frame:

| | ms/frame | fps ceiling |
|---|---|---|
| sack model alone | 275 | 3.6 |
| sack + yolov8m context | 470 | 2.1 |

An earlier estimate of ~1.2 s/frame for yolov8m on the VM was extrapolated from a 4-vCPU
host and was badly wrong — ONNX Runtime scales well across cores here. These measured
figures replace it.

**yolov8n cannot see a lorry at all on this camera.** Shipping it while the operator has a
Vehicles checkbox would be shipping a counter that never moves. yolov8m also finds 6.5x
more people, and — usefully — fewer false animals. Upscaling the frame 2x before inference
was measured too and helped nothing at any size.

### What yolov8m actually finds, and what it gets wrong

| Class | Found | Verdict |
|---|---|---|
| `human` | 55, of which 26 at ≥0.40, top 0.82, **every box small** (0.6–10% of frame) | Real people. yolov8n's frame-filling "people" — cargo texture at 0.17–0.31 — are gone. |
| `road_vehicle` | 59 at 0.31–0.55, **every box covering 92%+ of the frame** | Correct: this camera looks *into* the truck bed, so the lorry fills it. Useful as "a vehicle is present", not as a headcount of passing traffic. |
| `animal` | 24, top 0.53 | **All false.** The 0.49 one is a person in dark clothing standing on the sack stack. |

Hence the per-class floors in `CONTEXT_MIN_CONFIDENCE` — human 0.40, animal 0.65,
road_vehicle 0.40 — rather than one number. A single gate strict enough to exclude the
animal noise would have to exceed 0.53, which discards most of the real people and the
entire vehicle.

The vehicle floor is deliberately equal to the tracker's `activation_confidence`. A
presence floor *below* it admits boxes the tracker then refuses to track, so they are drawn
on the video and never counted — which looks exactly like the counter being broken, and is
the hardest version of this to diagnose because both halves behave as written.

**Recall is partial and is not being dressed up.** Roughly half the people in this clip
score below 0.40 and are not counted. The honest summary is "the system counts the people
it is sure about", not "the system sees everyone".

### The cost, stated plainly

With People / Vehicles / Animals ticked, the 16-vCPU VM runs at about 2.1 fps against 3.6
fps for sacks alone — the context model adds 195 ms to a 275 ms frame. The SAC-45 low-rate
banner still fires (its floor is 4 fps) and stays up either way. Unticking the context
categories skips this model entirely and gives the rate back; unticking Sacks skips the mill
model instead. That is why the checkboxes are per camera.

Presence counting also needs the rate to be fast enough that one individual is seen on
`MIN_HITS` (3) *consecutive analysed frames* inside the tracker's 2.5 s buffer. Measured
over the first 60 seconds of the clip, with the shipped model and floors:

| analysed at | yolov8m: people / vehicles | yolov8n: people / vehicles |
|---|---|---|
| 2.0 fps | **4 / 2** | 0 / 0 |
| 1.0 fps | **3 / 1** | 0 / 0 |
| 0.5 fps | **1 / 0** | 0 / 0 |

**yolov8n counts nothing at any rate**, and that is the measurement that settles the model
choice. It is not "less accurate but faster": across the same 60 seconds it produced not one
presence count. Its 4 per-frame detections were scattered, and a count needs three
CONSECUTIVE analysed frames above the floor — which it never achieves. So there is no
accuracy-for-speed trade to make here; switching to it turns people and vehicle counting
off while still spending 137 ms a frame doing it. **If you want the frame rate back, untick
the categories — do not switch to the smaller model.**

**The rate is most of the answer even for yolov8m.** Below about 0.4 fps every track expires
between frames and nothing is counted at all. The low-rate banner is the only thing that
says so, and it is up long before that point.

Zero animals at every rate and every model, which is the floor doing its job.

## Which one runs, and why that is written down

`config/config.yaml` names `sack-detector-cuval-v1.onnx` **explicitly** rather than
using `auto`. `auto` picks the lexicographically newest file here, which would quietly
select `north-out` — a model fine-tuned on 1 553 frames from a single camera. It is
better than cuval *on that camera* and much worse everywhere else, so having it win by
alphabetical accident is exactly the kind of invisible decision this project avoids.

Switch by editing `model.active`, or by activating a row in `model_versions`, which
outranks the config either way.

## The `.meta.json` sidecar is not optional decoration

These two models have **different output layouts**. A YOLOv5 export carries an
objectness column between the box and the class scores; a YOLO11 export does not. For
a single-class v5 and a two-class v11 both tensors are `(N, 6)` — **no shape tells them
apart.** Decode one as the other and nothing raises: the objectness column is read as a
class score and the detector returns confident, plausible, wrong boxes.

So the layout travels with the file, and `app/vision/model_meta.py` reads it. A model
with no sidecar is assumed to be what the synthetic pipeline has always produced
(YOLO11, 512 px, `sack`/`vehicle`), because that is what every such model actually is.

## Why a binary is in git at all

Model files are gitignored everywhere else in this repository, deliberately. This
one directory is excepted, and the reason is the same rule the rest of the project
is built on: **a system that produces nothing must not be mistakable for one that
is working.**

Without a model, `docker compose up` starts every service, every health dot goes
green, and the count stays at zero — because the detector has no weights to load.
"Counts nothing" and "not set up yet" look identical. Shipping the model means a
clone counts on the first run, and the operator's first question is about accuracy
rather than about whether they installed it wrong.

It is ~10 MB. The repository already carries 4 400 synthetic training images.

## What this model is, precisely

<span></span>

| | |
|---|---|
| Trained on | 990 frames from one real camera ("Unload point North", 352×288) + 3 200 synthetic scenes |
| Labels | **Assisted** — a brightness heuristic proposed boxes, a reviewer accepted or rejected whole carrying events |
| Measured | precision 0.685, recall 0.676, mAP50 0.666 on held-out real frames |
| Verdict | **BRING_UP** |
| On the source clip | 9 sacks counted, each verified against the footage |

**BRING_UP means the dashboard keeps its "counts not production-valid" banner, and
it should.** The labels came from a heuristic, so measuring the model against more
output of that heuristic measures agreement, not correctness. `training/evaluate.py`
enforces this: it requires real footage *and* `label_provenance: human-verified`
before it will issue PASS, and no amount of good numbers moves it.

It was also fitted to **one camera at one mill**. On a different camera, a different
mounting angle or a different sack, expect it to do worse — possibly much worse.
Treat it as a starting point that proves the chain works, not as a finished
detector.

## Replacing it

Two paths, both in `ops/install.md`:

- **Retrain for your own camera** (§3a-bis) — 2–10 minutes of footage, about fifteen
  minutes of review, a couple of hours of training. This is the one that matters.
- **Rebuild this exact model** from the committed synthetic set plus
  `training/sites/north-out/decisions.json`, which records every accept/reject that
  produced it. Nothing here is a black box.

Once you have a new one:

```bash
python3 training/evaluate.py --weights <new>.pt --data <your>.yaml --split test \
    --report <new>.eval.json
python3 training/export.py --weights <new>.pt --report <new>.export.json
python3 training/register.py --name <a-name> --engine models/<new>.onnx \
    --report <new>.eval.json --activate
```

`register.py` copies the verdict out of the evaluation report and **refuses one on
the command line**, so a model cannot be registered as validated without having
earned it.
