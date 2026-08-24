# SAC-13 — targeted verification pass

**Performed 23 August 2026. Cited since 15 August 2026.**

`GATES.md` and [`SAC-13-decision-memo.md`](SAC-13-decision-memo.md) have both stated since
15 August that this pass was performed, and both linked to this filename. **This file did not
exist.** It was never committed to any branch:

```
$ git log --all --oneline -- '*SAC-13-verification*'
(no output)
```

That matters more than a broken link, because of what the memo asked of the human gate.
SAC-13 hit the three-round review cap, and the memo asks a person to approve **on the
explicit basis that the post-round-3 fixes never got an adversarial review round**, offering
two things done instead. One of the two had not been done. The gate was asked to weigh a
mitigation that did not exist, and nothing surfaced that for eight days — it was found by a
link-resolution sweep of the committed tree (SAC-86), not by anybody reading either document.

**This file is the pass, performed now, against the code as it stands today rather than as it
stood at SAC-13.** The record above is left as it is rather than tidied: the gate history is
the thing being repaired, and a file quietly added so the two documents read as though it had
always been there would repeat the original fault in a more durable form.

## What this pass is, and is not

It checks each of the four post-round-3 fixes **against the specific claim its commit made**.
It is not a review round and does not hunt for new defects. Where a check turned one up it is
reported rather than dropped.

### How much of it executes production code

**Round 1 of this file said "every check is by execution". One check in twenty-five was.**
An independent review counted: 1 executing, 18 reading source text with a regex, 4 asserting
a constant, 2 incapable of failing at all — while five behaviour-breaking mutations survived
at exit 0. That was the same false claim the pass exists to correct, one level up, and it is
why this section now exists instead of that sentence.

Every test in
[`backend/tests/test_sac13_verification.py`](../../../backend/tests/test_sac13_verification.py)
opens its docstring with what it actually is, and the file asserts the tally against itself so
this table and the code cannot drift apart:

| Tag | What it means | Functions |
|---|---|---|
| `EXECUTES` | calls production code and asserts on what it did | **12** |
| `INSPECTS` | reads production source as an AST | 11 |
| `CONSTANT` | asserts a production constant; guards a fixture, proves no behaviour | 3 |
| `SCANNER` | exercises this file's own scanner against synthetic source | 1 |
| `GATE` | refuses to report success when the executing half was skipped | 1 |
| `SELFCHECK` | asserts this tally | 1 |

Per fix, counting functions:

| Fix | EXECUTES | Inspection / constant | What the inspecting part cannot tell you |
|---|---|---|---|
| 1 | 4 | 2 | that a byte reaches a **browser** — see the blocked capability below |
| 2 | 3 | 6 | that a literal the scanner found at a call site is *reached* at run time |
| 3 | 3 | 3 | that a cited FS id is a rule the code obeys |
| 4 | 2 | 4 | nothing further — all three readers are executed |

**The declared count was wrong in both rounds, in opposite directions, and the second error is
the instructive one.** Round 1 declared 10 executing tests against 1. Round 2 lowered the
declaration to 8 — the honest-looking direction — but 8 was simply what the file's own counter
*counted*, and that counter walked `ast.FunctionDef` alone. An `async def` test is an
`ast.AsyncFunctionDef`, so the two relay tests were invisible to it: the only tests that can
fail when the relay reads a key nobody writes were missing from the tally, and the correction
to 8 reconciled the prose with a blind count rather than with the file. Ten were there; two
have been added in this round; the walker now sees both node types and the self-check fails if
it ever stops seeing async tests again.

Each fix was then **mutation-tested**: break the fix, confirm a *named* test fails, restore
from an in-memory copy. Mutations are listed per fix below with the test that killed each.

## Result

| | Fix | Verdict |
|---|---|---|
| 1 | The live view could never display a frame | **HOLDS** — by execution, to the Redis boundary |
| 2 | Catalogue codes had no producer | **HOLDS FOR THREE — three of the ten codes still have none** |
| 3 | FS-404 was written, tested, and never called from production | **HOLDS** — by execution, on both paths |
| 4 | An unwatched gap was invisible to every reader | **HOLDS** — by execution, all three readers |

