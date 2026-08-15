# SAC-13 review — round 1

Reviewer: independent review agent (did not author this code)
Branch: `feature/SAC-13` · HEAD `c6803ad`
Baseline at review time: **765 backend tests + 30 frontend tests, all green.**

Scope:
`backend/app/services/{alerts,retention,uploads,recovery,session_manager}.py`,
`backend/app/services/{upload_worker_main,catchup_worker_main,retention_worker_main,session_manager_main}.py`,
`backend/app/api/routers/{uploads,sessions,system}.py`, `backend/app/api/deps.py`,
`backend/app/schemas/api.py`, `backend/alembic/versions/b1c4e77a2f18_*.py`,
`frontend/src/**` (App, LiveContext, useFetch, Live, SessionDetail, History, Alerts, Uploads,
CameraTile, CalibrationEditor, client.ts), plus `docker-compose.yml`, `docs/fsd.md`,
`docs/tdd.md`, `docs/ux-design.md`, `docs/release-notes.md`, `programs/sack-detection/brd.md`
for the requirements each claim cites.

**Verdict: BLOCK.**

Six findings are ship-stopping, and they share one shape: the system runs, logs nothing
alarming, reports itself healthy, and produces a count that is zero, incomplete, or missing its
caveat. Two of them mean the shipped stack cannot count at all. Every blocker below is
reproduced by a failing test or an exact trace with concrete values; nothing here is
speculation. The proof files are at
`/tmp/claude-0/-home-user-SackDetection/a16c4ffb-7948-536b-a2a2-87426011143a/scratchpad/SAC-13-proof-backend.py`
and `.../SAC-13-proof-frontend.tsx` — drop them into `backend/tests/` and
`frontend/src/__tests__/` to re-run. They were removed from the working tree; the repo is
clean and both suites are green as found.

---

## Blockers

### B1 — Every uploaded video counts zero, and the result is reported COMPLETED

**File:** `backend/app/services/upload_worker_main.py:108-110` (and
`backend/app/vision/geometry.py:99-113`)

**What happens.** `build_pipeline_factory` constructs the analysis pipeline with

```python
calibration=Calibration(loading_zone=[], bed_band=(0.35, 0.95)),
```

`bed_band` is written as if it were a fraction of frame height. It is not. `geometry.py`'s
module docstring says *"Pure functions over pixel coordinates"*, and `interior_zone` intersects
the vehicle bbox directly with the band:

```python
zy1, zy2 = max(y1, band_y1), min(y2, band_y2)
```

For a truck at pixels `(600, 400, 1500, 900)` in a 1080p frame this gives
`zy1 = max(400, 0.35) = 400`, `zy2 = min(900, 0.95) = 0.95` → `Box(645.0, 400.0, 1455.0, 0.95)`,
`is_degenerate() == True`. `CameraPipeline._with_zones` then sets that vehicle's membership flag
to `False` for every sack on every frame, so no track ever reaches INSIDE_PENDING and the FSM
emits nothing. The upload still finishes: `UploadRunner.run` calls
`_finish_session(status="COMPLETED")`, sets `progress = 1.0`, and the Uploads screen renders a
green COMPLETED card with an "open results" link to a session whose net is 0.

The upload-worker is a *real* compose service (not a stub), so this is the one counting path
that actually executes in the shipped stack — and it counts nothing.

`build_pipeline_factory` has no test at all: `tests/test_uploads.py` drives `UploadRunner`
through a `FakePipeline` (line 77) and never constructs the real one, which is why 765 green
tests do not touch this.

**Why it matters.** FS-804 promises the *identical* pipeline. An operator uploads footage of a
disputed load to check a live count, gets "COMPLETED · net 0", and concludes the truck was
never loaded. Nothing on any screen says the analysis was blind.

**Evidence** (`test_upload_pipeline_calibration_counts_nothing`): the `CLEAN_LOAD` fixture run
through the real `CameraPipeline` twice, changing only the calibration.

```
upload-worker calibration: frames=36 events=[]
pixel calibration:         frames=36 events=['LOAD']
```

**Suggested fix.** Derive the band in pixels from the probed frame height
(`bed_band=(0.35 * height, 0.95 * height)`), or make the units explicit throughout — a
`NormalisedBand`/`PixelBand` distinction rather than a bare tuple. Then add a test that runs
`build_pipeline_factory`'s own output over a fixture video and asserts the event sequence, not a
`FakePipeline`. See also B4: the same unit confusion exists on the live path.

---

