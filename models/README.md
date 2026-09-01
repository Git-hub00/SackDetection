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

### Or per camera (SAC-61) — which is usually what you want

`model.active` chooses one detector for the whole installation. `cameras.detect_model`
chooses one for a **single camera**, and `GET /api/detectors` lists what is installable
along with what each has been measured at. Set it on the camera's card in Settings; NULL
means "follow the global default", which is different from writing the default's path in —
a NULL follows `model.active` when somebody changes it, a copied path does not.

This exists because the two detectors here are not better and worse; they are general and
specific. Measured by `tools/compare_detectors.py` on this site's own 148-second clip, 50
frames sampled one every three seconds at confidence ≥ 0.35:

| | boxes | on the sack wall | repeating in place | median box | ms/frame |
|---|---|---|---|---|---|
| **cuval-v1** — the shipped default | 112 | **92 (82.1%)** | **83 (75.5%)** | 0.78% of frame | ~296 |
| **north-out-v1** — tuned on this camera | 20 | **0 (0.0%)** | **0 (0.0%)** | 3.13% of frame | ~54 |

The camera looks at a bed with a wall of stored sacks behind it. A box on that wall is not
wrong about there being a sack — it is wrong about the question, which is what is being
*carried*. "Repeating in place" is a box at the same coordinates three seconds later; a
carried sack moves, so those are furniture. cuval fired on all 50 sampled frames;
north-out on 18 of them, and at t = 60 s it found a carried sack cuval missed entirely.

**None of that is precision or recall and it is not offered as either.** It cannot say
which model counts correctly. It does say the running model spends four fifths of its
output on a wall, and it is reproducible:

```
python3 tools/compare_detectors.py <clip>.mp4 \
    models/sack-detector-cuval-v1.onnx models/sack-detector-north-out-v1.onnx
```

Add `--render out.mp4` to watch them disagree. Worth doing once: cuval's two persistent
boxes on the sack wall are obvious in a single glance and took three separate measurements
to establish from numbers alone.

**So: the general model stays the default, and the camera that has its own model should be
set to it.** A fresh clone has no labelled footage and needs the model that transfers; a
camera whose own model exists is being counted by the wrong one until somebody says so.
Also state the reverse plainly — **setting `north-out-v1` on a camera it was not trained on
will make counting worse, not better.** It was fitted to 1 553 frames of one view.

### Counted against a hand tally, 19 August (SAC-62/SAC-63)

The product owner supplied a 23-minute clip of one truck being loaded — a **different
camera** from the one `north-out-v1` was trained on: a phone held at the tailgate looking
into the bed, 9:16 portrait letterboxed into a 478×268 frame with the picture occupying
only the middle 150 px.

**Eight carried sacks were verified by eye** over a 124-second window (1:48–3:52), each
checked in two frames 1.5 s apart to tell a carried sack from a worker's white head-cloth,
and cross-checked against the stack growing from 3 layers to 5. Four configurations were
then run through the real pipeline over that same window:

| Configuration | counted | correct | spurious | missed | precision | recall |
|---|---|---|---|---|---|---|
| **as-shipped: full frame + `cuval-v1`** | **6** | **5** | 1 | 3 | **0.83** | **0.63** |
| bars cropped off + `cuval-v1` | **40+** | — | — | — | ~0.2 | — |
| bars cropped off + `north-out-v1` | 1 | 1 | 0 | 7 | 1.00 | 0.13 |
| full frame + `north-out-v1` | 3 | 3 | 0 | 5 | 1.00 | 0.38 |

**The configuration that ships today is the best of the four, and two of the three changes
tried made it worse.** Both were things reasoning had said should help:

**Cropping the letterbox bars made the default model five times worse.** The reasoning was
sound — the bars waste 69% of the model input, and cropping gives 1.8× more pixels across
the sacks. It also gives 1.8× more pixels across the **white tarpaulin roof and the stack
of already-loaded sacks**, and this model cannot tell a stored sack from a carried one. So
the extra resolution bought false positives, which became counts. The run was stopped at 8
minutes of CPU and 40 counts — slow *because* of the over-count, with the tracker carrying
40+ objects.

