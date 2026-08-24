# SAC-91 · solution note — the count-write identity was a per-session constant

**Ticket:** SAC-91 — "A single lost count raises one alert per frame, so the operator is told
six sacks were lost when one was."
**PR:** #23 · **Branch:** `fs604-alert-surface` · **Base:** `main` at `2d96fc7e`.
**Round four.** Head before this work: `f6166c8`.
**Date:** 2026-08-23.

SAC-91 was filed *during* the review of PR #23, and its fix is what rounds two, three and
four of that PR have been arguing about. This note covers round four. It does not replace the
round-three review, which stays where it is.

Also on this branch and unchanged by round four: `docs/failure-messages.md` rows **2j** and
**2l**, and **SAC-94** (the FS-604 alert *row* is still not reconciled — a separate change
with its own scheduling and idempotency questions).

## What round three found

Round three re-measured all seven gates, reproduced every number in the PR body, and
confirmed B2, M2, Mo1, Mi3, the coalescing, the migration and SAC-94. It returned **DO NOT
MERGE on one blocker and two majors.**

### B1 — the identity did not discriminate anything in production

The fix for round two's blocker keyed the count-write identity on **`draft.vehicle_label`**:
`count_integrity.VEHICLE`, `alerts.extra["vehicle"]`, `_outstanding_alert_query` and
`_durable_row_is_this_sack` all read that one field.

It is not per-truck. It is allocated **once per session** by
`session_store.allocate_vehicle_label`, travels through `session_manager` into the pipeline as
the single attribute `CameraPipeline.vehicle_label`, and `_draft` stamps that same string onto
every draft the session produces. `camera_worker.py` even constructs the pipeline with a
literal `vehicle_label="Vehicle 1"`.

So `_durable_row_is_this_sack` compared two copies of one string. It could not return
"different sack" for any two drafts a camera worker can emit, and the shipped behaviour was
byte for byte what it had been before the fix.

**The root cause, stated plainly:** a per-session constant was mistaken for a per-truck
discriminator. The counting engine's real per-truck key is `FsmEvent.vehicle_key`
(`counting_fsm` keys `(vehicle_key, "LOAD")` per track when it decides a count), and the
pipeline wrote it **only** into `count_events.extra["vehicle_key"]` — never onto the draft as
a field, and never onto the alert row.

### Why the suite did not catch it — the fixture defect

`test_alert_surface.py::_draft` hand-built `EventDraft` with a per-truck `vehicle` argument,
and the tests passed `"Vehicle 1"`/`"Vehicle 2"`/`"Truck A"`/`"Truck B"` **inside one
`session_id`**. That fixture was **more discriminating than production**. It exercised a
distinction the mill cannot make, so right and wrong produced different values in the tests
and the same value in the field.

The sharpest form: round three's mutation **B1d** (`_durable_row_is_this_sack` always returns
`True`) was "killed ×2" — and is *behaviourally identical to the shipped code* on every input
the pipeline can generate. The mutation that was killed is what production did.

### M-A — two crossings sharing the key still coalesced

`(camera, type, track, vehicle_key)` still folds two genuine crossings into one row.
`tracker.py` sets `_next_id = 1` at construction, so a camera-worker restart mid-session
reissues track ids while the session keeps its single label; and one truck can be attributed
two genuine crossings of one track. Two sacks lost, one row, `attempts: 2`, and the load
said it lost **one**.

### M-B — a non-object JSONB `extra` took the loads page down

`count_integrity` did `row.extra or {}` and then `.get`. `alerts.extra` is JSONB and permits
`null`, `1`, `"str"`, `[]`, `true`. Every **truthy non-object** was an `AttributeError` — HTTP
500 on the loads page, for every load on it, because of one malformed row.

### M-C — the index's worst case was written down nowhere

## Reproduced first, on `f6166c8`, before anything was changed

Against real PostgreSQL on a private container, with drafts built by `CameraPipeline._draft`
and a hard assertion that `app.__file__` resolves inside the worktree (see the hazard note at
the end).

| | before | after |
|---|---|---|
| **B1** two trucks, one track | `count_events=1`, `loaded=1`, **alert rows 0**, **sentence `None`** | 1 alert row, sentence present |
| **B2** two crossings, one track, one truck | **1 row**, `attempts: 2`, *"A sack…"* | **2 rows**, *"2 sacks…"* |
| **B3** `extra` = `1` / `"str"` / `true` | `AttributeError` | floor sentence, no crash |