### B2 — The session-manager loop this PR delivers is unreachable; the deployed stack has no live counting and reports every camera OK

**File:** `backend/app/services/session_manager_main.py:1-4`,
`backend/app/vision/camera_supervisor.py:7-10`, `docker-compose.yml:60-70`

**What happens.** `docker-compose.yml` starts the session-manager as
`python -m app.services.session_manager_main`. That module is, in its entirety:

```python
from app.services._stub import run_stub

if __name__ == "__main__":
    run_stub("session-manager", replaced_by="SAC-13")
```

`run_stub` is an idle loop that logs `stub_idle, implemented=False` once a minute.
`camera_supervisor` is the same (`replaced_by="SAC-12"`). Neither file has been touched since
the SAC-7 scaffold commit `35880ef`.

The `SessionManager` class added by this PR is never constructed outside tests. It also has no
run loop to construct: it exposes `observe`, `tick`, `tick_all` and nothing that subscribes to
anything. `OBSERVATION_CHANNEL = "obs:area:{area_id}"` (line 46) is defined and referenced
nowhere else in the repository — no publisher, no subscriber. The only production code that
instantiates `CameraPipeline` is `upload_worker_main.py`.

Consequences on a `docker compose up -d` install:

* no camera worker decodes a live frame, so no live count is ever committed;
* no session is auto-created (FS-402), so the Live screen shows "No vehicle is being loaded
  right now" forever;
* **nothing in `app/` ever writes `Camera.status`.** `create_camera` sets `status="OK"` after a
  successful probe (`system.py:146`) and `update_camera` never changes it. So
  `GET /api/health` returns every camera as `OK`, `_banners_for()` returns `[]`, and the
  dashboard shows green dots and no banner while nothing is watching anything.

`docs/release-notes.md` states the opposite in three places: "the whole thing runs from one
`docker compose up`", "Live counting per loading bay", "Automatic session lifecycle — a truck
arriving and being loaded opens a session". The stub disclosure is not in the TDD §2.2 deviation
register or the release notes' "what is deliberately not built" table.

**Why it matters.** This is the archetype the review lens names: it runs, it reports healthy,
and it counts nothing. A pilot site would install this, see green status dots, and get zero
sessions with no error to escalate.

**Evidence.** Trace above; each step is a file:line, and
`grep -rn "SessionManager\|obs:area" backend/app` returns only `session_manager.py` itself and
its tests.

**Suggested fix.** Either (a) write the real `session_manager_main` — a Redis subscribe loop
over `obs:area:*` plus a `TICK_INTERVAL_S` timer calling `tick_all`, and the matching publisher
in the camera worker — or (b) if the wiring is genuinely deferred, say so where a reader will
find it: the TDD §2.2 register, the release-notes "not built" table, and a
`workers_implemented` / heartbeat field on `GET /api/health` so the dashboard cannot show green
for a service that is an idle loop.

---

### B3 — Restart recovery can never open a gap: nothing writes `last_frame_ts`, and the worker that would read it does not start

**File:** `backend/app/services/recovery.py:180-192`, `catchup_worker_main.py:66`,
`docker-compose.yml:78-81`

**What happens.** `recover_on_start` derives each camera's downtime window from
`system_state['last_frame_ts:<camera_id>']`, and `_last_frame_ts`'s comment says it is *"Stored
as an epoch float by the pipeline's persist_last_frame_ts hook."*

There is no such hook. `grep -rn "last_frame_ts" backend/app` finds the key definition, the
reader, and an *in-memory* `CameraHealth.last_frame_ts` attribute in `stream.py:53` that is
never persisted. Nothing writes that `system_state` row. So `_last_frame_ts` returns `None` for
every camera, the loop `continue`s, and `gaps_opened` is always 0 — a `RecoveryReport` with
`downtime_start=None` that reads like a clean restart.

Second, independent failure on the same requirement: `recover_on_start` is called from exactly
one place, `catchup_worker_main.main()`, and that service carries
`profiles: ["catchup"]` in compose — it does **not** start with `docker compose up -d`. So on a
default install, restart recovery never executes at all: counters are never recomputed from the
event log (FS-1101 step 2), no restart marker is written, no gap row is created.

**Why it matters.** BR-19 — *"the system never assumes zero movement in a gap"* — is the
governing rule of this module, quoted in its first line. As built, a power cut mid-load is
followed by a resume with the counter columns intact, no gap, no `MISSING_VIDEO`, no red band on
the session, and no entry in the review queue. The count silently omits whatever moved while the
process was dead, and looks exactly like a count that did not. `docs/release-notes.md` claims
"Crash recovery | Counts rebuilt from the durable event log; the blind window recorded, marked
and alerted."

