# SAC-117 · decision memo — parked after five review rounds

**PR:** [#46](https://github.com/sharpmindlabs/SackDetection/pull/46) · `claude/project-flow-review-sp8opa` @ `0c02ec2`
**Date:** 26 August 2026
**Status:** **MERGED on the owner's decision, over five DO-NOT-MERGE verdicts.** See "Outcome"
at the foot of this memo. The parking recommendation below stands as written — it was the
review's recommendation and mine, it was not followed, and it is left unedited so the record
shows what was advised rather than only what was chosen.

**Original status when this memo was written:** PARKED. Not merged. `GATES.md` §12 — a review that reaches three rounds without
converging is parked with a memo rather than merged. Round 4 allowed a fourth and fifth round
on the explicit ground that each round found a *different* defect, and set a condition for
stopping. Round 5 reports that condition met.

**This memo needs one decision from the owner. It is at the bottom.**

---

## What works, and is proved

The thing that was asked for on 26 August — *"match each sack-crossing in camera A to the same
physical sack in camera B by time + position, then count each real sack once"* — is built and
correct.

| | evidence |
|---|---|
| The matching | 8 events across 2 cameras → 4 sacks, on a real Postgres |
| The ranking | Python and SQL renderings pinned to each other by test |
| Nothing restated | `NULL` = not reconciled; every pre-existing load resolves by the rule it does today |
| Restart no longer halves the count (SAC-95) | reproduced first: 8 crossings counted **4 before, 8 after** |
| Thread oversubscription (SAC-87) | 4.46 → **6.70 fps** aggregate on 4 cores, measured |
| Silent primary demotion (SAC-88) | now raises an alert |
| Suites | backend **2869 passed / 10 failed**, all 10 pre-existing and verified so on a clean `origin/main`; frontend **356 passed**; `tsc`, `build`, `ruff` clean |
| The UI | shown to the owner as whole screens and confirmed: *"the frontend is ok proceed"* |

**The count is right.** That is not what parked this.

## What parked it

Five rounds found the same defect nine times: **a surface that shows the right number and
explains it by the wrong rule.**

| # | surface | found | state |
|---|---|---|---|
| 1 | load page headline vs "Counted" | round 1 | fixed |
| 2 | the per-camera note ("Using the higher") | round 1 | fixed |
| 3 | the count sheet | round 1 | fixed |
| 4 | `CameraDetail` | round 3 | fixed |
| 5 | the correction dialog | round 4 | fixed |
| 6 | the archive manifest | round 4 | fixed |
| 7 | **`_consolidate`'s new sentence** | round 5 | **open — created by the fix for #5 and #6** |
| 8 | `Settings.tsx` + the doc row pinned to it | round 5 | open |
| 9 | `LoadTable` row tooltip, `fsd.md` §13, `api.py`'s wire contract | round 5 | open |

### The fact the parking rule exists for

Round 4's judgement was that patching instance six without bounding the family is not
convergence, so round 5's fold was supposed to bound it. Instead:

**The sentence written to fix the family is a member of the family.** `_consolidate`'s new
reconciled clause ends *"…which is neither camera's own total."* Verified by measurement: two
well-aligned cameras that each counted 5, reconciling to 5, produce

> Both cameras counted 5 — they agree. This load's count is 5 — the sacks matched across the
> cameras and counted once each, **which is neither camera's own total.**

Both cameras' own total is 5. The clause is false, in the *good* case — the case where two
cameras fully corroborate each other — and it reaches the archive manifest, the artefact this
codebase calls the one that outlives the dashboard.

**And the test written in the same commit cannot catch it.** Its fixture is built so the
reconciled figure differs from the tallies (the fixture comment says "unequal tallies would
have hidden it"), which is the one sub-state where the clause is true. Deleting the false
clause entirely leaves the whole suite green.

**The enumeration exists in name only.** That test's header states: *"adding a surface that
reports a count without adding it to `SURFACES` is the only way to escape."* **There is no
`SURFACES`.** `grep -rn SURFACES` returns that sentence and nothing else in the repository. The
file renders 2 of ~13 count-reporting frontend surfaces, and four of the six historical
instances' own surfaces are never rendered by it. The claimed protection — "a reviewable
omission rather than an invisible one" — was never built.

So the round whose purpose was to establish the family's boundary left the boundary unknown,
created a new member of the family inside its own countermeasure, and wrote a header claiming
a mechanism that does not exist. That is the fifth iteration of one blind spot, not the fifth
step of a convergence, and it is what the parking rule is written for.

## Also open

- **SAC-118 — constant camera skew doubles a reconciled count.** Measured: 40 sacks read as 80
  at 0.6 s skew. Untreated by design; a per-load guard was written and withdrawn because it
  declined ~38% of ordinary loads at this project's own 0.676 measured recall and doubled the
  error on them. Ticketed with the fix specified (per-pair lag measurement and an alert).
  Round 4 judged the PR shippable on this risk alone, conditionally.
- **SAC-87** — admission control and a degradation order. Two cameras still run at 3.35 fps
  against a 4.0 floor on 4 cores.
- Four unpinned behaviours in the newest code (the false clause; `corrected_net === 0`; the
  correction sentence's condition; the correction dialog's caption on a corrected load).
- `ops/install.md` declares a hard 4.0 fps floor and its own adjacent table shows 3.4 fps
  producing zero overcount — an installer is told their real deployment is unsupported on a
  number the same page does not support.

## The honest summary

> The count is right. Every surface that *explains* the count is unaudited, and the audit
> written to fix that has never enumerated anything.

## The decision

**Option A — park, census first (round 5's recommendation, and mine).** Stop folding. Produce a
census of every surface that reports or explains a load's count, as its own ticket, before more
code. Then fix instances 7-9 against that list and re-review once. Cost: this feature does not
ship tonight. Benefit: the next round is the last one for a real reason.

**Option B — merge now, fix the wording next.** The count is correct on every surface; what is
wrong is three sentences and some documentation. Nothing in instances 7-9 changes a number a
mill is billed on. If a two-camera bed is not yet in production use, the exposure is
documentation drift. Cost: merging over five DO-NOT-MERGE verdicts, and the family is still
unbounded.

**Option C — merge the backend and hold the wording.** Not recommended: instances 7-9 span both
sides and `_consolidate` is server-side, so this splits the defect rather than the risk.

I recommend **A**, and I will not merge without your instruction either way — a developer agent
does not overrule its own review gate. If you choose B, say so and I will merge and raise
instances 7-9 as tickets.

---

## Outcome — 26 August 2026

**The owner chose B: merge now, fix the wording next.** Recorded here because a memo that
recommends parking and is then overridden is only useful if it says so.

The decision was made with the whole of this memo in front of it, including the finding that
instance #7 was created by the commit meant to prevent it. The grounds for B, as this memo
itself sets out: **every count on every surface is correct**; what is wrong is three sentences
and some documentation, none of which changes a figure a mill is billed on.

Merged as `#46` (squash). Instances 7, 8 and 9 raised as tickets, along with the four
behaviours the newest code leaves unpinned and the census of count-reporting surfaces that
round 5 asked for. The G4 review gate is recorded as **five rounds, five do-not-merge, merged
on owner override** — not as satisfied.

**What a reader of this file should take from it:** the feature shipped, the count is sound and
proved, and the family of "right number, wrong explanation" defects was never bounded. The
census ticket is the one that closes it. Until that is done, assume any screen or document that
*explains* a two-camera count may still be describing the rule this change replaced.

---
_Generated by [Claude Code](https://claude.ai/code)_
