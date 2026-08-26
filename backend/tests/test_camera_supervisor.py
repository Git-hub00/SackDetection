"""Supervisor tests — the rescan noticing that a camera's row has moved.

This module is new, and the defect that caused it is the reason it exists at all: the
supervisor's decision logic had no test of any kind, `main` being one `while True` marked
`# pragma: no cover`, and the whole module compared nothing but the *list of camera ids*.

What that cost, measured on a local install against a real RTSP camera before the fix:

1. `PUT /api/cameras/1/calibration` with a traced truck bed → 200, stored, echoed back.
2. The next load → **0 sacks**, with the note *"the truck bed has not been marked out for
   this camera"* — the one sentence about that camera that had just stopped being true,
   and the exact instruction the operator had followed to get there.
3. Kill the worker by hand so it re-read the row → the next load counted 6.

FS-103 says a saved calibration takes effect immediately; nothing was going to restart
that worker, so it never took effect at all. The tests below are on the two pure helpers
the rescan uses, because those are what decide it: `_worker_signature` (what the worker
captured) and `_stale_workers` (which captured rows have since moved).
"""

from __future__ import annotations

from app.models import Camera
from app.vision.camera_supervisor import _camera_signatures, _stale_workers, _worker_signature

#: A bed the operator traced over part of the picture — the shape whose arrival is the
#: whole point of this rescan.
BED = [[0.02, 0.20], [0.40, 0.10], [0.46, 0.62], [0.04, 0.78]]


def _camera(**overrides: object) -> Camera:
    """A camera row as the supervisor reads it, unattached to any session."""
    fields: dict[str, object] = {
        "id": 1,
        "name": "Mill bay",
        "area_id": 1,
        "stream_url": "rtsp://192.0.2.2:8554/millcam",
        "kind": "RTSP",
        "is_primary": True,
        "counts_sacks": True,
        "detect_model": None,
        "calibration": None,
    }
    fields.update(overrides)
    return Camera(**fields)


def _with_bed(bed: list[list[float]] | None) -> Camera:
    current: dict[str, object] = {
        "loading_zone": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        "bed_band": {"y1": 0.1, "y2": 0.8},
        "saved_at": "2026-08-22T22:48:55.832435+00:00",
    }
    if bed is not None:
        current["fixed_bed_zone"] = bed
    return _camera(calibration={"current": current, "history": []})


class TestTracingTheBedReachesTheWorker:
    """FS-103: a saved calibration takes effect. The signature is how that happens."""

    def test_a_traced_bed_changes_the_signature(self) -> None:
        # The measured defect, as one assertion: these two rows are the same camera
        # before and after the operator drew the bed, and the supervisor could not tell
        # them apart. A worker started from the first kept counting zero against it.
        assert _worker_signature(_with_bed(None)) != _worker_signature(_with_bed(BED))

    def test_a_moved_bed_changes_the_signature(self) -> None:
        """Re-tracing is the operator's second attempt, and it has to arrive too.

        The first fix for this compared only *whether* a bed existed, which is right once
        and wrong for every correction after it — and a bed drawn in the wrong place is
        the likelier of the two mistakes.
        """
        moved = [[0.30, 0.30], [0.70, 0.30], [0.70, 0.70], [0.30, 0.70]]
        assert _worker_signature(_with_bed(BED)) != _worker_signature(_with_bed(moved))

    def test_re_saving_the_same_shapes_does_not_restart_the_worker(self) -> None:
        """A save that changed no shape must not cost the live view and the FSM's tracks.

        `saved_at` differs between these two rows, and the whole column would therefore
        differ. Only the three shapes the pipeline reads are compared, so an operator who
        opens the editor and presses save changes nothing.
        """
        again = _with_bed(BED)
        again.calibration = {
            **(again.calibration or {}),
            "current": {
                **((again.calibration or {})["current"]),
                "saved_at": "2026-08-23T09:00:00.000000+00:00",
            },
            "history": [{"fixed_bed_zone": BED}],
        }
        assert _worker_signature(_with_bed(BED)) == _worker_signature(again)

    def test_the_recalibration_notice_does_not_restart_the_worker(self) -> None:
        """FS-103's "recalibration recommended" is a notice for a screen, not a shape."""
        noticed = _with_bed(BED)
        noticed.calibration = {
            **(noticed.calibration or {}),
            "recalibration_recommended": "the stream changed; confirm the zone",
        }
        assert _worker_signature(_with_bed(BED)) == _worker_signature(noticed)

    def test_a_list_and_a_tuple_bed_are_the_same_bed(self) -> None:
        """JSONB hands back lists; a comparison that saw a shape move would restart the
        worker every 30 s forever, on a camera nobody had touched."""
        as_tuples = _with_bed(BED)
        current = dict((as_tuples.calibration or {})["current"])
        current["fixed_bed_zone"] = [tuple(point) for point in BED]
        as_tuples.calibration = {**(as_tuples.calibration or {}), "current": current}
        assert _worker_signature(_with_bed(BED)) == _worker_signature(as_tuples)


