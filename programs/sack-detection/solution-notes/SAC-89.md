# SAC-89 · solution note — a troubleshooting guide that can be wrong, and a test that says so

**Ticket:** SAC-89 — "An operator-facing troubleshooting guide, organised by what the operator
observes."
**Branch:** `operator-troubleshooting` · **Base:** `main` at `2d96fc7`.
**Date:** 2026-08-23. This note covers the **fix round** after the second independent review
of `7d8a02d`, and the recovery of a previous attempt that was killed mid-edit.

## The failure this round fixes

`docs/TROUBLESHOOTING.md` shipped on `7d8a02d` with a review that confirmed its string parity
at 90/90 file references and then found four blockers, all of the same shape: **the document
told an operator a cause the product cannot actually distinguish, or an action that costs a
count.**

| | What the guide said | What the product does |
|---|---|---|
| **B1** | during a Redis outage the bay row still reads `waiting for a truck`, and that absence is the tell | the row reads `The camera that counts here is not sending. Open it and press “Check this camera now” to see why.` — so the operator is sent to probe a camera that is fine, while a truck loads uncounted |
| **B2** | two tells, `0 sacks so far` and a `No count yet` pill | the pill flips to a beating `Counting` the instant Redis returns, over a load still counting nothing, and the live card says `No picture — the count is still being kept` over a load keeping nothing. The guide asserted "there is no message for this"; there is one, and it points the wrong way |
| **B3** | `docker compose restart camera-workers` is "the one case where restarting is the right move" | it is, and it silently loses counts on **every** load that was counting correctly — 8 physical sacks recorded as 4, zero alert rows (SAC-95) |
| **B4** | 23 tests protecting the document | every assertion was `"substring" in guide`. The reviewer inverted nine sentences and the suite stayed green. Deleting `gate.session_id = opening` — the one line B3's mechanism rests on — passed the **entire** suite |

B4 is the one that matters most, because it is why B1–B3 were possible to write down. A
document whose tests check that words are *present* cannot fail when the words are *wrong*.

## Recovering the interrupted attempt

A previous agent's partial fix was quarantined on `sac89-wip-salvage` rather than pushed. It
was triaged rather than merged:

* **no source mutation was carried.** `git diff origin/main...origin/sac89-wip-salvage --
  backend/app frontend/src` is empty; all three adoption lines are intact in
  `camera_worker.py`. The mutation its own docstring describes (deleting
  `gate.session_id = opening` to prove the new test was needed) had been reverted before the
  quarantine commit.
* **kept, re-authored:** the test refactor, the new process-level test module, and the B1–B3
  doc corrections. Each was re-verified here rather than taken on trust.
* **discarded:** every first-person claim of browser verification, and the specific screen
  readings that went with them — `127 sacks so far`, `started 09:56`, a credentialed example
  URL described as "verified in a browser". Those readings do not appear in the review that
  measured them and could not be reproduced in this pass. §7 now attributes what the reviewer
  measured to the reviewer, and says plainly that no browser was driven here.

## What was built

### 1 · The tests assert claims, not the presence of words

Every test in `test_troubleshooting_guide.py` is now built the same way round: **run the
shipped code, then read the specific table cell or numbered step that describes that
outcome, and assert the two agree in both directions.** `_cell` and `_table` scope a lookup to
one table by its header row and one row by its first column, and raise rather than defaulting —
a claim whose row was renamed away is a claim nobody is checking, and that has to fail loudly.

Each row carries a `NEVER` list: wordings that would mean a *different* measured outcome.
`committed` may never be written up as "not counted"; `shadow` may never be written up as
durable. That is what makes an inverted sentence a failure instead of a rewording.

### 2 · The one line the recovery rests on, tested through a real process

`camera_worker.run()` carries `# pragma: no cover` because it is a process entry point, so
nothing in-process reaches the three lines that make a restarted worker adopt an open load.
`test_troubleshooting_guide_process.py` spawns `run()` in a real subprocess, stubs only
`build_pipeline` (keeping a real `SessionGatedSink` over a real `EventCommitter`), and asserts
on **`sessions.loaded_count` in the database** — the number an operator reads to decide whether
the restart worked — rather than on an attribute.

### 3 · Parity is mechanical now, not a curated list

The PR body's strongest claim had been *"a parity script checked all 48 against source: 0
mismatches"*. The script was not committed and the 48 were not listed, so the claim was the one
thing a reviewer could not re-run — and the hand-kept list that replaced it could not fail for
a sentence nobody remembered to add.

