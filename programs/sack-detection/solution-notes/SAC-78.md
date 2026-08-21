# SAC-78 · solution note — the zero-diagnosis said no truck was in shot when one was

**Ticket:** SAC-78 — "The zero-diagnosis says no truck was in shot when one was — just
outside the watched part."
**Branch:** `sac-78-vehicle-discarded-by-watched-part` · **Base:** `main` at `9f5ffc1`.
**Date:** 2026-08-21.

## The failure

`app/services/counting_region.py` explains a count of zero. It had four states, and one of
them was reachable in a configuration where its sentence was **false**.

Setup: a camera with **no hand-traced bed**, so the counting region has to be derived from a
detected vehicle (FS-306), and a watched part (`calibration.loading_zone`) drawn so that it
excludes the truck.

What happened: the zone filter in `CameraPipeline._process` discarded the *vehicle*
detection. Its `elif` tallied only the sack category, so a discarded vehicle fell through
both branches and was dropped in silence. No vehicle survived → `_derive_zones` returned
nothing → `frames_with_region` stayed 0 → `region_never_existed` held → case 1 fired:

> No sacks were counted on this video: the truck bed has not been marked out for this
> camera, **and no whole truck was ever in shot for the system to work it out on its own**,
> so there was nowhere for a sack to be counted onto. …

A truck **was** in shot. It was detected and thrown away by the operator's own drawn shape.
That sentence sends somebody hunting for a truck that was there all along and says nothing
about the shape that caused it. A silent zero makes somebody investigate; a confidently
wrong explanation makes them investigate the wrong thing, with the authority of a system
that appears to have diagnosed itself.

## What was built

### 1 · The measurement

`PipelineResult.frames_with_vehicle_outside_zone` — frames on which the loading-zone filter
threw away a detection that would otherwise have become a **vehicle track**.

Counted **per frame, beside `frames_processed`**, in the same block as the other three
region counters and for the same documented reason: they are reported as proportions of
`frames_processed`, so a numerator incremented next to the zone filter (where the fact is
known) would let a frame that raised afterwards land in the numerator and not the
denominator — *"a truck was in shot on 1,776 of 1,775 frames."* The existing mutation that
protects that placement still fails when it is broken, and so does the new one.

The zone filter's two rejection tallies are now two independent `if`s rather than a chained
`elif`. They cannot both be true of today's classes — the vehicle tracker's class is
`vehicle` and `CATEGORY_OF_CLASS` maps `road_vehicle` — but chaining them makes that
coincidence load-bearing, and a fifth category added to `categories.py` would silently stop
the counter dead.

### 2 · Which detections count — the correctness of the whole feature

`CameraPipeline._would_have_been_tracked_as_a_vehicle` asks the **vehicle tracker itself**:
its own `class_name`, and its own `activation_confidence`. `VehicleTracker.update` keeps
exactly the detections matching those two conditions, so exactly those detections are the
ones that could have produced a track and therefore, through `_derive_zones`, a region.

The two near-misses both make the new sentence lie in the same direction — blaming an
operator's drawing for something else:

* **the presence category.** `CATEGORY_OF_CLASS["road_vehicle"] == "vehicle"` answers
  "how many vehicles came past", is counted over the whole frame further down the pipeline,
  and is never an input to the counting region. A car driving past outside the watched part
  costs the run no region.
* **a box below activation confidence.** It would have been dropped by the tracker whether
  the watched part kept it or not, so it never had a region in it. Counting it fires the new
  sentence on a camera where the truck was never trackable — a detector limit reported as a
  drawing fault.

Both have paired fixtures over the real pipeline, and both mutations are killed.

### 3 · The fifth state

`RegionReport.frames_with_truck_thrown_away` (**required**, no default — a defaulted
measurement hands a forgetful caller silence, which is the fault this module exists to end)
and `RegionReport.truck_was_never_watched`:

```
not bed_traced  and  region_never_existed  and  frames_with_truck_thrown_away
                                                >= frames_analysed * 0.2
```

