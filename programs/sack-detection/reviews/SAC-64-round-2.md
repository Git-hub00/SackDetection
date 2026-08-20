# SAC-64 — independent review, round 2

**Verdict** all round-1 findings fixed and verified by mutation. Two further defects were
found *by the fixes*, and one by the merge itself.

## Backend — 21 mutations run, 20 caught

| Fixed | Verified by |
| --- | --- |
| `/end` returned `final_count: 0` | `final_count` made **required, no default**, so a handler that forgets it fails loudly rather than lying quietly. Restoring the `= 0` default fails tests. |
| three readers bypassing `services.counts` | manifest, correction `original_net` and live payload all routed through the resolver; each mutation caught |
| consolidation note contradicting a correction | note now takes the correction; asserted on the exact sentence *and* on `"Using the higher" not in note` |
| `deploy.sh` preflight | whole-file `REPLACE_ME` scan; ingest keys exempt unless that profile is used; **the refusal prints the key, never the value** — the previous form leaked half-edited credentials to stderr |
| week-chart length asserting the code against itself | literals **and** every date asserted, so `7 → 5` fails |
| probe timeouts unpinned | ceilings asserted as literals plus a real sleeping-socket case through the shipped default |
| bad-`TZ` 503 unpinned | pinned directly and over HTTP on both endpoints |
| publish-side query on the hot path | folded into the existing statement: median 7.86 → 7.13 ms, p95 10.51 → 9.07, **worst 29.93 → 16.59** |

The one uncaught mutation is **provably equivalent, not a gap**: a just-created load has no
counters and no correction, so its resolved count is necessarily 0 and hardcoding 0 is
unobservable through any API path. The structural guard is pinned instead — and the code
still resolves, because FS-404's ghost registration is exactly the change that would make
a hardcoded 0 wrong.

## Frontend — rounds 2 and 3

Round 2 fixed the doubled live count: with two counting cameras the WebSocket's `net` is
the **sum** of both cameras' events, and one wrong field would have shown **77 on a truck
carrying 40** across all six surfaces that display a count. The fixture makes sum and
resolution disagree on purpose; reverting the line fails with the bug's own signature.

**Two further defects surfaced while writing that test**, neither reported by either
reviewer:

- **The live card unmounted and remounted on every count.** The throttled refetch ran
  through a `useFetch` dependency, and that hook drops its data when a dependency changes —
  so picture, figures and camera breakdown blinked out several times a minute during a load.
- **The correction dialog pre-filled the session sum**, offering 77 as "what was counted"
  on a 40-sack load. An operator nudging it to 78 would have stored a correction against a
  figure no camera ever saw, and the audit trail would have recorded it as the original.

Round 3 closed all ten frontend findings. Every previously-surviving mutation now fails:
the `corrected_net` branch (2), the `consolidated` branch (1), constant bar height (1), the
single-camera guard (1), the unprefixed `backdrop-filter` (1), link→span (2), suppressing
the Loads error line (1).

The two coverage caveats were **restored on the orchestrator's ruling**, on the same
reasoning that restored the stale-feed signal: `has_unverified_gap` and `preexisting_sacks`
are facts about *what the count covers*, not judgements about how good it is, and a load
with missing footage presenting as ordinary is the same failure as a frozen count
presenting as live. Wording says what is missing, never how wrong the figure might be.

## Found by the merge, not by either reviewer

**`frontend/node_modules` was committed as a symlink pointing at itself.** An agent
symlinked it at the main tree's install to avoid a second 161 MB download — valid in its
worktree, a loop once merged back into that tree. A fresh clone would `npm ci` into the
loop, so nobody who had not already built the dashboard could build it.

`.gitignore` said `node_modules/` **with a trailing slash**, which matches a directory
only; a symlink of that name is a file to git, so the pattern never applied.

It fails silently: `ls` reports one entry rather than an error, and `vitest` exits **216
having printed nothing**. I misread it as a starved machine and checked memory and load
first, both fine. Before finding it I reported "lint clean on the merged tree" when tsc had
not run at all — that claim was worthless and is corrected here.

## Also corrected at integration

- **Four requirements were credited to deleted code.** FS-1403 (detector picker) and
  NFR-206 → `GAP`; FS-1306 → `TEST-ONLY`; FS-801 (uploads screen) → `UNTESTED`. FS-701
  moved the other way. Recorded as gaps rather than reassigned, because a gap that is a
  deliberate product decision still has to be visible as a gap.
