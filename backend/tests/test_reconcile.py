"""One truck, several cameras, one count — the reconciliation itself (SAC-117, FS-507).

The feature shipped with no test of its own: 300 lines of clustering, a new rank in both
renderings of the count rule, a finalise hook and a stored document, referenced by nothing.
An independent review found four real defects in it that a test would have caught, and each
of those defects has a test here named after what it did.

The cases that matter are not the happy path. They are:
  * two DIFFERENT sacks close in time must not be paired and then reported as agreement;
  * a REMOVE only one camera saw must not subtract a sack that is still on the truck;
  * the breakdown must add up to the figure printed beside it;
  * a load with one camera must fall through to the older rule rather than claim a
    cross-check that never happened.
"""

from __future__ import annotations

from app.services.reconcile import (
    DEFAULT_MIN_SINGLETON_CONFIDENCE,
    DEFAULT_WINDOW_S,
    CrossingEvent,
    cluster_crossings,
    reconcile,
)


def crossing(camera: int, ts: float, *, confidence: float = 0.9, kind: str = "LOAD"):
    return CrossingEvent(
        camera_id=camera,
        type=kind,  # type: ignore[arg-type]
        ts=ts,
        confidence=confidence,
        position=None,
    )


def both_saw(count: int, *, spacing: float = 5.0, skew: float = 0.2):
    """`count` sacks that BOTH cameras saw, at a realistic camera skew."""
    events = []
    for index in range(count):
        events.append(crossing(1, index * spacing))
        events.append(crossing(2, index * spacing + skew))
    return events


class TestCountingEachSackOnce:
    def test_two_cameras_seeing_the_same_three_sacks_report_three(self) -> None:
        result = reconcile(both_saw(3))
        assert result is not None
        assert (result.net, result.corroborated, result.single_camera) == (3, 3, 0)

    def test_a_sack_only_one_camera_saw_still_counts(self) -> None:
        """The ordinary case this feature exists for: the other camera was blocked."""
        result = reconcile([*both_saw(2), crossing(1, 40.0)])
        assert result is not None
        assert (result.net, result.corroborated, result.single_camera) == (3, 2, 1)

    def test_an_unconfident_lone_crossing_is_dropped_and_reported(self) -> None:
        """ "One camera saw it" has two causes — the other was blocked, or this one drew a
        false box — and confidence is the only discriminator available. The refusal is
        counted so the operator sees the margin instead of it being folded into the total."""
        result = reconcile([*both_saw(2), crossing(1, 40.0, confidence=0.30)])
        assert result is not None
        assert result.net == 2
        assert result.dropped == 1

    def test_a_load_watched_by_one_camera_is_not_reconciled_at_all(self) -> None:
        """None, not zero and not a one-camera Reconciliation: there is no cross-check to
        perform, and the caller must fall through to the older ranking."""
        assert reconcile([crossing(1, 0.0), crossing(1, 5.0)]) is None


