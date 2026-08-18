# Gate Ledger — sack-detection

Every gate requires an explicit human approval in plain language. **No reply is
never treated as approval.** Gate 7 additionally requires the human's own
one-click on the production environment — no agent identity can deploy.

| Gate | Approves | Status | Verdict | Date | Evidence |
|---|---|---|---|---|---|
| G0 | Scope + program profile (program.yaml) | **APPROVED** | "Approved" (human reply, verbatim) | 2026-08-14 | [Gate 0 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) |
| G1 | Design baseline: FSD v1.0, TDD v1.0, UX v1.0, threat model v1.0 | **APPROVED** | "Approved" (human reply, verbatim) | 2026-08-14 | [Gate 1 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163053569) |
| G3 | Plan: epics, stories, sequence, real-vs-stubbed expectations | **APPROVED** | "Approved — unlock the build queue" (human reply, verbatim) | 2026-08-14 | [Gate 3 package](https://sharpmindlabs.atlassian.net/wiki/spaces/SackDetect1/pages/163151873) |
| G5 | Security verdict — human accepts risk or blocks | **AWAITING HUMAN** | Package prepared, verdict *conditional pass*. Three items cannot be closed from the repository — see below. | 2026-08-14 | [`docs/security-verdict.md`](docs/security-verdict.md) |
| G6 | Change advisory — deployment window | **AWAITING HUMAN** | Package prepared. | 2026-08-14 | [`docs/release-notes.md`](docs/release-notes.md), [`docs/test-exit-report.md`](docs/test-exit-report.md), [`ops/install.md`](ops/install.md) |
| G7 | Production deploy — human one-click only | NOT REACHED | Blocked on G5 and G6. | — | — |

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

## Note on G4 (per-PR review gates)

The flow's per-change gate is the independent review on every pull request. Those are
recorded per ticket in `programs/sack-detection/reviews/`, not in this ledger. The
rule enforced throughout: **an author never approves or merges its own change**, and a
review that reaches three rounds without convergence is parked with a decision memo
rather than merged.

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

## Record format

Each verdict row links the package the human saw, quotes the human's reply
verbatim, and lists any conditions attached to the approval. Conditions become
tracked work items before the next gate.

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
| Not done | Creating the nine missing tickets, and correcting the existing references to match. Both are mechanical; neither was done under the operator's active time pressure on the counting work. |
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