`backend/tests/test_sac13_verification.py`: **40 passed**, exit 0, against a private postgres
and a private Redis. **12 behaviour mutations, 12 killed**, each by a named test that runs
production code. Measured on `sac86-verification`.

The same file run with `REDIS_URL` pointed at a dead port: **1 failed, 35 passed, 4 skipped,
exit 1** — the `GATE` test refusing to let a run report success with its executing half
skipped. See *The pass refuses to grade itself green* below.

---

## Fix 1 — the live view could never display a frame

**The claim.** The worker wrote a Redis *key*; the relay subscribed to a *channel* of the same
name. Zero bytes reached the browser, under a green status dot, for the product's entire
lifetime to that point.

**Verdict: HOLDS.** A byte written by the worker's own `LiveReporter._publish_frame` comes
back out of the relay's own `mjpeg_stream`. Two different production functions, neither
standing in for the other. Checked against a real Redis; the tests **skip** rather than pass
if no server is reachable, because a fake shared by both halves would agree on the wrong name
and report green.

**What round 1 got wrong here, and it is the whole point of the fix.** Its test for this
called `redis_client.set(...)` and then `redis_client.get(...)` *itself* — one function
standing in for both halves — so the right answer and the wrong answer were the same value.
Pointing the relay at `frames_key(cid) + ":v2"` survived it at exit 0. That mutation is the
SAC-13 defect exactly: the reader looks somewhere the writer does not write, and the operator
sees zero bytes under a green dot.

| Mutation | Killed by | Exit |
|---|---|---|
| relay reads `frames_key(cid) + ":v2"` | `test_a_frame_the_worker_published_comes_back_out_of_the_relay` | 1 |
| worker writes to a hand-written `f"frames:{id}:v2"` | same, plus both `INSPECTS` key checks and the TTL test | 1 |
| worker writes the frame with no TTL | `test_the_key_expires_so_a_stopped_worker_cannot_look_alive` | 1 |
| relay caches its first read and never re-reads the key | `test_the_relay_keeps_following_the_key_after_the_first_frame` | 1 |

The TTL is not housekeeping: without it a stopped worker's last frame sits in Redis for ever
and the live view shows the past as though it were now.

**Two weaknesses found inside this pass, both by mutating it rather than by reading it.**

* The TTL check's first version wrote *its own* key with `ex=10` and asserted the TTL on it —
  a property of its own fixture. Removing `ex=10` from the worker survived at exit 0. It calls
  the worker's real method now.
* The fourth mutation above, added in this round, **survived the first version of the test
  written to catch it.** That test published both frames before starting the relay and read
  one part, so the first read was already the newest and a relay that cached it passed. The
  docstring claimed a property the test could not lose. It drives the relay's loop now —
  publish, take a part, publish a different frame, take the next part — and the mutation dies.

---

## Fix 2 — catalogue codes with no producer

**The claim.** Uncertainty alerts existed only in memory. Six of the ten FS-601 codes had no
producer, so BRD metric M3 — flagged-error coverage — was zero by construction for those.

**Verdict: HOLDS FOR THREE. Three of the ten codes still have no producer:
`BELOW_FLOOR`, `CAMERA_OFFLINE`, `POOR_VIEW`.**

**This is not a new finding, and round 1 of this pass presented it as one.** All three are
already recorded in [`SAC-15-round-1.md`](SAC-15-round-1.md) — its producer census lists five
codes with "**nothing**" against them (lines 50–57; `BELOW_FLOOR` at :57). SAC-13 gave two of
those five a producer (`UNCERTAIN_CROSSING`, `UNCERTAIN_EXIT`). These are the three it did
not. What this pass adds is that they are still unproduced today and that the live-only
consequence below is measured rather than assumed.

