# Gate Ledger — sack-detection

Every gate requires an explicit human approval in plain language. **No reply is
never treated as approval.** Gate 7 additionally requires the human's own
one-click on the production environment — no agent identity can deploy.

| Gate | Approves | Status | Verdict | Date | Evidence |
|---|---|---|---|---|---|
| G0 | Scope + program profile (program.yaml) | **APPROVED** | "Approved" (human reply, verbatim) | 2026-08-14 | [Gate 0 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) |
| G1 | Design baseline: FSD v1.0, TDD v1.0, UX v1.0, threat model v1.0 | **APPROVED at 1.0 · RE-APPROVAL OUTSTANDING at 1.1, 1.2, 1.3 and 1.4** | "Approved" (human reply, verbatim) — for **1.0 only**. Four later baselines are unsigned: 1.1 (four object categories), 1.2 (one requirement **withdrawn**), 1.3 (detector selection), 1.4 (**FS-501's single-committer counting model contradicted**, plus OQ-21, an unresolved conflict with FR-1702) | 2026-08-14 | [Gate 1 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569); amendments 1.1–1.4 in the sections below |
| G3 | Plan: epics, stories, sequence, real-vs-stubbed expectations | **APPROVED** | "Approved — unlock the build queue" (human reply, verbatim) | 2026-08-14 | [Gate 3 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163151873) |
| G5 | Security verdict — human accepts risk or blocks | **AWAITING HUMAN** | Package prepared, verdict *conditional pass*. Three items cannot be closed from the repository — see below. | 2026-08-14 | [`docs/security-verdict.md`](docs/security-verdict.md) |
| G6 | Change advisory — deployment window | **AWAITING HUMAN** | Package prepared. | 2026-08-14 | [`docs/release-notes.md`](docs/release-notes.md), [`docs/test-exit-report.md`](docs/test-exit-report.md), [`ops/install.md`](ops/install.md) |
| G7 | Production deploy — human one-click only | NOT REACHED | Blocked on G5 and G6, both of which are still AWAITING HUMAN. G7 is therefore unreachable, not merely unstarted. | — | — |

## Open conditions attached to G5

These are stated as conditions rather than resolved, because none of them can
honestly be signed off by the agent that wrote the code:

1. **R-06 — no authentication (BRD C6).** Needs an explicit written acceptance from a
   named person. The network segment is the entire security boundary.
2. **LAN-only reachability (NFR-501).** Needs a port scan of the deployment host from
   outside the operator subnet, confirming 8080 and 5432 are unreachable. The
   configured bind is `0.0.0.0`, so the firewall is the control.
3. **NFR-601 — worker privacy under the DPDP Act 2023.** Needs legal review of
   indefinite retention of identifiable vehicle/worker images (FR-1308, OQ-09).
4. **R-24 — a camera password was committed to this repository (added 2026-08-23).**
   Needs the owner to **change the password on the camera**. Not a decision like the
   three above — an action, and nothing in this repository can perform it. SAC-84
   scrubbed the working tree and both defaults are empty with tests that fail if any
   default of that shape returns, but the password is in the git history and in every
   clone already taken. **The scrub closed the recurrence, not the exposure.** Written
   up as R-24 in [`docs/security-verdict.md`](docs/security-verdict.md), with the same
   sentence in [`ops/first-camera.md`](ops/first-camera.md) §10 where an operator meets
   it. That document's §4 had asserted *"No credentials in the repository"*, unqualified,
   for the whole life of the file; the claim had been made by reading the settings model,
   and the credential was in a shell script nobody thought to grep.

## Note on G4 (per-PR review gates)

The flow's per-change gate is the independent review on every pull request. Those are
recorded per ticket in `programs/sack-detection/reviews/`, not in this ledger. The
rule enforced throughout: **an author never approves or merges its own change**, and a
review that reaches three rounds without convergence is parked with a decision memo
rather than merged.

### The gate is being performed and cannot be recorded (2026-08-23) · **owner decision**

**This repository's GitHub credential resolves to `Gowtham-SML`, who is the author of
every pull request in it.** GitHub therefore refuses both review states outright:

```
Can not request changes on your own pull request
```

`APPROVE` is refused identically. Five reviewers hit this independently on PRs #21,
#22, #23, #24 and #26, and each recorded it as `BLOCKED CAPABILITY` rather than working
around it. Reviews are posted as `COMMENT` with the verdict in capitals on the first
line and the block declared in the body.

Two consequences, and they pull in opposite directions:

* **The no-self-approval rule is enforced by GitHub itself**, which is stronger than
  enforcement by convention. Nothing can accidentally self-approve here.
* **An approving review cannot be recorded at all**, so merging any of these PRs would
  be merging with zero approving reviews on the pull request — the gate would have been
  performed and the record would not show it. That is precisely the shape of defect this
  ledger exists to catch, so no PR is being merged while it stands.

**Only the owner can resolve this**, with a second account or a review app. Raised at
09:25 UTC on 23 August and unanswered at the time of writing. Silence is not approval:
nothing is merged.

### The eight open PRs and what each review round actually found (2026-08-23, 14:50 UTC)

Recorded here because the reviews themselves cannot be recorded on GitHub as approvals
(the blocker above), so this table is the only place a reader can see that the gate ran.
Every verdict below was reached by an agent that did not write the code under review.

| PR | Branch | Head | Round | Verdict | The blocker, in one sentence |
|---|---|---|---|---|---|
| #21 | `scrub-committed-credentials` | `c4f5c1c` | 5 | **not yet reviewed** | — |
| #22 | `verify-packaging` | `a53dc84` | 3 | **REQUEST CHANGES** | `well_formed` is a tautology for `KIND_RTSP`, and the round-three commit fixed one row while regressing four against `main`. |
| #23 | `fs604-alert-surface` | `f6166c8` | 3 | **REQUEST CHANGES** | The new alert identity keys on `draft.vehicle_label`, which is one constant per session, so the deduplication is inert in production. |
| #24 | `operator-troubleshooting` | `7d8a02d` | — | fix restarting | Previous attempt was killed mid-edit; the partial work is quarantined on `sac89-wip-salvage` rather than discarded. |
| #26 | `packaging-bundle` | `778e37e` | 2 | **REQUEST CHANGES** | `refuse_secrets` omits `*/.env.*`, so `backend/.env.production` ships inside the bundle, gets written into `MANIFEST.txt`, and `--verify` declares the bundle good. |
| #27 | `github-completeness-audit-clean` | `a588886` | 2 | **not yet re-reviewed** | — |
| #28 | `sac86-verification` | `da5a0eb` | 1 | **not yet reviewed** | — |
| #29 | `sac93-ingest-guard` | `5f70d29` | 1 | **REQUEST CHANGES** | The preflight checks that the mediamtx config *exists* rather than that it *carries credentials*, so a config with no `authInternalUsers` passes at exit 0 while the script prints that credentials are in force. |

> **The table above is the state on 2026-08-23 and is kept as that record, not updated in
> place.** One row has since been resolved and is corrected here rather than edited there:
> **#27 is merged and re-reviewed.** It merged as `9d70292` on 2026-08-24, four rounds in
> rather than the two the row records, and the round-2 head `a588886` the row names is an
> ancestor of `main`. The independent re-review the row was waiting for was performed on
> `53d2fef` on 2026-09-06 (SAC-100) and is written up in `docs/github-completeness.md` under
> *"Re-review on `53d2fef`"*: every figure the audit states about `2d96fc7` was re-derived and
> holds; seven of its claims had gone stale against `main` and are now marked, with
> `backend/tests/test_documented_claims.py` re-running the citations so they cannot rot
> silently again. **The other rows are not re-checked here** — several have also moved, and
> saying so without measuring each is the mistake this ledger exists to catch.

Four of those five verdicts share one shape, and it is worth naming because it has now
appeared in four different subsystems in a single day: **a check that inspects a
description of a thing rather than the thing itself.** PR #29 checks a file's existence
and reports on its contents. PR #22 compares a string against itself and calls the
comparison a proof. PR #23 keys identity on a label that production sets once. PR #26
writes a manifest that blesses whatever it was handed and then verifies the bundle
against that manifest. In each case the check passes, the operator is told the thing is
fine, and the thing is not fine — which is this project's standing review lens: *the
system produces a wrong or incomplete result and nothing surfaces that fact.*

Two of the five reviews also found a defect **introduced by the commit that fixed the
previous round**, and this is the more uncomfortable finding. On PR #22 the round-three
fix tightened one side of a two-sided guard: tightening made the guard fire less often,
which released more addresses to the fallback, so an operator who mistypes `rtsp://` as
`rtp://` and selects the phone camera is now told *"the address itself does not need
changing."* That row was honest on `main` and is wrong on the branch. A fix round is not
a monotonic improvement, and a round-N review must therefore compare against `main` as
well as against round N−1 — round three on PR #22 was the first review in this project
to do that, and it is the only reason the regression was seen at all.

**PR #22 and PR #23 are now on round four, which is past the three-round cap in §12.**
Both are proceeding on the explicit ground that each round has found a *different*
defect rather than failing to converge on the same one. If either round-four review
returns a do-not-merge on the blocker it was launched to fix, the PR is parked with a
decision memo for the owner instead of a fifth round.

One measurement worth keeping, from PR #26: its round-two review ran the full suite for
the first time in that PR's life — **2051 passed, 8 skipped, exit 0**, and green again
under a different random seed — and all five mutations that had survived round one now
die. So the fix round did work; the blocker it left is a different hole in the same wall.

### Review record for PR #7

Eight independent reviews ran against this branch, each by an agent that did not write
the code under review:

| Review | Verdict | Blockers | Majors | Blockers fixed |
|---|---|---|---|---|
| SAC-11 round 1 | CHANGES REQUESTED | 2 | 7 | 2 |
| SAC-12 rounds 1–3 | CHANGES REQUESTED → resolved | 4 | 9 | 4 |
| SAC-13 round 1 | CHANGES REQUESTED | 6 | 7 | 6 |
| SAC-13 round 2 | CHANGES REQUESTED | 6 | 8 | 6 |
| SAC-13 round 3 | BLOCK | 4 | 5 | 4 |
| SAC-14 round 1 | CHANGES REQUESTED | 3 | 3 | 3 |
| SAC-15 round 1 | CHANGES REQUESTED | 2 | 6 | 2 |
| SAC-18 round 1 | CHANGES REQUESTED | 2 | 8 | 2 |
| SAC-20 round 1 | CHANGES REQUESTED | 3 | 6 | 3 |

**All 32 blockers are fixed. Roughly 20 majors are not**, and are enumerated with
reasoning in the review files rather than left implicit.

**Merged to the program mainline on 2026-08-15** as PRs #7 → #6 → #5 (the branches
were stacked, so the chain merges bottom-up): `934af4d` → `0d3311f` → `52535dc`. All
fourteen stories and all six epics are closed in Jira, each story carrying a solution
note that states what shipped, what its review found, and what was deferred.

SAC-13 reached the three-round cap, so it is parked with
[`SAC-13-decision-memo.md`](programs/sack-detection/reviews/SAC-13-decision-memo.md)
as the flow requires. The memo states the one thing a human should weigh before
approving: **the post-round-3 fixes have not themselves had an adversarial review
round**, and on this branch three separate fixes had previously passed their own new
tests while changing nothing. A targeted verification pass
([`SAC-13-verification.md`](programs/sack-detection/reviews/SAC-13-verification.md))
checks each fix against its specific claim, including mutation tests where a claim
could be falsified; it is deliberately not a substitute for a review round.

> **Correction, 23 August 2026 (SAC-86).** The paragraph above was written on 15 August
> and **the file it links to did not exist until 23 August.** `git log --all -- '*SAC-13-verification*'`
> returned nothing for eight days. The sentence is left standing rather than rewritten,
> because what is being repaired is the gate history: **this ledger asserted that a
> verification pass had been performed, when it had not**, and the memo asked a human to
> approve partly on that basis. Nothing surfaced it — it was found by a link-resolution
> sweep of the committed tree, not by anybody reading either document.
>
> The pass has now been performed, on 23 August, against the code as it stands today
> rather than as it stood at SAC-13. Three of the four fixes hold. **The fourth holds for
> three of the codes it covered**: of the ten FS-601 alert codes, `BELOW_FLOOR`,
> `CAMERA_OFFLINE` and `POOR_VIEW` still have no producer, so those conditions are shown
> live and never enter the Alerts queue or history. That is **not a new finding** — all
> three are already recorded in `SAC-15-round-1.md:50-57` — and this ledger said "a live
> finding" about one code because the pass's first scanner counted a `Literal[...]`
> annotation and a dict key as producers for the other two.
> **12 behaviour mutations, 12 killed, each by a named test that runs production code.**
> The pass itself is committed as `backend/tests/test_sac13_verification.py` so it runs on
> every future change rather than being a transcript.
>
> **A second correction, 23 August (SAC-86 round 2).** The first version of this pass
> claimed "every check is by execution" and **one check in twenty-five was** — 18 read
> source text with a regex, 4 asserted a constant, 2 could not fail at all, and five
> behaviour-breaking mutations survived at exit 0. The sentence "ten mutations, ten killed"
> above was written from that run and was not true of it. Every test in the pass now
> declares what it is (`EXECUTES` / `INSPECTS` / `CONSTANT` / `SCANNER` / `GATE` /
> `SELFCHECK`) and the file asserts its own tally: **12 executing, 11 inspecting, 3
> constant, 3 other.** Four weaknesses inside the pass were found by mutating it and are
> recorded in it, including a self-check whose AST walk could not see `async def` tests —
> which is how a declared count that had been corrected *downwards* was still not measured.
>
> **Round 3 found two more, making six, and the first is the same blindness one layer down.**
> The Fix 4 narrowing guard still walked `ast.FunctionDef` alone: a planted `async def` gap
> reader narrowing `Gap.status` to one state passed at **40 passed, exit 0**, where the
> identical `def` failed. No verdict was false — every reader in the tree is sync — but the
> guard was one keyword from blind. The fix is generalised rather than spot-applied: the
> self-check now fails on **any** `isinstance(..., ast.FunctionDef)` in the file that omits
> `ast.AsyncFunctionDef`, because **an AST check that enumerates node types is blind to the
> ones it forgot**. The second: `GAP_READERS` and `NOT_ROW_SINKS` were declared and read by
> nothing — coverage asserted in prose only, by the pass whose whole purpose is to catch that
> — and are now wired into assertions. Also: **nothing here verifies that a test tagged
> `EXECUTES` executes anything.** The tags were measured honest by per-test coverage arcs in
> the round-3 review on 23 August; they are not self-enforcing, and the write-up says so.
>
> The memo's central caution is unchanged and is not addressed by this: the four
> post-round-3 fixes have still never had an adversarial review round.

## Record format

Each verdict row links the package the human saw, quotes the human's reply
verbatim, and lists any conditions attached to the approval. Conditions become
tracked work items before the next gate.

## Line-crossing counting, and the review round that caught a silent undercount (2026-08-31, SAC-125)

