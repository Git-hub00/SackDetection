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
reported rather than dropped, and **one of the four did**.

Every check is by **execution**, because all four fixes share one shape — *code that existed,
was tested, and was not reached by the production path* — and a test that passes on an
unreached path is indistinguishable from the defect it replaced. Each check was then
**mutation-tested**: break the fix, confirm a named test fails by exit code, restore.

The pass lives in [`backend/tests/test_sac13_verification.py`](../../../backend/tests/test_sac13_verification.py)
so it runs on every future change rather than being a one-off transcript.

## Result

| | Fix | Verdict |
|---|---|---|
| 1 | The live view could never display a frame | **HOLDS** |
| 2 | Six of the ten FS-601 catalogue codes had no producer | **HOLDS FOR FIVE — one code still has none** |
| 3 | FS-404 was written, tested, and never called from production | **HOLDS** |
| 4 | An unwatched gap was invisible to every reader | **HOLDS** |

`backend/tests/test_sac13_verification.py`: **25 passed**, exit 0. Ten mutations, **ten
killed** by exit code. Measured against a private postgres and a private Redis, on
`origin/main` at `2d96fc7`.

---

## Fix 1 — the live view could never display a frame

**The claim.** The worker wrote a Redis *key*; the relay subscribed to a *channel* of the same
name. Zero bytes reached the browser, under a green status dot, for the product's entire
lifetime to that point.

**Verdict: HOLDS.** Both halves now derive the key from one function, `redisbus.frames_key`,
and a byte written through the worker's own `_publish_frame` comes back out of the relay's own
`get`. Checked against a real Redis; the tests **skip** rather than pass if no server is
reachable, because a fake shared by both halves would agree on the wrong name and report
green.

**A weakness in this pass, found by mutating it.** The TTL check's first version wrote *its
own* key with `ex=10` and then asserted the TTL on it — a property of its own fixture.
Removing `ex=10` from the worker survived that at exit 0. It now calls the worker's real
method, bound to a stand-in carrying only the three attributes that method reads. Recorded
because it is the same defect class the pass exists to detect, reproduced inside the pass
itself on the first attempt.

| Mutation | Verdict | Exit |
|---|---|---|
| relay reads a hand-written key instead of `frames_key` | KILLED | 1 |
| worker writes to a hand-written key | KILLED | 1 |
| worker writes the frame with no TTL | KILLED | 1 |

The TTL is not housekeeping: without it a stopped worker's last frame sits in Redis for ever
and the live view shows the past as though it were now.

---

## Fix 2 — six of the ten catalogue codes had no producer

**The claim.** Uncertainty alerts existed only in memory. Six of the ten FS-601 codes had no
producer, so BRD metric M3 — flagged-error coverage — was zero by construction.

**Verdict: HOLDS FOR FIVE. `BELOW_FLOOR` still has no producer.**

Nine of the ten codes are written by at least one module under `backend/app`. The tenth,
`BELOW_FLOOR`, is named by no production module at all — no `alerts` row is ever written with
it.

**It is not simply an oversight, and the distinction is the finding.** The *condition* is
implemented: `cameras.below_floor` is a boolean column, and `api/routers/system.py` turns it
into `BANNER_BELOW_FLOOR` on the live banner list. An operator watching at the time sees it.
What does not exist is the alert **row**. So the condition is **live-only**: it never enters
the Alerts queue and never enters history, and an operator asking afterwards *"why was the
count unreliable at 14:00?"* finds nothing. For that class of error, M3 is still zero.

Also checked, because it was the shape of the original defect: three uncertainty codes are
produced from the **live** path (`camera_worker.py`, `counting_fsm.py`, `sessions.py`) and not
only from `upload_alerts.py`. A code produced only for uploaded video is produced only for the
diagnostic tool, not for the product a mill's counts come from.

The `BELOW_FLOOR` finding is asserted **in the failing direction** — a test states that it has
no producer. The day somebody wires it, that test fails and has to be converted into an
ordinary parity case. A finding that silently starts passing teaches nobody anything.

