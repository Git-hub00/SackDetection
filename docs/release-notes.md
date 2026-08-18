# Release notes — v1.1-pilot

| Field | Value |
|---|---|
| Version | `1.1-pilot` (supersedes `1.0.1-pilot`) |
| Date | 18 August 2026 |
| Branch | `main` (see GATES.md — the repository *default* still needs one admin click) |
| Running at | `http://20.219.133.103/cameras` — Azure VM `SackDetection`, `Standard_D16as_v5` |
| Intended use | **Pilot installation in bring-up mode.** Not a replacement for manual tally counting. |
| Gates | G0, G1, G3 approved. G5 conditional pass (`docs/security-verdict.md`). G6 is this document. G7 needs a person. |

**Version history.** `1.0-pilot` was the first build; `1.0.1-pilot` (15–16 August) was the
first contact with real mill footage; `1.1-pilot` (17–18 August) adds the four object
categories and is the first build to run on a deployed VM rather than a laptop. Every
section below is cumulative — the earlier findings are kept, not overwritten, because a
release note that deletes last week's fault list reads as a product that never had one.

---

## v1.1-pilot — four categories, and a VM (SAC-40 … SAC-55)

The product owner asked for three things: recognise people, road vehicles and animals as
well as sacks; count each separately; and let the operator choose which of the four are
looked for at all — with unselected categories **ignored completely**, not merely hidden.

### What was built

| Ticket | Change |
|---|---|
| SAC-40 | A second detector runs beside the mill model: COCO YOLOv8**m**, exported to ONNX, mapped down to the three classes a loading bay can plausibly contain. An 80-class map puts "boat" and "cake" on mill CCTV — both of which this model really does report at 352×288 — and a confident wrong label is worse than no label. |
| SAC-41 | Four categories, four counters, one source of truth. `backend/app/vision/categories.py` declares the class, event type, session column and operator-facing label of each together, because those four facts have to agree and the way they stop agreeing is one of them being edited where the others are not. |
| SAC-42 | The selection is **per camera and per session**, not installation-wide. A camera worker reads it from the database through a 3-second watcher rather than waiting for a published message — there is no message to miss, so a worker that was restarted or offline converges on its own. |
| SAC-43 | A load cannot start with nothing selected (HTTP 422, no session row created), and the four count figures are the same size. Also: the performance figures in `config/config.yaml` and `models/README.md` were replaced with measured ones — see below. |
| SAC-48 | A camera that has never sent a frame now reads **"Waiting for the camera to start — no video yet"** instead of "Camera Offline". They are different situations and the operator's next action differs. |
| SAC-44…SAC-47, SAC-49…SAC-55 | Stream draining, the low-rate banner, the full-size live screen, fast pickup of a camera switched back on, and the assignment-safety work. Each has a solution note on its ticket. |
| SAC-56 | **The feature above had no requirement id.** The traceability audit reads its ids out of the BRD and the FSD, so it reported nothing at all about the largest change since the pilot — neither covered nor a gap. Repaired: BRD 1.1 and FSD 1.1. Doing it found three real defects, one of them a requirement that is implemented, tested and deployed being reported as a `GAP`. |

### Two counting questions, kept apart

A sack count answers *how many were loaded* — a physical event, decided by a seven-state
machine with dwell thresholds, bed geometry and ghost suppression. A person count cannot
mean that: people walk in and out of shot continuously and never settle onto a bed. So for
`human`, `vehicle` and `animal` the counted quantity is **distinct individuals seen** —
one increment per individual, whether it crosses the view or stays in it (FR-1506, BR-26).

The durable guarantee is the `count_events` uniqueness constraint on
`(session, camera, track, type)`, and it is deliberately the **only** one. Two mechanisms
that must agree about identity are two mechanisms that can disagree, and a database
constraint is the one that survives a restart.

That scope has two consequences, and both are stated rather than absorbed: **one person
seen by two cameras counts twice**, and **one person whose track is lost beyond the
tracker buffer and re-acquired counts twice**. Cross-camera identity for people is a
re-identification problem of a different order from FS-503's sack de-duplication, and
claiming it without evidence would be the same unfalsifiable accuracy claim NFR-204
exists to prevent.

### Measured, not projected

Three figures in this repository were previously projections, and all three were wrong.
They have been replaced by measurements on the deployed VM and the replacement is stated
as such in `models/README.md`:

| Claim previously made | Measured |
|---|---|
| yolov8m would cost ~1.2 s/frame and drop the pipeline to 0.5 fps | **470 ms/frame, 2.1 fps** |
| yolov8n was available as a speed/accuracy trade | **yolov8n cannot see a lorry at all** — 0 detections in 59 frames where yolov8m finds 59. Choosing it is switching the feature off, not tuning it, so it is no longer offered. |
| — | yolov8m on the same footage: **55 people**, **59 road-vehicle detections**, and **24 animal detections of which every one is false** — the highest being a person in dark clothing at 0.49. The animal floor is 0.65 for that reason: set to exclude what was actually observed. |

**Presence counting is a function of the analysed frame rate**, which is most of the
answer and is now written down as NFR-205. On one 50-second clip:

| Analysed rate | People | Vehicles |
|---|---|---|
| 2.0 fps | 4 | 2 |
| 1.0 fps | 3 | 1 |
| 0.5 fps | 1 | 0 |
| below ~0.4 fps | 0 | 0 |

An individual has to be seen on three confirmed frames before it counts, so a low rate
does not degrade the number gracefully — it silently loses whole individuals. The rate is
surfaced (the FR-1002 low-rate banner) but **no floor is enforced yet**; NFR-205 records
that as not met.

### Deployment

The stack runs on an Azure VM in `Central India`, reached at
`http://20.219.133.103/cameras`. All eight containers were verified up on 18 August after
the deploy (see `GATES.md` for the check list); this document does not claim to know the
VM's state at any later moment. The VM was resized from
`Standard_D4as_v5` to **`Standard_D16as_v5`** — 4 → 16 vCPU, $0.111 → $0.444/hr — which is
the largest useful step available: **no GPU size can be allocated on this subscription**,
every GPU family returning 0/0 quota. That is a subscription limit, not a configuration
one, and it is the ceiling on the analysed frame rate above.

The context model was not copied to the VM. It was rebuilt there from the public
Ultralytics weights and proved equivalent **by output tensor** — relative difference
4 × 10⁻⁹ — rather than by file hash, because an ONNX export embeds producer metadata and
two byte-different files can be the same model.

### A regression I introduced, found on the VM

SAC-48's first deployed version logged `stream_waiting_for_publisher` every three seconds
for as long as a camera stayed unpublished — about 29,000 lines a day. The guard it
inherited from SAC-47 (`if backoff == 0`) never closes for a camera that never connects.
It is now edge-triggered on the waiting→not-waiting transition: **1 line in 40 seconds,
down from 13.** Recorded here rather than only in the fix, because it was found by
watching a real VM's logs and not by any of 1,274 tests.

---

## Post-release: what running it on site found (SAC-32 … SAC-39)

The pilot stack was installed on the mill's own VM and driven by the operator. Eight
more faults, every one of them found by that, and not one of them by 1000 tests:

| Ticket | Fault | Why the suite could not see it |
|---|---|---|
| SAC-32 | `alembic.ini` and `alembic/` were not copied into the image, so step 5 of the setup guide — the step that creates every table — failed for everyone with `No 'script_location' key found in configuration`. | The suite runs on a host, where the ini is simply present in the working directory. The assertions are now about the **image**. |
| SAC-33 | An upload showed `PROCESSING` and nothing else for fifteen minutes, indistinguishable from a dead worker. | The annotated frames existed from frame one; there was nowhere to watch them. |
| SAC-34 | The dashboard read `Active model: none` about a stack that had a model loaded and counting. | Nothing in the running product ever wrote to `model_versions`. |
| SAC-36/37 | A phone camera could not be attached at all — first over USB, then over the internet to a VM reached by RDP. | Four wrong claims about MediaMTX shipped past tests that **searched a config for a string** instead of parsing it. One would have put a literal `${MTX_PUBLISH_PASS}` on a public port. |
| SAC-38 | A database password containing `@` made every service report `failed to resolve host 'sack123@postgres'`, and percent-encoding it — the correct fix — then crashed alembic with `invalid interpolation syntax`. | Every other test builds an engine from a fixture URL with no special characters. Meanwhile the `api` container reported green throughout, because it survives a dead database on purpose. |
| **SAC-39** | **The count was wrong in both directions.** On the operator's own 148-second clip the system reported **12 loads**; five of them were two stationary sacks in the stacked wall at the back of the truck — both counted at t=3.04 s, then re-counted three more times under new track ids. | FS-404 (pre-existing cargo) had **no caller on the upload path** — it is invoked when the session manager assigns a session, which an uploaded file never reaches. And a ghost whose detections stop for longer than `track_buffer_s` returns under a new track id, which is a new sack to every rule downstream. |

