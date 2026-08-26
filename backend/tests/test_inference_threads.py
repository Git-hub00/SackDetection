"""N camera workers must not each ask for the whole machine (SAC-87).

There is no code anywhere that divides an fps budget by the camera count — the division
is physical. Every configured camera gets its own worker process, and ONNX Runtime's CPU
provider, left to itself, sizes its thread pool from the machine's CORE COUNT. So four
workers on four cores run sixteen compute threads, and the loss is contention rather than
arithmetic: measured on 4 vCPU with two cameras, unpinned gave 2.20 and 2.26 fps (4.46
aggregate) where two threads each gave 3.43 and 3.27 (6.70 aggregate).

These tests pin the derivation and the fact that it reaches a real session. They do not
assert a throughput number: that is hardware, and a test that did would fail on a bigger
box for being right.
"""

from __future__ import annotations

from pathlib import Path

from app.core.settings import load_settings
from app.vision.detect import _session_options
from app.vision.model_meta import build_detector, resolve_inference_threads


def _active_weights() -> Path:
    """Whatever model this installation is configured to run.

    Resolved rather than named. The counting model is expected to be REPLACED — a better
    one is the whole point of the training pipeline — and a test that hard-coded today's
    filename would start failing on the day somebody swapped it, for a reason that has
    nothing to do with thread pools. `resolve_model_path` is the same function the workers
    use, so this follows the install.
    """
    from app.vision.model_resolve import resolve_model_path

    return Path(resolve_model_path(load_settings().model.active, None))


class TestHowManyThreadsOneCameraMayHave:
    def test_one_camera_is_left_unpinned(self) -> None:
        """0 means "let the library choose", and it is the right answer for a lone worker:
        one camera using the whole box measured 6.82 fps against 3.39 pinned to two, so
        narrowing the pool here would halve the only setup that clears the counting floor.
        """
        assert resolve_inference_threads(0, 1, cores=4) == 0

    def test_two_cameras_split_the_cores(self) -> None:
        assert resolve_inference_threads(0, 2, cores=4) == 2

    def test_more_cameras_than_cores_still_get_a_whole_thread_each(self) -> None:
        """Floored at 1: a fractional thread is not a thing, and 0 would silently mean
        "unpinned" — the opposite of what a crowded host needs."""
        assert resolve_inference_threads(0, 8, cores=4) == 1

    def test_one_thread_each_is_not_what_this_derives(self) -> None:
        """Guarding a wrong fix. One thread per camera reads like the obvious answer and
        measured WORSE than unpinned (2.05 and 1.93 fps for two cameras). The useful
        value is cores divided by cameras."""
        assert resolve_inference_threads(0, 2, cores=8) == 4

    def test_an_operator_number_wins(self) -> None:
        """A host that shares its cores with something this cannot see — another service,
        a VM neighbour — knows better than the derivation."""
        assert resolve_inference_threads(3, 1, cores=4) == 3
        assert resolve_inference_threads(1, 4, cores=64) == 1

    def test_the_shipped_config_derives_rather_than_fixes(self) -> None:
        """0 in config.yaml, so adding a second camera retunes itself. An operator having
        to know to edit a thread count after adding a camera is how a site ends up
        counting nothing and nobody knowing why."""
        assert load_settings().pipeline.inference_threads_per_camera == 0


class TestTheNarrowingReachesTheRealSession:
    def test_zero_asks_the_library_for_nothing(self) -> None:
        """`None` rather than a SessionOptions with a zero in it: ONNX treats 0 as "decide
        for me" too, but passing options we did not mean to set is how a default drifts."""
        assert _session_options(0) is None

    def test_a_positive_count_is_carried_into_the_options(self) -> None:
        options = _session_options(2)
        assert options is not None
        assert options.intra_op_num_threads == 2
        # One inter-op thread: this graph is a single sequential chain, so a pool for
        # parallel branches has nothing to run and only adds contention.
        assert options.inter_op_num_threads == 1

    def test_a_built_detector_carries_the_number_to_onnx(self) -> None:
        """The end of the wire. Built against the REAL shipped model, and the number is
        read back off the session ONNX actually created — not off the detector's own
        attribute, which would prove only that we stored it."""
        detector = build_detector(_active_weights(), intra_op_threads=2)
        assert detector.intra_op_threads == 2
        session = detector._load()
        assert session.get_session_options().intra_op_num_threads == 2

    def test_an_unpinned_detector_is_still_built_and_still_runs(self) -> None:
        """The default path must not have become conditional on the new argument."""
        detector = build_detector(_active_weights())
        assert detector.intra_op_threads == 0
        assert detector._load() is not None
