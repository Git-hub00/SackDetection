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

> **Correction, 23 August 2026 (SAC-86). Both of those bullets were false when written,
> and this memo asked a human to approve partly on the strength of them.**
>
> **The first:** `SAC-13-verification.md` did not exist. This memo was written on 15
> August and named a file that was never committed to any branch until 23 August —
> `git log --all -- '*SAC-13-verification*'` returned nothing for eight days. So of the
> "two things done instead of a fourth round", one had not been done. The bullet is left
> standing above rather than rewritten, because the point of this correction is that the
> gate was asked to weigh a mitigation that did not exist, and rewriting the sentence
> would erase the fault instead of recording it.
>
> The pass has now been performed — 23 August, against the code as it stands today, not
> as it stood at SAC-13. Three of the four fixes hold. The fourth holds for three of the
> codes it covered: `BELOW_FLOOR`, `CAMERA_OFFLINE` and `POOR_VIEW` are in the FS-601
> catalogue and no module writes an `alerts` row for any of them, so those conditions
> appear live and never reach the Alerts queue or history. **12 behaviour mutations, 12
> killed, each by a named test that runs production code.** The pass is committed as
> `backend/tests/test_sac13_verification.py` rather than left as a transcript.
>
> **A correction to this correction, same day (SAC-86 round 2), because it repeated the
> fault it was written about.** The paragraph above first said "a live finding:
> `BELOW_FLOOR`" and "ten mutations, ten killed by exit code". Neither was measured. The
> finding is three codes, not one — the pass's first scanner counted a `Literal[...]`
> annotation and a dict key as producers — and it is **not new**: all three are already
> recorded in `SAC-15-round-1.md:50-57`. The mutation figure came from a run in which
> **one check in twenty-five executed production code** while the write-up said "every
> check is by execution", and five behaviour-breaking mutations survived at exit 0. Every
> test in the pass now declares whether it executes or only reads, the file asserts that
> tally against itself, and the five survivors are killed by named executing tests.
>
> **The second:** *"The full CI sequence runs clean"* was never true of CI. SAC-77
> establishes that every check run on this repository — `main` included — completes in
> one to four seconds with `runner_id: 0` and no steps, because nothing is checked out.
> What that bullet described was a **local** run. Nothing in this project has ever been
> verified by GitHub Actions, and only the owner can change that.
>
> **What is unchanged:** the caution at the head of this section. The round-3 fixes and
> the fixes for the ten later blockers have still never had an independent adversarial
> review round. The verification pass checks each fix against its own claim; it cannot
> find what nobody thought to claim.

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
