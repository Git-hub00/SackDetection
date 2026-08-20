"""A `sack` box that is a person must not reach the counter (NFR-204 work).

Measured, on the product owner's own tailgate footage, at t=106.4 s: the mill model put
a 0.86-confidence `sack` box on a worker's torso, the counting engine gave it the 1.5 s
dwell it asks of a real sack, and the load sheet gained a bag that never existed. The
context model had the man at 0.92 in the same frame, with 96% of the "sack" box inside
its human box. Both box sets were already in `CompositeDetector`'s hands.

**Why a threshold is defensible here and would not be at a smaller gap.** A worker
*carrying* a sack produces two boxes that are adjacent, not coincident — the sack rides
on the shoulder or the head, so it sits beside or above the person:

    clip 2, the four carries that counted    IoU(sack, human) = 0.126 0.134 0.145 0.161
    clip 2, the man who counted              IoU(sack, human) = 0.541
    clip 1, all nine carries that counted    IoU(sack, human) = 0.000

The default (0.35) sits in that gap with more than a factor of two either side. These
tests pin the *behaviour at the boundary* rather than the number, so a retune to a site's
own footage does not have to rewrite them — except `test_default_threshold_sits_in_the_gap`,
which pins the measured gap itself and is meant to fail if somebody moves the default onto
one of the two clusters.

The rule runs in one direction only: it can take a count away, never add one. That is why
it is allowed to act on evidence from a model that is otherwise forbidden to touch the
count — and why the tests below check what happens when the evidence is *absent* as
carefully as when it is present.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.vision.detect import (
    CONTEXT_MIN_CONFIDENCE,
    HUMAN_VETO_IOU,
    CompositeDetector,
    Detection,
    ScriptedDetector,
)
from app.vision.geometry import iou

FRAME = np.zeros((268, 478, 3), dtype=np.uint8)

#: The real boxes from the frame the worker was counted on (clip 2, t=106.424 s).
WORKER_AS_SACK = Detection(bbox=(163.5, 56.2, 242.7, 148.4), confidence=0.857, class_name="sack")
THE_WORKER = Detection(bbox=(161.9, 53.5, 239.2, 216.1), confidence=0.919, class_name="human")

#: And from the frame a real carry was counted on (clip 2, t=102.095 s).
CARRIED_SACK = Detection(bbox=(196.0, 43.0, 275.7, 98.8), confidence=0.879, class_name="sack")
THE_CARRIER = Detection(bbox=(213.3, 71.3, 255.2, 163.4), confidence=0.851, class_name="human")


def composite(
    primary: list[Detection],
    context: list[Detection],
    *,
    veto: float = HUMAN_VETO_IOU,
    categories: frozenset[str] | None = None,
) -> CompositeDetector:
    return CompositeDetector(
        ScriptedDetector([primary], loop_last=True),
        ScriptedDetector([context], loop_last=True),
        categories=categories,
        human_veto_iou=veto,
    )


# ── The measurement the default rests on ───────────────────────────────────


def test_default_threshold_sits_in_the_gap() -> None:
    """The gap is the justification; if it closes, the default is no longer safe."""
    worker = iou(WORKER_AS_SACK.bbox, THE_WORKER.bbox)
    carried = iou(CARRIED_SACK.bbox, THE_CARRIER.bbox)
    assert carried == pytest.approx(0.161, abs=0.005)
    assert worker == pytest.approx(0.541, abs=0.005)
    assert carried < HUMAN_VETO_IOU < worker
    # Not just "between": far enough from both to be a judgement about a gap rather
    # than a number fitted to one frame.
    assert HUMAN_VETO_IOU > 2 * carried
    assert worker > 1.5 * HUMAN_VETO_IOU


# ── What the rule does ─────────────────────────────────────────────────────


def test_the_worker_who_was_counted_is_no_longer_a_sack() -> None:
    detector = composite([WORKER_AS_SACK], [THE_WORKER])
    out = detector.detect(FRAME)
    assert [d.class_name for d in out] == ["human"]


def test_a_worker_carrying_a_sack_keeps_both_boxes() -> None:
    detector = composite([CARRIED_SACK], [THE_CARRIER])
    out = detector.detect(FRAME)
    assert sorted(d.class_name for d in out) == ["human", "sack"]


def test_overlap_exactly_at_the_threshold_is_vetoed() -> None:
    """Inclusive at the boundary, and pinned so an off-by-one comparison is caught."""
    sack = Detection(bbox=(0.0, 0.0, 10.0, 10.0), confidence=0.9, class_name="sack")
    # Chosen so IoU is exactly 0.5: a 10x10 box and a 10x10 box sharing 2/3 of their
    # union would be fiddly; two boxes with intersection 100 and union 200.
    human = Detection(bbox=(0.0, 0.0, 20.0, 10.0), confidence=0.9, class_name="human")
    assert iou(sack.bbox, human.bbox) == pytest.approx(0.5)
    kept = composite([sack], [human], veto=0.5).detect(FRAME)
    assert [d.class_name for d in kept] == ["human"]


def test_overlap_just_below_the_threshold_is_kept() -> None:
    sack = Detection(bbox=(0.0, 0.0, 10.0, 10.0), confidence=0.9, class_name="sack")
    human = Detection(bbox=(0.0, 0.0, 20.0, 10.0), confidence=0.9, class_name="human")
    kept = composite([sack], [human], veto=0.5001).detect(FRAME)
    assert sorted(d.class_name for d in kept) == ["human", "sack"]


def test_only_the_counted_class_is_vetoed() -> None:
    """The mill model's `vehicle` drives the session lifecycle, not a count, and a
    truck box legitimately contains every person in the bay."""
    truck = Detection(bbox=(0.0, 0.0, 100.0, 100.0), confidence=0.9, class_name="vehicle")
    human = Detection(bbox=(0.0, 0.0, 100.0, 100.0), confidence=0.9, class_name="human")
    out = composite([truck], [human]).detect(FRAME)
    assert sorted(d.class_name for d in out) == ["human", "vehicle"]


def test_a_low_confidence_human_is_not_evidence() -> None:
    """One standard of proof for "there is a person there". A `human` box below the
    floor that decides whether a person is worth drawing does not get to delete a
    count just because this use of it is invisible."""
    faint = Detection(
        bbox=THE_WORKER.bbox,
        confidence=CONTEXT_MIN_CONFIDENCE["human"] - 0.01,
        class_name="human",
    )
    out = composite([WORKER_AS_SACK], [faint]).detect(FRAME)
    assert [d.class_name for d in out] == ["sack"]


def test_the_nearest_person_decides_not_the_first() -> None:
    """A frame with several people must be judged on the one that matches, whatever
    order the context model returned them in."""
    far = Detection(bbox=(400.0, 200.0, 440.0, 260.0), confidence=0.9, class_name="human")
    out = composite([WORKER_AS_SACK], [far, THE_WORKER]).detect(FRAME)
    assert [d.class_name for d in out] == ["human", "human"]


# ── Switching it off, and the ways it can be absent ────────────────────────


def test_zero_disables_the_rule() -> None:
    out = composite([WORKER_AS_SACK], [THE_WORKER], veto=0.0).detect(FRAME)
    assert sorted(d.class_name for d in out) == ["human", "sack"]


def test_no_context_model_leaves_counting_exactly_as_it_was() -> None:
    detector = CompositeDetector(
        ScriptedDetector([[WORKER_AS_SACK]], loop_last=True), None, human_veto_iou=HUMAN_VETO_IOU
    )
    assert [d.class_name for d in detector.detect(FRAME)] == ["sack"]


def test_a_failing_context_model_does_not_stop_the_count() -> None:
    """FS-1204's rule already: the context model is decoration and counting is not.
    With the veto that has teeth — a crashing context model must leave the sack in,
    not veto it and not take the pipeline down."""

    class Exploding:
        model_version_name = "boom"

        def detect(self, image: np.ndarray) -> list[Detection]:
            raise RuntimeError("context model died")

    detector = CompositeDetector(
        ScriptedDetector([[WORKER_AS_SACK]], loop_last=True),
        Exploding(),  # type: ignore[arg-type]
        human_veto_iou=HUMAN_VETO_IOU,
    )
    assert [d.class_name for d in detector.detect(FRAME)] == ["sack"]


def test_a_context_model_with_no_human_floor_vetoes_nothing() -> None:
    """A class nobody measured cannot delete a count. `_admits` already refuses to
    DRAW an unfloored class; this is the same rule for the same reason."""
    detector = CompositeDetector(
        ScriptedDetector([[WORKER_AS_SACK]], loop_last=True),
        ScriptedDetector([[THE_WORKER]], loop_last=True),
        class_floors={"animal": 0.65},
        human_veto_iou=HUMAN_VETO_IOU,
    )
    assert [d.class_name for d in detector.detect(FRAME)] == ["sack"]


# ── The count must not depend on a checkbox ────────────────────────────────


def test_unticking_people_does_not_change_the_count() -> None:
    """The load-bearing one. `set_categories` decides which models RUN, and the veto
    needs human boxes — so with the veto tied to the People checkbox, unticking People
    would put the worker back into the count. A checkbox documented as unable to
    affect the count must not affect it.
    """
    sacks_only = composite([WORKER_AS_SACK], [THE_WORKER], categories=frozenset({"sack"}))
    out = sacks_only.detect(FRAME)
    assert [d.class_name for d in out] == [], "the worker must still be vetoed"


def test_unticking_people_still_hides_the_person_from_the_video() -> None:
    """...and the boxes fetched for the veto are not drawn. FS-1202 says an
    unselected category is not detected, not drawn and not counted; the veto is
    allowed to consult the evidence, not to put it on the screen."""
    sacks_only = composite([CARRIED_SACK], [THE_CARRIER], categories=frozenset({"sack"}))
    out = sacks_only.detect(FRAME)
    assert [d.class_name for d in out] == ["sack"]


def test_unticking_sacks_skips_the_veto_entirely() -> None:
    """With sacks not counted there is no count to protect, and the mill model does
    not run at all — so the veto must not be what drags the context model in."""
    people_only = composite([WORKER_AS_SACK], [THE_WORKER], categories=frozenset({"human"}))
    out = people_only.detect(FRAME)
    assert [d.class_name for d in out] == ["human"]


# ── The suppression has to be visible without a line per frame ─────────────


def test_the_vetoes_are_counted() -> None:
    """A worker standing in shot is vetoed on every frame he is in, so the record of
    it cannot be a log line each time — that is tens of thousands of identical lines
    an hour. It is a total instead, and a total of zero is a real answer."""
    detector = composite([WORKER_AS_SACK], [THE_WORKER])
    assert detector.vetoed_sacks == 0
    for _ in range(5):
        detector.detect(FRAME)
    assert detector.vetoed_sacks == 5


def test_nothing_is_counted_when_nothing_is_vetoed() -> None:
    detector = composite([CARRIED_SACK], [THE_CARRIER])
    detector.detect(FRAME)
    assert detector.vetoed_sacks == 0
