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
jobs were therefore run locally, verbatim from `ci.yml`, and pass. That substitution is
recorded here rather than left implicit, because a pipeline that never ran is not a
pipeline that passed.