**`north-out-v1` on a camera it was not trained on has perfect precision and almost no
recall.** Not one spurious count in either configuration, and it missed five to seven of
the eight sacks. That is exactly what BR-31 predicts and what the picker says on itself:
*"a model fine-tuned on one camera is sharper there and close to blind on another."*
Confirmed here by measurement rather than by assertion.

**This also complicates the SAC-61 finding, and the complication is worth stating.** On the
*other* camera, `cuval-v1` put 82% of its boxes on the static sack wall while `north-out-v1`
put none there — which is why SAC-61 made the model a per-camera choice. On *this* camera
`cuval-v1` counts closest to right. Both measurements are sound and they are not in
conflict: box placement is a proxy, a **count against a tally is the thing**, and where the
two disagree the count wins. What SAC-61 got right was the mechanism; what it could not
know was which model any given camera should pick.

**The conclusion, stated plainly: no configuration change gets this to the 0.97 floor.**
The default undercounts by 25% on footage of a camera nobody has labelled. The fix is
training on this camera's own frames — `training/site_dataset.py` turns a site's footage
into assisted labels with one yes/no per carrying event, which is how `north-out-v1` was
made. Until that runs, the number this camera produces is 6 where 8 is right.

### A third-party model with 98.75 mAP that counts nothing here (26 August)

The owner supplied the public Roboflow project `sack-detection/sackdetection` v1 — 10,003
images, one class, YOLOv8n, and the trainer reports **mAP50 98.75, precision 94.30, recall
96.15**. Those numbers are real. On this site's footage the model is **blind**.

| | detections over the same 45 frames | median confidence | share at or above the 0.65 commit gate |
|---|---|---|---|
| `sack-detector-cuval-v1` (default) | 288 | 0.693 | 59% |
| `sack-detector-roboflow-v1` | **1** | 0.343 | **0%** |

Three explanations were ruled out before the model was, because each would have been a fault
in this repository rather than in the model:

* **Not the wiring.** The local ONNX agrees with Roboflow's own hosted API on the project's
  own sample image — 0.835 here against 0.867 there. Layout, class map and loader are right.
* **Not the preprocessing.** Roboflow trains with "stretch to 640×640" and this project
  letterboxes. Both were run over the same frames: max class score 0.002 and 0.000.
* **Not the threshold.** Roboflow's hosted API, asked at `confidence=10` on the same frame,
  returned an empty prediction list.

Its training images are ~1728×1080 with the sack large and well lit; this site's are 478×850
phone video of a dim shed with the sack around 70 px across. That is FR-104's input-quality
floor, and **no off-the-shelf model crosses it** — which is the same conclusion the 19 August
hand tally reached from the other direction. The file is kept with its `.eval.json` so the
measurement is on the record; it must not be made active.

### Fine-tuning the shipping model on 23k supplied images made it blind (1 September, SAC-128)

The owner supplied a Roboflow export via Drive and asked for **the shipping model** — not a
generic backbone — to be fine-tuned on it. That was done: base `m6405Ri.pt` (the same weights
`sack-detector-cuval-v1.onnx` was imported from), 25 epochs, 640px. The trainer reports
**mAP50 0.989, precision 0.949, recall 0.964** on its own test split. On this site's footage
the result is **worse than the model it started from**.

| | boxes per frame | frames seeing no sack | gaps > 1 frame | longest gap |
|---|---|---|---|---|
| `sack-detector-cuval-v1` | **2.11** | **0.3%** | 104 | 25 |
| the fine-tune | **0.20** | **79.9%** | 37 | 19 |

**Read that table carefully, because the obvious reading is wrong.** The fine-tune's gap
counts are 64% *lower*, which looks like the exact improvement the work was commissioned to
produce. It is not: there are fewer gaps because there are barely any tracks to have gaps in.
**A dropout count is only meaningful beside a detection count** — that pairing is now the
rule for judging any counting model in this repository.

