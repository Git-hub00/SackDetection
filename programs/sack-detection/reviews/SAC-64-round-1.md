# SAC-64 — independent review, round 1

**Branches** `feature/SAC-64-product-build` (backend, DB, cameras, deploy, hygiene)
and `feature/SAC-69-70-frontend` (dashboard rebuild).
**Reviewers** two independent agents, neither the author of the code it read.
**Verdict** **CHANGES REQUESTED** on both. All findings fixed; see round 2.

Recorded because §10 of the governing flow requires the reviewer's verdict to be
written down, and it was not. The PR agent caught the omission: this directory held
files for SAC-11…SAC-20 and nothing for SAC-64…SAC-74, while SAC-64's own Jira
description asserted a review had happened. The reviews were real — their findings
are in the fixes — but an unrecorded verdict is a claim nobody downstream can check,
which is the failure this project exists to refuse, applied to its own process.

## Backend — 24 mutations run, 19 killed, 2 provably equivalent, 3 survived

The three survivors are the valuable part of the review, because each is a test that
would have passed while its subject was broken.

| Mutation | Result before fix |
| --- | --- |
| `DASHBOARD_WEEK_DAYS = 7 → 5` | **68 passed, 0 failed** — the chart could silently lose two days |
| `CONNECT_TIMEOUT_S = 3.0 → 600.0` | **52 passed, 0 failed** — the shipped default was unpinned |
| bad-`TZ` guard returns UTC instead of raising | **15 passed, 0 failed** |

The first is the clearest instance of this project's recurring anti-pattern: the tests
asserted `len(week) == DASHBOARD_WEEK_DAYS`, importing the constant under test, so they
compared the code against itself.

### Correctness findings

1. **`POST /api/sessions/{id}/end` reported `final_count: 0`** for a load that counted
   12. `0` is the one default value that reads as a real count.
2. **Three readers bypassed `services.counts`**, whose own docstring forbids it:
   - the session-archive manifest reported the session sum — this is the *downloadable
     evidence* behind a disputed count, disagreeing with the screen it came from;
   - a correction stored `original_net` as a figure **no operator ever saw**;
   - the live payload carried the raw sum, which the dashboard then displayed.
3. **The consolidation note contradicted the count** once a correction existed: a
   sentence claiming "using the higher camera figure" beside a number from neither.
4. **`ops/deploy.sh` refused the documented happy path** — it died on an optional
   `MTX_PUBLISH_PASS` placeholder it never uses — while **skipping `DATABASE_URL`**, the
   credential `.env.example` spends twenty lines warning about. Two gates in one commit
   disagreeing about one file, and `.env.example` asserting a guarantee the code did not
   implement.

### Rated strong

The historical-count invariant (verified independently: a pre-SAC-65-shaped row still
reports its old figure; mutating the fallback kills 4 tests), the SAC-62 status sets
still distinct and unwidened, `extra="forbid"` compatibility (all 12 request models
enumerated against every frontend call), secrets handling, and `deploy.sh`'s rollback
design.

### Gap in the review itself

No Docker daemon in the reviewer's environment, so it could neither confirm nor refute
the stack verification claimed in the commit. Stated rather than glossed.

## Frontend — 10 findings

The theme system and the stale-feed signal were **mutation-tested and held**: duplicating
one dark theme onto another failed 4 tests, emptying a light block 2, changing an accent
by **one hex digit** 1; four mutations of the counting pill all caught. The reviewer found
no test asserting a mock was called in place of behaviour, and none checking props instead
of rendered output — worth recording, given the history.

### High

1. **A failed or hanging fetch rendered as "there are none", and as `0`.** Every empty
   state keyed on `.length === 0` alone. Browser-confirmed against a 500 and a hang:
   Settings said *"No loading points yet. Add one to attach a camera."*; Loads said
   *"0 loads shown / 0 sacks in total"* with the error line **below** the summary it
   contradicted. A user on a broken backend was told their configuration was empty and
   invited to re-add cameras that exist.
2. **`CameraDetail` reported a server failure as a missing camera** on a dead-end page —
   no breadcrumb, no retry, the server's sentence discarded.

### Medium

3. Load rows were not keyboard-reachable — WCAG 2.1.1 on a primary path; the tab cycle
   wrapped without ever reaching a row.
4. `aria-live` appeared **zero** times: the product's one honesty signal was the one thing
   assistive technology never heard.
5. The commit claimed a solution note that did not exist when it was written.
6. **Two coverage caveats were dropped silently** — `has_unverified_gap` and
   `preexisting_sacks`. Escalated rather than decided, correctly.
7. **Three of four `loadCount` tests exercised one branch.** Deleting the `corrected_net`
   branch left all 151 tests green: three tests whose names claimed three branches covered
   one, on the most consequential rule in the application.

### Low

8. Bar-chart geometry unpinned (a constant height passed). 9. The single-camera guard
unpinned on two of three surfaces. 10. Comments that misdescribed shipped behaviour,
including one telling the next reader the live picture was broken when it was not — and a
Glass frost assertion satisfied by the `-webkit-` prefix alone, so the line every current
browser uses could be deleted with the suite green.

### Gap in the review itself

No real backend and no real WebSocket: every API interaction was against a mock written to
the contract shapes, and "matches the prototype" was an eye plus two measured properties,
not a pixel diff.

## Orchestrator note

Finding 9 on the backend list (a comment instructing a future reader to reintroduce a bug)
was mine, not the author's, and I fixed it myself. I could not review either branch: I
wrote the integration fixes — the `counts_sacks` sink gate, `extra="forbid"`,
`DELETE /api/areas/{id}`, the compose-test corrections and the matrix regeneration.
