# SAC-15 · independent review round 1 — CHANGES REQUESTED

**Commit reviewed:** `ac1a392` · **Reviewer:** independent agent (did not author this code)
**Scope:** `app/services/alerts.py`, `app/services/retention.py`,
`app/services/retention_worker_main.py`, `app/api/routers/system.py` (`/api/storage` + the
FS-905 threshold ladder only), `app/api/routers/sessions.py` (`add_correction` only),
`app/models/tables.py` (`alerts`, `media_assets`, `corrections`), `tests/test_alerts.py` and the
retention/storage/corrections parts of `tests/test_api.py`. Producers and consumers of those
modules were read where the defect lives in the seam between them (`session_store.raise_alert`,
`sessions.py::_alert`, `events.py::_raise_system_alert`, `camera_worker.LiveReporter.on_alert`,
`vision/pipeline.py`, `frontend/src/{App,pages/Settings,pages/Alerts,pages/SessionDetail}.tsx`).

**Baseline as found:** `git archive ac1a392` into a clean directory, against a dedicated
PostgreSQL database — **853 backend tests pass**, `python3 -m mypy app` clean (48 modules),
`ruff check app` clean. (Running against the shared `sackcount_test` database gives spurious
failures right now: another session is running tests in the same database and wiping its schema
mid-run. Use a private database to reproduce anything below.)

Every finding is reproduced by a runnable proof; the three files are at
`…/scratchpad/proof1.py` (alert producers and open/close), `proof2.py` (corrections and storage)
and `proof3.py` (the STORAGE episode). 18 proofs, all passing against `ac1a392`. Six mutations
were run against the suite; **three survived a green 853-test run** and are named in "Test gaps".

Two housekeeping notes, both material to reading this document:

1. **The working tree is not `ac1a392`.** At review time it carried uncommitted work from a
   concurrent session (`app/services/vehicle_images.py`, a `media_meta` migration, edits to
   `tables.py`/`camera_worker.py`/`sessions.py`). Everything below is measured against the
   committed tree. Where that in-flight work looks like it addresses a finding, I say so.
2. **SAC-13 round 3 landed in `programs/sack-detection/reviews/` while I was reading.** Its
   R3-B3 (a crash gap stays `PENDING` forever, so `MISSING_VIDEO` never reaches the review queue
   on a default install) and R3-M1 (the MISSING_VIDEO row's start and end are both the gap's end)
   are the same defects I reached from the alerts side. **They are not repeated here.** Nothing in
   this review duplicates SAC-13 rounds 1–3.

---

## Blockers

### B1 — Six of the ten catalogue codes have no producer: the FSM decides a crossing is uncertain and no alert row is ever written

**Files:** `app/vision/pipeline.py:591`, `app/vision/camera_worker.py:361-377`,
`app/services/alerts.py:65-76` (the catalogue), `app/vision/ring.py` (never instantiated).

**What happens.** The catalogue is complete and correct. Its producers are not. A census of every
writer of the `alerts` table in `backend/app` (proof `test_p1`) gives:

| Code | Who opens it in production | Who closes it |
|---|---|---|
| UNCERTAIN_CROSSING | **nothing** | — |
| UNCERTAIN_EXIT | **nothing** | — |
| UNCERTAIN_ASSIGNMENT | `sessions.py:571,643` → `session_store.raise_alert` | **nothing** (B2) |
| UNCERTAIN_HANDOVER | `sessions.py:907` → `session_store.raise_alert` | **nothing** (B2) |
| CAMERA_OFFLINE | **nothing** | — |
| POOR_VIEW | **nothing** | — |
| MISSING_VIDEO | `recovery.py:401` (profile-gated, SAC-13 R3-B3); `sessions.py:724` | R3: recovery closes; `sessions.py`'s does not (B2) |
| BELOW_FLOOR | **nothing** | — |
| STORAGE | `retention.py:219` | `retention.py:224` ✔ |
| SYSTEM | `events.py:230` (raw `Alert(...)`) | **nothing** (B2) |

