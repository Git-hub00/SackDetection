# SAC-13 review — round 2

Reviewer: independent review agent (did not author this code)
Branch: `feature/SAC-13` · HEAD `2a6fe21` (round-1 fixes: `61851bf`, `0f692ea`, `2a6fe21`)
Baseline as found: **793 backend + 30 frontend tests, all green.** Tree left clean.

Scope: every line changed since `c6803ad` — `app/vision/camera_worker.py` (new),
`app/vision/camera_supervisor.py`, `app/services/session_manager_main.py`,
`app/core/heartbeat.py` (new), `app/vision/pipeline.py` (`Calibration.from_normalised`,
`looks_normalised`), `app/vision/geometry.py`, `app/services/upload_worker_main.py`,
`app/services/recovery.py`, `app/api/routers/system.py`, `app/schemas/api.py`,
`frontend/src/{App.tsx,api/client.ts,components/CameraTile.tsx,pages/SessionDetail.tsx,pages/Settings.tsx}`
— plus re-verification of all seven round-1 findings.

**Verdict: BLOCK.**

Round 1's six blockers: **five fixed, one fixed-but-regressed.** The fixes are good work and
two of them (B1, B3) are verified correct end to end.

But the answer to the question you asked me to prioritise is yes, and it is worse this time.
The B2 fix — the brand-new live path — **cannot count a single sack**, and every mechanism that
would have said so is disabled. Six new blockers, all in code written in the last hour, all
proven. The commit `2a6fe21` that closed the `session_id=0` hole you suspected introduced two
more of them.

The shape recurs: each fix adds a guard for the exact case the reviewer named, and the guard's
neighbour goes unchecked. `camera_id=0` was fixed; `session_id=0` was written the same hour.
`session_id=0` was fixed; the gate that fixed it silences the banner that reports it. The
polygon got an area floor; the bed band — the value that actually made `interior_zone`
degenerate — did not.

Proof files: `.../scratchpad/SAC-13-r2-proof-backend.py` and `SAC-13-r2-proof-frontend.tsx`
(drop into `backend/tests/` and `frontend/src/__tests__/`). Round-1 proofs are still at
`SAC-13-proof-backend.py` / `SAC-13-proof-frontend.tsx`.

---

## Round-1 verdicts

| # | Round-1 finding | Verdict |
|---|---|---|
| B1 | Every uploaded video counts zero | **FIXED** — verified below |
| B2 | Live path not wired; stack counts nothing | **FIXED BUT INTRODUCED R2-B1…R2-B5** |
| B3 | Restart recovery can never size a gap | **FIXED** — verified below |
| B4 | Calibration units make a calibrated camera blind | **FIXED BUT INTRODUCED R2-B6** |
| B5 | Reviewing an alert deletes its live banner | **FIXED** — verified both directions |
| B6 | Only the first MISSING_VIDEO episode exists | **FIXED** (see M3 for the banner it now pins) |
| M1 | Evidence provenance never reaches the reviewer | **PARTIALLY FIXED** — see M5 |
| M6 | CameraTile claims a frozen frame it does not have | **FIXED** — verified below |
| M2, M3, M4, M5, M7, minors | — | **NOT FIXED** (acknowledged; re-filed below) |

### Verified fixed, with the evidence

* **B1.** `Calibration(loading_zone=[], bed_band=(0.35, 0.95))` now raises
  *"is in normalised 0-1 coordinates but Calibration is in PIXELS"* — my round-1 proof fails at
  that line, which is the guard working. Re-running the same fixture through
  `Calibration.from_normalised([], UPLOAD_BED_BAND, width=1, height=<file height>)` gives
  `events=['LOAD']` **and 1 row in `count_events`** (`test_b1_upload_pipeline_now_counts`). The
  `camera_id = 0` → `NULL` fix is real and the durable row proves it. Good catch on your side —
  a second silent zero in the same path.
* **B3.** With `LiveReporter.persist_last_frame_ts` called as the frame loop calls it,
  `recover_on_start` opens exactly one gap with the right window
  (`test_b3_recovery_now_sizes_a_gap` passes: `gaps_opened=1`). Recovery moved to
  `session_manager_main`, which is no longer behind a compose profile. Correct.