- **A latency test was measuring the age of the database cluster.** It fired twice, both
  times seconds after a Postgres restart, passing in isolation and passing the suite either
  side. Five discarded warmup commits now precede the measured window; **the 250 ms budget
  is unchanged**, because relaxing an assertion to green a suite is the instinct this
  project keeps catching.
- **`extra="forbid"`** added to the shared request base: an unknown key was previously
  dropped and the call answered **200 with the row unchanged**, so `PUT /api/site` with a
  misspelled field reported a write that never happened.

## CI

**GitHub Actions has never run on this repository** — 0 of 30 workflow runs started,
including `main` two days before this work. Jobs die in 1–3 seconds with no log output at
all: runner allocation, an organisation billing or policy matter, not code. All five CI
jobs (`backend`, `security`, `compose`, `ops-scripts`, `frontend`) were therefore run
locally, verbatim from `ci.yml`. That substitution is recorded here rather than left
implicit, because a pipeline that never ran is not a pipeline that passed.

### Correction to this document

The sentence above originally read "and pass", which was false when written. Four jobs
passed. `backend` failed at its **last** step — the SAC-9 AC14 gate requiring 100% branch
coverage of the counting engine — at **99.23%**, three statements and two branches short.

The uncovered lines were `counting_fsm._new_track`'s ghost re-detection path: the branch
that recognises a returning pre-existing sack under a fresh track id and suppresses the
+1. Not an untested branch — a mislisted one. The gate names the engine's test files
explicitly, and `tests/test_preexisting_recount.py`, where SAC-39 covers exactly that
path, was never added to the list when it was written. The gate has been measuring a
subset of its own suite ever since.

How the false claim was produced matters more than the claim. The five jobs were run from
an extraction of the workflow's `run:` steps, and the extraction dropped the final step of
the `backend` job — so the step that fails is the one step that was never run, and every
step that did run passed. The check reported on a set it had itself truncated, which is
this project's recurring defect wearing yet another hat: **a test that inspects a
description of the thing rather than the thing itself**. The description here was my own
list of commands.

Fixed in `ci.yml`: the gate's file list now names `tests/test_preexisting_recount.py`, and
the gate reports **100.00%** on 484 statements and 162 branches across 143 tests. The
comment above the step says that a red gate is not to be fixed by lowering fail-under,
because the next person to meet this will meet it as a number three tenths of a percent
short of a round one, which is exactly the shape of a threshold that gets nudged.

### The re-run, driven by the workflow file

The hand-made list is replaced by a runner that parses `ci.yml` and executes **every**
`run:` step it finds, honouring each job's `env` and `working-directory`, and reporting
steps skipped by an `if:` *separately* from steps that passed — a skipped step counted as
passing is the same error with a different cause.

It found two things the hand-made list could not have. The `frontend` job's real work —
install, test, build, audit — was being **skipped**, because its guard reads
`steps.detect.outputs.present` and the detecting step writes to `$GITHUB_OUTPUT`, which
does not exist off a runner; the job had been recorded as passing on the strength of a step
that never ran. And `pytest`/`mypy` on `PATH` resolve to **uv-managed tool environments**
without the project's dependencies, which is why bare `mypy` reports five errors that
`python3 -m mypy` does not and `pytest --cov` fails on "unrecognized arguments". Neither
shim alters a command; that distinction is the point.

**Result: 26 `run:` steps, 26 pass.** 23 in place, including `Tests` (154 s), the coverage
gate, `nginx -t` under Docker, and the frontend job's install/test/build/audit (50 s).

Three needed a clean Python environment and pass in one:

| Step | In place | In a fresh venv |
| --- | --- | --- |
| `backend :: Install backend` | fails — cannot uninstall Debian's `pip 24.0`, "RECORD file not found" | **rc 0** |
| `security :: Install backend` | fails — same, on Debian's `wheel` | **rc 0** |
| `security :: pip-audit` (full environment) | 19 findings, every one a Debian system package outside the project's closure | **"No known vulnerabilities found"** |

That is what `actions/setup-python` gives a runner, so the three are environment
differences rather than defects. Worth stating precisely rather than as "all pass": the
shipped-closure audit — the one that gates what actually deploys — passes **in place**, and
it is the audit that matters. The full-environment audit's 19 findings are `pip`, `wheel`,
`pyjwt`, `httplib2`, `idna` and `cryptography` as Debian ships them on this box. None is
imported by anything in `backend/app`.