class TestTheDefectsAReviewFound:
    """Each of these reproduces a defect that shipped, and fails if it returns."""

    def test_two_different_sacks_a_second_apart_are_not_paired(self) -> None:
        """**The window is sized on the CAMERAS' skew, not the sacks' spacing.**

        At 1.5 s it was wide enough to reach the NEXT sack: six sacks carried a second
        apart, three seen only by camera 1 and three only by camera 2, reconciled to THREE
        and reported "both cameras agreed on every one". Merging two real sacks and
        presenting the merge as corroboration is worse than either error alone.
        """
        interleaved = [crossing(1 if index % 2 == 0 else 2, index * 1.0) for index in range(6)]
        result = reconcile(interleaved)
        assert result is not None
        assert result.net == 6
        assert result.corroborated == 0
        assert "none corroborated" in result.note

    def test_a_lone_remove_does_not_subtract_a_sack_still_on_the_truck(self) -> None:
        """A REMOVE is held to a higher bar than a LOAD, deliberately.

        Ten sacks both cameras saw, plus two uncorroborated REMOVEs from one camera,
        reconciled to 8 — BELOW the highest-tally rule it outranks, for a truck holding 10.
        A one-camera REMOVE is the expected artefact of two cameras at different angles:
        one sees the bed edge crossed and the other does not.
        """
        events = [
            *both_saw(10),
            crossing(2, 100.0, kind="REMOVE"),
            crossing(2, 110.0, kind="REMOVE"),
        ]
        result = reconcile(events)
        assert result is not None
        assert result.net == 10
        assert result.removed == 0
        assert result.dropped == 2

    def test_a_remove_both_cameras_saw_does_subtract(self) -> None:
        """The other half: the bar is corroboration, not a refusal to ever subtract."""
        events = [
            *both_saw(10),
            crossing(1, 100.0, kind="REMOVE"),
            crossing(2, 100.2, kind="REMOVE"),
        ]
        result = reconcile(events)
        assert result is not None
        assert (result.loaded, result.removed, result.net) == (10, 1, 9)

    def test_the_breakdown_adds_up_to_the_figure_beside_it(self) -> None:
        """`corroborated` and `single_camera` were summed over LOAD **and** REMOVE clusters
        and then printed against `net`: "8 sacks … Both cameras saw 10; 2 were seen by one
        camera only" — twelve sightings described for a total of eight. An operator who
        checks the arithmetic of a count concludes the count is wrong."""
        events = [
            *both_saw(10),
            crossing(1, 200.0),
            crossing(1, 300.0, kind="REMOVE"),
            crossing(2, 300.2, kind="REMOVE"),
        ]
        result = reconcile(events)
        assert result is not None
        assert result.corroborated + result.single_camera == result.loaded

    def test_a_dropped_remove_is_not_called_unconfident(self) -> None:
        """The only reason a cluster could be dropped used to be low confidence. An
        uncorroborated REMOVE is dropped too and is usually perfectly confident.

        First fix: stop calling it unconfident. Round 2 went further — the two reasons are
        now counted and worded APART, because they are different claims about the truck (see
        `TestATruckEmptiedOutOfOneCamerasViewSaysSo`). So this asserts the specific sentence
        rather than a phrase true of both, and the "not unconfident" property it was written
        for still holds."""
        events = [*both_saw(3), crossing(2, 100.0, kind="REMOVE", confidence=0.99)]
        result = reconcile(events)
        assert result is not None
        assert result.dropped == 1
        assert result.dropped_unconfident == 0
        assert result.dropped_uncorroborated_remove == 1
        assert "unconfident" not in result.note
        assert "taken off by one camera only" in result.note


class TestTheClusteringItself:
    def test_a_busy_run_does_not_chain_into_one_cluster(self) -> None:
        """Every member is anchored to the SEED, not to the previous member. With chaining,
        sacks a window apart would single-link across a whole load and report a count of
        one."""
        step = DEFAULT_WINDOW_S * 0.9
        events = []
        for index in range(4):
            events.append(crossing(1, index * step))
            events.append(crossing(2, index * step + 0.05))
        result = reconcile(events)
        assert result is not None
        assert result.net == 4

    def test_two_crossings_from_ONE_camera_stay_two_sacks(self) -> None:
        """A cluster holds at most one event per camera. Two events from one camera are two
        crossings that camera's own engine decided were different sacks, and this module has
        no grounds to overrule the engine that watched them."""
        result = reconcile([crossing(1, 10.0), crossing(1, 10.1), crossing(2, 10.05)])
        assert result is not None
        assert result.net == 2

    def test_the_outcome_does_not_depend_on_input_order(self) -> None:
        import itertools

        events = both_saw(2)
        outcomes = {
            reconcile(list(order)).net  # type: ignore[union-attr]
            for order in itertools.permutations(events)
        }
        assert outcomes == {2}

    def test_load_and_remove_are_clustered_separately(self) -> None:
        """A sack going on and a sack coming off within the window are two facts about the
        load; merging them would net a real pair to nothing."""
        clusters = cluster_crossings(
            [crossing(1, 10.0), crossing(2, 10.1), crossing(1, 10.2, kind="REMOVE")]
        )
        assert {c.type for c in clusters} == {"LOAD", "REMOVE"}
        assert len(clusters) == 2

    def test_the_singleton_bar_is_the_engine_s_own_commit_gate(self) -> None:
        """A crossing that would have counted had one camera been alone is not made less
        real by a second camera missing it. A stricter bar here would mean a site LOSES
        counts by adding a camera."""
        from app.core.settings import load_settings

        assert DEFAULT_MIN_SINGLETON_CONFIDENCE == load_settings().pipeline.conf_commit

    def test_the_window_is_the_one_config_names(self) -> None:
        """F5, round 2. The confidence bar was pinned to config and the window was not, so
        `DEFAULT_WINDOW_S` could be moved 0.5 -> 0.9 with all 26 tests still green while
        `config.yaml` went on saying 0.5. A default and a config key that disagree mean the
        deployed behaviour depends on which one a caller happened to read."""
        from app.core.settings import load_settings

        assert DEFAULT_WINDOW_S == load_settings().pipeline.reconcile_window_s

    def test_two_sacks_a_second_apart_on_DIFFERENT_cameras_stay_two(self) -> None:
        """The window's real ceiling, and the version of this test that replaced a broken one.

        The first attempt put both crossings on ONE camera and claimed it bounded the window.
        It bounded nothing: a cluster takes at most one event per camera, so two same-camera
        events cannot merge at ANY window — the test passed at 2.9 s. Review caught it.

        The merge the window can actually cause is ACROSS cameras: camera A's sack N pairing
        with camera B's sack N+1. Two sacks 1.0 s apart, each seen by the other camera, must
        stay two.
        """
        events = [
            crossing(1, 0.0),
            crossing(2, 0.1),
            crossing(1, 1.0),
            crossing(2, 1.1),
        ]
        result = reconcile(events, window_s=DEFAULT_WINDOW_S)
        assert result is not None
        assert result.loaded == 2, "two sacks a second apart were merged into one"
        assert result.corroborated == 2