The two that matter most are the FSM's own. `CountingFsm` raises `UNCERTAIN_CROSSING` /
`UNCERTAIN_EXIT` in seven places; `CameraPipeline._process` collects them into
`result.alerts` (`pipeline.py:591`) — and `result.alerts` **has no reader outside tests**.
`camera_worker.run` wires only `pipeline.on_alert = reporter.on_alert`, which receives just
`CAMERA_OFFLINE` (`pipeline.py:509-511`) and worker-level `SYSTEM` conditions (`pipeline.py:852`);
`LiveReporter.on_alert` maps `STATUS_FROM_ALERT` to a `Camera.status` write and *returns* for
everything else (`camera_worker.py:363-377`). Nothing writes an `Alert` row. The upload path
persists no alerts at all (`grep -n "alert" app/services/uploads.py` → nothing).

Two further consequences of the same gap:

* **No clip is ever cut.** `SegmentRing` / `ClipCutter` are constructed nowhere in `app/`, and
  neither production `AlertService` (`retention_worker_main.py:27`, `catchup_worker_main.py:62`)
  is given a `clip_source`. So `attach_evidence` — the module's centrepiece — has no caller and
  could not produce a clip if it had one.
* **No outage record.** `pipeline.persist_health_periods` (the FR-1002/FR-1003 "outage start,
  recovery time" record) is set only in `test_pipeline.py:917`; `drain_health_periods()` discards
  its result in production. The camera dot and the banner come from `Camera.status`, so a live
  outage is visible *while it is happening* and leaves nothing behind afterwards.

**Why it matters.** BRD §3 M3 — *"% of sessions with a count error where the system raised at
least one uncertainty/health alert covering the error period ≥ 95%"* — is structurally 0, not
merely untested: the alert the metric counts is never persisted. FR-1001, BR-16 and FS-604's
review queue have no delivery path for the events they exist for. A sack whose crossing the FSM
could not resolve produces no row, no clip, no queue entry, and no mark on the session: the count
is possibly wrong and the system's own record says the session was clean. `docs/release-notes.md`
tells the operator the opposite — *"Alerts with evidence clips | Ten alert types from the FS-601
catalogue, each an incident with a start and end and a 20-second clip."*

**Evidence** (`proof1.py::test_p2`), the real `CameraPipeline` over the repo's own two ambiguity
fixtures, wired exactly as `camera_worker.run` wires it, against a real database:

```
low_confidence_uncertainty: expected ('UNCERTAIN_CROSSING',)
   pipeline decided: ['UNCERTAIN_CROSSING']
   on_alert() received: []
   rows in `alerts` afterwards: 0
track_lost_mid_entry: expected ('UNCERTAIN_CROSSING',)
   pipeline decided: ['UNCERTAIN_CROSSING']
   on_alert() received: []
   rows in `alerts` afterwards: 0
```

**Suggested fix.** Give the worker an `AlertService` and drain `result.alerts` into it after each
frame — `raise_uncertainty(code, session_id=…, camera_id=…, trigger_ts=alert.media_ts)` is already
the right shape and already closes the row immediately. Feed the same service a `clip_source`
backed by a `SegmentRing` the worker writes segments into (the ring, the cutter, the coverage
measurement and the partial-clip caveat are all built and tested — only the wiring is missing).
Route `CAMERA_OFFLINE`/`POOR_VIEW` through `open_alert`/`close_alert` on the health transition so
the episode carries its start and end, and set `persist_health_periods`. If any part of this is
deferred, it belongs in the release notes' "deliberately not built" table beside FS-902, because
it is the one gap that costs an accuracy metric.

---

### B2 — Every alert the live path *does* write is opened and never closed, so the FS-602 banner strip fills with banners nothing can clear

**Files:** `app/services/session_store.py:158-170`, `app/services/sessions.py:1036-1051`,
`app/services/events.py:226-241`, against `app/services/alerts.py:174-201` and
`app/api/routers/system.py:320-350`.

**What happens.** `alerts.py` documents the whole design — episodes keyed on the condition,
severity from the catalogue, `close_alert` ending the episode so the banner clears. The live
coordinator does not use it. `SessionCoordinator._alert` calls `store.raise_alert`, which inserts
a raw `Alert(...)` with `started_at` and **no `ended_at`, ever**, taking `severity` from the
caller rather than the catalogue. `events.py::_raise_system_alert` does the same for commit
failures. Nothing anywhere calls `close_alert` for these rows, and the only operator action on an
alert — `POST /api/alerts/{id}/review` — deliberately does not touch `ended_at`
(`system.py:353-362`, correctly).

Every one of these is a point-in-time finding: a tie-break was used, a camera handover happened, a
commit failed, the finalized session was unwatched. `raise_uncertainty` exists precisely because
*"leaving them open would pin a banner to the top of every screen for a moment that has already
passed"* (`alerts.py:306-311`). The live path pins exactly that banner.

`App.tsx:44` drives the strip off `api.alerts({ active: true, limit: 50 })` — SAC-13 B5's fix, and
the right question. `list_alerts` orders `started_at DESC` and caps the page, so the strip is not
merely cluttered: **50 never-closing rows push older still-open conditions off the page**. Today
the displaced victim is the red `STORAGE` banner (the only other correctly-opened alert); once B1
is fixed it is `CAMERA_OFFLINE` as well.

**Why it matters.** This is SAC-13 R2-M3 again — *"the red banner sits on every screen and can
never be cleared"* — fixed in `recovery.py` and left standing in the two writers that bypass
`AlertService` entirely. One ambiguous re-association is enough to pin an orange banner for the
life of the deployment; one commit failure pins a red one. A caveat that is always on is a caveat
that is never read, and the FS-905 disk-full banner is the one it hides.

**Evidence** (`proof1.py::test_p3/p4/p5`):

```
session is now: COMPLETED
   UNCERTAIN_HANDOVER   severity=orange ended_at=None reviewed_at=None
   MISSING_VIDEO        severity=red    ended_at=None reviewed_at=None
banner-driving rows (ended_at IS NULL) on a COMPLETED session: ['UNCERTAIN_HANDOVER', 'MISSING_VIDEO']
after 'mark reviewed': ended_at=None (still 'active')

first 5 banners the shell would render: ['UNCERTAIN_CROSSING' x5]
still-open CAMERA_OFFLINE on the 50-row page? False
```

**Suggested fix.** Delete `SqlSessionStore.raise_alert` and `events.py::_raise_system_alert`'s raw
insert, and give both an `AlertService`: `raise_uncertainty(...)` for the point-in-time codes and
`open_alert`/`close_alert` for conditions with a duration. That also removes caller-supplied
severity, which the catalogue exists to prevent (there is no CHECK constraint on
`alerts.severity`, and `App.tsx` renders anything that is not exactly `'red'` as orange). If a
second writer must stay, at minimum pass `ended_at` at insert time for the codes that describe a
moment.

---

## Majors

### M1 — A correction can be applied to a session that is still counting, and the reported final count then freezes at a figure that predates the rest of the load

**File:** `app/api/routers/sessions.py:213-236`; `frontend/src/pages/SessionDetail.tsx:129`.

FS-1001 is explicit: *"On a COMPLETED session … Correct Count opens a form."* Nothing enforces
that. `add_correction` checks only that the session exists; the "Correct Count" button is rendered
unconditionally on the session-detail page, which the Live screen links to for an ACTIVE session.

BR-23 itself holds — `loaded_count`/`removed_count` are untouched, I verified it at the column
level for three corrections including boundary values. The damage is downstream: `corrected_count`
shadows `net_count` in `coalesce(corrected_count, net_count)`, which `list_sessions:86` calls
"the number an operator would quote". So the AI keeps counting and the quoted number does not
move. The correction row's `original_net` is also snapshotted at correction time, so the audit
pair on the detail page (`net_count` vs `corrections[].original_net`) disagrees with itself.

**Evidence** (`proof2.py::test_c1`) — correct at 90 loaded, loading continues to 120, session
completes:

```
POST correction on an ACTIVE session -> 201
   AI net now 120, corrected_net 92, correction row original_net=90
   history 'final count = 120' finds it? False
   history 'final count = 92'  finds it? True
```

Fix: refuse with 409 unless `status in ("COMPLETED", "FAILED")`, the way `end_session` refuses a
second end, and hide the button until then. If correcting a live session is genuinely wanted,
re-snapshot `original_net` at finalization or store the correction as a delta — but the simple
rule is the FSD's.

### M2 — The STORAGE banner never says uploads have stopped, because the episode's message is written once and never updated

**File:** `app/services/retention.py:217-224`, against `alerts.py:145-149`.

`run_once` calls `open_alert("STORAGE", message=verdict.message)` on every cycle at ALERT *and*
STOP. `open_alert` folds a repeat into the row already open and returns it **without touching
`message`** — correct anti-flood behaviour for a fixed condition, wrong for a level that escalates.
A disk passes 90% before it reaches 95%, so the banner an operator reads at 96% is the one written
at 91%. STOP is the only level with a functional consequence (`create_upload` refuses with 507),
and it is the one that is never announced.

**Evidence** (`proof3.py::test_g1`):

```
at 91%: Storage 91% full — free space urgently.
at 96%: verdict.level = STOP | stop_uploads = True
        banner still reads: Storage 91% full — free space urgently.
        STORAGE rows open: 1
```

`test_a_storage_alert_is_raised_and_cleared_by_level` goes 96% → 10%, so it never crosses a
boundary upward and cannot see this. Fix: update `message`/`severity` when the level changes (or
close and reopen on a level change, which also gives the operator a dated record of each
escalation).

### M3 — The purge strips an unreviewed alert's evidence and leaves the alert asserting a complete clip, while the UI tells the reviewer none was ever saved

**File:** `app/services/retention.py:76-151`, against `alerts.py:270-279` and
`frontend/src/pages/Alerts.tsx:210-216`.

The FK direction is right and the sweep is safe — `ON DELETE SET NULL` keeps the alert (verified;
see "do not re-check"). What is missing is the record that anything happened. After a clip expires
at 90 days the alert still carries `extra = {"clip": "complete", "clip_coverage": 1.0}` while
`evidence_asset_id` is NULL, and the review queue renders the other branch: *"No evidence clip was
saved for this alert. Check the session's full video for the period around 09:06."* Both
statements are false, in opposite directions, and neither says "a complete clip existed and
expired on 12 November". The only record is a structlog line.

The sweep also does not consider `reviewed_at`. FS-604 says nothing auto-expires from the queue;
an alert that is still *in* the queue loses the evidence it exists to point at, on schedule.

**Evidence** (`proof1.py::test_p6`):

```
before purge: evidence_asset_id= 1 extra= {'clip': 'complete', 'clip_coverage': 1.0}
after purge:  evidence_asset_id= None reviewed_at= None extra= {'clip': 'complete', 'clip_coverage': 1.0}
```

Fix: in `purge_expired`, before deleting a `CLIP`, stamp the referencing alert with
`{"clip": "expired", "expired_at": …, "was": <previous value>}` — `_note_evidence` is already
exactly this operation — and render that branch in `Alerts.tsx`. Consider deferring expiry for
alerts with `reviewed_at IS NULL`, or at least reporting the count of such deletions in
`PurgeReport` so it is visible rather than inferred.

### M4 — FS-901 first/final vehicle images are produced by nothing, and unlike FS-902 the gap is not disclosed

**Files:** `app/models/tables.py:206`, `app/services/retention.py:48-50`,
`frontend/src/pages/SessionDetail.tsx:373-375`.

Only two code paths in the entire backend create a `MediaAsset`: `alerts.attach_evidence`
(`CLIP`, which B1 shows has no caller) and `uploads.create_upload` (`UPLOAD_SRC`). No
`IMAGE_FIRST` or `IMAGE_FINAL` row is ever written, and no code writes an image file at all — the
one `cv2.imencode` in `app/` is the MJPEG frame published to Redis with a 10-second TTL
(`camera_worker.py:301`). FR-1303 is a Must, FR-1301 lists both images as fields of the session
record, and the session-detail page has an `Images` panel that is permanently empty.

The retention engine is built around these rows — `PROTECTED_KINDS`, the "they are the evidence in
a gate dispute" docstring, five parametrised tests — protecting a kind that cannot exist. The
release notes' "deliberately not built" table names FS-902 and FS-806/807 but not FS-901, and the
capability table claims *"vehicle images and uploads never auto-expire"*, which reads as a
statement that vehicle images exist.

The concurrent uncommitted work in the tree adds `app/services/vehicle_images.py`, which looks
like this exact gap being closed; it is not part of `ac1a392` and is not reviewed here.

### M5 — The storage panel tells the operator the system is purging clips early to save space. It is not.

**File:** `frontend/src/pages/Settings.tsx:422-427` against `app/services/retention.py:87-99`.

```
WARN:  'Above 80% — the oldest clips will be purged sooner than their retention.'
ALERT: 'Above 90% — purging is aggressive; check retention settings.'
STOP:  'Above 95% — new recording is stopped to protect counting.'
```

`purge_expired` selects `retention_until <= now` and nothing else. There is no pressure-sensitive
path, no "purge the oldest first when above a threshold", and `PurgeReport` has no notion of
reclaiming space to a target. So at 85% and at 92% the system does exactly what it does at 5%, and
the operator is told the disk is being actively managed while it fills. The STOP line names
recording — which is disclosed as not built and whose `stop_recording` flag has no reader anywhere
(`proof2.py::test_s5`) — and omits the one thing that actually stops, uploads.

Fix: make the text match the engine ("expired clips are removed daily; nothing is deleted early"),
and say that uploads are refused at STOP. If early purge under pressure *is* wanted (BRD OQ-10
says "oldest expiring clips purged first"), it is a feature, not a caption. (`Settings.tsx` is
SAC-18's scope, and SAC-18 round 1 does not report this string — it is filed here because the
claim is about the retention engine, not about the screen.)

### M6 — `/api/storage` re-implements the FS-905 ladder, and no test pins any boundary in that copy

**File:** `app/api/routers/system.py:555-579`.

The endpoint computes `level` from `settings.storage.*` inline instead of calling
`storage_verdict`. Today the two agree exactly — I checked all seven boundary values in both
implementations (`proof2.py::test_s1`), and they are consistently inclusive (`>=`), matching
FS-905's 80/90/95. But the copy the dashboard reads has no test that would notice if it drifted:

* mutating `if used_pct >= thresholds.stop_pct` to `if False and …` (the meter can never say STOP)
  → **853 tests still pass**;
* mutating the WARN arm to `elif used_pct >= 99.9` → **853 tests still pass**.

The only test is `test_storage_reports_a_threshold_level`, which asserts
`body["level"] in ("OK","WARN","ALERT","STOP")` — true for every possible answer. The acceptance
record's NFR-401 = MET is backed by `assert verdict.level in (…)`, the same tautology.

Fix: call `storage_verdict(settings.media_root, …)` from the endpoint and return its level, so one
implementation serves the meter, the upload refusal and the retention worker. Then port
`test_levels_map_to_the_fs905_thresholds` to the HTTP layer.

---

## Minors

1. **`clips.pre_s` / `clips.post_s` / `clips.retention_days` are inert.** Nothing reads
   `settings.clips` except the ring's cross-section validator; `AlertService` hard-codes
   `10.0/10.0/90` as constructor defaults and both production instances take them. The values
   happen to match `config.yaml` today, so behaviour is right — but retuning `retention_days` to
   30 for the site's storage budget (OQ-10) changes nothing and reports nothing, which is exactly
   what the strict loader exists to prevent. Pass `settings.clips` in.
2. **`count_events.evidence_asset_id` has no foreign key at all** (`tables.py:163`, confirmed
   against the migrated database: no constraint). `EventDraft` carries the field,
   `events.py:148` writes it and `SessionDetail.tsx:330` renders a link from it, so when B1 is
   wired the purge will leave events pointing at deleted rows. Proven today by inserting the pair
   directly (`proof1.py::test_p7`): after the purge the event still names asset 2 and asset 2 is
   gone. Add the same `ON DELETE SET NULL` the alerts table has.
3. **An unreadable media root silences the guard.** `/api/storage` calls `shutil.disk_usage` with
   no error handling (500, and `App.tsx` then renders no storage badge at all), and `run_once`
   propagates the same error so `retention_worker_main` logs `cycle_failed` and sleeps six hours
   with no STORAGE alert (`proof2.py::test_s2/s3`). `create_upload` handles this correctly with a
   507 — copy that treatment to both. (SAC-13 R3 minor 4 covers the `mkdir` half of this.)
4. **Nothing measures the volume the database is on.** Both `disk_usage` calls measure
   `media_root`; compose puts Postgres on the named volume `pgdata`. A full database stops
   counting outright, and the meter reads whatever the media bind mount reads.
5. **`attach_evidence`'s silent early return is still there** (`alerts.py:231-232`): an
   unconfigured clip source returns `None` before any `_note_evidence`, against the module's own
   "never silently absent". Filed as SAC-13 R1-M1, re-filed as R2-M5, unchanged.
6. **The acceptance record contradicts the code on a legal obligation.** NFR-601's verdict says a
   DPDP decision to expire vehicle images is "a data change, not a code change" because "the
   retention engine already honours whatever `retention_until` those rows carry" — while the same
   test asserts `{"IMAGE_FIRST","IMAGE_FINAL"} <= PROTECTED_KINDS`, which means a `retention_until`
   on those rows is explicitly ignored (`retention.py:108`). Whichever behaviour is wanted, the
   record should not say the opposite of the assertion beneath it.
7. **`retention.unreviewed_count` has no caller** outside `test_alerts.py`.
8. **No index serves the banner query.** `ix_alerts_unreviewed` is partial on `reviewed_at`;
   `_find_open` and `/api/alerts?active=true` filter `ended_at IS NULL` and sort by `started_at`.
   With B2 in place the open-alert set never shrinks. A partial index on
   `(code, camera_id, session_id) WHERE ended_at IS NULL` would serve both — and, as SAC-13 R1
   noted, would close the check-then-insert race in `open_alert` at the same time.
9. **`attach_evidence` stamps `ts_start`/`ts_end` with `datetime.fromtimestamp(trigger_ts …)`**,
   i.e. assumes wall-clock. An upload or catch-up caller passing media time would store 1970
   timestamps. No such caller exists today; worth a line in the `ClipSource` protocol.
10. **Corrections have no idempotency.** A double-submitted form writes two identical rows,
    indistinguishable from a deliberate re-correction to the same value; `corrections` has no
    unique constraint and no index on `session_id`. Related, and deliberate as far as I can tell:
    `original_net` is always the AI net, so a second correction reads `199 → 205` rather than
    `200 → 205`. That matches the column's name and BR-23; it does not match FS-1001's "old value,
    new value" reading of the history. Worth one decision, recorded.
11. Still open from SAC-13 round 1, unchanged and re-confirmed in this scope: `purge_expired`
    unlinks across the whole batch and commits once at the end (minor 5), and 80% raises no
    STORAGE *record* (minor 6).

---

## Test gaps (mutation results)

Six mutations against the pristine tree, each run against `test_api.py` + `test_alerts.py` +
`test_acceptance.py` (141 tests) and, for the survivors, the full 853:

| Mutation | Outcome |
|---|---|
| `/api/storage` can never report STOP | **survived** |
| `/api/storage` can never report WARN | **survived** |
| `clip_retention_days` 90 → 36500 (clips never expire) | **survived** — only `retention_until is not None` is asserted |
| `close_alert` never sets `ended_at` | killed (7 tests) |
| a correction overwrites `loaded_count` | killed (4 tests) |
| protected kinds become deletable | killed (5 tests) |

The three survivors are the FR-1308 retention *period* and the FS-905 ladder the dashboard reads.
The BR-23 invariant and the retention whitelist are genuinely well guarded.

Two further gaps worth naming: `test_the_active_filter_is_independent_of_review_state`
(`test_api.py:673`) is order- and volume-dependent — it asks for the newest 200 alerts and its
fixture row is dated 09:10, so it fails once the shared database holds 200 newer open alerts; and
no test anywhere drives `add_correction` against a non-COMPLETED session (M1) or crosses a storage
boundary upward (M2).

---

## What I verified as correct — do not re-check

* **The FS-601 catalogue itself.** All ten codes present, banner strings verbatim against
  `docs/fsd.md:145-153`, red set exactly `{CAMERA_OFFLINE, MISSING_VIDEO, STORAGE, SYSTEM}`,
  clip-bearing set exactly the four uncertainty codes, and an unknown code raises rather than
  defaulting to orange. `spec_for` is called from `close_alert` too, so a typo cannot silently
  fail to close.
* **Episode semantics in `AlertService`.** One row for 50 repeats; a second episode after a close
  gets a new row; two cameras and two sessions never share an episode; `close_alert` on nothing
  open is a no-op; a backwards clock cannot store `ended_at < started_at`; closing does not touch
  `reviewed_at`; `active()` returns only open rows; a publish failure does not lose the row.
  Exercised directly, not only through the suite.
* **The evidence provenance branches.** complete / partial (`coverage < 0.999`, rounded to 3dp) /
  unavailable / failed-with-reason, and a clipless code is never asked for a clip and never
  reported as missing one. `raise_uncertainty` opens, closes and evidences in one call, leaving
  `reviewed_at` NULL. This is good work; it has no caller (B1).
* **`purge_expired` end to end.** The whitelist (`PROTECTED_KINDS` ∪ "not in `EXPIRABLE_KINDS`")
  genuinely refuses a stray `retention_until` on every protected kind; a NULL retention never
  expires; an unexpired clip is untouched; a row whose file is already gone is counted
  `missing_on_disk` and its row removed **without the sweep crashing or stopping**, so nothing
  after it goes unswept; an `OSError` on unlink keeps the row for the next run. I specifically
  re-ran the "file already deleted" and "unlink fails" cases the brief asked about.
* **Retention cannot cascade evidence away.** Against the real migrated database:
  `fk_alerts_evidence_asset … ON DELETE SET NULL`, so deleting an expired clip keeps the alert and
  the delete cannot fail on the constraint. `DELETABLE_KINDS` (`system.py:369`) excludes `CLIP`, so
  the API cannot delete an alert's evidence either. The defect is the missing record, not the
  direction (M3).
* **FS-905 ordering and boundaries.** `run_once` purges *before* measuring (I re-ran the ordering
  test and confirmed `disk_usage` is called exactly once, after the unlink). Both ladders classify
  79.9/80.0/89.9/90.0/94.99/95.0/100.0 identically and inclusively. `GuardVerdict` still has no
  field that could stop counting and the STOP message says "Counting continues."
* **`create_upload`'s use of the guard.** It measures `media_root` (where the file lands), refuses
  with 507 on `stop_uploads`, and fails closed on an unreadable root. SAC-13 R2-M8 is genuinely
  closed.
* **BR-23 at the column level.** Three corrections including 0 and 100 000 leave
  `(loaded_count, removed_count, net_count)` at `(10, 1, 9)` and the `count_events` rows untouched;
  `corrected_count` is the real DDL column; `CorrectionIn` bounds the value to 0…100 000 and a
  negative is a 422. A month later the AI's own figure is still answerable — the audit trail is
  sound. The problem is *which* session it may be applied to (M1).
* **`retention_worker_main`.** The interval-not-cron argument is right, the loop cannot die on a
  cycle failure, and a failed cycle does not skip the purge (the purge runs first).
* **Toolchain.** 853 backend tests pass on a private database, `mypy app` clean over 48 modules,
  `ruff check app` clean.