**Round 1 named `BELOW_FLOOR` alone, and the reason it missed the other two is a defect in its
own scanner.** It called *any lexical occurrence* of a code a producer. So a `Literal[...]`
annotation and a dict key put `POOR_VIEW` and `CAMERA_OFFLINE` on the produced side of the
verdict, inflating it by two — and, in the other direction, a bare comment
`# note: "BELOW_FLOOR" ...` in any production module made the finding-test **fail** with
*"BELOW_FLOOR now has a producer — good. Delete this test"*: a false positive whose message
instructs a maintainer to delete a live finding.

A producer is now defined and enforced as **a call that ends in a row in the `alerts` table**:
an AST walk for a catalogue code passed as a literal argument to one of the six row-writing
sinks (`open_alert`, `raise_uncertainty`, `raise_alert`, `Alert`, `FsmAlert`, `SessionAlert`,
plus `sessions._alert` qualified by module). Verified by mutation, in both directions:

| Probe added to a production module | Counted as a producer? | Exit |
|---|---|---|
| a bare comment naming `"BELOW_FLOOR"` | no — correctly ignored | 0 |
| `Literal["BELOW_FLOOR", "POOR_VIEW"]` | no — correctly ignored | 0 |
| `alert_service.open_alert("BELOW_FLOOR", ...)` | **yes** — finding-test fails, naming the module | 1 |

The third probe matters as much as the first two: a scanner that matched nothing would report
every code as unproduced, which reads as a catastrophe and is really a broken test.

**What the three unproduced codes mean, stated no more strongly than the code supports.**

* **`BELOW_FLOOR`.** The *condition* is implemented and an operator watching at the time sees
  it: `cameras.below_floor` is a real column and both `api/routers/system.py` and
  `vision/health.py` turn it into `BANNER_BELOW_FLOOR` on the live banner list. Run for real
  against a real `cameras` row, the banner appears. What does not exist is the alert **row**,
  so the condition is **live-only**: never in the Alerts queue, never in history, and an
  operator asking afterwards *"why was the count unreliable at 14:00?"* finds nothing. The
  code literal `"BELOW_FLOOR"` occurs exactly once under `backend/app` — the catalogue entry
  at `app/services/alerts.py:92`. (`BANNER_BELOW_FLOOR` is a different constant carrying the
  banner *sentence*, and it is the live path above.)
  **What this is not.** `docs/fsd.md:241` specifies `BELOW_FLOOR` as an "Orange **badge**"
  with Evidence "—", which is what the code does. So this is not a specification the code
  fails to meet, and an earlier draft of this section put it too strongly. The finding is
  narrower and still real: FS-602 says "the alert record persists" after a banner clears, and
  for this code there is no record to persist.
* **`CAMERA_OFFLINE` and `POOR_VIEW`.** `LiveReporter.on_alert` is the live worker's whole
  alert sink, and run for real with both codes what changes is `cameras.status` — the `alerts`
  table stays empty. `vision/pipeline.py:674` builds `PipelineAlert(code="CAMERA_OFFLINE")`,
  which goes onto `PipelineResult.system_alerts`, and nothing in the tree drains
  `system_alerts` into a row; a test asserts that exclusion rather than assuming it, and fails
  if a drain appears. Their other occurrences are `Literal[...]` annotations, the
  `STATUS_FROM_ALERT` dict, and readers comparing `camera.status`.

All three are asserted **in the failing direction** — the tests state that these codes have no
producer. The day somebody wires one, the test fails and has to be moved into the parity list.
A finding that silently starts passing teaches nobody anything.

| Mutation | Killed by | Exit |
|---|---|---|
| the live worker stops assigning `pipeline.on_uncertainty` | `test_the_live_worker_wires_the_uncertainty_callback` | 1 |

**What is inspection here, and it is most of this section.** Executed: the upload path's
in-memory-to-row drain (`UploadRunner._flag_uncertainties`, real `AlertService`, real rows),
the two condition codes reaching `cameras.status` and no further, and the `BELOW_FLOOR`
banner. **Not executed:** that each of the seven producing literals is *reached* at run time,
and the live worker's own `on_uncertainty` closure, which is built inside `build_pipeline`
behind a real detector. Its existence is checked as an AST assignment, which is a wire, not a
current.