Two explanations were ruled out before the model was:

* **Not the threshold.** 40 frames through raw ONNX with no pipeline, no `min_confidence` and
  no `max_aspect`: v1's median best-score-per-frame is **0.760** and its *worst* frame still
  scores 0.449; the fine-tune's median is **0.039**, and at conf > **0.05** it returns nothing
  at all in **23 of 40 frames**. Nothing a sidecar can set recovers a model that emits no
  candidate.
* **Not the leaky metric alone.** The 0.989 *is* inflated — the export names frames
  `frame0-HH-MM-SS-FF_jpg.rf.<hash>` with several augmentation copies per source frame and
  splits randomly *by image*, so test frames are near-twins of train frames. But an inflated
  score would predict a mediocre model, not a blind one. Something in the data actively
  taught suppression.

**What did:** the audit written to protect against exactly this dropped an image only when
*the incumbent detector* found a confident box no label matched — so the incumbent's blind
spots were inherited as ground truth. It removed 7,257 of 23,007 images (31.5%), and the
14,404 surviving training images carry **14,403 label boxes — 1.0 per image**, in footage
where a dozen sacks are visible at once. Every unlabelled sack that survived is a hard
negative. Twenty-five epochs of that is a suppression lesson.

The lesson generalises past this dataset: **an audit rule keyed on the incumbent model cannot
find the labels the incumbent also misses.** A useful rule has to flag any plausible unlabelled
region, and the split has to be **by clip, not by frame**.

Unlike `sack-detector-roboflow-v1`, the weights are **not kept**. That file is a third-party
reference worth 12 MB; this one is an 84 MB local regression, and keeping it in git would
mainly serve to invite someone to try it. `sack-detector-cuval-v2.audit.json` (the kernel's
own counts) and `sack-detector-cuval-v2.rejected.json` (the measurements above, the root cause
and what to do instead) carry the record without the binary.

### And the tool that should have replaced it only works on one of the four clips

With the fine-tune rejected, `training/site_dataset.py` was the obvious next instrument — it
is **detector-free** (temporal-median differencing), so unlike the audit above it cannot
inherit the incumbent's blind spots, and it is the tool that produced `north-out-v1`. It was
run on all four of the owner's clips.

**On clip 1 it works.** 47 candidate tracks from 3,699 frames; all five proposal sheets
reviewed by eye; **27 accepted, 20 rejected** — every rejection a box sitting on the fixed
wooden railing or a worker's white head-cloth rather than a carried sack, which is the same
confusion the 19 August hand tally had to resolve. Built: 495 train / 158 val / 123 test
frames, 861 boxes, with 1,236 frames skipped for holding only rejected boxes.

**Clip 1 still should not be trained on**, but the first version of this section gave the
wrong reason and the correction matters. It said clip 1 carries the 8-sack hand tally. **It
does not.** That tally was taken on a 23-minute 478×268 phone clip; clip 1 is 148 s at
352×288 and clips 2–4 are 478×850 at 4.9/5.2/13.3 minutes. The tally clip is a **fifth
video, not one of these four** — so *none of the four demo clips has a counted ground truth
at all*, which is a wider gap than the original text admitted.

The reason to hold clip 1 out is therefore narrower but still real: clip 1 is one of the four
clips the detection-and-dropout comparison is measured on, so training on it and then quoting
its own detection metrics is train-on-test — the same objection that voids the 0.989, applied
to a different number.

**What this costs:** the plan of "judge the next model against the tally instead of against
mAP" cannot be run on these four clips. Judging a candidate here needs either the 23-minute
tally clip or a fresh count on one of the four.

**On clips 2 and 3 the heuristic does not work at all:**

| | frames | candidate tracks | frames per track | median displacement ÷ own size |
|---|---|---|---|---|
| clip 1 | 3,699 @ 25 fps | 47 | **78.7** | **1.37** |
| clip 2 | 8,876 @ 30 fps | 1,176 | **7.5** | **0.35** |
| clip 3 | 9,350 @ 30 fps | 1,735 | **5.4** | **0.27** |

