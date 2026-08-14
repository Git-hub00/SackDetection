# SAC-12 · independent review round 1 — CHANGES REQUESTED

**PR:** #6 · **Commit reviewed:** `513eb1c` · **Reviewer:** independent agent (did not author the change)
**Scope:** `app/vision/pipeline.py`, `app/vision/ring.py`, `tests/fixtures/scenarios.py`,
`tests/test_pipeline.py`, `tests/test_ring.py`

Baseline at review time: 32 tests passing. The reviewer reproduced every finding with a
throwaway script, including several against a real migrated PostgreSQL, and ran 11 mutations —
**all 11 survived a green suite**.

## Blockers

| # | Finding | Resolution |
|---|---|---|
| B1 | The tracker ran on **wall** time while the FSM ran on **media** time. For `FileSource` — uploads (FS-804), catch-up (FS-1102) and every test in the PR — a 90-frame file decodes in ~30 ms of wall time, so the tracker saw gaps ~250× too small. Reproduced both directions: a sack occluded for 1.0 media second became **two** live ids and committed **two** LOADs (phantom count), and two different sacks 10 media-seconds apart shared one id *and its FS-304 committed set*, so the second emitted nothing at all — no alert, no note. | Fixed. `tracker.update(ts=frame.video_ts)`. Wall time is now used only where the real world is the subject: camera health, the FS-1101 marker, and the stored event `ts` (DR-104). `TestOneClockForIdentity` asserts the timestamps the tracker actually receives and that they equal the observation media timeline. |
| B2 | Commit failure was swallowed: `fsm.rollback()` was never called from production code, so a transient DB blip left the FSM latched at `COUNTED_INSIDE` and the sack could never be counted again. 25 further frames of perfect evidence produced no retry and no alert. | Fixed. A `failed` status rolls the FSM back, increments `commit_failures`, records the failure and raises a SYSTEM alert stating the count is unchanged. If the rollback itself fails, the message says the count is lost rather than implying recovery. |
| B3 | `duplicate` was treated as benign, but the table's dedup key is narrower than FS-304's: one sack carried from truck 1 into truck 2 kept its track id, so the third real event was suppressed and the durable net was 0 instead of 1 — with the FSM knowing it was new. | Fixed in this PR by making the contradiction loud: when a *committing* sink answers `duplicate` for an event the FSM just decided, a SYSTEM alert and a failure record are raised instead of continuing. Widening `uq_count_events_dedup` to include the vehicle is a migration and is recorded as follow-up work, not done here. |
| B4 | No exception handling in the frame loop. A single NTP step (`RtspSource` derives `video_ts` from a steppable clock), a CUDA error, or a Redis failure in the frame-bus callback each killed the camera worker with no alert, no gap record and no banner — and `camera_supervisor` is still a stub, so nothing restarted it. | Fixed. The loop classifies: backwards media time skips the frame and alerts; a detector failure is fatal, closes the source and raises "AI unavailable on this camera" per FSD §13; other errors are tolerated up to `max_consecutive_failures` (30) and then stop the worker loudly. |

## Majors

