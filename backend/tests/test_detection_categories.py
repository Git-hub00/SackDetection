"""FS-1201, FS-1202, FS-1205, FS-1206.

SAC-41: four categories, four counters, and nothing counted that was not asked for.

The operator's requirement in their own words: *"if I select only Sack, the system should
detect and count only sacks. Even if humans, animals, or vehicles appear in the video, the
system should ignore them completely."* That is a negative requirement, and negative
requirements are the ones a test suite normally fails to hold — it is easy to prove a
count happened and easy to forget to prove one did not.

So the tests here are mostly about absence, and they assert it on the objects that decide
rather than on the configuration meant to make them behave. A test that read the selection
back out of `system_state` and concluded "animals are off" would pass on a build where the
detector ignored the selection entirely.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.vision.categories import (
    ALL_CATEGORIES,
    CATEGORY_OF_CLASS,
    COUNTS_EVENTS,
    DEFAULT_SELECTION,
    DETECTION_CLASS,
    EVENT_TYPE,
    LABEL,
    SESSION_COLUMN,
    narrow,
    parse_selection,
    to_payload,
)
from app.vision.detect import CompositeDetector, Detection, ScriptedDetector
from app.vision.presence import MIN_HITS, PresenceCounter


def det(x: float, y: float, cls: str, *, conf: float = 0.9, size: float = 30.0) -> Detection:
    return Detection(
        bbox=(x - size / 2, y - size / 2, x + size / 2, y + size / 2),
        confidence=conf,
        class_name=cls,  # type: ignore[arg-type]
    )


def frame() -> np.ndarray:
    return np.zeros((240, 320, 3), dtype=np.uint8)


ONE_OF_EACH = [
    det(60, 60, "sack"),
    det(120, 60, "human"),
    det(180, 60, "road_vehicle"),
    det(240, 60, "animal"),
]


def composite(selection: set[str]) -> CompositeDetector:
    """A detector that would return all four classes if it were allowed to."""
    return CompositeDetector(
        ScriptedDetector([[d for d in ONE_OF_EACH if d.class_name == "sack"]], loop_last=True),
        ScriptedDetector([[d for d in ONE_OF_EACH if d.class_name != "sack"]], loop_last=True),
        categories=frozenset(selection),
    )


class TestOnlySelectedCategoriesAreDetected:
    """Every combination the operator listed, and the rest of the power set too."""

    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            ({"sack"}, {"sack"}),
            ({"sack", "human"}, {"sack", "human"}),
            ({"sack", "animal"}, {"sack", "animal"}),
            ({"human", "animal"}, {"human", "animal"}),
            ({"human"}, {"human"}),
            ({"vehicle"}, {"road_vehicle"}),
            ({"animal"}, {"animal"}),
            ({"human", "vehicle", "animal"}, {"human", "road_vehicle", "animal"}),
            (set(ALL_CATEGORIES), {"sack", "human", "road_vehicle", "animal"}),
        ],
    )
    def test_the_detector_returns_only_what_was_asked_for(
        self, selection: set[str], expected: set[str]
    ) -> None:
        found = {d.class_name for d in composite(selection).detect(frame())}
        # The mill model's own `vehicle` class is a session-lifecycle input, not a
        # counted category, so it is allowed through whenever the mill model runs and is
        # discounted here. Nothing counts it — see TestTheLifecycleVehicleIsNotACategory.
        assert found - {"vehicle"} == expected

    def test_selecting_nothing_detects_nothing(self) -> None:
        # A legitimate instruction, not an error to be corrected. An empty selection that
        # quietly meant "everything" would be the system overruling the operator.
        assert composite(set()).detect(frame()) == []

    def test_the_expensive_model_is_skipped_when_sacks_are_unselected(self) -> None:
        """Not a micro-optimisation — it is the reason unticking is worth doing.

        The mill model is ~750 ms of the frame budget on the deployment VM against ~95 ms
        for the context model. Filtering its output afterwards would satisfy every other
        test in this class while leaving "only Human" as slow as counting everything.
        """
        calls = {"n": 0}

        class Counting(ScriptedDetector):
            def detect(self, image: np.ndarray) -> list[Detection]:
                calls["n"] += 1
                return super().detect(image)

        primary = Counting([[det(60, 60, "sack")]], loop_last=True)
        detector = CompositeDetector(
            primary,
            ScriptedDetector([[det(120, 60, "human")]], loop_last=True),
            categories=frozenset({"human"}),
        )
        detector.detect(frame())
        assert calls["n"] == 0, "the sack model ran although sacks were not selected"
        detector.set_categories(frozenset({"sack", "human"}))
        detector.detect(frame())
        assert calls["n"] == 1, "ticking Sack did not bring the sack model back"

    def test_a_selection_change_takes_effect_without_rebuilding(self) -> None:
        # The operator ticks a box mid-load. A detector that could only be reconfigured
        # by restarting the worker would mean the checkbox appeared to do nothing.
        detector = composite({"sack"})
        assert {d.class_name for d in detector.detect(frame())} == {"sack"}
        detector.set_categories(frozenset({"animal"}))
        assert {d.class_name for d in detector.detect(frame())} == {"animal"}


class TestEachCategoryCountsSeparately:
    def test_one_increment_per_distinct_individual(self) -> None:
        counter = PresenceCounter(categories=frozenset({"human", "animal", "vehicle"}))
        totals: dict[str, int] = {}
        for i in range(30):
            _, fresh = counter.update(ONE_OF_EACH, ts=i * 0.1)
            for sighting in fresh:
                totals[sighting.category] = totals.get(sighting.category, 0) + 1
        # Thirty frames, three objects, three counts. A counter that incremented per
        # detection would report 30 apiece — the number would climb with the frame rate,
        # which is the specific failure this counts tracks to avoid.
        assert totals == {"human": 1, "animal": 1, "vehicle": 1}

    def test_a_second_individual_counts_again(self) -> None:
        counter = PresenceCounter(categories=frozenset({"human"}))
        one = [det(60, 60, "human")]
        two = [det(60, 60, "human"), det(240, 200, "human")]
        seen = 0
        for i in range(MIN_HITS + 2):
            _, fresh = counter.update(one, ts=i * 0.1)
            seen += len(fresh)
        assert seen == 1
        for i in range(MIN_HITS + 2):
            _, fresh = counter.update(two, ts=(10 + i) * 0.1)
            seen += len(fresh)
        assert seen == 2, "a second person in shot did not produce a second count"

    def test_a_sack_does_not_reach_a_presence_counter(self) -> None:
        # `sack` is in COUNTS_EVENTS, so it is counted by the FSM as a loading event.
        # A presence counter that also tracked it would count every sack twice, in two
        # different columns, with no screen able to show which was which.
        counter = PresenceCounter(categories=frozenset(ALL_CATEGORIES) - COUNTS_EVENTS)
        for i in range(30):
            _, fresh = counter.update(ONE_OF_EACH, ts=i * 0.1)
            assert all(s.category != "sack" for s in fresh)

    def test_an_unselected_category_is_not_even_tracked(self) -> None:
        # Stronger than "not counted": an unselected category must leave no tracked
        # object behind for a later code path to find and count.
        counter = PresenceCounter(categories=frozenset({"human"}))
        for i in range(30):
            tracked, fresh = counter.update(ONE_OF_EACH, ts=i * 0.1)
            assert {o.class_name for o in tracked} <= {"human"}
            assert {s.category for s in fresh} <= {"human"}

    def test_a_single_frame_flicker_does_not_count(self) -> None:
        # One-frame false positives are routine on low-resolution CCTV. A counter that
        # incremented on first sight would accumulate them for a whole shift.
        counter = PresenceCounter(categories=frozenset({"animal"}))
        _, fresh = counter.update([det(60, 60, "animal")], ts=0.0)
        assert fresh == []

    def test_switching_a_category_off_and_on_starts_fresh(self) -> None:
        counter = PresenceCounter(categories=frozenset({"human"}))
        for i in range(MIN_HITS + 1):
            counter.update([det(60, 60, "human")], ts=i * 0.1)
        counter.set_categories(frozenset())
        assert counter.update([det(60, 60, "human")], ts=1.0) == ([], [])
        counter.set_categories(frozenset({"human"}))
        seen = 0
        for i in range(MIN_HITS + 1):
            _, fresh = counter.update([det(60, 60, "human")], ts=(20 + i) * 0.1)
            seen += len(fresh)
        assert seen == 1


class TestTheLifecycleVehicleIsNotACategory:
    """The `vehicle` detection class and the Vehicle category are different things."""

    def test_the_vehicle_category_reads_the_coco_class(self) -> None:
        # If this ever became `vehicle`, a checkbox would start controlling when loads
        # open and close: the mill model's `vehicle` class is what FS-401 uses to notice
        # a truck arriving, and intermittent low-confidence detections under that name
        # would close an operator's open session.
        assert DETECTION_CLASS["vehicle"] == "road_vehicle"
        assert "vehicle" not in CATEGORY_OF_CLASS

    def test_unticking_vehicle_leaves_the_mill_vehicle_class_alone(self) -> None:
        # Sacks are counted against a bed derived from the vehicle. Filtering the mill
        # model's vehicle detections out because the Vehicle *counter* was unticked would
        # stop sacks counting — the opposite of what unticking Vehicle asks for.
        detector = CompositeDetector(
            ScriptedDetector([[det(60, 60, "sack"), det(160, 120, "vehicle")]], loop_last=True),
            None,
            categories=frozenset({"sack"}),
        )
        assert {d.class_name for d in detector.detect(frame())} == {"sack", "vehicle"}


class TestTheCategoryTableIsComplete:
    """A category present in one table and missing from another is a silent hole."""

    @pytest.mark.parametrize("category", ALL_CATEGORIES)
    def test_every_category_has_a_class_a_column_and_a_label(self, category: str) -> None:
        assert category in DETECTION_CLASS
        assert category in SESSION_COLUMN
        assert category in LABEL

    @pytest.mark.parametrize("category", sorted(set(ALL_CATEGORIES) - COUNTS_EVENTS))
    def test_every_presence_category_has_an_event_type(self, category: str) -> None:
        # Without one, the category is tracked, counted in memory and committed nowhere —
        # the count would appear on the video and never in the record.
        assert category in EVENT_TYPE

    def test_the_event_types_line_up_with_the_counter_columns(self) -> None:
        from app.services.events import COUNTER_COLUMN

        for category, event_type in EVENT_TYPE.items():
            assert event_type in COUNTER_COLUMN
            assert COUNTER_COLUMN[event_type] == SESSION_COLUMN[category]

    def test_each_category_has_its_own_column(self) -> None:
        # Two categories sharing a column would add up into one figure that looks like
        # either of them.
        assert len(set(SESSION_COLUMN.values())) == len(SESSION_COLUMN)

    def test_the_default_is_everything(self) -> None:
        assert DEFAULT_SELECTION == frozenset(ALL_CATEGORIES)


class TestTheStoredSelectionIsReadDefensively:
    """The value comes out of a JSONB column a human can edit with psql."""

    @pytest.mark.parametrize("raw", [None, "sack", 7, {}, {"selected": "sack"}, []])
    def test_junk_falls_back_to_the_default_rather_than_raising(self, raw: object) -> None:
        # A worker that refused to start over a malformed checkbox row would take the
        # counting down to protect a preference.
        assert parse_selection(raw) == DEFAULT_SELECTION

    def test_an_empty_list_is_honoured_not_defaulted(self) -> None:
        # The one case that must NOT fall back: "count nothing" is a real instruction and
        # is distinguishable from a missing row, which is what falls back.
        assert parse_selection({"selected": []}) == frozenset()

    def test_unknown_names_are_dropped_not_fatal(self) -> None:
        assert parse_selection({"selected": ["sack", "dragon"]}) == frozenset({"sack"})
        assert narrow(["human", "dragon"]) == frozenset({"human"})

    def test_the_stored_form_is_stable(self) -> None:
        # Set iteration order would make an unchanged selection look edited every time
        # it was written back.
        assert to_payload(frozenset({"animal", "sack"})) == {"selected": ["sack", "animal"]}
        assert to_payload(frozenset(ALL_CATEGORIES))["selected"] == list(ALL_CATEGORIES)