| Mutation | Verdict | Exit |
|---|---|---|
| add a catalogue code with no producer | KILLED | 1 |

---

## Fix 3 — FS-404 was written, tested, and never called from production

**The claim.** A sack already on the truck was counted as a load. FS-404 had been written,
tested, and never called from production.

**Verdict: HOLDS.** The rule lives in `services/sessions.py`, and both the live path
(`vision/camera_worker.py`) and the upload path (`services/upload_worker_main.py`) reach it.
The live half is the one that was missing.

| Mutation | Verdict | Exit |
|---|---|---|
| live worker stops citing FS-404 (every occurrence) | KILLED | 1 |

**A note on the strength of this check, and it is the weakest of the four.** What is asserted
is that the production modules *cite* FS-404 — which is a reference, not proof of behaviour.
The behavioural coverage lives in the FS-404 tests themselves; this pass checks the property
that failed before, namely that a production module reaches the rule at all.

**A mutation of my own that I got wrong first.** Replacing only the *first* occurrence of
`FS-404` in the worker survived, because the file cites it several times. The mutation was too
weak, not the test — and a mutation that fails to remove the thing it is aiming at reports a
false survivor, which is as misleading as a test that cannot fail. Re-run with a global
replace, it dies.

---

## Fix 4 — an unwatched gap was invisible to every reader

**The claim.** Gaps were written `PENDING`; only an opt-in worker that is off by default
promoted them to `UNVERIFIED`; every reader tested for `UNVERIFIED`. So on a default install
*no* gap satisfied any reader — no red flag in History, no `MISSING_VIDEO` in the FS-604
review queue, `gap_total_seconds` returning 0.0 — while Session detail displayed the very same
gap as an interruption.

**Verdict: HOLDS.** There is one `NOT_VERIFIED = (GAP_PENDING, GAP_UNVERIFIED)` in
`services/recovery.py`; every reader imports it rather than copying it; and no reader compares
`Gap.status` to a single literal. BR-19 says never assume zero movement in a gap, and *"we
have not looked yet"* is not a verification, so `PENDING` belongs in that set.

Writers are correctly exempt — assigning `gap.status = "UNVERIFIED"` is how the value gets
there — and so is `catch_up_gap` selecting `status == "PENDING"` as its work queue: it wants
that one state specifically, which is the opposite of a reader asking whether anybody has
looked.

| Mutation | Verdict | Exit |
|---|---|---|
| a reader goes back to `== "UNVERIFIED"` | KILLED | 1 |
| `PENDING` drops out of the set | KILLED | 1 |
| `RECOVERED` joins the set | KILLED | 1 |

The third matters as much as the first two: a set that excludes nothing is not a filter, and
every gap would carry the red mark for ever.

---

## What this pass did not do

* **`BLOCKED CAPABILITY: browser.`** Fix 1 is verified to the Redis boundary — a byte written
  by the worker's path is read by the relay's path. It is **not** verified as pixels in a
  browser. That last hop is HTTP multipart and is covered elsewhere; it is not covered here,
  and this pass does not claim it.
* **`BLOCKED CAPABILITY: the pilot deployment.`** Everything here is measured on `main` at
  `2d96fc7` with private services. Whether the pilot exhibits the same behaviour is a separate
  question, and SAC-90 records that it is 14 commits behind.
* **It is still not a review round.** The memo's central caution stands unchanged: **the four
  post-round-3 fixes have never had an adversarial review round.** This pass checks each
  against its own claim. It does not look for what nobody thought to claim.

## What came out of it

* **A new finding: `BELOW_FLOOR` has no producer.** The condition is surfaced live and never
  enters history. Worth its own ticket.
* **Two weaknesses inside this pass**, both found by mutating it rather than by reading it: a
  test that asserted a property of its own fixture, and a mutation too weak to remove what it
  aimed at. Both are recorded above rather than quietly corrected, because the pass's value
  depends on its checks being able to fail.