### SAC-39 in more detail, because it is the one that changes a number

Two independent causes, and the second is the more interesting:

1. **FS-804 promises an uploaded video is analysed by the identical pipeline.** It was not —
   it was analysed by a pipeline missing one rule, in the direction that inflates the
   figure a dispute is being settled with. `adopt_preexisting_on_start` fixes that.
2. `seen_outside`, the FS-404 discriminator, **cannot work under a fixed-bed
   calibration**: the interior zone is the whole frame, so nothing is ever observed
   outside it and the test is vacuous by construction. FS-404a adds the evidence that
   is actually available — position. A new track whose first box overlaps a known
   ghost's last box by `fsm.ghost_footprint_iou` (0.5) is that ghost, re-detected.

On the same clip, measured end to end through the real `CameraPipeline` configured
exactly as `upload_worker_main` configures it, the count goes **12 → 7**. The arithmetic
closes: 12 − 2 adopted as pre-existing − 3 recognised as re-detections of those two = 7,
and the three suppressions appear as `PREEXISTING_REDETECTED` notes on the session record.

> **Two earlier figures in this file were wrong and are corrected above.** The first
> measurement drove the tracker and FSM from a harness that built its `Sampler` without
> `may_shed=False`, so it shed a third of the frames on a 4-CPU host — which changes the
> tracking, which changes the count. It reported 11 → 7. The upload worker does not shed
> (SAC-25), so the harness was measuring a configuration the product does not run. The
> figures above come from the pipeline itself.

**7 is not claimed to be correct.** Twelve `UNCERTAIN_CROSSING` alerts were raised for
tracks that came and went without earning a count — one of them a sack clearly visible
on a man's shoulder, which reached 1.47 s of dwell against the 1.5 s threshold and
missed. Whether the right answer is 7, or 8, or more depends on a human tally of that
clip, which is **DR-102** and still open. What is settled is that a +1 booked against a
sack sitting still in the back of the truck is not one of them, and the dwell threshold
has deliberately **not** been retuned to make one clip come out nicer.

---

## What changed in 1.0.1 — the first real footage

A 148-second clip from the mill's own "Unload point North" camera was run through the
finished product. It counted **zero**, and chasing that zero found three faults past
900 tests and eight independent reviews:

| Ticket | Fault | Why it was invisible |
|---|---|---|
| SAC-21 | A camera mounted looking **into** the bed sees no vehicle, so FS-306 derives no counting region and no session opens. | Every frame processed cleanly. Green dot, confident zero. Fixed by FS-308: the operator traces the bed once and it becomes the counting region. |
| SAC-24 | An uploaded file was analysed with default whole-frame settings, never with its own camera's calibration. | The one workflow that exists to settle a disputed count was guaranteed to disagree with the live system on any bed-mounted camera. Uploads now name their camera. |
| SAC-25 | On a host slower than real time an offline analysis shed a third of its frames and reported COMPLETED. | Shedding is a live-stream mitigation; a file can wait. Now it does. |
| SAC-26 | FS-308 supplies a region but not a *vehicle*, so an area of only bed cameras can never auto-start a session. | SAC-21's fix relocated the silent zero rather than removing it. The limitation is now stated on the Settings screen beside the Auto button. |
| SAC-31 | The export parity gate could not pass a faithful export (0.500 with an IoU of 0.994). | A gate that cannot pass is one somebody eventually turns down. Now compared in both directions with both sides filtered the same way. |

Then the branch was cloned the way an installer would clone it, and it did not run.
Three more faults, none of which any test on this repository could have seen, because
every test ran in a working tree that already had everything:

| Ticket | Fault | Why it was invisible |
|---|---|---|
| SAC-28 | `video_ts` was carried in an untyped `extra` blob, so the API returned events with no playback timestamp and the annotated player had nothing to seek to. | The response validated and the field was simply absent. Now a typed field on `CountEventOut`. |
| SAC-29 | `model.active: auto` was documented as "resolved from `model_versions.is_active`" and nothing resolved it — both workers passed the literal string `auto` to the detector. | A fresh clone started every service, reported healthy, and could not load a detector. `resolve_model_path` now tries the configured path, then the registry, then the shipped `models/` directory, and **raises** if all three fail. |
| SAC-30 | Compose mounted no model into the containers and served the dashboard from a gitignored `dist/`. | `docker compose up` on a clean clone gave a running stack with a 404 dashboard and a worker with no weights. `models/` is now mounted read-only and the frontend is built by its own Dockerfile. |

### The detector now finds sacks in this mill's footage

`training/site_dataset.py` turned the site clip into 1,553 labelled frames (assisted
labelling, reviewed by hand), and a 14-epoch fine-tune mixed with the synthetic set
shipped as `models/sack-detector-north-out-v1.onnx`. On the same clip that counted
zero, the system now counts **9**, checked three ways: every one of the nine frames
looked at, an independent detector sweep finding exactly nine carrying runs matching
within 0.4 s, and spacings of 11–32 s consistent with manual loading.

**This is not an accuracy claim.** Both checks use the same model, so they establish
that the pipeline reports what the detector sees — not that the detector sees
everything. The bring-up banner stays up, and DR-102 is still what would take it down.

Also new: `training/site_dataset.py` turns a site's own clip into a labelled dataset
(SAC-22) — the first thing on this project able to make progress against DR-101 —
and `tools/analyse_clip.py`, which drives one video through the real API end to end
and found SAC-24 and SAC-25 on its first two runs.

**The accuracy gate got stricter, not looser.** `training/evaluate.py` now requires
real footage *and* hand-checked labels before it will issue PASS. Assisted labels are
good enough to train on and not good enough to certify with.

---

## What this release is

A complete AI sack-counting system: cameras in, counts and evidence out, with a web
dashboard. Everything in the FSD is built except the four items in §5, and the whole
thing runs from one `docker compose up`.

**It ships knowing it is not yet accurate enough to trust.** The detector was trained
on synthetically generated loading scenes because no mill footage exists yet, so every
screen carries a non-dismissible banner reading *"Bring-up model — counts not
production-valid"*. That banner disappears only when a model trained on this mill's
own footage measures ≥ 0.97 precision and recall (NFR-204). Until then the system is a
working instrument being calibrated, not a source of record.

---

## What an operator gets

| Capability | Notes |
|---|---|
| Live counting per loading bay | Net / loaded / removed per truck, pushed to the browser in under 10 ms of server time. Net is the largest number on screen. |
| Automatic session lifecycle | A truck arriving and being loaded opens a session; parking alone does not. Leaving and returning within 30 minutes continues the *same* session. Trucks are labelled Vehicle 1, 2, 3… per day. |
| Multi-camera bays with failover | Several cameras may watch one bay; exactly one commits counts, so a sack seen three times is counted once. If it goes unhealthy another is promoted and the handover is recorded as an alert. |
| Seven dashboard screens | Live, camera grid, session detail, searchable history, alert review queue, uploads, settings (including a click-to-draw loading-zone editor). |
| Uploaded video analysis | Drag in a recording and the *same* counting code analyses it, and play back the annotated result with the boxes and running count drawn on the frames the count was made from. Live cameras always preempt. An upload result can never alter a live count — only a person can, through the correction form. |
| Alerts with evidence clips | Ten alert types from the FS-601 catalogue, each an incident with a start and end and a 20-second clip. |
| Manual corrections with audit trail | The AI's figure is never overwritten. Both numbers, the actor, the time and the reason are kept. |
| Crash recovery | Counts rebuilt from the durable event log; the blind window recorded, marked and alerted. |
| Vehicle photographs | The truck as it arrives and as it leaves loaded, attached to the session and never auto-expired. The cheapest evidence the system produces, and usually the first thing anyone reaches for. |
| Retention and disk protection | Clips expire at 90 days; vehicle images and uploads never auto-expire. At 95% disk, recording and uploads stop — counting never does. |

---

## Design decisions worth knowing before you install

These are the choices that will surprise someone if they are not stated.

1. **A count is never presented as more certain than it is.** Every unwatched window,
   partial evidence clip, poor camera view and unvalidated model appears next to the
   figure it affects. If the system was blind for 40 seconds during a load, the
   session says so permanently — including after a successful catch-up of a *different*
   window.