Its note kind is its own — `TRUCK_OUTSIDE_WATCHED_PART`, added to `COUNT_COVERAGE_KINDS` and
to `COUNT_NOTE_KINDS` in `frontend/src/components/Caveats.tsx` — because filing it under
`NO_TRUCK_BED` would render the page's account of one state over the facts of the other.

The share is its own constant, `VEHICLE_SHARE_THAT_MEANS_THE_TRUCK_WAS_SHUT_OUT`, equal in
value to the sack share today and answering a different question about a different object: a
single large box parked outside a drawn shape, not small transient boxes around the edge of a
yard. Sharing one constant would let a later measurement on sacks silently retune what the
system tells operators about trucks. **The cost of that choice is one surviving mutation —
see below.**

The sentence, in the operator's words and with no code jargon in it:

> No sacks were counted on this video: **a truck was in shot but outside the part of the
> picture this camera watches**, so the system could not work out where its truck bed was and
> there was nowhere for a sack to be counted onto. A truck was in the picture and outside the
> watched part on 1,743 of the 1,775 frames looked at, so this count of nothing is about the
> part of the picture this camera watches and not about the video. Check that the part of the
> picture being watched takes in the whole truck, and put the file through again.

`LiveLoadReport` overrides the same six word fragments and no judgement; the live flavour
reuses `SUBJECT`, `NOT_ABOUT` and `AFTER_CHECKING` and needed no seventh.

### 4 · Case 1 keeps its wording where it is true

The two states share `region_never_existed`, so the edit that decides between them is
**case 1's own condition** — `if self.region_never_existed and not self.truck_was_never_watched`.
Dropping it hands every case-5 run back the false sentence, and that is a named test
failing rather than a silence. Case 5 is still tried last, keeping the convention that a
state added later cannot quietly take a load from one added earlier.

That the order is *not* load-bearing was verified rather than assumed: 31,820 reachable
`RegionReport` shapes were compared against a chain that tries case 5 first, with **0**
disagreements. (Verified as a one-off script, not shipped: a shipped version needs a second
copy of the chain, which is the thing this module exists to have only one of.)

The run the product owner actually measured — the mill video whose detector has no `vehicle`
class at all, class histogram `sack` 31, `human` 4, `road_vehicle` 1, `vehicle` **0** — has
discarded nothing, and zero is below any positive share. It keeps case 1's sentence, and
that is pinned at the report level, over the real pipeline, and end to end through
`UploadRunner`.

### 5 · Both surfaces carry it

