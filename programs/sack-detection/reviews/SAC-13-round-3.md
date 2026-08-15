# SAC-13 review — round 3

Reviewer: independent review agent (did not author this code)
Branch: `feature/SAC-13` · HEAD `ac1a392` (this round's new code: `b3c60f4`, `ac1a392`)
Baseline as found, measured at `ac1a392` with a clean tree: **853 backend + 32 frontend tests
green, mypy clean, ruff clean.** I made no source changes; my proof file was removed and the only
file I added is this review.

*Concurrency note for whoever reads this next:* a separate SAC-18 session was editing this working
tree while I worked — `backend/app/{api/routers/live.py,api/routers/sessions.py,models/tables.py,
services/sessions.py,vision/camera_supervisor.py}`, `docs/acceptance-report.json` and
`tools/traceability.py`. By the end of my review the suite reported 9 failures in
`test_acceptance.py` and `test_alerts.py` from those in-flight edits. None of them are SAC-13's and
none are mine; re-measure against a clean `ac1a392` before attributing them.

Scope: the diff `c3ccf58..ac1a392` over `backend/app`, `backend/alembic`, `frontend/src`,
`training/` — i.e. `uploads.py` (`reclaim_stale`, the cancel guard), `routers/uploads.py`
(`_enforce_storage`), `routers/sessions.py` (the unified `final_count`, `_unverified_sessions`),
`routers/system.py` (`update_camera` re-probe, `list_cameras`), `camera_worker.py`
(`_durable_counters`), `recovery.py` (MISSING_VIDEO closed as raised), `schemas/api.py`,
migration `c2d5f88b3a41`, `History.tsx`, `Alerts.tsx`, `client.ts`, `training/export.py`,
`training/register.py` — plus the interaction of each with the unchanged code it touches.

**Verdict: BLOCK.**

The pattern from round 2 has not stopped, but it has changed shape. Nothing here is a *new*
feature counting wrong; the four blockers are all **fixes that do not do what they claim**, and
in three of the four a new test was written that passes for a reason other than the requirement.

* **R3-B1** — the `opening_counters` fix is a no-op. The value is assigned to a dataclass field
  that is only read in `__post_init__`, which has already run. NET 0 is still burned into the
  evidence video, and the three new tests exercise the helper rather than the effect.
* **R3-B2** — the cancel race is untouched. The new guard tests a value read *before* the race
  window, so it can only ever be true. The new test triggers the pre-existing check instead of the
  race, and passes against the unpatched code.
* **R3-B3** — `has_unverified_gap` is keyed on a gap status that no shipped code path ever
  writes. The new History flag says "watched end to end" for every unwatched load, and
  contradicts the detail page for the same session.
* **R3-B4** — `reclaim_stale`'s staleness signal is not written on the documented
  unknown-frame-count path, and every reclaim — including the one it was built for — leaves an
  orphan UPLOAD session with a partial count, PROCESSING forever, without the note the docstring
  promises.

Each is reproduced below by a run against real PostgreSQL with concrete values. The proof file
was `backend/tests/test_r3_proof.py`; it has been removed and the repo is clean. Reconstruct it
from the scenarios below — every one is a dozen lines.

Round 2's six blockers are all genuinely addressed (spot-checked, see the bottom section). Five
of its nine majors are properly closed. The regressions are concentrated in the majors closed
this round.

---

## Round-2 verdicts

| # | Round-2 finding | Verdict |
|---|---|---|
| R2-B1 | Observation payload reads `flags`/`vehicle_key` | **FIXED** — `inside` now derived from `sack.zones`, `key != LOADING_ZONE_KEY` |
| R2-B2 | Restarted worker never learns the open session | **FIXED** — `assignments.current(factory)` before the first frame |
| R2-B3 | `commits_events` permanently False | **FIXED** — now a property; `TestGateReportsCommitState` asserts both directions |
| R2-B4 | Restarted manager opens a second session | **FIXED** — `_adopt_open_session` calls `store.load_area` |
| R2-B5 | Any SYSTEM alert pins POOR_VIEW | **FIXED** — `STATUS_FROM_ALERT` maps only camera codes, `clear_status` exists |
| R2-B6 | No bed-band floor | **FIXED** — `MIN_BAND_PX = 40.0` in `set_calibration` |
| R2-M1 | `/api/cameras` disagrees with `/api/health` | **FIXED** — verified below |
| R2-M2 | `opening_counters` unused on the live path | **NOT FIXED — R3-B1** (the fix is inert) |
| R2-M3 | MISSING_VIDEO pins a permanent banner | **FIXED, with R3-M1** (the record's own times are now wrong) |
| R2-M4 | No re-probe on `stream_url` change | **PARTIALLY FIXED — R3-M5** (re-probes; the flag it raises is read by nothing) |
| R2-M5 | Partial-clip caveat missing from the review queue | **FIXED** — verified below |
| R2-M6 | Abandoned uploads wedge the queue | **PARTIALLY FIXED — R3-B4** |
| R2-M7 | Cancel racing a checkpoint | **NOT FIXED — R3-B2** |
| R2-M8 | FS-905's upload stop discarded | **FIXED** — verified below |
| R2-M9 | Unwatched session's history row looks clean | **NOT FIXED — R3-B3** (the flag exists and can never be true) |

---

## Blockers

### R3-B1 — The `opening_counters` fix is a no-op: a restarted worker still burns NET 0 into the evidence video

**File:** `backend/app/vision/camera_worker.py:444`, against
`backend/app/vision/pipeline.py:330` and `:517`

**What happens.** `CameraPipeline` is a dataclass, and `opening_counters` is consumed exactly
once, in `__post_init__`:

```python
def __post_init__(self) -> None:
    self.calibration.validate()
    self._counters = self.opening_counters      # pipeline.py:330 — the only read
```

`_process` renders the overlay from `self._counters` (`pipeline.py:517` → `net=loaded - removed`
at `:643`), and `_reset_run_state` deliberately does not touch it.

`camera_worker.run` builds the pipeline first and assigns the field afterwards:

```python
pipeline = build_pipeline(settings, factory, camera, session_id=NO_SESSION)   # :430 — __post_init__ runs here
...
pipeline.opening_counters = _durable_counters(factory, opening)                # :444 — too late
```

By line 444 `self._counters` is already `(0, 0)` and nothing will ever re-read
`opening_counters`. The assignment changes a field that no longer has a reader.

**Why it matters.** This is R2-M2 verbatim, and R2-M2's own statement of the cost stands: after a
camera-worker restart mid-load, the MJPEG stream and every clip cut from it show **NET 0** while
the durable count is 55, and that clip is the artefact an operator produces in a gate dispute. The
log line at `:445` now *reports* `opening_counters=(57, 2)`, so the one diagnostic a person would
check says the seeding worked.

**Why the tests do not catch it.** `tests/test_camera_worker.py::TestOpeningCounters` has three
cases and all three call `_durable_counters(...)` directly with a hand-rolled fake `Db` whose
`execute()` returns a canned row. They prove the helper reads the right columns. None of them
constructs a pipeline, so none can observe that the value never arrives. Meanwhile
`tests/test_pipeline.py::TestOpeningCounters` — which *does* prove the mechanism, including
`assert pipeline._counters == opening, "carried before any frame runs"` — passes
`opening_counters=` **as a constructor keyword**, which is the one way that works. The two test
classes share a name and test opposite halves of a bridge that is not connected.

**Evidence.**

```
A) the constructor kwarg (what tests/test_pipeline.py exercises)
   CameraPipeline(opening_counters=(57, 2))  ->  _counters = (57, 2)

B) post-construction assignment (what camera_worker.run:444 does)
   after build_pipeline(...)                 ->  _counters = (0, 0)
   pipeline.opening_counters = (57, 2)       ->  _counters = (0, 0)
   pipeline.opening_counters reads back as   ->  (57, 2)
   the overlay renders net = loaded - removed = 0
```

**Suggested fix.** Pass it to the constructor. `build_pipeline` needs the opening session, so
resolve `assignments.current(factory)` before building and hand
`opening_counters=_durable_counters(factory, opening)` to `build_pipeline`. If the assignment can
only arrive later, add an explicit `CameraPipeline.seed_counters(loaded, removed)` that writes
`self._counters` and refuses after the first frame — then a post-construction assignment is a
method call that either works or raises, not a silent field write. And move the assertion into a
test that renders a frame: the existing `test_the_overlay_starts_from_the_durable_count` compares
frame hashes and would have caught this if it had been driven through the worker's own wiring.

---

### R3-B2 — The cancel-vs-checkpoint race is unchanged: the new guard reads a value taken before the race window

**File:** `backend/app/services/uploads.py:315-333` (guard at `:330-331`),
`backend/app/api/routers/uploads.py:306-316`

**What happens.** The fix is:

```python
with self._factory() as db:
    row = db.get(Upload, upload_id)                     # :316  ← status read here
    if row.status == "CANCELLED":
        raise CancelledUpload("cancelled by the operator")
    ...
    yielding = bool(self._live and self._live.busy())    # :325
    if row.status in ("QUEUED", "PROCESSING", "PREEMPTED"):   # :330  ← same snapshot
        row.status = "PREEMPTED" if yielding else "PROCESSING"
    db.commit()                                          # :332
```

The race R1-M3/R2-M7 described is a cancel that commits **between `:316` and `:332`**, from the
API process. `row.status` at `:330` is the identity-map value loaded at `:316` — the worker never
re-reads — so the guard is comparing the pre-race snapshot and is *always* true whenever `:319`
did not already raise. It is, precisely, dead code with respect to the race it was added for: the
only state it can exclude is one that the `CANCELLED` check three lines above has already
handled.

The write then goes out as `UPDATE uploads SET status=%s, progress=%s, updated_at=now() WHERE
id=%s` with no status predicate and no `FOR UPDATE`, so under READ COMMITTED it overwrites the
committed `CANCELLED` — exactly as in round 1. (It survives only in the case where SQLAlchemy
emits no UPDATE at all because the status is unchanged, i.e. when `yielding` did not flip. On a
busy bay it flips constantly, which is what round 1 said.)

**Why it matters.** `POST /api/uploads/{id}/cancel` has already returned 200 with
`status: "CANCELLED"` and the card has left the queue in the operator's UI. The worker carries on,
finishes, and `run()` writes `COMPLETED` with a fresh UPLOAD session. The operator is told the job
was stopped and gets a completed analysis of footage they decided not to analyse — a session in
History that, per BR-25, may then be used as a correction reference.

**Why the test does not catch it.** `tests/test_uploads.py::TestCancelRace::
test_a_cancel_landing_during_a_checkpoint_is_not_overwritten` commits `CANCELLED` from inside
`iter_frames`, at frame 30 — i.e. between two checkpoints, not inside one. The next `_checkpoint`
therefore reads `CANCELLED` at `:319` and raises. That is the pre-existing check working; the test
passes identically against the unmodified `row.status = "PREEMPTED" if yielding else "PROCESSING"`
line. It asserts the code path that was never broken.

**Evidence.** Landing the cancel in the real window — a `LiveDemand` whose `busy()` commits
`CANCELLED` from a second connection, which is called at `:325`, between the read and the commit:

```
cancel committed during checkpoint call #2
status after the checkpoint finished: PREEMPTED
```

and end to end through `run()`:

```
upload status=COMPLETED progress=1.0 session=1
```

**Suggested fix.** Round 1's suggestion, which has not been applied: make the write conditional
so the database arbitrates —

```python
updated = db.execute(
    update(Upload)
    .where(Upload.id == upload_id, Upload.status.in_(("PROCESSING", "PREEMPTED")))
    .values(status=("PREEMPTED" if yielding else "PROCESSING"), progress=fraction, updated_at=func.now())
).rowcount
db.commit()
if not updated:
    raise CancelledUpload("cancelled by the operator")
```

— or take `with_for_update()` on the read at `:316`. Either way the test must commit the cancel
from a second session *during* `_checkpoint`, not between two of them; hooking `LiveDemand.busy()`
is the cheapest faithful way to do that.

---

### R3-B3 — `has_unverified_gap` can never be true on a shipped install, so the new History flag asserts that every unwatched load was watched

**File:** `backend/app/api/routers/sessions.py:126-143`, against
`backend/app/services/recovery.py:154` and `docker-compose.yml:65-68`

**What happens.** `_unverified_sessions` selects `Gap.status == "UNVERIFIED"`. There are three
gap statuses and only one writer for each:

* `recover_on_start` — the FS-1101 path, which now runs on every session-manager start (round 1's
  B3 fix) — creates the gap with `status="PENDING"` (`recovery.py:154`).
* `catch_up_gap` is the *only* code that ever moves a gap off PENDING: `RECOVERED` at `:340`,
  `UNVERIFIED` via `_mark_unverified` at `:380`.
* `catch_up_gap` and `pending_gaps` have exactly one caller in the whole repository:
  `catchup_worker_main.main()`. That service carries `profiles: ["catchup"]` in compose, so it does
  **not** start with `docker compose up -d`, and `ops/install.md` does not mention the profile at
  all. There is no API endpoint, and `session_manager_main` imports only `recover_on_start`.

So on a documented install every gap is PENDING forever, `_unverified_sessions` returns the empty
set for every page, and `has_unverified_gap` is `False` on every row of History — including the
rows whose counts are missing a blind window.

It gets worse than "the flag never fires", because the two screens now disagree. `SessionDetail.
tsx:193` keys its red band on `gaps.length > 0` regardless of status, so for the *same* session
the detail page says **"Unverified / Missing Video — 1 interruption during this session. Sacks
moved in these windows may not be counted"** while the History row's Flags cell is blank. The
screen operators scan says clean; the screen they would have to open one at a time says
incomplete.

Same root cause, same predicate: `recovery.session_is_unverified()` and `gap_total_seconds()` are
UNVERIFIED-only too, so they are still blind (and still have no caller in `app/`). And because
`_mark_unverified` only runs from `catch_up_gap`, **no MISSING_VIDEO alert is raised on a default
install either** — no review-queue entry, no session note, nothing in `GET /api/alerts`. FS-1103's
"the gap enters the review queue" has no delivery path.

**Why it matters.** BR-19 is "the system never assumes zero movement in a gap", and this is the
list where that promise is kept or broken. A power cut or a `docker compose up -d` during a
loading shift (MIN_GAP_S is 5 s; a redeploy is 10–30 s) leaves a real blind window, and the
History row for that load renders pixel-identical to one that was watched end to end — which is
the exact failure R2-M9 was filed for and this code was written to close. A flag that is always
False is worse than no flag, because its presence in the column is read as "checked, and clean".

**Evidence.** Real recovery against a registered camera, an ACTIVE session and a 40 s downtime
marker:

```
gaps_opened=1 statuses=['PENDING']
_unverified_sessions([1]) = set()      (history flag)
```

and `grep -rn "catch_up_gap\|pending_gaps" backend/app` → `catchup_worker_main.py` only.

**Suggested fix.** Two independent changes, both needed:

1. Treat PENDING as unwatched until something says otherwise. `PENDING` means "we know we were
   blind and have not yet established what happened", which is *more* uncertain than UNVERIFIED,
   not less. Make the predicate `Gap.status != "RECOVERED"` in `_unverified_sessions`,
   `session_is_unverified` and `gap_total_seconds`, so only a successful catch-up clears the flag.
   (The new test `test_a_recovered_gap_does_not_flag_the_row` keeps its meaning; add one for
   PENDING.)
2. Give the PENDING → UNVERIFIED transition a path that runs. Either drop the `catchup` profile so
   the worker always runs (it already no-ops without an analyser, and `_mark_unverified` is the
   correct outcome with no NVR), or call `catch_up_gap` from `session_manager_main` right after
   `recover_on_start`. Without this, no MISSING_VIDEO alert ever reaches the FS-604 queue.

---

### R3-B4 — `reclaim_stale` measures a timestamp the checkpoint does not write, and every reclaim orphans a session with a partial count

**File:** `backend/app/services/uploads.py:114-151`, against `:307-333` and `:241-262`;
`backend/app/models/tables.py:257-263`

Two defects in one mechanism. The second happens on the shipped single-worker configuration, on
the primary path the fix was written for.

**(a) `updated_at` is not written on the documented unknown-frame-count path.** `onupdate=func.
now()` is honoured only when SQLAlchemy actually emits an UPDATE, and it only emits one when a
mapped value changes. In `_checkpoint`:

```python
progress = UploadProgress(upload_id, row.status, done, total_frames or row.total_frames)
fraction = progress.fraction
if fraction is not None:                # :323 — skipped when total_frames is None
    row.progress = fraction
...
if row.status in (...):
    row.status = "PREEMPTED" if yielding else "PROCESSING"   # same value as loaded
```

`UploadProgress.fraction` returns `None` when the container did not report a frame count — the
case the module docstring is explicit about ("the progress stays `None` rather than being
invented"), which `_probe_video` produces as `"frames": frames or None`. With `fraction is None`
and the status unchanged, the row is clean at flush, no UPDATE is issued, and `updated_at` stays
at whatever `claim_next` stamped. The same freeze happens once `min(1.0, done/total)` saturates,
i.e. whenever a container under-reports its length.

So for that class of file the reclaimer's "no progress update for 15 minutes" is measuring "the
worker claimed this 15 minutes ago", and it fires on an upload that is being analysed right now.
With one upload worker the reclaim only runs between jobs, so it cannot hit its own file — but
`uploads.max_concurrent: 3` in `config/config.yaml` invites exactly the second worker that makes
it a double analysis, and `reclaim_stale` takes no lock (no `FOR UPDATE SKIP LOCKED`, unlike
`claim_next`). I verified the whole sequence: reclaim → `claim_next` hands the live row to worker
B → worker A's next checkpoint quietly writes it back to `PROCESSING` (the new guard's status set
*includes* `"QUEUED"`, so the reclaim is silently undone), and nothing on any screen shows that
two workers hold one file.

**(b) Every reclaim orphans the first analysis's session.** `run()` calls `_open_session()`
unconditionally for any non-terminal upload, and a killed worker leaves its previous session row
at `status="PROCESSING"` with whatever it had committed. Nothing finalises it, nothing marks it,
and the docstring's promise — *"A note records that it happened, so a session with two analyses is
explainable"* — is not implemented: `reclaim_stale` writes `row.error` on the **upload** row and
touches no session. History has no default status filter, so both rows appear side by side, both
labelled `upload`, with two different net counts and nothing saying which is authoritative
(`upload.session_id` points at the second, but only the result link uses it). The orphan is also
picked up by `recover_on_start`'s open-session loop on every restart, forever.

**Why it matters.** (b) is the ordinary outcome of the very event FSD §13 describes ("Upload
worker crash mid-file"), on the shipped config. The operator gets a duplicate record of one video
with a partial count presented as a finished session's count, and nothing distinguishes it from
the real one. (a) means the guard against reclaiming live work — the one thing the docstring says
would be catastrophic ("reclaiming a live upload would analyse it twice") — is not actually
guarding on progress at all for a documented class of file.

**Evidence.** (a), with `total_frames=None`:

```
updated_at before 6 checkpoints: 2026-08-14 19:08:01.476768+00:00
updated_at after  6 checkpoints: 2026-08-14 19:08:01.476768+00:00
reclaimed=[4] status=QUEUED error='The worker analysing this file stopped responding; …'
worker B claimed upload 1 (worker A is still analysing it)
after worker A's next checkpoint: status=PROCESSING
```

Positive control, so the scope is exact — with a known frame count `updated_at` *does* move on
every checkpoint: `19:16:03.822541 → .830742 → .834794`.

(b), a worker killed at frame 40 of 100, then the restarted worker's own loop
(`reclaim_stale` → `claim_next` → `run`):

```
UPLOAD sessions for ONE file: [(1, 'PROCESSING', 0), (2, 'COMPLETED', 0)]
upload.session_id points at: 2
session notes explaining the second analysis: []
```

**Suggested fix.** For (a): stop inferring liveness from a column that may not change. Write the
heartbeat explicitly — `row.updated_at = func.now()` (or a dedicated `heartbeat_at`) assigned
unconditionally in `_checkpoint`, which also makes `onupdate` irrelevant and the intent readable.
Add `.with_for_update(skip_locked=True)` to the reclaim select, and drop `"QUEUED"` from the
`_checkpoint` status set so a reclaimed row cannot be silently taken back. For (b): before opening
a new session in `run()`, finalise any earlier UPLOAD session for this upload (`status="FAILED"`,
plus the note the docstring promises) — or reuse it. Either way, one file must not be able to
produce two live-looking session records.

---

## Majors

### R3-M1 — The MISSING_VIDEO record now says the incident started and ended at the moment the blind window *ended*

**File:** `backend/app/services/recovery.py:401-419`, against `alerts.py:144` and `:195`

Closing the alert as it is raised is the right call and does fix R2-M3. But both timestamps are
taken from `end`:

```python
alert_service.open_alert(..., at=end)     # open_alert:144  → started_at = end
alert_service.close_alert(..., at=end)    # close_alert:195 → ended_at = max(end, started_at) = end
```

So a 40-second blind window from 03:00:00 to 03:00:40 is recorded as an incident that started at
03:00:40 and ended at 03:00:40. The message string carries the right window; every structured
field does not. On the FS-604 queue (`Alerts.tsx:241-246`) the reviewer reads *Started 03:00:40 ·
Ended 03:00:40* — a zero-length incident at the one moment there *was* footage. And because no
production `AlertService` has a clip source (round-1 M1, still open), `evidence_asset_id` is
always None, so every MISSING_VIDEO row renders the other branch: *"No evidence clip was saved for
this alert. Check the session's full video for the period around 03:00:40"* (`Alerts.tsx:214`) —
pointing the reviewer at the first second after the gap rather than into it.

There is also a transient: `open_alert` publishes `event="opened"` with `ended_at IS NULL` and
`close_alert` publishes `"closed"` a moment later. A banner refetch landing between the two shows
the red band for one poll interval.

```
the blind window was 03:00:00 -> 03:00:40 (40 s)
alert row: started_at=03:00:40 ended_at=03:00:40
message:   Unverified / Missing Video — 03:00:00 to 03:00:40: no NVR footage
reviewed_at=None (still in the FS-604 queue: correct)
```

Fix: `open_alert(..., at=start)` then `close_alert(..., at=end)`. The row then spans the window it
describes, sorts correctly, and the "check the full video around …" text points at the right
minute. `_find_open` returns nothing at this point (the previous row was just closed), so each gap
still gets its own row — B6's property is preserved.

### R3-M2 — The retuned parity check cannot fail on *extra* detections, so a lost NMS scores 1.000

**File:** `training/export.py:86-111`, `:179`; `backend/tests/test_export_parity.py`

`_agreement` is a one-directional recall over the reference set: `matched / total` where `total`
counts reference boxes only. Nothing penalises candidate boxes that have no reference. So an export
that reproduces every confident box **and** floods duplicates or false positives certifies at
1.000:

```
reference = one sack + one vehicle (what PyTorch is confident about)
  faithful                        -> agreement 1.000  parity_ok=True
  NMS lost: 3 copies of EACH box  -> agreement 1.000  parity_ok=True
  NMS lost: 8 copies of each      -> agreement 1.000  parity_ok=True
  correct boxes + 50 false pos    -> agreement 1.000  parity_ok=True
```

A detector emitting three boxes per sack is the single worst failure this product can have — it
double- and triple-counts every sack — and the check the commit message says has "teeth" against
it does not. `test_an_export_that_lost_its_nms_fails_on_the_missing_ones` claims to cover this and
asserts `0.5`, but it gets `0.5` only because its fixture drops the vehicle
(`duplicated = [[SACK, SACK, SACK, SACK]]` against `[[SACK, VEHICLE]]`). Its docstring —
"Duplicates cannot pad the score: each candidate matches at most once" — is true and irrelevant:
duplicates do not need to pad the score when nothing subtracts for them.

Second hole in the same function: `return (1.0 if total == 0 else matched / total)`. If the sample
frames yield no *confident* detections — plausible for this model, whose sack recall is 0.485 —
the check certifies `parity_ok=True` with `iou_median: null`. `test_an_empty_reference_is_vacuously
_perfect` asserts this and justifies it with "The caller separately refuses to certify with no
sample images, so this cannot become an accidental pass" — but `main()` only checks that image
*files* exist (`:141-144`), never that any detection did. A dead export over 12 real images
certifies clean.

Fix: score both directions — add a false-positive term, e.g. refuse when
`len(candidate_boxes) > (1 + tolerance) * len(reference_boxes)` per frame, or report
precision alongside recall and gate on both. And in `main()`, refuse to certify when
`sum(len(d) for d in confident) == 0`, with the message saying the check could not be performed
rather than that it passed.

### R3-M3 — The parity check never exercises the decoder production uses

**File:** `training/export.py:149-151` against `backend/app/vision/detect.py:256-270`

Both sides of the comparison go through ultralytics: `_detections(model, …)` on `YOLO(best.pt)` and
`_detections(exported, …)` on `YOLO(best.onnx)`. Production does not use ultralytics at all —
`YoloOnnxDetector.detect` runs `onnxruntime.InferenceSession` directly and decodes the raw tensor
with its own `letterbox` + `postprocess_yolo` + `nms`, on a documented assumption about the output
layout (*"`(1, 4 + num_classes, num_anchors)` with xywh in input-space pixels and per-class
scores, no objectness column"*).

So the two failure modes the tests name most prominently — a transposed output and a lost
normalisation — are exactly the ones this check cannot see, because ultralytics' own postprocess
absorbs the layout on both sides while `postprocess_yolo` would not. An export whose graph shape
does not match `postprocess_yolo`'s assumption passes parity at 0.99 and produces garbage boxes in
the product.

Fix: make the candidate side the production decoder. `_detections` for ONNX should construct
`app.vision.detect.YoloOnnxDetector(onnx_path, …)` and read `Detection.bbox`/`class_name`. That is
a handful of lines and it turns the parity check into a statement about the artefact that ships.

### R3-M4 — `register.py` never looks at the export it is registering

**File:** `training/register.py:40`, `:85-101`

`--engine` is inserted verbatim into `model_versions.engine_path`. It is not checked for
existence, and `export.json`/`parity_ok` — the report `export.py` writes two steps earlier and the
whole reason `b3c60f4` exists — is never read. So a model whose export failed the parity check, or
whose path is a typo, or which points at a previous build, registers and activates cleanly, and
`ops/install.md` step 5 reads as if the chain were verified end to end. The failure surfaces later
as a camera worker that cannot construct its detector — recoverable via the heartbeat/OFFLINE
path, but a long way from where the mistake was made.

The docstring's own argument applies to itself: the reason this is a script and not a `psql`
one-liner is that the metrics blob decides whether the banner comes down. The export's fidelity is
the other half of the same claim.

Fix: `if not args.engine.is_file(): return 2`, and read `--export-report`
(default `training/artifacts/export.json`), refusing when `parity_ok` is not true and recording
the parity numbers into `metrics["export"]` so the registered row carries them. Cross-check that
`report["onnx"]` is the file being registered.

### R3-M5 — The re-probe changes the ruler, tells nobody, and does not re-check the calibration against the new size

**File:** `backend/app/api/routers/system.py:208-216`

Re-probing on a `stream_url` change is right and fixes the scaling half of R2-M4. Two things are
missing.

`recalibration_recommended` is written and **read by nothing**:
`grep -rn "recalibration" frontend/src backend/app` returns only the write at `:215`. It is on the
wire (the new test asserts it in the response body) and no screen renders it, `_banners_for` does
not include it, and `/api/health` does not report it. So the case the code was written for —
"repointed at a different stream, the zone still *means* the same thing but the operator should
confirm it against the new view" — produces no prompt anywhere. An operator who repoints camera 1
from bay 1 to bay 2 keeps a zone that covers the same fraction of a completely different scene:
the camera counts the wrong region, the dot stays green, and the only record is a JSONB key nobody
displays. There is also no way to clear it other than saving a new calibration, which is fine —
but nothing ever shows it to be cleared.

Second, the stored calibration is not re-validated against the new frame size. `set_calibration`
refuses a bed band under `MIN_BAND_PX = 40` and a zone under `MIN_ZONE_AREA_PX`; a band of
`0.04` passes at 1080p (43.2 px) and becomes 28.8 px against a 720p re-encode — below the floor
the API itself calls "too thin to contain a sack, so the camera would count nothing", now reached
by a route that does no checking.

Fix: surface the flag — a camera banner (`_banners_for`) plus a badge in Settings/CalibrationEditor
is the natural home, and it is the same mechanism the below-floor badge already uses. And re-run
the `from_normalised` + `MIN_BAND_PX`/`MIN_ZONE_AREA_PX` validation against the new probe in
`update_camera`, escalating from "confirm the zone" to "this calibration is now below the floor" —
which is a fact, not a recommendation.

---

## Minors

1. **`SessionDetail.has_unverified_gap` is never populated.** `get_session` sets `alert_count`,
   `events`, `gaps`, … but not the inherited flag, so the detail payload reports `false` even with
   an UNVERIFIED gap in its own `gaps` list. Verified:
   `list says has_unverified_gap=True / detail says has_unverified_gap=False  gaps=1`. Nothing
   reads it on the detail page today (the band keys on `gaps`), so it is latent — but a field that
   lies is a trap for the next reader.
2. **A reclaimed upload keeps its failure text after it succeeds.** `reclaim_stale` sets
   `row.error` and nothing clears it on requeue or on COMPLETED, and `Uploads.tsx:218` renders any
   non-null `error` in a red critical box. Proven: `status=COMPLETED error='The worker analysing
   this file stopped responding; …'`. Clear it in `claim_next`, or move the fact to a note.
3. **`probe_stream`'s `timeout_s` is declared and never used** (`stream.py:394`); `cv2.
   VideoCapture` blocks on its own internal timeout. `update_camera` is now a second endpoint that
   holds a threadpool worker for that duration. Pre-existing in `create_camera`; new surface here.
4. **`_enforce_storage` refuses with 507 if `media_root` does not exist yet** — `shutil.
   disk_usage` raises `FileNotFoundError` before `_upload_dir` gets a chance to `mkdir`. Verified:
   `507 {'error': "the media directory … cannot be read: [Errno 2] …"}`. The compose bind mount
   creates `/data`, so the shipped stack is unaffected; a bare `uvicorn` dev run is not.
   `root.mkdir(parents=True, exist_ok=True)` before measuring costs nothing.
5. **`_worker_liveness` now builds a Redis client per `/api/cameras` request too**, and Live/Grid
   poll cameras on a timer. Round-2 minor 3, doubled.
6. **`training/dataset/synth/labels/test.cache`** (266 KB binary, ultralytics label cache) is
   committed. It is a build artefact and will conflict on every regeneration.
7. **`STALE_AFTER_S` sits between the `# ── Public API ──` banner and the first method**, so the
   class's one tunable constant is easy to miss when reading top-down. Cosmetic.
8. Round-1 minors 1–7 and round-2 minors 1, 2, 4, 5 are unchanged (upload `progress` 0.0 rather
   than unknown, no ETA while PREEMPTED, the session-detail band firing for RECOVERED gaps, purge
   commit granularity, no STORAGE record at 80%, `catch_up_gap`'s untyped `sink`, supervisor
   backoff never resetting, the nav badge capped at 50, `lag_ms`/`fps` still not live).

---

## What I verified as correct this round — do not re-check

**The unified `final_count` filter (`sessions.py:81-92`).** `net_count` is a real stored column —
`Integer, Computed("loaded_count - removed_count", persisted=True)` (`tables.py:115-117`) — so
`coalesce(corrected_count, net_count)` is ordinary SQL over two persisted columns, not an
expression Postgres has to rebuild. All three comparisons now use it, and the coalesce **survives
the pagination `count()` subquery**: with one corrected session (AI net 9, corrected 12),
`count_min=12&count_max=12` returns `ids=[1] total=1`, i.e. `page.total` and `len(items)` agree.
R1-M7 is properly closed. `count`/`count_min`/`count_max` and the `has_alerts`/
`has_unreviewed_alerts` exists-subqueries compose without interfering.

**MISSING_VIDEO closed-as-raised — everything that depended on it being open.** I chased all four
paths named in the brief. (i) The banner path: `GET /api/alerts?active=true` filters
`ended_at IS NULL`, so the row is correctly out of the strip — R2-M3 is genuinely fixed. (ii) The
FS-604 queue: `unreviewed=true` has no `ended_at` predicate, and `close_alert` leaves
`reviewed_at` untouched, so the row still appears (`reviewed_at=None` confirmed). (iii)
`session_is_unverified` and `gap_total_seconds` read the `gaps` table, not alerts, so they are
unaffected by the alert churn. (iv) The catch-up close at `recovery.py:~350` becomes a no-op
because `_find_open` returns None — it cannot raise or mis-close. And `_find_open` now never folds
a second window into a first, so B6's property holds *without* relying on the pre-open
`close_alert(at=start)` call (which is now always a no-op). The only thing wrong with this change
is the timestamps (R3-M1).

**`_durable_counters` itself (`camera_worker.py:114-129`) — the semantics and the sign are right.**
It reads `loaded_count`/`removed_count`, which is the absolute durable tally, and
`opening_counters` is an absolute *starting point*, not an offset to subtract — confirmed against
`pipeline.py:517`+`:632` (a commit's own `loaded`/`removed` overwrite the seed rather than adding
to it) and against `test_pipeline.py::test_a_commit_makes_the_durable_counters_authoritative`
("The opening value is a starting point, not a running offset"). `(0, 0)` on a missing row is
right, and swallowing the DB error rather than raising is the right trade for a display value. The
factor-of-two error you asked about is not there; only the plumbing is (R3-B1).

**`_enforce_storage` measures the right filesystem.** `_upload_dir` is
`Path(settings.media_root) / "uploads"`, so `shutil.disk_usage(media_root)` measures the volume the
file lands on, on every create path (there is only one — `create_upload`). `GET /api/storage`
(`system.py:557`) measures the *same* `settings.media_root`, so the Settings meter and the
refusal cannot contradict each other — I specifically checked for that, since the docstring warns
the two roots may differ. `OSError → 507` is fail-closed, which is the right direction, and the
message distinguishes "unreadable" from "full". `_enforce_storage` runs before `_enforce_rate`, so
a full disk is refused before any concurrency arithmetic. `ApiError` in `client.ts:213-219`
extracts `detail.error`, so the FS-905 string reaches the operator's screen rather than a bare
"507". R2-M8 is closed.

**The migration `c2d5f88b3a41`.** Applies cleanly against real PostgreSQL (the harness runs
`alembic upgrade head`, so all 853 tests exercise it), `revises` chains correctly from
`b1c4e77a2f18`, the backfill is a no-op given the `server_default` but is harmless and its
reasoning about NULLs is sound, and `downgrade` reverses it. The `onupdate=func.now()` on the
mapped column **is** honoured for ORM writes — positive control above shows `updated_at` advancing
on every checkpoint when the frame count is known — and I confirmed by grep that there is no
Core `update(Upload)` or raw `text("UPDATE uploads …")` anywhere in `app/`, so no upload write
bypasses it. The defect is which writes change a value at all (R3-B4a), not the column.

**`reclaim_stale`'s positive cases.** `COMPLETED`/`FAILED`/`CANCELLED` are never reclaimed however
old; `PREEMPTED` is reclaimed alongside `PROCESSING`, which is right (the worker is dead either
way); the three-stuck-rows case does free `max_concurrent`; and the requeue-not-FAIL choice is the
right one for an intact file. `claim_next`'s `FOR UPDATE SKIP LOCKED` is untouched and still
correct. The reclaim publishes to `ws:uploads` after the commit, outside the session.

**`list_cameras`'s no-worker override (`system.py:129-146`).** It uses the identical predicate and
key format as `health()` — `_worker_liveness(settings, ids)` then
`workers.get(f"camera-worker:{id}")` — so `/api/cameras` and `/api/health` cannot disagree about
a dead worker, which is exactly what R2-M1 was. An unreachable Redis reports every camera OFFLINE
rather than OK, which is the safe direction and matches `heartbeat.check`'s documented rule.

**`update_camera`'s re-probe gating.** It fires only on an actual *change*
(`body.stream_url != row.stream_url`), so a repeated PUT of the same URL does not re-probe; a
rename never touches the stream (verified against the new test's `refuse` probe); a failed probe is
a 422 and `row.stream_url` keeps its old value — the write is refused as a unit, so there is no
half-updated camera pointing at a dead URL with a fresh probe. `row.probe` and `row.below_floor`
are updated together, and `set_calibration`/`camera_worker._calibration` read the same keys, so the
API and the worker still cannot diverge from each other.

**`_iou` (`training/export.py:71-83`).** Correct on every case the tests name and I re-derived
them independently: different classes → 0.0 (a sack read as a vehicle is not the same detection),
disjoint → 0.0, edge-touching → 0.0 (no off-by-one), a degenerate zero-area box → 0.0 with no
division by zero, half overlap → 5000/15000. `MIN_IOU = 0.7` / `MIN_AGREEMENT = 0.95` are pinned
by a test so a "make it pass" retune is a visible diff, and the greedy `del remaining[index]`
genuinely prevents one candidate matching two references. `strict=True` on the zip does raise on
mismatched frame counts. The *reasoning* in the `MIN_IOU` docstring for abandoning the fixed
6-pixel tolerance is right and the shift-relative-to-box tests demonstrate it. The gaps are
one-directionality and the vacuous pass (R3-M2), not the matcher.

**The Alerts partial-clip caveat and the History flag rendering.** `Alerts.tsx:219-231` renders
"Partial evidence — only N%" above the player, on the queue-working screen, which is what R2-M5
asked for; the round-2 finding is closed. `History.tsx:294-302` renders the red
"unverified / missing video" span above "pre-existing sacks" in the existing Flags cell, and both
flags can show together (the earlier ternary could only show one). Given a `true` flag the
rendering is correct — the defect is upstream (R3-B3).

**Round-2 blockers, spot-checked while reading the surrounding code:** `_publish_observation` now
derives `inside` from `sack.zones` excluding `LOADING_ZONE_KEY` (R2-B1); `assignments.current
(factory)` seeds the gate before the first frame (R2-B2); `commits_events` is a property and
`TestGateReportsCommitState` asserts both directions (R2-B3); `SessionManager._adopt_open_session`
calls `store.load_area` (R2-B4); `STATUS_FROM_ALERT` maps only `CAMERA_OFFLINE`/`POOR_VIEW` and
`clear_status` exists (R2-B5); `MIN_BAND_PX = 40.0` is enforced in `set_calibration` (R2-B6).

**Toolchain, as claimed.** 853 backend tests pass against real PostgreSQL, 32 frontend tests pass,
`npx tsc --noEmit` is clean (so `AlertRow.extra` is properly typed), `python3 -m mypy app` reports
"no issues found in 48 source files", `python3 -m ruff check app ../training` passes.