For B3, `null` and `[]` happened to survive already — they are *falsy*, so `or {}` rescued
them. `1`, `"str"`, `true` and `[1,2,3]` did not. That is worth stating because it is why the
bug was invisible: the two shapes anyone would test by hand were the two that worked.

## What was changed

### 1 · `vehicle_key` is a first-class field, and the discriminator

`EventDraft.vehicle_key: str | None` — a field, not a key inside `extra`, so it reaches the
alert path at all. `CameraPipeline._draft` threads `event.vehicle_key` onto it.
`_raise_system_alert` writes it to `alerts.extra["vehicle_key"]`; `_outstanding_alert_query`
and `count_integrity.sack_key` key on it; `_durable_row_is_this_sack` compares it against
`count_events.extra->>'vehicle_key'`; `sessions._durable_sacks` builds the durable set from
the same field.

`vehicle_label` is still written onto the row — a reader of the FS-604 queue wants the load's
name — and is now part of **no key**. Its docstring says so, in the place where somebody
would otherwise reach for it again.

### 2 · The crossing completes the identity

`vehicle_key` alone is not a crossing (M-A). The identity is now
`(camera, event_type, track, vehicle_key, crossing_ts)`, where `crossing_ts` is the draft's
own instant, canonicalised to UTC by `count_integrity.crossing_stamp`.

**A retry is not a new crossing, and this is why the draft's instant is the right field.**
`SackPipeline` queues the draft *object* and `_drain_retry_queue` re-commits that same object,
so every attempt at one crossing carries the identical `ts` and still folds onto the row it
already wrote. The *attempt* time (`last_attempt_at`) would have broken exactly that — which
is a mutation below.

**The honest limit:** same truck, same track, **same instant** is the one case the key cannot
separate, and it is also indistinguishable from a retry. It coalesces, and the load reports
one sack. That choice is deliberate — not multiplying a retry into a count is the whole of
SAC-91 — and it is now a named test rather than something to rediscover from the key.

### 3 · A malformed `extra` degrades instead of crashing

`count_integrity._extra` returns the row's `extra` only when it `isinstance(…, dict)`. A
malformed row now means "this row tells me nothing": the message-prefix fallback still
recognises the fault, `sack_key` returns no identity, and the load's sentence becomes the
**floor** form. Missing information is surfaced as missing — not as a crash, and not silently
as fine.

### 4 · A row that cannot name its crossing makes the answer inexact

New, and a consequence of 2. A row lacking `vehicle_key` or `crossing_ts` — an older build's
row, or a malformed one — still counts as a lost sack, but it cannot be told apart from a
second crossing of the same track. `is_discriminating` says so and `outstanding` turns the
sentence into the floor form. Reporting a floor as a precise figure is how two lost sacks read
as one; this is Mo1's rule applied to the new shape.

### 5 · The fixtures build inputs the way production does

`test_alert_surface.py::_draft` now calls **`CameraPipeline._draft`**. A fixture can therefore
express only what a camera worker can express: one `vehicle_label` per session, `vehicle_key`
as the per-truck discriminator, the frame's instant as the crossing. **A `_draft` that stops
threading `vehicle_key` now fails these tests instead of passing them** — mutation B1-m1 below.

## M1 — the worst case, and three measurements that disagree

Both now in the migration docstring `a2c9e15b7d34`, which is where a reader of the index
will see them.

**The worst case.** The index's justification rests on "a load carries a handful of SYSTEM
rows". Where one load holds a large share of the table's SYSTEM rows the composite still
matches all of them, and every match costs a heap fetch and a JSONB extraction. Round three's
reviewer measured **+16.7 ms per counted sack with the index present** (200 000 rows all on
the load being counted) against +2.10 ms for the same table spread over 2 000 loads — about
**8×** the post-fix cost the PR presents. Not reachable as literally measured, but the cost is
continuous in rows-per-load, `UNCERTAIN_CROSSING` rows are per crossing, and FS-604 expires
nothing.

**The disagreement.** Three measurements of the same quantity — added ms per counted sack,
no index, realistic spread:

| measured by | added per sack |
|---|---|
| round two's review | **+31.99 ms** |
| round three, PR author | **+51.5 ms** |
| round three, reviewer | **+18.6 ms** |

**Range: roughly +19 ms to +52 ms**, on shared hosts of unstated and differing parallelism and
cache warmth. All three agree on the sign, on the plan (`Parallel Seq Scan` without the index,
sub-millisecond lookup with it) and on the conclusion that the index is required. The change
is justified by the plan, not by any one number.

**I did not add a fourth measurement, deliberately.** My conditions would have been a fourth
shared host under other agents' load; another absolute would have narrowed nothing and would
have presented as settled a figure the first three show is host-dependent. An honest range
beats a confident single number. The measurement conditions of the three above are as their
authors stated them; I did not independently re-verify any of the three.

## Mutations

Nine, all against `tests/test_alert_surface.py`, each applied to the committed tree and
reverted by `git checkout --`. Classified by **runner exit code**. Every log carries **zero
`ERROR` lines, zero `pytest-of-root` collisions and zero `OperationalError`s**, so no verdict
below rests on a shared-basetemp or dead-database signature.

| # | Mutation | Exit | Killed by | Failure |
|---|---|---|---|---|
| B1-m1 | `pipeline._draft` stops threading `vehicle_key` | **1** | 16 tests | `assert 'At least 2 sacks…' == 'A sack counted…'` |
| B1-m2 | the alert row records the session label as the truck | **1** | 11 tests | `assert None is not None` |
| B1-m3 | the durable check ignores which truck | **1** | `test_two_trucks_on_one_track_at_one_INSTANT_are_still_two_sacks` | `the stored row is a DIFFERENT truck's sack — this count was dropped` |
| B1-m4 | the coalescing key drops the truck | **1** | `test_one_sacks_write_landing_does_not_clear_another_sacks_loss` +2 | `a different sack's success is not this sack's recovery` |
| B2-m1 | the coalescing key drops the crossing | **1** | `test_two_crossings_of_one_track_on_one_truck_are_two_rows` | `two crossings, two rows — not one row saying 'attempts: 2'` |
| B2-m2 | `sack_key` drops the crossing | **1** | 21 tests | `assert 'At least one…' == 'A sack count…'` |
| B2-m3 | `crossing_ts` becomes the ATTEMPT time | **1** | 11 tests | `assert None is not None` |
| B3-m1 | `_extra` goes back to `row.extra or {}` | **1** | `test_the_sentence_survives…[1]`, `[str]`, `[True]` | `AttributeError: 'int' object has no attribute 'get'` |
| B3-m2 | a malformed `extra` is treated as an exact count of one | **1** | `test_a_row_with_no_crossing_makes_the_answer_inexact` | exact sentence where the floor form is required |

### B1-m3 SURVIVED on the first attempt, and that is the finding worth keeping

Deleting the `vehicle_key` comparison from `_durable_row_is_this_sack` passed all 65 tests.
Every other test in the file gives its two trucks two different crossing instants, so the
*crossing* comparison caught the mutation and the *truck* comparison was never exercised at
all. Half the identity was unpinned.

That is the same shape as the defect this round exists to fix — a guard whose justification
rests on something else being tested — so it got its own test: two drafts that share an
instant and differ only in truck. B1-m3 is now killed by name.

Recorded rather than tidied away, because "all mutations killed" was true of round three too.

## Gates

Exit codes read directly with `echo $?`, never through a pipe. Private postgres on
`127.0.0.1:55423` and redis db 12 on a private container, both created for this work and
removed afterwards; `fresh_migrated_engine` never pointed at the live stack.
`--basetemp=/tmp/pytest-pr23r4` throughout. `PYTHONDONTWRITEBYTECODE=1`.

| Gate | Round three | Now | Exit |
|---|---|---|---|
| `python3 -m pytest -q` | 1999 passed, 8 skipped | **2026 passed, 8 skipped** | **0** |
| `python3 -m mypy app` | clean, 68 files | no issues in **68** source files | **0** |
| `ruff check backend` | clean | All checks passed | **0** |
| `ruff format --check backend` | 151 files | **151 files already formatted** | **0** |

+27 tests. Zero `ERROR` lines, zero `pytest-of-root` collisions, zero `OperationalError`s in
the full run.

## Not done