class TestTheOtherFieldsAWorkerCapturesOnce:
    """Each of these is read once by `camera_worker.run` and never re-read."""

    def test_a_corrected_address_changes_the_signature(self) -> None:
        # `PUT /api/cameras/{id}` re-probes and stores the URL that answered; the running
        # worker holds the address it opened. Without this, correcting a typo in a camera's
        # address leaves the worker on the broken one indefinitely.
        assert _worker_signature(_camera()) != _worker_signature(
            _camera(stream_url="rtsp://192.0.2.2:8554/other")
        )

    def test_turning_counting_on_changes_the_signature(self) -> None:
        # The sink is chosen at startup from `is_primary or counts_sacks`, so a camera
        # switched to counting keeps its ShadowSink and contributes nothing to any load
        # while the screen says "Counts sacks here: Yes".
        assert _worker_signature(
            _camera(is_primary=False, counts_sacks=False)
        ) != _worker_signature(_camera(is_primary=False, counts_sacks=True))

    def test_the_primary_flag_changes_the_signature(self) -> None:
        assert _worker_signature(_camera(is_primary=True)) != _worker_signature(
            _camera(is_primary=False)
        )

    def test_a_different_detector_changes_the_signature(self) -> None:
        assert _worker_signature(_camera()) != _worker_signature(
            _camera(detect_model="sack-detector-north-out-v1")
        )

    def test_moving_the_camera_to_another_loading_point_changes_the_signature(self) -> None:
        # The worker subscribes to one area's assignments. Left alone it would keep
        # committing this camera's counts to the loads of the point it used to be at.
        assert _worker_signature(_camera(area_id=1)) != _worker_signature(_camera(area_id=2))

    def test_renaming_a_camera_does_not_restart_the_worker(self) -> None:
        """The burned-in banner is re-read every frame, so a rename is already live."""
        assert _worker_signature(_camera(name="Mill bay")) == _worker_signature(
            _camera(name="Bay 1 dock")
        )


class TestWhichWorkersTheRescanReplaces:
    """`_stale_workers` picks the processes to replace, and nothing else."""

    def test_a_changed_row_is_replaced(self) -> None:
        started = {1: _worker_signature(_with_bed(None))}
        now = {1: _worker_signature(_with_bed(BED))}
        assert _stale_workers(now, started) == [1]

    def test_an_unchanged_row_is_left_alone(self) -> None:
        signature = _worker_signature(_with_bed(BED))
        assert _stale_workers({1: signature}, {1: signature}) == []

    def test_a_camera_with_no_worker_yet_is_not_reported(self) -> None:
        """It will be started from the current row by the loop, so there is nothing to
        replace — and terminating a process that does not exist would raise inside the
        rescan's `try`, which would silence the whole scan."""
        assert _stale_workers({1: _worker_signature(_camera())}, {}) == []

    def test_a_deleted_camera_is_not_reported(self) -> None:
        """The removal path owns that one. Reported here it would be terminated twice, and
        the second `children.pop` would be a KeyError."""
        started = {2: _worker_signature(_camera(id=2))}
        assert _stale_workers({}, started) == []

    def test_only_the_camera_that_changed_is_replaced(self) -> None:
        """The point of one process per camera: an edit to one must not interrupt three
        other cameras that are mid-load."""
        unchanged = _worker_signature(_camera(id=2, stream_url="rtsp://192.0.2.2:8554/two"))
        started = {1: _worker_signature(_with_bed(None)), 2: unchanged}
        now = {1: _worker_signature(_with_bed(BED)), 2: unchanged}
        assert _stale_workers(now, started) == [1]


class TestAddingACameraRepinsTheOnesAlreadyRunning:
    """F8, round 2. SAC-87's fix had ZERO coverage on this half — reverting the camera count
    out of the signature broke nothing.

    Threads are divided among the cameras sharing the host, so the divisor changes for EVERY
    camera the moment one is added. Without the count in each signature, the existing workers
    keep the split they were started with: add a third camera to two and you get two workers
    still taking half the machine each plus a third taking a third, which oversubscribes the
    box — the exact failure SAC-87 exists to remove, reintroduced by the fix's own blind spot.
    """

    @staticmethod
    def _fleet(factory, n):  # noqa: ANN001, ANN205
        from app.models import Camera as CameraRow
        from app.models import LoadingArea

        with factory() as db:
            db.query(CameraRow).delete()
            if db.get(LoadingArea, 1) is None:
                db.add(LoadingArea(id=1, name="Main gate"))
                db.flush()
            for i in range(1, n + 1):
                db.add(
                    CameraRow(
                        id=i,
                        name=f"Bay {i}",
                        area_id=1,
                        stream_url=f"rtsp://192.0.2.{i}:8554/cam",
                        kind="RTSP",
                        is_primary=(i == 1),
                        counts_sacks=True,
                    )
                )
            db.commit()

    def test_every_existing_signature_changes_when_a_camera_is_added(self, api_engine) -> None:  # noqa: ANN001
        from app.core.db import make_session_factory

        factory = make_session_factory(api_engine)
        self._fleet(factory, 5)
        before = _camera_signatures(factory)
        self._fleet(factory, 6)
        after = _camera_signatures(factory)
        shared = set(before) & set(after)
        assert len(shared) == 5
        assert all(before[cid] != after[cid] for cid in shared), (
            "the cameras already running kept their old thread split"
        )
        # And the rescan therefore replaces all five, not just the new one.
        assert sorted(_stale_workers(after, before)) == sorted(shared)

    def test_a_fleet_that_did_not_change_size_leaves_its_workers_alone(self, api_engine) -> None:  # noqa: ANN001
        """The other half: the count must not restart workers on every rescan. A signature
        that changed each pass would put the fleet in a permanent restart loop, and a restart
        mid-load is SAC-95."""
        from app.core.db import make_session_factory

        factory = make_session_factory(api_engine)
        self._fleet(factory, 3)
        first = _camera_signatures(factory)
        second = _camera_signatures(factory)
        assert first == second
        assert _stale_workers(second, first) == []