* **B5.** `GET /api/alerts?active=true` returns an open-but-reviewed `CAMERA_OFFLINE`;
  `active=false` returns only ended conditions; `unreviewed=true` returns the other set. The
  round-1 frontend proof now passes: the banner survives the review. Two requests for two
  questions is the right shape.
* **B6.** Two unverified windows now produce two alert rows, one unreviewed after the first is
  reviewed (`test_b6_each_gap_gets_its_own_unreviewed_alert` passes).
* **M6.** The `<img>` stays mounted through the OK→OFFLINE transition, and with no decoded
  frame the tile says "no picture available" and does *not* stamp a freeze time. Correct on both
  branches.

---

## Blockers

### R2-B1 — The live path can never count anything: the observation payload reads a field that does not exist

**File:** `backend/app/vision/camera_worker.py:260-267`

**What happens.** `LiveReporter._publish_observation` builds the payload the entire session
lifecycle depends on:

```python
"load_activity": any(getattr(sack, "flags", {}).get("inside") for sack in observation.sacks),
"sacks_inside": {str(sack.track_id): str(getattr(sack, "vehicle_key", "") or "")
                 for sack in observation.sacks if getattr(sack, "flags", {}).get("inside")},
```

`TrackedObject` (`app/vision/observations.py:24-34`) has no `flags` attribute and no
`vehicle_key`. Its zone membership lives in `zones: dict[str, bool]`, keyed `"loading"` and
`f"vehicle-{track_id}"` — filled by `CameraPipeline._with_zones`. It is a frozen dataclass, so
`getattr(sack, "flags", {})` returns `{}` on every call and `.get("inside")` is always `None`.

Therefore `load_activity` is **always False** and `sacks_inside` is **always empty**, for every
frame of every camera, forever. The consequence chain is unbroken:

1. `SessionCoordinator._step_monitoring` returns at `sessions.py:499` —
   `if not any(r.load_activity for r in fresh): return`. BR-11's auto-start trigger never fires.
2. No session is ever opened, so `SessionManager._after` never publishes an assignment.
3. `SessionGatedSink.session_id` stays `NO_SESSION`, so every commit is declined.
4. FS-404 ghost registration also never runs (`sacks_inside` is its only input,
   `sessions.py:977`), so pre-existing sacks would be miscounted if a session ever did open.

**Why it matters.** This is round 1's B2 all over again, one layer down. The stack now runs real
services, the cameras decode, the FSM counts in memory, the MJPEG view is live and the dots are
green — and `count_events` stays empty. The Live screen reads "No vehicle is being loaded right
now" all day. An operator cannot distinguish that from a quiet day.

Nothing in `test_camera_worker.py` touches `_publish_observation`, `LiveReporter` or
`load_activity`; the 17 new tests cover the gate and the listener only. The payload on which the
whole lifecycle depends is untested.

**Evidence.** `test_the_observation_payload_reports_a_sack_inside_a_vehicle` — a sack with
`zones={"loading": True, "vehicle-7": True}` (exactly what `_with_zones` writes):

```
published observation: {'camera_id': 1, ..., 'load_activity': False, 'sacks_inside': {}}
  sack.zones = {'loading': True, 'vehicle-7': True}  sack has 'flags'?  False
```

and `test_a_session_opens_from_the_payload_the_worker_actually_publishes`, feeding that literal
payload through `parse_observation` + the real coordinator:

```
after a full load observation: status=MONITORING session=None
```

**Suggested fix.**

```python
def _inside_vehicle(sack) -> str | None:
    for key, member in sack.zones.items():
        if member and key.startswith("vehicle-"):
            return key
    return None
```

then `load_activity = any(_inside_vehicle(s) for s in observation.sacks)` and
`sacks_inside = {str(s.track_id): key for s in observation.sacks if (key := _inside_vehicle(s))}`.
And delete the `getattr` defaults: they are what turned a renamed field into silence instead of
an `AttributeError`. A test that asserts the published payload for a loaded truck — not a mock —
is the thing that was missing.