---

## Fix 3 — FS-404 was written, tested, and never called from production

**The claim.** A sack already on the truck was counted as a load. FS-404 had been written,
tested, and never called from production.

**Verdict: HOLDS.** Both paths reach the rule, and both are run:

* **Live.** The real `FrameHandler.__call__` — the worker's per-frame callback — driven across
  the session-assignment transition that is the only moment it can adopt, with a real
  `CountingFsm` behind it and a real session row in front of it. The sack becomes a ghost
  (contribution zero) *and* `preexisting_sacks` is set on the session.
* **Upload.** The real `build_pipeline_factory` assembles a real `CameraPipeline`, which adopts
  through its own `_maybe_adopt_preexisting` and sets the badge through the real
  `_preexisting_badge` closure on a real session row. Only the detector is stood in for,
  because resolving one loads model weights.

**Round 1 checked this fix with three substring searches for the string `FS-404`, and every
occurrence of `FS-404` in all three modules is inside a comment or a docstring.** So deleting
the only live call site (`camera_worker.py:1061`) survived at exit 0, and so did switching the
upload path's adoption off. A fourth check globbed `backend/tests/test_*.py` for `FS-404`
while its own file contained `FS-404` eight times: it matched itself and could not fail. It
excludes itself now, and stripping `FS-404` from the four other test files that name it makes
it fail.

| Mutation | Killed by | Exit |
|---|---|---|
| delete the only live `_adopt_preexisting` call site (`camera_worker.py:1061`) | `test_the_live_worker_adopts_the_cargo_already_on_the_bed_when_a_session_opens` | 1 |
| `adopt_preexisting_on_start=False` on the upload path | `test_the_pipeline_the_upload_worker_builds_adopts_the_standing_load` (and the AST check) | 1 |
| the flag is passed and **not obeyed** (`_maybe_adopt_preexisting` skips `source_tag == "UPLOAD"`) | the two executing tests — **the AST check passes** | 1 |

The third mutation is why the second needed an executing test. `adopt_preexisting_on_start`
had been verified by reading the AST for the literal `True`, and an AST read cannot tell a
flag that is *passed* from a flag that is *obeyed*.

**Still inspection, and named as such:** that the three production modules *cite* FS-404. That
is a reference, not behaviour. It is kept because `tools/traceability.py --check` measures
exactly this and an id with no reference is a definite gap — but presenting three checks of
that shape as a verdict of HOLDS, which round 1 did, is what made this fix's verdict the
weakest of the four.

---

## Fix 4 — an unwatched gap was invisible to every reader

**The claim.** Gaps were written `PENDING`; only an opt-in worker that is off by default
promoted them to `UNVERIFIED`; every reader tested for `UNVERIFIED`. So on a default install
*no* gap satisfied any reader — no red flag in History, no `MISSING_VIDEO` in the FS-604
review queue, `gap_total_seconds` returning 0.0 — while Session detail displayed the very same
gap as an interruption.

**Verdict: HOLDS.** A real gap row in a real database is put through all three production
readers — `recovery.session_is_unverified`, `recovery.gap_total_seconds`,
`sessions._unverified_sessions` — in **both** states that mean "nobody has looked", and in
`RECOVERED` for the other direction. There is one `NOT_VERIFIED = (GAP_PENDING,
GAP_UNVERIFIED)`; every reader imports it rather than copying it. BR-19 says never assume zero
movement in a gap, and *"we have not looked yet"* is not a verification, so `PENDING` belongs
in that set.

`catch_up_gap` is correctly exempt: it selects `PENDING` as its **work queue**, which is the
opposite of a reader asking whether anybody has looked. **Round 1 exempted it by skipping any
source line containing the word `PENDING`** — while its own docstring named `== "PENDING"` as
"the same mistake mirrored". A guard that exempts the case it describes is a dead guard, and
`== "PENDING"` walked straight through it. Exemption is by function name now.