A candidate every 5–8 frames instead of every 79, each moving 4–5× less relative to its own
size. Those are fragments of a
background the temporal median failed to model, not carrying events. A hypothesis worth
testing next — **stated as a hypothesis because it was not tested** — is camera motion from a
handheld phone breaking the background model, or a polarity mismatch (`--polarity dark`).

**An automatic filter was tried against clip 1's 27/20 review as ground truth, and rejected.**
The tool's own premise is that a sack *translates* while the background does not, so
displacement ought to separate them. Raw pixels: best threshold ≥36.6 px, 8 errors of 47
(precision 0.952, recall 0.741) — but pixels do not transfer across framings. Normalised by
the sack's own size, threshold ≥3.0: **precision 1.000, recall 0.296** on clip 1. It **does
not transfer**: the same threshold keeps 12 of 1,176 tracks on clip 2 and 3 of 1,735 on clip
3. Written down so the next person does not re-derive it.

**And clip 4 cannot be processed at all.** `propose` decodes the whole video into a list of
frames and holds it in RAM; on the 193 MB clip 4 that reached 13.9 GB and was OOM-killed, with
no error on stdout — it simply produced nothing. The fix is to stream frames for the
temporal-median and box-extraction passes, or to subsample to the analysis fps before
buffering; it is **not** done here, because it is a change to a shipping tool rather than
something to slip in while measuring. Until it is, the assisted-label path is bounded to short
clips, which is a second and independent reason it cannot supply a training set from these
four videos.

**Bottom line: no validated accuracy improvement is available from these four clips with the
current tooling**, and `sack-detector-cuval-v1` stays configured. The blocker is dense labels
on this site's footage — which needs the proposal heuristic diagnosed on clips 2–4 first, or a
human annotation pass.

### What each file has actually been measured at

| File | Role | Labels | Precision | Recall | Clears NFR-204 (0.97)? |
|---|---|---|---|---|---|
| `sack-detector-cuval-v1.onnx` | counting (**default**) | **none** | — | — | no — never measured |
| `sack-detector-north-out-v1.onnx` | counting | assisted | 0.6851 | 0.6760 | no — measured, below floor |
| `coco-context-yolov8m.onnx` | context (configured) | n/a | n/a | n/a | n/a — counts nothing |
| `coco-context-yolov8n.onnx` | context (reference only) | n/a | n/a | n/a | n/a — counts nothing |

**The default has no measured accuracy at all**, and a dash in that table is not a zero:
`0.0` would be a measurement that failed, and nobody made one. That is why the API returns
`null` and the picker says *"never measured"* — the two are opposite claims and the number
is the more confident of them.

## The `.meta.json` sidecar is not optional decoration

These two models have **different output layouts**. A YOLOv5 export carries an
objectness column between the box and the class scores; a YOLO11 export does not. For
a single-class v5 and a two-class v11 both tensors are `(N, 6)` — **no shape tells them
apart.** Decode one as the other and nothing raises: the objectness column is read as a
class score and the detector returns confident, plausible, wrong boxes.

So the layout travels with the file, and `app/vision/model_meta.py` reads it. A model
with no sidecar is assumed to be what the synthetic pipeline has always produced
(YOLO11, 512 px, `sack`/`vehicle`), because that is what every such model actually is.

`role` (SAC-61) is the second load-bearing field, and it exists for a sharper version of
the same problem. Both context models here are COCO exports whose **class 0 is `person`**.
Nothing in a filename or a tensor shape separates them from a sack detector, so a camera
pointed at one would count every worker on the bed as a sack — at plausible confidence,
with "sack" drawn on each box, and a believable number on the dashboard. `role: context`
keeps them out of `GET /api/detectors` and makes the API refuse them by path, and the
default is `counting` because that is what every model predating the field is.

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