**Evidence** (`test_restart_after_a_crash_opens_a_gap`), with a registered camera and an ACTIVE
session:

```
system_state[last_frame_ts:1] = None
gaps for camera 1: before=0 after=0 report.gaps_opened=0 downtime_start=None
```

**Suggested fix.** Persist `last_frame_ts:<camera_id>` once a second from the frame loop (TDD §7
step 1 already specifies this), and call `recover_on_start` from a service that always runs —
the API's startup hook or the session-manager — rather than from the on-demand catchup profile.
Add a test that kills and restarts against a real database and asserts a `gaps` row exists.

---

### B4 — Saving a calibration through the editor makes that camera blind, and the API accepts it

**File:** `frontend/src/components/CalibrationEditor.tsx:44-51`,
`backend/app/api/routers/system.py:186-218`

**What happens.** The editor computes points as
`(clientX - box.left) / box.width` — normalised 0–1, and its docstring says so explicitly:
*"in normalised coordinates (0–1), so a saved zone survives a resolution change on the
encoder."* `api.setCalibration` posts them unchanged.

The pipeline reads the same field as pixels. `geometry.py:206` — *"`loading_zone` is in
pixels"*; `tests/fixtures/scenarios.py:30-31` uses `BED_BAND = (100.0, 190.0)` and a
`LOADING_ZONE` spanning 10–315 px; `tests/test_api.py:374` posts `bed_band {y1: 20, y2: 80}`.

`PUT /api/cameras/{id}/calibration` validates by constructing `Calibration(...)`, which checks
only "≥3 vertices" and "y2 > y1". Normalised values pass both. The zone is stored verbatim.

A camera calibrated by an operator therefore has a loading-zone polygon 0.9 px wide by 0.65 px
tall in the top-left corner and a bed band 0.2 px tall. `Calibration.contains()` returns False
for every detection; `interior_zone` is degenerate for every vehicle. The camera counts zero and
raises nothing — precisely the failure the editor's own docstring says it exists to prevent
("a calibration that would make the camera count nothing cannot be saved").

**Why it matters.** Calibrating every camera is item 5 on the G7 handover checklist. Following
the documented bring-up procedure is what breaks counting, and the symptom is a silent zero on a
camera whose status dot is green.

**Evidence** (`test_editor_normalised_calibration_is_stored_and_makes_the_camera_blind`),
posting exactly what the editor sends:

```
PUT /calibration -> 200
calibration.contains((900.0, 700.0, 1000.0, 800.0)) -> False
```

**Suggested fix.** Pick one coordinate space and enforce it at the boundary. Normalised is the
better choice (it survives an encoder resolution change, as the editor argues) — then convert to
pixels once, where the frame size is known, and state the unit in `CalibrationIn`. Whichever is
chosen, `Calibration.validate()` should reject the other: a zone whose total area is under a few
hundred px², or whose every coordinate is ≤ 1.0 on a 1080p camera, is not a calibration an
operator drew.

---

### B5 — Marking an alert reviewed removes its banner while the condition is still happening

**File:** `frontend/src/App.tsx:44` and `:61-69`; `backend/app/api/routers/system.py:239-261`

**What happens.** The global banner strip is fed by

```js
const active = useFetch(() => api.alerts({ unreviewed: true, limit: 50 }), [resyncKey])
const banners = (active.data ?? []).filter((alert) => alert.ended_at === null)...
```

The `ended_at === null` filter is right — that is "the condition is still open". The
`unreviewed: true` request is not: the server drops every row with `reviewed_at IS NOT NULL`
before the filter ever sees it. `POST /api/alerts/{id}/review` sets `reviewed_at` and
deliberately does not touch `ended_at` (correctly — `alerts.py` documents that a condition
ending and a person having looked at it are different facts).

So: camera 2 drops → `CAMERA_OFFLINE` opens → the red banner **"Camera Offline — Sack Count May
Be Incomplete"** appears on every screen. The operator opens the review queue and clicks "Mark
reviewed" — a normal, encouraged action; FS-604's queue is meant to be worked. On the next
refetch (the 30 s poll, a socket reconnect, or the `alert` push that the review itself triggers)
the banner vanishes. The camera is still offline. The counts on screen are still incomplete.