| Mutation | Killed by | Exit |
|---|---|---|
| `session_is_unverified` narrows to `.in_(("UNVERIFIED",))` | `test_every_reader_flags_a_gap_nobody_watched[PENDING]` (and the AST check) | 1 |
| `gap_total_seconds` compares `Gap.status == "PENDING"` | `test_every_reader_flags_a_gap_nobody_watched[UNVERIFIED]` (and the AST check) | 1 |
| `PENDING` drops out of `NOT_VERIFIED` | `test_every_reader_flags_a_gap_nobody_watched[PENDING]` | 1 |
| `RECOVERED` joins `NOT_VERIFIED` | `test_no_reader_flags_a_recovered_gap` | 1 |

The last matters as much as the first three: a set that excludes nothing is not a filter, and
every gap would carry the red mark for ever.

---

## The pass refuses to grade itself green

Round 1 recorded its verdicts by exit code, and **an exit code cannot tell `25 passed` from
`22 passed, 3 skipped`.** On a host with no Redis the pass reported success having executed
none of Fix 1, and the document said "every check is by execution".

A `GATE` test now fails, loudly, when the services this pass executes against are absent:

```
$ REDIS_URL=redis://127.0.0.1:1/0 pytest tests/test_sac13_verification.py
E  Failed: REFUSING TO RECORD A VERDICT. The executing half of this pass cannot run here,
   so a passing exit code would mean nothing: no Redis at redis://127.0.0.1:1/0 ...
1 failed, 35 passed, 4 skipped   exit 1
```

`SAC13_INSPECTION_ONLY=1` is the acknowledged escape hatch: it turns that failure into a skip
whose reason names what was *not* checked, **and raises an `InspectionOnlyWarning` carrying the
same text** (`35 passed, 5 skipped, 1 warning`, exit 0):

```
InspectionOnlyWarning: SAC-13 VERIFICATION PASS: INSPECTION ONLY (SAC13_INSPECTION_ONLY=1).
The executing half did not run: ... NO VERDICT MAY BE RECORDED FROM IT.
```

What it cannot do is stay silent — and round 3 found that under the `-q` invocation documented
here it *was* silent, because pytest prints skip reasons only with `-rs` or `-v`. The only
visible difference an opt-out run made was one more `s` in the progress line. An escape hatch
whose whole purpose is to be noticed has to be noticed at the verbosity people actually use, so
it is a warning as well as a skip; the warnings summary prints under `-q`. `-W error::tests.test_sac13_verification.InspectionOnlyWarning` turns it back into a failure for CI.

The **four** Redis-dependent tests still skip individually with their own reason — that
`Connection refused` is the fixture being honest, and is not the same signature as a database
that has gone away mid-run. Round 3 counted them: three `async def` relay tests
(`..._comes_back_out_of_the_relay`, `..._for_a_camera_that_never_published`,
`..._after_the_first_frame`) and one sync (`test_the_key_expires_so_a_stopped_worker_cannot_look_alive`) — four, not the three this document claimed, and the `ssss` in the progress line
is the count.

## What this pass did not do

* **`BLOCKED CAPABILITY: browser.`** Fix 1 is verified to the Redis boundary and through the
  relay's own multipart framing. It is **not** verified as pixels in a browser. That last hop
  is not covered here and this pass does not claim it.
* **`BLOCKED CAPABILITY: the pilot deployment.`** Everything here is measured on a private
  postgres and a private Redis. Whether the pilot exhibits the same behaviour is a separate
  question, and SAC-90 records that it is behind.
* **Not executed, and therefore not verified by this pass:**
  * the live worker's `on_uncertainty` closure (built behind a real detector);
  * that each of the seven producing code literals is *reached* at run time, rather than
    present at a call site;
  * that the three modules citing `FS-404` obey it — the citation is a reference only;
  * the negative half of the no-producer finding across *every* code path: proving a negative
    exhaustively is not something this pass does. It is an AST scan of `backend/app` plus one
    executing check on the live alert sink.