* **Frontend gates not run.** `vitest`, `tsc` and the Chromium rendering pass are round
  three's numbers, not re-measured here. No frontend file was changed in round four — the
  eight surfaces read `count_integrity` as an opaque string and the identity change does not
  reach them — but "unchanged" is an argument, not a measurement, and it should be treated as
  one.
* **No fourth M1 measurement**, deliberately; see above.
* **SAC-94 untouched.** The FS-604 alert *row* is still not reconciled, so the queue and the
  load's page can still contradict each other about one load. Its ticket already scopes it.
* **The SAC-94 ticket text still misstates the identity** as "(camera, event type, track,
  vehicle)". Round three flagged this as a minor. Not corrected here: this note is the
  correction of record, and editing another ticket's text was outside what round four was
  asked to change.
* **Row 2k** and **2o, 3h, 5a, 5c, 5d** — unchanged, §8's reasoning still stands.
* **CI job logs** — still unreadable. See below.

## Two hazards worth recording

**The editable install resolves `app` to the MAIN checkout.** `import app` from a script run
by path gives `/home/user/SackDetection/backend/app` — i.e. `origin/main`, not the branch.
`pytest` is unaffected because rootdir wins, so a green suite can coexist with a repro script
that is measuring `main` and therefore proves nothing. Confirmed directly: the same script
resolved to `main` without `PYTHONPATH` and to the worktree with it. Every script written for
this round asserts `app.__file__.startswith(<worktree>)` and imports a symbol that exists only
on this branch.

**Two error signatures that will invent a passing mutation table.** ~401 errors with
`FileNotFoundError: /tmp/pytest-of-root/pytest-N` is two runs sharing a basetemp; ~663 errors
with `psycopg.OperationalError: Connection refused` is the database being gone. Both give exit
1 for reasons unrelated to a mutation, so a *surviving* mutant reads as killed. Every mutation
log above was checked for both, and for `ERROR` lines, and all nine came back zero.

## Files changed in round four

| File | Why |
|---|---|
| `backend/app/services/count_integrity.py` | `VEHICLE_KEY`, `CROSSING_TS`, `crossing_stamp`, `is_discriminating`, `_extra`; `SackKey` is a 5-tuple; `sack_key` and `outstanding` rewritten; `VEHICLE` demoted to a label |
| `backend/app/services/events.py` | `EventDraft.vehicle_key`; the coalescing key, the durable check and the written row all key on truck + crossing |
| `backend/app/vision/pipeline.py` | `_draft` threads `event.vehicle_key` onto the draft |
| `backend/app/api/routers/sessions.py` | `_durable_sacks` builds the 5-tuple from `count_events` |
| `backend/tests/test_alert_surface.py` | `_draft` goes through `CameraPipeline._draft`; `_lost_sack` writes the new shape; +27 tests |
| `backend/alembic/versions/a2c9e15b7d34_…py` | M1's worst case and the three-way measurement disagreement |

## Round five

Four residuals. Three of them are holes in the **evidence** rather than in the behaviour —
mutations that should have died and did not — and one is two guards that could not fire. The
only production change is the removal of those two guards; everything else is tests and this
note.

Mutations this round were applied to the working tree and restored from an **in-memory copy of
the original bytes in a `finally` block**, never with `git checkout --`, and the harness
re-reads `git status --porcelain` afterwards and refuses to report a verdict if the path is
not back to where it started. Round four used `git checkout --`; a live mutation was found
still applied in a killed agent's worktree on 23 August, so the restore has to be the thing
that cannot be skipped.

### 1 · The identity had four of its five components pinned, not five

`SackKey` is `(camera, event_type, track, vehicle_key, crossing_ts)`. Each component was
blinded **on both sides of the durable join** — `count_integrity.sack_key` (the alert side)
and `sessions._durable_sacks` (the `count_events` side) — because changing one side alone
breaks the join rather than removing a discriminator, and is then killed by the two
join-consistency tests, which proves nothing about identity. That mistake was made first and
is recorded here: substituting `"SACK"` on the alert side only died on
`test_the_join_runs_over_the_named_sacks_and_not_a_loads_event_log`, whose expected tuple is a
literal.

Each blinded component was also given the value the existing literal assertions spell out
(`"LOAD"`, `"veh-1"`, the `TS` stamp), so a kill could only come from a test that genuinely
varies that one component, never from tuple shape.

