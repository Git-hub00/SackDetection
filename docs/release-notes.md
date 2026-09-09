# Release notes — v1.10-pilot

| Field | Value |
|---|---|
| Version | `1.10-pilot` (supersedes `1.9-pilot`) |
| Date | 26 August 2026 |
| Branch | `main`. Everything in this document is merged; the default-branch click that this row used to be waiting on was made on 20 August (SAC-27). **This row and the two above it were stale for three releases** — the header said `1.5-pilot` while the sections below it had reached `1.7-pilot`, and the branch row described a merge that had already happened. Corrected here rather than quietly, because the version number at the top of a change record is the first thing a G6 reviewer reads. |
| Running at | `http://20.219.133.103/cameras` — Azure VM `sackcount` in resource group `SACKCOUNT-RG`, `Standard_D16as_v5`. **The VM name here said `SackDetection` for three weeks**, which is the repository's name and not the VM's; `az vm show -n SackDetection` answers `ResourceNotFound`, and `ops/deploy-to-vm.sh` inherited the mistake from this row and from `ops/DEPLOY.md`, which recorded the group and not the name. |
| Intended use | **Pilot installation in bring-up mode.** Not a replacement for manual tally counting. |
| Gates | G0 and G3 approved. **G1 approved at 1.0 only — re-approval outstanding at 1.1, 1.2, 1.3, 1.4 and now 1.10, which changes FS-506's ranking (see the G1 impact record in `GATES.md`).** G5 conditional pass (`docs/security-verdict.md`) and still AWAITING HUMAN. G6 is this document and is also AWAITING HUMAN, so **G7 cannot be reached**. |

**Version history.** `1.0-pilot` was the first build; `1.0.1-pilot` (15–16 August) was the
first contact with real mill footage; `1.1-pilot` (17–18 August) adds the four object
categories and is the first build to run on a deployed VM rather than a laptop;
`1.2-pilot` (19 August) adds object storage, a session archive and the light palette,
and records the project's first **withdrawn** requirement; `1.3-pilot` (19 August) makes
the detector a per-camera choice, after establishing that the detector running had never
been measured and the one that had was not running; `1.4-pilot` (19 August) fixes a Blocker
that had every uploaded video counting zero, and carries **the first measured count error
against a hand tally on real mill footage**; `1.5-pilot` (19 August) builds the approved
prototype into the product — cross-checked counting from more than one camera, a phone as a
camera source, loads started by hand, the day's figures, and a rebuilt dashboard — and
**changes a counting-model rule the design baseline had guaranteed structurally**;
`1.6-pilot` (20 August) is the round that went and checked, and found five faults by running
the product rather than reading it; `1.7-pilot` (20 August) gives a count of zero four
explanations instead of silence, and ships the first camera runbook; `1.8-pilot` (21 August)
ships the counting rules — one of them **deleted rather than tuned** — and **lowers the
accuracy figure it reports**, because the higher one was produced by the deleted rule;
`1.10-pilot` (26 August) stops taking the higher of two cameras' totals and counts each
physical sack once instead, matching the crossings camera to camera — **which supersedes a
figure-choice the product owner made himself on 19 August**, at his own later instruction.
Every section below is cumulative — the earlier findings are kept, not overwritten, because a
release note that deletes last week's fault list reads as a product that never had one.

---

## 9 September 2026 — the ninth thing a finished analysis can be, and three sentences that named the wrong shape (SAC-160, SAC-158)

**A line camera whose watched part throws the sacks away now says so.** Marking the watched
part so that it cuts the sacks out is a real and fixable mistake, and until now a camera
counting on a line reported nothing when it happened: the two states that name that fault
both need a traced bed, and saving a counting line clears the bed. The note names the
watched part, names no bed, and reports a **loss rather than a zero** — it fires when a
fifth of the analysed frames held a sack outside the watched part, so a load that counted
five is not a load that counted nothing (SAC-160).

It reports what was measured and nothing more. A run where the watched part shut the
*truck* out but no sack was ever seen outside it stays silent, because nothing measured a
sack being lost; a note there would be asserting a loss from a truck count. Both halves —
where it speaks and where it does not — are pinned by tests over real reports.

**Three printed sentences named a truck bed as the thing the count was taken against, on
cameras that count by line crossing.** The fault each described was real and the remedy
each gave was right; only the mechanism was wrong. Two now use wording true on both
engines — "none of them could ever reach the truck bed" rather than "be counted onto" it —
and two helpers say "the counting line drawn for this camera" where the camera counts on a
line (SAC-158).

**No state changed which loads it claims.** The three predicates that decline on a line
camera are the same three, for the same reasons. A wording fix that quietly declined a
fourth state would be the regression the previous change exists to prevent, and the count
of declining predicates is asserted against the code by a sweep.

## 8 September 2026 — the printed messages stopped naming a deleted screen, and the first fix for them broke the count (SAC-157, SAC-159, SAC-161)

**What changed for an operator.** Four messages the server prints under a load's count told
the operator to mark out the truck bed on this camera's picture — two of them said "that
camera's", which is why the phrase is not quoted here as one string — a control deleted on
31 August. Six fix sentences changed in all, counting the two that named other deleted
wording, and every one now points at the screen that exists: **Draw the counting line.** Two
of them add the fact the runbook had recorded and the message had not: **saving a line clears
this camera's marked-out bed.**

**On a camera that counts by line crossing, FOUR of the nine states a finished analysis can
be in are declined**, and the notes for them do not appear. Those four describe a region
deciding the count, and on a line camera no region is consulted —
`LineCrossingCounter.step` never reads the vehicle boxes. THREE predicates carry the
exclusion, not four, because one of them serves two states. Of the five states a line
camera keeps, one is silence by design (a genuine zero has no fault to report), so
**four of the eight notes survive on a line camera and four do not.** Every figure in this
paragraph is derived from the code by a field-space sweep and asserted against this
paragraph by `test_the_note_says_how_many_states_are_declined_and_the_sweep_agrees` and
`test_the_note_says_how_many_notes_survive_and_the_sweep_agrees`. **Every one**, not only
the phrases easiest to pin: an earlier version of this sentence made the same promise over
figures nothing checked, and review falsified them with the whole suite green.

**Two faults are now silent, both tracked and both pinned.** A watched part drawn so that it
shuts the truck out is real on a line camera and no remaining note says so — and so is a
traced bed that covers no area at this video's frame size, whose cause and remedy are both
still true there. Both belong to **SAC-160**; the second also loses the adoption that keeps a
part-loaded truck from scoring a negative. Two tests pin the current silence and are written
to fail when SAC-160 ends it.

**Also corrected.** §3.3 of the troubleshooting guide told an operator to tick a `Sacks`
checkbox and read a `Counts: …` label; both went with the four object categories on
31 August and neither exists on any screen. Retired in place, with the still-live cause kept:
`counts_sacks` is a real per-camera flag, its control reads **Count sacks on this camera**,
and the Cameras page creates every camera after the first with it off — so a second camera
counting nothing is the commonest version of that complaint (SAC-159).

**And one gate stopped rotting.** `test_packaging.py` cited four positions in this file by
line number, and every dated section added at the top shifted the three below it. (Not
all four: one sat in the header above the first dated section, which nothing shifts.) It now cites a token and
how many times it must appear, which survives every insertion above it (SAC-161).

### What this change cost, and the four rules that came out of it

This took many review rounds. What they found was almost entirely in this document's own
account of the work rather than in the behaviour, which is mutation-tested — see the matrix
in the test file named below. **No count of the rounds and no tally of their findings:**
successive versions of this sentence carried such counts, each stale within a round,
and the paragraph below says why that was predictable. The account has been moved to the
[8 September solution note](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/176422913),
on a reviewer's recommendation and for the reason it gave: **prose about one's own
review history cannot be gated, because no gate can assert a defect count.** What belongs
here is what a reader can act on, and what is durable. (The method that replaces the
tally: a count of a module's own enumerations is falsifiable by `grep -c` on that module —
`grep -c "^NOTE_"` for the note kinds, `grep -cE "^[0-9]+\\. "` for the numbered states. Where
another file merely restates the count, as `uploads.py` and `line_placement.py` do, the grep
is run against `counting_region.py` and the restatement compared to it.)

> **Before excluding a case in a shared predicate, ask *every* reader of that predicate
> whether it wants the same answer — and exclude only where all of them do.** The first fix
> gated line cameras at `CameraPipeline.uses_provisional_region`. Three things read it, and
> one of them is the region-selection switch, so every line camera lost its counting region:
> zero frames with a region where there had been all of them, a note that got *louder*
> instead of quieter, and a sack carried off a part-loaded truck scoring **−1**. A wrong sign
> is worse than a zero — a zero makes somebody investigate.

> **Both directions of a deliberate choice need a test, or the choice is only a comment.**
> Some of the nine states are declined on a line camera and some are deliberately kept;
> the split is in the paragraph a sweep asserts, above. The three that are kept
> were defended by nothing: adding the withheld clause to all of them left the suite
> byte-identically green, because no test had ever built a camera with a traced bed *and* a
> counting line. Both directions are pinned now, with a negative control.

> **A test that re-implements the production call it advertises as proving cannot fail when
> production stops making it.** The first probes hand-built the report while their docstring
> claimed the call was "identical" to production's. Identical by transcription, not by
> invocation: deleting both production wiring lines left everything green.

> **Quote a rotting figure only where a gate asserts it.** A figure that is a function of the
> tree — a test count, a file count, a bundle size, a line distance — is wrong by the time it
> is read unless something fails when it drifts. This document quoted a backend pass count in
> version after version and every one was wrong. The bundle sizes and their clearances are
> quoted in `docs/PACKAGING.md` and gated there, the clearances generated by
> `tools/measure-packaging.py` (the bundle row is measured by building a bundle, not by that
> script) and asserted
> against the tree by `test_the_doc_names_the_real_sizes_and_they_are_still_true`. `ops/package.sh` and its
> PowerShell twin quoted bundle figures too, and stale ones, in the file this rule's exemplar
> points at. Both usage lines have lost the stale one. `ops/package.sh`'s header keeps a shape
> instead — "over half a gigabyte", "about 62%" — which is what a reader of a packaging
> script needs and does not rot. Exact pairs survive in the per-exclusion comments of both
> scripts, correct today and gated by nothing — said plainly rather than claimed away with
> "and nowhere else".

**Proved by:** tests on both paths — driving a real MP4 through the engine
`counting_engine_for` really hands a line camera and reading the durable count rows back out
of the database, driving `StubLiveSource` through `FrameHandler` and `LoadCoverage`, and
pinning the silence SAC-160 will end. Most of them build their note through the call the
worker actually makes rather than a copy of it. **No account of the rest here** — successive
versions of that clause were false about the same test in different ways, each written
to correct the one before. Each test's own docstring says what it drives and why.

**No breakdown of them here, and that is the fourth rule applied to this sentence.**
Successive versions gave one — how many tests, how many went through production, which ones
did not — and each was false in a different way, some of them in the commits written to
correct the version before. None of it is a fact a reader acts on, and no gate can hold it.
**The mutation matrix that proves each production edit is covered lives beside
the tests it kills**, in
`TestTheThreeStatesALineCameraKeeps`'s docstring in `backend/tests/test_unexplained_zero.py`,
with the harness command — a table in a release note has no defined scope, and went stale
every time it was corrected.

**Gates:** the whole backend suite passes; the whole frontend suite passes; `ruff check` and
`ruff format --check` are clean **from the repository root** (a run from `backend/` misses
lines the root gate catches); `mypy` reports no issues; `tsc --noEmit` exits 0. No absolute
count appears in that sentence, for the reason in the fourth rule above.

**GitHub Actions `ci.yml` is red and it is not this work.** Every run for the last ten fails
in 3–5 seconds with no logs, including on `main` at the commit already deployed to the pilot;
jobs die before executing a step. `deploy.yml` is healthy. An org admin needs to check the
Actions billing limit. Every gate above was therefore run locally, which on this project is
the real gate.

## 7 September 2026 — `main` deploys itself, and three runbooks stopped naming a screen that does not exist

**Four changes, one deployment mechanism, and one verdict the owner asked for.**

### `main` now deploys to the VM on every push (SAC-150 … SAC-155)

Nothing in this repository had ever deployed on a push. `.github/workflows/ci.yml` was the
only workflow; every occurrence of "deploy" in it was a comment or a *test of*
`ops/deploy.sh`. **Every deploy in this project's history — 18 August, 20 August,
7 September — was a person pasting into the Azure Portal's Run command box**, because the VM
held no git credential and answered `fatal: could not read Username for 'https://github.com'`.
That one absence is the root cause of every hand-chunked patch deploy in this document,
including the six-chunk 1,779,517-byte transfer over 151 files recorded on 20 August.

`.github/workflows/deploy.yml` fires on push to `main` and on `workflow_dispatch`, running on
a self-hosted runner installed on the VM. **Live and proven:** run 4 (push, `3f1b282`) and
run 5 (dispatch) both succeeded, corroborated by the runner's own journal on the VM.

**Why the runner dials out rather than CI reaching in.** A hosted runner touching production
needs an Azure service principal or an SSH key in repository secrets, readable by every
workflow run. A self-hosted runner needs no inbound credential at all. `actions/checkout`
runs *on the VM* with the automatic per-run `GITHUB_TOKEN`, and the commit then moves into
`/opt/sackcount/SackDetection` by a **local** fetch from the runner's workspace — no network,
no credential — which keeps the checkout's history so `ops/deploy.sh --ref <sha>` rollback
still works.

**Runs 2 and 3 were cancelled, and that is the configured behaviour rather than a fault.**
`concurrency: deploy-vm` with `cancel-in-progress: false` supersedes *queued* runs, so the tip
lands and intermediate commits may be skipped. "Every push deploys" is imprecise; **"the
latest push always lands"** is correct. Recorded because a cancelled run otherwise reads as a
broken pipeline.

**The health gate now reads the payload.** `serves_dashboard()` was a status-code check, and
**nginx answers 200 with its own placeholder when the frontend image contains no bundle** — so
it passed the exact failure it existed to catch. It asserts `<title>Sack Count</title>`, pinned
by two tests plus a third that fails if any test name cited in shipped prose does not exist.

**A root escalation shipped to `main` and was fixed before any host ran it (SAC-155).** The
first sudoers fragment was `NOPASSWD: /usr/bin/git -C <app> *`, described in the runbook as
"exactly two NOPASSWD rights". It is one right, and it is root: sudo matches arguments with
`fnmatch` against them joined by single spaces, so a trailing `*` spans spaces, and
`sudo -n git -C <app> -c 'alias.pwn=!id' pwn` returns `uid=0(root)`. `visudo -cf` parses it
clean. Fixed by removing `git` from the sudo surface entirely — a root-owned
`ops/ci-checkout.sh` does the fetch and detach, and the surface is two fully-named scripts
with no wildcard reaching an option parser, with ownership asserted by the installer.
`usermod -aG docker` was also removed as root-equivalent. **No host was exposed:** the
installer had not been run when the rule was found.

### The add-camera form stopped offering a choice nobody asked for

The form carried a field headed **"How the video gets here"** with two options, built during a
close-every-ticket sprint. The product owner asked why it was there and said they had not
asked for it. **They had not.** Removed: the selector, the `RELAY` branch, `TRANSPORT_WORDS`,
`PublishTargetDialog`, the relay create path and its dead state — **227 lines out, 31 in**.
The `transport` type and API field **stay, deliberately**: the pilot VM's own camera row *is*
`RELAY` and the backend must keep serving it. Confirmed on the live bundle after deploy: 0
occurrences of the removed heading.

**The test that replaced four broke the frontend build, and the VM's own gate caught it.** The
replacement test called `renderCameras()`, a helper that has never existed in that file, and
orphaned a fixture. Neither was catchable in an agent worktree, where the `node_modules` tree
is absent so `tsc` and `vitest` cannot run. **The deploy failed at step 6/9 and rolled back
cleanly before migrations**, leaving the stack healthy on the running version — which is what
a working rollback looks like, recorded here as the first time the pipeline caught a real
defect.

### Three shipped documents stopped naming a screen that does not exist (SAC-149, SAC-147, SAC-141)

`docs/TROUBLESHOOTING.md` §5 and `ops/first-camera.md` §5 told the operator to open a card
called **"What this camera watches"** and press **"Save this tracing"**. SAC-125 replaced that
screen on **31 August**. Neither string had been rendered since; the card is headed **The
counting line** and its buttons are *Draw / Redraw the counting line*, *Flip the in/out
direction*, *Undo the last point*, *Save the counting line*.

**Both files already contained their own refutation.** `docs/TROUBLESHOOTING.md` §7 recorded
the replacement on 6 September while §5 went on giving the instruction, **1,384 lines apart**;
`ops/first-camera.md` §5 opened with a note saying the rewrite was "a separate change". This
is that change. `docs/PACKAGING.md`'s first-camera step 4 said **"Trace the truck bed."** with
no screen behind it, and is corrected in the same pass.

This is the *first-camera* runbook, at the step its own heading calls "the step that decides
everything". An operator who cannot complete it gets zero counts — explained zeros, since
SAC-80 and SAC-143, but zeros — with no way to discover what the control is really called.

