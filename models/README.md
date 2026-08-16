# models/ — the detector a fresh clone starts with

| File | What it is |
|---|---|
| `sack-detector-cuval-v1.onnx` | **The default.** YOLOv5m, 1 class (`sack`), 640×640. Imported from the reference implementation's `m6405Ri.pt` — a detector trained on a general sack dataset, so it transfers to cameras this project has never seen. |
| `sack-detector-cuval-v1.meta.json` | How to *decode* it: layout, input size, class map, people-filter. |
| `sack-detector-cuval-v1.eval.json` | What is and is not known about its accuracy. Read this before quoting a number. |
| `sack-detector-north-out-v1.onnx` | The site-tuned detector. YOLO11n, 2 classes (`sack`, `vehicle`), 512×512. Sharper on the North-out camera it was fine-tuned on, effectively blind elsewhere. |
| `sack-detector-north-out-v1.eval.json` | Its measured accuracy, and the verdict computed from it. |
| `sack-detector-north-out-v1.export.json` | Proof the ONNX behaves like the weights it came from — including as `YoloOnnxDetector` serves it. |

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