`uploads._region_note` (per file) and `camera_worker.RegionCounters` (per **load**, windowed
by `LoadCoverage.follow`'s re-base on assignment change). A measurement added to
`RegionReport` and not to `RegionCounters` would be reported over the worker's lifetime while
its neighbours were reported over the load — one honest number beside three, in one sentence,
with nothing saying which. The existing `test_every_counter_the_decision_needs_is_windowed`
catches that by field name, and the new per-load fixture pins it by value: two loads in one
80-frame stream reporting 40-of-40 and 20-of-20 where the unwindowed reading would say 66.

## Fixtures: different numbers, not zeros on both sides

The pairing is the point. `frames_with_region` is 0 on both sides of the headline pair, so
the discard count is the only thing that separates them:

| Fixture | region | sacks tracked | trucks discarded | verdict |
|---|---|---|---|---|
| `_truck_shut_out()` | 0 | 1,770 | **1,743** | `TRUCK_OUTSIDE_WATCHED_PART` |
| `_no_truck_at_all()` | 0 | 1,770 | **0** | `NO_TRUCK_BED` (unchanged) |

1,743 and not 1,770 on purpose: every other frame count in that file is 1,770, so a sentence
reading its numerator off `frames_with_sacks` or off the sack discard count would produce the
same string as one reading it off the truck discard count.

Over the real pipeline and a real MP4, the same pair is one clip analysed against two watched
parts — `frames_with_vehicle_outside_zone == frames_processed` / region 0 against
`frames_with_vehicle_outside_zone == 0` / region on every frame — with the count 0 on both, so
only the record differs.

## Mutation results

Each mutation applied to the shipped code, the affected suites run
(`test_unexplained_zero.py`, `test_live_zero_note.py`, `test_upload_alerts.py`; plus `vitest`
for the frontend one), then restored.

| Mutation | Tests failed |
|---|---|
| the new counter is never incremented | 6 |
| the counter is incremented at the zone filter instead of beside `frames_processed` | 7 |
| any discarded box counts as a discarded truck | 4 |
| activation confidence ignored | 1 |
| the presence category counted instead of the tracker's class | 7 |
| a discarded sack also counts as a discarded truck | 2 |
| case 1 keeps the runs case 5 claims | 8 |
| the traced-bed clause dropped from the new state | 1 |
| the no-region clause dropped from the new state | 3 |
| the truck share widened to 0.0 | 26 |
| the truck share narrowed to 1.1 | 9 |
| the sack discard count read instead of the truck discard count | 11 |
| the new note filed under the existing kind | 3 |
| the new kind left out of `COUNT_COVERAGE_KINDS` | 6 |
| the sentence's numerator taken from the sack count | 1 |
| the new state never fires at all | 11 |
| the upload path reports no truck thrown away | 1 |
| the live path reads the sack counter for the truck | 2 |
| the live path does not window the truck counter to the load | 3 |
| the load page does not render the new kind | 2 backend + 2 frontend |

### The two mutations that survived, and why

Reported rather than hidden. Neither is a vacuous test that can be fixed by writing a better
one; both are unkillable by construction, and each is stated in the code beside the thing it
concerns.

1. **`elif`-chaining the vehicle test after the sack test** — 0 failures. It changes no
   answer today, because no class is both a `COUNTS_EVENTS` category and the vehicle
   tracker's class. The two independent `if`s are defensive against a fifth category, and
   the defence is unobservable until that category exists.
2. **reading the sack share constant in place of the truck share constant** — 0 failures.
   The two hold the same value, so no test can tell which is read. What *is* pinned is that
   a constant of that name exists at 0.2, that both boundaries (199 and 200 of 1,000) sit
   where that value puts them, and — separately and killably — which **field** the state
   reads. Making this killable would mean changing a product threshold to satisfy a test.
   Stated in the code beside the constant as well as here, so a later reader meets the hole
   where the value is rather than only in this file.

**One mutation initially survived and was a real gap**, now closed: "a discarded sack also
counts as a discarded truck" passed 123 tests until two fixtures were added — a pipeline
assertion that the sack-discard clip tallies no truck, and an upload end-to-end run where a
watched part discards every sack on footage with **no truck in it**, which must keep case 1's
sentence. It now fails 2.

## Gates

Run locally on the branch; CI has never executed on this repository (SAC-77).

| Gate | Baseline | After |
|---|---|---|
| `python3 -m pytest` (backend) | 1729 passed, 5 skipped | **1754 passed, 5 skipped** |
| `ruff check` | clean | clean |
| `ruff format --check` | clean | clean |
| `python3 -m mypy app` | clean | clean |
| `npx tsc --noEmit` | clean | clean |
| `npx vitest run` | 250 | **252** |

Three files under `tools/` and `training/` are reported by `ruff format --check` **from the
repository root** and were already unformatted on `main`; they are outside `backend/` and
untouched here.

## Files changed

* `backend/app/vision/pipeline.py` — the counter, the filter's second tally, the tracker
  question.
* `backend/app/services/counting_region.py` — the fifth state, its kind, its share, its
  sentence, and case 1's exclusion.
* `backend/app/services/uploads.py` — the measurement on the upload path.
* `backend/app/vision/camera_worker.py` — the measurement windowed per live load.
* `backend/tests/test_unexplained_zero.py`, `backend/tests/test_live_zero_note.py` — the
  fixtures and their pairs.
* `frontend/src/components/Caveats.tsx`, `frontend/src/__tests__/loads.test.tsx` — the kind
  the load page and the count sheet render.