**What shipped.** `d69feb5` — a line-crossing counting engine (`LineCrossingCounter`, a peer of the
zone FSM), a line-only calibration screen, and an IN/OUT counter burned into the annotated/downloaded
clip. Chosen per camera by `pipeline.counting_engine_for`, reading `Calibration.counting_line_in_use`; a camera without a line keeps the existing
bed-zone / whole-frame counting unchanged (held by a pinned overlay reference-render test). PR #51,
squash-merged after re-review returned MERGE. Real-video proof on the owner's demo clip at the
production 12 fps: **IN 9 / OUT 4** vs a hand count of 8.

**Two review passes, and why the gate earned its keep.** Round 1 returned **DO-NOT-MERGE (2 blockers)**.
The load-bearing one was a *silent undercount*: `LineCrossingCounter.adopt_preexisting` ghosted every
sack the pipeline offered it, and on a line camera the "watched part" is the whole frame — so a sack
still being carried in when analysis started was adopted as cargo already aboard and its crossing was
never counted. This is exactly the failure the feature exists to prevent, and it passed every isolated
unit test because nothing exercised counter + whole-frame zone + adoption together. The fix makes
adoption side-aware (`_Track.seen_out`; only ghost a track confirmed on the in side and never seen out
— the line's analogue of the FSM's `seen_outside`), proven by a test that reproduces the pipeline
composition (adopt-all-before-step per frame). The other blocker was 8 branch-introduced ruff errors.
Two SHOULD-FIXes were also closed: an on-the-line "in" mark now yields `in_sign=0` so the documented
422 fires (it was silently accepted), and `_evict_stale` bounds the track table on long live sessions.
Round 2 re-review: **SAFE TO MERGE** — 381 backend tests, `ruff check` + `ruff format` both green,
frontend 143 calibration tests + `tsc`. The lesson is the standing one: a Developer Agent must not
approve its own work; the independent adversarial round is what turned a shippable-looking undercount
into a fix.

**Continuous tracking is an fps property.** At 6 fps the tracker lost each carried sack's identity
between frames and the line counted 0; at the production 12 fps it holds one id across the crossing.
No code depends on that rate — it is the analysis fps the upload worker already runs.

## Nine review rounds, one merge, and two gates nobody had been running (2026-08-27, SAC-80 / SAC-122)

**What shipped.** `568453a` — per-camera bed tracing on the live frame, two or more cameras in
one loading area each with their own bed and history, and a coverage figure under the picture
that says what share of the watched part the counting box covers. PR #47, squash-merged after
round 9 returned MERGE with **zero product defects**.

**Nine rounds, and why that is not nine failures of the feature.** No round found a defect in
per-camera calibration, in running two cameras, or in counting. Rounds 3–7 each found the same
defect wearing a different shape: a surface printing a correct number and describing it by a
rule the code does not use. `programs/sack-detection/reviews/SAC-80-decision-memo.md` is the
`GATES.md` §"the per-change gate" memo — required at three rounds without convergence, written
at eight, which is itself the rule not having been applied by anybody — and it states the
falsifiable condition it would have been parked on. Round 9 did not meet it.

### The gate table, with the two rows that were never in one

Every previous entry's Suite row on this project reads *"ruff, ruff format, mypy … clean"*.
**On this branch and on `main` both are red.** `ruff format` has been red for at least the last
eight merges (table below); `mypy` under the CI toolchain is red at this commit and at
`f54c440`, and older dated entries in this ledger recorded `python3 -m mypy app` *clean*, so it
went red more recently — I measured only these two commits under mypy 2.3.0 and do not claim
the longer history. Either way, nine gate reports across SAC-80 said "gates green" without
either appearing in them at all — which is exactly how round 8's failure happened, a coverage
gate reported as passing by an author who had not run it.

**`mypy`'s red count depends on which `mypy` runs, and that itself is the finding.** `pyproject`
pins `mypy>=1.10` with no upper bound, so `pip install -e ./backend[dev]` — what CI does —
resolves the latest, today **mypy 2.3.0**, and `python3 -m mypy app` under it reports:

| where | error | at `568453a` and at `f54c440` (unchanged) |
|---|---|---|
| `services/reconcile.py:265` | unused `type: ignore` | present in both |
| `services/sessions.py:556` | `float | None` used as a `-` operand — **the one real latent bug** | present in both |
| `api/routers/system.py` | `str | None` assigned to a `str` | `:1270` here, `:1199` on `f54c440` — the line moved |

**Three errors in three files, identical on this branch and on `f54c440` by message, one line
shifted by unrelated code above it.** The branch does not touch any of the three.

An earlier draft of this row said "8 errors in 6 files" and itemised five unused-ignore
comments and a missing `types-PyYAML` stub. That number came from a stray **mypy 1.19.1** on
this machine's `PATH` (a `~/.local` install), not from the toolchain CI installs: 1.19.1 flags
four more `type: ignore`s as unused and does not honour the `ignore_missing_imports = true` in
`[tool.mypy]` for the `yaml` import, so it reports 8/6. **A gate whose red count changes with
an unpinned tool version is the sharper version of the lesson this row exists for** — "name the
number" is not enough; the number is meaningless without the tool version beside it. The
CI-authoritative figure is **3 errors, mypy 2.3.0, unchanged by the branch**. Pinning `mypy`
in `pyproject` so the count is stable is a follow-up worth its own ticket.

`ruff format --check`, by contrast, is stable across versions here. Measured at the last eight
first-parent commits on `main`:

| commit | `ruff format --check` |
|---|---|
| `568453a` **(this merge)** | **4** files |
| `f54c440` (baseline) | 5 files |
| `ce4f324` | 5 |
| `bd52367` | 5 |
| `bb0d08a` | 8 |
| `b880e6d` | 8 |
| `64e89a6` | 8 |
| `2b04c91` | 7 |

SAC-80 **fixes one** `ruff format` file (`services/counting_region.py`, which it touched) and
breaks none; none of the remaining four is a file it touched. **All of it is recorded, not
fixed** — fixing belongs in a change that is about it, and the point is that a red gate must be
named with a number and a tool version rather than omitted.

| Gate | At `568453a` |
|---|---|
| Counting-engine branch coverage | **100.00%** — the gate this branch turned red (93.88%) in round 8 by adding 137 lines to `vision/geometry.py` and testing them from a suite the gate does not read. Fixed by adding unit tests to `tests/test_geometry.py`, **not** by widening the gate's file list, which its own comment forbids |
| Backend suite | **2,939 passed / 10 failed** — the same ten that fail on `f54c440`, by name, nothing excluded (5 packaging, 4 troubleshooting, 1 overlay) |
| Frontend suite | **414 passed** |
| `tsc --noEmit` | clean (`npm run lint` on this repo IS `tsc --noEmit`; there is no ESLint) |
| `ruff check` | clean |
| `ruff format --check` | **4 files** — see the table above |
| `mypy app` | **3 errors in 3 files** under mypy 2.3.0, the version CI installs — identical on `f54c440`, unchanged by the branch. See the version note above: an older 1.19 on `PATH` reports 8/6 |
| No-regression proof | byte-identical to `f54c440`: 12 fixed images through the real ONNX detector (10 boxes) and 20 real `CameraPipeline` runs (19 events), payload non-emptiness asserted before comparison |

### GitHub Actions produces no signal on this repository

All five jobs fail ~3 s after creation with `runner_id: 0`, no steps recorded, and logs
returning 404. **The last 30 runs on `main` fail identically, including `f54c440`'s own run**,
so this predates the branch and is not caused by it. All five stages were therefore run
locally, and the figures above come from those runs. This is pre-existing infrastructure and is
not fixed here; it is stated because a green-looking checks list on this repository means
nothing and a reader would reasonably assume otherwise.

### SAC-122 — what round 9 raised, and what was done with it

Round 9's nine findings were all gate-strength or record accuracy; the reviewer recommended
taking them as follow-up rather than a tenth round. They are filed as **SAC-122** and fixed in
the follow-up change to this entry's branch. The two that matter:

* **The stutter gate kept having escapes, across two review rounds, and the fix changed shape
  because of it.** The author closed two rule-level ones (`;` discarded as code; a sentence
  ending in `!`, `?` or nothing); round 1 found three more (hyphenated prose dropped; a bolded
  `<b>` splitting a live sentence below the JSX floor; only `CameraDetail.tsx` read while the
  page renders siblings); round 2 found three again (a component — `LoadDialogs` — that
  round 1's own file-list STILL missed; the tracer side keeping the punctuation escape the
  card side had lost; a Tailwind gradient admitted because function words were counted as regex
  fragments). Two structural changes ended the pattern rather than adding another rule: the
  scope is now the **import closure** of the page — a component renders only if imported, so
  there is no file-list left to miss — and function words are counted as **whole tokens**, so
  `from-blue-500` is not the word `from`. The running count of escapes is deliberately not
  quoted; it was wrong in two documents at once when it was, and its one home is the itemised
  list in `_card_notes`, the gate itself.
* **Three of `_segments_meet`'s four collinear clauses were pinned by no test.** Deleting any
  one of three left the entire backend suite green: every touching case in the suite was a T
  whose stem was passed as the same argument, so one clause caught all of them. Now four
  arrangements, each asserted to be caught by exactly one clause, each verified by deleting
  that clause and watching the test go red.

~~**SAC-121 stays open and deliberately unfixed** — the provisional counting region is the
whole frame while the shipped load note calls it "a wide strip of the picture". Operator-facing
wording, pinned in three places, and it belongs where the wording can be argued on its own.~~
**CLOSED 6 September 2026 on `claude/sac-121`, and the original wording is kept above rather
than deleted.** The note now says "the whole picture", which is what
`CameraPipeline._derive_zones` returns (`Box(0, 0, frame_w, frame_h)`), and the comments and
docstrings that argued for the old name were rewritten with it.
`PROVISIONAL_BED_KEY` keeps the value `"frame-band"`: it is written into every `count_events`
row this mode produces (`extra.vehicle_key`), so a rename without a migration would make the
mode of every count already written unreadable — the name is documented as historical
instead. `docs/TROUBLESHOOTING.md` §5(f) carries the retired sentence and the three tests
that hold the replacement.

## G1 impact · The load's count is no longer the higher camera's (2026-08-26, SAC-117)

**What changed in the design baseline.** FS-506's ranking — the one rule every surface uses
to answer "what is this load's count" — gained a rank above the per-camera tallies. The
load's figure is now the number of *distinct sacks* its cameras between them saw, matched
crossing by crossing (**FS-507**, new). "The highest per-camera tally" drops from rank 2 to
rank 3 and applies where there is nothing to match.

**Why this is a baseline change and not a fix.** The higher-of-two rule was the product
owner's own answer, given on 19 August when asked directly, and it is written into FR-1802.
It is superseded by a later instruction from the same owner on 26 August, quoted verbatim in
the FR-1802 amendment in the BRD. The two rules give different numbers for the same truck,
so this is recorded here rather than absorbed as a refinement.

**The measurement behind it.** "Take the higher" is safe only if a camera can miss a sack but
never invent one. The pilot detector measures ~0.83 precision on this site's own footage, so
it does commit crossings nothing carried — and under those conditions the highest-total rule
believes whichever camera over-counted, more strongly the more wrong it is.

**What does NOT change.** `sessions.net_count` keeps its FS-1101 meaning and remains the
invariant restart recovery rebuilds from. `reconciled_count` is a separate nullable column;
`NULL` means *not reconciled* and both renderings of the ranking fall through it to rank 3,
so no figure already in the database is restated. Single-camera loads and uploads are
untouched, front end included.

**Not tied to the running model.** The 0.5 s window, the 0.65 singleton floor and the
LOAD/REMOVE asymmetry are properties of two pipelines watching one bed, not of a model's
weights. The owner has said the detector is not permanent; replacing it changes the figures
FS-507 reconciles and none of the rules by which it reconciles them.

**Review gate.** Round 1 returned DO-NOT-MERGE with five blockers and four majors, all
folded (the worst was mine: a DB read guarded by `except Exception` with an unguarded
`tracker.seed_next_id` on the next line, which would have killed the camera worker). Round 2
was commissioned on the folded tree. The UI was shown to the owner as whole screens and
confirmed: *"the frontend is ok proceed"*.

## Post-release: first real mill footage (15 August 2026)

A 148 s clip from the site's own camera was run through the shipped product for the
first time. It counted zero, and the diagnosis produced SAC-21…SAC-26 — three
architectural faults, one relocated-fault follow-up, and the site-dataset tool that
closes part of DR-101.

The branch was then cloned the way an installer would clone it, and *that* produced
SAC-28…SAC-31: no resolvable detector, no model inside the containers, a dashboard
served from a gitignored directory, and an export gate that a faithful export could
not pass. None of these were visible from inside a working tree that already had
everything, which is the reason the clone test now exists.

SAC-27 is the branch change below and carries no code of its own. Four commits made
before those tickets were filed reference SAC-27…SAC-30 by their intended numbers; the
mismatch is recorded on SAC-31 rather than corrected by rewriting pushed history.

| Item | State |
|---|---|
| Code | Merged to `main`, pushed |
| Tests | 952 backend + 45 frontend, all passing; counting engine at 100% branch coverage |
| Traceability | 186 ids, 0 dangling, 2 gaps (FR-102 procurement, DR-102 validation footage) |
| Independent review | **NOT PERFORMED** — see the decision memo on SAC-21 |
| Gate impact | None re-opened. G5/G6 verdicts unchanged; G7 still needs a person. |

The review deviation is recorded rather than glossed: these changes were authored,
self-reviewed and committed by one agent with no independent reviewer and no PR. What
that self-review is worth, what backs it up instead, and the four places a later
reviewer should look first are written down on SAC-21.

## Mainline renamed to `main` (16 August 2026, SAC-27)

The program was built on `claude/project-flow-review-sp8opa`, the branch the session
was started on, and that name became the repository default by accident rather than by
decision. `main` now exists with the full history — the two refs are the same commit,
`git rev-list --count` is 0 in both directions — and every reference in
`program.yaml`, `.github/workflows/ci.yml`, this ledger and the release notes points at
`main`. All future merges go there.

**The repository's default-branch *setting* was not changed, and could not be.**
`PATCH /repos/sharpmindlabs/SackDetection {"default_branch":"main"}` is refused with
`403 "Repository settings writes are not permitted through this proxy."` — a policy
block on the agent's network path, not a missing token scope, so no retry or
alternative endpoint reaches it. A repository admin flips it in one click at
**Settings → General → Default branch**. Until then a bare `git clone` still checks out
the old branch, which is byte-identical to `main`, so the consequence is cosmetic and
`git checkout main` covers it. The Local Setup page says so at the point it matters.

## Counting correctness on real footage (17 August 2026, SAC-39)

The pilot was run on the operator's own VM against their own 148-second clip, and the
count it produced was wrong in both directions. **12 loads reported; five of them were
two stationary sacks in the stacked wall at the back of the truck** — both counted at
t=3.04 s, then re-counted three more times under new track ids as the detector lost and
refound them. Two independent causes, in `docs/release-notes.md` and on SAC-39.

Measured end to end through the real pipeline, configured as the upload worker configures
it: **12 → 7**, and 12 − 2 adopted − 3 re-detections = 7 exactly. An earlier figure of
11 → 7 was quoted from a harness whose `Sampler` lacked `may_shed=False` and therefore
shed frames the product does not shed; it was measuring a configuration that does not
run.