---

### R2-B2 — A restarted camera worker never learns the open session and declines every count in silence

**File:** `backend/app/services/session_manager.py:181-183`, `camera_worker.py:168-208`

**What happens.** `SessionManager._after` publishes an assignment only when it *changes*:

```python
if self._published.get(area_id) == assignment:
    return
```

`_published` lives in the session-manager's process memory. `AssignmentListener` uses Redis
pub/sub, which has no replay. So any worker that subscribes *after* the transition — a crash
restart by the supervisor, an OOM kill, a `docker compose restart camera-workers`, or simply
losing the startup race with the session manager — hears nothing. `SessionGatedSink.session_id`
stays `NO_SESSION` for the remainder of the load.

And the decline is silent by construction: it returns `status="shadow"`, which the pipeline
treats as a secondary camera declining by design — no SYSTEM alert, no failure note, no retry
queue entry, no banner. One `log.warning("commit_declined_no_session")` per worker lifetime,
gated by `self._warned`.

Worse, the FSM still advances. Every sack it decides on transitions to COUNTED_INSIDE with no
durable event, so those tracks are permanently spent: even when an assignment eventually
arrives, they will never emit a LOAD.

**Why it matters.** The supervisor restarts a dead worker automatically with backoff — a routine,
expected, self-healing event. After it, that camera silently counts nothing for the rest of the
truck, and the session's number is short by an unknown amount with no mark on it.

**Evidence.** `test_a_restarted_worker_learns_the_current_session` — one session opened, then 40
further frames of the same load:

```
session 1 is open; assignments published in the next 40 frames: 0
```

and `test_the_gate_declines_silently_when_it_never_heard_an_assignment`:

```
gate with no assignment: status=shadow inner calls=0
```

**Suggested fix.** Pub/sub is the wrong transport for state a subscriber must be able to join
late. Either (a) republish the current assignment every N ticks (idempotent — the worker already
handles newest-wins), or (b) keep the current assignment in a Redis key per area
(`assign:area:<id>`) that the worker `GET`s on start and on every poll, with pub/sub as the
low-latency nudge. (b) is preferable: it also survives a session-manager restart. Separately, a
primary camera that declines a decided event because it has no session must not answer
`shadow` — see R2-B3.

---

### R2-B3 — The gate that fixed `session_id=0` disables the one on-screen warning for a count that is not durable

**File:** `backend/app/vision/camera_worker.py:134`, `:156`, `:163-165`

**What happens.** `SessionGatedSink` declares `commits_events = False` as a **class attribute**
that is never changed — including while a session *is* assigned and it *is* committing for real.
`CameraPipeline` reads it once per frame and hands it to the overlay:

```python
commits_enabled=self.sink.commits_events,      # pipeline.py:650
```

and `overlay._count_contradicts_states` (`overlay.py:307-311`) short-circuits on it:

```python
if not overlay.commits_enabled or overlay.loaded > 0:
    return False
```

That function is the FS-305-in-reverse guard: *"True when a track is drawn as counted but
nothing has been committed"*, whose banner (`BANNER_COUNT_NOT_DURABLE`) is burned into the live
MJPEG and every saved clip. It is now permanently off on every primary camera — the only camera
it was written for.

Combined with the `shadow` return at `:156`, the R2-B1/R2-B2 state produces: blue COUNTED boxes
drawn on sacks, NET frozen at 0, no burned-in banner, no SYSTEM alert, no session note. There is
no surface at all.

There is also a `commits` property at `:163-165` returning `self.session_id != NO_SESSION` —
the correct value, under the wrong name. Nothing reads it; `CommitSink`'s interface name is
`commits_events`.

**Why it matters.** This is the safety net for exactly the failure the gate was introduced to
handle, switched off by the gate. Round 1's B2 was "runs, reports healthy, counts nothing"; this
is the mechanism that would have made the sequel visible.

**Evidence.** `test_the_not_durable_banner_still_works_on_a_gated_primary`, with a session
assigned and a COUNTED_INSIDE track against `loaded=0`:

```
gate.session_id=42 commits_events=False
count-not-durable banner would show: False
```

**Suggested fix.** Delete the `commits` property and make the interface value dynamic:

```python
@property
def commits_events(self) -> bool:
    return self.session_id != NO_SESSION
```

(`CommitSink.commits_events` is a plain class attribute, so a property on the subclass overrides
it cleanly.) And return `failed`, not `shadow`, when a *primary* declines a decided event: the
FSM rollback then lets the count be re-earned once the assignment lands, and the SYSTEM alert
says a load was dropped. If retry-queue growth is the worry, bound it — a full queue already
reports `retries_dropped` loudly, which is the honest outcome.

---

### R2-B4 — A session-manager restart mid-load opens a second session for the same truck

**File:** `backend/app/services/session_manager.py:140-151`, `sessions.py:652-691`

**What happens.** `session_manager.py`'s module docstring states as responsibility #3:

> **Surviving a restart.** The coordinator's in-memory state is rebuilt from the open sessions in
> the database, so a manager restart mid-load does not orphan the session or open a second one
> for the same vehicle.

It is not. `SessionManager.coordinator()` constructs a bare `SessionCoordinator`, which
initialises `status = MONITORING`, `session_id = None`, `primary_camera_id = None`,
`_recent = []`. `SqlSessionStore.load_area()` and `AreaBootstrap` exist for precisely this
purpose — including `open_session_id`, `open_session_status` and `open_session_label` — and
**have no caller anywhere in `app/`** (`grep -rn "load_area\|AreaBootstrap" app/` returns only
the definitions).

So after a restart, with an ACTIVE session in the database and the truck still in the bay, the
next observation runs `_step_monitoring` → `_reopen_target` finds nothing (its `_recent` list is
empty) → `_open()` inserts unconditionally. The old session stays ACTIVE forever; nothing will
ever finalise it.

`POST /api/sessions/start` refuses this exact situation with a 409 — *"area already has an open
session … a second would split one truck's load across two records"*. The automatic path has no
such check.

**Why it matters.** One truck's load ends up as two records with two partial counts, both
labelled as different vehicles ("Vehicle 1" and "Vehicle 2"), neither flagged. Both numbers are
wrong; the sum is right but nothing says to add them. This is now routine, because B3's fix made
the session manager the service that must always run — so every `docker compose up -d` during a
loading shift does it. It also elects its own primary instead of reading `cameras.is_primary`,
which can move the committing camera on restart.

**Evidence.** `test_a_restarted_manager_adopts_the_open_session`:

```
before restart: session 1
after restart:  session 2 (opened=True)
open LIVE sessions for this area now: [(1, 'ACTIVE', 'Vehicle 1'), (2, 'ACTIVE', 'Vehicle 2')]
```

**Suggested fix.** Call `store.load_area(area_id)` in `SessionManager.coordinator()` and seed the
coordinator from it: `primary_camera_id`, and when `open_session_id` is set, `status`,
`session_id` and `vehicle_label`. A `SessionCoordinator.adopt(bootstrap)` classmethod keeps the
decision logic pure. Belt and braces: make `_open` refuse (and raise a SYSTEM alert) when the
store already reports an open session for the area, the way the API does.

---

### R2-B5 — One SYSTEM alert marks a healthy camera POOR_VIEW forever, and the area then never finalises a session

**File:** `backend/app/vision/camera_worker.py:355-357`

**What happens.**

```python
pipeline.on_alert = lambda code, message, ts: reporter.set_status(
    "OFFLINE" if code == "CAMERA_OFFLINE" else "POOR_VIEW"
)
```

`on_alert` receives two kinds of thing (`pipeline.py:511` and `:852`): `CAMERA_OFFLINE`, and
every worker-level `SYSTEM` condition — a commit failure, a backwards media timestamp from an
NTP step, sustained inference shedding, "AI unavailable". All of the latter are mapped to
POOR_VIEW. Nothing ever maps back to OK: `set_status("OK")` is called once, before
`pipeline.run()`.

Three consequences, in increasing severity:

1. A permanent orange *"Poor Camera View — Counting Accuracy May Be Affected"* banner and dot on
   a camera that is fine. A caveat that is always on is a caveat that is never read.
2. `CameraTile` treats POOR_VIEW as degraded, so the operator **loses the live video** for that
   camera — replaced by the frozen-frame box — until the worker restarts.
3. `_publish_observation` sends `"healthy": self._status == "OK"`, so every later payload says
   `healthy: False`. In `SessionCoordinator._evaluate`, `blind = not [r for r in fresh if
   r.healthy]` → the area is permanently blind → `_step_active` returns early at
   `sessions.py:522` (*"Not evidence of departure — we cannot see"*) → **the session never
   finalises.** No COMPLETED record, no FS-1002 history row, no final count, and the Live screen
   keeps the card forever. Every session also carries the "no healthy camera watched part of
   this session — count may be incomplete" note, which by then is untrue.

Under R2-B2 this is guaranteed to fire, not merely possible: a declined commit is a SYSTEM
alert.

**Evidence.** `test_a_system_alert_does_not_mark_the_camera_poor_view`:

```
after one SYSTEM alert: cameras.status=POOR_VIEW
```

and `test_an_unhealthy_area_can_still_finalise_a_departed_vehicle` — vehicle gone 400 s, camera
reporting unhealthy:

```
vehicle left 400 s ago, camera reports unhealthy: status=ACTIVE
```

**Suggested fix.** Map only the codes that describe the *camera*:
`{"CAMERA_OFFLINE": "OFFLINE", "POOR_VIEW": "POOR_VIEW"}.get(code)` — and do nothing for
anything else; a SYSTEM condition is a worker fault, which the heartbeat and the alert row
already report. Then drive the status from `CameraHealth.status` on each tick so recovery
returns it to OK (the health module already tracks period ends — `drain_health_periods` is
called and its result discarded by the worker).

---

### R2-B6 — The new calibration validation guards the polygon but not the bed band, so the silent zero-count is still reachable

**File:** `backend/app/api/routers/system.py:192-230`, `pipeline.py:107-141`

**What happens.** `set_calibration` now converts to pixels and refuses a zone under
`MIN_ZONE_AREA_PX = 10_000`. Nothing checks the bed band — and the band, not the polygon, is what
made `interior_zone` degenerate in B1 and B4.

`looks_normalised` does not catch it either: it requires *every* value, polygon included, to be
≤ 1.0. With a real polygon present, the band is never examined on its own.

So `bed_band = {y1: 0.0, y2: 0.0005}` on a 1080p camera converts to `(0.0, 0.54)` — a bed band
0.54 pixels tall — passes `validate()` (`high > low` holds), passes the zone-area floor, and is
stored with a 200. `camera_worker._calibration` reads it back and `interior_zone` is degenerate
for every vehicle: the camera counts zero, reports healthy, raises nothing.

The client-side editor happens to enforce `MIN_BAND = 0.02` today, so the current UI does not
produce this. Its own docstring says why that is not enough: *"The server validates too (it is
the only guarantee)."*

Related gap in the same guard, latent rather than live: a pixel polygon with a fractional band —
the mixed-unit case — is not refused either, because `looks_normalised` needs all values ≤ 1.

**Evidence.** `test_a_sub_pixel_bed_band_is_refused`:

```
PUT a 0.54 px bed band -> 200
worker bed_band=(0.0, 0.54) interior zone degenerate=True
```