**Three further false claims surfaced while rewriting**, none of them known when the ticket was
filed:

- the card was said **twice** to list every camera at the loading point with whether each has
  a bed. **No screen renders that list at all.** `countingCams` is still called, but only to
  guard the *counts sacks* toggle.
- the **six-state pill** it described belongs to `tracingState`, which SAC-125 left behind and
  which nothing outside its own tests calls. The rendered pill has **two** states.
- the shape refusals are still enforced, **but by the API on the `PUT` and no longer by a
  screen before it**. The card sends `fixed_bed_zone: null` on every save, so a bed is
  API-only now, and "it tells you what is wrong before you save" is false when there is
  nothing to press.

**Pinned, which is what makes this the last pass over this surface.**
`TestNoRunbookNamesAControlTheScreenDoesNotRender` asserts that every control a runbook names
**appears in production `.tsx` source**, that every control the list names is still named by a
runbook so the list cannot rot, that a retired control is never rendered again, and that no
runbook names a retired control outside a strikethrough.

**"Appears in source" is a proxy for "a screen renders it", not a proof.** Review broke the
first version by adding a dead constant nothing references: every assertion passed while no
screen rendered the control. Closing that needs the string's position in the JSX, which needs
to parse TSX — and this guard lives in the Python suite precisely because
the `node_modules` tree is absent in CI's backend job and in every agent worktree. What it
catches reliably is the failure that produced SAC-149: prose left behind by a renamed or
deleted control. SAC-125, SAC-142, SAC-145 and SAC-147 each read this surface
and each left it standing; four readings is the argument for an assertion rather than a fifth.

**The guard's first version did not work, and only trying to break it showed that.** Renaming
the button in `BedTracer.tsx` did **not** fail the test: it globbed every `.tsx` under
`frontend/src`, and two test files name **Save the counting line** in their own assertions — so
**eleven test files were being counted as screens**. It measured "some `.tsx` mentions this
string" rather than "a screen renders it", meaning a control could be deleted from the
component and the guard stay green on the strength of the test that used to exercise it. That
is the exact substitution the guard was written to catch, built into the guard. `__tests__` is
now excluded, and the reason lives in the docstring rather than only in a ticket.

SAC-141 is pinned separately: `test_traceability_audit.py` drives the real tool and asserts
that `--markdown` leaves `docs/traceability.md` byte-identical, that stdout is the document and
nothing else, and that a checkout missing a scanned tree is **refused with exit 2** naming what
is absent — for `--write` as well as `--markdown`.

All **nine** new assertions were proved load-bearing by perturbation and restored
byte-identical, md5 verified.

### A counting-line save silently reset a custom band (SAC-156)

**Found by the independent review of the change above, while checking whether a *sentence* was
true.** `ops/first-camera.md` said the calibration card "sends the band it is **showing**: the
stored one". It never did: `BedTracer.tsx` built the payload with `band: DEFAULT_BAND`
hard-coded, `saveTracing` sends it, and `set_calibration` writes `bed_band` as a **full
replacement**.

So on any camera whose band had been set to something other than 0.35–0.95 through
`PUT /api/cameras/<id>/calibration`, **pressing "Save the counting line" silently reset it**.
The screen has no band control, so nothing showed it happening; the save succeeded and the
toast told the truth about the line; and the only way back was to repeat a `PUT` the operator
had no reason to know about. The band is the vertical slice of the bed a sack must be inside,
so this quietly changed what counts, on a camera somebody had just finished calibrating.

**Fixed:** `band: stored?.band ?? DEFAULT_BAND`. Pinned by *"saves the STORED band, not the
default"* in `bed-tracer.test.tsx`, whose fixture band is `{y1: 0.4, y2: 0.9}` precisely
because it is not the default. Proved load-bearing — reverting the line gives
`expected { y1: 0.35, y2: 0.95 } to deeply equal { y1: 0.4, y2: 0.9 }`.

**No pilot impact:** the pilot camera holds the whole-frame placeholder with the default band,
so there was nothing custom to lose. This would have bitten the first site that set one.

**The watched part is replaced the same way, and that one is deliberate.** The card always
sends the whole frame — a line camera has to watch the whole picture, or a sack crossing near
the edge is discarded before the line sees it — but it is equally silent, and `contains()`
tests every detection against that polygon, so §5 of the runbook now warns about it where it
said nothing.

**The process point outlives the fix.** This was a one-line change found by asking whether a
sentence was true, and that sentence had been read past by SAC-125, SAC-142, SAC-145 and
SAC-147. My first attempt wrote the loss into the runbook as permanent — *"this note is the
workaround, not the fix"* — which is documenting a bug instead of fixing it.

### The detector measured on four real videos, and the verdict is *not production ready*

The product owner asked for the four site videos to be processed the way the application
processes them, and for a production-readiness answer.

| video | length | frames | net count | doubt events |
|---|---|---|---|---|
| 1 | 2:28 | 3,699 | 7 | 6 |
| 2 | 4:56 | 8,876 | 39 | 82 |
| 3 | 5:12 | 9,350 | 40 | 90 |
| 4 | 13:17 | 23,925 | 130 | 210 |
| **total** | **25:53** | **45,850** | **216** | **388** |

**Not production ready**, for six reasons, each with what would move it:

1. **No ground truth for this footage.** The only measured figures the project has are
   **precision 0.83, recall 0.63** against a hand tally of 8.
   `models/sack-detector-cuval-v1.eval.json` records `"verdict": "BRING_UP"`,
   `"label_provenance": "none"`, and **NFR-204 NOT MET**. Every number in the table above is
   unfalsifiable until a labelled set exists. *This is the single blocker.*
2. **Recall 0.63** — roughly one sack in three is missed. A data problem, not a threshold.
3. **A carried sack and a static pile are not distinguished.**
4. **More doubt than counts**, and the reporting disagrees with itself: the summary says "82
   counts flagged" for video 2 where `events.csv` holds exactly **39** `LOAD` rows.
5. **All four ran with `TRUCK_BED_GUESSED`** — counted against the whole picture, because an
   uploaded file is attributed to no camera.
6. **Throughput 1.08–1.25× real time** on this VM. A 13-minute video takes about 13 minutes.

`eta_seconds` is always `null` in the upload status payload.

**What did work, and is worth separating from the verdict.** The zero-count case is
*explained* rather than silent. The refusal guards hold — plain bytes named `.mp4` give
`422 File is corrupt or unreadable` with the probe attached. SAC-143's placeholder-bed guard
refuses a no-op `PUT` with the coverage percentage in the message. Overlays render onto every
frame. **The plumbing is sound; the detector is not.**

### Corrections to this document's own neighbours

- **An invented GitHub Actions spending limit.** It was asserted four times as the
  load-bearing reason to skip a CI gate, and appeared in SAC-152, in `ops/vm-autodeploy.sh`'s
  header and three times on the 7 September Confluence page. Measured afterwards: **148 runs
  have completed on `main`, and run 454 succeeded in 680 seconds on 6 September** — the day
  before. `d11802c`'s own commit message records "an identical run that took eleven minutes
  and passed the day before". Corrected everywhere to what is true: **CI is red since
  7 September, the cause was never established, and a gate on a down CI means nothing
  deploys.**
- **`GATES.md:1450` still carries this deployment's public IP.** The packaging gate passes,
  and correctly: `GATES.md` is not in the shipped bundle and the gate scans what ships. It is
  the same category as this document's own "Running at" row — a dated record of where
  something ran. Noted so the next person to grep does not read it as an escape.

## Two cameras on one truck now count each sack once, not the higher of two totals (SAC-117)

**What was wrong.** With two cameras over one bed each camera keeps its own tally, and the
load's figure was **the higher of them**. That rule is only safe if a camera can miss a sack
but never invent one. The pilot detector measures ~0.83 precision on this site's own footage,
so it does commit crossings nothing carried — and the highest-total rule therefore believed
whichever camera over-counted, the more so the more wrong it was.

**What it does now (FS-507).** Every crossing both cameras committed on the load is matched
sack by sack — by time, within 0.5 s, because both pipelines stamp one synchronised clock and
that window is the difference between two pipelines rather than the spacing of the sacks. A
sack **both cameras saw counts once.** A sack **only one camera saw is still counted**, if
that crossing clears the FSM's own 0.65 commit confidence: a sack passing behind a worker is
invisible to one view and plain in the other, and dropping those would undercount exactly the
cases a second camera was installed to catch. **Crossings that do not clear the floor are
reported, not silently dropped** — "42 sacks" and "42 sacks, and 3 we could not stand behind"
are different claims about the same truck.

A lone **REMOVE** is the one exception: it requires corroboration. An uncounted LOAD leaves
the figure one short; an uncounted REMOVE *subtracts* a sack on one camera's word, and the two
errors are not the same size.

**On a load's page.** The reconciled figure is the headline. Each camera's build-up is charted
separately over one shared time span, and **the crossings no other camera corroborated are
marked** — that is the part of the total resting on one camera's word, and the only part worth
opening the footage for. A camera the load's own alerts complain about is named with the
reason whether or not it has a chart: a camera that counted for two minutes and then dropped
off draws bars and then a flat tail, which is indistinguishable from a quiet spell on the
truck. Single-camera loads are unchanged.

**Nothing already recorded is restated.** `reconciled_count` is a new nullable column; `NULL`
means *not reconciled*, which is the truth for every load before this build, every
single-camera load and every upload, and the ranking falls through it to the old rule.
`sessions.net_count` keeps its FS-1101 meaning and is still what restart recovery rebuilds.

**Three camera faults fixed alongside it.**

- **SAC-95 — a worker restart mid-load was halving the count.** The tracker restarted track
  ids at 1, and the dedup constraint on (session, camera, track, type) then swallowed every
  new sack as a duplicate of an old one. Track ids are now seeded past the highest already
  stored. Reproduced first: 8 crossings counted 4 before, 8 after.
- **SAC-87 — every camera worker asked ONNX Runtime for the whole machine.** The default
  thread count is the core count, so N workers oversubscribed N-fold. Pinned per worker by
  live camera count. Measured on 4 cores: two cameras went from 4.46 fps aggregate to 6.70.
  **Still short of the 4.0 fps per-camera counting floor at 3.35 each** — stated rather than
  claimed as solved.
- **SAC-88 — adding a second camera silently demoted the first from primary.** It now says
  so, as an orange alert.

**Not tied to the running detector.** The window, the floor and the asymmetry are properties
of two pipelines watching one bed, not of a model's weights. The owner has said the detector
is not permanent; swapping it changes the figures this reconciles and none of the rules.

---

## Security — the same class again: the guard that could not see the file it claimed to protect (SAC-93)

Recorded immediately below the placeholder-guard note on purpose. That note ends with
"it will happen again in some other file", and this is that, in the same file, four days
later.

### What was wrong

`docker-compose.yml` bind-mounted the ingest config as a **single file**:

```yaml
- ./ops/mediamtx.yml:/mediamtx.yml:ro
```

`ops/mediamtx.yml` is gitignored — it holds the publish password — and does not exist
until `ops/make-ingest-config.*` renders it. **Docker fabricates a missing bind-mount
source as an empty directory.** So starting the ingest profile on a tree where the
generator had never run created a directory at that path, and MediaMTX got no config.
MediaMTX with no config runs on its built-in defaults, and those defaults are
`user: any`, action `publish`, `ips: []` — anonymous publishing from any address, on the
one port this stack publishes to the internet, in front of a system with no login of its
own (BRD C6, R-06).

**What that directory then did depended on the Docker version, and this note used to
state the worse outcome unconditionally.** Corrected, with what was actually measured:

| Docker / runc | `docker run` with a directory over the image's `/mediamtx.yml` | Outcome |
|---|---|---|
| **29.3.1** (measured here) | **exit 125**, `runc create failed: ... not a directory: Are you trying to mount a directory onto a file` | container never starts — fail-closed, crash-loop |
| runtimes that permit a directory over a file | container starts, MediaMTX finds no usable config | **anonymous publishing** — the breach |

The directory fabrication is version-independent; its *consequence* is not. On Docker
29.3.1 the directory route is not exploitable, so an operator on a current Docker was
never reachable **by that path**. Two things are still true and are why this shipped:
the pilot VM's Docker version at the time was not 29.3.1 and was not recorded, and the
route that does **not** depend on any Docker version is the one below — a config file
that exists and carries no credentials. `ops/phone-over-internet.md` and the
`docker-compose.yml` comment already said "depending on the Docker version"; this page
did not, and a release note that overstates a breach is as unusable as one that
understates it.

Two documented paths reached it, both measured on a clean archive of `2d96fc7`:

| | Placeholder path | Real-password path |
|---|---|---|
| What the operator did | `cp .env.example .env` — the documented first step | filled `.env` with a real 43-character random password, forgot the generator |
| `docker compose --profile ingest config -q` | **exit 0** | **exit 0** |
| `ops/deploy.sh --dry-run` (`COMPOSE_PROFILES=ingest`) | exit 3 — the `REPLACE_ME` scan catches it | **exit 0 — every check in the repository passed** |
| `ops/mediamtx.yml` | absent | absent |

The second column is the worse one, and it is the one an operator following the security
advice lands in: `grep -n mediamtx.yml ops/deploy.sh` returned **nothing**. Nothing
anywhere checked that the file existed.

### The claim that made it invisible

`docker-compose.yml` said, in a comment above the `:?` guards, that they were "checked
before any mount happens, so it also prevents Docker silently creating a DIRECTORY named
mediamtx.yml when the generator has not been run." **`${VAR:?}` fires only on unset or
empty.** Every placeholder `.env.example` ships is a non-empty string, so the guard did
not fire, and it has no way to test for a file in any case.
`docs/LOCAL-SETUP.md` printed `docker compose --profile ingest config --quiet # exit 0`
under the heading "all three configurations validate", which read as evidence that the
profile was ready to start. Both statements are corrected.

The existing test asserted `":?" in str(environment[key])` — the guard's **presence**.
It would have passed on every broken version above. That is the recurring shape in this
project: *a check that tests whether a guard is written, not whether it works.*

### What it is now

The precondition is the file, because the file is what matters:

* `docker-compose.yml` mounts `./ops` (tracked, therefore always present, so Docker never
  invents it) and passes `command: ["/ops/mediamtx.yml"]`. MediaMTX opens the file itself
  and **fails closed**: exit 1 with `open /ops/mediamtx.yml: no such file or directory`,
  or exit 1 with `read /ops/mediamtx.yml: is a directory`. This closes the raw
  `docker compose --profile ingest up` path, not only the deploy path.
* `ops/preflight-ingest.sh` gives the readable version — missing, directory, wrong type,
  empty, un-rendered template, or a placeholder credential in `.env`, each with the
  command that fixes it. `ops/deploy.sh` runs it whenever a run deploys the ingest
  profile; `ops/phone-over-internet.md` §2 tells a hand-started operator to run it.
* Placeholder refusal and file existence are **separate checks**, because they are
  separate failures and either one alone loses the port.

Measured after the change: the real-password path is exit **3** where it was exit 0, and
`docker compose --profile ingest up mediamtx` with the file absent leaves the container
exiting 1 in a restart loop with nothing ever listening on 1935.

### And then the same defect again, one level in

Review of the change above found that **"the file exists" was still the wrong
precondition**, and that the fix had taken the shape of the thing it was fixing.

A config that declares `phone/live` and carries **no `authInternalUsers` block at all**
passed every check and printed *"Port 1935 will start with the credentials in
ops/mediamtx.yml."* There were no credentials in it. Measured against
`bluenviron/mediamtx:1.9.3`: with that key absent MediaMTX does **not** fail closed — it
falls back to a built-in `user: any` + `publish` default, and an `ffmpeg` publish carrying
no credentials is accepted (`is publishing to path 'phone/live'`). A hand-edit, a restored
backup, or a copy of a pre-1.x template all land there, and unlike the directory route
this one **does not depend on the Docker version**.

The message was the worse half. A gate that stays quiet leaves you where you were; a gate
that states a protection you do not have spends the trust you would have used to look.

**What the check is now.** Not "does the file exist", and not "does the file contain the
string `authInternalUsers`" — that would have been the next false guard, because **every
correct config contains `user: any`**: the camera worker reads the stream back over the
unpublished port 8554 and is anonymous on purpose. The question is scoped to the action.
For every path the config declares, is there a `publish` grant, and does it require a
credential?

| config shape | anonymous publish (measured) | preflight |
|---|---|---|
| full render | refused | **exit 0** |
| no `authInternalUsers` key | **accepted** | exit 3 |
| `authInternalUsers:` present but empty | refused (deny-all) | exit 3 |
| `--open` render (`user: any` + publish) | accepted, by design | exit 3, or **0** with `INGEST_ALLOW_ANONYMOUS=1` |
| empty file | refused (`path ... is not configured`) | exit 3 |
| unparseable YAML | — | exit 3 |

`--open` is a supported mode whose control is the firewall rather than the config, and
**nothing in the file distinguishes a deliberate `--open` render from a config that lost
its credentials** — so the script refuses both and only the operator can say which it is,
with `INGEST_ALLOW_ANONYMOUS=1`. Turning a silent state into a stated one is the point.