| Component | Blinded on `dcf7179` | The single test that pins it |
|---|---|---|
| `camera` | KILLED | `test_the_same_track_on_two_cameras_is_two_sacks` |
| `event_type` | **SURVIVED** | **nothing pinned it** — closed here by `test_a_load_and_a_remove_on_one_track_at_one_instant_are_two_sacks` |
| `track` | KILLED | `test_two_lost_sacks_are_two_and_not_a_count_of_attempts` |
| `vehicle_key` | KILLED | `test_two_sacks_lost_on_one_track_are_two_sacks` |
| `crossing_ts` | KILLED | `test_two_crossings_of_one_track_on_one_truck_are_two_rows` |

`event_type` survived the **full** suite — 2026 passed, 8 skipped, exit 0 — and it survived in
**all three** places the type is compared: the identity above, the alert row's coalescing key
in `_outstanding_alert_query`, and the row lookup inside `_durable_row_is_this_sack`. One gap,
three symptoms.

It survived for one reason: of the sixty-seven tests in `test_alert_surface.py` exactly **one**
ever produced a `REMOVE`, and it asserts the value the writer put in `extra` rather than
anything a key does with it. Nothing anywhere put a LOAD and a REMOVE in collision.

Reachable, and not obscurely. `counting_fsm` keys `(vehicle_key, kind)` per track, so one
truck on one track is exactly where a LOAD and a REMOVE both come from, and `draft.ts` is
`frame.ts` — two decisions inside one tick of a coarse clock carry the same instant. Then
camera, track, truck and crossing all match, only the type differs, and a sack put on and a
sack taken off are one row, one identity, **one sack**. Which is the wrong number, in the one
colour reserved for saying a number is wrong.

### 2 · `_durable_row_is_this_sack` — the third pair-covering hole in one function

Round four found that deleting the **truck** comparison survived, because every test that
expects that predicate to say "not this sack" gave its two drafts two different crossings. It
fixed that with `test_two_trucks_on_one_track_at_one_INSTANT_are_still_two_sacks` and left the
mirror image standing: replacing the **crossing** comparison with `return True` survived the
full suite, because every such test now gives its two drafts two different *trucks*.