`TestEveryQuotedSentenceExistsInTheCode` extracts **every** quoted operator-visible sentence
from the guide (64 today), strips fenced blocks and blockquote markers, and requires each one
to be present verbatim in `frontend/src/`, `backend/app/` or `config/` — or declared in one of
two allow-lists:

* `COMPOSED_SENTENCES`, for sentences assembled from f-strings, which cannot be grepped. An
  entry may only sit here because something **executes its builder**:
  `TestTheComposedSentencesAreQuotedAsBuilt` does that for the ones whose builders are in
  `backend/app/`.
* `COMPOSITE_RENDERINGS`, for two elements sitting side by side on one row (`0 sacks so far ·
  No count yet`), which exist as no single string. The parts that *are* strings are still
  checked; only the layout's ` · ` is not.

Three guards keep the allow-lists from becoming cover: the extractor must find at least 40
sentences (a broken regex would find none, and this repository's signature defect is a check
that reports success because it looked at nothing); nothing may be excused that the source
actually contains; and no entry may name a sentence the guide no longer quotes.

**It found a real one immediately.** The PR head quoted the pill as `Last count 4m ago`.
`format.ts:55` renders minutes as `` `${m} min` ``, so the product says `Last count 4 min ago`.
Two hand-audited review passes — one checking 51 inline literals, one checking 55 citations —
both missed it.

### 4 · The claims that go stale when another PR merges

Four `NOT VERIFIED` markers were true of `main` and would become false if another open change
landed; the first review flagged this as *"a wrong honesty marker discredits every other
marker"*. A date beside a marker only records when it was last right, so each is asserted
against the thing it describes instead — `test_the_storage_meter_still_has_no_screen`,
`test_the_alert_rows_still_reach_no_screen`, `test_nothing_calls_the_health_endpoint`,
`test_find_camera_still_reports_one_camera`. When the defect is fixed the test fails and the
guide has to be edited in the same commit.

§4.4's marker was also loosened to match the standard §3.11 already used: nothing *calls*
`/api/health`, rather than nothing *fetches* it — `client.ts` is itself in `frontend/src/` and
does define the fetch.

### 5 · Generic rather than this site's copy, enforced

`R-24` was a camera password committed as a default. `SAC-84` was a hard-coded MAC. The
`192.168.137` default in both `find-camera` twins was one laptop's Internet-Connection-Sharing
gateway, and it made the tool sweep an empty range and tell the operator their camera was
broken. A guide is the easiest place for that to recur, because every example wants a concrete
address.

`TestTheGuideIsGenericRatherThanThisSitesCopy` holds every IPv4 literal to RFC 5737
documentation space or generic private space, refuses `192.168.137` by name, requires every
example MAC to have the locally-administered bit set, and refuses any RTSP password that is not
a placeholder — with one declared exception, `Mill/North`, which exists to demonstrate that a
`/` inside a password makes `urlsplit` read the username as the host, and needs its exact
characters to do it.

It also pins the standing instruction that **the common paths need no terminal**: §3's fixes
must be screen actions, and `docker compose exec`, `psql` and `alembic` may not appear there.
Commands live in §4 with all three platform forms beside them.

### 6 · Four healthy services are the normal appearance of a dead product

§4.3 warned about a `Restarting` container and said nothing about the green ones. Each
`healthcheck` in `docker-compose.yml` asks its own container one question about itself:
`frontend`'s is `wget http://127.0.0.1/`, which asks whether the dashboard is being *served*
and touches nothing behind it. So a stack with `api`, `session-manager`, `camera-workers` and
`upload-worker` all crash-looping still reports four services healthy and opens a dashboard
that looks alive.

That is the state of this host as this is written (SAC-97, SAC-90), which makes it the best
available example of the standard this project is audited against — a wrong result, stated
confidently, with nothing surfacing the fact. §4.3 now says to read the `Restarting` column
rather than the healthy ones, notes that `/api/health` reports rather than fails (and that no
screen calls it), and points at §3.9(b) as the one thing that does distinguish "the API is
gone" from "the dashboard is gone". `TestFourHealthyServicesProveNothing` fails if the
`frontend` healthcheck ever starts reaching through to the API.

## What is pinned, what is only attributed

§7 of the guide now separates these explicitly, because "measured" with no owner is the same
shape of defect as a count with nobody's name on it.

**Pinned** — a test runs the shipped code and then reads the guide: the five outage rows and
their verdicts; the restart's cost and the `count not stored` grep; the two recoveries; the
zero alert rows; the analysis-rate sentence against the shipped config; the process-level
adoption; the four merge-coupled markers; the generic-address rules.

