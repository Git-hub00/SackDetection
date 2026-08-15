# SAC-13 · decision memo — review rounds exhausted

**Written by:** the author (not the reviewer). **Date:** 2026-08-14.
**Rule invoked:** `program.yaml` → `delivery.review_rounds_max: 3` — *"then parked with a
decision memo."*

## Why this exists

SAC-13's PR (#7) has had three independent review rounds. The flow caps a ticket there
on purpose: a change that cannot converge in three rounds is a change whose problem is
not going to be found by a fourth. This memo records what happened, what state the work
is in, and what a human is being asked to accept — because the alternative to a memo is
a quiet fourth round, and then a fifth.

## What the three rounds found

| Round | Blockers | Majors | Outcome |
|---|---|---|---|
| 1 | 6 | 7 | All 6 fixed |
| 2 | 6 | 8 | All 6 fixed |
| 3 | 4 | 5 | All 4 fixed |

**Every one of round 2's six blockers was in code written during round 1 to fix round
1's blockers.** Five separate times, a fix introduced a fresh defect. Round 3 then found
that three of round 2's fixes did not do what they claimed *and their accompanying new
tests passed for reasons unconnected to the requirement* — a helper tested instead of
the pipeline that consumes it, a race test that triggers a different guard, a status
predicate never exercised in the configuration that ships.

That pattern is the substance of this memo. It is not an argument that the reviews were
excessive; it is the strongest available argument that they were necessary, and it is
also the reason the round-3 fixes cannot simply be assumed sound.

## What was done after round 3

All four round-3 blockers were fixed. In the same window, four further independent
reviews (SAC-14, SAC-15, SAC-18, SAC-20) landed on the same branch, finding ten more
blockers. All ten were fixed. The full list is in the five review files beside this one.

The four that a reader should know about, because each was a headline feature that did
not work at all:

1. **The live view could never display a frame.** The worker wrote a Redis *key*; the
   relay subscribed to a *channel* of the same name. Zero bytes to the browser, under a
   green status dot, for the entire product lifetime to date.
2. **Uncertainty alerts existed only in memory.** Six of the ten catalogue codes had no
   producer, so BRD metric M3 — flagged-error coverage — was zero by construction.
3. **A sack already on the truck was counted as a load.** FS-404 had been written,
   tested, and never called from production.
4. **An unwatched window was invisible everywhere an operator looks.** Gaps were written
   `PENDING`; only an opt-in worker that is off by default promoted them to
   `UNVERIFIED`; every reader tested for `UNVERIFIED`.

## What is being asked of the human gate

**The round-3 fixes, and the fixes for the ten later blockers, have not had an
independent adversarial review round.** The flow does not allow a fourth, and given the
history above that is a real risk rather than a formality.

Two things were done instead of a fourth round, and neither is a substitute for one:

- A **targeted verification pass** (`SAC-13-verification.md`) checks each fix against
  the specific claim its commit makes, including mutation testing where a claim could be
  proven false. It does not hunt for new defects — that is out of scope by design.
- The full CI sequence runs clean: lint, format, types, the whole test suite, the 100%
  branch-coverage gate on the counting engine, the static security scan, the dependency
  audits, and the frontend build.

## Residual risk, stated plainly

- **~20 MAJOR findings across the five reviews are not fixed.** They are enumerated in
  the review files with their reasoning. None of them is in the "wrong count, silently"
  class; they are mostly incomplete disclosure on secondary screens and test-harness
  weaknesses.
- **The §17 scenario suite has a low mutation kill rate.** It verifies plumbing more
  than counting rules. Four §17 rows still have no scenario at all (conveyor feed, long
  breaks, each container format, a near-2 GB file), and that is recorded rather than
  implied.
- **`live.py` and the WebSocket path remain thinly tested.** The frame-key contract is
  covered; a full socket harness is not built.
- **No accuracy claim is made or defensible.** The model is in bring-up mode and every
  screen showing a count says so. That is not a residual risk so much as the project's
  central open item: NFR-204 needs this mill's own footage (DR-101/DR-102) and nothing
  off-site can substitute.

## Recommendation

Merge PR #7 into the integration branch and proceed to the human gates, with the pilot
scoped as **bring-up mode only** — the system counts, and says on every screen that its
counts are not production-valid. Do not clear that banner until a model trained on real
mill footage is measured at P and R ≥ 0.97 against a held-out set with trusted manual
counts.

The unfixed majors should become their own tickets rather than riding another round of
this one. That is what the cap is for.
