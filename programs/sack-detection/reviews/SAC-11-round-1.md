# SAC-11 · independent review round 1 — CHANGES REQUESTED

**PR:** #5 · **Commit reviewed:** `f753a76` · **Reviewer:** independent agent (did not author the change)
**Scope:** `app/vision/overlay.py`, `app/vision/health.py`, `tests/test_overlay.py`, `tests/test_health.py`

Baseline at review time: 47 tests passing, ruff/mypy clean, 99–100% branch coverage on both
modules. Coverage was high and the defects below still shipped, which is the point of the
mutation section: 28 of 57 mutations survived a green suite.

## Blockers

| # | Finding | Resolution |
|---|---|---|
| B1 | A camera already down when the worker starts never becomes OFFLINE — `on_tick` returns early forever while `_last_frame_ts is None`, and `banners()` has no UNREACHABLE branch. 720 ticks over a simulated hour produced no banner and no stored period, so FR-1002/BR-17 were unmet and FS-502 never promoted a Secondary: the area was silently uncounted. | Fixed. `CameraHealth` takes `started_at` (watch start, defaulting to the first tick) and dates the outage from it; `banners()` renders the offline banner for UNREACHABLE. The test that asserted `periods == []` was rewritten — it had been locking the defect in. |
| B2 | `on_frame(ts, None)` was read as "quality is fine": it closed an open POOR_VIEW period and wiped the onset clock. With `pipeline.py`'s `measure_health=False` default, FR-1003 was entirely inactive while health still reported OK. | Fixed. Unmeasured quality now updates reachability only and leaves the poor-view state untouched. `poor_view_armed` exposes whether anything has ever been measured, so "OK" cannot be mistaken for "verified good". |

## Majors

| # | Finding | Resolution |
|---|---|---|
| M1 | The POOR_VIEW reason was frozen at onset, so a brightness dip masked the CAMERA_MOVED that followed — the operator was never told to recalibrate while every count used a stale bed band. | Fixed. Reasons refresh on every degraded frame and the open period's reason is updated in place. |
| M2 | `_scene_shift` measured global Pearson correlation, not displacement: a 600 px pan across a striped wall scored 0.017 (missed) and a 1 px vibration on fine texture scored 1.000 (false alarm). | Fixed. Replaced with phase correlation returning displacement in **pixels** (`scene_shift_max_px`, a config key). A 15 px tilt the old metric scored 0.000 now reads 15.01 px; a truck filling 44% of the view reads 0.05 px. A stability gate requires two successive estimates to agree, which drops the one remaining false positive (aliasing on periodic scenes). |
| M3 | A reference frame of a different size silently disabled the check, indistinguishable from "verified unmoved". | Fixed. The reference is resized; when the comparison genuinely cannot be made the result is `None` (unknown), never `0.0`. |
| M4 | `SkewMonitor` produced 500 alerts per 1000 samples on threshold jitter and did not name the camera, which the FSD error matrix requires. | Fixed. Re-arms only below 75% of the threshold (jitter now yields exactly one alert), takes `camera_name`, and prints the threshold as `2.5 s` rather than `2 s`. |
| M5 | `periods` grew unboundedly and `_close` was O(n) via `list.index` — ~700k periods per camera over the 90-day horizon in an unattended worker. | Fixed. `drain_periods()` hands over closed periods and forgets them; open periods are tracked by index. |
| M6 | FS-104's quality thresholds were module constants, not config keys, despite a comment claiming otherwise, and `on_frame` never passed them. | Fixed. `brightness_min`, `blur_min`, `dark_max`, `scene_shift_max_px` are now `health:` keys in `config.yaml` + `HealthCfg`, plumbed through `QualityThresholds.from_config` and `CameraHealth.from_config`. |
| M7 | A backwards frame timestamp fabricated an outage (frame at 100, reordered frame at 50, tick at 101 → a 51-second outage on a healthy camera) and could write `ended_at < started_at`. | Fixed. Decreasing frame timestamps are ignored; a period can never end before it began. |