**Attributed** — measured once by the independent reviewer of `7d8a02d` in Chromium, recorded
on the PR, and **not re-run here**: the bay row and button states either side of a Redis
outage, the pill inversion, and the tile ordering. Each was checked against the source that
produces it and each holds there, but source agreement is not the same as having looked, and
the guide keeps the distinction rather than collapsing it.

**`BLOCKED CAPABILITY: no browser was driven in this pass.**` The rendering `NOT VERIFIED`
markers were removed on the strength of somebody else's readings, and §7 says so.

## Mutation results

Both mutations were run against an **isolated copy** of the tree in a scratch directory, not
against this branch. `backend/app/` on this branch is byte-identical to `main`.

| Mutation | Result |
|---|---|
| delete `gate.session_id = opening` (`camera_worker.py:1241`) | **caught.** `test_the_sack_lands_on_the_load_that_was_already_open` fails with `gate held 0, the open load is 1`. The other two tests in that module pass, correctly — they are about `pipeline.session_id` and about the closed-load branch, which this line does not affect. On the previous test suite this mutation passed all 1967 tests |
| invert §3.5(b) row 1's verdict from `counted, and durable` to `not counted` | **caught.** `test_row_1_a_load_already_open_keeps_counting` fails with the measured status and the offending cell quoted back. On the previous test suite the reviewer inverted nine such sentences with no failure |

One thing was run directly rather than mutated: `python3 -m app.services.session_manager_main`
against a closed port exits **1** with `redis.exceptions.ConnectionError`, raised out of
`psubscribe` at `session_manager_main.py:75` — which sits outside the loop's `try` — and writes
**no** `cycle_failed` line. That is the second row of §3.5(b)'s session-manager table, and it
is why the guide says a service logging `cycle_failed` once a second is not evidence Redis is
fine: the other failure mode does not log it at all.

## Before and after

The new and rewritten tests were run against the base branch's document with the current test
module: **16 failed, 36 passed.** Against this branch: **62 passed.** The parity check is among
the 16, on `Last count 4m ago`.

## Gates

Run from `/tmp/pr24/backend` against a private Postgres and Redis on their own ports; the
deployed stack was not touched. Each exit code read directly, not through a pipe.

| Gate | Command | Result | Exit |
|---|---|---|---|
| tests | `python3 -m pytest --basetemp=/tmp/pytest-pr24 -q` | `2006 passed, 8 skipped` in 139.55s | **0** |
| mypy | `python3 -m mypy app` | `Success: no issues found in 67 source files` | **0** |
| ruff | `ruff check backend` | `All checks passed!` | **0** |
| format | `ruff format --check backend` | `149 files already formatted` | **0** |

Baseline on the PR head `7d8a02d`, same private services, same basetemp: `1967 passed, 8
skipped`, exit **0**. The difference is +39, which is exactly the 39 tests added to the two
guide modules (23 → 62). No pre-existing test changed behaviour.

`backend/app/` and `frontend/src/` are byte-identical to `main` on this branch: this change is
documentation and tests only.

## Left undone, deliberately

* **The `ingest` profile's missing refusal (SAC-93).** Starting that profile with
  `ops/mediamtx.yml` absent produces no message and exits 0, and mediamtx then boots with no
  publish password. It is the review lens's exact shape — a silence where a refusal was
  believed to be — and it is not in this guide, because PR #29 is actively changing that
  behaviour and a guide entry written now would describe something about to be replaced.
* **`docs/failure-messages.md` is not edited.** Its §1.2b carries the analysis-rate sentence
  with numbers this release does not print. That document is a dated audit snapshot and
  quietly rewriting one destroys its value as a record; it wants a new dated section. §7 of
  the guide names the conflict and says which of the three documents to believe, and why.
* **No browser.** See above.

## Files changed

| File | Why |
|---|---|
| `docs/TROUBLESHOOTING.md` | B1–B3 corrected; §3.7's second cause; §3.11's full-disk qualification; §3.12's pill warning; §4.3's four-healthy-services entry; §7 rewritten to separate pinned from attributed |
| `backend/tests/test_troubleshooting_guide.py` | claim-based rewrite, mechanical parity, merge-coupled markers, generic-address rules, healthcheck pinning |
| `backend/tests/test_troubleshooting_guide_process.py` | new — the adoption line, through a real process |
| `programs/sack-detection/solution-notes/SAC-89.md` | this note |