`GET /api/alerts` has no filter for "still open", so the shell cannot ask the right question
even if it wanted to — there is only `unreviewed`. `AlertService.active()` implements exactly
the right query (`ended_at IS NULL`, no review predicate) and is not exposed by any endpoint.

UX §3 and FS-602 are explicit: *"banners clear on condition end, records persist."*

**Why it matters.** This is a caveat disappearing from a count while the thing it warns about is
still true — and it disappears as a direct result of the operator doing the right thing. It also
removes the nav badge, so nothing remains on screen to say the bay is unwatched.

**Evidence** (frontend proof, `B3 — the banner strip is driven by review state`): render `App`
with one open, unreviewed `CAMERA_OFFLINE`; assert the banner; set `reviewed_at` while leaving
`ended_at` null; emit an `alert` push; wait for the refetch to land; the banner is gone.

```
FAIL  keeps the red offline banner up while the camera is still offline
  expect(screen.queryByText(/Camera Offline/)).toBeInTheDocument()
  Received has value: null
```

**Suggested fix.** Add `active: bool` (i.e. `ended_at IS NULL`) to `GET /api/alerts` and have
the shell fetch `api.alerts({ active: true })` for the banner strip, keeping
`api.alerts({ unreviewed: true })` for the nav badge. They answer different questions and must
not share a request.

---

### B6 — Only the first missing-video window per session/camera ever produces an alert

**File:** `backend/app/services/alerts.py:203-220`, `recovery.py:392-402`

**What happens.** `open_alert` folds a repeat report into the row already open for that
condition, keyed on `(code, session_id, camera_id)` with `ended_at IS NULL`. That is right for
`CAMERA_OFFLINE` and `POOR_VIEW`, which get closed when the condition ends, so the next outage
opens a new row — the module docstring's stated design.

`MISSING_VIDEO` is the exception: `_mark_unverified` opens it and **nothing ever closes it**
except a successful catch-up for the same session and camera (`recovery.py:350`), which cannot
happen while no NVR is integrated. The row therefore stays open forever, and every later
unverified window for that camera and session is swallowed: `_find_open` returns the existing
row, `open_alert` returns early before `log.info("alert_opened")` and before `_publish`, so
there is no new alert row, no WebSocket push, and no new entry in the review queue. The message
on the surviving row still names the *first* window's times.

It gets worse once the operator works the queue: `_find_open` does not consider `reviewed_at`,
so after the first alert is marked reviewed, subsequent gaps are folded into a row that is
already out of the unreviewed queue. Two unwatched windows, zero unreviewed alerts.

FS-1103 requires that *the gap* — each gap — "enters the review queue".

**Why it matters.** The review queue is the operator's list of things that might have made a
count wrong. A session interrupted three times shows one alert for the first interruption, and
after review, none. The gap rows and session notes do record all three, but nothing routes the
2nd and 3rd anywhere a person looks.

**Evidence** (`test_second_missing_video_episode_is_swallowed`): two PENDING gaps on one
session/camera, both resolved UNVERIFIED, the first marked reviewed in between.

```
MISSING_VIDEO rows for session 1: 1
unreviewed rows (what the FS-604 queue shows): 0
  id=1 started=2026-08-14 10:00:40+00:00 ended=None reviewed=2026-08-14 17:35:23
      msg=Unverified / Missing Video — 10:00:00 to 10:00:40: the NVR has no foot…
```

The second window (11:00:00–11:00:40) has no alert at all.

**Suggested fix.** `MISSING_VIDEO` is a point-in-time finding about a closed window, not an
ongoing condition — raise it the way `raise_uncertainty` raises its codes (open then close
immediately at `end`), so each gap gets its own row. Independently, `_find_open` should exclude
reviewed rows, or `open_alert` should reopen when the existing row has been reviewed; a
reviewed alert must not be able to absorb a new occurrence.

---

## Majors

### M1 — The evidence caveat the new migration exists for never reaches the reviewer

**File:** `backend/app/schemas/api.py:121-131`, `backend/app/services/alerts.py:231-232`