class TestTheSentenceAddsUpToTheFigureBesideIt:
    """F1, round 2. The breakdown is counted over the LOADS, so it sums to `loaded` and to
    nothing else. The earlier fix corrected the arithmetic and left `_note` printing the
    parts against `net`, which is the same defect one case over: any load with a
    corroborated REMOVE described more sightings than the figure it sat beside.

    These read `note`. The test this replaces asserted `corroborated + single == loaded` and
    never looked at the sentence it was named for, so it passed while the sentence was wrong.
    """

    def test_the_note_opens_on_what_went_on_not_the_net(self) -> None:
        # 11 on, 1 off, net 10 — the shape the old sentence broke on.
        events = []
        for i in range(11):
            t = i * 3.0
            events.append(crossing(1, t, kind="LOAD"))
            events.append(crossing(2, t + 0.2, kind="LOAD"))
        events.append(crossing(1, 100.0, kind="REMOVE"))
        events.append(crossing(2, 100.2, kind="REMOVE"))
        result = reconcile(events, window_s=0.5)
        assert result is not None
        assert (result.loaded, result.removed, result.net) == (11, 1, 10)
        assert result.corroborated + result.single_camera == result.loaded
        # The sentence opens on 11 and states the removal, so 10 is explained rather than
        # contradicted. "10 sacks ... Both cameras saw 11" was the defect.
        assert result.note.startswith("11 sacks put on")
        assert "1 taken off again." in result.note

    def test_every_number_in_the_note_is_one_the_figures_support(self) -> None:
        events = []
        for i in range(6):
            t = i * 3.0
            events.append(crossing(1, t, kind="LOAD"))
            events.append(crossing(2, t + 0.2, kind="LOAD"))
        events.append(crossing(1, 200.0, kind="LOAD"))  # one camera alone, confident
        result = reconcile(events, window_s=0.5)
        assert result is not None
        assert result.note.startswith(f"{result.loaded} sacks put on")
        assert f"saw {result.corroborated}" in result.note


class TestATruckEmptiedOutOfOneCamerasViewSaysSo:
    """F6, round 2. The REMOVE asymmetry keeps the figure from being dragged down by one
    camera's word — but it created a second way to be wrong, and `dropped` could not tell it
    from the first. Ten sacks loaded and then taken off where only one camera could see
    produced the byte-identical breakdown to ten low-confidence false LOADs, and the page
    read "10 put on, 0 taken off" for a truck that went out empty.
    """

    @staticmethod
    def _emptied_out_of_view():  # noqa: ANN205
        events = []
        for i in range(10):
            t = i * 3.0
            events.append(crossing(1, t, kind="LOAD"))
            events.append(crossing(2, t + 0.2, kind="LOAD"))
        # Confident REMOVEs, one camera only — the other camera's angle cannot see the far
        # side of the bed.
        for i in range(10):
            events.append(crossing(1, 200.0 + i * 3.0, confidence=0.95, kind="REMOVE"))
        return reconcile(events, window_s=0.5)

    def test_the_uncorroborated_removes_are_counted_apart_from_the_unconfident_ones(
        self,
    ) -> None:
        result = self._emptied_out_of_view()
        assert result is not None
        assert result.dropped_uncorroborated_remove == 10
        assert result.dropped_unconfident == 0
        # The total is still available, because "the margin on this figure" is a real thing
        # to want. It is just no longer the only thing.
        assert result.dropped == 10

    def test_the_note_says_the_figure_may_read_high_and_points_at_the_correction(self) -> None:
        result = self._emptied_out_of_view()
        assert result is not None
        assert "taken off by one camera only and are still counted here" in result.note
        assert "correct this load" in result.note

    def test_it_is_distinguishable_from_ten_unconfident_loads(self) -> None:
        """The defect exactly: two different things about the truck, one indistinguishable
        payload. Compared on the SERVED document, not on the dataclass, because the served
        document is all a screen has."""
        emptied = self._emptied_out_of_view()
        events = []
        for i in range(10):
            t = i * 3.0
            events.append(crossing(1, t, kind="LOAD"))
            events.append(crossing(2, t + 0.2, kind="LOAD"))
        for i in range(10):
            events.append(crossing(1, 200.0 + i * 3.0, confidence=0.2, kind="LOAD"))
        unconfident = reconcile(events, window_s=0.5)
        assert emptied is not None and unconfident is not None
        assert emptied.as_json() != unconfident.as_json()
        assert emptied.note != unconfident.note


