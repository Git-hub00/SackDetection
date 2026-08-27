# Detection and counting are unchanged by the bed-tracing branch

**Asked for in these words:** *"also the model wanna detect and count as like now"*. This is the
measurement behind that, not an argument that the code looks safe.

**Result: the whole payload is byte-identical between `origin/main` and this branch.** Both
halves, every field, to the precision recorded below. Re-run unchanged after **each** of the two
independent review rounds, both of which changed the coverage measurement the note builders
read — which is exactly why it is re-run rather than cited.

## Method

`SAC-80-no-regression.py` beside this file, run twice over identical inputs — once against a
clean `git worktree` of `origin/main` (`f54c440`) and once against the working tree — and the
two JSON outputs compared whole:

```
git worktree add /tmp/pristine origin/main --detach
python3 SAC-80-no-regression.py /tmp/pristine            /tmp/before.json
python3 SAC-80-no-regression.py /home/user/SackDetection /tmp/after.json
# then: json.load(before) == json.load(after)
```

The script imports nothing this branch added, which is what lets one file run in both trees.
The videos are written once into `/tmp/noregress-videos` and reused by both runs, so the two
runs decode the same bytes rather than two renderings of the same scenario.

## Half A — detection, through the real ONNX path and the SHIPPED detector

12 fixed images from `training/dataset/synth/images/test`, through `model_meta.build_detector`
— the one place either worker constructs a detector from a resolved path — loading
`models/sack-detector-cuval-v1.onnx`, the model `config.yaml` names as active. Every box
compared at 6 decimal places together with its confidence and class name. **10 boxes found,
identical in both runs**, at confidences from 0.363 to 0.904, all class `sack`.

Going through `build_detector` rather than constructing the detector by hand is deliberate: the
`.meta.json` decides the input size (640), the class map (`{0: "sack"}`), the YOLOv5 objectness
layout, `max_aspect` (1.6) and the confidence floor (0.35), so a change to any of those is
inside what this comparison covers.

> **An earlier version of this record said the opposite, and was wrong.** It claimed
> `models/sack-detector-cuval-v1.onnx` "is not in this container — the weights are not
> committed", and used that to justify loading `coco-context-yolov8n.onnx` instead. The file is
> tracked and present at 83,484,305 bytes; a truncated `ls` was read as evidence of absence and
> the claim was then published in the commit message, the pull request, the Jira ticket and the
> Confluence note. Independent review checked the filesystem and caught it. Both halves have
> been re-run against the shipped detector, and the result below is that run.

The script also **asserts** the payload is non-empty before comparing — 12 images, at least one
box, 20 runs, at least one event. Review named the absence of that check as the method's one
weakness: an empty glob would have compared "identical" to nothing at all.

## Half B — counting, through the real pipeline over real MP4s

10 scenarios from `backend/tests/fixtures/scenarios.py`, each rendered to an H.264 file and
each run through the real `CameraPipeline` — real `FileSource` decode, real `Sampler` thinning,
real `TrackerBundle`, real `CountingFsm` — under **both** counting-region modes:

* **vehicle-derived** (FS-306): no bed traced, the region comes from the detected truck;
* **fixed-bed** (FS-103): a hand-traced bed, which is the mode this whole branch is about.

20 runs. Compared per run: `frames_processed`, `frames_with_region`, `frames_with_sacks`,
`frames_with_sacks_outside_zone`, `frames_with_vehicle_outside_zone`, then **every event in
order** with its kind, track id, truck key, confidence and timestamp, then the alerts and the
FSM notes with their track ids. **19 events across the 20 runs, identical in both runs.**

The detector is the scenario suite's scripted one, for the reason that suite scripts it: the
counting outcome then follows from known geometry instead of from an unvalidated model, so a
difference in the event list can only come from the counting code. Half A is what covers the
model.

The two modes are not redundant, and the output proves they are exercised rather than merely
requested: `EDGE_TOUCH` counts one sack under the fixed bed and **nothing** under the
vehicle-derived region. A harness that had silently used one calibration for both would show
the same two lines.

## What this does and does not establish

It establishes that no input produced a different count, a different event, a different
timestamp or a different detection.

It does not establish that the branch could not change counting on some input not tried here
— no finite run can. What makes that claim reasonable beside this measurement is the shape of
the diff on the counting path:

| file | what changed | reached by the counting path? |
|---|---|---|
| `vision/geometry.py` | **+137 lines, 0 removed** — `polygon_meets_itself` and its four helpers (`_without_repeated_corners`, `_turn`, `_on_segment`, `_segments_meet` — `f54c440` has none of them), `AREA_THAT_IS_NO_AREA`, `_TOUCHING` | **yes, the module is** — and nothing on that path changed. See the note under this table |
| `vision/pipeline.py` | **+55 lines, 0 removed** — `bed_covers_watched_share`, two `drawn_*` fields, and `from_normalised` filling them | no — nothing in `_process` or `_derive_zones` reads any of them |
| `vision/calibration_store.py` | one added measurement (the watched polygon clipped to the bed's box) and a moved constant; `calibration_from_stored` untouched | no |
| `services/counting_region.py` | two further note kinds and their cases — `f54c440` has five, this branch has seven | no — this module runs *after* a load, on counters |
| `services/uploads.py`, `vision/camera_worker.py` | **two** added fields on the report the note is built from — `bed_covers_watched` and, from round 5, `watched_traced`. +12 and +16 lines, nothing removed | no |
| `api/routers/system.py` | **+72, -1** — two entirely new 422 refusals on `PUT /api/cameras/{id}/calibration` (a shape that meets itself; a bed box covering ≥95% of the watched part), plus the shared constant | no — a write path |
| frontend | display only | no |

**`vision/geometry.py` was missing from this table for two rounds, and it is the one file on it
the counting path really does import** — `bounding_box`, `point_in_polygon`, `interior_zone`,
`width_fraction`, `iou`, `overlap_area` and `center` are all reached from `_derive_zones` and
the FSM. Leaving it out was the wrong kind of omission: a reader checking this table would have
concluded the counting path was untouched by a file that is central to it.

What makes the answer "no change" is measurable rather than argued — but it is the HUNK
POSITIONS that measure it, not the deletion count, and an earlier version of this paragraph
confused the two. `git diff --numstat f54c440 -- backend/app/vision/geometry.py` is `137  0`,
and zero deletions does NOT by itself mean no existing function changed: lines can be inserted
inside one. What is true of `geometry.py` is that both hunks land between top-level
definitions, so every function the counting path calls — `bounding_box`, `point_in_polygon`,
`interior_zone`, `width_fraction`, `iou`, `overlap_area`, `center` — is byte-identical, and all
137 lines are the new self-meeting guard.

`pipeline.py` is `55  0` and is **not** the same case: the hunk at `@@ -180,6 +201,12 @@` adds
six lines INSIDE `from_normalised`, which `calibration_store.calibration_from_stored` calls for
every camera the product builds. Those six lines store the shapes as the operator drew them
alongside the pixel ones; they add two fields and read nothing, so `_derive_zones` and the FSM
see exactly what they saw before. That is an argument rather than a byte comparison — which is
precisely why the two halves of the proof below, and not this table, are the answer.

This is also why the two halves of the proof below are the real answer and this table is only
the argument for expecting it: both halves come out byte-identical against `f54c440`.
