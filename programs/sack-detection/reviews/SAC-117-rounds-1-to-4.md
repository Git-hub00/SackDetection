# SAC-117 · independent review record, rounds 1–4

**PR:** [#46](https://github.com/sharpmindlabs/SackDetection/pull/46) · branch `claude/project-flow-review-sp8opa`
**Recorded:** 26 August 2026. Rounds 1–3 were run and folded before this file existed — a
process gap round 4 named, on a PR whose whole case for a fourth round is the record of what
the first three found. Written from the four verdicts rather than reconstructed from memory.

The G4 gate is one rule: **a developer agent never approves its own work.** Every verdict
below came from an independent reviewer with a merge veto.

## Verdicts

| Round | Verdict | Findings | Of which created by the previous fold |
|---|---|---|---|
| 1 | DO-NOT-MERGE | 5 blockers, 4 majors | — |
| 2 | DO-NOT-MERGE | 14 | **2** |
| 3 | DO-NOT-MERGE | 4 majors, 6 minors | **3 of the 4 majors** |
| 4 | DO-NOT-MERGE, *"do not park yet"* | 2 majors, 7 minors, 4 nits | **0 majors** |

## What each round found, and what it cost

**Round 1.** Five blockers. The worst was the developer's own: a DB read guarded with
`except Exception` on the reasoning that *"a read that raises must never stop a camera from
counting"*, with an **unguarded** `pipeline.tracker.seed_next_id` on the very next line —
which would have killed the camera worker, the exact failure the guard existed to prevent.
Also: 25 test regressions, ruff clean → 6 errors, the archive contradicting the page, the
Finish button not reconciling, zero backend tests on the feature, a 1.5 s pairing window that
merged different sacks, lone REMOVEs subtracting, an incoherent breakdown, dead config keys,
a false claim about SAC-87, stale reconciliation surviving a reopen.

**Round 2.** Two findings were defects round 1's fold introduced. `end_session` reconciled on
the request's own session inside `except Exception` — swallowing the error did not undo the
aborted transaction, so the next line raised and the Finish button returned 500 on a load
already committed COMPLETED, then 409 on retry. And `settings = load_settings()` shadowed the
injected settings. Round 2 also measured that narrowing the window to 0.5 s bought a **hard
cliff**: 40 sacks read as 80 the moment the cameras' skew passes it.

**Round 3.** Three of four majors were defects round 2's fold introduced. The largest was a
guard the developer had written for the cliff: it declined to report a figure when the cameras
corroborated less than half of what they saw. Round 3 measured that this fires whenever
per-camera recall is below 2/3 — and **this project's own published sack recall is 0.676** —
so it declined ~38% of ordinary loads and roughly doubled the error on those. The threshold
had been calibrated against one hand-picked example implying recall 0.93. Round 3 also found
`PerCameraChart` was imported by no page, orphaned by this branch's own `e405274`, so the
reconciled sentence reached nobody and two of round 2's fixes fixed invisible strings.

**Round 4.** No counting defect and no major introduced by the fold — the first round that
can be said of. Its two majors were both the *same* defect on surfaces nobody had enumerated:
the correction dialog captioned a reconciled figure of 6 as *"the higher of two cameras that
agree"* when both cameras reported 5, and the downloadable archive said *"Both cameras counted
5 — they agree"* beside a count of 6 while carrying no reconciliation at all.

## The finding that changed how this was fixed

Round 4's judgement: *"patching instance five and six of a defect nobody has bounded is not
convergence."* Round 1's own still-open list had said "three other frontend surfaces still
read the highest tally" and never named them; four rounds later two were still wrong.

So round 4's fold does not patch two more screens. It **enumerates every surface that reports
a load's count** — headline, "Counted", the put-on/taken-off pair, the panel note, the
correction dialog, the archive manifest, the history filter — and asserts each describes the
figure by the rule `resolve_load_count().source` actually used:

* `frontend/src/__tests__/count-surfaces.test.tsx`, driven by a new `format.countRule`
* `TestEverySurfaceThatReportsACountNamesTheSameRule` in `backend/tests/test_reconciled_load_count.py`

Both were verified by re-applying round 4's majors as mutants; both die. A seventh surface
added without an entry escapes, which is a reviewable omission rather than an invisible one.

## Open at the end of round 4

* **SAC-118** — constant camera skew doubles a reconciled count and nothing detects it.
  Measured, ticketed with a specified fix, recorded in FS-507 and the module header. The
  per-load guard written for it was withdrawn for the reasons above. Round 4 judged the PR
  shippable on this risk alone, conditional on the `min_analysis_fps` precondition reaching
  an installer.
* **SAC-87** — admission control and a degradation order. Thread oversubscription is fixed and
  measured (+50% aggregate); two cameras still run at 3.35 fps against a 4.0 floor on 4 cores.
* `dropped_unconfident` is structurally zero in production, because the FSM already refuses to
  commit below `conf_commit` and this floor *is* `conf_commit`. Stated in FS-507 rather than
  left to imply a second check that is not running.

## Round 5 is the last, and conditional

Round 4 set the condition explicitly: if a **sixth** surface in the one-page-one-number family
appears, the PR is failing to converge on the same defect and is to be **parked with a decision
memo** rather than folded again. `GATES.md` §12's parking trigger — a round-four do-not-merge
*on the blocker the round was launched to fix* — did not fire: round 4 was launched on "is the
guard half-removed" and "does the note actually render", and both came back clean.

---
_Generated by [Claude Code](https://claude.ai/code)_