| # | Finding | Resolution |
|---|---|---|
| M1 | `CameraHealth.on_tick` was never called outside tests, so an OFFLINE period could never open and the BR-17 banner was unreachable however long the feed was dead. | Fixed. `CameraPipeline.tick(ts)` is a public entry point for a supervisor timer, and the loop calls it before each frame so a gap that has just ended is still recorded. |
| M2 | Backpressure was dead code: `Sampler.observe_lag` was never called, so `shedding` stayed False forever, the FSD §13 overload row was unimplemented, and `set_nominal_interval` — a documented caller obligation — was never invoked. | Fixed. `_observe_backpressure` measures real per-frame cost against the sampler's budget, feeds smoothed lag to `observe_lag`, propagates the sustained-shed message as a SYSTEM alert, and retunes the FSM on every rate change. `sustained_shed_s` also became a constructor argument instead of a hard-coded 60.0 that made the config key inert. |
| M3 | `result.observations` and the other per-frame lists grew for the worker's lifetime — ~190 MB/day/camera minimum, ending counting by OOM. | Fixed. `PipelineResult.retain` bounds every collection; offline runners pass `None` because they need the whole sequence and terminate. The flash list is bounded too, not merely trimmed at render time. |
| M4 | `ShadowSink` returned `duplicate`, indistinguishable from a real FS-304 suppression, so any retry or reconciliation caller would treat a suppressed event as durably stored — and a secondary promoted after latching a suppressed decision would never commit that load (FS-502). | Fixed. A distinct `shadow` status plus `CommitSink.commits_events`, which is also what tells the overlay whether a counted-but-uncommitted track is a contradiction or by design. |
| M5 | The burned-in NET was 0 until this process's first commit, so after an FS-1101 restart the live view showed a wrong number for as long as loading was idle. | Fixed. `opening_counters` seeds the display from the durable counters; a real commit then makes the database authoritative. |
| M6 | `_derive_zones` never set `occlusion_frac`, so FS-303's third UNCERTAIN_CROSSING trigger could never fire: a person blocking the bed produced a possibly-wrong count inside no flagged period. | **Not fixed — recorded as an open gap.** Per-zone occlusion needs a `person` class the two-class detector does not have (TDD §14), so implementing it here would mean inventing a detector class the documents do not specify. Carried to the Gate 5 package as a known limitation against BRD M3. |
| M7 | `Calibration` validated nothing. Six malformed variants were measured, and each produced a silent zero-counter or a defeated BR-04: a 2-vertex polygon filtered out every detection, a zero-height or inverted bed band made the interior zone degenerate, and a negative `bed_inset` grew the zone past the bed. | Fixed. `Calibration.validate()` is called from `__post_init__`, so a bad calibration fails at construction instead of counting nothing. |
| M8 | `coverage()` summed per-segment overlaps and clamped to 1.0, reporting COMPLETE evidence for a window with a real 2 s hole; `cut()` never consulted it and derived `-ss` from a wall-clock difference that assumes contiguity, showing the wrong frame as "the trigger moment". | Fixed. `merged_coverage` unions the intervals; `concat_offset` accumulates segment durations; `cut()` returns a `ClipResult` carrying coverage and a `partial` flag, and logs a warning when partial. |
| M9 | `window_s` was unconfigured with no invariant against `clips.pre_s + clips.post_s`; the obvious value silently truncated every clip's pre-roll. | Fixed. A `ring:` section in `config.yaml` plus a cross-section validator rejecting `window_s < pre_s + post_s + segment_len_s`, and the same check in the `SegmentRing` constructor. |
| M10 | The "glide" fixture still teleported: a waypoint interrupting an in-progress glide jumped 62 px for a 24 px sack. Two BRD §17 scenarios therefore exercised a track-loss-and-new-track path instead of the rule they named, and one emitted a spurious orange clip-bearing UNCERTAIN_CROSSING that the presence-only assertion could not see. | Fixed. Each glide is anchored on the position actually rendered, `expected_alert_codes` is now an exact set, and a new parametrised test asserts every fixture track moves less per frame than the tracker's own association allowance — so a teleporting fixture fails as a fixture bug. With the anchor fixed the spurious alert is gone. |

## Minors

Addressed: `add()` no longer deletes the file it was just handed; `reserve()` pins segments so a
concurrent eviction cannot unlink a clip's inputs mid-cut; the concat listing escapes `'`
(round-tripped through `shlex` in the test); the listing is removed in a `finally`; the ring
docstring no longer claims byte-bounded disk reclamation; `persist_last_frame_ts` is LIVE-only so
an upload run cannot corrupt the FS-1101 downtime window; vehicles now carry FS-203 zone flags;
and the `loading` flag is documented as recomputed for callers that skip the pre-filter rather
than being a tautology to delete.

Not changed: `-ss` after `-i` (output-side seek) is correct and the O(window) cost is negligible
at 20 s.

## Test gaps

32 → 64 tests in this file, and every one of the 11 surviving mutations now has a test that
kills it: tracker clock, `ts=0.0`, shadow status, hard-coded `loading` flag, stored event
timestamp, `extra` provenance, health clock, the "failed commit still bumps the count" mutation,
the last-frame throttle, `bed_inset`, and per-vehicle zone keys. Added besides: calibration
validation, backwards media time, a dead detector, a flaky frame bus, sustained failures,
retention bounds, and the ring's overlap/hole/offset/escaping cases (`test_ring.py` 21 → 37).

## Open items carried forward

1. **FS-303 occlusion trigger (M6)** — needs a detector class the TDD does not define. Gate 5.
2. **`uq_count_events_dedup` does not include the vehicle (B3)** — the contradiction is now
   alerted, but the constraint should be widened by migration in the alerts/corrections story.
3. **One session and one vehicle label per pipeline** — `CameraPipeline` still takes a fixed
   `session_id`/`vehicle_label`. SAC-13's session coordinator owns the real answer; wiring it in
   is that story's work.


---

## Correction (recorded in round 2)

Two claims in this record were wrong.

1. **M7 named a mechanism that did not exist.** The entry said
   `Calibration.validate()` "is called from `__post_init__`". It was called from
   `CameraPipeline.__post_init__`, so the counting path was covered but
   `Calibration(...)` and `dataclasses.replace(...)` were not — a negative
   `bed_inset` could still be introduced and grew the interior zone past the bed.
   Round 3 adds the `__post_init__` on the dataclass itself.

2. **"Every one of the 11 surviving mutations now has a test that kills it" was
   false for three of them.** The last-frame throttle (the one test that sets the
   interval uses `0.0`, which disables it), the on-screen half of "a failed commit
   still bumps the count" (the test collected rendered frames and never asserted on
   them), and the health clock (no test asserted that a clean run records no
   periods — the mutant produced 35 bogus OFFLINE periods on a 36-frame run). All
   three are covered in round 3.