**What it still cannot tell you, now said out loud in the passing message.** MediaMTX also
takes configuration from its environment, and the environment wins. **One variable is
enough**: measured against `mediamtx:1.9.3`, with the verdict read from the server log
because `ffmpeg` exits 0 even on a publish the server refused, adding
`MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION=publish` alone to a container running the fully
authenticated config makes an anonymous publish succeed — `is publishing to path
'phone/live'`. `MTX_AUTHINTERNALUSERS_0_USER=any` alone does **not**; it gives
`authentication failed`. An earlier draft of this note said the recipe was **both**
variables together. It is one, and the correction moves in the direction that matters:
the two-variable form understated the exposure. The mechanism is that the environment form
appends a list entry instead of replacing the list, so the file's own credential keeps
working — and an entry appended by the permission variable alone carries an empty user and
an empty password, which authorises everyone, anonymous and wrong-credentialled alike.

The preflight reads a **file**. Tests assert that **no** compose file in the repository
passes an `MTX_AUTH*` variable, across every filename `docker compose` loads (both `.yml`
and `.yaml`, both the `compose` and `docker-compose` stems); that nothing `docker compose`
resolves for a documented `-f` invocation does either — the base file alone was the
earlier check, and the documented GPU invocation is
`-f docker-compose.yml -f docker-compose.gpu.yml`, so an overlay was the way past it; and
that nothing a **bare** `docker compose --profile ingest config` resolves does either.
That last one is the documented invocation, and it is the only one that reads
`docker-compose.override.y{a,}ml`: every `-f` replaces compose's automatic discovery, so a
`docker-compose.override.yaml` carrying the one-variable recipe passed both of the other
sweeps. Nothing covers a change made between that exit and the container start.

The check parses the config with a real YAML parser and **refuses anything it cannot read
as authenticated** — including a host with no PyYAML, where the answer is unknown rather
than fine. PyYAML is therefore a **hard prerequisite** for deploying the ingest profile,
and it is now written down where an operator meets it: `ops/phone-over-internet.md` §2 and
the ingest note in `docs/LOCAL-SETUP.md`. It does not enumerate bad configs, it requires a
good one, which is what stops the next unanticipated shape becoming the third round of
this.

### `ops/check-ingest.ps1` was reporting the breach as a pass

The Windows self-check decided whether publishing needed a password by reading the
**first** `- user:` line in the config and nothing else. So it printed

```
[ OK ] publishing requires a password
```

for a config whose publisher entry is `user: ""` / `pass: ""` — measured against
`mediamtx:1.9.3`, verdict from the server log, that config **accepts an anonymous
publish**. And with no `authInternalUsers` block at all it said **nothing whatsoever**
about authentication, which is the breach itself. On Windows this was the only check an
operator had.

It now computes the verdict from every entry, per declared path, refuses anything it
cannot classify, and exits with the same codes as `ops/preflight-ingest.sh` (0 pass,
3 refused) so the two platforms cannot disagree about the same file. It is executed by
tests rather than searched: every previous test on it was a string search, and no string
search can catch a script printing the string a search would look for.

### The compose sweep read fewer files than production does

`docker compose` loads `docker-compose.override.yml` **and** `.yaml` by itself, and every
`-f` on the command line **replaces** that automatic discovery. The sweeps had a
`docker-compose*.yml` glob and always passed explicit `-f`, so a
`docker-compose.override.yaml` setting `MTX_AUTHINTERNALUSERS_0_PERMISSIONS_0_ACTION:
publish` was invisible to both while a bare `docker compose --profile ingest up` — the
documented command — loaded it. Fixed in both directions: the discovery patterns now cover
both extensions and both stems, and a third sweep resolves a **bare** `docker compose
config` with no `-f` at all. A test proves that sweep really reads an auto-discovered
override rather than passing because there was nothing to find.

An `environment:` entry whose **variable name** is interpolated (`- ${INJECT}`, with
`INJECT` set in a gitignored `.env`) is now **refused** rather than read: the name is not
in the file, and the resolved sweeps run against `.env.example` while production resolves
`.env`, so neither could see it. Interpolation in the *value* is unaffected — the name
stays legible there.

### If your tree already has the directory

`rmdir ops/mediamtx.yml` (PowerShell: `Remove-Item -Recurse ops\mediamtx.yml`), then run
the generator. It is empty and nothing reads it, and the generator cannot overwrite a
directory — it fails with a bare `Is a directory` until the folder is gone.

---

## Security — the placeholder guard had stopped guarding anything

On `main` since SAC-82 (`e4de2a9`). **Not deployed**: applying it recreates `mediamtx` and
drops whatever is publishing at that moment, which is the owner's call to schedule. It is
recorded here on its own because it is worth more than the feature it arrived with, and
because nothing else in this document mentions it.

### What was wrong

`ops/make-ingest-config.*` renders the config for the RTMP ingest port. That port, 1935, is
published on `0.0.0.0` and the pilot VM's security group has it open to `*` (see the
deployment note under v1.5-pilot), so the publish password is the only thing in front of
it — it is what stops a stranger feeding video into somebody's counter. The generator has
therefore always refused a placeholder password. What it actually checked was the literal
string `change-me-long-and-random`.

**`.env.example` no longer ships that string.** What it does ship is
`MTX_PUBLISH_PASS=REPLACE_ME_WITH_A_LONG_RANDOM_PASSWORD` — thirty-eight characters of
letters and underscores. That is longer than the twelve-character minimum and contains none
of the characters the generator refuses, so it cleared the length check and the character
check as well. Every control in front of that port passed it.

The consequence is one ordinary sequence: `cp .env.example .env`, fill in the database and
object-store values, start the ingest profile. That put **a password published in a public
git repository** on an internet-facing port, and the one control designed to prevent exactly
that said nothing.

### How it is known, rather than argued

Both versions of the generator were run against the same two-line `.env` holding exactly
what `cp .env.example .env` gives you:

| | old generator (`da409be`) | new generator (`e4de2a9`) |
|---|---|---|
| Exit | `0` | `1` |
| Output | `Wrote ops/mediamtx.yml for publish user 'REPLACE_ME_WITH_A_PUBLISH_USERNAME'.` | `FAILED: MTX_PUBLISH_USER still holds a placeholder from .env.example.` |
| `ops/mediamtx.yml` | written, 4,282 bytes | not written |
| What it put on `rtmpAddress: :1935` | `pass: REPLACE_ME_WITH_A_LONG_RANDOM_PASSWORD` | nothing |

The old one did not merely fail to warn. It rendered a working config and **announced the
publish user as `REPLACE_ME_WITH_A_PUBLISH_USERNAME`** in its success message, which reads
as confirmation.

### The mechanism, because it will happen again in some other file

The check inspected **a description of the danger instead of the danger**. It named one
string, that string was the placeholder at the time, and the two stayed in agreement only
by coincidence. When the placeholder was renamed — an edit to a different file, in a
different change, for a good reason — the check went on passing, and from that point
passing was all it did. A guard that reports success is indistinguishable from a guard
that works, and nothing in the code, the tests or the output told the two apart.

The replacement refuses a family (`REPLACE_ME`, `REPLACE`, `change-me`, `changeme`,
`CHANGEME`) rather than one value, and it refuses it in both scripts and in
`ops/deploy.sh`, so a placeholder cannot pass one gate and fail a later one after the port
is already open. That is narrower than it sounds — it is still a list of spellings — and the
lasting protection is the habit: **when a check names a literal that lives in another file,
the two have to be tied together or the check expires silently.**

---

## v2.0-pilot — packaging for sites that are not this one (SAC-84 … SAC-90)