Each half was covering for the other, so a single mutation to either survived. Measured on
`dcf7179`: `durable-drop-truck` KILLED (round four's test), `durable-drop-crossing` SURVIVED
at 2026 passed / 8 skipped / exit 0.

Two tests close it, mirroring round four's pair: the predicate called directly over two drafts
that share a truck and a track and differ only in the crossing, and the same situation end to
end so the cost is stated in sacks rather than in booleans.

**The rule, since this is the third hole of this shape in this one function:** an identity of N
components needs N mutations, each varying exactly one component, and no existing test may
vary two. A test that varies two components cannot tell you which comparison answered.

### 3 · Two dead guards, removed

Round four added `if stored_ts is None: return False` to `_durable_row_is_this_sack` and
`… if event_ts is not None else None` to `_durable_sacks`. `count_events.ts` is **NOT NULL** in
all four places it is stated, verified for this note rather than taken on trust:

| Where | Evidence |
|---|---|
| Model | `backend/app/models/tables.py:399` — `mapped_column(DateTime(timezone=True), nullable=False)` |
| DDL | `docs/tdd.md:203` — `ts TIMESTAMPTZ NOT NULL` |
| Migrations | `9da8f9030fd9_initial_schema_tdd_s5.py:187` creates it `nullable=False`; it is the only migration that mentions the column, and no migration alters it |
| The live database | `information_schema.columns` → `ts | NO` |

So neither guard can ever be the reason anything is rejected. Both were also empirically dead:
deleting each one survived. Their comments describe the line **above** them — the `vehicle_key`
comparison, and `_durable_sacks`' note that a stored event with no `vehicle_key` yields `None`
in that position — which is what made them read as though they belonged.

A dead guard has now been found six times on this project, and once the commit that removed one
introduced another, so each removal leaves a note saying why there is no check, and **no guard
was added anywhere in this round's diff**: the only non-comment production line added is the
now-unconditional `count_integrity.crossing_stamp(event_ts)`.

### 4 · A failed presence write degrades a load's sack count from exact to a floor

Not a defect, and deliberately not fixed — recorded because it is user-visible and nobody had
written it down.

`_presence_draft` (`pipeline.py:1310`) builds HUMAN/VEHICLE/ANIMAL events and passes **no**
`vehicle_key`, because there is no truck behind a presence sighting. When such a write fails,
`_raise_system_alert` writes `extra["vehicle_key"] = None`, so `sack_key` returns an identity
that `is_discriminating` rejects. `outstanding` then counts that row among the identified sacks
**and** sets `blurred`, so the load's sentence changes form. Measured:

| Rows outstanding on the load | `Outstanding` | Sentence |
|---|---|---|
| one lost sack, identity written | `sacks=1, exact=True` | *"A sack counted on this load could not be saved…"* |
| that sack **+ a failed presence write** | `sacks=2, exact=False` | *"At least 2 sacks counted on this load could not be saved, and the record does not say how many…"* |

The presence row's key is `(1, 'HUMAN', 9, None, '2026-08-14T10:00:00+00:00')` and
`is_discriminating` is `False`.

Two things are true about that and both matter. It is the **conservative** direction — the
floor never understates the shortfall, and `max(identified, 1)` still stops an identity-less row
adding to a floor already established — so it is not a defect to fix, and forcing it back to
`exact` would be review Mo1 reintroduced. But a lost *human* sighting does raise a *sack* floor
by one and does turn an exact sentence into a floor, and an operator reading *"At least 2
sacks"* over one lost sack and one lost person is reading a number the record does not support
in the way the words suggest. Left as it is, stated here, and left to SAC-94's reconciliation
rather than patched in the sentence.

### Mutations

Fourteen, all on this session's own database and redis db 7. Every log was grepped for
**seven** false-result markers — `UndefinedTable`, `DeadlockDetected`, `model_versions`,
`FileNotFoundError`, `pytest-of-root`, `Connection refused`, `OperationalError` — and every one
came back zero, so no verdict below rests on an environment signature. "Before" verdicts were
measured with this round's tests reverted, so a hole is measured against the tree as it
actually was.

| # | Mutation | Before | After | Killed by | Failure |
|---|---|---|---|---|---|
| r5-1 | `event_type` blinded in the identity, both sides | **SURVIVED** (full suite) | KILLED | `test_a_load_and_a_remove_on_one_track_at_one_instant_are_two_sacks` | `two sacks, two sack identities, got {(1, 'LOAD', 8, 'veh-A', …)}` · `assert 1 == 2` |
| r5-2 | the coalescing key drops `event_type` | **SURVIVED** | KILLED | same test | `a lost LOAD and a lost REMOVE are two episodes, not one row saying 'attempts: 2'` · `assert 1 == 2` |
| r5-3 | the durable row lookup drops `event_type` | **SURVIVED** | KILLED | `test_the_durable_check_will_not_let_a_stored_load_vouch_for_a_remove` | `the stored row is a LOAD — this REMOVE was never stored` · `assert True is False` |
| r5-4 | the durable check drops the crossing (`return True`) | **SURVIVED** (full suite) | KILLED | `test_the_durable_check_says_no_for_a_different_crossing_of_one_truck` + `test_a_second_crossing_refused_as_a_duplicate_is_still_its_own_lost_sack` | `the stored row is a DIFFERENT crossing of the same truck` · `assert True is False`; and `assert 0 == 1` |
| r5-5 | the durable check drops the truck | KILLED | KILLED | `test_two_trucks_on_one_track_at_one_INSTANT_are_still_two_sacks` | round four's test, re-derived |
| r5-6 | the coalescing key drops the crossing | KILLED | KILLED | `test_two_crossings_of_one_track_on_one_truck_are_two_rows` | `two crossings, two rows…` · `assert 1 == 2` |
| r5-7…10 | `camera` / `track` / `vehicle_key` / `crossing_ts` blinded in the identity | KILLED | KILLED | see the table in §1 | — |
| r5-11 | `if stored_ts is None` deleted | **SURVIVED** | n/a — guard removed | — | dead, see §3 |
| r5-12 | `event_ts is not None` deleted | **SURVIVED** | n/a — guard removed | — | dead, see §3 |

The two guard mutations have no "after" column because the guards no longer exist; that the
full suite passes without them **is** the deadness result.

### Gates

Exit codes read directly with `echo $?`, never through a pipe or `tail`.
`--basetemp=/tmp/pytest-pr23r5b`, `PYTHONDONTWRITEBYTECODE=1`, `app` asserted to resolve inside
the worktree before every run.

| Gate | Round four | Now | Exit |
|---|---|---|---|
| `python3 -m pytest -q` | 2026 passed, 8 skipped | **2030 passed, 8 skipped** | **0** |
| `python3 -m mypy app` | 68 files | **68 source files** | **0** |
| `ruff check backend` | All checks passed | **All checks passed** | **0** |
| `ruff format --check backend` | 151 files | **151 files already formatted** | **0** |

+4 tests. Frontend not re-run: round four did not change it and neither did round five, and a
reviewer has it at `tsc --noEmit` exit 0 and `vitest run` 338 passed / 10 files.

### A third false-result signature, and it is the dangerous one

The two in round four's note give exit 1 for reasons unrelated to a mutation, so a surviving
mutant reads as killed. There is now a third, and it does not announce itself in the error
count: **four agents were given the same `DATABASE_URL`, and `fresh_migrated_engine` drops the
schema of whatever database it names.** A concurrent suite therefore rebuilds the schema under
a running one.

It was hit on the first baseline run of this round: 8 failures, all in `tests/test_session_store.py`,
all `psycopg.errors.UndefinedTable: relation "sessions" / "loading_areas" / "alerts" does not
exist` — on a tree with **no changes at all**. The module passed on its own seconds later.
`pg_stat_activity` and a second database named for another agent's ticket confirmed the shared
instance. Every measurement in this round was taken after moving to this session's own database,
and the corrupted baseline was discarded rather than reconciled.

**Read the error text, never the count.** 8 failures looks like a small real regression; 401 and
663 look like catastrophes. All three are the environment. The markers to grep are
`UndefinedTable` and `DeadlockDetected` on tables the change does not touch,
`FileNotFoundError: /tmp/pytest-of-root/pytest-N`, and `OperationalError: Connection refused`.

**And a fourth, which is a wall clock rather than a database.** One full run came back `2
failed, 2028 passed`: `NFR-101` measured *"worst commit+publish was 514.7 ms"* against a 250 ms
budget, which then failed `test_nothing_is_reported_as_not_met` as well. Nothing in this round's
diff can affect commit latency — two comment-only production edits, four tests and two
documents — and the same suite had already passed at 2030 twice on this tree. `tests/test_acceptance.py`
re-run on its own: **23 passed**, and the full suite re-run: **2030 passed, exit 0**. The box has
four cores and was running three other agents' suites; `/proc/loadavg` was 1.69 over fifteen
minutes. A performance budget measured in wall-clock milliseconds on a shared box is a
**flaky-fail**, not a flaky-pass, so it cannot manufacture a false mutation kill the way the
other three can — but it will happily fail a gate, and the honest reading is the error text
(`514.7 < 250.0`) rather than the failure count.

**Round four's editable-install hazard reproduced exactly**, and it is worth restating because
it fails loudly only by luck. A script run as `python3 /path/to/script.py` puts the script's own
directory on `sys.path[0]`, so `import app` resolved to `/home/user/SackDetection/backend/app`
— the main checkout — and `from app.services import count_integrity` raised `ImportError`
*because that module does not exist on `main`*. Had the module existed on both, the script would
have silently measured `main`. Running the same file as `python3 - < script` from the backend
directory resolved it to the worktree.

### Files changed in round five

| File | Why |
|---|---|
| `backend/app/services/events.py` | the dead `stored_ts is None` guard removed, with a note saying why there is no check |
| `backend/app/api/routers/sessions.py` | the dead `event_ts is not None` conditional removed, likewise |
| `backend/tests/test_alert_surface.py` | +4 tests: `event_type` pinned on its own in two places, and the crossing half of `_durable_row_is_this_sack` pinned in two |

### Still not done

* **SAC-94 untouched**, and its ticket text still misstates the identity. Round four's
  reasoning stands: this note is the correction of record.
* **No fourth M1 measurement.** The three that disagree are round four's and are left alone.
* **Row 2k** and **2o, 3h, 5a, 5c, 5d** — unchanged.
* **CI** — the pre-existing failure on every branch including `main` (jobs created, never
  executed, `get_job_logs` 404, zero billable ms) is SAC-77 and was not investigated here.