class TestTheStatesTheNoteWasNeverAskedAbout:
    """Round 4 measured the note's coverage: 55 calls across 18 states, and THREE states
    never reached at all — `loaded == 0`, `single == 1 and corroborated == 0`, and
    `camera_count > 2`. Two of this branch's own `_note` fixes were therefore unkilled, and
    the fixture that produced round 3's contradiction was deleted by round 3's own fold
    without a replacement.

    These are the states, asserted on the SENTENCE. A test that reads the fields and not the
    words is how a wrong sentence survives four reviews.
    """

    def test_nothing_loaded_and_a_removal_only_one_camera_saw(self) -> None:
        # The state that produced round 3's "are still counted here" over a figure of zero.
        result = reconcile(
            [
                crossing(1, 1.0, kind="REMOVE", confidence=0.99),
                crossing(2, 500.0, kind="REMOVE", confidence=0.99),
            ],
            window_s=DEFAULT_WINDOW_S,
        )
        assert result is not None
        assert result.loaded == 0
        assert "still counted here" not in result.note
        assert "nothing corroborating" in result.note

    def test_nothing_loaded_and_a_corroborated_removal_does_not_say_again(self) -> None:
        # A truck that arrived loaded and was emptied. "3 taken off AGAIN" presumes they went
        # on during this load, and they did not.
        events = []
        for i in range(3):
            events.append(crossing(1, i * 10.0, kind="REMOVE", confidence=0.9))
            events.append(crossing(2, i * 10.0 + 0.2, kind="REMOVE", confidence=0.9))
        result = reconcile(events, window_s=DEFAULT_WINDOW_S)
        assert result is not None
        assert (result.loaded, result.removed, result.net) == (0, 3, -3)
        assert "taken off." in result.note
        assert "again" not in result.note

    def test_one_sack_seen_by_one_camera_alone_is_not_called_crossings(self) -> None:
        events = [crossing(1, 0.0), crossing(2, 500.0)]
        result = reconcile(events, window_s=DEFAULT_WINDOW_S)
        assert result is not None
        assert (result.corroborated, result.single_camera) == (0, 2)
        # Two here; the singular is exercised below through `_note` directly, because the
        # clustering cannot produce single == 1 with two cameras both contributing.
        assert "2 crossings, none corroborated" in result.note

    def test_the_singular_of_that_sentence(self) -> None:
        from app.services.reconcile import _note

        note = _note(
            camera_count=2,
            loaded=1,
            removed=0,
            corroborated=0,
            single=1,
            dropped_unconfident=0,
            dropped_uncorroborated_remove=0,
        )
        assert "1 crossing, none corroborated" in note
        assert "1 crossings" not in note

    def test_three_cameras_are_not_called_both(self) -> None:
        """`camera_count > 2` was never reached. With three cameras a corroborated sack is one
        TWO OR MORE saw, not one all three did, so "Both cameras saw" is both ungrammatical
        and a stronger claim than the clustering makes."""
        from app.services.reconcile import _note

        note = _note(
            camera_count=3,
            loaded=10,
            removed=0,
            corroborated=8,
            single=2,
            dropped_unconfident=0,
            dropped_uncorroborated_remove=0,
        )
        assert "Both cameras" not in note
        assert "More than one camera saw 8" in note