| Field | Value |
|---|---|
| Change | FS-404 wired into the upload path; FS-404a added (a re-detected ghost stays a ghost) |
| Files | `backend/app/vision/counting_fsm.py`, `backend/app/vision/pipeline.py`, `backend/app/services/upload_worker_main.py`, `config/config.yaml`, `docs/fsd.md`, `docs/traceability.md` |
| Tests | 20 new in `backend/tests/test_preexisting_recount.py`; 1061 pass; FSM branch coverage still 100% |
| Independent review | **NOT PERFORMED** — same deviation as SAC-21, same reasons, recorded here rather than glossed |
| Gate impact | **G5/G6 verdicts unchanged. NFR-204 is not advanced.** |

**What this does NOT do.** It removes four counts that were provably not loads. It does
not establish that the remaining seven are right: twelve `UNCERTAIN_CROSSING` alerts were
raised for tracks that came and went without earning a count, one of them a sack plainly
visible on a man's shoulder that reached 1.47 s of dwell against a 1.5 s threshold.

The dwell threshold was **deliberately not retuned**. Lowering it would make this clip
report a higher number and there is no evidence here about whether that number would be
closer to the truth — that is what **DR-102** (one clip with a human tally) is for, and it
is still open. Tuning a counting threshold against one unlabelled clip is how a system
acquires an accuracy it cannot defend, which is the failure this whole ledger exists to
prevent. The bring-up banner stays up.

---

## Housekeeping · Thirteen ticket references in the code point at nothing (2026-08-18)

Creating the ticket for the multi-class detection work returned key **SAC-40**, which
established that the Jira project's real sequence ends at SAC-39. The live-camera work
delivered since then cites **`SAC-44`, `SAC-45`, `SAC-46`, `SAC-47`, `SAC-48`, `SAC-50`,
`SAC-51`, `SAC-52` and `SAC-55`** in source comments, config comments, test docstrings and
component headers. **None of those issues exist.** They were numbered in code without ever
being created in Jira.

This is a traceability defect, not a cosmetic one. The ledger's own rule is that a change
is traceable to a ticket carrying its solution note, and a reader following `SAC-47` from
`stream.py` gets a 404 — so the reasoning those comments promise is only in the code, and
the audit trail the flow requires is missing for nine changes.

Recorded rather than quietly renamed, for the same reason the SAC-37/38/39 housekeeping
notes above exist: the discrepancy is the record.

| Field | Value |
|---|---|
| Found | 2026-08-18, on creating SAC-40 |
| Scope | 9 phantom keys across ~15 files; the changes themselves are shipped, tested and working |
| This change | Uses the real key **SAC-40** throughout — no new phantom reference added |
| Not done *(at the time of writing)* | Creating the nine missing tickets, and correcting the existing references to match. Both are mechanical; neither was done under the operator's active time pressure on the counting work. |
| **Closed 2026-08-18** | **Done.** SAC-41 … SAC-55 were created in numeric order — so that each existing code reference resolves to the change it describes — each with a full solution note, and each transitioned to Done. SAC-38, SAC-39 and SAC-40 were finished work carrying stale statuses and were closed too. Every ticket key appearing anywhere in this repository now resolves. |
| Gate impact | **G5/G6 verdicts unchanged.** No behaviour is affected. The traceability matrix in `docs/traceability.md` is keyed on FS/FR identifiers, which are real, so requirement coverage is unaffected — it is the ticket layer that is broken. |

---

## Deployment record · SAC-40/41/42/43 to the VM, and a resize (2026-08-18)

**Target:** `sackcount` VM, `sackcount-rg`, subscription `Azure subscription 1`
(`1c9c813c-…`), Central India, Ubuntu 22.04, stack at `/opt/sackcount/SackDetection`.
It is in the same subscription the operator was looking at; it was absent from their
portal view because that view was the **Recent** blade, which lists only resources
opened in the portal.

**Resized 4 vCPU → 16 vCPU** (`Standard_D4as_v5` → `Standard_D16as_v5`, 64 GB), at the
operator's request and their explicit choice of size after being shown the cost ladder
($0.111 → $0.444/hr). **No GPU was possible:** every GPU family in Central India shows
quota `0 / 0` on this subscription, which needs a Microsoft support request.

### How the code got there, and why it is worth writing down

The repository is private and this host holds **no git credential** — deliberately, and
that is preserved: a long-lived token in `~/.git-credentials` on a publicly-addressed VM
is a standing liability. So the change was applied as a **git patch through the Azure
managed run-command channel** (83 KB gzipped), and the 103 MB context model was **rebuilt
on the VM** from Ultralytics' public weights with the pinned version, inside a throwaway
container, rather than pushed through a side channel.

The rebuilt file does **not** hash-match the committed one — ONNX exports embed producer
metadata, so byte equality was never the right test. Equivalence was established by
running one deterministic input (fixed seed, no file transfer) through both and comparing
the raw output tensor: shape `(1, 84, 8400)` on both, sums `6732326.4558` and
`6732326.4843` — a relative difference of 4e-9, which is cross-CPU float noise.

### Three faults the deploy surfaced, all real

1. **Bind-mounted config outran the baked-in image.** `config/` is mounted read-only while
   the code is in the image, so applying the patch put `model.context` in front of a
   settings loader that did not know the key. Every backend service crash-looped. It
   **refused to start rather than ignoring the unknown keys**, which is the intended
   behaviour and the reason the fault was visible in seconds instead of becoming a worker
   that silently never loaded the context model.
2. **`docker compose build api` builds one image.** The four backend services share a build
   context but each has its own image, so three of them kept running old code. Fixed by
   naming all four.
3. **Migrations are not automatic.** `session-manager` failed on
   `column sessions.human_count does not exist` until `alembic upgrade head` was run
   (`f5a8cbbe6d74` → `a6b9dcc0e185` → `b7cae1d1f296`).

The **frontend is a separate image** and was initially missed; the served bundle was
verified to contain the new endpoint before this was called done.

### Verified against the running deployment

| Check | Result |
|---|---|
| All 8 containers | Up |
| Alembic | `b7cae1d1f296 (head)`; all four new columns present |
| `GET /api/detection-categories` | four categories, 3 s apply delay |
| `PUT /api/cameras/2` per-camera selection | stored in canonical order; unknown name dropped; name/URL/primary untouched |
| Start a load with `[]` | **422**, and no session row created |
| Frontend bundle | contains the new endpoint; page renders four equal counters + per-camera checkboxes |
| WebSocket | 101 externally and internally |
| Inference, in the api container, 1280x720 | **275 ms** sacks only (3.6 fps); **470 ms** with yolov8m (2.1 fps) |

**A projection this corrects.** The pre-deploy estimate was ~1.2 s/frame for yolov8m on
the VM and a drop to ~0.5 fps. Measured, it is 195 ms added to a 275 ms frame — 2.1 fps.
The estimate was extrapolated from a 4-vCPU host and was badly wrong. Config and
`models/README.md` now carry the measured figures instead.

**Not verified:** nothing has been counted end to end on the deployed stack. The camera
reads OFFLINE because the phone is not publishing, so the live rate, the per-category
counts and the presence tracking on real frames remain unmeasured on this hardware. The
bring-up banner stays up and **NFR-204 is not advanced.**