* **It is still not a review round.** The memo's central caution stands unchanged: **the four
  post-round-3 fixes have never had an adversarial review round.** This pass checks each
  against its own claim. It does not look for what nobody thought to claim.

## What came out of it

* **`BELOW_FLOOR`, `CAMERA_OFFLINE` and `POOR_VIEW` have no producer** — already recorded in
  `SAC-15-round-1.md:50-57`, still true, and now measured rather than grepped. Worth a ticket;
  not worth presenting as new.
* **What the tags are, and what they are not.** Nothing in the repository verifies that a test
  tagged `EXECUTES` actually executes production code. The `SELFCHECK` asserts that the *tally*
  matches `DECLARED_TAGS`; it cannot read a docstring and tell whether the word is true. Round 3
  measured it instead, by per-test coverage arcs: **all 12 `EXECUTES` tests execute production
  code (9–1111 arcs each) and all 11 `INSPECTS` tests execute none.** So the tags are honest **as
  measured on 2026-08-23, by coverage, in the round-3 review** — not self-enforcing. Pinning it
  cheaply was considered and rejected: an in-file assertion would have to run each test under its
  own coverage tracer from inside the suite, which is a second test runner, far more machinery
  than the claim is worth. If it matters later, the right shape is a CI step that runs
  `pytest --cov` per test id and diffs arcs against the tag, not an assertion in this file.
* **Fix 3's executing tests drive production through `_JustEnough` duck-types.** Two of them
  build a minimal stand-in carrying only the attributes the method under test touches, rather
  than a real collaborator. That keeps the tests runnable without a detector, and it is why they
  execute production code at all — but it is brittle in a specific way: if production starts
  reading a *new* attribute, the test fails with `AttributeError` on the stub instead of with the
  domain assertion it was written to make. Safe (it fails, it does not silently pass) but the
  failure text will point at the fixture rather than at the behaviour. Worth knowing before
  reading one of those tracebacks.
* **Four weaknesses inside this pass**, all four found by mutating it rather than by reading
  it: a test that asserted a property of its own fixture; a mutation too weak to remove what
  it aimed at; a guard that exempted the exact case its own docstring named; and a self-check
  whose AST walk could not see `async def` tests, which is how a declared count of 8 came to
  look correct. Recorded rather than quietly corrected, because the pass's value depends on
  its checks being able to fail.
* **Two more, from round 3, and the first is the same blindness one layer down.** The Fix 4
  narrowing guard (`test_no_reader_narrows_gap_status_to_a_single_state`) still walked
  `ast.FunctionDef` alone after the tally was fixed. Proven: a planted **`async def`** gap reader
  narrowing `Gap.status == "UNVERIFIED"` gave **40 passed, exit 0**; the identical function
  written `def` gave exit 1. Every reader in the tree is sync, so no verdict recorded here was
  ever false — it was a latent hole, one keyword wide. Fixed, and generalised: the `SELFCHECK`
  now walks this file for **any** `isinstance(..., ast.FunctionDef)` that omits
  `ast.AsyncFunctionDef` and fails on it, because the lesson is not the instance — **an AST check
  that enumerates node types is blind to the ones it forgot**, and reviewing for that does not
  scale.
* **`GAP_READERS` and `NOT_ROW_SINKS` were declared and read by nothing** — coverage stated in
  prose with no assertion behind it, which is the defect class this whole pass exists to find,
  committed by the pass itself. `NOT_ROW_SINKS` also cited a test name that did not exist
  (`..._into_a_row` for the real `..._into_an_alert_row`). Both are now asserted: the narrowing
  guard requires the set of functions actually reading `Gap.status`, minus the work queues, to
  equal `GAP_READERS`, so a fourth reader fails until it is listed and executed; and
  `test_nothing_turns_system_alerts_into_an_alert_row` requires every `NOT_ROW_SINKS` emitter to
  still exist in the tree and to still be absent from both sink tables.