`b1c4e77a2f18` adds `alerts.extra` and justifies it at length: *"A reviewer opening a
40%-covered clip and seeing no sack cross concludes the count was wrong — when in fact the
frames that show it were never recorded. That distinction has to survive on the record the
reviewer is looking at."* `attach_evidence` duly writes `{"clip": "partial", "clip_coverage":
0.4}`.

`AlertOut` has no `extra` field, so neither `GET /api/sessions/{id}` nor `GET /api/alerts`
returns it, and `Alerts.tsx` renders a partial clip as a plain `<video>` with no caveat. Proven
by `test_partial_clip_caveat_is_not_in_any_api_response` — the payload is
`{id, session_id, camera_id, code, severity, message, started_at, ended_at, evidence_asset_id,
reviewed_at}` and nothing else.

Two related defects in the same path:

* `attach_evidence` returns `None` immediately when `self._clips is None or self._media_root is
  None` (line 231), *before* any `_note_evidence` call — so the absence is silent, contradicting
  the module docstring's "Evidence is best-effort but **never silently absent**". Proven by
  `test_unconfigured_clip_source_records_nothing`: `evidence_asset_id=None extra=None`.
* Neither production `AlertService` is given a `clip_source`
  (`catchup_worker_main.py:62`, `retention_worker_main.py:27`), so no alert in the shipped build
  ever gets a clip — while `docs/release-notes.md` promises "each an incident with a start and
  end and a 20-second clip".

Fix: add `extra` to `AlertOut`; render "partial clip — 40% of the requested window" next to the
player; and move the unconfigured-source early return below a `_note_evidence({"clip":
"unconfigured"})`.

### M2 — An upload the worker died on stays PROCESSING forever and wedges the queue

**File:** `backend/app/services/uploads.py:109-130`

FSD §13: *"Upload worker crash mid-file | File returns to QUEUED once; second failure → FAILED."*
Nothing implements this. `claim_next` flips QUEUED → PROCESSING and selects only
`status == "QUEUED"`, so a row left PROCESSING by a killed worker is invisible to every future
claim: never retried, never marked FAILED, no error text. The Uploads screen shows a PROCESSING
card with a bar that never moves.

It also blocks the feature: `_enforce_rate` counts `("QUEUED","PROCESSING","PREEMPTED")` against
`max_concurrent`, so enough abandoned rows permanently 429 every new upload with "Too many
uploads are already being processed."

Proven by `test_crashed_upload_is_never_requeued_or_failed`:
`after the worker died: status=PROCESSING progress=0.0 error=None`.

Fix: a claim heartbeat (`claimed_at`/`heartbeat_at` column) plus a reaper that returns stale
PROCESSING rows to QUEUED once and FAILs them the second time, with the retry count on the row.

### M3 — A cancel that lands during a checkpoint is silently overwritten

**File:** `backend/app/services/uploads.py:271-284`

`_checkpoint` does an unlocked read-modify-write: `db.get(Upload, ...)`, then
`row.status = "PREEMPTED" if yielding else "PROCESSING"`, then commit. `POST
/uploads/{id}/cancel` commits `CANCELLED` from the API process with no coordination. Under READ
COMMITTED the worker's UPDATE simply overwrites it whenever the status is genuinely changing
(PROCESSING↔PREEMPTED, i.e. every time live-camera demand flips — which on a busy bay is
often). The API has already returned 200 CANCELLED to the operator; the worker carries on and
finishes, producing an UPLOAD session for a job the operator was told was cancelled.

Proven by `test_cancel_is_lost_if_it_lands_during_a_checkpoint`: `resulting status=PREEMPTED`.

Fix: `with_for_update()` on the checkpoint read, or make the write conditional —
`UPDATE uploads SET status=:s, progress=:p WHERE id=:id AND status IN ('PROCESSING','PREEMPTED')`
— and treat 0 rows updated as a cancel.

### M4 — FS-905's 95% stop for uploads is computed and then discarded

**File:** `backend/app/services/retention.py:66-73`, `backend/app/api/routers/uploads.py:77-81`

`GuardVerdict.stop_recording` / `stop_uploads` have no reader anywhere in `backend/app` or
`frontend/src` (verified by grep). `create_upload` calls only `_enforce_rate`, which checks
concurrency and hourly count — never disk. So at 99% full the API happily accepts another 2 GiB
file. FS-905 requires "at 95% new full-session recording and upload acceptance stop with
explicit messages while counting always continues", and the error matrix names the exact
operator-facing behaviour.

Fix: call `storage_verdict(settings.storage.root, ...)` at the top of `create_upload` and
refuse with 507 + the guard's message when `stop_uploads`.

### M5 — A history row for an unwatched session looks identical to a clean one

**File:** `backend/app/schemas/api.py:152-174`, `frontend/src/pages/History.tsx:294-296`

FS-1103: *"the session **and history row** carry the red 'Unverified / Missing Video' mark."*
UX §4.4 lists `flags (missing-video, below-floor)` as a column. `SessionSummary` carries no gap
or unverified field, and the History "Flags" cell renders only
`session.preexisting_sacks ? 'pre-existing sacks' : ''`. `recovery.session_is_unverified()` and
`recovery.gap_total_seconds()` — which compute exactly this, including correct overlap merging —
have no caller in production code.

An operator scanning History for the day's loads sees a clean net for a session that was blind
for 40 seconds; they have to open each row to find out. Fix: add `unverified: bool` and
`unverified_seconds: float` to `SessionSummary`, populated by the existing helpers, and render
the red flag in the column that already exists for it.

### M6 — The degraded camera tile labels an empty box "last frame · frozen 10:32:11"

**File:** `frontend/src/components/CameraTile.tsx:80-104`

The comment claims *"No src: the last frame the browser decoded stays on screen, which is
exactly the 'frozen last frame' the spec asks for."* The code does not drop the `src` — it
swaps the `<img>` for a `<div>`, so React unmounts the element and the decoded frame goes with
it. The operator gets an empty slate rectangle captioned "last frame" and stamped
"frozen 10:32:11". UX §4.2 asks for banner text *over a frozen last frame*.

The existing test (`dashboard.test.tsx:371`) asserts only that the *text* `/^frozen /` appears —
the label, not the picture — so it passes on a blank tile. Proven by the frontend proof: after
the OK→OFFLINE transition, `queryByAltText('Annotated stream from Bay 1 north')` is `null`.

Fix: keep the `<img>` mounted and clear only its `src` (or freeze it to a captured
canvas/`<img>` snapshot), and assert in the test that the image element survives the transition.
A caption that asserts a frame exists when none does is worse than "no picture available",
which the component already handles correctly for the never-live case.

### M7 — "Final count" means two different things in the same filter bar

**File:** `backend/app/api/routers/sessions.py:81-92`

`count` (exact) compares `coalesce(corrected_count, net_count)` — deliberately, and the comment
explains why. `count_min`/`count_max` compare bare `net_count`. So a session with AI net 100
corrected to 200 is found by "exact 200" and missed by "range 150–250", on the same screen, from
the same requirement (FS-706 "final count (exact/range)").

Proven by `test_count_range_filter_ignores_corrections`:
`exact count=200 -> [4]`, `range 150..250 -> []`.

Fix: use `coalesce(corrected_count, net_count)` for all three.

---

## Minors

1. **Upload progress is `0.0`, not "unknown", when the frame count is unavailable.**
   `uploads.py` docstring: *"the progress stays `None` rather than being invented … a fabricated
   80% that sits still for ten minutes is worse than an honest 'unknown'."* `UploadProgress.
   fraction` does return `None`, but `_checkpoint` then only assigns `row.progress` when it is
   not None, and the column is `NOT NULL DEFAULT 0`. `UploadOut.progress` is a non-optional
   float, so the API sends `0.0` and `Uploads.tsx:178` renders a bar pinned at 0% for the whole
   run. Make `UploadOut.progress` `float | None` and have the card show "progress unknown".
2. **No ETA while preempted.** `_with_eta` computes an ETA only for `status == "PROCESSING"`,
   but the worker sets `PREEMPTED` whenever live cameras are busy — the exact state in which an
   operator most wants an ETA. FS-803 lists ETA against the row, not against a status.
3. **The session-detail red band fires for RECOVERED gaps.** `SessionDetail.tsx:193` keys the
   "Unverified / Missing Video … may not be counted" band on `gaps.length > 0` regardless of
   status. A successfully recovered window is not unverified. Over-warning, but it trains
   operators to ignore the band that matters. Key it on `gaps.some(g => g.status !== 'RECOVERED')`.
4. **`GET /health.lag_ms` is never populated** — the field is in the schema and TDD §6 and is
   always `null`, and `fps` comes from the registration probe rather than a live measurement, so
   the Settings health panel cannot show what NFR-102/105 are judged on.
5. **`purge_expired` unlinks files across the whole batch but commits once at the end**
   (`retention.py:100-147`). A kill mid-loop leaves files gone and rows present;
   `GET /api/media/{id}` then 410s and `Alerts.tsx` shows a `<video>` that fails to load rather
   than "no evidence clip was saved". Commit per deletion, or delete the row before the file.
6. **80% raises no STORAGE record.** FS-905 says "at 80% a STORAGE warning"; `run_once` opens an
   alert only at ALERT/STOP. The code documents this as deliberate (a permanent banner at 81%
   trains operators to ignore banners) and the Settings meter does show it — but the *record*
   that the threshold was crossed is also absent, so the trail is missing, not just the banner.
   Consider an `info`-severity row with `ended_at` set, which is not a banner but is a record.
7. **`catch_up_gap`'s `sink` parameter is untyped and unused on every failure path**, so
   `catchup_worker_main` passing a real `EventCommitter` while `analyser=None` reads as if
   committing were possible. Harmless today; a type annotation would say so.

---

## Possible (could not prove)

* **Duplicate alert episodes under two writers.** `open_alert` does check-then-insert with no
  unique index and no lock, so two processes reporting the same condition in the same instant
  can create two open rows for one episode, and `close_alert` would then close only the newest
  (`_find_open` orders by `started_at DESC`), leaving one open forever — a banner that never
  clears. I could not construct this against the current build because only one writer per
  condition exists today (the camera workers that would be the second writer are stubs, B2). A
  partial unique index on `(code, camera_id, session_id) WHERE ended_at IS NULL` would close it
  cheaply.
* **`_open_session_for_area` picks an arbitrary session.** The query has no `ORDER BY`, so with
  two open sessions in one area (which `POST /sessions/start` prevents but the auto path may
  not) the gap attaches to whichever row Postgres returns first. Not reachable through any path
  I could exercise.

---

## What I verified as correct — do not re-check these

* **`is_bring_up` (`deps.py:55-89`).** The priority order is right and matters: a recorded
  verdict beats good numbers, `dataset_is_synthetic` and a `synth`-named dataset both block, and
  anything unmeasured returns True. I checked it against the actual producer —
  `training/evaluate.py:80` writes `"BRING_UP" if synthetic else ("PASS" if meets_floor else
  "FAIL")` — so there is no path by which a synthetic model clears the banner. `list_models`
  computes `validated` from the same function, so the table and the banner cannot disagree.
* **`POST /sessions/{id}/corrections` (`sessions.py:190-213`).** Writes `corrected_count` (the
  real column, not the schema's `corrected_net` alias), appends a `Correction` row, and never
  touches `loaded_count`/`removed_count`. The alias on `SessionSummary` is wired correctly with
  `validation_alias`. This is the class of bug the brief warned about and it is genuinely fixed
  here, at the database level.
* **The migration `b1c4e77a2f18`.** Applies cleanly (the test harness runs `alembic upgrade
  head` against a real PostgreSQL, so every one of the 765 tests exercises it), `downgrade`
  reverses both columns and both constraints, and `ON DELETE SET NULL` on both FKs is the right
  choice — I confirmed a clip purge does not cascade an alert away, and that `purge_expired`'s
  `db.delete(asset)` therefore cannot fail on the constraint. Only the API exposure of `extra` is
  missing (M1); the schema work itself is sound.
* **`count_events` dedup.** `postgresql_nulls_not_distinct=True` on
  `(session_id, camera_id, track_id, type)` is correct and load-bearing — plain SQL UNIQUE would
  have disabled dedup for exactly the NULL-camera upload/catch-up rows where replays happen.
* **`catch_up_gap`'s window clamp** (`recovery.py:326-335`) and `_inside`'s naive-datetime
  coercion. The reasoning in the docstring is right: overlap frames get new track ids, so the
  UNIQUE constraint does not help and the clamp is the only thing preventing double counts.
* **`gap_total_seconds`** merges overlapping windows correctly (sorted sweep, `max` on the end).
  Unused (M5) but not wrong.
* **`purge_expired`'s whitelist.** `PROTECTED_KINDS` ∪ "not in `EXPIRABLE_KINDS`" is a genuine
  whitelist; a stray `retention_until` on an `IMAGE_FIRST` or `UPLOAD_SRC` is counted and skipped
  rather than honoured. `run_once` purges before measuring, per FS-905.
* **`GuardVerdict` has no `stop_counting` field** and the STOP message says "Counting
  continues." Counting genuinely cannot be stopped by this module. (Its verdict just is not
  consumed — M4.)
* **`_resolved_path` (`system.py:283-294`)** resolves under the media root and refuses anything
  outside it; media is reachable by id only. `DELETABLE_KINDS` correctly excludes `CLIP`, so
  evidence for an alert cannot be deleted through the API.
* **The 2 GiB upload cap** is enforced on bytes actually received, chunk by chunk, with the
  partial file unlinked on abort — not on Content-Length. `_probe_video` distinguishes "no video
  stream" (opens, zero dimensions) from "corrupt or unreadable" (won't open or won't decode)
  with the exact FS-802 strings, and an unknown codec string is accepted rather than refused,
  which is the right trade.
* **`claim_next`'s `FOR UPDATE SKIP LOCKED`** does prevent two workers claiming one file. (The
  gap is the *crashed* worker, M2, not the concurrent one.)
* **`useFetch`** keeps stale data on a failed refetch and guards against out-of-order responses
  with a monotonic sequence — both correct, and `Live`, `History`, `Alerts` and `Uploads` all
  render the `ErrorNote` beside the stale data rather than swallowing it.
* **`LiveContext`** defaults `bringUp` to `true` before the server answers, re-reads it from
  every `hello`, and bumps `resyncKey` on each connect; `StaleBadge` is rendered on every Live
  session card and in the shell. The staleness story is honest.
* **`alerts._find_open`** uses `is_(None)` and explicit `is None` comparisons rather than
  truthiness, so `camera_id = 0` cannot be read as "unset" and two cameras' outages cannot merge.
* **`session_manager.parse_observation`** returns `None` on malformed input rather than raising,
  and `_sighting` refuses to fabricate a `VehicleSignature` when the payload has none — both
  right. The `SessionManager` class itself is well-factored; the problem is that nothing runs it
  (B2).

---

## Author response — round 1 (all six blockers accepted)

Every blocker was reproducible and every one was real. No pushback on any finding.
Two of them (B1, B4) shared a root cause the review identified correctly: nothing in
the system declared whether a calibration was in pixels or normalised 0–1.

| # | Fix | Commit |
|---|---|---|
| B1 | The unit is now part of the type. `Calibration` documents itself as pixels, `from_normalised(width, height)` is the single conversion point, and `validate()` **refuses** values that look like the other unit. The upload worker derives the band from the file's own height. | `61851bf` |
| B2 | Real `session_manager_main` (recovery + `psubscribe obs:area:*` + `tick_all` on a timer), real `camera_supervisor` (process per camera, capped backoff, marks OFFLINE while a worker is down), new `camera_worker` that publishes observations, persists `last_frame_ts` and writes `Camera.status`. | `0f692ea` |
| B3 | `last_frame_ts` is now written once a second by the frame loop, and `recover_on_start` moved to the session manager — a service that always runs — instead of the catch-up worker behind a compose profile. | `0f692ea` |
| B4 | `CalibrationIn` declares normalised and bounds every value to 0–1; the API converts against the camera's probed size and additionally refuses a zone under 10 000 px². | `61851bf` |
| B5 | `GET /api/alerts` gains `active` (`ended_at IS NULL`). Banners ask that question; the nav badge asks `unreviewed`. They no longer share a request. | `61851bf` |
| B6 | `_mark_unverified` closes any open MISSING_VIDEO for that session/camera before opening the new one, so each gap is its own episode and each reaches the FS-604 queue. | `61851bf` |
| M1 | `alerts.extra` is on the wire and rendered next to the clip link as "Partial evidence — only N% of the window was recorded". | `61851bf` |

**Two findings the fixes turned up that the review had not reached:**

1. Writing the missing test for `build_pipeline_factory` (the review correctly noted
   it had only ever been driven by a `FakePipeline`) found a **second** silent zero in
   the same path: `NO_CAMERA = 0` violates the `count_events.camera_id` foreign key,
   so every upload event failed to commit — and the SYSTEM alert reporting that
   failure failed too, on the same bad key. It is `NULL` now, which is what the FS-304
   dedup constraint already expected for offline events.
2. The `CameraTile` finding was worse than reported. Strengthening the assertion from
   the label to the pixels showed the `<img>` really was unmounted, so the tile went
   black. The frame is now copied to a canvas *before* the stream element goes away,
   and the stream stays mounted until the copy is taken — unmounting it on the same
   render meant there was nothing left to copy by the time the effect ran.

**The mechanism added so this class of failure is visible in future**, since B2 was
"runs, reports healthy, counts nothing" in its purest form: every service beats into
Redis with a short TTL, `/api/health` reports each one, and a camera whose worker has
not beaten is reported OFFLINE with *"No worker is processing this camera — nothing is
being counted"* regardless of what its row says. Absence of a beat, and an unreachable
Redis, are both reported as down — never as healthy.

Not yet addressed, carried to round 2: M2 (an upload the worker died on stays
PROCESSING), M3 (a cancel racing a checkpoint), M4 (FS-905's upload stop computed and
discarded), M5 (an unwatched session's history row looks clean), and the minors.