> **NOT RELEASED. Nothing in this section is merged.** The work is on four branches under
> independent review (#21, #22, #23, #24) plus two more not yet raised. Two of the four reviews
> have come back **do not merge**, and were right. This section is written now because the
> findings are worth recording whether or not the fixes land tonight, and because the version
> table at the top of this document still reads `1.9-pilot` — it gets bumped when the merges
> happen, not when the work is done.

Written because the product is being packaged for sites that are not this one, with cameras of
makes this project has never seen. Every entry below is the same question asked somewhere
different: **if somebody who has never seen this repository takes it to their own machine and
their own cameras, what breaks?**

### Two things that were true of every copy of this software

**One site's camera password was committed** in three files, in both its raw and its
URL-encoded form. It is still in git history — removing it from HEAD does not un-leak it, and
the camera's password needs changing.

**One site's camera MAC was the DEFAULT** of `--mac` in both `find-camera` twins, which is
worse than the leak: anybody at any other site who ran the script with no arguments was told
their camera was not on the network when it was.

`find-camera` now **lists every device that answered** when given no MAC, each with its
hardware address and its three URLs, and says out loud that not everything listed is a camera.
That is the first thing somebody with four cameras on a wall and no labels read off actually
needs; narrowing by MAC is the second step. Every spelling of a MAC is accepted, including
macOS's abbreviated `0:15:5d:1:2:3` form and a stray leading, trailing or doubled separator.

`push-camera.ps1` no longer defaults its ingest host to one installation's public address. It
prompts. A default there did not merely fail to find something — it sent the operator's camera
video to somebody else's server.

### Three wrong answers, each found by running the code rather than reading it

| What it printed | Why |
|---|---|
| `OK 192.168.1.20   (80:00:00:48:fe:80)` | A fixed six-octet pattern sliced the first six off a twenty-octet InfiniBand link address and printed the slice beside a real IP — selectable by it, and writable onto a label. A hardware address that does not exist, stated as fact. |
| `OK 3 device(s) answered on 192.168.137` above three addresses on other subnets | The ARP table belongs to the machine, not to the sweep. Every machine that runs this project has a Docker bridge on 172.17.x, so this was not an edge case. Exit 0, with the not-found advice suppressed because the count was not zero. |
| `Nothing answered on 192.168.1.1-254.` with the camera right there | A filter dropped every address ending `.255`. On a /23 or a /16 that is an ordinary host — the tool hiding the thing it exists to find, and reading as a dead camera. |

The PowerShell twin was **dead on arrival on any modern Windows**: it set
`$ErrorActionPreference = "Stop"` and then pinged 254 addresses that are *designed* to fail.
PowerShell 7.3+ turns a native non-zero exit into a terminating error while "Stop" is in force,
so the first unanswered address killed the script before the ARP table was ever read. Its own
sibling script already documents this trap and scopes `Continue` around it.

### A claim that had been repeated for days, and is false — for RTSP, and only for RTSP

An unencoded `@` in a **camera** password does **not** break an **RTSP** URL. Measured with
`urllib.parse.urlsplit`:

| password in `rtsp://user:PASSWORD@10.0.0.5:554/s1` | result |
|---|---|
| `Pass@12345` | parses correctly — `urllib` splits the userinfo at the **last** `@`; `hostname='10.0.0.5'` |
| `Mill/North` | authority ends at the `/`: `hostname='user'`, password `None` |
| `Mill?North` | same |
| `Mill#North` | same |

In an RTSP URL, then: `/`, `?` and `#` end the authority; `@` and `:` do not. Encoding is
still right, for a different reason. Separately verified: `urllib` does **not**
percent-decode the password it returns (`Pass%4012345` comes back verbatim) — ffmpeg does
the decoding, and a Digest `response=` is MD5 over the decoded value.

**A `DATABASE_URL` is the opposite case, and generalising the table above to it was this
change's own worst error.** SQLAlchemy's `make_url` splits the userinfo at the **first**
`@`, not the last. Measured on the same tree, SQLAlchemy 2.0.52:

| `DATABASE_URL` password | `make_url(...)` result |
|---|---|
| `Admin@sack123` (raw) | `host='sack123@postgres'`, `password='Admin'` — **broken**, and this is the `failed to resolve host '…@postgres'` seen on the pilot VM |
| `Admin%40sack123` | `host='postgres'`, `password='Admin@sack123'` — correct |
| `Admin:sack123`, `Admin/sack123`, `Admin?sack123`, `Admin#sack123` (raw) | `host='postgres'` in every case; the password comes back verbatim — they parse **fine** |
| `Admin%40sack` intended literally | `password='Admin@sack'` — `make_url` percent-**decodes**, the reverse of `urllib`, so a literal `%` must be written `%25` |

So the two schemes disagree on `@`, on `/` `?` `#`, and on `%` — each of them inverted — and
agree only on `:`, which parses in both. A rule measured on one is not a rule about the other.

**What was actually wrong, and what the correction broke.** The claim *"corrected in all of
them"* was a verification claim nobody performed — that part stands. But the list of six
sites conflated the two schemes: five of the six were `DATABASE_URL` prose, where the
first-`@` rule makes them **right**, and only the sixth (an earlier section of this file,
about camera passwords) was a genuine instance. The commit that "corrected" all six turned
five correct statements into wrong ones — including `ops/DEPLOY.md`'s troubleshooting table,
where a symptom that only a raw `@` produces was given a cause that explicitly ruled a raw
`@` out, sending an operator away from the actual fix.

| site | what it says now |
|---|---|
| `README.md`, the `.env` bullet | the DSN rule: raw `@` breaks it, first-`@` split, `%` → `%25`, `:` `/` `?` `#` parse but encode anyway |
| `ops/DEPLOY.md` §2 | the same, with the `make_url` result quoted |
| `ops/DEPLOY.md` §8 troubleshooting row | symptom `failed to resolve host '…@postgres'` → cause **raw `@`** → fix `%40` |
| `docs/LOCAL-SETUP.md`, the `.env` warning | the same, and names `app/core/db.py` as the guard |
| `backend/alembic/env.py`, `database_url()` docstring | the same, plus why the `%` escape then trips ConfigParser |
| this file, the RTSP section above | scoped to RTSP and `urllib`, with the DSN contrast stated |

All five DSN sites now agree with `backend/app/core/db.py`, whose `_UNESCAPED_CREDENTIAL`
message has said *"everything after the FIRST one is read as the host"* since `44b58d4`
introduced the `check_database_url` guard, and with `backend/tests/test_database_url.py`, whose 12 tests were
written from the live incident. `backend/tests/test_documented_claims.py` is added in this
change to pin it: it re-derives the split rule from `make_url` itself and fails if any of
those five sites, or the guard, ever states the other scheme's rule again. A comment saying
"do not do this again" is what was there before, and it did not hold.

### The gate ledger cited a verification document that was never written

`GATES.md` and the SAC-13 decision memo both linked to
`programs/sack-detection/reviews/SAC-13-verification.md` and described it as a targeted
verification pass "including mutation testing where a claim could be proven false".
`git log --all -- '*SAC-13-verification*'` returned nothing when this was written: the file had
never existed in any branch. **That has since changed and the past tense is deliberate** — the
pass has been performed, and the file now exists on `origin/sac86-verification` (added by
`da5a0eb`, head `ada2035`). It is not on `origin/main`, so `GATES.md`'s link is still dangling
there and the finding closes when that branch merges, not now.

This is the most serious class of defect in this project's own terms, in the artefact that
exists to prevent it. SAC-13 hit the three-round review cap, and the memo asks a human to
approve **on the stated basis that the post-round-3 fixes never received an adversarial review
round** — offering the verification pass as one of the two things done instead. One of those
two things was never done. Tracked as SAC-86, which asks for the pass to be *performed* and the
record *corrected*, not for the link to be quietly fixed.

### Analysis throughput is a fixed budget cameras divide

Measured on 4 vCPU with no GPU, three real sources added through the dashboard by clicking.
The reliable-counting floor is **4.0 fps**.

| Cameras | Categories | per-camera fps | aggregate |
|---|---|---|---|
| 1 | all four (the dialog's default) | 1.4 – 1.7 | ~1.6 |
| 2 | all four | 0.55 / 0.60 | ~1.15 |
| 3 | all four | 0.55 / **0.09** / 0.50 | ~1.14 |
| 3 | sacks only | 0.93 / 1.00 / 0.93 | **~2.86** |
| 1 | sacks only, native 352×288 | 4.07 – 5.31 | ~4.7 |

Going from one camera to three did not raise the total at all. **Three loads ran about forty
minutes and each counted 0 sacks**, with `session_camera_counts` holding zero rows — not even
cross-check figures to compare. The detector was demonstrably drawing boxes on sacks; the state
machine never got two consecutive looks to confirm on.

Two levers, both measured: the dialog ticks all four categories by default, loading a 99 MB
second model — **+319 ms per frame**, and unticking gave **2.5×**. And native resolution beat
720p, 4.7 against 3.1.

**On four cores the working configuration is one camera, sacks only, at native resolution.**
Sizing belongs before installation, not after a shift of zeros.

To the system's credit it never lied about any of it — per-camera banners, `SYSTEM` backlog
alerts and "nothing is being counted" all fired correctly. One wording gap: *"counts may be
low"* understates *counted 0 of roughly 40*.

### Half the supported camera kinds could not be added from the only screen that adds cameras

`AddCameraDialog` sent no `kind`, so the API's `RTSP` default applied to everything. Typing a
phone's address exactly as the dialog's own help text instructs produced:

```
127.0.0.1:8081 could not be opened: that address has no host in it to dial …
Check the address as typed
```

The address is valid. It is valid for `IPWEBCAM`. **The refusal blamed the operator for the one
thing they got right**, and that — rather than the missing field — was the substance of the
defect. Reproduced on the deployed system, not only on a branch.

### What is verified, and by what

Every claim above was produced by running something whose output can be quoted. Nothing here
rests on CI, because **CI has never executed on this repository** — **233** workflow runs at the time of writing, every one
dead in about four seconds with `created_at == run_started_at` and logs returning 404, on `main`
as well. Every job reports `failure` with zero steps executed. That is SAC-77 and it needs one
billing action from a GitHub organisation owner.

Is everything a fresh clone needs actually committed? Checked twice, by two methods sharing no
code, against a `git archive` extraction of `origin/main` rather than the working tree — the
working tree carries untracked build output that would make an absent file look present.

**Method A**, every path the tree references: 258 references considered — markdown links,
compose bind mounts, sourced files, script arguments. **That 258 is not re-derivable**: it counts
references the sweep marked as it went, and two independent re-runs disagree with it and with
each other — 133 / 1,634 and 134 / 1,558 for the three stated categories and a broader match
respectively. "A broader match" was never defined, so three sweeps give three answers.
**No reference count here is authoritative**; the authoritative measurement is the findings, on
the `git archive` extraction of `origin/main` at `2d96fc7`, and it agrees with
`docs/github-completeness.md`, which carries the same statement. **Two** real findings: SAC-86
above, and **SAC-93 — see the correction
below.** ~~Three others~~ **TWO others** examined and recorded as *not* defects so nobody re-investigates them — **the count moved when the third was struck below, and SAC-135 round 4 caught it having stayed at three for a round after that**:
`ops/env.example` is a CI assertion that the file does *not* exist; ~~`ops/make-ingest-config` is a
comment naming a script pair without an extension~~ — **WRONG, corrected by SAC-135. It was not a
comment.** `docker-compose.yml` carried it inside `${MTX_PUBLISH_USER:?run ops/make-ingest-config
first; …}`, and Compose **prints that message to the operator** when the variable is unset, which
is the first ingest deploy — so it was a live instruction naming a command that exists only as
`.sh` / `.ps1`. Fixed; the message names both twins. The bare stem is still discussed by this
document and by `docs/github-completeness.md`, which is why it stays on the packaging sweep's
allowlist — for that reason, not this one. **The "so nobody re-investigates them" above does not
apply to this row: it was worth re-investigating, and re-investigating it is what found the
break.** `ops/bin` is documented as untracked by the script that creates it.

**Method B**, the tree exercised: every committed `.py` compiles; `docker compose config -q`
validates for the base profile, the `ingest` profile and the GPU file used as an overlay, from
`.env.example` alone; `frontend/package-lock.json` is present at lockfileVersion 3 with **239**
packages; the Alembic chain is a single linear 11-step chain with exactly one head; both
detectors `config/config.yaml` names are committed; that file carries no secret, and MinIO
credentials come only from the environment; **inside `backend/`, all 12 third-party import roots
are declared.**

Four figures in the paragraph above were wrong in an earlier draft of this section and are
corrected here rather than quietly:

* **239 packages, not 240.** The lockfile has 240 objects and one of them is the root package.
* **"all 12 third-party import roots are declared" is true of `backend/` only.** Tree-wide there
  are 14 roots, and `torch` and `ultralytics` are declared **nowhere** — not in any
  `requirements*.txt`, not in `pyproject.toml`, not in a Dockerfile. The unscoped sentence was
  the exact claim the companion audit retracted, reprinted here as though it had not been.
* **"so `npm ci` works"** was not run when it was written — the lockfile's presence and version
  were checked and the claim was removed rather than softened, because "works" is a claim about
  an execution that did not happen. It has since been run, so it is back with its measurement
  attached and its scope stated: `npm ci --dry-run --no-audit --no-fund` in `frontend/` exits
  **0** and prints `added 239 packages`, with 239 `add` lines, writing no `node_modules`. That
  resolves the whole lockfile against the registry; it does not prove the install itself, which
  is still not claimed.
* **The `${MTX_PUBLISH_USER:?}` guard does not do what this section said it does.** See below.

### SAC-93 — the ingest server can start with no publish password

The row above claimed `ops/mediamtx.yml` was safe because compose guards it with
`${MTX_PUBLISH_USER:?}` / `${MTX_PUBLISH_PASS:?}`. Measured on a clean `git archive` of `main`:

```
$ cp .env.example .env                    # the documented first step
$ docker compose -f docker-compose.yml --profile ingest config -q ; echo $?
0                                          # the guard did NOT fire
$ docker run --rm -v "$PWD/ops/mediamtx.yml:/mediamtx.yml:ro" alpine:3 /bin/true
$ stat -c '%F' ops/mediamtx.yml
directory
```

`${VAR:?}` fires only on **unset or empty**, and `.env.example` ships non-empty *placeholders*.
Docker then creates a directory where the config should be, mediamtx mounts it, finds no config,
and boots on built-in defaults — **no publish authentication on port 1935.** `ops/deploy.sh`
catches the placeholder case but nothing checks that `ops/mediamtx.yml` exists, so setting a
real password and forgetting the generator produces the same hole with every check passing.

This release records port 1935 as internet-facing and probed by five hosts in 24 hours, with the
publish password named as the only thing stopping them. **Whether the pilot is in this state has
not been established** — reading the deployed filesystem is outside what these sessions can do.
Two commands settle it: `stat -c '%F' /opt/sackcount/ops/mediamtx.yml` and
`docker inspect sackdetection-mediamtx-1 --format '{{.State.Status}}'`.

One trap Method B surfaced: `backend/tests/test_export_parity.py` puts `training/` on
`sys.path`, so **a deployment bundle that excludes `training/` gets no backend test suite at
all** — pytest treats the failed import as a collection error, interrupts the run and exits 2,
so the consequence is not a smaller suite but zero tests. And `training/` is 346 MiB of the
552 MiB tracked, so excluding it is exactly what a bundle wants to do. `test_palette_parity.py`
reaches outside the same way, for `frontend/`.

### Repository size, since it decides what packaging can do

Every row is one tree — `origin/main` at `2d96fc7` — so the columns sum. **The unit is MiB**,
2²⁰ bytes: these are `git ls-tree -r -l` blob-byte totals divided by 1048576, and an earlier
version of this table labelled them MB. The total in decimal MB is **578.4**.

| | Size (MiB) | Files |
|---|---|---|
| `training/` | 346.37 | 8,818 |
| `models/` | 200.89 | 12 |
| `backend/` | 2.44 | 153 |
| everything else | 1.88 | 135 |
| **tracked total** | **551.58** | **9,118** |

The branch carrying this release note adds two files — `docs/github-completeness.md` and
`backend/tests/test_documented_claims.py` — making `backend/` **154** and everything else
**136**, for **9,120 files / 551.64 MiB**. `docs/github-completeness.md` carries the same table
and the same pair of numbers, deliberately: an earlier version of this PR had the two documents
disagreeing by one file and a total row that did not add up.

`models/` is committed on purpose and `models/README.md` records why per file: without the
weights a fresh clone starts a stack whose detector has nothing to load, and "counts nothing"
becomes indistinguishable from "not set up yet".

### The pilot deployment

Healthy, and fourteen commits behind. Running `aeefb5d`; frontend image built 21 August. Four
of the missing commits change what the operator sees or whether counting works at all —
including the one that makes a traced truck bed take effect without restarting the worker.
Tracked as SAC-90; a redeploy restarts the stack and drops the live publish, so the owner picks
the moment.

Counting itself works there. Load 23 counted 10 sacks over 135 seconds with a per-camera figure
and one crossing declined at confidence 0.52 rather than guessed. But the alert table holds
**7 red `SYSTEM` alerts** — *"Event write failed — count unchanged: session is not open"* — with
nothing in the dashboard saying so.

**It is seven. This line said seven, was changed to "between 2 and 7", and the change was
wrong** — the second version was the flattering one, and it survived because nobody checked the
mechanism it invoked.

The retry-queue argument does not apply to these rows, and their own message says so. The
argument this line used to give for that was **false and is replaced**: it claimed
`_on_commit_failed` is the only writer to `_retry_queue`. It is not. `_drain_retry_queue`
writes it too, at `backend/app/vision/pipeline.py:1021`, and its catch-all `else` at
1019–1020 keeps any draft whose retry comes back anything other than `committed` or
`duplicate` — **including `refused`**. Such a draft is re-committed on every frame, and each
re-commit reaches `events.py:245` and writes another row with the same text. So *"one refusal,
one alert"* is not categorically true, and a derivation that rests on it proves nothing.

**Seven survives on different evidence, which this document already had.** The wording of the
rows settles it:

* All seven read *"Event write failed — count unchanged: session is not open"*. That string is
  produced in exactly one place — `_raise_system_alert` (`events.py:406`, the message built at
  415) formatting `f"Event write failed — count unchanged: {exc}"`; the pipeline's own alert
  uses a full stop there, not a colon — and the only caller that passes
  `RuntimeError("session is not open")` is the `refused` path at `events.py:245`, which
  returns `CommitResult(status="refused")` on the next line.
* A draft can only enter `_retry_queue` through the append at `pipeline.py:977-978`, inside
  `_on_commit_failed`, whose only call site is `elif commit.status == "failed"` at
  `pipeline.py:829-830`.
* **Every `failed` commit in the tree writes a differently worded alert.** All three
  `status="failed"` returns under `backend/app/` are in `events.py` (193, 305, 318) — the other
  two `commit()` implementations, `ShadowSink` and the camera worker's, return no `failed` at
  all — and each is preceded by `_raise_system_alert` carrying an `invalid event type`
  `ValueError`, an `IntegrityError`, or the driver's own exception, never the string
  `session is not open`. `_on_commit_failed`
  then writes a second alert of its own, *"Event write failed — count unchanged. commit failed
  for … queued for retry (N pending)"*, and `_drain_retry_queue` writes a third wording while
  the queue is non-empty, *"N count event(s) still unwritten — the displayed total is behind
  the counted total"* (`pipeline.py:1022-1030`).

None of those wordings appears in the table. So no draft was ever in the retry queue during
this window, the per-frame re-commit loop never started, and the seven rows are seven
independent refusals — the six inside 69 seconds included. The *intent* is that `refused` is
never retried: the status docstring at `events.py:81-83` says *"Distinct from `failed` because
failed events are retried, and a finalised session never reopens — retrying would grow the
queue with events that can never land"*. The `else` at 1019–1020 is where the code does not
honour that. It is worth a ticket of its own; it is not what these seven rows are.

**Reading the pilot's alert table is outside what these sessions can do**, so the count of
seven is quoted from the operator-visible dashboard as originally recorded, not re-queried
here. What is re-derived above is the *mechanism* that makes seven rows mean seven refusals.
`SELECT message, started_at FROM alerts WHERE code='SYSTEM' ORDER BY started_at` settles the
wording claim on the VM in one command.

`extra` **is** `null` on every row, and that remains a real defect — SYSTEM alerts do not record
which of the ten-odd conditions raised them, and `_raise_system_alert` writes no `extra` at all.
It just was not the thing standing between us and this answer: the message text already carried
it. Tracked as SAC-91, and the figure there is **7**.

Port 1935 is internet-facing and being scanned: five distinct hosts in 24 hours, one probing six
times in 47 seconds with malformed handshakes. All failed; the publish password is the only
thing stopping them. Risk R-06 is no longer theoretical.

### On method

Four PRs went out for independent review in parallel. Between them the reviewers ran 33
mutations of their own choosing against code that already had a green suite, and **15 survived**
— fifteen ways to break the product that the tests could not detect. Nine shared one shape:

> the assertion checked that a string was **present**, when the defect was in the value that
> string was built from. `assert f"@{ip}:554" in output` passes with the port changed to 5544,
> with the camera user emptied, and with the wrong stream path.

Both "rule not instance" tests were defeated mechanically — one matched double-quoted literals
only, so re-adding the same value in single quotes reinstated the defect with the suite green;
the other was parametrized over two of the four scripts, which is how one of them kept its
default. And a rule that forbade *routable* host defaults still allowed a documentation address,
which exposed the rule as the wrong rule: the defect was never "the default is a real address",
it was "there is a default".

## v1.9-pilot — the zero stops blaming a truck it threw away itself (SAC-78)

One change, and it is a correction to something the system was *saying* rather than to
something it was counting.

### What was wrong

When a camera has no truck bed traced, the system has to work out where the bed is by finding
the truck. If the part of the picture it watches is drawn so the truck falls outside it, the
truck gets thrown away before anything can be worked out — and the report then said:

> "…and no whole truck was ever in shot for the system to work it out on its own."

A truck **was** in shot. It was found, and then discarded by the shape somebody drew. That
sentence sends an operator hunting for a truck that was there all along.

This is worse than saying nothing. Saying nothing makes somebody investigate; saying the wrong
thing confidently makes them investigate the wrong thing, and it sounds like a system that has
diagnosed itself.

### What it says now

That case gets its own sentence, which tells the operator the opposite: **a truck was in shot,
and it was outside the part of the picture this camera watches** — with the number of frames it
was in that position, and a "check that the watched part takes in the whole truck".

**The old sentence is kept wherever it is true.** On your own mill footage the detector finds no
truck at all, so nothing is discarded and nothing could have been — and that footage still gets
the original wording. Which also means, stated plainly: **on the detector shipping today this
new state can never fire.** It is there for a model that can see a lorry.

### Also in this release

* A test of ours was quietly claiming to cover a business rule it only half covers. Found by
  regenerating the requirement matrix rather than assuming it had not moved. Corrected, and the
  matrix now comes out exactly as it was.

### Deployed

Verified from outside the process that deployed it: file tree identical to this release on both
sides (9,097 files hashed), nine services running, health check answering, database schema
unmoved, and the day's records untouched. The new behaviour was confirmed **inside the running
containers** and confirmed **absent from the previous images** — because a deploy that updates
files but not the running program is a deploy that did nothing.

### About the camera tile reading Offline

Nothing is connected to the pilot VM, so Offline is the correct and expected state. Overnight we
published a test clip to it to rehearse the route a real camera will take, and the tile went
green and started analysing within seconds; the clip was then stopped, so it is Offline again.
**There is no phone or camera to go and check** — the alert saying video is missing is the system
correctly reporting that nothing is publishing to it.

### Known issues

| | |
|---|---|
| **CI has never run** — 192 attempts, each dead in about four seconds | SAC-77. One click by an organisation owner |
| A **whole-frame placeholder truck bed** silences every explanation a zero would carry, and quietly disables one of the accuracy rules — **the current state of the pilot camera** | SAC-80 — the most likely thing to waste a first camera test |
| Accuracy not certified — all 9 on one clip, 6 of 12 on the other | NFR-204 unmet, DR-102 open |
| No real camera has ever been connected | the route to the VM is now rehearsed and documented, `ops/first-camera.md` §0b |
| **Live counting has never been proven on the VM** — only uploads have | it needs a load opened against real records, which is the owner's to run |
| No login on the dashboard; ports 80 and 1935 answer the internet | R-06 — restricting them needs your own source IP |
| Nothing on screen says the counts are not production-valid | OQ-21, awaiting a decision |

---

## v1.8-pilot — the counting rules shipped, and the honest number went down (SAC-79)

The rule set that v1.7 said was "on a branch, **not** in this release" is now in it. The three
blockers were closed, and closing one of them meant **deleting a rule rather than tuning it**.

### The number to read, and it is lower than last week's

| clip | of the sacks it counted, how many were real | of the real sacks, how many it counted |
|---|---|---|
| 1 | **all of them** (9 of 9) | **all of them** |
| 2 | 71% | **42%** (6 of 12 carried) |

Last release quoted 0.83 for the second figure. **That number is withdrawn**, along with the
rule that produced it. It was produced by a filter that dropped a sack detection whenever it
overlapped a person — reasonable on paper, since a carried sack is being carried by somebody.
In review it turned out to sometimes make the count *worse*: removing a detection re-shuffles
the internal identities, so one sack's history can be handed to a different sack, and a rule
meant to stop over-counting caused it. It was also tuned by eye on a few still frames and then
run 25 times a second, and it could be switched off by accident without a single test noticing.

So the product now reports a **worse** figure than it did, and the worse figure is the true one.

**The 0.97 target is not met.** The weak half is finding the sacks, not judging them — and it
is **not the model's fault**. Carries that were missed spent 0–3 frames inside the traced truck
bed; carries that were counted spent 14–45. Same camera, same footage, same detector. On one
clip, re-tracing the bed **4% higher** took the figure from 42% to 50% with no software change
at all. **How the bed is traced matters more than anything in the software**, which is why
`ops/first-camera.md` puts it first.

### An uploaded video now says when it doubted itself

Uploading a video is what you do to settle an argument about a live count. Until now, every
doubt the system raised during an upload was **calculated and then thrown away** — the report
came back looking completely certain. On the owner's own clip it raised **six** doubts and
showed **zero**.

Those now reach the load's own page, both as flagged events and as one plain-language note,
because the note is what that page actually displays. Where there is no video clip behind a
flag — an upload has no rolling buffer to cut one from — **the record says so** rather than
offering a link to nothing.

A clean upload still says nothing. Silence continues to mean "no doubt", not "not checked".

### Also fixed in this release

* A doubted **removal** of a sack was being described to the operator as a doubted
  **crossing** — the wrong event, in the wrong direction. One missing row in a message table.
* A load page returned an error (500) if a person had been counted in that load.
* Camera passwords could appear in error messages and diagnostics. Three separate places;
  none of them print a password now.
* The last connection outage before a camera worker stopped was silently lost.
* The quality gate on the counting engine was reported as passing while it was failing.

### Deployed

On the VM, verified from outside the process that deployed it: the file tree matches this
release exactly (9,096 files hashed on both sides), nine services running, the health check
answering, and **the day's history untouched** — 19 loads and 127 counting events before and
after. The previous version's images are kept and were confirmed to be genuinely the previous
version, so a rollback is one command rather than a hope.

### Known issues

| | |
|---|---|
| **CI has never run** — now **192** attempts, every one dead in about four seconds with zero billable time | SAC-77. One click by an organisation owner; no agent can even read the setting |
| A **whole-frame placeholder truck bed silences every explanation** a zero would otherwise carry, and quietly disables one of the accuracy rules — and **this is the current state of the pilot camera** | SAC-80 — new, and the most likely thing to waste a first camera test |
| The diagnosis says no truck was in shot when one **was**, just outside the watched part | SAC-78 — in progress |
| Accuracy not certified — all 9 on one clip, 6 of 12 on the other | NFR-204 unmet, DR-102 open |
| No real camera has ever been connected | both kinds proven against faithful local servers, including a password-protected one |
| No login on the dashboard; port 80 answers the internet | R-06 — restricting it needs your own source IP |
| Nothing on screen says the counts are not production-valid | OQ-21, awaiting a decision |

---

## v1.7-pilot — four ways a zero gets explained (SAC-75 … SAC-79)

Nothing new was built. Every item is something the product was already doing wrong and not
saying, and the deployed machine now has all of it.

### A live load that counts zero says why

v1.6 fixed uploaded video. A load opened on a real camera whose truck bed had never been
traced still closed at **0** with green dots and nothing said — and that is the state a mill
meets first, because uploads are the diagnostic tool and the live camera is the product.

Fixed, and the number is measured over **that load** rather than the worker's whole life:
the reproduction worker analysed 60 frames while the load was attached for 48, and the note
says 48. Getting that wrong would have printed a proportion measured over a different span —
a figure that looks like evidence and is not.

### A fourth silent zero, where the system agreed there was nothing to explain

A bed traced but drawn **outside the part of the picture the camera watches**. The region is
present on every frame, so the check correctly said "a region existed and nothing crossed
it" and stayed quiet — while the filter had thrown every detection away first.

Same clip, same everything, only the drawing changed:

```
bed outside the watched part  ->  net 0, no explanation
watched part over the bed     ->  net 1
```

It now names the disagreement between the two shapes you drew. It says **"Check that the
part of the picture being watched takes in the whole truck bed"** rather than "redraw it",
because what was measured is that every sack fell outside the watched part — the bed sitting
outside it is the explanation you confirm on your own picture.

### A password stopped being read back

A camera refusal quoted the address you typed, so an RTSP or IP Webcam password went into an
HTTP response body **and** the server log — on a stack with no login of its own whose port
80 answers the internet. Fixed, then found incomplete by the agent verifying the deployment:
the sentence was clean while the same response's `attempts[].url` still carried the
credential two keys later. Three places closed.

### For whoever plugs in the first camera

**`ops/first-camera.md`** — written for somebody standing in front of a mill with a camera
in one hand. Ordered by what decides the outcome, not by what happens first.

Three things in it are worth knowing before you buy anything:

* **A camera on your mill network is not reachable from the cloud VM.** `192.168.x.x` means
  "on the network of whoever is asking", and the VM asks from a data centre. Three ways
  round it, tabled, with the one the VM is already wired for marked.
* **A camera saved without ticking what it counts contributes nothing**, while streaming a
  picture and looking healthy. The camera already on the pilot machine is in that state.
* **A "traced bed" covering the whole frame is worse than none** — it silences both
  explanations above, and disables automatic load start.

And the measurement that matters most: on footage where the bed was traced tightly, the
carries that went **uncounted** spent **0–3 frames** inside it; the ones that **counted**
spent **14–45**. Re-tracing one clip's bed 4% higher moved recall from 0.42 to 0.50 with no
code change. **Trace it generously.**

### Accuracy: unchanged, and honestly stated

**NFR-204 is not met.** One clip counts 9 of 9. The other reports 6 where 12 sacks were
carried. The weak half is sacks **found**, and it is a bed-tracing problem more than a
detector problem — with the tarpaulin out of shot the detector gives a clean 28–46 frame
track at 0.90–0.94 confidence for every carry.

A set of counting rules aimed at the false counts is on a branch, **not** in this release: an
independent review returned *land with changes* on three blockers, including that one rule's
audit trail does not exist on the live path and another can **add** a false count despite a
comment claiming it cannot. It ships when those are closed, not before.

### Known issues

| | |
|---|---|
| **CI has never run** — 183 runs, 0 billable milliseconds | SAC-77, one click by an org owner |
| The diagnosis says no truck was in shot when one **was**, outside the watched part | SAC-78 — the only one of the four that is confidently wrong rather than silent |
| Every FSM alert on an **upload** is discarded, so a known-wrong event goes unmarked on the surface used to settle disputes | SAC-79 |
| Accuracy not certified — 9 of 9 on one clip, 6 of 12 on the other | NFR-204 unmet, DR-102 open |
| No real camera has ever been connected | both kinds proven against faithful local servers |
| No login on the dashboard; port 80 answers the internet | R-06 — restricting it needs your own source IP |
| Nothing on screen says the counts are not production-valid | OQ-21, awaiting a decision |

---

## v1.6-pilot — the round that went and checked (SAC-64 … SAC-77)

Nothing new was built here. Everything below is something the product was already doing
wrong, found by running it rather than reading it.

### A real video counted zero, and said nothing about it

The mill footage supplied for this project, through the production upload endpoint with the
shipped detector:

```
frames analysed          1,775
frames with sack boxes   1,770   (99.7%), carried sacks at 0.84-0.92 confidence
"+1" boxes                   0
net count                    0        status COMPLETED, 0 alerts, no note
hand tally                   9
```

Without a traced truck bed, the counting region is derived from a **detected vehicle** — and
the shipped detector has no vehicle class at all. No vehicle, no region, and nothing can be
inside one. Trace the bed once and the same clip returns 8.

**A count of zero must never be indistinguishable from a count that could not be attempted.**
That is the rule now. A load whose region could not exist says so, in the operator's own words
— truck bed, not zone or calibration — and adds *"sacks were in the picture on 1,770 of the
1,775 frames looked at, so this count of nothing is about the truck bed and not about the
video"* only when sacks really were seen.

A load whose region existed and simply had nothing cross it **stays silent**, deliberately. A
real zero is a real answer, and a warning on every zero is worth as much as no warning.

**A live load has no such message yet** — SAC-75. That is the state a mill meets first, and
until it lands the answer is procedural: **trace the truck bed on each camera before the first
load.**

### What the same footage says about accuracy

With the bed traced: clip 1 counts **9 of 9**, precision and recall 1.00, plus one phantom −1.
The same procedure on clip 2 counts **9 against 12** — precision **0.44**, recall **0.33**. Two
of those counts were the entire standing stack boxed as one sack; **two were workers**. The
errors partly cancel, so the headline looked only 25% low while under half the events were
real.

**NFR-204's 0.97 floor is not met.** Nothing was tuned — no threshold touched, no model
retrained — on purpose, because a tuned figure would have hidden the above. DR-102 is *partly*
answered: there are now two human tallies with per-carry timestamps beside machine counts on
real footage, which this project did not have. Neither is a mill operator's own tally of their
own load, so it stays open.

### Five more, and none of them was visible in the code

* **A camera that stopped sending kept looking live.** An `<img>` on an MJPEG stream does not
  fire `onerror` when the response ends — measured, contradicting what two of our own comments
  asserted — so the state that takes the picture down was unreachable. A tile showed a frozen
  frame under a green "Live" dot at +65 s while the API had said OFFLINE at +20 s.
* **The count sheet numbered 77 sacks for a truck that took 40**, under its own header reading
  `final count,40` — in the file whose whole purpose is to be checked against a paper register.
  Then the fix for it re-created the same wrong number in a branch nobody had tested.
* **One person walking past made a load's page unopenable** — a single presence row in the
  event log returned 500. Live on the mill machine until this release.
* **A stopping worker lost its last outage record**, against BR-17/BR-18. It had been showing
  up as a flaky test, which is why it survived: a fault that looks like a flake is a fault
  nobody fixes.
* **Two credential leaks.** A camera password echoed back in its own refusal, into an HTTP body
  *and* structlog on a stack with no login of its own. Then the same for RTSP — worse, because a
  CCTV URL legitimately carries `user:pass@`.

Also: the progress bar stopped near **48%** on any source faster than 12 fps, with an ETA about
twice too long. A progress bar that stops at 48% on a finished job is a smaller version of the
same dishonesty.

### Deployed

The mill machine runs this release. Verified by hashing the tree on both sides rather than by
trusting the deploy script: `git ls-tree -r` excluding binaries matches **byte for byte**,
9,090 entries, one hash. Schema unchanged, no migration, no downgrade, `pg_dump` taken first.
14 of 14 checks passed on the machine itself, including the 500 measured **before and after**:
500 → 200.

### Known issues

| | |
|---|---|
| A **live** load counting zero for want of a traced bed is still silent | SAC-75 — trace the bed before the first load |
| A loading zone drawn to exclude the bed is a fourth silent zero | SAC-76 — a misconfiguration, not a default |
| **CI has never run.** 183 runs, 0 billable milliseconds | SAC-77 — every figure here is a labelled local run |
| Accuracy: 0.44 precision / 0.33 recall on the second clip | NFR-204 unmet; DR-102 open |
| No real phone and no real CCTV camera has been connected | both kinds proven against faithful local servers |
| The dashboard has no login, and port 80 answers the internet | R-06; restricting it needs the owner's own source IP |
| Nothing on any screen says the counts are not production-valid | OQ-21, awaiting a decision |

---

## v1.5-pilot — the prototype built into the product (SAC-64 … SAC-74)

Ten tickets, six specialist agents, one written contract with per-file ownership. What follows is
written from the merged diffs of the two build branches rather than from the contract, because a
release note written from a plan is how a claim nobody checked reaches an operator.

### What is new

| Feature | What it does |
|---|---|
| **More than one counting camera per loading point** | Each camera keeps **its own tally** for the same load. The load shows **one** figure — the higher — with the other beside it and the gap named. |
| **Camera kinds: CCTV and an Android phone** | An RTSP camera behaves exactly as before, used exactly as typed. For a phone running IP Webcam the operator types an *address*; the system tries the app's endpoints in order, **stores the one that answered**, and on failure names every candidate it tried with the fix for each. |
| **Start a load by hand at a loading point** | One button, immediate counting, and a refusal that names the load already open there. |
| **Today, and the last seven days** | Sacks today, loads finished, loads counting now, people, busiest loading point, and a bar per day with **its figure written on it**. Everything recomputed on read. |
| **The site's own settings** | Site name, whether loads start by themselves, clip retention window — one row, enforced by the database. |
| **A rebuilt dashboard** | Four screens (Dashboard, Cameras, Loads, Settings), eight themes in light and dark, the camera's own picture behind a running load's card. |
| **Deployment tooling** | `ops/deploy.sh` — preflight, image tagging, `pg_dump` before migrating, build every image, migrate, health-gate through nginx reading the *payload*, and **roll back on failure**. `ops/DEPLOY.md` is the runbook. A CI workflow runs lint, types, tests against real PostgreSQL and Redis, and the counting engine's 100% branch-coverage gate. |
| **Repository hygiene** | No model weights or scratch directories tracked at the root; `models/` keeps the four shipped detectors deliberately, so a fresh clone runs rather than starting a stack with no detector. |

### The change that is not a feature: a counting rule was contradicted

Until this release, one camera per loading area committed counts, and that made "one physical
sack → one count" true **by construction**. It is now true by **arithmetic**: two cameras each
commit their own +1 into their own tally, and the load's figure is the higher of the two.

Consequences an installer and an integrator both need:

- **`sessions.net_count` is no longer the number of sacks on the truck** where two cameras count
  it. It is the count of that load's events, which is then the sum of both cameras'. It keeps
  that meaning on purpose — it is what restart recovery rebuilds from the event log — so the
  live feed now carries **both** the event total (`net`) and the resolved figure (`count`), and
  **only the resolved figure may be shown to a person.** A client that prints `net` for a
  two-camera load prints roughly double.
- **Why the higher and not an average.** A camera undercounts when a sack passes behind a worker
  or leaves the frame early; a camera does not invent a sack nobody carried. The lower figure is
  kept and shown, because a gap that widens over days is how a mill learns a camera needs moving
   — and an average of a good camera and a half-blocked one is a number no camera saw.
- **Loads taken before this release are untouched.** They have no per-camera rows, that absence
  means *no per-camera evidence* rather than *counted nothing*, and they report exactly what they
  always reported.
- **A single camera gets no cross-check panel at all**, rather than one reading "1 camera, they
  agree". An agreement between a camera and itself is a corroboration that never happened, and it
  reads as confirmation.

This is why the FSD went to 1.4 and why **Gate 1 needs a human for the fourth consecutive
version**.

### What this release removes from the screens, and does not remove from the requirements

The rebuild is four screens. Five things that used to be on a screen no longer are. **No
requirement was withdrawn** — this is descoped *interface*, the same as the 17 August deletions:

| Gone from the UI | Still there | Why it matters |
|---|---|---|
| **The uploads screen** | Every upload route, the queue, the worker, the analysis, annotated playback | A recorded video can now only be submitted through the API. This is the feature somebody reaches for when they doubt a live count. |
| **The detector picker** | The catalogue, the measured figures, and the refusal of a model that cannot count sacks | Nothing on any screen now states a detector's precision, recall, or its shortfall against the 0.97 floor. |
| **The bring-up banner** | The flag, on every live message | The server still says "no model has cleared NFR-204" on every connect. **No component consumes it**, so the pilot's own not-production-valid statement is absent from the product. |
| **The calibration editor** | The calibration API and the stored zones | Zones can only be set through the API, and the camera-movement check needs a calibrated zone to work at all. |
| **The four equal-size category counters** | The four counts, in the API and on a load's record | People appear as a column and a day figure; the four-at-one-size rule the operator asked for is not what the new screens do. |

The second and third of those **contradict FR-1702**, approved four hours earlier, which says a
detector cannot be chosen without its measured accuracy beside it. The instruction for this build
was that the UI shows no model names, no accuracy and no bring-up warnings. Both cannot hold. It
is recorded as **BRD OQ-21, unresolved**, for a person to decide — not settled by whoever noticed
it.

### What was verified for this release, and by whom

This release note's author verified, directly: the configuration file parses; `ops/deploy.sh` is
syntactically clean; `docker compose config` validates to eight services **and refuses to
interpolate at all without an environment file**, because every secret is required rather than
defaulted; no credential has a compose default; no weights are tracked at the repository root.
Test **collection** counts 1,548 backend tests on the backend branch against 1,395 on `main`.

**Neither suite was run by this author, deliberately**: the end-to-end fixture drops the schema of
the database it is pointed at, and a second process running it while the test agent works is how a
run comes back with empty counts. The pass/fail figures, the real-service end-to-end results and
the built-frontend verification belong to SAC-73's report and are not restated here as though they
were checked twice.

### Deployed — 20 August, and the paragraph this replaces was wrong about why it could not be

This section read: *"Nothing in this release was deployed. The standing instruction is unchanged, and
the deployment work could not reach the VM from the build session at all — no credential is held
there. The mill machine still runs `591944a`."*

Two errors, and the second is the one worth reading. The instruction had already been superseded by
an explicit request to deploy. And **no credential is held there** was simply false: the Azure
service-principal credentials that *built* the machine were in the environment the whole time, so
`az vm run-command` reaches it as root with no SSH key at all. A constraint was asserted as fact,
was never tested, and stopped work that had been possible from the beginning.

What was true, and still is: **the VM holds no git credential.** So the tree could not be fetched. It
moved as a **patch in six 120 KB chunks** through `run-command` — 1,779,517 bytes over 151 files,
sha256-verified on arrival before `git apply` was permitted to touch anything. Nothing worth stealing
went into a script body; those are retained in Azure's logs.

> **Third hand deploy, 7 September 2026 — and the two things it left behind.** `d11802c` was
> deployed by the owner pasting four lines into the Azure Portal's Run command box, because
> nothing in this repository auto-deploys (`.github/workflows/ci.yml` has no deploy job) and
> the VM still held no git credential. Recorded because two later records cite it:
>
> * The paste carried a **PAT** in the fetch URL, so it is now in the VM's Azure command
>   history permanently and **must be rotated**. This does not change the rule above, which
>   is three weeks older and already said nothing worth stealing goes into a script body —
>   the PAT is an instance of that rule being broken under time pressure, not its origin.
>   `ops/vm-autodeploy-install.sh` is written so the same thing cannot happen again: it
>   generates a key on the VM and prints only the public half.
> * It ended with `git checkout FETCH_HEAD`, so the VM's checkout was left **detached**.
>   `ops/deploy.sh` step 5/9 cannot fast-forward from a detached HEAD, so the next deploy
>   would have died at preflight; `ops/vm-autodeploy.sh` refuses that state by name and
>   `ops/vm-autodeploy-install.sh` puts the branch back.
>
> The first attempt rolled back cleanly at step 5/9 on `could not read Username for
> 'https://github.com'`, which is the rollback machinery working. The second succeeded:
> migrations `f1b3d76c8e59` → `a2c9e15b7d34` → `b3f1a7c2d9e4` → `c7d4e91a52b8` →
> `f8c1a4b7e2d9`, nine containers up, pre-deploy dump at
> `/data/backups/predeploy-db-20260907-073155.sql.gz`, and the frontend bundle changed
> `index-_ljrKdRL.js` → `index-WLneX41Z.js`, which is how a real rebuild is told from a
> restart.

**Deployed:** VM commit `307d641`, the tree of `d2f799c` minus the `.onnx` binaries already present.
Nine containers up, `/api/health` 200 through nginx with `db=true redis=true`, and `alembic current`
= **`f1b3d76c8e59 (head)`**.

That last figure is the evidence, not the container count: `f1b3d76c8e59` is this release's own
per-camera-counts migration and exists nowhere before SAC-64. Six file hashes on the VM — among them
`camera_worker.py`, which carries the `is_primary or counts_sacks` commit gate — match `d2f799c` byte
for byte, checked from outside the agent that did the deploying.

**The mill machine no longer runs `591944a`, and the fault that made every uploaded video count zero
is off it.**

Three sad paths were exercised on the deployed stack, each failing in its own way: a misspelled field
→ **422 `extra_forbidden`** (before `extra="forbid"` this answered 200 with the row unchanged), a
populated loading point → **409 naming the camera on it**, an unreachable IP Webcam → **422 naming all
three candidates tried**. Day history survived the migration.

Two things a person needs before relying on this. **`:previous` is currently a no-op** — the
idempotency re-run tagged the *new* images as `:previous`, so the real rollback path is the old
`sackdetection-*:latest` images (all five still present), branch state `16660a4`, and a restore from
`predeploy-db-20260820-063556.sql.gz`; the schema is three migrations ahead and `alembic downgrade`
is forbidden on that machine. And **nothing is counting there** — the phone is `OFFLINE`, no camera
worker is running, which is expected: the camera gets connected after the build. The health endpoint
says *"No worker is processing this camera — nothing is being counted"* rather than showing a zero.

Unchanged by the deployment: port 80 answers the whole internet with no login, and the network
security group has 22, 80 and 1935 open to `*`. **No NSG rule was touched** — restricting it needs the
owner's own source IP, which is theirs to name.

### Nothing here is an accuracy change

No detector changed, no threshold was retuned, and nothing was measured about counting accuracy in
this release. **NFR-204's 0.97 floor is still not met**, and DR-102 — one clip with a person's own
tally written beside it — is still the only thing that can settle it. The eight sacks on the
supplied clip remain **a verified minimum**, counted from sampled frames rather than written down
by somebody watching, so the 6-of-8 figure in `v1.4-pilot` stands exactly as it was stated and no
better.

---

## v1.4-pilot — a supplied clip found a Blocker, then measured the model (SAC-62, SAC-63)

### The Blocker: every uploaded video counted zero

Analysing a 23-minute clip the product owner supplied found this before anything about the
model could be measured.

`EventCommitter.commit` guards against writing counts into a **closed** load — added in
`1.1-pilot` after counts were found landing in a load that had already been finalised. It
did that by checking for the statuses of an open **live** load, `ACTIVE` and `DEPARTING`. An
**uploaded** video's session sits in `PROCESSING`.

**So every count from every uploaded video was refused.** The upload ran to the end, the
progress bar filled, the status went **COMPLETED**, and the result showed **0 sacks**. Read
straight from the database during a run, before the fix:

```
 id |  type  |   status   | loaded_count | net_count
  1 | UPLOAD | PROCESSING |            0 |         0
```

The session was open — `ended_at` and `finalized_at` both NULL. Its event log: **zero rows.**
The only trace anywhere was one error line per refused count, and its text was itself wrong:
*"the session is finalised or missing"*, about a session the same worker was writing to.

The whole uploaded-video feature counted nothing and said nothing — including the promise
that an upload can settle a disputed live count, which is the feature somebody reaches for
precisely when they doubt a number. **Live counting was never affected.**

**Why 1,432 tests missed it.** The upload tests drive the runner with a stand-in pipeline —
right for what those tests are about, and it meant the committer never met a `PROCESSING`
session in any test. The one test that did use the real pipeline checks the pipeline's *own
report* of what it found, and the pipeline reports a count whether or not it was stored. The
machinery around the count was covered; the count was not.

13 new tests, 6 of which fail when the bug is put back. Two of them drive the real pipeline
and assert on the number **in the table**. The other 7 pass either way and are what prove
the guard was corrected rather than removed.

### The detector, measured against a hand tally — a first for this project

**Eight carried sacks verified by eye** over a 124-second window of the clip. Each was
checked in two frames 1.5 s apart, because a worker's white head-cloth looks like a sack in
a single frame, and the total was cross-checked against the stack growing from 3 layers to 5.

| Configuration | counted | correct | spurious | missed | precision | recall |
|---|---|---|---|---|---|---|
| **as it ships: full frame + the default model** | **6** | **5** | 1 | 3 | **0.83** | **0.63** |
| letterbox bars cropped + the default model | **40+** | — | — | — | ~0.2 | — |
| bars cropped + this site's own model | 1 | 1 | 0 | 7 | 1.00 | 0.13 |
| full frame + this site's own model | 3 | 3 | 0 | 5 | 1.00 | 0.38 |

**The configuration that ships today is the best of the four, and two of the three changes
tried made it worse.** Both were changes that reasoning said should help.

**Cropping the black bars made it five times worse.** The clip is a 9:16 phone video
letterboxed into a landscape frame, so 69% of what the model was being shown is black, and
cropping gives 1.8× more pixels across the sacks. It also gives 1.8× more pixels across the
**white tarpaulin roof and the already-loaded stack** — and this model cannot tell a stored
sack from a carried one. The extra resolution bought false positives, and false positives
become counts. The run was stopped at 40 counts against a true 8.

**This site's own model produced no spurious counts at all and missed most of the sacks.**
It was fitted to a different camera. That is exactly what the picker warns about on itself,
now confirmed by measurement.

**It also complicates last release's finding, which is worth saying plainly.** On the other
camera the default model put 82% of its boxes on the static sack wall while the site model
put none there — the finding that made the detector a per-camera choice. On *this* camera the
default counts closest to right. Both measurements are sound and they do not conflict: where
a box lands is a **proxy**, a count against a tally is **the thing**, and where the two
disagree the count wins. What that release got right was the mechanism; what it could not
know was which model a given camera should pick.

### Faster, by 168×, with identical output

The same run exposed that the detector's post-processing screened **every anchor in a Python
loop** — 5,376 rows for the site model, 25,200 for the default. Measured: **33 ms and 179 ms
a frame**, the latter more than the inference before it.

| | before | after |
|---|---|---|
| site model | 33.3 ms | **0.3 ms** |
| default model | 179.0 ms | **1.1 ms** |

That is an accuracy change and not only a speed one: the counting engine needs several
consecutive looks at a sack, and how many it gets is set by the analysed frame rate.

**The box arithmetic was deliberately left alone.** It is still the original per-row Python,
run only over the handful of rows that survive screening, because a box recomputed in
32-bit differs in its last bits — and a box that differs in its last bits can fall on the
other side of the bed-edge test at the exact moment a sack crosses it.

33 tests hold the new path to the old one on **exact** equality — no tolerance, because a
tolerance would hide the only thing those tests are for. Verified by breaking it three ways;
one of the three was **not** caught at first, because random test data never produces the
exact ties that real model output does, so a tie fixture was added.

### What this settles, and what it does not

**A measured count error on real mill footage, for the first time: 6 where 8 is right.**

**It does not close the accuracy sign-off.** The clip arrived **without a tally**, so the
eight are counted from sampled frames rather than written down by somebody watching — and
they are a verified *minimum*: at one point the stack gained sacks with no carry visible in
the corridor, so the true figure may be 9 or 10, and every recall above would then be lower.

**The 0.97 accuracy floor is still not met and no setting gets near it.** The fix is training
on this camera's own frames.

---

## v1.3-pilot — the measured model was not the one running (SAC-61)

### The finding, which is most of this release

Asked: *"is that model enhanced? if no enhance the model and accurate detection"*. The
honest answer was **no**, and for a reason nothing in the product was showing.

| | measured precision | measured recall | labels | running? |
|---|---|---|---|---|
| `sack-detector-cuval-v1` | **none** | **none** | none | **yes — the default** |
| `sack-detector-north-out-v1` | 0.6851 | 0.6760 | assisted, this camera | no |

The active detector's own evaluation file says, verbatim: *"No precision, no recall, no
ground truth."* The detector fine-tuned on this site's own camera has both figures. **The
measured model was not the one running**, and the Settings screen showed one line — "Active
model" — with no way to change it and nothing about what it had scored.

### What was measured instead, since one model had no labels at all

`tools/compare_detectors.py` ships with this release so the numbers can be re-derived. On
this site's own 148-second clip, 50 frames sampled one every three seconds, confidence
≥ 0.35:

| | boxes | on the static sack wall | repeating in place | median box | ms/frame |
|---|---|---|---|---|---|
| cuval-v1 (the default) | 112 | **92 (82.1%)** | **83 (75.5%)** | 0.78% of frame | ~296 |
| north-out-v1 (this camera) | 20 | **0 (0.0%)** | **0 (0.0%)** | 3.13% of frame | ~54 |

The camera watches a bed with a wall of stored sacks behind it. A box on that wall is not
wrong about there being a sack — it is wrong about the question, which is what is being
*carried*. A box at the same coordinates three seconds later is furniture, because a carried
sack moves. **Neither number is precision or recall and neither is presented as one.** What
they establish is that the running detector spends four fifths of its output on a wall — and
that a detection *rate*, which is all the default's evaluation contains, cannot tell finding
many sacks apart from finding one wall many times.

Add `--render out.mp4` to watch it: cuval fires two persistent boxes on the sack wall in
nearly every frame, and at t = 60 s missed a carried sack north-out found. The letterbox and
post-process path was checked first and is correct — there is no preprocessing bug here.

### What an operator gets

**A "Detection model" control on each camera card**, showing every installed detector with
its measured precision and recall, or the words **"never measured"**. The selected model's
shortfall against NFR-204 is stated on the same screen. Choosing the default is labelled
with the default's own name and figures, because "use the default" is useless to somebody
who does not know what the default is.

It says the change **takes effect when that camera's worker next starts** — not "within N
seconds" like the category checkboxes, because the detector is loaded once at start and the
other wording would be false in the direction that matters.

### What this release deliberately does not do

- **The default is unchanged.** north-out-v1 was fitted to 1 553 frames of one view and is
  expected to be worse elsewhere, so promoting it globally trades a known weakness for an
  unmeasured one. **This means an operator action is still required:** the site's camera goes
  on counting with cuval-v1 until somebody selects the other model on the Cameras screen.
- **No model got better.** Nothing here raises accuracy on unlabelled footage. That needs
  labelled frames from the new 4 MP camera, which do not exist yet.
- **NFR-204 is still NOT MET.** 0.685/0.676 is progress and it is not the 0.97 floor.
  DR-102 — one clip with a human tally — remains the only thing that can settle it, and the
  bring-up banner stays up.
- **Setting the site model on a camera it was not trained on will make counting worse.**
  Said on the control itself, not only here.

### Two things a reader should check

**A model that cannot count sacks cannot be selected.** `models/coco-context-yolov8m.onnx`
is a real file that really loads and whose class 0 is `person`; accepted as a camera's sack
detector it would report every worker on the bed as a sack, at plausible confidence, with
"sack" drawn on each box and no other symptom. Validation is therefore against the catalogue
of *counting* detectors and not against the filesystem, it happens when the value is set
rather than when a worker starts, and it lives in the resolver rather than the dropdown — a
list the UI filters is a list an API caller goes around.

**An unusable file is listed with its reason, not hidden.** A detector whose sidecar cannot
be read appears in the list, greyed, carrying the reason. Filtering it out would leave an
operator who has just made a typo looking at a list that does not contain their model with
nothing anywhere saying why.

### One fix in the test harness

The MinIO archive tests guarded on `MINIO_TEST_ENDPOINT` alone while the fixture also
needed `MINIO_ACCESS_KEY` and `MINIO_SECRET_KEY`. Setting one variable of three gave four
`KeyError` tracebacks rather than a skip naming what was missing. All three are now
required and the skip reason lists them.

### A correction to numbers I published earlier today

An earlier ad-hoc pass over the same clip gave 84 boxes, 77% on the wall and 59% repeating.
The committed tool gives 112, 82.1% and 75.5%, because it runs each file through
`build_detector` — the real decode path with the real NMS — instead of my own post-process.
**The tool's figures are the ones in every document**; the earlier ones were corrected
wherever they appeared. The finding is unchanged and slightly stronger.

### Under the hood

| | |
|---|---|
| Schema | `cameras.detect_model text NULL` (migration `d9ec3f4a5b82`). NULL means "follow `model.active`" — a copied path would freeze the camera against a default that has since changed. |
| API | `GET /api/detectors` (installable detectors with their evidence — distinct from `/api/models`, which lists registry rows); `PUT /api/cameras/{id}` accepts `detect_model`, `""` clears it, an unknown value is a 422 naming what does exist. |
| Sidecars | `role: counting` / `role: context` added to `<weights>.meta.json`. The two COCO files now declare themselves; `north-out-v1` gained a sidecar stating the facts it had been getting from module defaults. |
| Uploads | An upload naming a camera is analysed with that camera's detector (FR-804, BR-32). A different one guarantees the upload disagrees with the live count about the same footage, which is the one question an upload exists to settle. |
| Documents | BRD 1.2 → **1.3** (§10.14b: FR-1701…FR-1703, BR-31, BR-32); FSD 1.2 → **1.3** (module M14: FS-1401…FS-1404) |
| Matrix | **224 ids**, all 9 new ones COVERED or COVERED-VIA. 1 gap (FR-102 — needs the mill) and 33 implemented-but-untested, both unchanged. |
| Tests | **1,349 backend + 88 frontend** with a MinIO reachable; 1,344 + 5 skipped without one. 51 new backend, 7 new frontend. ruff, ruff format, mypy (61 modules), tsc clean. |
| Verification | Three deliberate mutations of the new backend code — validate by `is_file()` instead of the catalogue, ignore the override, drop the role guard — each caught by 3–4 tests; three more on the frontend, each caught. Independent review **NOT PERFORMED** (standing deviation, GATES.md). |

---

## v1.2-pilot — a light UI, MinIO archives, and one requirement withdrawn (SAC-57 … SAC-60)

### SAC-57 · The anomaly snapshot and the anomaly clip are gone

Asked for directly, and it is the first **withdrawal** in this project's requirements
rather than an addition. FR-1304 is struck; so are the anomaly-evidence parts of FR-1301
and FR-1308, and FSD FS-603 with them.

Removed rather than switched off — `ring.py`, the clip cutter, the `ClipSource` protocol
and the `clips:`/`ring:` config sections are all deleted. A config that still carries
them now **fails on startup**, deliberately: a site whose file still said
`clips.store: true` would otherwise start, log nothing, and leave an operator believing
footage was being kept.

**The uncertainty alert stays.** It is one line of text and it is what stops an uncertain
count reading as a certain one. Every one now records `evidence: not_recorded` with the
reason, because a blank evidence column cannot distinguish *nothing was ever going to be
kept* from *the clip failed to cut* — and only one of those needs acting on.

### SAC-58 · The session row now carries its own timings

`duration_s` is a **generated** column: derived by PostgreSQL from `started_at` and
`ended_at`, not written by the application. Finalize is reached from four places, and a
duration any of them can write is one that will eventually be written wrongly and
invisibly, because a wrong duration looks exactly like a right one. It is `NULL` while a
load is open and the screen shows a running clock instead, labelled *"Running for"*.

`last_count_at` moves in the same statement as the counter. It answers what a total
cannot: *is this load still counting, or has it gone quiet?*

**The instant increment was already true** — the counter has always moved in the same
transaction as the event (FS-305). What was missing was a test that could tell the
difference, and every assertion in the new suite reads the row **while the session is
still open**; one checks 1 then 2 then 3 *between* commits, because a batched flush would
satisfy a final total of 3 and still leave the screen wrong for the whole burst.

### SAC-59 · Session archives in MinIO, downloaded as a zip

| | |
|---|---|
| `POST /api/sessions/{id}/archive` | build the zip and store it |
| `GET /api/sessions/{id}/archive.zip` | stream the stored object |

**Measured before deciding.** On this site's own footage — eight files of 4.7–6.2 MB —
deflate returns the video at **99.46%–99.87%** of its original size at 116–232 ms each,
while the event log compresses **12×**. H.264 is already entropy-coded. So the video
member is *stored* and the text members are *deflated*, and the API reports the pre-zip
byte total beside the archive size so nobody has to take that on trust.

The zip is **not only the video**: `session.json`, `events.csv` and a README travel with
it. A zip holding one mp4 would be a worse download than the mp4 — the video shows what
happened, the event log is what the system concluded, and a dispute is settled by reading
them against each other.

Three refusals worth knowing: the object is written **before** the row that points at it;
`GET` does **not** build on demand (a download that quietly archived would succeed on a
stack whose store had never worked); and *no archive yet* (404, naming the POST) is never
conflated with *the store is down* (502).

Five of its tests run against a **real MinIO server**. A store test that only talks to a
dict is testing the dict.

### SAC-60 · White primary, warm light-brown secondary

Semantic tokens rather than shade numbers, so the palette has one definition. Status and
category colours keep the exact hexes the burned-in overlay draws with.

Inverting a palette silently changes every contrast ratio. Computed: `ok` is 3.30:1 on
white, `warn` 3.56, `person` 3.68, and the animal tint **2.94** — while a status badge was
small coloured text on a pale wash of its own colour. Each hue gained a darker
text-only sibling at 4.9–6.7:1. **NFR-206** now states the rule, and a test computes the
ratios rather than trusting a comment.

The shell gained a masthead, which moves the socket-state badge out of the narrow left
column where it was the smallest item on the page — and it is the thing that says whether
any number on screen is current.

### Nothing was deployed

**This release is in the repository only.** Asked for explicitly: *"tell me now never push
that to the vm"*. The VM continues to run `591944a`, which is `1.1-pilot` plus the SAC-48
log fix.

---

## v1.1-pilot — four categories, and a VM (SAC-40 … SAC-55)

The product owner asked for three things: recognise people, road vehicles and animals as
well as sacks; count each separately; and let the operator choose which of the four are
looked for at all — with unselected categories **ignored completely**, not merely hidden.

### What was built

| Ticket | Change |
|---|---|
| SAC-40 | A second detector runs beside the mill model: COCO YOLOv8**m**, exported to ONNX, mapped down to the three classes a loading bay can plausibly contain. An 80-class map puts "boat" and "cake" on mill CCTV — both of which this model really does report at 352×288 — and a confident wrong label is worse than no label. |
| SAC-41 | Four categories, four counters, one source of truth. `backend/app/vision/categories.py` declares the class, event type, session column and operator-facing label of each together, because those four facts have to agree and the way they stop agreeing is one of them being edited where the others are not. |
| SAC-42 | The selection is **per camera and per session**, not installation-wide. A camera worker reads it from the database through a 3-second watcher rather than waiting for a published message — there is no message to miss, so a worker that was restarted or offline converges on its own. |
| SAC-43 | A load cannot start with nothing selected (HTTP 422, no session row created), and the four count figures are the same size. Also: the performance figures in `config/config.yaml` and `models/README.md` were replaced with measured ones — see below. |
| SAC-48 | A camera that has never sent a frame now reads **"Waiting for the camera to start — no video yet"** instead of "Camera Offline". They are different situations and the operator's next action differs. |
| SAC-44…SAC-47, SAC-49…SAC-55 | Stream draining, the low-rate banner, the full-size live screen, fast pickup of a camera switched back on, and the assignment-safety work. Each has a solution note on its ticket. |
| SAC-56 | **The feature above had no requirement id.** The traceability audit reads its ids out of the BRD and the FSD, so it reported nothing at all about the largest change since the pilot — neither covered nor a gap. Repaired: BRD 1.1 and FSD 1.1. Doing it found three real defects, one of them a requirement that is implemented, tested and deployed being reported as a `GAP`. |

### Two counting questions, kept apart

A sack count answers *how many were loaded* — a physical event, decided by a seven-state
machine with dwell thresholds, bed geometry and ghost suppression. A person count cannot
mean that: people walk in and out of shot continuously and never settle onto a bed. So for
`human`, `vehicle` and `animal` the counted quantity is **distinct individuals seen** —
one increment per individual, whether it crosses the view or stays in it (FR-1506, BR-26).

The durable guarantee is the `count_events` uniqueness constraint on
`(session, camera, track, type)`, and it is deliberately the **only** one. Two mechanisms
that must agree about identity are two mechanisms that can disagree, and a database
constraint is the one that survives a restart.

That scope has two consequences, and both are stated rather than absorbed: **one person
seen by two cameras counts twice**, and **one person whose track is lost beyond the
tracker buffer and re-acquired counts twice**. Cross-camera identity for people is a
re-identification problem of a different order from FS-503's sack de-duplication, and
claiming it without evidence would be the same unfalsifiable accuracy claim NFR-204
exists to prevent.

### Measured, not projected

Three figures in this repository were previously projections, and all three were wrong.
They have been replaced by measurements on the deployed VM and the replacement is stated
as such in `models/README.md`:

| Claim previously made | Measured |
|---|---|
| yolov8m would cost ~1.2 s/frame and drop the pipeline to 0.5 fps | **470 ms/frame, 2.1 fps** |
| yolov8n was available as a speed/accuracy trade | **yolov8n cannot see a lorry at all** — 0 detections in 59 frames where yolov8m finds 59. Choosing it is switching the feature off, not tuning it, so it is no longer offered. |
| — | yolov8m on the same footage: **55 people**, **59 road-vehicle detections**, and **24 animal detections of which every one is false** — the highest being a person in dark clothing at 0.49. The animal floor is 0.65 for that reason: set to exclude what was actually observed. |

**Presence counting is a function of the analysed frame rate**, which is most of the
answer and is now written down as NFR-205. On one 50-second clip:

| Analysed rate | People | Vehicles |
|---|---|---|
| 2.0 fps | 4 | 2 |
| 1.0 fps | 3 | 1 |
| 0.5 fps | 1 | 0 |
| below ~0.4 fps | 0 | 0 |

An individual has to be seen on three confirmed frames before it counts, so a low rate
does not degrade the number gracefully — it silently loses whole individuals. The rate is
surfaced (the FR-1002 low-rate banner) but **no floor is enforced yet**; NFR-205 records
that as not met.

### Deployment

The stack runs on an Azure VM in `Central India`, reached at
`http://20.219.133.103/cameras`. All eight containers were verified up on 18 August after
the deploy (see `GATES.md` for the check list); this document does not claim to know the
VM's state at any later moment. The VM was resized from
`Standard_D4as_v5` to **`Standard_D16as_v5`** — 4 → 16 vCPU, $0.111 → $0.444/hr — which is
the largest useful step available: **no GPU size can be allocated on this subscription**,
every GPU family returning 0/0 quota. That is a subscription limit, not a configuration
one, and it is the ceiling on the analysed frame rate above.

The context model was not copied to the VM. It was rebuilt there from the public
Ultralytics weights and proved equivalent **by output tensor** — relative difference
4 × 10⁻⁹ — rather than by file hash, because an ONNX export embeds producer metadata and
two byte-different files can be the same model.

### A regression I introduced, found on the VM

SAC-48's first deployed version logged `stream_waiting_for_publisher` every three seconds
for as long as a camera stayed unpublished — about 29,000 lines a day. The guard it
inherited from SAC-47 (`if backoff == 0`) never closes for a camera that never connects.
It is now edge-triggered on the waiting→not-waiting transition: **1 line in 40 seconds,
down from 13.** Recorded here rather than only in the fix, because it was found by
watching a real VM's logs and not by any of 1,274 tests.

---

## Post-release: what running it on site found (SAC-32 … SAC-39)

The pilot stack was installed on the mill's own VM and driven by the operator. Eight
more faults, every one of them found by that, and not one of them by 1000 tests:

| Ticket | Fault | Why the suite could not see it |
|---|---|---|
| SAC-32 | `alembic.ini` and `alembic/` were not copied into the image, so step 5 of the setup guide — the step that creates every table — failed for everyone with `No 'script_location' key found in configuration`. | The suite runs on a host, where the ini is simply present in the working directory. The assertions are now about the **image**. |
| SAC-33 | An upload showed `PROCESSING` and nothing else for fifteen minutes, indistinguishable from a dead worker. | The annotated frames existed from frame one; there was nowhere to watch them. |
| SAC-34 | The dashboard read `Active model: none` about a stack that had a model loaded and counting. | Nothing in the running product ever wrote to `model_versions`. |
| SAC-36/37 | A phone camera could not be attached at all — first over USB, then over the internet to a VM reached by RDP. | Four wrong claims about MediaMTX shipped past tests that **searched a config for a string** instead of parsing it. One would have put a literal `${MTX_PUBLISH_PASS}` on a public port. |
| SAC-38 | A database password containing `@` made every service report `failed to resolve host 'sack123@postgres'`, and percent-encoding it — the correct fix — then crashed alembic with `invalid interpolation syntax`. | Every other test builds an engine from a fixture URL with no special characters. Meanwhile the `api` container reported green throughout, because it survives a dead database on purpose. |
| **SAC-39** | **The count was wrong in both directions.** On the operator's own 148-second clip the system reported **12 loads**; five of them were two stationary sacks in the stacked wall at the back of the truck — both counted at t=3.04 s, then re-counted three more times under new track ids. | FS-404 (pre-existing cargo) had **no caller on the upload path** — it is invoked when the session manager assigns a session, which an uploaded file never reaches. And a ghost whose detections stop for longer than `track_buffer_s` returns under a new track id, which is a new sack to every rule downstream. |

### SAC-39 in more detail, because it is the one that changes a number

Two independent causes, and the second is the more interesting:

1. **FS-804 promises an uploaded video is analysed by the identical pipeline.** It was not —
   it was analysed by a pipeline missing one rule, in the direction that inflates the
   figure a dispute is being settled with. `adopt_preexisting_on_start` fixes that.
2. `seen_outside`, the FS-404 discriminator, **cannot work under a fixed-bed
   calibration**: the interior zone is the whole frame, so nothing is ever observed
   outside it and the test is vacuous by construction. FS-404a adds the evidence that
   is actually available — position. A new track whose first box overlaps a known
   ghost's last box by `fsm.ghost_footprint_iou` (0.5) is that ghost, re-detected.

On the same clip, measured end to end through the real `CameraPipeline` configured
exactly as `upload_worker_main` configures it, the count goes **12 → 7**. The arithmetic
closes: 12 − 2 adopted as pre-existing − 3 recognised as re-detections of those two = 7,
and the three suppressions appear as `PREEXISTING_REDETECTED` notes on the session record.

> **Two earlier figures in this file were wrong and are corrected above.** The first
> measurement drove the tracker and FSM from a harness that built its `Sampler` without
> `may_shed=False`, so it shed a third of the frames on a 4-CPU host — which changes the
> tracking, which changes the count. It reported 11 → 7. The upload worker does not shed
> (SAC-25), so the harness was measuring a configuration the product does not run. The
> figures above come from the pipeline itself.

**7 is not claimed to be correct.** Twelve `UNCERTAIN_CROSSING` alerts were raised for
tracks that came and went without earning a count — one of them a sack clearly visible
on a man's shoulder, which reached 1.47 s of dwell against the 1.5 s threshold and
missed. Whether the right answer is 7, or 8, or more depends on a human tally of that
clip, which is **DR-102** and still open. What is settled is that a +1 booked against a
sack sitting still in the back of the truck is not one of them, and the dwell threshold
has deliberately **not** been retuned to make one clip come out nicer.

---

## What changed in 1.0.1 — the first real footage

A 148-second clip from the mill's own "Unload point North" camera was run through the
finished product. It counted **zero**, and chasing that zero found three faults past
900 tests and eight independent reviews:

| Ticket | Fault | Why it was invisible |
|---|---|---|
| SAC-21 | A camera mounted looking **into** the bed sees no vehicle, so FS-306 derives no counting region and no session opens. | Every frame processed cleanly. Green dot, confident zero. Fixed by FS-308: the operator traces the bed once and it becomes the counting region. |
| SAC-24 | An uploaded file was analysed with default whole-frame settings, never with its own camera's calibration. | The one workflow that exists to settle a disputed count was guaranteed to disagree with the live system on any bed-mounted camera. Uploads now name their camera. |
| SAC-25 | On a host slower than real time an offline analysis shed a third of its frames and reported COMPLETED. | Shedding is a live-stream mitigation; a file can wait. Now it does. |
| SAC-26 | FS-308 supplies a region but not a *vehicle*, so an area of only bed cameras can never auto-start a session. | SAC-21's fix relocated the silent zero rather than removing it. The limitation is now stated on the Settings screen beside the Auto button. |
| SAC-31 | The export parity gate could not pass a faithful export (0.500 with an IoU of 0.994). | A gate that cannot pass is one somebody eventually turns down. Now compared in both directions with both sides filtered the same way. |

Then the branch was cloned the way an installer would clone it, and it did not run.
Three more faults, none of which any test on this repository could have seen, because
every test ran in a working tree that already had everything:

| Ticket | Fault | Why it was invisible |
|---|---|---|
| SAC-28 | `video_ts` was carried in an untyped `extra` blob, so the API returned events with no playback timestamp and the annotated player had nothing to seek to. | The response validated and the field was simply absent. Now a typed field on `CountEventOut`. |
| SAC-29 | `model.active: auto` was documented as "resolved from `model_versions.is_active`" and nothing resolved it — both workers passed the literal string `auto` to the detector. | A fresh clone started every service, reported healthy, and could not load a detector. `resolve_model_path` now tries the configured path, then the registry, then the shipped `models/` directory, and **raises** if all three fail. |
| SAC-30 | Compose mounted no model into the containers and served the dashboard from a gitignored `dist/`. | `docker compose up` on a clean clone gave a running stack with a 404 dashboard and a worker with no weights. `models/` is now mounted read-only and the frontend is built by its own Dockerfile. |

### The detector now finds sacks in this mill's footage

`training/site_dataset.py` turned the site clip into 1,553 labelled frames (assisted
labelling, reviewed by hand), and a 14-epoch fine-tune mixed with the synthetic set
shipped as `models/sack-detector-north-out-v1.onnx`. On the same clip that counted
zero, the system now counts **9**, checked three ways: every one of the nine frames
looked at, an independent detector sweep finding exactly nine carrying runs matching
within 0.4 s, and spacings of 11–32 s consistent with manual loading.

**This is not an accuracy claim.** Both checks use the same model, so they establish
that the pipeline reports what the detector sees — not that the detector sees
everything. The bring-up banner stays up, and DR-102 is still what would take it down.

Also new: `training/site_dataset.py` turns a site's own clip into a labelled dataset
(SAC-22) — the first thing on this project able to make progress against DR-101 —
and `tools/analyse_clip.py`, which drives one video through the real API end to end
and found SAC-24 and SAC-25 on its first two runs.

**The accuracy gate got stricter, not looser.** `training/evaluate.py` now requires
real footage *and* hand-checked labels before it will issue PASS. Assisted labels are
good enough to train on and not good enough to certify with.

---

## What this release is

A complete AI sack-counting system: cameras in, counts and evidence out, with a web
dashboard. Everything in the FSD is built except the four items in §5, and the whole
thing runs from one `docker compose up`.

**It ships knowing it is not yet accurate enough to trust.** The detector was trained
on synthetically generated loading scenes because no mill footage exists yet, so every
screen carries a non-dismissible banner reading *"Bring-up model — counts not
production-valid"*. That banner disappears only when a model trained on this mill's
own footage measures ≥ 0.97 precision and recall (NFR-204). Until then the system is a
working instrument being calibrated, not a source of record.

---

## What an operator gets

| Capability | Notes |
|---|---|
| Live counting per loading bay | Net / loaded / removed per truck, pushed to the browser in under 10 ms of server time. Net is the largest number on screen. |
| Automatic session lifecycle | A truck arriving and being loaded opens a session; parking alone does not. Leaving and returning within 30 minutes continues the *same* session. Trucks are labelled Vehicle 1, 2, 3… per day. |
| Multi-camera bays with failover | Several cameras may watch one bay; exactly one commits counts, so a sack seen three times is counted once. If it goes unhealthy another is promoted and the handover is recorded as an alert. |
| Seven dashboard screens | Live, camera grid, session detail, searchable history, alert review queue, uploads, settings (including a click-to-draw loading-zone editor). |
| Uploaded video analysis | Drag in a recording and the *same* counting code analyses it, and play back the annotated result with the boxes and running count drawn on the frames the count was made from. Live cameras always preempt. An upload result can never alter a live count — only a person can, through the correction form. |
| Alerts with evidence clips | Ten alert types from the FS-601 catalogue, each an incident with a start and end and a 20-second clip. |
| Manual corrections with audit trail | The AI's figure is never overwritten. Both numbers, the actor, the time and the reason are kept. |
| Crash recovery | Counts rebuilt from the durable event log; the blind window recorded, marked and alerted. |
| Vehicle photographs | The truck as it arrives and as it leaves loaded, attached to the session and never auto-expired. The cheapest evidence the system produces, and usually the first thing anyone reaches for. |
| Retention and disk protection | Clips expire at 90 days; vehicle images and uploads never auto-expire. At 95% disk, recording and uploads stop — counting never does. |

---

## Design decisions worth knowing before you install

These are the choices that will surprise someone if they are not stated.

1. **A count is never presented as more certain than it is.** Every unwatched window,
   partial evidence clip, poor camera view and unvalidated model appears next to the
   figure it affects. If the system was blind for 40 seconds during a load, the
   session says so permanently — including after a successful catch-up of a *different*
   window.

2. **The event log is the truth; the counter columns are a cache.** On restart the
   counters are recomputed from events rather than trusted, because a crash between
   the insert and the counter update leaves the cache wrong.

3. **Only the primary camera commits.** This is structural, not a rule the code
   remembers to follow: non-primary cameras get a sink that cannot write.

4. **The system never assumes zero movement in a gap** (BR-19). No NVR configured
   means gaps are marked "Unverified / Missing Video" — never silently skipped.

5. **Corrections are append-only.** There is no code path that overwrites
   `loaded_count` or `removed_count`.

6. **No authentication** (BRD C6). The network segment is the security boundary. See
   §6.

7. **Worker liveness is reported, not assumed.** Every service beats into Redis on a
   timer with a short TTL, and `GET /api/health` reports each one. A camera whose
   worker is not running is reported **OFFLINE with the banner "No worker is
   processing this camera — nothing is being counted"**, regardless of what its
   database row says. This exists because of a real defect found in review: the
   deployed stack ran an idle stub, no camera was ever decoded, and health reported
   every camera OK with green dots. A count of zero and a system that is not counting
   must never look the same.

---

## What is deliberately not built

Each is a decision with a reason, recorded in the TDD deviation register (§2.2).

| Not built | Consequence | Why |
|---|---|---|
| **NVR catch-up fetching** | A gap after a crash is marked unverified rather than recovered from the recorder. | Every recorder brand exports differently and the mill's is unknown. The seam (`FootageSource`) exists; an unconfigured NVR produces an honest unverified gap. |
| **A soak test of the live path** | The live loop (camera worker → observations → session manager → counts) is wired and its parts are individually tested, but it has never been run against real RTSP cameras for a shift. | No cameras are available to this build. `GET /api/health` reports per-service liveness precisely so a stopped worker cannot look like a running one — see "Worker liveness" below. |
| **Full-session video recording (FS-902)** | ~~Turning the recording policy On produces **no file**.~~ **Now built:** On records the session's annotated video (`camera_worker.SessionRecorder`), stored as an `ANNOTATED` asset and included in the SAC-59 archive. | Originally shipped with the policy, retention and download but no recorder — the deviation most likely to surprise someone, and what left a locally-counted live load's archive videoless while an upload's was not. The recorder now fills it; it keeps the annotated frame (the only one that reaches this path), not a separate raw stream, and stays Off by default (BRD OQ-14). |
| **Validation footage with trusted manual counts (DR-102)** | No accuracy claim about this mill can be made or defended, so the bring-up banner stays up. | Needs the mill. It is the single item blocking NFR-204, and no amount of generated data substitutes for it. |
| **FS-303's occlusion trigger** | A person standing in the truck bed can produce a possibly-wrong count with no alert covering it. | Needs a per-zone foreground model. **This is the one deviation that costs an accuracy metric** (BRD M3). |
| **Authentication** | Anyone on the network can view footage and post corrections. | BRD C6, decided at project start. Risk R-06. |

---

## Requirement verification summary

From `docs/test-exit-report.md` and `docs/acceptance-report.json`:

- **1,483 automated tests**, all passing: **1,395 backend + 88 frontend** with a MinIO
  reachable, or 1,478 without one — the five archive tests that need a real object store
  skip loudly rather than passing on a double. Plus a CI gate holding the counting engine
  at 100% branch coverage. *(1.2-pilot: 1,379. 1.1-pilot: 1,347. 1.0.1-pilot: 997.)*
- Static analysis clean: ruff, ruff-format, mypy (61 modules), TypeScript; bandit
  clean apart from one informational finding on the intentional ffmpeg subprocess.
- Traceability (`docs/traceability.md`, regenerated 19 August): **224 requirement ids**.
  BRD 1.3 adds FR-1701…FR-1703, BR-31, BR-32 and FSD 1.3 adds FS-1401…FS-1404; every one
  is covered by code and a test. Still **one** gap (FR-102, additional cameras — needs the
  mill) and 33 implemented-but-untested, both unchanged since 1.0.1.
- Writing those ids down found three more reporting faults, each fixed: NFR-206 fell
  through an FS whose only reference was a *test*; FS-1305 was named by a module and no
  test; and **FS-603 became a GAP the moment its implementation was withdrawn** — which
  reads as *work somebody should do* about work that was deliberately undone. It is now
  struck through and excluded from the audit by the same block markers the BRD's errata
  uses.
- **1.3-pilot's verification, in the absence of an independent reviewer:** three deliberate
  mutations of the new backend code — validating a detector path with `Path.is_file()`
  instead of against the catalogue, ignoring the per-camera override, removing the sidecar
  `role` guard — and three on the frontend. Each was caught by 3–4 of the new tests. The
  `is_file()` mutation is the one worth naming: it is the plausible wrong implementation,
  and it is the one that would let a COCO export be selected as a sack detector.
- `npm audit`: **0 vulnerabilities** at any severity. `pip-audit`: clean.
- Non-functional requirements: **8 met, 11 not verifiable on the build host, 0
  failed.** Each unverifiable one names why and what would settle it.
- Measured: a confirmed count reaches the publish point in **3.9 ms median / 8.8 ms
  worst** against a 1–2 second requirement.

**Not verified, and needed before this can replace manual counting:**

1. Detector accuracy on real footage (NFR-201–204). *The blocking item.*
2. Throughput with the MVP camera set on the deployment GPU (NFR-102/105).
3. LAN-only reachability, by port scan from outside the operator subnet (NFR-501).
4. Legal review of indefinite image retention (NFR-601).

---

## Upgrade / rollback

This is the first release, so there is nothing to upgrade from. For future releases:

- **Migrations** are Alembic, forward and backward. Current head `c8db2e3f4a71`
  (nine revisions; the head adds `sessions.duration_s` and `sessions.last_count_at` for
  SAC-58, backfilling the latter from `count_events` so history does not read as "this
  load never counted anything"). `alembic downgrade -1` reverses each
  cleanly. **They are not applied automatically**: `session-manager` will die on
  `column sessions.human_count does not exist` if `alembic upgrade head` is skipped.
  That is how the 18 August deploy first failed.
- **Rollback** is `docker compose down && git checkout <previous tag> && docker
  compose up -d --build`, then `alembic downgrade` to that tag's head if the newer
  release added migrations.
- **Counts are safe across a rollback** because they live in `count_events`, which no
  migration rewrites.

---

## Known issues

| Issue | Impact | Workaround |
|---|---|---|
| **The uploads screen is gone. Module M8 has no user interface at all.** | A recorded video cannot be submitted from the dashboard — only through `POST /api/uploads`. The analysis, the queue, the results and the annotated playback all still work. This is the feature reached for when somebody doubts a live count. | Post the file to the API, or restore a screen — which is a build, not a fix. |
| **Nothing on any screen says the counting model has no measured accuracy.** | The server still reports "no model has cleared NFR-204" on every live connect; no component renders it, and the detector picker that stated each model's precision and recall is gone. An operator reading this product cannot tell it is in bring-up. | Read `models/README.md` and this document. The conflict with FR-1702 is BRD **OQ-21** and needs a decision. |
| **The clip retention window is a setting nothing reads.** | Changing it on the Settings screen changes what is displayed and not what is deleted: the retention job expires each asset by the date stamped when it was written. Default is 90 days, as specified. | Do not rely on the control. Wiring it is a build (FSD FS-904). |
| **`sessions.net_count` is not the sack count for a load watched by two counting cameras** | It is that load's event total, i.e. the sum of both cameras' tallies. Every screen shows the resolved figure instead, and the live feed carries both. A client reading `net` prints roughly double. | Read `count` (the resolved figure) or `per_camera`. Never render `net` for a multi-camera load. |
| **Two counting cameras double the count in the event log by design** | Cross-camera de-duplication now happens when the figure is resolved, not when the event is committed, so `count_events` holds one row per camera per sack. Any external report built by summing `count_events` will over-count. | Sum per camera and take the highest, or read the API. |
| **The calibration editor is gone from the UI** | Loading zones and bed bands can only be set through the API, and the camera-movement check reports itself *unavailable* without a calibrated zone. | `PUT /api/cameras/{id}/calibration`. |
| **An IP Webcam phone always reports below the quality floor** | The MJPEG stream carries no frame rate, and a rate that cannot be measured is treated as below the floor rather than assumed. Every session on such a camera carries the "accuracy not warranted" badge — which is correct and is also permanent. | Expected behaviour. Use an RTSP source where a measured rate matters. |
| **A phone with a password set in the IP Webcam app cannot be used** | Capture cannot carry the credential, so the probe refuses the camera and says so. | Clear Login and Password in the app. This is the documented operational setting. |
| **`POST /api/cameras` makes the server connect to any address the caller gives it, and reports precisely how each attempt failed** | On an API with no authentication (R-06) that is also a way to learn what else is listening on the subnet. The behaviour is deliberate and it is what makes a blank phone screen diagnosable. | R-06's written acceptance and the firewall are the controls. See `GATES.md` and `docs/security-verdict.md`. |
| **Seven new FSD ids (FS-106, FS-406, FS-505, FS-506, FS-708, FS-709, FS-710) report as gaps in the traceability matrix** | Each is implemented and tested; no module has been *annotated* to it yet, because the ids did not exist when the code was written. The matrix's gap count went from 1 to 15 for this reason and **not** because 14 things are unbuilt. | Seven one-line docstring additions, listed in `GATES.md`. Regenerate the matrix afterwards. |
| **`docs/traceability.md` is generated from the backend branch, which does not contain the frontend rebuild** | It still shows FS-1403 and NFR-206 covered by frontend files the shipped dashboard deletes. On a merged tree they are a GAP and a GAP, and FS-801 falls to UNTESTED. | Re-run `python3 tools/traceability.py --write` on the merged tree before the gate reads it (`--markdown`, the flag this row named until SAC-141 on 7 September 2026, now prints to stdout and writes nothing). The merged figures are in `GATES.md`. |
| The retry queue for failed event writes is in-process and not durable | A worker killed while the database is down loses the queued counts. The loss is reported (`retries_dropped`) and raises a SYSTEM alert — it is visible, not silent. | Keep the database available; investigate any SYSTEM alert naming dropped retries. |
| Camera-movement detection needs a calibrated loading zone leaving ≥ 16 static grid cells | With no calibration the check reports itself *unavailable* rather than "unmoved". | Calibrate every camera before relying on movement detection. |
| POOR_VIEW cannot distinguish a covered lens from a dark night | The period is correct; the diagnosis is ambiguous. | Read the snapshot attached to the alert. |
| `alembic` must run before the first API start | The compose file orders this, but a manual start out of order fails on missing tables. | Use the documented `docker compose up` sequence. |
| A presence count (people / vehicles / animals) is a function of the analysed frame rate | Below ~1 fps whole individuals are missed silently rather than the number degrading. NFR-205 is **not met**: the rate is shown, no floor is enforced. | Read the analysed rate beside the count; treat a presence count below 1 fps as a lower bound. |
| One person seen by two cameras counts twice, and a person re-acquired under a new track id counts twice | Presence counts over-report where views overlap or tracking is broken. Stated in BR-26; not a defect being hidden. | Assign one camera per bay for presence counting until cross-camera re-identification exists. |
| Every animal detection observed on pilot footage so far has been false | The animal counter is the least trustworthy of the four. The 0.65 floor excludes what was actually observed, but nothing validates it. | Leave the Animal box unticked unless animals are a real concern on site. |
| Four dashboard screens — Live, Grid, History, Alerts — were deleted at the product owner's request on 17 August | FS-702, FS-704 and FS-1103 have **no user interface**; the data and the API routes remain. The requirements were not withdrawn, their UI was. | Restoring any of them is a build, not a fix. The REST endpoints serve the data meanwhile. |
| **Live-session recording still writes no file.** The per-camera recording policy is stored and nothing consumes it. | A live load's SAC-59 archive therefore contains its counts and event log and **no video**. The archive's own README says so in as many words rather than leaving an empty folder. | Upload sessions do carry video. Recording live sessions is a build, not a fix. |
| A session archive must be created before it can be downloaded | `GET …/archive.zip` is a 404 until `POST …/archive` has run. This is deliberate — a download that built the archive on demand would succeed on a stack whose object store had never worked. | Press **Store in object storage** on the session page first. |
| MinIO's root credentials are the only control in front of the session video | This stack has no authentication of its own (R-06), and the store publishes ports 9000/9001. | Set `MINIO_ACCESS_KEY`/`MINIO_SECRET_KEY` to real values and keep the ports inside the operator subnet. Compose refuses to start without them rather than defaulting. |
| **The default detector undercounts by about 25% on footage of a camera nobody has labelled.** Measured against a hand tally: 6 counted where 8 were loaded, 5 of the 6 correct. | Totals from an unlabelled camera read low. One in eight sacks is missed and about one in six counts is spurious. | Treat the figure as approximate until the model is trained on that camera's own frames. `training/site_dataset.py` builds the labels with one yes/no per carrying event. |
| **Cropping letterbox bars off an uploaded phone video makes the default model much worse, not better** | Measured 40+ counts against a true 8. More resolution on the sacks is also more resolution on the white roof sheet and the already-loaded stack, which this model cannot tell from a carried sack. | Upload the video as it is. Do not pre-crop it. |
| **The accuracy figure above is not a signed-off one** | The clip came without a tally, so the eight sacks were counted from sampled frames rather than written down by somebody watching — and one point in the window gained sacks with no carry visible, so the true figure may be 9 or 10. | Still needs a person at the mill counting one load and writing the number down. |
| **The detector every camera runs by default has no measured precision or recall.** Its own evaluation file says so: *"No precision, no recall, no ground truth."* | Counts are produced by an unmeasured model. On this site's footage it puts 82% of its detections on the static wall of stored sacks, 76% of them recurring in the same place. Nothing about the numbers it produces is validated. | Select `sack-detector-north-out-v1` on the camera it was trained on (Cameras → Detection model). It is measured — 0.685/0.676 — which is short of NFR-204's floor but is the only sack model here with any figures at all. **Do not set it on a camera it was not trained on.** |
| A camera keeps running the general default until somebody chooses otherwise | SAC-61 shipped the choice, not a change of default: nothing was switched on the operator's behalf. A site whose camera has its own model is being counted by the wrong one until the selection is made. | One dropdown per camera on the Cameras screen. |
| Changing a camera's detector needs that camera's worker to restart | The model is loaded once at worker start, so the new one is not counting until then. Stated on the control. | Restart the camera worker, or wait for its next supervisor cycle. |
| No GPU is allocatable on the current Azure subscription | 16 vCPU of CPU inference is the ceiling: ~2.1 fps with both models running. | Request GPU quota, or accept the rate — and read the NFR-205 row above about what a low rate costs. |
| `docker compose build api` rebuilds one image, not four | Three workers kept running old code after a deploy that looked successful. | Name every service on a rebuild: `api session-manager camera-worker upload-worker`, and the `frontend` image separately. |

---

## Handover checklist for G7

- [ ] R-06 (no authentication) accepted in writing by a named person.
- [ ] Port scan from outside the operator subnet confirms 8080 and 5432 unreachable.
- [ ] Legal review of NFR-601 complete; image retention policy decided.
- [ ] `ops/backup.sh` scheduled and a restore rehearsed.
- [ ] Every camera calibrated (loading zone + bed band) and a Primary assigned per bay.
- [ ] Recording policy per camera set deliberately — **remembering that On currently
      produces no file**.
- [ ] A pilot plan exists for collecting labelled footage, since that is the only
      thing blocking NFR-204.
- [ ] Per camera, the category selection set deliberately — remembering that the Animal
      counter has produced only false positives on the footage seen so far.
- [ ] The analysed frame rate on the deployed hardware measured with the categories that
      will actually be ticked, and read against the NFR-205 table. A presence count taken
      below ~1 fps is a lower bound, not a count.
- [ ] NSG restricted: 1935 to the publishing phone's address, 80 to the operator subnet.
      Both are open to the internet as this is written, which is R-06 in the concrete.
- [ ] Ports 8080 and 5432 confirmed unreachable from outside — this is the port-scan item
      above, and it has not been done on the deployed VM.
- [ ] **G1 re-approved for BRD/FSD 1.1, 1.2, 1.3 and 1.4** — four unsigned baselines, one of
      which withdrew a requirement and one of which (1.4) contradicted a design-baseline
      counting rule.
- [ ] **OQ-21 decided:** does FR-1702 hold (a detector is never chosen blind) or does the
      instruction hold (the UI shows no model, accuracy or bring-up warning)? Until it is
      answered, nothing on any screen tells an operator the counts are not production-valid.
- [ ] Per loading point, decided deliberately which cameras have `counts_sacks` set —
      remembering that two counting cameras change what `sessions.net_count` means and that
      one counting camera gets no cross-check.
- [ ] Retention window set with the knowledge that **nothing reads it yet**.
- [ ] The traceability matrix regenerated on the merged tree, and its 15-to-17 gaps read
      against the explanation in `GATES.md` rather than as a list of unbuilt work.
