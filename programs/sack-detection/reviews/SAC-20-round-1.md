# SAC-20 · independent review round 1 — CHANGES REQUESTED

Reviewer: independent review agent (did not author this code)
Branch: `feature/SAC-13` · **HEAD reviewed `ac1a392`** ("Review rounds 1-2: close the ten
outstanding majors")
Baseline as found: **853 backend tests green in 13 s**, `tests/test_acceptance.py` 23/23 green.
Tree left as found (`docs/acceptance-report.json` was already dirty on arrival — the harness
rewrites it on every run; see m6).

Scope: `backend/tests/test_acceptance.py`, `backend/tests/fixtures/scenarios.py`,
`docs/acceptance-report.json`, `docs/test-exit-report.md`, `training/evaluate.py`,
`training/export.py`, `training/register.py`, `backend/app/api/deps.py::is_bring_up`, and the
BRD §17 scenario coverage in `backend/tests/test_pipeline.py`.

Proof file: `.../scratchpad/SAC-20-proof-backend.py` (drop into `backend/tests/`; both tests
fail on `ac1a392`). Mutation drivers: `.../scratchpad/run_mutations.py`, `run_fidelity.py`.
Everything below was run against a real migrated PostgreSQL on an isolated database
(`sac20_review`) — the shared `sackcount_test` is in use by a concurrent session and produces
unrelated intermittent failures.

*Tree state:* other sessions are working in this checkout and modified files under
`backend/app/`, `backend/tests/` and `training/export.py` while I was reading. Every finding
below was re-verified against `ac1a392` and against the live tree at the time of writing;
`test_acceptance.py`, `fixtures/scenarios.py`, `deps.py`, `evaluate.py`, `register.py`,
`synth/generate.py` and `test-exit-report.md` are all untouched. The one place in-flight work
overlaps a finding is noted inline (M3).

**Verdict: CHANGES REQUESTED. Three blockers, six majors.**

The honest parts of this work are genuinely good and I want to say so before the findings.
`CANNOT_VERIFY_HERE` as a first-class verdict, `needs` as a required field, the refusal to
compute M1–M3 from generated scenes, and §5.4 of the test-exit report ("Every accuracy figure
in this repository comes from synthetic data. None of it is evidence about this mill") are the
right instincts, stated plainly. Question 7 of my brief — does the report let the project read
as production-validated — is answered **no**: §5 and §6 are blunt, and the recommendation is
"pilot in bring-up mode", not "ship".

The problem is one level down, and it is the same shape three times: **the thing that decides
is trusted, and the thing that would check the decider does not exist.** `is_bring_up` trusts
`metrics["verdict"]`; `register.py` claims to be the thing that makes that field trustworthy
and is not; `evaluate.py` decides "real vs synthetic" from a path substring the project's own
generator does not guarantee; `export.py` publishes `parity_ok` from a function that returns
1.0 over an empty set. None of those four deciders has a single test. A 19-byte file gets you
"Counts will be presented as valid."

Measured: the acceptance harness kills **2 of 14** mutations (14%); the full suite kills 10 of
14 (71%); the BRD §17 scenario suite kills **1 of 7** plausible counting-engine regressions
(14%). Tables at the end.

---

## Blockers

### B1 — `register.py` will stamp any hand-written `PASS` onto any engine path, and the shipped runbook makes it happen by accident

`is_bring_up` treats a recorded verdict as final (`deps.py:76-78`), by design, and every
banner surface reads it: `/api/health.bring_up_model`, `SessionDetail.bring_up_model`, the live
WS `hello`, and `validated` in `GET /api/models`. `register.py`'s docstring says it is the
thing that makes that field safe:

> copies the verdict from `evaluate.py`'s own report and **refuses to accept one on the command
> line** … A `PASS` typed by hand for a model that never earned it is the one lie this system
> cannot detect.

It refuses the *flag* and then reads the same value out of a file it does not authenticate.
Run, verbatim, against a migrated database:

```
$ printf '{"verdict": "PASS"}' > handwritten.json     # 19 bytes
$ python3 training/register.py --name totally-unevaluated-model \
    --engine /does/not/exist/sack.engine --report handwritten.json --activate
registered model_versions id=1 name=totally-unevaluated-model active=True
verdict from handwritten.json: PASS

The bring-up banner will be CLEARED. Counts will be presented as valid.
```

No precision, no recall, no `dataset_is_synthetic`, no `meets_numeric_floor`, an engine path
that does not exist. Nothing checks any of them, and there is **no test of `register.py` at
all** — MUT14 (deleting the `verdict not in ("PASS","FAIL","BRING_UP")` guard entirely)
survives all 853 tests.

That is the deliberate-lie path, and the docstring's own framing arguably accepts it. What
makes this a blocker is that **the accidental path is wide open and is what the runbook
tells the operator to do.** `ops/install.md` §3b:

* step 2: `python3 training/evaluate.py --weights … --data <data.yaml>` — no `--report`, so it
  writes `evaluate.py`'s default, **`training/artifacts/evaluation.json`** (`evaluate.py:95`);
* step 5: `python3 training/register.py … --report training/artifacts/eval.json` — a different
  file, which is also `register.py`'s own default (`register.py:43`).

So the documented sequence either fails at step 5 ("no evaluation report at …/eval.json") or —
if an `eval.json` from *any* previous evaluation is sitting in `training/artifacts/`, as one is
in this repository right now — silently registers **the previous model's verdict against the
new engine path**. `register.py` never compares `metrics["weights"]` or `metrics["onnx"]` with
`--engine`, and never looks at the report's `evaluated_at`. An operator who once evaluated a
real mill set to `PASS` and later trains a replacement gets a cleared banner for a model that
was never evaluated, with no lying and no deviation from the runbook.

Also in this path: `register.py` never reads `training/artifacts/export.json` or its
`parity_ok`. Runbook step 3 says export "fails the build if they disagree", but nothing stops
step 5 when step 3 exits 1 — so a model whose ONNX export failed parity registers normally.

Suggested shape of a fix (all cheap, all in `register.py`): make the two default `--report`
paths the same file and fix the runbook; refuse `PASS` unless the report also carries
`meets_numeric_floor: true`, `dataset_is_synthetic: false`, and `precision`/`recall` at or
above the floors; require `--parity-report` with `parity_ok: true` when activating; and refuse
when the report's `weights`/`onnx` cannot be related to `--engine`.

### B2 — `looks_synthetic` rests on the substring "synth", and the project's own generator does not stamp the dataset as synthetic

`evaluate.py`'s whole claim — repeated in the acceptance report's NFR-204 `needs` field
("`training/evaluate.py` on that set — it returns PASS only for real data") and in the
test-exit report ("returns `BRING_UP` for synthetic data however good the numbers are") — is
`looks_synthetic()`. It is true of exactly one input: a path containing "synth", or a
`data.yaml` carrying `synthetic: true`.

`training/synth/generate.py` writes neither. Its `data.yaml` (lines 61-69) contains only
`path`, `train`, `val`, `test`, `names`. The only reason the shipped dataset is caught is that
its default `--out` happens to be `training/dataset/synth`. Measured:

```
$ python3 -c 'from evaluate import looks_synthetic; ...'
generator output written to /tmp/tmpu6ghtm1w   (identical structure, different --out)
looks_synthetic -> False
shipped training/dataset/synth/data.yaml -> True
```

So `python3 training/synth/generate.py --out training/dataset/v2` — a normal thing to do when
regenerating — produces a purely synthetic dataset that `evaluate.py` treats as real. Train and
test splits come from the same generator, so ≥ 0.97/0.97 on it is a realistic outcome (the
current under-trained model already reaches 0.92/0.98 on the vehicle class). The verdict
becomes `PASS`, `register.py` copies it, `is_bring_up` returns False, and the banner clears on
every screen for a detector that has never seen the mill.

Two aggravating details:

1. The docstring's justification is **inverted**. "A dataset is treated as real unless its path
   or its `data.yaml` says otherwise, so the failure mode is a *harder* gate rather than an
   accidental pass." Defaulting *unknown* to *real* is precisely the accidental-pass direction:
   real is the certifiable class. The safe default is synthetic-unless-proven-real.
2. **MUT6 — `looks_synthetic` hard-coded to `return False` — survives all 853 tests.** Nothing
   anywhere imports `evaluate`. The function the entire NFR-204 story leans on has zero
   coverage, and the only training-side tests (`test_export_parity.py`) import `_agreement`,
   `_iou`, `MIN_IOU`, `MIN_AGREEMENT` from `export.py` and nothing else.

Note for the record: SAC-13 round 1 listed `is_bring_up` under "do not re-check" and I have not
re-litigated its priority order — it is right, and MUT5/MUT12 (removing the synthetic-marker
block; loosening the numeric floor) are both killed by `test_api.py::TestBringUpRule`. This
finding is about the *producer* that review checked it against, and about `register.py`, which
did not exist at that time (`b3c60f4`, two commits later).

### B3 — BRD §17's "pre-existing sacks" row is not exercised anywhere, and behind that gap FS-404 is unwired: a sack already on the bed is counted as a load

`fixtures/scenarios.py` presents itself as "The BRD §17 conditions expressible off-site".
Pre-existing sacks are expressible off-site — it is one waypoint — and it is absent. That
absence hides a live defect. Proven end to end through the real pipeline (MP4 decode →
sampler → tracker → FSM → `EventCommitter` → PostgreSQL), one sack held at `INSIDE` from
frame 0, never moving:

```
pre-existing sack -> durable events ['LOAD'], session net_count 1
AssertionError: FS-404 violated: a sack already on the bed produced ['LOAD']
```

FS-404 says such a sack is registered as a ghost with count contribution 0. The mechanism
exists at both ends and is not connected:

* `SessionCoordinator._collect_ghosts` (`services/sessions.py:973`) builds `GhostRegistration`
  rows and puts them on the result; `sessions.py` mentions `ghosts` 18 times.
* `CountingFsm.register_ghost` (`counting_fsm.py:226`) is called from **zero** production
  modules — only `tests/test_sessions.py` and `tests/test_counting_fsm.py`.
* The assignment payload the workers subscribe to (`session_manager._publish`, lines 208-232)
  carries `session_id`, `vehicle_label`, `status`, `primary_camera_id`. No ghosts. The intent
  cannot cross the process boundary even in principle.
* `camera_worker.py:148` *relies* on the mechanism in prose: "no session means no load is in
  progress, and FS-404's ghost registration covers sacks already inside when one opens."

`test_first_sighting_inside_zone_starts_crossing` (`test_counting_fsm.py:125`) already proves
the consequence at unit level: a sack first seen inside the zone enters CROSSING and commits a
LOAD after dwell. So every truck that arrives with sacks on it starts the session by
over-counting by that many, and `docs/traceability.md` marks FS-404 **COVERED** by code and
tests. My S7 mutation confirms the direction: making `register_ghost` a no-op changes nothing
observable in the §17 scenario suite (killed only by the FSM unit tests that call it directly).

I accept the wiring fix may belong to the session-coordinator story rather than to SAC-20. The
blocker I am filing is the acceptance one: **a named §17 acceptance row has no scenario, no
verdict, and no recorded gap, and the missing scenario is exactly the one that would have
caught this.** Whichever ticket wires it, this suite must have the case before §17 can be
signed.

---

## Majors

### M1 — Four acceptance verdicts describe evidence the harness did not gather

Run the harness alone and mutate:

* **MUT10 — the pipeline never raises `CAMERA_OFFLINE`** (`pipeline.py:509`, the code string
  changed to `NOTHING_TO_SEE`): 23/23 still green, NFR-302 still **MET**, and the report still
  reads "the outage surfaced as a red CAMERA_OFFLINE alert". It surfaced because
  `test_nfr302...` calls `alerts.open_alert("CAMERA_OFFLINE", …)` itself (line 370). The harness
  plays both roles: it manufactures the degradation signal and then reports that the system
  surfaces degradations. SAC-12's M1 was precisely this defect being real
  (`CameraHealth.on_tick` never called outside tests); if it regressed tomorrow, this verdict
  would not move.
* **MUT11 — every alert banner replaced by `"x"`**: 23/23 green, NFR-701 and NFR-702 still MET.
  `test_nfr701` asserts only `code in CATALOGUE` and truthiness of `.banner`; `test_nfr702`
  asserts `spec.banner.isprintable()`, which no non-empty string fails.
* **NFR-401**: `assert verdict.level in ("OK", "WARN", "ALERT", "STOP")` enumerates every value
  `GuardVerdict.level` can hold — it is a tautology. MUT2 (`used_pct` pinned to 0.0, so the
  guard can never warn) survives the harness. The purge half of the test is real.
* **NFR-801**: what is measured is that PostgreSQL accepts seven rows in one area. The verdict
  text then claims "one worker process per camera, so scaling is a row plus a process" — no
  assertion touches the supervisor.
* **NFR-701's** `measured` says "the frontend renders the banner strip on every screen". This
  is a backend test reading a Python dict.

MUT2, MUT10 and MUT11 are all killed by the wider suite, so these are not holes in the product
— they are holes in **the artefact a gate reader is handed**. The `measured` field is the whole
value of that file: it is what a reader substitutes for running the tests. Every string in it
should be a restatement of an assertion in the same test, and four of them are not.

### M2 — NFR-103 MET is a name-grep that cannot fail, and the corroboration it cites does not exist

`test_nfr103` collects `FsmParams` keys containing `per_min`, `rate` or `sacks_per`, finds none,
and records **MET**. There are 13 keys; a rate assumption named `expected_cadence_s`,
`min_interval_between_loads_s` or `throughput_cap` passes untouched. More to the point,
`t_confirm_in_s = 1.5` **is** a rate ceiling expressed as a duration — a sack must be present
1.5 s to be counted, so a burst faster than that per lane cannot be counted — and the check by
construction cannot see it.

The verdict's `reason` and the test-exit report both say "burst and slow-loading scenarios are
covered in test_counting_fsm.py". They are not there. I read all 84 test names in that file:
`test_dwell_credit_scales_with_the_sampling_rate` and
`test_absence_guard_still_holds_at_the_nominal_rate` are about the *pipeline frame rate*, not
loading speed; `test_three_simultaneous_crossings_count_three` is BR-06 simultaneity;
`test_long_gap_between_frames_cannot_buy_a_removal` is a frame gap. No test loads more than
three sacks, and no test has a long idle period between two counted loads. Both ends of NFR-103
— fast and slow — are unexercised, and the report cites a file as evidence that it is not.

MUT8 (adding `expected_rate_per_min` to `FsmParams`) is killed, so the check does have the one
tooth it claims. That tooth is worth keeping; it is not worth an unqualified MET.

### M3 — `export.py`'s parity check reports 1.000 over an empty reference set, the published `parity_ok` has no test, and a test asserts the vacuous case is correct

`_agreement` returns `(1.0 if total == 0 else matched / total)`. `main()` guards the case of
zero sample *images* (`return 1`), but not the case of zero confident *detections*. Reference
detections are `model.predict(conf=args.conf + 0.10)`, so:

* `python3 training/export.py --conf 0.9` → reference threshold 1.0 → zero detections → `total
  == 0` → `agreement 1.0` → `parity_ok: true` → prints `parity 1.000 … -> OK` → exit 0;
* the same happens for an under-trained model, a wrong `--samples` directory, a class-name
  mismatch, or an `--imgsz` that does not match training — every case where the export question
  cannot be answered is reported as the strongest possible answer to it.

`test_an_empty_reference_is_vacuously_perfect` locks this in and justifies it: "The caller
separately refuses to certify with no sample images, so this cannot become an accidental pass."
The mitigation does not cover the case — the images exist; the detections do not.

And the field that is actually published is untested. **MUT7 — `"parity_ok": True` hard-coded —
survives all 853 tests.** `test_export_parity.py` tests `_agreement` and `_iou` thoroughly (it
is good work: the transpose, normalisation, class-swap and lost-NMS cases all have teeth) and
never touches `main()`, which is where the report, the threshold comparison and the exit code
live. Combined with B1's "register never reads `export.json`", the parity check currently
cannot block anything.

Fix: require a minimum reference count (`total >= N`, or `torch_detections_confident > 0`) and
return non-zero with "parity NOT verified" otherwise; change the test to assert that
`main()`-level path rather than blessing the vacuous return.

*Noted for accuracy:* while I was reviewing, uncommitted work by a concurrent session in the
shared tree began rewriting `export.py` and already makes `total == 0` score 0.0 and renames
the vacuous test. That work is not part of `ac1a392` and I did not review it, but if it lands,
the first half of this finding is closed. The second half is not: no test exercises `main()` or
the `parity_ok` field it writes (MUT7 still survives), and `register.py` — untouched — still
never reads `export.json`, so a failed parity check still cannot block a registration.

### M4 — BRD §17 coverage is materially thinner than the suite's framing implies, and the gaps are recorded nowhere

Nine scenarios, eight of which contain exactly one sack and one static vehicle. Against §17's
own list:

| §17 condition | Covered? | Where |
|---|---|---|
| sack removal | yes | `LOAD_THEN_REMOVE` + FSM units |
| in-vehicle rearrangement | yes | `REARRANGEMENT` + FSM units |
| sack dropped outside | yes | `EDGE_TOUCH`, `DROP_OUTSIDE_THEN_LOAD` |
| server restart | yes | `test_recovery.py`, NFR-301 |
| recoverable / unrecoverable gaps | yes | `test_recovery.py` catch-up |
| camera outage · poor camera view | unit only | `test_health.py`, `test_pipeline.py` |
| vehicle briefly leaving view | unit only | `test_vehicle_dropout_never_removes_multiple_counted_sacks` |
| multiple vehicles (same camera) | unit only | `test_two_vehicles_independent_attribution`; no scenario has two vehicles |
| multiple cameras, shared visibility | partial | shadow-sink test; no two-camera scenario |
| side-by-side carries | **weakened** | `THREE_SIMULTANEOUS` is deliberately "spread … so no pair overlaps" — the hard case is unit-only |
| **pre-existing sacks** | **no** | B3 |
| **fast and slow loading** | **no** | M2 |
| **conveyor loading** | **no** | the word does not appear in `backend/` |
| **long loading breaks** | **no** | no idle-interval test |
| **single / multiple workers, one worker many sacks** | **not expressible** | two-class detector, no `person` class (SAC-12 M6) |
| **day, night, poor light, dust, partial obstruction** | **no** | frames are flat grey with a fixed grid; `test_health_is_measured_when_enabled` asserts the scene reads `OK` |
| **uploads of each supported container** | **no** | every upload test uses `.mp4`; `.mkv`/`.avi`/`.mov` appear only in `test_settings.py`'s config assertion |
| **a file near the 2 GB limit** | **no** | the cap is tested by monkeypatching `max_bytes` to 1024 and sending 4 KB |

The last two are not my extrapolation — FSD §255 makes them acceptance criteria verbatim
("upload sessions of each supported container, including a file within 2% of the 2 GB limit").
Container acceptance is by file extension (`uploads.py:119-120`); nothing proves ffmpeg's probe
and decode path works for a real Matroska or AVI file, and `Scenario.write_video` can only emit
`mp4v`. The test-exit report's "Deliberately not built" table lists four items and none of
these; §5's "Known limitations" lists four and none of these either. A reader has no way to
learn that eight §17 rows are unexercised.

### M5 — the §17 scenario suite catches almost no counting-engine regression; it verifies plumbing

This is the answer to "are the fixtures faithful enough that a real regression in the FSM or
tracker would fail them". Seven plausible regressions, run against the two parametrised
scenario tests and against the whole suite:

| regression | §17 scenario suite | full suite |
|---|---|---|
| S1 overlapping sacks never pause dwell (`iou_ambig` 0.6→1.1) | **SURVIVED** | killed |
| S2 occlusion never becomes ambiguous (`occl_frac` 0.5→1.1) | **SURVIVED** | killed |
| S3 removal confirms 15× faster (`t_confirm_out_s` 1.5→0.1) | **SURVIVED** | killed |
| S4 commit-confidence floor dropped (`conf_commit` 0.65→0.30) | killed | killed |
| S5 tracker accepts a 20×-box jump as the same sack | **SURVIVED** | killed |
| S6 tracker association floor removed (`min_iou` 0.2→0.0) | **SURVIVED** | killed |
| S7 FS-404 ghost registration is a no-op | **SURVIVED** | killed |

1 of 7. The fixtures are idealised in every dimension that matters to the surviving six: boxes
are exact, size is constant at 24 px, confidence is constant, there is no jitter, no false
positive is ever injected, occlusion exists only as an instantaneous total disappearance, and
`test_scenario_tracks_move_plausibly` actively enforces that motion stays inside the tracker's
own association gate — which is correct as a fixture self-check (SAC-12 M10) and also means the
gate itself can never be tested here.

Concretely, the failure modes this suite cannot detect: ID switches between crossing sacks;
box jitter oscillating a centroid across the zone boundary; partial occlusion; detector false
positives and dropped frames; multi-sack carries in one box; sack-size variation; two vehicles
in frame; scene-condition degradation (dust, night, glare); and anything about the tracker's
association thresholds. That is not a reason to delete the suite — it does verify the real
decode → sample → track → FSM → commit → durable-row path, which is worth having and which the
FSM unit tests cannot do. It is a reason for the test-exit report to stop implying otherwise
and for §4's "shaped by mutation testing" claim to be scoped to `test_counting_fsm.py`, where
it is true.

### M6 — the published report has no provenance, and a failing run leaves the last good one in place

`test_the_report_is_written_for_the_gate` correctly refuses to write when `complete` is False —
I tried to break that and could not: MUT1 (`"complete": True` hard-coded) survives a green run,
but `test_the_report_declares_its_own_completeness` catches it the moment a run is partial
(verified: a 1-of-19 run fails that assertion), and `counts[MET] >= 1` backstops a run reduced
to only the report tests. **The guard holds.** Refuting that was the main thing my brief asked
me to check, and it survives.

What does not hold is what the guard implies. Because a failing run *skips* the write, the file
on disk is then the previous run's, and `acceptance-report.json` carries no way to tell:
`generated_from` names a source file, and there is no `generated_at`, no commit sha, no
pass/fail count for the run that produced it. It is a tracked file in git, so what ships is
whatever was last committed. A gate reader opening it sees `"complete": true`,
`"NOT_MET": 0` and cannot distinguish "measured on this tree ten minutes ago" from "measured
three commits ago on a different schema". Blocking publication was the right instinct, but the
consequence is a stale artefact that reads as fresh — which is the same failure the module
docstring is written against, one level up.

Two smaller pieces of the same problem: writing a tracked repository file as a side effect of a
test means `git status` is dirty after every run (it was dirty when I arrived, and again after
my baseline); and the totals in `docs/test-exit-report.md` — **G6 evidence per `GATES.md`** —
no longer match the tree it describes:

* "Backend (pytest) **758** … all passing" — the suite is **853** (HEAD's own commit message
  says 853);
* "Migrations: **two** revisions, `9da8f9030fd9` → `b1c4e77a2f18`" — there are **three** tracked
  revisions; HEAD added `c2d5f88b3a41`;
* header still reads "Branch: `feature/SAC-13`";
* §4: "The suites were shaped by mutation testing rather than line coverage. **Every named
  surviving mutant now has a killer test.**" SAC-12 round 2 already recorded that this exact
  sentence was false for three mutants; today 4 of my 14 survive the full suite. The claim
  should be dropped or scoped, not restated.

Add `generated_at`, the short commit sha, and the run's pass/fail counts to
`acceptance-report.json`; regenerate the test-exit numbers; and consider writing the report
from a small script the CI job invokes rather than from inside an assertion, so the artefact
and the assertion are not the same statement.

---

## Minors

* **m1.** The module docstring names `test_report_is_complete` and
  `test_no_requirement_is_silently_unverified`. The tests are called
  `test_every_nfr_has_a_verdict` and
  `test_no_cannot_verify_entry_is_left_without_a_route_to_evidence`. In a file whose value is
  auditability, the guard names in the header should be the guard names in the code.
* **m2.** **M4 and M5 never appear in the report by name.** BRD §17 says "Acceptance requires
  meeting M1–M5"; `ALL_NFRS` speaks only NFR ids. M1–M3 are visible because NFR-201/202/203
  cite them in their titles; M4 (≤ 2 s dashboard update) and M5 (100% of tested restarts) are
  silently folded into NFR-101 and NFR-301. A reader asked to sign off M1–M5 cannot find the M4
  or M5 row.
* **m3.** NFR-301 is the M5 verdict and its case is **LOAD-only**: five LOAD events, `loaded_count`
  zeroed, `loaded_count == 5` asserted. Neither `removed_count` nor `net_count` — the "last-known
  count" M5 actually names — is checked. `test_recovery.py::TestRestart::test_counters_are_rebuilt_from_the_event_log`
  does cover the removal side (it kills MUT4), so this is a weak harness case rather than a
  hole; adding one REMOVE to the fixture would make the verdict match its own wording.
* **m4.** NFR-101's `Spy` is constructed inline and its `messages` list is never asserted, so
  "commit+publish" is measured without evidence a publish occurred — and MUT3 (removing
  `self._publish`) improves the number while surviving the harness. `test_pipeline.py` kills it,
  so again harness-only. The 20 commits also run against an empty `count_events` table; the
  budget says nothing about latency at 90 days of rows.
* **m5.** `ALL_NFRS` is hand-maintained with no cross-check against BRD §12. It is exactly right
  today (19/19, verified against the BRD), so the report's completeness claim is currently true;
  it will drift silently the first time an NFR is added. `tools/traceability.py` already parses
  requirement ids out of the BRD and could supply the list.
* **m6.** `evaluate.py --report` defaults to `evaluation.json` and `register.py --report` to
  `eval.json` (the concrete half of B1). Even without the stale-report consequence, the shipped
  runbook does not work as written.
* **m7.** `main()` in `evaluate.py` returns 0 for `BRING_UP`, which is right, but the report file
  is written before the verdict is printed and there is no non-zero exit for the
  `dataset_is_synthetic and meets_numeric_floor` combination — the case an operator is most
  likely to misread as success. A one-line "this is not NFR-204" exit code would help.

---

## What I verified as correct — do not re-check these

* **The `complete` / `missing_verdicts` guard** (`acceptance_report`,
  `test_the_report_declares_its_own_completeness`, `test_the_report_is_written_for_the_gate`).
  I attacked this directly: hard-coding `complete: True` survives a green run but is caught by
  the declaration assertion on any partial run, and `counts[MET] >= 1` /
  `counts[CANNOT_VERIFY] >= 1` catch a run reduced to the report tests alone. A partial run
  cannot publish a report that reads as complete. My finding (M6) is about provenance and
  staleness, not about this guard.
* **`test_no_cannot_verify_entry_is_left_without_a_route_to_evidence`** — every one of the 11
  `CANNOT_VERIFY_HERE` entries in the emitted report carries both a `reason` and a `needs`, and
  I read all 11: each names real evidence (a GPU host, a mill PC, a port scan, legal review,
  the pilot dataset), not a shrug. This is the mechanism that stops the report becoming a way
  to retire requirements by labelling them, and it works.
* **The refusal to compute M1–M3.** `test_count_accuracy_needs_labelled_footage_from_this_mill`
  is the single best decision in this ticket. I looked for a synthetic proxy that could have
  been passed off as an accuracy number and there is none anywhere in the harness.
* **`is_bring_up`'s priority order** (`deps.py:55-89`) — as SAC-13 round 1 found. Re-confirmed
  by mutation: removing the `dataset_is_synthetic`/`SYNTHETIC_MARKERS` block is killed by
  `test_api.py::TestBringUpRule::test_a_synthetic_dataset_cannot_pass_on_numbers_alone`, and
  loosening the numeric floor to `> 0.0` is killed by
  `test_one_metric_below_the_floor_keeps_the_banner`. `ACCURACY_FLOOR == 0.97` is pinned by the
  acceptance test. The consumer is sound; B1/B2 are about its producers.
* **`_agreement` and `_iou` in `export.py`**, for every case `test_export_parity.py` names: the
  transpose, the lost normalisation, the lost NMS (duplicates cannot pad the score because each
  candidate matches once), the class swap, shift-relative-to-box-size in both directions, extra
  candidate boxes not inflating the score, and `strict=True` on the zip. I re-derived the
  half-overlap arithmetic and the degenerate-box division. The IoU/agreement reasoning in the
  module docstring is correct and the thresholds are pinned by a test. Only the empty-reference
  return and the untested `main()` are at issue (M3).
* **`Track.position_at`'s glide anchoring** (SAC-12 M10's fix). I checked
  `max_step_px` against every fixture: the largest single-frame step is inside the tracker's
  `1.5 × box` gate for all nine scenarios, and the anchor-on-rendered-position logic does the
  thing the docstring claims when a waypoint interrupts an in-progress glide (`REARRANGEMENT`
  is the case that exercises it). The fixture self-check test is the right idea.
* **The nine scenarios' expected counts are genuinely earned, not fitted.** I re-derived each
  from the FSM parameters: dwell at 12 fps needs one entry frame plus 18, which is why
  `CLEAN_LOAD` is 36 frames and `EDGE_TOUCH`'s 6-frame visit produces 0; `DROP_OUTSIDE_THEN_LOAD`
  counting once at the *final* entry; `LOAD_THEN_REMOVE` netting to 0 with both events durable;
  `NO_VEHICLE` at 0 for BR-12; `LOW_CONFIDENCE` at conf 0.5 sitting between `conf_display` 0.40
  and `conf_commit` 0.65, hence 0 loads plus exactly one `UNCERTAIN_CROSSING`. The
  exact-set assertion on `expected_alert_codes` (not "contains") is load-bearing and correct.
* **Assertions are on durable rows.** `_durable_counts` reads `count_events` from PostgreSQL
  and `test_clean_load_...` checks `(loaded_count, removed_count, net_count)`, `event.source`,
  `event.confidence` and `extra["video_ts"]` on the row itself. No scenario asserts only on the
  in-memory `PipelineResult`.
* **NFR-102 and NFR-105's refusals.** I checked that the "mechanism that would detect a breach"
  claims are true: `Sampler.observe_lag` / the shed path and the `PREEMPTED` state in
  `uploads.RUNNABLE` both exist and are covered elsewhere. Declining to characterise
  ONNX-on-CPU as if it were TensorRT-on-GPU is the correct call.
* **NFR-501's verdict** states the configured bind is `0.0.0.0` and that C6 leaves no
  authentication behind it, in both the report and the test-exit report, in bold. It would have
  been very easy to record this one as MET on the basis of a config read.
* **The test-exit report's honesty about synthetic data.** §5.4 and §6 are correct and
  unhedged, and NFR-204's paragraph ("The system currently counts, and says its counts are not
  production-valid. That is the correct state, not a defect") is the right framing. My M6 is
  about stale totals and the mutation-coverage sentence, not about this.

---

## Mutation table

Fourteen mutations, each applied to a copy of the tree at
`.../scratchpad/tree`, run against a dedicated PostgreSQL database. `A` = the acceptance
harness alone (`tests/test_acceptance.py`, 23 tests); `B` = the whole backend suite
(`-m "not slow"`, 853 tests).

| # | mutation | A: harness | B: full suite |
|---|---|---|---|
| 1 | `acceptance_report()` hard-codes `"complete": True` | SURVIVED | **SURVIVED** |
| 2 | storage guard always reads 0% used (can never warn) | SURVIVED | killed (`test_alerts`) |
| 3 | committed events are never published | SURVIVED | killed (`test_pipeline`) |
| 4 | recovery rebuilds `loaded_count` only, not `removed_count` | SURVIVED | killed (`test_recovery`) |
| 5 | `is_bring_up` ignores a synthetic dataset marker | SURVIVED | killed (`test_api`) |
| 6 | `evaluate.py::looks_synthetic` → always `False` | SURVIVED | **SURVIVED** |
| 7 | `export.py` publishes `parity_ok: True` unconditionally | SURVIVED | **SURVIVED** |
| 8 | *(control)* a real `expected_rate_per_min` in `FsmParams` | **killed** | killed |
| 9 | *(control)* recovery never rebuilds counters | **killed** | killed |
| 10 | pipeline never raises `CAMERA_OFFLINE` | SURVIVED | killed (`test_pipeline`) |
| 11 | every alert banner replaced by `"x"` | SURVIVED | killed (`test_api`) |
| 12 | `is_bring_up` numeric floor accepts anything positive | SURVIVED | killed (`test_api`) |
| 13 | FSM ambiguity pause disabled (`iou_ambig` 0.6→1.1) | SURVIVED | killed (`test_counting_fsm`) |
| 14 | `register.py` accepts any verdict string | SURVIVED | **SURVIVED** |

**Kill rate: 2/14 (14%) for the acceptance harness, 10/14 (71%) for the full suite.** The four
full-suite survivors are the four deciders named in B1, B2 and M3 plus the completeness flag —
`register.py`, `evaluate.py::looks_synthetic`, `export.py::main`'s `parity_ok`, and
`acceptance_report`'s `complete`. Three of those four files have no test that imports them at
all.

The seven §17-fidelity mutations are tabulated under M5 (1 of 7 killed by the scenario suite,
7 of 7 by the full suite).

A note on method, for whoever runs these next: the shared `sackcount_test` database is in
concurrent use by another session, and running the full suite against it produces intermittent
unrelated failures (I measured 1 in 3 clean runs failing, and one mutation initially
mis-reported as killed by `test_pipeline` for that reason). Every result above was re-measured
on an isolated database. Do not read a single red full-suite run as a kill without checking
that the failing test is related to the mutation.