**Suggested fix.** Add a pixel floor for the band in `Calibration.validate()` — something like
`bed_band[1] - bed_band[0] >= MIN_BAND_PX` (20 px is roughly the editor's 2% of 1080) — so both
the API and the worker enforce it, and the error names the band rather than the units. While
there, make `looks_normalised` check the polygon and the band **independently**, so a mixed-unit
calibration is refused too.

---

## Majors

### M1 — The no-worker override reaches only `/api/health`, so Live and Grid still show a green dot

**File:** `backend/app/api/routers/system.py:403-410`, `frontend/src/pages/{Live,Grid}.tsx`

The override — status forced to OFFLINE plus *"No worker is processing this camera — nothing is
being counted"* — is applied inside the `health()` handler, to its local `CameraHealthOut` list.
`GET /api/cameras` does not apply it. `Live.tsx` (`api.cameras()` → `CameraTile status=...`) and
`Grid.tsx` (`live?.status ?? camera.status`) both take the status from there, so the two screens
that actually show camera dots and video render a green OK tile with a live-looking `<img>` for a
camera nobody is decoding. Only the Settings health panel tells the truth.

The commit message states the intent exactly — *"a green camera dot on a system with no workers
is the most misleading thing this dashboard could display"* — and that is still what happens on
the Live screen.

Proven twice: `test_the_camera_list_agrees_with_health_about_a_dead_worker` —

```
no worker running. /api/health says OFFLINE banners=['No worker is processing this camera — …']
                    /api/cameras says OK
```

— and the frontend proof, which finds the live `<img>` and no no-worker text on `<Live />`.

Fix: apply the same override in `list_cameras` (extract it to one helper both handlers call), or
better, have the worker-liveness check feed `Camera.status` the way the supervisor's
`_mark_offline` already does, so there is one answer rather than two.

### M2 — `opening_counters` is unused on the live path, so a worker restart burns NET 0 into the video

**File:** `backend/app/vision/camera_worker.py:67-89`

SAC-12's M5 was *"the burned-in NET was 0 until this process's first commit, so after an
FS-1101 restart the live view showed a wrong number"*, fixed by `CameraPipeline.opening_counters`.
`build_pipeline` does not pass it, and `grep -rn "opening_counters" app/ tests/` shows the only
assignments are in `test_pipeline.py`. The mechanism is inert on the one path it was written for.

After a camera-worker restart mid-load, the MJPEG stream and every clip cut from it show
**NET 0** while the durable count is whatever it was — a wrong number burned into the artefact
that gets downloaded as evidence in a gate dispute. Fix: seed it from
`events.recompute_counters(db, session_id)` at the moment the assignment arrives.

### M3 — MISSING_VIDEO now stays open forever, so B5+B6 together pin a permanent red banner

**File:** `backend/app/services/recovery.py:392-404`

B6's fix closes the previous MISSING_VIDEO before opening a new one, so each gap is its own
episode — correct. But the *newest* row is left open (`ended_at IS NULL`) and nothing closes it
except another gap or a successful catch-up, which cannot happen with no NVR. B5's fix then
drives banners off exactly that predicate. Result: the red *"Unverified / Missing Video"* banner
sits on every screen from the first restart gap onward and can never be cleared.

B3's fix makes this the normal case, not an edge one: recovery now runs on every session-manager
start and `MIN_GAP_S` is 5 s, while a container redeploy takes 10–30 s. Every deploy leaves a
permanent red banner per camera.

Proven by `test_b6_leaves_a_permanent_red_banner`:

```
the 40 s window ended at 03:00:40. banner-driving alerts now: 1
```

FS-602 says banners clear on condition end, and the window *has* ended. Fix: raise MISSING_VIDEO
as a point-in-time episode (open then close at the gap's end, the way `raise_uncertainty` does) —
it stays in the FS-604 queue until reviewed, which is the durable requirement, and the session's
red band and gap rows carry the standing caveat.

### M4 — Calibration is scaled against the stored probe, not the live frame, and `PUT /cameras/{id}` never re-probes

**File:** `backend/app/vision/camera_worker.py:64-66`, `api/routers/system.py:206-208`,
`api/routers/system.py:163-183`

`from_normalised`'s docstring claims the benefit: *"a camera re-encoded from 1080p to 720p keeps
the zone the operator drew instead of pointing at a quarter of the frame."* Both call sites scale
by `camera.probe["width"/"height"]`, captured once by `create_camera`. `update_camera` changes
`stream_url` without re-probing, and nothing re-probes on a resolution change.

So repoint a camera at a 720p stream, or let the encoder drop resolution, and the zone is scaled
to 1080p pixels against 720p frames: a zone drawn over the lower half maps to y 540–1026 in a
720-tall frame, mostly outside it, and detections' bottom-centres fall outside the polygon —
undercount or zero, green dot. The API and worker agree with each other (I checked: same keys,
same 1920×1080 fallback), which is good; they just agree on a value that can be stale.

Fix: scale from the live frame (`frame.image.shape`) on the first frame the worker decodes, which
is the size that actually matters; and re-probe in `update_camera` when `stream_url` changes,
flagging the calibration for review if the aspect ratio moved.

### M5 — The partial-clip caveat is missing from the review queue, which is where clips are opened

**File:** `frontend/src/pages/Alerts.tsx:208-231` (unchanged by the fix)

`ClipCaveat` was added to `SessionDetail.tsx` only. FS-604 and UX §4.5 describe the *Alerts*
screen as the place a reviewer opens the clip inline — that is the queue-working screen — and it
still renders a bare `<video>` for a 40%-covered clip with no caveat. The reviewer who watches
40% of a window and sees no sack cross is exactly the person the migration was written for.

Proven by the frontend proof: expanding the row renders a `<video>` and no "Partial evidence"
text.

Also still open from round 1's M1: `attach_evidence` returns `None` at `alerts.py:231` when
`self._clips is None`, *before* any `_note_evidence` call, so an unconfigured clip source leaves
`evidence_asset_id=None, extra=None` — silent, against the module's own "never silently absent".
Neither production `AlertService` has a clip source, so this is every alert today.

### M6 — Upload rows abandoned by a dead worker stay PROCESSING and wedge the queue (round-1 M2, not fixed)

**File:** `backend/app/services/uploads.py:109-130`. FSD §13 requires requeue-once-then-FAILED;
nothing implements it, `claim_next` only selects QUEUED, and `_enforce_rate` counts PROCESSING
against `max_concurrent`, so enough abandoned rows permanently 429 every new upload. Re-proven
this round: `after the worker died: status=PROCESSING progress=0.0 error=None`.

**This is worse than "major"** now that R2-B2 exists in the same codebase: both are "a worker
died and the work silently stopped". Fix them with one mechanism — a `heartbeat_at` column on
the claimed row plus a reaper — since `app/core/heartbeat.py` now exists and is the right home
for the idea.

### M7 — A cancel racing a checkpoint is silently overwritten (round-1 M3, not fixed)

**File:** `backend/app/services/uploads.py:271-284`. Unlocked read-modify-write; the API has
already answered 200 CANCELLED. Re-proven: `resulting status=PREEMPTED`. Fix with
`with_for_update()` or a conditional `UPDATE … WHERE status IN ('PROCESSING','PREEMPTED')`.

### M8 — FS-905's 95% upload stop is still computed and discarded (round-1 M4, not fixed)

`GuardVerdict.stop_uploads` has no reader in `app/` or `frontend/src`; `create_upload` checks
concurrency and hourly rate only. At 99% full the API accepts another 2 GiB.

### M9 — An unwatched session's history row still looks clean (round-1 M5, not fixed)

`SessionSummary` carries no gap field; History's "Flags" column shows only pre-existing sacks.
FS-1103 names the history row explicitly. `recovery.session_is_unverified()` and
`gap_total_seconds()` still have no caller. This one is now more visible, not less: B3's fix
means gap rows will actually exist.

---

## Minors

1. **`looks_normalised`'s message misdiagnoses a thin band.** With an empty zone and a band the
   operator dragged almost shut, the guard fires and the operator is told their calibration is
   "in normalised 0-1 coordinates" when the real fault is a sub-pixel band. Order the checks so
   the specific complaint wins. (I could not construct a *legitimate* calibration that
   `looks_normalised` falsely refuses — empty zone, a zone touching (0,0), and a real pixel band
   all pass. The guard's false-positive risk looks genuinely low.)
2. **Supervisor backoff never resets.** `camera_supervisor.py:87-90` doubles on each death and
   never returns to `RESTART_START_S` after a long healthy run, so a camera that dies once a day
   eventually waits 60 s to restart for a fault that cleared instantly.
3. **`_worker_liveness` builds a new Redis client per `/health` request** (`system.py:420`), and
   Settings polls health on a timer. Reuse one client.
4. **The nav badge is capped at 50** (`api.alerts({unreviewed: true, limit: 50})`), so a queue of
   200 shows "50". Return a count rather than a page for the badge.
5. **`/api/health.lag_ms` is still always null**, and `fps` still comes from the registration
   probe rather than the live sampler — the two numbers NFR-102/105 are judged on. The worker now
   writes `live_lag_key`; health could read it.
6. Round-1 minors 1–7 (upload `progress` 0.0 rather than unknown, no ETA while PREEMPTED, the
   session-detail red band firing for RECOVERED gaps, purge commit granularity, no STORAGE record
   at 80%, `catch_up_gap`'s untyped `sink`) are unchanged.

---

## Possible (could not prove)

* **Forked children inherit the supervisor's engine and Redis client.**
  `camera_supervisor.main()` creates a SQLAlchemy engine and a Redis client, then forks children
  with `multiprocessing.Process` (fork is the Linux default). `camera_worker.run` builds its own
  engine, so the inherited pool should stay unused — but an inherited psycopg socket that both
  processes touch corrupts the protocol, and nothing forces the child to drop it. I could not
  trigger it in-process. `multiprocessing.set_start_method("spawn")` or disposing the parent's
  engine in the child would remove the question.
* **`AssignmentListener` messages lost while a camera is offline.** `poll()` runs only from
  `on_frame`, so during an outage nothing drains the pubsub buffer; redis-py buffers in the
  socket and a reconnect drops it. Plausible on top of R2-B2, but I could not separate the two
  without a live Redis reconnect.

---

## What I verified as correct this round — do not re-check

* **`Calibration.from_normalised` / `looks_normalised`** for the cases you asked about: empty
  zone (the band alone scales correctly), a zone touching (0,0), and a real pixel band all pass;
  the round-1 bug shapes are refused with a clear message. The one gap is the band floor (R2-B6).
* **API-vs-worker agreement on frame size.** `set_calibration` and `camera_worker._calibration`
  read the same `probe["width"]/["height"]` keys with the same 1920×1080 fallback, and
  `probe_stream` writes those keys from a real decoded frame. They cannot diverge from each
  other — only from reality (M4).
* **`_area_from_channel`** matches the channel the worker publishes on: `OBSERVATION_CHANNEL =
  "obs:area:{area_id}"`, `psubscribe("obs:area:*")`, `int(channel.rsplit(":", 1)[1])`. Correct,
  and `None` on anything unexpected.
* **`GET /api/alerts?active=` semantics** in all three combinations, including that `active=true`
  keeps a reviewed-but-open condition and `active=false` returns only ended ones. The nav badge
  now asks `unreviewed` and the banners ask `active`; they are genuinely separate requests with
  separate reloads.
* **`heartbeat.check`** treats a missing key, an unparseable value and an unreachable Redis all
  as not-alive with `age_s=None`, distinct from a known-old beat. `beat` never raises. The rule
  in the docstring is the rule in the code.
* **`SessionGatedSink`'s draft re-stamping** (`_replace(draft, session_id=self.session_id)`) is
  right: a stale `pipeline.session_id` cannot outvote the assignment, so a closed-and-reopened
  session cannot receive counts under the old id.
* **B6's keying.** `_mark_unverified` closes and reopens on the same `(session_id, camera_id)`
  pair, including the `session_id=None` case, so two cameras' or two sessions' windows stay
  separate. `session_is_unverified` and `gap_total_seconds` read the gaps table and are unaffected
  by the alert churn; a successful `catch_up_gap` closes the alert exactly once.
* **`camera_supervisor`'s liveness marking** — `_mark_offline` fires only for a child that had
  started and then died, not on the first pass, and the worker's own `finally` also marks
  OFFLINE. That part is sound.
* **`upload_worker_main`'s band derivation** from the file's own height, with a 1080 fallback
  when the container will not report one, and `NO_CAMERA = None` matching the DDL's
  `NULLS NOT DISTINCT` dedup key.
* **`CameraTile`'s capture-then-unmount ordering**, and that a failed capture yields "no picture
  available" rather than a stamped empty box.