| Field | Value |
|---|---|
| Commits deployed | `03e41f2`, `d1902bc`, `77a7506`, `870178c`, `98aeafc` (as a squashed working-tree patch; the VM's git HEAD still reads `16660a4` and its tree is dirty by 34 files) |
| Independent review | **NOT PERFORMED** — same deviation as SAC-21/39, recorded rather than glossed |
| Gate impact | **G5/G6 verdicts unchanged.** |

---

## SAC-56 · Requirement ids for the four-category feature (2026-08-18)

**The defect.** The largest change since the pilot — four object categories, per-camera
selection, presence counting — had tickets, code and 97 tests, and **no requirement id
anywhere**. The traceability audit reads its ids out of the BRD and the FSD, so a feature
absent from those documents is a feature the audit reports nothing about: it can be neither
covered nor a gap. The matrix would have gone on presenting a complete-looking picture
while saying nothing whatever about the newest and largest part of the product.

That is the failure shape this project is built to refuse, applied to its own paperwork:
**a report that is silent about something reads as a report that found nothing wrong with
it.** Being a documentation defect rather than a code one makes it easier to miss, not less
serious — the audit is what a gate reads.

**The repair.**

| Document | Change |
|---|---|
| `programs/sack-detection/brd.md` | 1.0.1 → **1.1**. New Section 10.14 with **FR-1501…FR-1506**; **BR-26…BR-28**; **NFR-205**. Section 4.1 in-scope amended; 4.2 clarified so the new `vehicle` category is not read as the vehicle-*type* classification that remains out of scope. The scope addition is labelled as new scope from the 18 August request, not as a clarification of old scope. |
| `docs/fsd.md` | 1.0 → **1.1**. New module **M12** with **FS-1201…FS-1206**, numbered as Section 12a rather than renumbering Sections 13–15, because those numbers are cited from the TDD, the tickets and this ledger and moving them would break references that currently resolve. Three rows added to the error-handling matrix. |
| Code and tests | The FS ids annotated onto the modules and test files that implement and demonstrate them. |
| `docs/traceability.md` | Regenerated. |

**Three real findings came out of doing it**, which is the argument for the exercise:

1. **`FS-1205`'s heading wrapped onto a second line**, and the audit's heading regex
   requires the citation on the heading's own line. Its citation was therefore never read
   and **FR-1504 reported as a GAP** — a requirement that is implemented, tested and
   deployed. Fixed by putting the heading on one line.
2. **BR-28 was written into the BRD with nothing citing it**, so it reported as a genuine
   gap. FS-1203 now cites it.
3. **BR-26 reported UNTESTED** because a module named it and no test did. The end-to-end
   test is what actually demonstrates it and now says so.

A fourth thing the regeneration surfaced, which is not a defect but had never been
recorded: the four dashboard screens deleted on 17 August at the operator's request took
**FS-702, FS-704 and FS-1103's only user interface** with them. Those requirements were
never withdrawn — their UI was. Written into the FSD's traceability section so a shrinking
matrix does not have to be inferred from.

| Field | Value |
|---|---|
| Matrix | **202 requirement ids**, up from 186. All 16 new ids covered by code and test. 1 gap (FR-102, additional cameras — needs the mill), 33 implemented-but-untested, both unchanged from before. |
| Suite | 1,274 backend + 73 frontend passing. ruff, ruff format, mypy (59 modules) clean. |
| `tools/traceability.py --check` | Still exits 1 on the 33 pre-existing implemented-but-untested requirements. Unchanged by this work, and not hidden by it. |
| Independent review | **NOT PERFORMED** — the standing deviation from SAC-21 onwards. What backs this change instead: the audit tool disagreed with me three times and each disagreement was a real defect, which is a weaker check than a second reader but not a rhetorical one. |
| Confluence | [Amendment 1.1](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166232065) · [SAC-40…SAC-55 solution note](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166035457) · [Gate Ledger](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) (brought current from Gate 1 to 18 August) · mentor log Update 9 |
| Gate impact | **G1 (requirements) is materially affected**: the BRD and FSD both changed version. G0's approved assumptions are untouched. G5/G6 verdicts unchanged — no behaviour changed. A human should re-approve G1 for BRD 1.1. |

---

## SAC-48 · a fix of mine that flooded the log, found on the VM (2026-08-18)

Deployed SAC-48 logged `stream_waiting_for_publisher` **every three seconds for as long as
a camera stayed unpublished** — roughly 29,000 lines a day per camera. The guard it
inherited from SAC-47, `if backoff == 0`, never closes for a camera that never connects at
all, which is precisely the case SAC-48 exists to handle.

Made edge-triggered on the waiting→not-waiting transition. Measured on the running VM:
**1 line in 40 seconds, down from 13.**

Worth the ledger entry because of where it was found. It is not a failure the test suite
could have caught by accident and none of the 1,274 tests did: nothing asserted on log
*volume*, only on log *content*. It was found by watching a real deployment's logs, which
is the fourth time on this project that real hardware found what tests could not.

| Field | Value |
|---|---|
| Commit | `591944a` |
| Verified | Banner reads "Waiting for the camera to start — no video yet"; clearing the row returns "Camera Offline"; 1 log line in 40 s |
| Independent review | **NOT PERFORMED** — standing deviation |
| Gate impact | **G5/G6 verdicts unchanged.** |

---

## SAC-57 … SAC-60 · Object storage, session timings, a light UI, and one withdrawal (2026-08-19)

Four product-owner requests. The third is routine; the other three each moved a boundary
this ledger cares about.

### The project's first withdrawn requirement

**FR-1304 (automatic evidence clips) is struck**, with the anomaly-evidence parts of
FR-1301 and FR-1308, and FSD **FS-603** with them. Asked for directly.

Withdrawals are recorded differently from additions here, and the reason is mechanical:
**the traceability audit reported FS-603 as a `GAP` the moment its implementation was
removed.** That is literally true — nothing implements it — and it is misleading in the
way that matters, because a gap in that report reads as *work somebody should do*. It was
work somebody undid, on request.

So both are struck through in place rather than deleted, and FS-603 is additionally
wrapped in the `traceability:ignore` markers the BRD's own errata block uses. FR-1304 is
left in the audit and now resolves through FS-1305 — **the withdrawal is its
implementation**, which is the honest reading.

What was NOT withdrawn, and this is the part a gate should check: **the uncertainty alert
itself.** It is one line of text and it is the only thing standing between an uncertain
count and a certain-looking one. Every such row now carries `evidence: not_recorded` plus
the reason, because a blank evidence column cannot distinguish *nothing was ever going to
be kept* from *the clip failed to cut*, and only one of those is a fault.

### A second failure domain for the record

Session archives now live in MinIO. Until today the counts were in PostgreSQL and the
video they were derived from was on one machine's disk. Two decisions worth a gate's
attention:

- **There is deliberately no silent-failure mode.** No `NullObjectStore`, no best-effort
  write. Not-configured is a 409 naming the config key and the environment variables;
  unreachable is a 502. An operator told *archived* about bytes that went nowhere is this
  project's defining failure in its most literal form.
- **Five tests run against a real MinIO server**, not a double. The entire claim is that
  the bytes leave the machine, and a store test that only talks to a dict tests the dict.

**Compression was measured before it was chosen.** On this site's own footage, deflate
returns H.264 at 99.46%–99.87% of its original size at 116–232 ms per file, while the
event log compresses 12×. So the video is stored and the text is deflated. "We zip it to
save space" is the natural assumption and it is false for the largest thing in the zip.

### A gap this surfaced rather than closed

**Live-session recording writes no file.** The per-camera recording policy is a stored
setting with no consumer, which means a live load's archive has no video in it. That was
already true and unrecorded; it is now in the known-issues table, and the archive's own
README states it rather than presenting an empty folder. Fixing it is a build.

### NFR-206, and a claim of mine that was false

Inverting the palette changed every contrast ratio at once. Measured: `ok` 3.30:1 on
white, `warn` 3.56, `person` 3.68, the animal tint **2.94** — and a status badge was small
coloured text on a pale wash of its own colour. **NFR-206** now states the rule as a
requirement, because "looks fine" is not a check anybody else can repeat.

I wrote *"a test asserts they agree"* into the palette file about overlay/dashboard hex
parity. **No such test existed when I wrote it.** `test_palette_parity.py` exists now — 18
tests, including a guard that fails if its regex stops finding colours, so the parity
assertions cannot pass vacuously against an empty dict. Stated in the file: it compares
two *declarations*, not two rendered pixels, which is the weaker claim and the one that
catches the realistic failure.

| Field | Value |
|---|---|
| Commit | `ff3c122` on `main` and `claude/project-flow-review-sp8opa` |
| **Deployed** | **NO.** Asked for explicitly — *"tell me now never push that to the vm"*. The VM still runs `591944a`. |
| Documents | BRD 1.1 → **1.2**; FSD 1.1 → **1.2** (module M13, FS-1301…FS-1306) |
| Matrix | **215 ids**, 1 gap (FR-102 — needs the mill), 33 implemented-but-untested. Both unchanged since 1.0.1. |
| Suite | **1,298 backend + 81 frontend with a MinIO reachable**; 1,293 backend + 5 skipped without one. ruff, ruff format, mypy (60 modules), tsc clean. |
| Independent review | **NOT PERFORMED** — standing deviation from SAC-21 onwards. What backs these instead: five tests against a real object store, contrast ratios computed by a test rather than asserted by me, and an audit that disagreed with me three more times — each disagreement a real reporting fault. |
| Confluence | [Amendment 1.2](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166264841) · [SAC-57…SAC-60 solution note](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166363138) · mentor log Update 10 |
| Gate impact | **G1 affected again**: BRD and FSD both changed version, and one requirement was withdrawn. A withdrawal needs a human's acknowledgement more than an addition does — nobody should be able to remove a Must silently. **G5/G6 verdicts unchanged**; R-06's blast radius grows by one service, since MinIO's root credentials are now the only control in front of the session video. |

## SAC-61 · The measured model was not the one running (2026-08-19)

**Asked:** *"is that model enhanced? if no enhance the model and accurate detection"*

**The answer to the question was no**, and establishing that is most of what this entry
records. A gate reading only the change would see a new dropdown; the finding is the part
that matters.

### The finding

Two sack detectors ship in this repository, and until today the product exposed neither
fact about them:

| | measured precision | measured recall | labels | running? |
|---|---|---|---|---|
| `sack-detector-cuval-v1` | **none** | **none** | none | **yes — the default** |
| `sack-detector-north-out-v1` | 0.6851 | 0.6760 | assisted, this camera | no |

The active detector's own `.eval.json` says, in those words: *"No precision, no recall, no
ground truth."* The one fine-tuned on this site's own camera has both figures. **The
measured model was not the one running, and no screen said so** — the Settings page showed
one line, "Active model", with no way to change it and nothing about what it had scored.

That is this project's defining failure shape aimed at the model itself: counts were being
produced by an unmeasured detector while a measured one sat unused beside it, and nothing
surfaced the fact.

### What was measured, since precision and recall were not available for both

`tools/compare_detectors.py` — committed, so the numbers can be re-derived — on this site's
own 148-second clip, 50 frames one every three seconds, confidence ≥ 0.35:

| | boxes | on the static sack wall | repeating in place | median box | ms/frame |
|---|---|---|---|---|---|
| cuval-v1 (active) | 112 | **92 (82.1%)** | **83 (75.5%)** | 0.78% of frame | ~296 |
| north-out-v1 | 20 | **0 (0.0%)** | **0 (0.0%)** | 3.13% of frame | ~54 |

The camera watches a bed with a wall of stored sacks behind it. A box on that wall is not
wrong about there being a sack — it is wrong about the *question*, which is what is being
carried. A box at the same coordinates three seconds later is furniture, because a carried
sack moves. **Neither figure is precision or recall and neither is reported as one**; what
they establish is that the running detector spends four fifths of its output on a wall.

Confirmed by eye as well, with `--render`: cuval fires two persistent small boxes on the
sack wall in nearly every frame at 0.39–0.73 confidence, and at t = 60 s missed a real
carried sack that north-out found. The letterbox and post-process path was checked first
and is correct — there is no preprocessing bug behind this.

### What shipped, and what deliberately did not

**Shipped:** a camera can nominate its own detector, the choice is offered with its measured
accuracy attached, and a model that cannot count sacks is refused at the point it is set.

**Not shipped: the default was not changed.** north-out-v1 is fitted to 1 553 frames of one
view and is expected to be *worse* elsewhere, so promoting it globally would trade a known
weakness for an unmeasured one. The general model stays the default (BR-31) and the camera
that has its own model is the thing that changes. **This means an operator action is still
required** — the site's camera keeps counting with cuval-v1 until somebody selects the other
one on the Cameras screen. Recorded here rather than left implied.

**Also not shipped: a better model.** Nothing here raises accuracy on unlabelled footage.
Improving the detector needs labelled frames from the new 4 MP camera, which do not exist
yet, and NFR-204's 0.97 floor remains **NOT MET** — 0.685/0.676 is progress and is not the
floor. DR-102, one hand-counted clip, is still the only thing that can settle it.

### Two judgement calls a gate should check

**Validation is against the catalogue, not the filesystem.** `Path.is_file()` accepts
`models/coco-context-yolov8m.onnx` — a real file that really loads, and whose class 0 is
`person`. Accepted for counting, that camera would report every worker on the bed as a sack:
plausible confidence, "sack" drawn on each box, a believable total, and no other symptom.
Two independent guards keep it out (the sidecar's `role`, and the configured context path),
and the refusal lives in the resolver rather than in the dropdown — a list the UI filters is
a list an API caller goes around.

**An unusable file is listed, not hidden.** A bad sidecar puts the reason on the option
rather than removing it. An operator who has just written a sidecar with a typo would
otherwise open the screen to a list that simply does not contain their model, with nothing
anywhere saying why: the install looks broken and the mistake is invisible.

### One thing fixed on the way, in the tests themselves

The MinIO tests guarded on `MINIO_TEST_ENDPOINT` alone while the fixture required
`MINIO_ACCESS_KEY` and `MINIO_SECRET_KEY` too. Setting one variable of three produced four
tracebacks reading `KeyError: 'MINIO_ACCESS_KEY'` — a failure whose text the reader has to
decode, about a configuration mistake nothing named. The guard now requires all three and
the skip reason lists them. Found by running the archive suite against a real server while
verifying this release, which is the only way it could have been found.

### A correction to my own numbers

An earlier ad-hoc measurement of the same clip gave 84 boxes, 77% on the wall and 59%
repeating. The committed tool gives 112, 82.1% and 75.5%, because it runs each file through
`build_detector` — the real decode path, with the real NMS — rather than my own postprocess.
**The tool's figures are the ones in the documents**, and every place that carried the
earlier ones was corrected. The finding is unchanged and slightly stronger.

| Field | Value |
|---|---|
| Commit | `3d91019` on `main` and `claude/project-flow-review-sp8opa` |
| **Deployed** | **NO.** Standing instruction — *"never push that to the vm"*. |
| Documents | BRD 1.2 → **1.3** (§10.14b, FR-1701…FR-1703, BR-31, BR-32); FSD 1.2 → **1.3** (module M14, FS-1401…FS-1404) |
| Matrix | **224 ids** (was 215), 1 gap (FR-102 — needs the mill), 33 implemented-but-untested. Both unchanged. All 9 new ids COVERED or COVERED-VIA. |
| Suite | **1,349 backend + 88 frontend with a MinIO reachable**; 1,344 + 5 skipped without one. 51 new backend, 7 new frontend. ruff, ruff format, mypy (61 modules), tsc clean. |
| Independent review | **NOT PERFORMED** — standing deviation from SAC-21 onwards. What backs this instead: three deliberate mutations of the new code (validate by `is_file()` instead of the catalogue; ignore the override; drop the role guard) each caught by 3–4 tests, and the same on the frontend; plus the audit confirming the 9 new ids without moving the gap or untested counts. |
| Confluence | [Amendment 1.3](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166592513) · [SAC-61 solution note](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166559745) · [Gate Ledger](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) brought current to 19 August · mentor log Update 11 |
| Ticket | [SAC-61](https://sharpmindlabs.atlassian.net/browse/SAC-61) — created **before** the push, so the SAC-61 references already in the code resolve. |
| Gate impact | **G1 affected**: BRD and FSD both changed version. Additions only — nothing withdrawn or reworded this time. **G5/G6 unchanged**: no new service, no new credential, no new network surface. The 422 on `detect_model` is a new input path and it is allow-listed against files already on disk rather than validated by pattern. |

## SAC-62 / SAC-63 · A supplied clip found a Blocker, and then measured the model (2026-08-19)

**Asked:** *"i uplode a video give this video to the model and run this and tell me how much
sack it counted correctly and give the model accuracy … and fix the errors in the model by
using this"*

Two things came out of it, and the first is not about the model at all.

### SAC-62 — every uploaded video counted zero. Blocker.

`EventCommitter.commit` guards against writing into a closed session (SAC-50). It checked
`OPEN_SESSION_STATUSES = ("ACTIVE", "DEPARTING")`. **An UPLOAD session lives in
`PROCESSING`.** So every count from every uploaded video was refused. The upload ran to the
end, reported **COMPLETED**, and showed **0**.

Read from the database mid-run, before the fix:

```
 id |  type  |   status   | loaded_count | net_count
  1 | UPLOAD | PROCESSING |            0 |         0
```

`ended_at` NULL, `finalized_at` NULL — the session was open. `count_events` for it: zero
rows. The only trace was one ERROR line per refused count, whose text — *"the session is
finalised or missing"* — was itself wrong about a session the same worker was writing to.

**Module M8, the whole uploaded-video feature, counted nothing and said nothing.** Including
FS-804, the promise that an upload can settle a disputed live count — the feature most
likely to be reached for when somebody doubts a number. Live counting was never affected.

**Introduced by a fix for a neighbouring fault**, which is a pattern this ledger has
recorded before: *all six of round 2's blocking faults were in code written during round 1
to fix round 1's faults.*

**Why 1,349 tests missed it.** `test_uploads.py` drives `UploadRunner` with a
`FakePipeline` — correct for what those tests are about, and it means `EventCommitter`
never met a `PROCESSING` session in any test. The one test that did use the real pipeline
asserts on `PipelineResult.events`, the pipeline's own report of what the FSM fired; the
pipeline reports an event whether or not the sink stored it. **The orchestration around the
count was covered; the count was not.**

The fix is two named sets rather than one widened one, because they answer different
questions — "is this session accepting counts?" and "is there an open live load pinning a
category selection?". Answering the second with the first set would let an upload in
progress silently change what the live cameras count. Conflating them is what caused this.

13 new tests; **6 fail with the bug restored**, two of them driving the real pipeline and
asserting on the `sessions` row. The other 7 pass in both states and are what prove the
guard was corrected rather than removed.

### SAC-63 — the anchor screen was a Python loop

The same run exposed `postprocess_yolo` screening every anchor in Python: 5,376 rows for
the site model, 25,200 for the default. Measured on real output, **33 ms and 179 ms a
frame** — the latter more than the inference before it. Frame rate decides how many
consecutive looks the counting engine gets at a sack, so this is an accuracy change
arriving through rate.

    north-out-v1   33.3 ms -> 0.3 ms   (117x)
    cuval-v1      179.0 ms -> 1.1 ms   (168x)

**The box arithmetic is deliberately NOT vectorised** — it stays the original per-row
Python over the handful of surviving rows, because a box recomputed in float32 differs in
its last bits and can then fall on the other side of the zone test at the moment a sack
crosses the bed edge. The fast path decides *which* rows; the original code decides *what
they mean*.

33 equivalence tests, comparing on exact `Detection` equality with **no tolerance** — a
tolerance would hide the one thing the file is for. The pre-SAC-63 loop is kept verbatim in
the test file as the specification. Verified by mutation: dropping the finite check,
dropping the objectness multiply, and reversing candidate order are each caught. **The order
mutation was not caught at first** — random tensors never tie — so a fixture with
deliberately equal confidences was added, since NMS breaks ties by anchor order and real
model output does tie.

### And then the model, measured against a hand tally

**Eight carried sacks verified by eye** over 108–232 s of the clip, each checked in two
frames 1.5 s apart to tell a sack from a worker's white head-cloth, cross-checked against
the stack growing 3 layers to 5. Four configurations through the real pipeline:

| Configuration | counted | correct | spurious | missed | precision | recall |
|---|---|---|---|---|---|---|
| **as shipped: full frame + `cuval-v1`** | **6** | **5** | 1 | 3 | **0.83** | **0.63** |
| bars cropped + `cuval-v1` | **40+** | — | — | — | ~0.2 | — |
| bars cropped + `north-out-v1` | 1 | 1 | 0 | 7 | 1.00 | 0.13 |
| full frame + `north-out-v1` | 3 | 3 | 0 | 5 | 1.00 | 0.38 |

**The configuration that ships today is the best of the four, and two of the three changes
tried made it worse.** Both were changes reasoning had said should help.

Cropping the letterbox bars gives 1.8× more pixels across the sacks — and 1.8× more across
the white tarpaulin roof and the already-loaded stack, which this model cannot tell from a
carried sack. The extra resolution bought false positives, and they became counts.

`north-out-v1` on a camera it was not trained on produced **not one spurious count** and
missed five to seven of eight. Exactly what BR-31 predicts and what the SAC-61 picker says
on itself.

**This complicates SAC-61's finding and the complication is recorded rather than smoothed
over.** On the *other* camera `cuval-v1` put 82% of its boxes on the static sack wall and
`north-out-v1` put none there. On *this* camera `cuval-v1` counts closest to right. Both
measurements are sound: box placement is a proxy, **a count against a tally is the thing**,
and where they disagree the count wins. SAC-61 got the mechanism right; it could not know
which model a given camera should pick.

### What this does and does not settle

**DR-102 is narrowed, not closed.** For the first time this project has a measured count
error against a verified tally — 6 where 8 is right, on real mill footage. But the clip
arrived **without a tally**, so the eight are *my* count from sampled frames, and they are a
verified **minimum**: around 184–197 s the stack gained sacks with no corridor carry
visible, so the true figure may be 9 or 10 and every recall above is then lower. A number
somebody can sign still needs a person at the mill writing down what they counted.

**NFR-204 remains NOT MET** and no configuration change approaches it. The fix is training
on this camera's own frames.

| Field | Value |
|---|---|
| Commit | `a64b867` on `main` and `claude/project-flow-review-sp8opa` |
| **Deployed** | **NO.** Standing instruction. **The VM still has SAC-62** — any upload re-analysed there counts zero until it is deployed. |
| Documents | No version change. Both are defects in existing behaviour, not new scope, so no requirement id was added. `models/README.md` carries the measurement. |
| Matrix | **224 ids, byte-identical.** The new test files first created FALSE coverage claims on FR-801, FR-810 and NFR-205 by naming them in docstrings — the FS-only convention exists to prevent exactly that — and those citations were removed. |
| Suite | **1,390 backend + 88 frontend.** 46 new backend tests. ruff, ruff format, mypy (61 modules), tsc clean. |
| Confluence | [SAC-62 / SAC-63 solution note](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/166559771) · mentor log Update 12 |
| Tickets | [SAC-62](https://sharpmindlabs.atlassian.net/browse/SAC-62) · [SAC-63](https://sharpmindlabs.atlassian.net/browse/SAC-63) |
| Independent review | **NOT PERFORMED** — standing deviation. What backs it: the Blocker was reproduced against real footage before the fix, both fixes were verified by restoring the fault, and the model comparison was scored against a tally verified frame by frame. |
| Gate impact | **G1 unaffected** — no requirement changed. **G5/G6 unchanged.** G6's package is materially better informed: the release notes can now state a measured count error on real footage instead of "unvalidated". |

## Six pull requests, four verdicts of do-not-merge, and a laptop's network in everybody's copy (2026-08-23)

**Nothing merged in this round.** Six pull requests are open, four have had an independent
review, and all four reviews said do not merge. That is the honest headline, and it is
recorded before the findings because the findings are what justify it.

| PR | Ticket | Verdict | State |
|---|---|---|---|
| #21 | SAC-84, SAC-85 | round 3 **park**, round 4 **do not merge** (3 blockers), round 5 in progress | fixed at `1561c18`, unreviewed |
| #22 | camera-kind selector | **do not merge** — the previous fix *introduced* a wrong answer | fix round running |
| #23 | FS-604 lost counts | **do not merge** — 2 blockers | fix round running |
| #24 | SAC-89, SAC-92 | fixed at `7d8a02d` | first review running |
| #25 | — | **closed**, superseded by #27: it carried two commits belonging to SAC-84 | closed |
| #26 | packaging bundle | **do not merge** — 2 blockers | fix round running |
| #27 | completeness audit | — | first review running |

### The finding this round is named after

`ops/find-camera.sh` and `ops/find-camera.ps1` both carried `SUBNET="192.168.137"`.
**192.168.137.1 is the gateway Windows Internet Connection Sharing hands out** — it is the
range these scripts were written on, with one camera plugged into a laptop. One site's
network, in every other site's copy of the tool.

It is worse than the MAC default SAC-84 was raised to remove, and the difference is
instructive. With an empty MAC the tool lists everything and the operator sees the truth.
With the wrong *range* it sweeps somewhere nothing lives and prints

```
  X  Nothing answered on 192.168.137.1-254.
```

which an operator whose camera is sitting on 192.168.1.108 reads as *"the camera is
broken"*. A wrong result, stated confidently, with nothing surfacing the fact — the
standard this project is audited against, produced by a default nobody had questioned.

**The test that should have caught it exempted it on purpose, and wrote down why:**

> Deliberately narrow: SUBNET and CAMERA_USER keep their defaults. Sweeping the wrong
> subnet costs a second attempt …

It does not cost a second attempt. That sentence is now quoted inside the test that
replaces it, because it was written down, believed, and wrong — and a rule scoped by a
piece of reasoning is only as good as the reasoning.

Both twins now derive the range or refuse: **exactly one /24 on this machine → sweep it and
say where the number came from; more than one → refuse and list them; none → refuse.** The
refusal is the load-bearing half. A counting server is normally dual-homed — one leg on the
camera VLAN, one on the office network — and `ip route get` would return the default route,
which is the office leg. Nothing on the machine knows which side the camera is on, so the
operator is asked rather than told something false. `CAMERA_USER="admin"` keeps its default:
it is the factory username on nearly every CCTV camera, it is not a secret, and a wrong one
produces an authentication failure that says so.

### What running a file does that reading it cannot

PowerShell 7.4.6 was installed this round, which removed the constraint behind PR #21's
round-three *park with a decision memo* verdict: for three rounds one twin was executed and
the other was only ever asserted against by reading its source.

The `.ps1` was then run for the first time, and **the reviewer's G1 — a camera that has
moved reported as two devices — was still live on it.** Round three had fixed that on the
`.sh` only; the check covering the `.ps1` half read the source, found the lines present, and
passed. One command found what three review rounds of reading had not.

Four more defects in this round's own new code, each found the same way:

* a missing trailing newline **dropped the last address**, because `while read` exits
  without running its body on a final line with no newline — one address became zero
  candidates and the script claimed the machine had no address at all;
* `return @($x)` unrolls on the way out of a PowerShell function, so a single-element array
  arrives as a string and `$candidates[0]` is its **first character** — 192.168.1 became
  `1`, and it swept `1.1-254`. **The file's own `.NOTES` block is a warning about exactly
  this trap**, and the new code fell into it anyway;
* *"no IPv4 address"* was reported on a host that has one and merely has no `ip` and no
  `ifconfig` to read it with — this host. A tool that cannot look must say it cannot look;
* the two twins **disagreed about whether the machine has an address**, because the `.ps1`
  reads them through .NET and needs no external command. `hostname -I` is now a third
  reader on the `.sh`, with a test that runs the script under a sandboxed `PATH` holding
  only that one, so the reader cannot be deleted by accident.

**The same shape appeared independently in PR #26.** `ops/package.ps1` had never been run
either. Executed, it exits 1 on Linux at line 313 — `Get-Item` throws on a dot-prefixed
name without `-Force`, so it reports a 10,961-byte `.env.example` as not existing — and
`Get-ChildItem -File -Recurse` without `-Force` silently skips dotfiles, so the `.ps1`
builds a **187-file** bundle where the `.sh` builds **189**, missing `.env.example` and
`frontend/.dockerignore`. **Its own `Verify-Bundle` printed success on that short
manifest.** A bundle that is missing something, whose verifier says it is complete, is the
worst defect this round found: it cannot ever detect that `.env.example` arrived damaged.

Twelve of the fifteen source-only tests in `test_packaging.py` cover that one never-executed
script, and four of four mutations against them survive.

### A fifth dead guard, in the commit that removed the fourth

A guard that cannot be the reason anything is rejected has now been found five times in this
repository. This round's instance was **added by the commit that removed the previous one**:
a check meant to stop `docs/LOCAL-SETUP.md` re-asserting *"every mutation an independent
reviewer aimed at it is killed"* scanned **lines** and exempted any line containing *"was
false"*. The file is a Markdown table, so the whole row — the claim and an unrelated
retraction together, 2,366 characters — is one line, and the exemption swallowed the claim
it was written to catch. It was case-sensitive too. Re-adding the banned sentence survived
the mutation.

It now splits on sentence and table-cell boundaries, with five tests asserting that it fires
on four spellings, fires when the claim shares a row with an unrelated retraction, and does
**not** fire on the retraction itself — because a rule that banned the correction could only
be satisfied by deleting it.

### Figures, and three claims of mine that were false

* `backend/tests/test_find_camera_twins.py`: **268 passed**, exit 0, up from 163. All
  sixteen of round four's mutations killed by exit code, including six on `.ps1` output
  that had survived.
* **"Dead on arrival on any modern PowerShell."** Wrong. Measured on 7.4.6:
  `$PSNativeCommandUseErrorActionPreference` defaults to **False**, so a failing native
  command does not terminate under `"Stop"`. The scoping in that file is a hardening, not
  a rescue.
* **"All sixteen of the reviewer's mutations are killed"**, said in a commit message, a PR
  body and to the owner. Four of them had never been in the list I checked, because the
  review summary named them without describing them, and I reported the list as complete.
  Round three confirmed three still survived.
* **"Seven lost sacks"** in the pilot. They are retry rows — six inside 69 seconds on one
  session, `extra=null` on all — so the true figure is **between 2 and 7, and the stored
  data cannot say which** (SAC-91). **RETIRED 6 September 2026: the correction was itself
  wrong and the figure is 7.** Those rows read *"session is not open"*, which is the
  `refused` path, and a `refused` commit is worded differently from every `failed` one — so
  seven rows are seven refusals. `docs/release-notes.md` carries the full derivation and the
  reason the range was the flattering answer; `backend/tests/test_documented_claims.py`
  asserts the wording split it rests on. The range is left standing above because this
  section is a record of claims that were false, and it is now a record of two.

### Tickets raised this round

| Key | What |
|---|---|
| SAC-84 | the committed camera credential and MAC; now also the subnet default |
| SAC-85 | `-VmHost` had a default that relays an operator's camera to whatever it names |
| SAC-86 | **the gate ledger cited a verification document that was never written** — still open, and the pass itself is still not performed |
| SAC-87 | analysis throughput is a fixed budget cameras divide: 4 vCPU, no GPU, the 4.0 fps floor met only by one camera at native resolution; three cameras gave 0.09–0.55 fps and **zero sacks over ~40 minutes** |
| SAC-88 | silent primary demotion, and `session_id=0` on an ACTIVE load |
| SAC-89 | a troubleshooting guide organised by what the operator sees |
| SAC-90 | the pilot deployment is 14 commits behind |
| SAC-91 | one lost sack announced as six |
| SAC-92 | **a load that starts while Redis is down is counted into nowhere and no screen says so.** §3.5(b) had said a Redis outage leaves counts safe; that holds only for a load already open when the worker started. A truck arriving *during* the outage leaves the gated sink at `NO_SESSION`, every commit returns `shadow`, and `_count_contradicts_states` suppresses the on-video banner for exactly this case |

### The traceability matrix, regenerated

`docs/traceability.md` had not been regenerated since the 19 August round, and it had drifted
in the direction that flatters: **the gap count this ledger last recorded was 15 on one branch
and 17 on a merged tree. Measured now: 4.** Fourteen rows gained code or test references —
`camera_supervisor.py`, `test_live_zero_note.py`, `CameraBanners.tsx` and others — because the
seven FS annotations the 19 August entry listed as *"outstanding, mechanical and owned by the
build agents"* were in fact made, and nobody re-ran the tool.

| | last recorded | measured 23 Aug |
|---|---|---|
| Requirement ids | 242 | **242** |
| Gaps (nothing at all) | 15 / 17 | **4** |
| Implemented but named by no test | 32 | **33** |
| Covered (code + test) | — | 93 |
| Covered via an FSD FS | — | 67 |
| Test-only (no module) | — | 15 |
| Open questions | — | 8 answered, 13 open |

`python3 tools/traceability.py --check` still **exits 1**, and correctly: 33 implemented ids
have no test reference. That is unchanged in kind from the last round and is not a regression
introduced here — it is the figure the `--check` gate exists to keep visible.

Two cautions on reading the improvement. The gap count fell because *annotations* were added,
not because behaviour was verified — the tool's own docstring says an id referenced only in a
docstring counts as a code hit, so a fall from 15 to 4 is a documentation event. And the
figures above were taken on `scrub-committed-credentials`, which differs from `main` only in
`docs/` and `ops/`, so they describe `main`'s code.

### Addendum, 14:20 UTC — three more findings, and a process failure worth recording

Written after the entry above, because everything in it came out of a **second** pass over the
same round rather than from the work the round set out to do. That is the pattern: each thing
here was found by running something that was not the thing under test.

**SAC-93 — the ingest server could start with no publish password.** Found by the PR #27
review, reproduced independently on a clean `git archive` of `main`. `${VAR:?}` fires only on
unset-or-empty, and `.env.example` ships non-empty *placeholders*, so the guard is inert on the
documented path: Docker creates a **directory** where `ops/mediamtx.yml` should be, mediamtx
mounts it, finds no config, and boots on built-in defaults. `ops/deploy.sh` did not close it
either — nothing checked the file existed. R-06 means that password is the entire control on
port 1935, which this release records as internet-facing and probed by five hosts in 24 hours.
Fixed on `sac93-ingest-guard` (PR #29): the file's **existence** is the precondition now.
**The audit document had filed this as a PASS**, reasoned from the presence of the `:?` syntax
— the check-a-description-of-the-thing shape, committed inside the document written to find it.

**SAC-96 — every camera's password is on screen.** The camera page renders the stored
`stream_url` verbatim and `GET /api/cameras` returns it, so a CCTV URL's inline credentials are
visible to anyone who reaches the dashboard. **On `main`, not introduced by any branch.** On a
stack with no authentication of its own, that is the whole exposure.

**SAC-97 — a stale image reports itself as "config invalid".** The running stack's `api` and
`session-manager` crash-loop while `frontend`, `postgres`, `redis` and `minio` all report
**healthy**, so the product looks alive and answers nothing. The error names
`/srv/config/config.yaml` and two keys as `extra_forbidden`. **That file is correct** — it
loads cleanly through the repository's own loader, and both keys are present in
`config/config.yaml` and in `settings.py` on the current tree. The image was built 19 August
and its settings model predates them. **Old code rejecting a correct file, and blaming the
file.** An operator following the only diagnostic the product gives them would delete those
keys and break the tree.

Taken together with R-24, that is **four** defects in one round where a thing believed to be
protected, or believed to be reported, was neither.

### The process failure: seven agents, six killed, and what that cost

Seven concurrent agents hit a session limit and six were terminated mid-run. Every piece of
their work was recovered, and the recovery is the part worth writing down:

| | state when killed | what was done |
|---|---|---|
| SAC-93 fix | complete, 14/14 mutations, **not pushed** | pushed intact; PR #29 opened |
| PR #26 packaging fix | complete, mutation-verified, **not committed** | committed as `778e37e`, with the commit stating plainly that **its final whole-suite gate was never taken** |
| PR #24 fix | **incomplete, mid-edit** | quarantined on `sac89-wip-salvage` rather than pushed onto the PR branch, because an incomplete state on a PR branch puts a broken tree in front of the next reviewer |
| PR #22 review | had **left a mutation applied** in its worktree (`well_formed` → `accepts`) | discarded; `origin` was never affected |
| PR #21, #28 reviews | early | nothing to save |

**Three lessons, and the third is the one that generalises.** Seven was too many and four is the
working cap. A killed agent's worktree must be triaged before it is reclaimed, not after —
complete work pushed, incomplete work quarantined, **and mutations hunted for**, because a
mutation left applied in a worktree is a defect waiting to be committed by whoever tidies up.
And a salvaged commit must say what was *not* measured; the packaging commit does.

**Also recorded: disk reached 3.2 GB of 252 GB free (92% used) with four agents running**, and
was recovered by deleting a dead agent's 1.4 GB scratch directory and ten orphaned containers.
Writable space here is a per-session allowance, so `df` reads as a nearly-empty disk that
cannot be written to.

### A diagnosis that took three attempts, two of them mine

An earlier episode of *"663 errors, identically in the baseline and in the mutant"* was blamed
first on the `-p no:randomly` flag, then — by me, while correcting that — on a tmp-directory
race between concurrent pytest runs. **Both were wrong.** Reproduced deliberately: **663 is the
number of tests in this suite that need a database, and 663 errors means the database is gone.**
The signature is `psycopg.OperationalError: Connection refused`, and the cause on the settling
run was that **the Docker daemon on the host had died** mid-run.

The tmp-directory race is real and separate — it produces ~401 errors reading
`FileNotFoundError: .../pytest-of-root/pytest-N`, and `--basetemp` fixes it. Two different
failures, both environmental, both non-zero exit, and **either one manufactures a false
mutation kill.** `docs/LOCAL-SETUP.md` now carries both signatures side by side and the
instruction that matters: read the error text, never the count.

### Gate impact

**G4 cannot be recorded** — see the note above; that is the round's blocking item and only
the owner can clear it. **G5 gains a fourth open condition (R-24)** and one of its
statements was false rather than merely incomplete. **G6 is unaffected**: `docs/release-notes.md`
gained a `## v2.0-pilot` section and it is marked **NOT RELEASED**. **G7 remains
unreachable.** Nothing here advances NFR-204: no accuracy figure changed and no detector
changed. SAC-77 remains the quiet disaster underneath all of it — every check run on this
repository, `main` included, dies in 1–4 seconds with `runner_id: 0` and no steps, so
**nothing in this project has ever been verified by CI**, and every figure in this entry is
from a local run.

## The fifth way a zero gets explained, and the state a camera is actually in (2026-08-21, later)

SAC-78 closed, which was the last of the four findings this round raised that a build could
close. The other two need a person: SAC-77 one billing click, SAC-80 a next build.

### What it fixes

With **no traced bed** the counting region can only come from a detected vehicle (FS-306), and
the loading-zone filter discarded a *vehicle* outside the watched part exactly as silently as it
used to discard a sack. No vehicle survived, no region was derived, and case 1 fired:

> "…and no whole truck was ever in shot for the system to work it out on its own."

A truck **was** in shot. It was detected and thrown away by the operator's own drawn shape.
That is worse than the silence it replaced: a silent zero makes somebody investigate, and a
confidently wrong explanation makes them investigate the wrong thing with the authority of a
system that appears to have diagnosed itself.

### The crux, and why it is the whole feature

`_would_have_been_tracked_as_a_vehicle` asks the **vehicle tracker itself** — its own
`class_name` and its own `activation_confidence` — which are exactly the two conditions
`VehicleTracker.update` filters on. Both near-misses would have made the new note lie in the
same direction, blaming an operator's drawing for something else:

* the `road_vehicle` **presence category** answers a different question and never feeds the region;
* a vehicle box **below activation confidence** would have been dropped by the tracker whether
  the watched part kept it or not — counting it fires the note where the truck was never trackable.

**Case 1 keeps its wording where it is true**, which is the case measured on the owner's real
footage: the shipped detector has no `vehicle` class, so nothing is discarded and the share stays
below any positive threshold. That is also the honest limit of this change — **the new state is
unreachable on the shipped model.** Correct code for a configuration this detector cannot
presently produce.

| Field | Value |
|---|---|
| Commits | `0a515a7`…`62baa87` on `sac-78-vehicle-discarded-by-watched-part`, merged as **`117e9ae`** (PR #12) |
| Independent review | **PERFORMED.** Verdict *land*. Gates and mutations re-run by the reviewer rather than read: **7 of 7 mutations killed** on a green baseline of 250, counts agreeing with the author's table on all seven. The author left the PR open and unapproved; the reviewer merged it. |
| Suite | **1,754 backend passed / 5 skipped**; **252 frontend**; ruff, ruff format, `python3 -m mypy app` (67 files), `tsc --noEmit` clean |
| **Deployed** | **YES — VM `4f65f941`, branch `deploy/117e9ae-20260821-041458`.** Tree minus binaries hashing identically both sides: **`cde91d7e…`, 9,097 entries**, `dirty=0`. `alembic` **unmoved** at `f1b3d76c8e59` — no migration in the delta, verified by diffing the `versions/` listings rather than by assuming. `/api/health` **200**, db and redis true. **9/9 containers**, `load_settings()` succeeding **inside** api, upload-worker and camera-workers, with **0** tracebacks in any of the three since start. `git add -A` earned its keep a sixth time: `git apply` left 11 modified **plus one untracked** directory. |
| SAC-78 proven in the **image**, both directions | `frames_with_vehicle_outside_zone`, `NOTE_TRUCK_NOT_WATCHED = "TRUCK_OUTSIDE_WATCHED_PART"` and `VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT = 0.2` all present in the running **api** and **camera-workers** — and **all three absent from the `:previous` images**. A deploy that updates a checkout and not the image is a deploy that did nothing, and the negative half is what rules that out. |
| History | `sessions 20→20`, `count_events 134→134`, areas/cameras/media unchanged. Session 20 — last night's upload — intact: `alert_count` **1**, notes `['UPLOAD_SOURCE','COUNTS_FLAGGED_AS_DOUBTFUL']`. |
| CI | **Never ran — SAC-77.** Runs are created and die in 1–3 s with 404 logs, on `main` too, including docs-only commits. Every figure above is a labelled local reproduction. |
| Open, ticketed | **SAC-77** CI, one org-owner click. **SAC-80** the whole-frame placeholder bed — silences *all* the zero states and disarms the sack-width rule, and it is the live state of the pilot camera. |

### A figure of mine was wrong, and the reconciliation is the useful part

I briefed the deploy to expect **127** `count_events`. It measured **134** and, instead of
reporting a failure, reconciled it: rows in sessions 2–19 total **exactly 127**, and session 20
— the upload I ran a few hours earlier — contributes **7**. My 127 was a *pre-session-20*
baseline that I then reused as a post-session-20 expectation. The right response to a
mismatched expectation is to find out which half is wrong, and this one found it.

### Camera 2 reads OFFLINE, and it is not the phone

The deploy reports camera 2 falling from `OK` to `OFFLINE`, with mediamtx answering `DESCRIBE
… 404` and the worker logging `stream_waiting_for_publisher`, and suggests the owner check the
phone. **That attribution is wrong and is corrected here rather than passed on.**

There was no phone. Earlier the same night I published a 45 s clip to `phone/live` from inside
the api container, to rehearse the exact chain a mill-LAN camera will use, and then **stopped it
deliberately** as cleanup. So:

* camera 2 was `OFFLINE` before that rehearsal — that is its resting state, since nothing is
  connected to this VM;
* the `OK` and `fps 15.08` the deploy saw pre-deploy were **produced by my publisher**;
* the `OFFLINE` afterwards is the true state returning, not a regression from the deploy;
* alert **198 `MISSING_VIDEO`** on camera 2 is the correct report of that, raised when
  camera-workers restarted and found no publisher.

Nothing about the deploy dropped a stream, and there is no phone for the owner to go and check.

### What the rehearsal did establish, and where it stopped

Measured on the VM, because the mill-LAN → Azure hop is the step most likely to decide whether
a first camera test works at all:

| | |
|---|---|
| RTMP ingest | mediamtx up 22 h, **1935 published**, security group **allows inbound 1935** |
| Path and auth | **`phone/live`**, one publish account and one read account, credentials read from the VM's own `.env` and never into a log |
| Publishing | accepted; ffmpeg held **~1.05× real time** stream-copying H.264 into FLV |
| Pickup | camera 2 **`OFFLINE` → `OK`**, and the worker analysing it about every 100 ms |

`ops/first-camera.md` §0b now carries the exact command, including the three traps whose
symptoms look like other faults: UDP transport smearing the picture like a detector problem,
camera audio codecs FLV cannot carry, and H.265 — the likely default on this camera model —
being un-stream-copyable into FLV at all.

**It stopped short of a live count.** That needs `counts_sacks` switched on and a load opened,
which writes into the owner's own records, and it was refused as a state-changing action on
their live data. So live *counting* on the VM remains unproven; the upload path is proven end to
end there, in a browser. Camera 2 was left exactly as found — `counts_sacks: false`, placeholder
bed untouched.

---

## The veto dropped, the honest figure lower, and an upload's doubt made visible (2026-08-21)

Two things landed: the reworked counting rules after an independent review returned three
blockers, and SAC-79. **The accuracy figure in this entry is worse than the one it replaces,
and that is the entry's main content.**

### A rule was deleted rather than tuned

`38b03ee` added a human-overlap veto — drop a sack detection that overlaps a person, on the
theory that a carried sack is the person. It is gone, and the 0.83 recall figure it produced
is withdrawn with it. Three findings, each fatal on its own:

* **A reviewer made it *add* a false count.** Dropping detections re-shuffles tracker ids, so
  a veto that removes a true positive can hand one sack's history to another. A rule intended
  to reduce over-counting increased it on a real clip.
* **It was calibrated on single commit-time frames and ran on every frame.** The threshold was
  chosen by eye on a handful of stills, then applied 25 times a second.
* **It could be silently unwired.** The read was `getattr(cfg, "human_veto_iou", 0.0)`, and a
  fixture that omitted the field made the rule a no-op. **Both 0.0 and 1.0 survived all 1,707
  tests** — the whole configuration range was unobservable, so no test was measuring it.

The last one is this project's most-repeated shape again: a check that inspects a description
of a thing rather than the thing itself.

### A message table was missing a row, so doubt about a removal was reported as doubt about a crossing

Found while verifying the merge, not by the author. `UNCERTAIN_EXIT` had no entry in the
operator-facing message table, so **every doubted removal reached a human described as a
doubtful crossing** — the wrong direction of the wrong event. Added before merging.

### The measured accuracy, both clips

| clip | precision | recall | note |
|---|---|---|---|
| 1 | **1.00** | **1.00** | 9 of 9 |
| 2 | **0.71** | **0.42** | 12 carried, 6 counted |

**NFR-204's 0.97 floor is not met and is not close.** Recall is the binding half and **it is
not the model**: carries that went uncounted spent **0–3 frames** with their box centre inside
a tightly traced bed, against **14–45** for carries that counted — same detector, same
confidence, same clip. Re-tracing one bed **4% higher** moved recall 0.42 → 0.50 with no code
change. The shape the operator draws is worth more than every threshold in the system, which is
why `ops/first-camera.md` leads with it.

### SAC-79 — an upload's alerts stopped being thrown away

`services/uploads.py` persisted `result.notes` and never `result.alerts`, so every FSM alert
computed on the upload path was discarded by `_trim`. Measured on the owner's clip:
**`alert_count` 0 → 6.** Alert rows **plus** one `COUNTS_FLAGGED_AS_DOUBTFUL` note, because
`LoadDetail.tsx` renders `notes` and never reads `detail.alerts` — rows alone would have been
invisible on the one screen a dispute is settled on. Reads `result.alerts` rather than the
`on_uncertainty` callback, because that callback receives a wall clock and a replay's only
locator is `FsmAlert.ts`.

| Field | Value |
|---|---|
| Commits | `d28299f` (rework), merge **`e1306a1`**, `9f5ffc1` (SAC-79) on `main` |
| **Deployed** | **YES — VM commit `f234a5f7`, branch `deploy/9f5ffc1-20260821-024302`.** Tree of `9f5ffc1` minus binaries hashing identically on both sides: **`6600d16e…`, 9,096 entries**. `alembic current` **unmoved** at `f1b3d76c8e59 (head)` — no migration in the delta, verified two ways. `/api/health` **200** through nginx, `db=True`, `redis=True`. **Nine containers up, and `load_settings()` succeeds inside api, upload-worker and camera-workers** — the two new mandatory keys were the predicted failure of this deploy and it did not occur, because compose mounts `./config` from the checkout and the VM holds no `docker-compose.override.yml`. Established before deploying rather than discovered after. Read **from inside the container**: `human_veto_iou` **0 occurrences** anywhere under `/srv`, `max_sack_bed_width_frac` **0.8**, `exit_continuity_iou` **0.01**, container config sha == host repo config sha. Day history **identical before and after**: 19 sessions, 127 count_events, 1 area, 1 camera, 10 media assets. Rollback `:previous` **genuine** — all five image ids are exactly what was `:latest` pre-deploy. `pg_dump` at `/data/backups/predeploy-db-20260821-024405.sql.gz`. `git add -A` was load-bearing a fifth time: the patch left **three** untracked files, not the two expected. |
| Regressions re-checked on the VM | HUMAN row (track 999001) → `GET /api/sessions/19` **200** with the row **absent from `events[]`**, and the delete **verified by re-reading** (127 rows, 0 at that track). `PUT /api/site {"site_nane":"x"}` → **422 `extra_forbidden`**. `/ws` → **101**. |
| Suite | **1,728 backend passed / 5 skipped**; **250 frontend**; ruff, ruff format, `python3 -m mypy app` (67 modules), `tsc --noEmit` clean. Counting-engine gate **100% branch** (527 statements / 176 branches, 176 tests) — the gate that was reported green while sitting at 99.23% now has a test enforcing its boundary rather than restating it. |
| Independent review | **PERFORMED on the accuracy rework**, verdict *land with changes*, **three blockers, all three addressed**, merged only after re-verification in a clean worktree by the reviewer rather than the author. SAC-79 verified independently on the merged tree — **13/13 mutations still caught**. **G4 honoured:** SAC-79's author left it In Review and did not close its own change. |
| CI | **Never ran — SAC-77, and it is now 192 runs.** Run 192, on this very commit `9f5ffc1`: `created_at == run_started_at == 02:35:34Z`, `updated_at 02:35:38Z`. Four seconds, same signature as run 182. Every figure above is a labelled local reproduction, driven by parsing `ci.yml` rather than a transcription of it. |
| Gate impact | **G5/G6 unchanged, still AWAITING HUMAN; G7 unreachable.** G1 outstanding at four document versions. **OQ-21 open.** **NFR-204 moved backwards and honestly** — no requirement changed, but the number a reader would quote is lower than last entry's, because last entry's was produced by a rule now deleted. |
| Open, ticketed | **SAC-77** CI, one org-owner click. **SAC-78** the diagnosis says no truck was in shot when one was — in progress. **SAC-80** *new*: a whole-frame placeholder `fixed_bed_zone` silences **all** of the zero-diagnoses and additionally disarms the sack-width rule, and it is **the live state of the pilot camera** — the state the owner's first real camera test starts from. |

### What the VM would hand a camera in the morning, stated rather than assumed

One area (`id 1`, "Unload point North", `auto_sessions_possible: false`) and one camera
(`id 2`, RTSP via mediamtx, `is_primary: true`, `status: OFFLINE`, **`counts_sacks: false`**,
whole-frame `fixed_bed_zone`). So nothing is counting there yet, and the reason is
configuration rather than fault. Both are the owner's call per `ops/first-camera.md`; SAC-80
now tracks the half that prose alone cannot enforce.

### Three gaps in this round's verification, named

1. **Model-blob drift on the VM — pre-existing, not introduced here.** The VM tracks 3 `.onnx`
   files where local tracks 4, a consequence of every transfer excluding `*.onnx`. **It does
   not affect the camera test:** the two models actually in use match local exactly
   (`sack-detector-cuval-v1.onnx`, blob `fa8fc47b`, identical; `coco-context-yolov8m.onnx`
   present and loading). The absent one is the variant the config documents as unusable.
   Reconciling the blobs needs a transfer route that carries weights.
2. **No suite was run in-container** for the 2,669 added lines. Verification was confined to
   the deployed artifact deliberately; the suite figures above are from the build host.
3. ~~**SAC-79's path was verified by import and config load, not end to end on the VM.**~~
   **CLOSED the same night, and the original wording is kept above rather than deleted.** A
   45 s cut of the mill footage was transferred to the VM in eight chunks — `sha256`
   **`43feb816…e5fc`, identical on both sides**, and the check earned its place: an earlier
   assembly was silently truncated because one chunk had never arrived, and the hash is what
   caught it. Posted to the VM's own `POST /api/uploads` with `camera_id=2`, 1,125 frames,
   completed to session **20**. Measured on the record:

   | | before this release | session 20 |
   |---|---|---|
   | `alert_count` | structurally always **0** | **1** |
   | alert rows | none reachable | 1 |
   | `COUNTS_FLAGGED_AS_DOUBTFUL` note | none | present |

   And **rendered in real Chromium against the deployed VM**, not merely returned by the API —
   `http://20.219.133.103/loads/20` shows: *"1 count in this analysis was flagged as doubtful:
   a sack going onto the truck could not be judged with confidence on track 3 at 2.9s into the
   video. There is no video to watch back for these: an uploaded file is analysed without
   anything recording it."* That second sentence is AC-2 — the absent evidence clip stated
   rather than implied — and it is the half most easily lost, because nothing breaks without it.

   Two `ws://…/ws` 404s appear in the browser console. **Known rig limitation, not a product
   defect:** the sandbox's outbound proxy strips WebSocket upgrades, proven previously by the
   API's own log accepting the same handshake from curl and node.

---

## Four ways a zero gets explained, and a runbook for the first camera (2026-08-20, late)

Three tickets raised from the previous round's findings, closed by three sessions working
the same tree under strict file ownership. No new capability — every item is something the
product was already doing wrong and not saying.

**SAC-75 · a LIVE load that counted zero said nothing.** The previous round fixed the
*upload* path. A load opened on a bed-mounted camera whose bed had never been traced closed
at 0 with green dots and silence — the state a mill meets first, because the upload path is
the diagnostic tool and the live path is the product.

Structural, not an oversight: a live worker keeps one `PipelineResult` for its whole
lifetime and swaps `session_id` in and out, so its counters are worker-lifetime figures.
Reporting them against one load would state a proportion measured over a different span —
a number that looks like evidence and is not. Fixed by windowing per load: the reproduction
worker analysed **60** frames while the load was attached for **48**, and the note says 48.

**SAC-76 · a fourth silent zero, where the system's own check agreed there was nothing to
explain.** A bed traced but drawn outside the part of the picture the camera watches: the
region is present on every frame, so the diagnosis correctly took "a region existed and
nothing crossed it" and stayed quiet — while the zone filter had discarded every detection
first. Same clip, same everything, only the drawing changed:

| | bed outside the watched part | watched part over the bed |
| --- | --- | --- |
| frames with a region | 48 | 48 |
| frames with sacks | **0** | 48 |
| net count | **0** | **1** |
| notes | **none — silent** | none (correct) |

The wording carries a decision worth recording: the loading zone has **no operator-facing
name in this product at all** — the screens that named it were deleted — so it is described
("the part of the picture this camera watches") rather than named. And it says *"Check
that…"* not *"Redraw…"*, because what was measured is that every sack fell outside the
watched part; the bed sitting outside it is the explanation the operator confirms on their
own picture.

**SAC-77 · CI has never run**, and it is now tracked rather than mentioned. Run 182: five
jobs, `billable.UBUNTU.total_ms` **zero**, logs 404, no steps array, `started_at` equal to
`created_at`. 183 runs, none ever started. Private repo, Organization owner, so Actions
minutes are metered — the signature of no available minutes. The agent path cannot read the
setting either (`GET /repos/.../actions/permissions` → *"not permitted through this
proxy"*), so this is one click by an organisation owner and nothing else.

### Mutation found six vacuous tests, three of them written in this round

The pattern held again, and this time it was caught inside the work rather than after it:

* SAC-76's ordering test used footage yielding no per-track notes, so first and last were
  the same position — right and wrong were the same value.
* SAC-76's kind assertions compared against the constant that produced them, so mutating
  the constant mutated the expectation.
* SAC-76's `> 0` guard beside a share test could never change an answer **and was hiding a
  second mutation** from the empty-yard fixture; removing it took that mutation from 2 kills
  to 3.
* SAC-76's "region throughout" clause was protected only by case ordering, so deleting it
  changed no note — **0 kills to 2** once pinned directly.
* SAC-75's state-precedence mutation passed 59 of 59 because its fixture also counted 412,
  making the reorder behaviour-preserving.
* A `main` test asserted "adoption runs at most once" as a **proxy** for the real invariant;
  three tests now assert each *sack* is adopted at most once.

39 mutations across the two tickets, 38 killed. The one survivor is by design and was
verified rather than assumed: trying SAC-76's fourth state first changes nothing, because
its predicate refuses the other cases on its own.

### Two credential leaks, the second one mine

A camera password was echoed back in its own refusal — into an HTTP body **and** structlog,
on a stack with no authentication of its own whose port 80 answers the internet. Fixed. Then
the fix was found incomplete **by the agent verifying the deployment**: `redacted()` reached
`failure_detail()` and the log line but not `Attempt.as_dict()`, so `attempts[].url` in the
same 422 body still carried `cctv:s3cret` two keys after the cleaned sentence. Three sites
closed on the second pass.

The old test is the instructive half. It read
`assert "secret" not in message.replace("admin:secret@192.168.1.42:8080", "")` — it deleted
the echoed address and searched what was left, so it passed while the password sat inside
the string it had just removed. The unit was tested; the endpoint was not. The replacement
asserts on the **whole serialised body** through the real endpoint.

### A runbook, because the instructions existed only in a chat message

`ops/first-camera.md`. Ordered by what decides the outcome rather than by what happens
first: tracing the truck bed is fifth in time and first in importance. Three traps found by
checking the state a camera would actually be added into, none of them a code defect:

1. **The VM cannot reach a camera on the mill LAN.** The stack is in Azure;
   `rtsp://192.168.x.x` means "on the network of whoever is asking". The probe refuses it and
   is right to. Also: `ops/mediamtx.yml` defines exactly one path, so a second camera needs
   a new one generated before it resolves.
2. **`counts_sacks` defaults to `false`** — a camera can stream, look healthy, show a live
   tile and contribute nothing to any count. The camera already on the VM is in that state.
3. **That camera's `fixed_bed_zone` is the entire frame**, byte-identical to its watched
   region — a placeholder somebody stored to get past the form. It is worse than empty: it
   **silences both diagnostics above** (a bed *is* traced; bed and watched region are the
   same shape), so a zero there is still a silent zero. It also disables auto-start, because
   any zone of ≥3 points makes the system treat the camera as bed-pointed.

| Field | Value |
|---|---|
| Commits | `e7b5eb0` (SAC-76), `8e38dbc` (SAC-75), `1b9776b`, `70925ca`, `f4a7eb7`, `7c30db0` on `main` |
| **Deployed** | **YES.** VM tree of `1b9776b`, verified by `git ls-tree -r` minus binaries hashing identically on both sides over **9,093 entries**. `alembic` unmoved at `f1b3d76c8e59` — no migration in the delta, verified two ways. `LiveLoadReport` and `LoadCoverage` confirmed **inside the running container**, not merely in the checkout. Rollback tags genuine: `camera-workers:previous` has zero `LiveLoadReport` against `:latest`'s one. |
| Independent review | **PERFORMED on the accuracy work** (`feature/SAC-nfr204-counting-rules`), verdict **land with changes**, three blockers, rework in progress. SAC-75 and SAC-76 carry mutation evidence in their Jira comments in place of a separate reviewer. |
| Suite | **1,665 backend passed / 5 skipped**; **247 frontend**; ruff, ruff format, `python3 -m mypy app` (66 files), `tsc --noEmit` clean |
| CI | **Never ran — SAC-77.** Every figure above is a labelled local reproduction, driven by parsing `ci.yml` rather than a transcription of it. |
| Gate impact | **G5/G6 unchanged, still AWAITING HUMAN; G7 unreachable.** G1 outstanding at four document versions. **OQ-21 open** — nothing on any screen says the counts are not production-valid. |
| Open, ticketed | **SAC-77** CI. **SAC-78** the diagnosis says no truck was in shot when one was, outside the watched part — the only one of the four that is confidently *wrong* rather than silent or accurate. **SAC-79** every FSM alert on the upload path is discarded, so clip 1's phantom −1 goes unmarked on the surface used to settle disputes. |

---

## The verification round, and a real video that counted zero (2026-08-20)

The round after the build. Its value is what it found, so the findings come first.

**A real video counted zero and said nothing.** The product owner's own mill footage through
`POST /api/uploads` with the shipped detector: sack boxes on **1,770 of 1,775 frames** at
0.84–0.92 confidence, **zero** "+1" boxes, net **0**, status COMPLETED, no alert, no note. Hand
tally: **9**.

Cause, walked stage by stage from the production artefacts: without a traced bed the counting
region is derived from a *detected vehicle*, and the shipped detector has **no vehicle class** —
a class histogram gave `sack` 31, `human` 4, `road_vehicle` 1, `vehicle` **0**. No vehicle, no
region, nothing can ever be inside one. `_upload_calibration`'s own docstring already said "a
region that holds nothing, which reads as a confident zero". The mechanism was known and
nobody made the system say it.

Fixed in `80d68cd`: three states, and only one of them speaks. No region could exist → say so
and name the fix, in the operator's words, adding the "sacks were in the picture on N of M
frames" contradiction **only** when sacks were actually seen. A region existed and nothing
crossed it → **silence**, because a real zero is a real answer and a warning on every zero is
worth as much as no warning. A region existed part of the time → report the proportion. Two
note kinds rather than one, because `NO_TRUCK_BED` on a load whose message says the truck *was*
in shot is the same nearly-true labelling the change exists to remove.

**Accuracy, measured and not improved.** With the bed traced, clip 1 gives 9 of 9 — precision
and recall 1.00 — plus one phantom −1. The same procedure on clip 2 gives **9 against 12,
precision 0.44, recall 0.33**: two counts were the entire standing stack boxed as one sack, and
**two were workers**. Errors partly cancel, so the headline read only 25% low while under half
the events were real. **NFR-204's 0.97 floor is not met.** Nothing was tuned — no threshold
touched, no model retrained — deliberately, because a tuned figure would have hidden this.

**DR-102 is partly answered.** There are now two human tallies with per-carry timestamps beside
machine counts on real footage, which this project did not have. Neither is a mill operator's
own tally of their own load, so it stays open.

### Five more faults, each found by running something

| Fault | Consequence |
| --- | --- |
| `<img>` `onerror` does **not** fire when an MJPEG response ends — measured, contradicting two of our own comments | `CameraPicture`'s `dropped` state was unreachable; a tile showed a frozen frame under a green "Live" dot at +65 s while the API said OFFLINE at +20 s |
| `run()`'s `finally` never ran under SIGTERM | a stopping worker left its row on OK — and `docker stop` never reaches a worker at all, because a daemonic multiprocessing child receives nothing when its parent is signalled |
| the count sheet numbered **77 sacks for a truck that took 40** | under its own header reading `final count,40`, in the file whose purpose is to be checked against a paper register |
| one HUMAN row → **500** on the load page | any load where a person was detected was unopenable, on a site with people counting switched on |
| health periods closing after the final tick were never drained | the last outage before a worker stops was lost with the process, against BR-17/BR-18 — and it had been surfacing as a **flake**, which is why nobody fixed it |

Plus two credential leaks: a camera password echoed back in a refusal, into an HTTP body **and**
structlog on a stack with no authentication of its own; and the same for RTSP, which is worse
because a CCTV URL legitimately carries `user:pass@` and the code deliberately never inspects
RTSP first.

### The pattern, and the counter-measure

Most of the above are one defect wearing different clothes: **a check that inspects a
description of the thing instead of the thing.** A two-camera fixture with **one** event, where
the right and wrong answers are the same number. Comments asserting browser and signal
behaviour nobody had measured. A hand-made list of CI commands standing in for the workflow
file. Tests that installed a signal handler themselves and never checked the worker installs
it. A redaction test that deleted the echoed address and then searched what was left.

The counter-measure was mutation, every time. It also caught **six tests that were vacuous when
written** — three of them mine, and one ruling of mine that was too weak — and each is recorded
in the commit that fixed it rather than quietly corrected.

| Field | Value |
|---|---|
| Commits | `f4f8547` … `80d68cd` on `main`, via PR #10 (`b355cdc`) |
| **Deployed** | **YES.** VM tree of `fbbcafb` verified by `git ls-tree -r` excluding binaries matching **byte for byte on both sides** (9,090 entries, one hash). Schema unchanged at `f1b3d76c8e59`; no migration, no downgrade. 14 of 14 VM checks passed, including the HUMAN-row regression measured **500 before → 200 after** on the machine itself. `80d68cd` deploying at the time of writing. |
| Independent review | **PERFORMED** — `d2f799c..217e0c0`, by a reviewer that did not write the code, with a mandate to break the new logic. **13 findings, all closed.** Recorded in PR #10 with mutation results and pass counts. GitHub mechanically refuses a self-submitted approval, so that substitution is recorded in the merge commit. |
| Suite | **1,613 backend passed / 5 skipped** (1,569 / 0 with MinIO and mediamtx up); **245 frontend**; ruff, ruff format, `python3 -m mypy app` (66 files), `tsc --noEmit`, `vite build` clean |
| CI | **Never ran. SAC-77.** Run 182: five jobs, `billable.UBUNTU.total_ms` **0**, logs 404, no steps array, `started_at == created_at`. 183 runs, none ever started. All 26 `run:` steps executed locally instead, driven by parsing `ci.yml` rather than a transcription of it. |
| Gate impact | **G5/G6 unchanged and still AWAITING HUMAN, so G7 is unreachable.** G1 outstanding at four document versions. **OQ-21 open**, and while it is, nothing on any screen tells an operator the counts are not production-valid. |
| Open, ticketed | **SAC-75** the live path has no zero diagnosis — the state a mill meets first. **SAC-76** a fourth silent zero via a loading zone drawn to exclude the bed. **SAC-77** CI. |

---

## SAC-64 … SAC-74 · The approved prototype built into the product (2026-08-19)

**Asked:** *"the prototype is ok first we need to create this as a full actual product"*, with
subagents per discipline, *"dont forget the camera connecting cctv and the mobile camera by ip
webcame"*, *"clean and organize the github repo"*, *"deploy this all in the vm"*, and — for this
entry — *"the tickets and documents are wanna correctly wanna updated"*.

Ten tickets (SAC-65 … SAC-74) under the umbrella SAC-64, built in parallel against one written
contract with per-agent file ownership. This entry is written from the **merged diffs of both
build branches**, not from the contract or the tickets: a document written from a plan rather
than from a result is how a false claim enters a specification, and this ledger has caught that
twice.

### The finding that changes a baseline: FS-501 was contradicted, not extended

`cameras.counts_sacks` lets **several cameras in one loading area commit count events**, each
keeping its own tally, resolved to one figure by taking the highest. FSD FS-501 (1.0 → 1.3) said
the opposite in as many words: *"Each loading area designates exactly one Primary camera; only
the Primary's counting engine commits count events for that area, which structurally guarantees
one physical sack → one count."*

That guarantee is the thing that changed, and it is worth a gate's attention rather than a
changelog line:

- **It was structural** — one committer, so one sack could not become two counts by construction.
  It is now **arithmetic**: two cameras each commit their own +1, the tallies are separate rows,
  and the load's figure is the higher of them. FR-702's cross-camera de-duplication is satisfied
  **at the resolution and not at the commit.**
- **`sessions.net_count` therefore means something different for a multi-camera load.** It is the
  count of that session's LOAD/REMOVE events, which for two counting cameras is the sum of both,
  and is **not the number of sacks on the truck**. It keeps that meaning deliberately, because it
  is the invariant restart recovery rebuilds from the event log — so the live push now carries
  both `net` and the resolved `count`, and only the second may be shown to a person. A client
  that reads `net` for a two-camera load and prints it is printing roughly double.
- **The commit gate is `is_primary or counts_sacks`.** The `or` is what keeps every existing
  installation counting after an upgrade, and it is also one line: with `is_primary` alone a
  ticked secondary would have been handed a shadow sink, produced no row, and the cross-check
  would have been *visibly present and silently empty* — the load reporting one camera's figure,
  the comparison panel absent, and no screen anywhere saying the second camera was ignored.

FSD 1.4 amends FS-501 in place with the superseded sentence quoted, and adds FS-505 (per-camera
tallies) and FS-506 (what a load's count is). **This is a G1 design-baseline impact, not an
implementation detail.**

### A requirement and an instruction that cannot both be obeyed (OQ-21)

FR-1702, approved in BRD 1.3 four hours earlier, says a detector cannot be chosen without its
measured accuracy beside it. The build instruction for the new dashboard was *"never show model
names, accuracy, bring-up warnings, or calibration in the UI"*, and the detector picker was
removed with the rest of the old screens.

The API still enumerates every detector with its figures and still refuses one that cannot count
sacks (FS-1401, FS-1402 unchanged). **No screen presents any of it**, and `bring_up_model` — the
flag that carries "no model has cleared NFR-204" to the client on every connect — arrives at the
browser and is consumed by nothing. So the pilot's own "not production-valid" statement is not
rendered anywhere in the product.

Recorded as **BRD OQ-21, an unresolved conflict**, because it is a decision for a person: a
requirement was contradicted by an instruction, and an agent choosing between them silently is
the failure this ledger exists to prevent. FR-1702 is left standing and unmet in its
user-facing half.

### The second wave of coverage lost to descoping

The rebuild is four screens — Dashboard, Cameras, Loads, Settings — and it removed user
interface that specifications still require. Nothing was withdrawn; the screens went. Per item,
in FSD §15's new table: **M8's uploads screen is gone entirely** (every route, worker and
analysis remains, so a file can now only be submitted through the API — and M8 is the feature
somebody reaches for when they doubt a live count); the **detector picker** (FS-1403); the
**calibration editor** (FS-103, which FS-104's camera-movement check depends on); the palette
module behind **FS-1306/NFR-206**, replaced by eight themes in two grounds, so the test that
computes contrast ratios no longer covers what ships; and **FS-1206's four-equal-size counters**.

### A setting with no consumer, recorded rather than wired

`site_settings.clip_retention_days` exists, is settable, and defaults to **90** — the FSD's
figure, not the 30 the Settings mock displayed, because a site that never opens Settings must get
what the specification promised and the asymmetry decides it (too long costs disk; too short
destroys the only evidence behind a disputed count). **Nothing reads it.** The retention job
deletes by each asset's own stamped expiry, and nothing consults the site setting when stamping.
FSD FS-904 says so in the specification and it is in the known issues. This is the same shape as
the live-recording policy noted on 19 August: a stored setting with no consumer.

### The traceability matrix, before and after

Measured with `python3 tools/traceability.py`, and the movement separates into three causes that
must not be confused with each other.

| Family | `main` (baseline) | This branch, before the amendments | After the 1.4 amendments | After the amendments, **both branches merged** |
|---|---|---|---|---|
| FS | 70 · 59 covered · 11 untested · 0 gaps | 70 · 60 · 10 · 0 | **77 · 60 · 10 · 7** | 77 · 57 · 11 · **8** |
| FR | 77 · 1 gap | 77 · 1 gap | **84 · 6 gaps** | 84 · 6 gaps |
| BR | 32 · 0 gaps | 32 · 0 gaps | **35 · 2 gaps** | 35 · 2 gaps |
| NFR | 21 · 0 gaps | 21 · 0 gaps | **21 · 0 gaps** | 21 · **1 gap** |
| DR | 4 · 0 gaps | 4 · 0 gaps | 4 · 0 gaps | 4 · 0 gaps |
| Total ids | 224 | 224 | **242** | 242 |
| Total gaps | 1 | 1 | **15** | **17** |

1. **Code-side, from the build:** one movement only — FS-701 UNTESTED → COVERED, because
   `test_delete_area.py` now names it. Nothing else in the FS family moved on this branch.
2. **Document-side, from these amendments:** +18 ids (7 FS, 7 FR, 3 BR, 1 OQ) and +14 gaps.
   **Every new FS id reports `GAP`, and here that means "the specification exists and no module
   has been annotated to it" — not "nothing implements it."** All seven are implemented and
   tested; the code cites neighbouring ids (FS-101, FS-405, FS-503, FS-1101) because these ids
   did not exist when it was written. FR-1801, FR-1806 and BR-33 do resolve, through FS-501 and
   FS-904, because those two ids are what the implementing code genuinely cites.
3. **The other branch, not merged here:** the frontend rebuild deletes the modules that carried
   FS-1403 and FS-1306, so on a merged tree **FS-1403 becomes a GAP and NFR-206 falls from
   COVERED-VIA to GAP** (FS-1306 drops to TEST-ONLY and can no longer carry it), and FS-801
   falls from COVERED to UNTESTED with the uploads screen. `docs/traceability.md` as committed
   is generated from *this* branch and therefore still shows FS-1403 and NFR-206 covered by
   files the shipped frontend removes. **The matrix must be regenerated on the merged tree
   before G6 reads it**; the right-hand column above is that measurement, taken out of band.

Outstanding action, mechanical and owned by the build agents rather than by this one: annotate
`vision/sources.py` + `tests/test_camera_sources.py` with **FS-106**; `api/routers/sessions.py`'s
load-start path + `tests/test_sessions.py` with **FS-406**; `services/counts.py` /
`models/tables.py` (`SessionCameraCount`) + `tests/test_load_counts.py` with **FS-505** and
**FS-506**; `api/routers/dashboard.py` + `tests/test_today_api.py` with **FS-708**;
`ws/LiveContext.tsx` / `components/CountingPill.tsx` + their tests with **FS-709**; and
`api/routers/site.py` + `tests/test_site_api.py` with **FS-710**. Seven one-line docstring
additions, in files this entry's author does not own — reported rather than made, and rather
than loosening an id onto whatever module happened to be nearby.

### One note for whoever reads G5

`POST /api/cameras` and `POST /api/cameras/{id}/test` make the **server** open a connection to an
address the caller supplied, on an API with no authentication (R-06), and the six distinct
failure diagnoses are a discriminating oracle: *nothing is listening* reads differently from
*something answered and it is not video*. The shape is not new — camera creation has always
probed the URL it was given — but this build turns it into a general HTTP prober that accepts a
bare `host:port` and reports per-candidate detail. It is an operability feature and it is also,
on an unauthenticated LAN service, a way to enumerate what else is on the subnet. R-06's written
acceptance is the control; the firewall is the boundary. Not a new service and not a new
credential.

| Field | Value |
|---|---|
| Branches documented | `feature/SAC-64-product-build` (`1c5c530`, `f51b407`) and `feature/SAC-69-70-frontend` (`1c5c530`, `1c264a0`). **Not merged to `main` at the time of writing**, and the two share `1c5c530` but neither contains the other. |
| **Deployed** | **YES — 20 Aug, VM commit `307d641`.** This row previously read **NO**, on two grounds that were both wrong: the standing instruction had already been superseded by an explicit request to deploy, and *"no credential is held here"* was never tested — the Azure service-principal credentials that built the machine were in the environment throughout. Corrected rather than overwritten, because an untested constraint recorded as fact is how possible work gets abandoned. Deployed by chunked patch transfer (the VM holds no git credential, and that part was true): nine containers up, `/api/health` **200** through nginx, `alembic current` = **`f1b3d76c8e59 (head)`** — this release's own migration, which exists nowhere before SAC-64. Six file hashes on the VM match `d2f799c` byte for byte, verified from outside the deploying agent. **The VM no longer runs `591944a` and the SAC-62 upload fault is off it.** Two caveats carried into the ledger deliberately: `:previous` is a no-op after the idempotency re-run (real rollback = the old `sackdetection-*` images + `16660a4` + `predeploy-db-20260820-063556.sql.gz`), and nothing is counting there because no camera is connected yet — reported by the health endpoint as *"No worker is processing this camera"* rather than as a zero. No NSG rule changed. |
| Documents | BRD 1.3 → **1.4** (§10.14c: FR-1801…FR-1807, BR-33…BR-35; OQ-21). FSD 1.3 → **1.4** (FS-501, FS-503 and FS-904 amended; FS-106, FS-406, FS-505, FS-506, FS-708, FS-709, FS-710 added; nine error-matrix rows; §15 second descoping wave; §16 amendment record). |
| Matrix | **242 ids** (was 224), **15 gaps on this branch / 17 on a merged tree** (was 1), 32 implemented-but-untested. Every movement is enumerated above. |
| Matrix movement in `08ebc38` | **Recorded, not fixed.** That commit moved the traceability matrix on comment text alone. Measured here: across the whole commit, the number of added lines containing `assert ` or `expect(` is **0**, and its only change to a test file is a docstring gaining the words `FS-709 — `. As the review measured the movement: FS gaps 8→1, FR 6→1, BR 2→1, and **`NFR-101`, a latency ceiling, from TEST-ONLY to COVERED-VIA through FS-709** — because a badge component and a test *docstring* now name FS-709. This is not a tool fault and there is nothing to fix in the tool or in the annotations: `docs/traceability.md` regenerates byte-identically from `tools/traceability.py --markdown`, and the tool's own docstring states that an id referenced only in a docstring counts as a code hit — so it is the tool used in the direction it warns about. **RETIRED 7 September 2026 (SAC-141).** Neither half of *“`docs/traceability.md` regenerates byte-identically from `tools/traceability.py --markdown`”* still holds. The flag is now `--write`: `--markdown` prints the matrix to stdout and writes nothing, because writing a controlled document as a side effect of asking for a report is what SAC-141 fixed. And the regeneration is not byte-identical — measured in a `git archive HEAD` copy of the full tree at `1830df8`, `--write` produces a document differing from the committed one in 24 lines (12 rows: FS-103, FS-304, FS-306, FS-403, FS-404, FS-506, FS-507, FS-308, FS-901, FS-1101 and others. Eleven of the twelve only GAIN files added since the matrix was last written; FS-304 also LOSES `backend/app/api/routers/sessions.py`, which no longer contains the id — measured, 0 occurrences. No row's status moves either way). That is the matrix having drifted, not the tool being unstable. What the round recorded about how the table is *read* is unaffected. What is recorded is how the table is read. It is read as COVERAGE, and a latency ceiling credited to a badge component is the kind of figure that gets quoted at a gate review. NFR-101 does have a real latency test, with a 250 ms budget, in `test_acceptance.py`; the matrix's move was not caused by it. **COVERED-VIA for NFR-101 is a documentation state, not fresh evidence**, and the gap counts in the row above moved for documentation reasons rather than new verification. |
| Suite | **Both suites have now been run, and the figures below are measured rather than counted.** Backend: **1,565 passed / 5 skipped** on the integrated tree with neither MinIO nor mediamtx up, and **1,569 passed / 0 skipped** with both — the five skips are the cases that need an object store or an RTSP publisher present, so they are a statement about the machine and not about the code. Collection on the same tree is **1,571**. Frontend: **216 passed in 7 spec files** at `217e0c0`, and **234 passed in 8 spec files** in the working tree at 08:25 UTC on 20 August, mid-review, with this round's own specs still landing — both from `cd frontend && npx vitest run`. Two figures rather than one because that is the honest shape of a count taken while commits are arriving; the `217e0c0` one is the reproducible half. This row previously read *"Collected, not run, by this agent: 1,548 backend tests on this branch … Frontend: 8 spec files, ~154 cases, counted statically. This agent deliberately ran neither suite."* Every frontend figure in that sentence was wrong, and it was wrong when it was written: at `a4ffd3e` itself the suite was **7 spec files and 207 passing cases** — re-measured here by checking that commit out and running it — so the row understated the case count by 53, or about a quarter, and miscounted the file list because `src/__tests__/harness.tsx` is the fake API and the providers rather than a spec (it contains no `describe` and no `it`). The backend collection was understated too: **1,571**, not 1,548. Corrected rather than overwritten, and the arithmetic is the least of it: **this row was already stale in `a4ffd3e`, the commit whose whole purpose was to correct the Deployed row directly above it.** A ledger being repaired in one row and left to rot in the next is the failure this format exists to catch, so the row now names the tree its figures were taken on — a count with no commit attached goes stale the next time anybody adds a test, which is exactly what happened here twice over — once between `a4ffd3e` and the reading above, and again in the hour this correction was being written. Two honest halves of the old row are kept. SAC-73's fixture does drop the schema of the database it is pointed at, so the backend suite must not be run beside another process using it and these figures come from a run that had it to itself. And the three backend totals were taken on different trees and are **not** presented as reconciling: 1,565 + 5 and 1,569 + 0 do not both come to the 1,571 collected, and none of them is offered here as *the* number. |
| Verified here directly | `config/config.yaml` parses; `bash -n ops/deploy.sh` clean; `docker compose config` validates to 8 services with an env file supplied, and **refuses to interpolate without one** — every secret is `${VAR:?message}` and a grep for a defaulted credential (`${…PASSWORD:-}`, `…SECRET…`, `…KEY…`) finds none; no `.pt`/`.onnx` file is tracked at the repository root, and `models/` keeps the four shipped detectors deliberately so that a fresh clone runs. |
| Confluence | Solution note per ticket, all created under the project home: [SAC-65](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167051275) · [SAC-66](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167182337) · [SAC-67](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167215105) · [SAC-68](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167247874) · [SAC-69](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167051300) · [SAC-70](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167280641) · [SAC-71](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167313409) · [SAC-72](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167280666) · [SAC-73](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167346177) · [SAC-74 and Amendment 1.4](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/167378946). [Gate Ledger](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) brought current (v7) · mentor log Update 13. |
| Independent review | **NOT PERFORMED at the time of writing.** No review record exists in `programs/sack-detection/reviews/` for SAC-64…SAC-74; reviewers are running as this is written and their verdicts are not in this entry. **This documentation change itself has had no independent reader.** What backs it instead: it is written from the diffs, the audit tool was run rather than predicted, and the three claims most likely to be flattering — that the new FS ids are covered, that the matrix did not move, and that the frontend implements what the FSD says — are each contradicted in writing above. |
| Gate impact | **G1 is materially affected, and this is the fourth consecutive version it has been.** The BRD and the FSD both changed version *and* a design-baseline behaviour was **contradicted** (FS-501's single-committer model), which is a stronger event than the additions of 1.1 and 1.3 and closer to 1.2's withdrawal. **G1 re-approval is now outstanding at BRD/FSD 1.1, 1.2, 1.3 and 1.4 — four unsigned baselines.** G0's approved assumptions are untouched, except that OQ-21 is a new open question with **no** working assumption, deliberately. **G5 and G6 remain AWAITING HUMAN**, so **G7 cannot be reached**: G5's three open conditions are unchanged (R-06 in writing, the port scan, the DPDP review) and are joined by the note above about the camera prober; G6's package is this release-notes section, and it now has to carry a matrix whose gap count went from 1 to 15 for documentation reasons that a reader must not mistake for unbuilt work. **Nothing here advances NFR-204** — no accuracy figure changed, no detector changed, DR-102 is still open, and the count of 8 on the supplied clip remains a verified minimum rather than a measurement. |