2. **The event log is the truth; the counter columns are a cache.** On restart the
   counters are recomputed from events rather than trusted, because a crash between
   the insert and the counter update leaves the cache wrong.

3. **Only the primary camera commits.** This is structural, not a rule the code
   remembers to follow: non-primary cameras get a sink that cannot write.

4. **The system never assumes zero movement in a gap** (BR-19). No NVR configured
   means gaps are marked "Unverified / Missing Video" — never silently skipped.

5. **Corrections are append-only.** There is no code path that overwrites
   `loaded_count` or `removed_count`.

6. **No authentication** (BRD C6). The network segment is the security boundary. See
   §6.

7. **Worker liveness is reported, not assumed.** Every service beats into Redis on a
   timer with a short TTL, and `GET /api/health` reports each one. A camera whose
   worker is not running is reported **OFFLINE with the banner "No worker is
   processing this camera — nothing is being counted"**, regardless of what its
   database row says. This exists because of a real defect found in review: the
   deployed stack ran an idle stub, no camera was ever decoded, and health reported
   every camera OK with green dots. A count of zero and a system that is not counting
   must never look the same.

---

## What is deliberately not built

Each is a decision with a reason, recorded in the TDD deviation register (§2.2).

| Not built | Consequence | Why |
|---|---|---|
| **NVR catch-up fetching** | A gap after a crash is marked unverified rather than recovered from the recorder. | Every recorder brand exports differently and the mill's is unknown. The seam (`FootageSource`) exists; an unconfigured NVR produces an honest unverified gap. |
| **A soak test of the live path** | The live loop (camera worker → observations → session manager → counts) is wired and its parts are individually tested, but it has never been run against real RTSP cameras for a shift. | No cameras are available to this build. `GET /api/health` reports per-service liveness precisely so a stopped worker cannot look like a running one — see "Worker liveness" below. |
| **Full-session video recording (FS-902)** | Turning the recording policy On produces **no file**. | The policy, retention and download all exist; the recorder does not. Defaults to Off (BRD OQ-14), so no configured deployment depends on it. **This is the deviation most likely to surprise someone.** |
| **Validation footage with trusted manual counts (DR-102)** | No accuracy claim about this mill can be made or defended, so the bring-up banner stays up. | Needs the mill. It is the single item blocking NFR-204, and no amount of generated data substitutes for it. |
| **FS-303's occlusion trigger** | A person standing in the truck bed can produce a possibly-wrong count with no alert covering it. | Needs a per-zone foreground model. **This is the one deviation that costs an accuracy metric** (BRD M3). |
| **Authentication** | Anyone on the network can view footage and post corrections. | BRD C6, decided at project start. Risk R-06. |

---

## Requirement verification summary

From `docs/test-exit-report.md` and `docs/acceptance-report.json`:

- **1,347 automated tests**, all passing (1,274 backend, 73 frontend), plus a CI gate
  holding the counting engine at 100% branch coverage. *(At 1.0.1-pilot: 997.)*
- Static analysis clean: ruff, ruff-format, mypy (59 modules), TypeScript; bandit
  clean apart from one informational finding on the intentional ffmpeg subprocess.
- Traceability (`docs/traceability.md`, regenerated 18 August): **202 requirement ids**,
  up from 186 — the 16 new ones are BRD 1.1's FR-1501…FR-1506, BR-26…BR-28, NFR-205 and
  FSD 1.1's FS-1201…FS-1206, and every one of them is covered by code and a test. One
  gap remains (FR-102, additional cameras — needs the mill) and 33 requirements are
  implemented but named by no test, unchanged from 1.0.1.
- `npm audit`: **0 vulnerabilities** at any severity. `pip-audit`: clean.
- Non-functional requirements: **8 met, 11 not verifiable on the build host, 0
  failed.** Each unverifiable one names why and what would settle it.
- Measured: a confirmed count reaches the publish point in **3.9 ms median / 8.8 ms
  worst** against a 1–2 second requirement.

**Not verified, and needed before this can replace manual counting:**

1. Detector accuracy on real footage (NFR-201–204). *The blocking item.*
2. Throughput with the MVP camera set on the deployment GPU (NFR-102/105).
3. LAN-only reachability, by port scan from outside the operator subnet (NFR-501).
4. Legal review of indefinite image retention (NFR-601).

---

## Upgrade / rollback

This is the first release, so there is nothing to upgrade from. For future releases:

- **Migrations** are Alembic, forward and backward. Current head `b7cae1d1f296`
  (eight revisions; the head adds `cameras.detect_categories` for SAC-42, and the one
  before it the four per-category session counters). `alembic downgrade -1` reverses each
  cleanly. **They are not applied automatically**: `session-manager` will die on
  `column sessions.human_count does not exist` if `alembic upgrade head` is skipped.
  That is how the 18 August deploy first failed.
- **Rollback** is `docker compose down && git checkout <previous tag> && docker
  compose up -d --build`, then `alembic downgrade` to that tag's head if the newer
  release added migrations.
- **Counts are safe across a rollback** because they live in `count_events`, which no
  migration rewrites.

---

## Known issues

| Issue | Impact | Workaround |
|---|---|---|
| The retry queue for failed event writes is in-process and not durable | A worker killed while the database is down loses the queued counts. The loss is reported (`retries_dropped`) and raises a SYSTEM alert — it is visible, not silent. | Keep the database available; investigate any SYSTEM alert naming dropped retries. |
| Camera-movement detection needs a calibrated loading zone leaving ≥ 16 static grid cells | With no calibration the check reports itself *unavailable* rather than "unmoved". | Calibrate every camera before relying on movement detection. |
| POOR_VIEW cannot distinguish a covered lens from a dark night | The period is correct; the diagnosis is ambiguous. | Read the snapshot attached to the alert. |
| `alembic` must run before the first API start | The compose file orders this, but a manual start out of order fails on missing tables. | Use the documented `docker compose up` sequence. |
| A presence count (people / vehicles / animals) is a function of the analysed frame rate | Below ~1 fps whole individuals are missed silently rather than the number degrading. NFR-205 is **not met**: the rate is shown, no floor is enforced. | Read the analysed rate beside the count; treat a presence count below 1 fps as a lower bound. |
| One person seen by two cameras counts twice, and a person re-acquired under a new track id counts twice | Presence counts over-report where views overlap or tracking is broken. Stated in BR-26; not a defect being hidden. | Assign one camera per bay for presence counting until cross-camera re-identification exists. |
| Every animal detection observed on pilot footage so far has been false | The animal counter is the least trustworthy of the four. The 0.65 floor excludes what was actually observed, but nothing validates it. | Leave the Animal box unticked unless animals are a real concern on site. |
| Four dashboard screens — Live, Grid, History, Alerts — were deleted at the product owner's request on 17 August | FS-702, FS-704 and FS-1103 have **no user interface**; the data and the API routes remain. The requirements were not withdrawn, their UI was. | Restoring any of them is a build, not a fix. The REST endpoints serve the data meanwhile. |
| No GPU is allocatable on the current Azure subscription | 16 vCPU of CPU inference is the ceiling: ~2.1 fps with both models running. | Request GPU quota, or accept the rate — and read the NFR-205 row above about what a low rate costs. |
| `docker compose build api` rebuilds one image, not four | Three workers kept running old code after a deploy that looked successful. | Name every service on a rebuild: `api session-manager camera-worker upload-worker`, and the `frontend` image separately. |

---

## Handover checklist for G7

- [ ] R-06 (no authentication) accepted in writing by a named person.
- [ ] Port scan from outside the operator subnet confirms 8080 and 5432 unreachable.
- [ ] Legal review of NFR-601 complete; image retention policy decided.
- [ ] `ops/backup.sh` scheduled and a restore rehearsed.
- [ ] Every camera calibrated (loading zone + bed band) and a Primary assigned per bay.
- [ ] Recording policy per camera set deliberately — **remembering that On currently
      produces no file**.
- [ ] A pilot plan exists for collecting labelled footage, since that is the only
      thing blocking NFR-204.
- [ ] Per camera, the category selection set deliberately — remembering that the Animal
      counter has produced only false positives on the footage seen so far.
- [ ] The analysed frame rate on the deployed hardware measured with the categories that
      will actually be ticked, and read against the NFR-205 table. A presence count taken
      below ~1 fps is a lower bound, not a count.
- [ ] NSG restricted: 1935 to the publishing phone's address, 80 to the operator subnet.
      Both are open to the internet as this is written, which is R-06 in the concrete.
- [ ] Ports 8080 and 5432 confirmed unreachable from outside — this is the port-scan item
      above, and it has not been done on the deployed VM.