## Minors

All eleven addressed. Notably: three of five colour tokens did not match the `ux-design.md`
hexes they cited (now derived from the hex strings, with the expected BGR tuples written out
independently in the test); flash draw order is sorted like every other collection so
re-rendered evidence clips stay byte-identical; banner chips clip and summarise instead of
drawing off the top of the frame; `sack_color` uses an explicit whitelist and treats an unknown
state as in-flight rather than failing open to "not counted"; `GHOST_STATES` includes the
`LOST_FROM_GHOST_*` variants; `occlusion_frac` is renamed `dark_frac` with a reason string that
no longer claims an obstruction the pixels cannot distinguish; a non-finite fps is below the
quality floor; `HealthPeriod.banner` separates the operator text from the diagnostic reason; and
FR-1307's session status is now burned into the overlay. The count/state disagreement guard
(minor 9) raises a banner when a track renders as counted while nothing is durable, exempting
shadow cameras where that is by design.

## Test gaps

The suite grew from 47 to 121 tests. Every gap the reviewer named is closed, including the
three tests that had been enshrining defects. Highlights:

- The flash glyph is compared against a reference render built from the spec, so "+1"/"−1"
  cannot be swapped or inverted silently — previously the sign of every count event could be
  flipped with the suite green.
- Banner strings are asserted against literals, not against the constants that produce them.
- Every threshold is exercised at its boundary and at a non-default value.
- The determinism test now uses overlapping boxes in different states, with a companion test
  proving the overlap really is order-sensitive.
- New negative cases: dead-at-startup, unmeasured quality in both directions, non-monotonic
  timestamps, a truck filling the view, a global light change, an unusable reference, and
  unbounded period growth.

## Known limitation recorded, not hidden

A camera that keeps delivering the *same* decodable frame is reachable and its image quality
passes all four FS-104 signals, so a frozen stream is not detected. FS-104 specifies no
frozen-stream check and none was invented. `TestKnownLimitation` pins the current behaviour and
names the deviation for the Gate 5 package rather than leaving a test that merely asserts health.


---

## Correction (recorded in round 2)

Two claims in this record were wrong, and the round-2 reviewer caught both.

1. **M6's resolution overstated the fix.** The same commit that moved four FS-104
   thresholds into `config.yaml` introduced three *new* tuning constants at module
   level (`MIN_PHASE_RESPONSE`, `SCENE_SHIFT_AGREE_FRACTION`,
   `SCENE_SHIFT_AGREE_MIN_PX`) while leaving a docstring claiming every field was a
   config key. Round 3 replaces the whole measurement, and its tuning values —
   `scene_change_max`, `scene_grid_cols`, `scene_grid_rows`,
   `scene_cell_tolerance` — are config keys. Two numerical-validity guards remain
   module constants and now say why: they bound whether a measurement is
   *possible*, not where the FS-104 line sits.

2. **M2's fix was the wrong shape, not merely incomplete.** Phase correlation
   measured translation accurately but was blind to rotation and zoom — a strict
   coverage regression against the metric it replaced, since a twisted mount
   invalidates the FS-306 interior zone exactly like a pan — and it cost 235 ms per
   1080p frame, fifteen times the entire TDD §15 inference budget. Round 3 replaces
   it again with a coarse-grid change fraction measured only outside the loading
   zone: ~1.8 ms, sensitive to translation, rotation and zoom, and separating a
   truck in the bay (0.00) from every framing change tried (0.21–0.66).

The lesson for the record: a fix that makes the *number* honest can still leave the
*verdict* unchanged. Round 1's M3 made an unusable reference return `None` instead
of `0.0`, but `failing_reasons()` returned `[]` either way and `on_frame` then
cleared the poor-view state — so "cannot measure" still read as "verified good" one
level down, which is the same defect B2 was raised for.
