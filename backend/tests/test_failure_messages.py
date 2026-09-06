"""A failure has to say what it was and what to do about it.

The audit behind this file is `docs/failure-messages.md`. Two fixes are pinned here, and
each of them is the same defect in a different place: **the system worked out a specific
diagnosis, wrote it for an operator, and then threw it away before any screen could show
it.** That is the shape of the fault that cost a day on a camera, so these tests assert on
what a person actually reads and never on the fact that a function was called.

* **FS-104 — a camera's banners.** Everything that stops a camera worker used to reach the
  dashboard as one sentence: *"Camera Offline — Sack Count May Be Incomplete"*. Measured, by
  running the real `camera_worker.run()` in a real child process with no detector weights:
  the row went to `OFFLINE`, the log line was `camera_worker_stopped` — the same line a
  deliberate stop writes — and `NoModelAvailable`, a paragraph naming the three places it
  looked and what to run, went to stderr and nowhere else. So the operator was sent to the
  cable for a missing file on the server.

* **FS-1301 — object storage.** `build_object_store` refuses when the store is switched on
  without credentials, which is the shipped `config.yaml` against a `.env` whose
  placeholders were never replaced. It refuses inside a FastAPI *dependency*, so the
  carefully written 409 in the route was unreachable and the measured answer was **`500`,
  body `Internal Server Error`, not even JSON.**

`tests/test_camera_worker_process.py` is the neighbour of the last class here and says why a
process test is the only thing that can cover `run()`: the body carries `# pragma: no cover`
because it is an entry point, so an in-process test passes whether or not the handler is
wired up at all.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.core.db import make_session_factory
from app.models import Camera, LoadingArea, SystemState
from app.services.recovery import WORKER_FAULT_KEY
from app.vision.health import BANNER_OFFLINE, BANNER_WAITING
from tests.dbutil import fresh_migrated_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]

#: A fault sentence with the shape a real one has: the diagnosis, then what to do.
A_FAULT = (
    "no detector weights found. Looked at: config model.active, the active row in "
    "model_versions, and models/. Train one or register one with training/register.py "
    "--activate. This camera has stopped counting until that is fixed."
)


@pytest.mark.postgres
class TestTheScreenIsToldWhyAWorkerStopped:
    """FS-104. A recorded fault is the sentence, in place of the one about the cable."""

    @pytest.fixture(scope="class")
    @classmethod
    def factory(cls) -> Any:
        return make_session_factory(fresh_migrated_engine(os.environ["DATABASE_URL"]))

    def _camera(self, factory: Any, *, status: str = "OFFLINE", fault: object = None) -> int:
        with factory() as db:
            area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            camera = Camera(
                name=f"Cam {uuid4().hex[:8]}",
                area_id=area.id,
                stream_url="rtsp://camera.invalid/live",
                is_primary=True,
                status=status,
            )
            db.add(camera)
            db.flush()
            if fault is not None:
                db.add(SystemState(key=WORKER_FAULT_KEY.format(camera_id=camera.id), value=fault))
            db.commit()
            return int(camera.id)

    def _banners(self, factory: Any, camera_id: int, *, no_worker: bool = False) -> list[str]:
        from app.api.routers.system import _banners_for, _camera_faults, _waiting_cameras
        from app.core.settings import load_settings

        settings = load_settings()
        with factory() as db:
            camera = db.get(Camera, camera_id)
            assert camera is not None
            return _banners_for(
                camera,
                settings,
                waiting=camera_id in _waiting_cameras(db, [camera_id]),
                fault=_camera_faults(db, [camera_id]).get(camera_id),
                no_worker=no_worker,
            )

    def test_the_fault_is_the_sentence_the_operator_reads(self, factory: Any) -> None:
        camera_id = self._camera(factory, fault={"fault": A_FAULT, "at": "2026-01-01T00:00:00Z"})
        assert A_FAULT in self._banners(factory, camera_id)

    def test_it_replaces_the_sentence_about_the_camera(self, factory: Any) -> None:
        """The whole fix. Underneath the offline banner it would be underneath the words
        that send somebody to the cable — and "Camera Offline" is a false claim about a
        camera sitting there perfectly reachable with no detector file on the server."""
        camera_id = self._camera(factory, fault={"fault": A_FAULT, "at": "2026-01-01T00:00:00Z"})
        assert BANNER_OFFLINE not in self._banners(factory, camera_id)

    def test_a_fault_outranks_waiting_for_the_phone(self, factory: Any) -> None:
        """Both flags can be set: a worker that fails on restart leaves whatever the last
        one wrote. The fault is the newer and the more specific of the two, and "press
        start on the phone" is the wrong instruction for a worker that cannot start."""
        from app.services.recovery import WAITING_KEY

        camera_id = self._camera(factory, fault={"fault": A_FAULT, "at": "x"})
        with factory() as db:
            db.add(
                SystemState(key=WAITING_KEY.format(camera_id=camera_id), value={"waiting": True})
            )
            db.commit()
        banners = self._banners(factory, camera_id)
        assert A_FAULT in banners
        assert BANNER_WAITING not in banners

    def test_no_fault_leaves_the_old_sentence_exactly_where_it_was(self, factory: Any) -> None:
        camera_id = self._camera(factory, fault=None)
        assert BANNER_OFFLINE in self._banners(factory, camera_id)

    def test_a_camera_that_is_working_is_told_nothing(self, factory: Any) -> None:
        """A fault must not survive its own repair. The worker clears the row once startup
        gets past the point of it; this is the other half — a camera reporting `OK` is not
        given a fault sentence even if a stale row is still there."""
        camera_id = self._camera(factory, status="OK", fault={"fault": A_FAULT, "at": "x"})
        assert self._banners(factory, camera_id) == []

    @pytest.mark.parametrize(
        "value",
        [
            {"fault": "   "},
            {"fault": ""},
            {"fault": None},
            {"junk": 1},
            "not a mapping at all",
        ],
        ids=["blank", "empty", "null", "wrong-key", "not-a-dict"],
    )
    def test_an_unusable_row_falls_back_rather_than_rendering_nothing(
        self, factory: Any, value: object
    ) -> None:
        """The value is JSONB a person can edit with `psql`, and an empty banner renders as
        a message that failed to load — a new way of saying nothing, which is what this
        whole exercise is against. Anything unusable falls back to the truthful,
        less specific sentence."""
        camera_id = self._camera(factory, fault=value)
        assert BANNER_OFFLINE in self._banners(factory, camera_id)

    def test_no_worker_joins_the_offline_sentence_rather_than_replacing_it(
        self, factory: Any
    ) -> None:
        """Unlike a fault. These two do not contradict each other — one says the count may
        be incomplete, the other says a service is not running rather than a cable being
        out — and FS-104's wording is only displaced by a sentence that makes it untrue."""
        from app.api.routers.system import BANNER_NO_WORKER

        banners = self._banners(factory, self._camera(factory), no_worker=True)
        assert BANNER_OFFLINE in banners
        assert BANNER_NO_WORKER in banners

    def _listed(self, factory: Any, monkeypatch: Any, camera_id: int) -> Any:
        """One camera as `/api/cameras` reports it, with no worker beating for it.

        Through the endpoint the dashboard actually reads. `/api/cameras` is what the Live
        and Grid screens fetch and `/api/health` is fetched by nothing in the dashboard, so a
        sentence built only by `/api/health` reaches no screen at all — which is what had
        happened to the no-worker one.
        """
        import app.api.routers.system as system
        from app.core.settings import load_settings

        monkeypatch.setattr(
            system,
            "_worker_liveness",
            lambda _s, ids: dict.fromkeys([f"camera-worker:{cid}" for cid in ids], False),
        )
        with factory() as db:
            rows = system.list_cameras(db=db, settings=load_settings())
        return next(row for row in rows if row.id == camera_id)

    def test_the_camera_list_carries_the_fault(self, factory: Any, monkeypatch: Any) -> None:
        camera_id = self._camera(factory, fault={"fault": A_FAULT, "at": "x"})
        entry = self._listed(factory, monkeypatch, camera_id)
        assert A_FAULT in entry.banners
        assert BANNER_OFFLINE not in entry.banners

    def test_the_camera_list_says_a_service_is_not_running(
        self, factory: Any, monkeypatch: Any
    ) -> None:
        """With no fault recorded, so the no-worker sentence is the specific thing known.

        Separate from the test above rather than folded into it, and the separation is what
        makes either of them worth having: with a fault set, the fault replaces the offline
        sentence and whether the no-worker one was built at all is unobservable. Measured —
        wiring `no_worker=False` into `list_cameras` left the whole suite passing until this
        case existed.
        """
        from app.api.routers.system import BANNER_NO_WORKER

        entry = self._listed(factory, monkeypatch, self._camera(factory, status="OK"))
        # OK in the row, OFFLINE in the response: the override is the point.
        assert entry.status == "OFFLINE"
        assert BANNER_OFFLINE in entry.banners
        assert BANNER_NO_WORKER in entry.banners

    def test_the_health_response_also_says_a_service_is_not_running(
        self, factory: Any, monkeypatch: Any
    ) -> None:
        """`/api/health` keeps its own sentence too, and its status override still applies.

        Pinned because that endpoint was restructured to build its banners from the corrected
        status rather than patch them afterwards. It has to keep answering the way it did: a
        camera stored `OK` whose worker is not beating is reported `OFFLINE` with the
        no-worker sentence, and the offline sentence stays beside it.

        Deliberately silent about `analysis_fps`. The two endpoints differ there on purpose —
        this is the diagnostic surface and reports the last rate a dead worker managed, while
        `/api/cameras` withholds it as a measurement nobody took. Checked, and left as it is.
        """
        import app.api.routers.system as system
        from app.api.routers.system import BANNER_NO_WORKER
        from app.core.settings import load_settings

        camera_id = self._camera(factory, status="OK")
        monkeypatch.setattr(
            system,
            "_worker_liveness",
            lambda _s, ids: dict.fromkeys([f"camera-worker:{cid}" for cid in ids], False),
        )
        with factory() as db:
            reported = next(
                row
                for row in system.health(db=db, settings=load_settings()).cameras
                if row.id == camera_id
            )
        assert reported.status == "OFFLINE"
        assert BANNER_OFFLINE in reported.banners
        assert BANNER_NO_WORKER in reported.banners


class TestOneSentencePerFault:
    """FS-104. `fault_sentence` turns whatever stopped a worker into words.

    Three tiers, and the tiers matter more than the wording: a fault whose own message was
    written for an operator must be passed through, and a fault whose message is machinery
    must not be.
    """

    def test_a_missing_detector_keeps_its_own_words(self) -> None:
        """`NoModelAvailable` names where it looked and what to run. That is the part that
        can be acted on, and re-wording it is exactly the mistake this file is about."""
        from app.vision.camera_worker import fault_sentence
        from app.vision.model_resolve import NoModelAvailable

        said = fault_sentence(NoModelAvailable("no detector weights found. Looked at: models/"))
        assert "no detector weights found" in said
        assert "Looked at: models/" in said

    def test_a_broken_config_keeps_its_own_words(self) -> None:
        from app.core.settings import SettingsError
        from app.vision.camera_worker import fault_sentence

        said = fault_sentence(SettingsError("config invalid (config/config.yaml): fsm.t_confirm_s"))
        assert "config/config.yaml" in said
        assert "fsm.t_confirm_s" in said

    def test_every_sentence_says_the_camera_has_stopped_counting(self) -> None:
        """The one fact none of the faults can know about itself, and the one an operator
        needs first: is anything still being counted here."""
        from app.core.settings import SettingsError
        from app.vision.camera_worker import fault_sentence
        from app.vision.model_resolve import NoModelAvailable

        for exc in [NoModelAvailable("x"), SettingsError("y"), RuntimeError("z")]:
            assert "stopped counting" in fault_sentence(exc)

    def test_a_database_fault_says_it_is_not_the_camera(self) -> None:
        """`connection to server at "db" (172.18.0.2), port 5432 failed` is true and is not
        what a mill reads. What they need is that nobody has to touch the camera."""
        from sqlalchemy.exc import OperationalError

        from app.vision.camera_worker import fault_sentence

        said = fault_sentence(OperationalError("SELECT 1", {}, Exception("could not connect")))
        assert "Nothing is wrong with the camera" in said
        assert "database is not answering" in said

    def test_an_unrecognised_fault_still_says_where_to_look(self) -> None:
        """Thin on purpose. An unrecognised fault has no sentence and inventing one would
        be guessing at the fix — but it can still say the camera is not the problem and
        name the log line that finds the traceback, which beats "Camera Offline"."""
        from app.vision.camera_worker import fault_sentence

        said = fault_sentence(ZeroDivisionError("division by zero"))
        assert "not in the camera" in said
        assert "ZeroDivisionError" in said
        assert "camera_worker_fault" in said


@pytest.mark.postgres
class TestTheWorkerWritesWhyItStopped:
    """FS-104, through the process boundary — the only place `run()`'s handler is real.

    `run()` is `# pragma: no cover`, so an in-process test of the fault path would pass
    against a build where `run()` has no `except Exception` at all. This spawns the real
    `run()`, makes `build_pipeline` raise the way a missing model file makes it raise, and
    then reads the database an operator's dashboard reads.
    """

    CHILD = r"""
import sys

import app.vision.camera_worker as worker
from app.vision.model_resolve import NoModelAvailable

def build_pipeline(settings, factory, camera, session_id):
    raise NoModelAvailable(
        "no detector weights found. Looked at: config model.active (set to 'auto'), "
        "the active row in model_versions, and models/. Register one with "
        "training/register.py --activate."
    )

worker.build_pipeline = build_pipeline
worker.run(int(sys.argv[1]))
"""

    #: The same worker, starting successfully. Only the pipeline is stubbed — everything the
    #: clean-start path touches is real, including the `clear_fault` call under test.
    #:
    #: `iter_frames` returns immediately, so `run()` walks straight through the frame loop to
    #: its `finally`. That is the shortest real successful start there is.
    CHILD_OK = r"""
import sys

import app.vision.camera_worker as worker


class StubDetector:
    # SAC-103: run() publishes pipeline.detector's model name; a faithful stub carries one.
    model_version_name = "scripted-test-detector"
    fallback_active = False


class StubPipeline:
    def __init__(self):
        self.sink = None
        self.health = None
        self.source = object()
        self.detector = StubDetector()
        self.session_id = worker.NO_SESSION
        self.opening_counters = (0, 0)
        self.retain = 512
        self.calibration = None

    def seed_counters(self, loaded, removed):
        pass

    def iter_frames(self, result):
        return iter(())


worker.build_pipeline = lambda settings, factory, camera, session_id: StubPipeline()
worker.run(int(sys.argv[1]))
"""

    @pytest.fixture(scope="class")
    @classmethod
    def engine(cls) -> Any:
        return fresh_migrated_engine(os.environ["DATABASE_URL"])

    @staticmethod
    def _spawn(engine: Any, program: str, tmp_path: Path, *, fault: str | None) -> Any:
        """One camera, optionally already carrying a fault, and one real worker over it."""
        with make_session_factory(engine)() as db:
            area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            camera = Camera(
                name=f"Cam {uuid4().hex[:8]}",
                area_id=area.id,
                stream_url="rtsp://camera.invalid/live",
                is_primary=True,
                status="OK",
            )
            db.add(camera)
            db.flush()
            if fault is not None:
                db.add(
                    SystemState(
                        key=WORKER_FAULT_KEY.format(camera_id=camera.id),
                        value={"fault": fault, "at": "2026-01-01T00:00:00Z"},
                    )
                )
            db.commit()
            camera_id = int(camera.id)

        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [sys.executable, "-c", program, str(camera_id)],
            cwd=str(BACKEND_DIR),
            env={
                **os.environ,
                "PYTHONPATH": str(BACKEND_DIR),
                "PYTHONUNBUFFERED": "1",
                "MEDIA_ROOT": str(tmp_path / "media"),
            },
            capture_output=True,
            text=True,
            timeout=180,
        )
        return camera_id, done

    @pytest.fixture(scope="class")
    @classmethod
    def crashed(cls, engine: Any, tmp_path_factory: Any) -> Any:
        """One child process, run once, and everything below reads its aftermath."""
        return cls._spawn(engine, cls.CHILD, tmp_path_factory.mktemp("worker-fault"), fault=None)

    @pytest.fixture(scope="class")
    @classmethod
    def started_cleanly(cls, engine: Any, tmp_path_factory: Any) -> Any:
        """A worker that starts, over a camera that already carries yesterday's fault."""
        return cls._spawn(engine, cls.CHILD_OK, tmp_path_factory.mktemp("worker-ok"), fault=A_FAULT)

    def _fault(self, engine: Any, camera_id: int) -> str | None:
        with engine.connect() as conn:
            value = conn.execute(
                sa.text("SELECT value FROM system_state WHERE key = :k"),
                {"k": WORKER_FAULT_KEY.format(camera_id=camera_id)},
            ).scalar_one_or_none()
        return None if value is None else value.get("fault")

    def test_the_reason_is_in_the_database_for_the_dashboard_to_read(
        self, engine: Any, crashed: Any
    ) -> None:
        """The outcome that matters, and the one that did not exist. Without it the only
        record of WHY is a traceback on the worker's stderr."""
        camera_id, done = crashed
        said = self._fault(engine, camera_id)
        assert said is not None, f"no fault recorded; stdout:\n{done.stdout}\n{done.stderr}"
        assert "no detector weights found" in said
        assert "training/register.py --activate" in said

    def test_the_camera_still_reports_offline(self, engine: Any, crashed: Any) -> None:
        """The status is unchanged by this fix and must stay so: nothing IS being counted.
        What changed is the sentence beside it."""
        camera_id, _ = crashed
        with engine.connect() as conn:
            status = conn.execute(
                sa.text("SELECT status FROM cameras WHERE id = :id"), {"id": camera_id}
            ).scalar_one()
        assert status == "OFFLINE"

    def test_the_log_distinguishes_a_crash_from_a_stop(self, crashed: Any) -> None:
        """`camera_worker_stopped` is what a clean SIGTERM writes, and it was all a crash
        wrote too — so the one line an on-call engineer greps for said a stop had happened
        when a worker had died of a missing file."""
        _, done = crashed
        assert "camera_worker_failed" in done.stdout, done.stdout
        assert "camera_worker_fault" in done.stdout, done.stdout

    def test_it_still_exits_non_zero_so_the_supervisor_backs_off(self, crashed: Any) -> None:
        """Reporting the fault must not swallow it. Restart-with-backoff is driven by the
        child's exit code, and a permanent fault that exits 0 is a worker the supervisor
        restarts for ever while treating each death as an ordinary stop."""
        _, done = crashed
        assert done.returncode != 0, done.stdout

    def test_a_worker_that_starts_clears_yesterdays_fault(
        self, engine: Any, started_cleanly: Any
    ) -> None:
        """A sentence about a problem that has been fixed points the operator at nothing.

        Through the process, because `run()` is where the clearing is wired and `run()` is
        `# pragma: no cover`. Measured: deleting the `reporter.clear_fault()` call from
        `run()` — the whole of this half of the fix — left every other test in this file
        passing, including the one that calls `clear_fault` directly. That test describes the
        method; this one tests that anything uses it.
        """
        camera_id, done = started_cleanly
        assert done.returncode == 0, f"a clean start exited {done.returncode}:\n{done.stderr}"
        assert self._fault(engine, camera_id) is None, (
            f"the fault outlived a successful start; stdout:\n{done.stdout}"
        )

    def test_a_worker_that_starts_is_not_reported_as_faulty(
        self, engine: Any, started_cleanly: Any
    ) -> None:
        """And the row it leaves behind is the ordinary one. It stops on the way out — this
        is a stub pipeline with no frames — so `OFFLINE` is the honest status, and what
        matters is that no fault sentence is attached to it."""
        camera_id, _ = started_cleanly
        with engine.connect() as conn:
            status = conn.execute(
                sa.text("SELECT status FROM cameras WHERE id = :id"), {"id": camera_id}
            ).scalar_one()
        assert status == "OFFLINE"
        assert self._fault(engine, camera_id) is None


@pytest.mark.postgres
class TestObjectStorageSaysWhichSettingIsMissing:
    """FS-1301. The specified 409, where a bare 500 was measured."""

    @pytest.fixture()
    def client(self, tmp_path: Any, monkeypatch: Any) -> Any:
        """An app whose store is switched ON with no credentials — the shipped default
        `config.yaml` against a `.env` nobody filled in, so it is what a new installation
        hits first."""
        from fastapi.testclient import TestClient

        from app.api import deps
        from app.api.main import create_app

        engine = fresh_migrated_engine(os.environ["DATABASE_URL"])
        media = tmp_path / "media"
        media.mkdir(exist_ok=True)
        base = deps.load_settings()
        settings = base.model_copy(
            update={
                "media_root": str(media),
                "minio_access_key": "",
                "minio_secret_key": "",
                "object_store": base.object_store.model_copy(update={"enabled": True}),
                "model": base.model.model_copy(update={"autoregister": False}),
            }
        )
        factory = make_session_factory(engine)
        deps.get_settings.cache_clear()
        deps._session_factory.cache_clear()  # noqa: SLF001
        original = deps.get_settings
        monkeypatch.setattr(deps, "_session_factory", lambda: factory)
        monkeypatch.setattr(deps, "get_settings", lambda: settings)
        app = create_app()
        app.dependency_overrides[original] = lambda: settings
        # `raise_server_exceptions=False` so a 500 comes back as a 500 instead of being
        # re-raised into the test. That is what made the original defect invisible: the
        # exception looked like a test error rather than the response a browser gets.
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client

    @pytest.mark.parametrize(
        ("method", "url"),
        [("POST", "/api/sessions/1/archive"), ("GET", "/api/sessions/1/archive.zip")],
    )
    def test_it_is_a_refusal_and_not_a_crash(self, client: Any, method: str, url: str) -> None:
        response = client.request(method, url)
        assert response.status_code == 409, f"{response.status_code}: {response.text[:200]}"

    def test_it_names_both_things_that_have_to_be_set(self, client: Any) -> None:
        """The measured body was the string `Internal Server Error`. The two variable names
        are the whole value of the message — an operator cannot fix a 500."""
        detail = client.post("/api/sessions/1/archive").json()["detail"]
        assert "MINIO_ACCESS_KEY" in detail
        assert "MINIO_SECRET_KEY" in detail
        assert "object_store.enabled" in detail

    def test_it_offers_the_way_out_for_a_mill_that_wants_no_archives(self, client: Any) -> None:
        """ "These are not set" is a diagnosis, not an instruction. Switching the store off
        is the right answer for an installation that does not keep archives, and nothing
        was telling anybody that."""
        detail = client.post("/api/sessions/1/archive").json()["detail"]
        assert ".env" in detail
        assert "false" in detail

    def test_it_says_counting_is_unaffected(self, client: Any) -> None:
        """A mill reading a refusal about storage must not conclude that counting has
        stopped. It has not: this is the downloadable copy of a load and nothing else."""
        detail = client.post("/api/sessions/1/archive").json()["detail"]
        assert "Counting is unaffected" in detail


@pytest.mark.postgres
class TestTheFaultDoesNotOutliveItsRepair:
    """A sentence about a problem that has been fixed is the same class of error as the
    problem: it points the operator somewhere there is nothing to find."""

    @pytest.fixture()
    def factory(self) -> Any:
        return make_session_factory(fresh_migrated_engine(os.environ["DATABASE_URL"]))

    def _reporter(self, factory: Any) -> Any:
        from app.core.settings import load_settings
        from app.vision.camera_worker import LiveReporter

        with factory() as db:
            area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
            db.add(area)
            db.flush()
            camera = Camera(
                name=f"Cam {uuid4().hex[:8]}",
                area_id=area.id,
                stream_url="rtsp://camera.invalid/live",
                is_primary=True,
                status="OFFLINE",
            )
            db.add(camera)
            db.commit()
            db.expunge(camera)
        return LiveReporter(load_settings(), factory, camera), int(camera.id)

    def _stored(self, factory: Any, camera_id: int) -> Any:
        with factory() as db:
            return db.get(SystemState, WORKER_FAULT_KEY.format(camera_id=camera_id))

    def test_a_fault_is_written_where_the_api_reads_it(self, factory: Any) -> None:
        reporter, camera_id = self._reporter(factory)
        reporter.set_fault(A_FAULT)
        row = self._stored(factory, camera_id)
        assert row is not None
        assert row.value["fault"] == A_FAULT

    def test_it_is_stamped_with_when_it_happened(self, factory: Any) -> None:
        reporter, camera_id = self._reporter(factory)
        reporter.set_fault(A_FAULT)
        assert self._stored(factory, camera_id).value["at"]

    def test_a_second_fault_replaces_the_first(self, factory: Any) -> None:
        """One row per camera. A history of faults is a log, and this is a banner."""
        reporter, camera_id = self._reporter(factory)
        reporter.set_fault(A_FAULT)
        reporter.set_fault("something else entirely. This camera has stopped counting.")
        assert "something else entirely" in self._stored(factory, camera_id).value["fault"]

    def test_starting_cleanly_forgets_it(self, factory: Any) -> None:
        """`run()` clears the fault once startup is past the point of it, so a missing model
        file fixed an hour ago is not still on the screen of a camera that is counting."""
        reporter, camera_id = self._reporter(factory)
        reporter.set_fault(A_FAULT)
        reporter.clear_fault()
        assert self._stored(factory, camera_id) is None

    def test_clearing_a_camera_that_never_had_one_is_not_an_error(self, factory: Any) -> None:
        """Every clean start calls this, so the ordinary case is the no-op."""
        reporter, camera_id = self._reporter(factory)
        reporter.clear_fault()
        assert self._stored(factory, camera_id) is None

    def test_a_blank_sentence_is_not_written(self, factory: Any) -> None:
        """An empty banner reads as a message that failed to load."""
        reporter, camera_id = self._reporter(factory)
        reporter.set_fault("   ")
        assert self._stored(factory, camera_id) is None

    def test_a_write_failure_does_not_replace_the_fault_with_its_own(self, factory: Any) -> None:
        """This runs on the way out of a crashing worker, so it must not raise.

        The most likely reason it fails is that the database is the thing that broke — which
        is *also* a fault worth reporting — and raising here would lose the original one and
        substitute a less useful one from the reporting code.

        Nothing half-written is left behind either: with no row, the API falls back to the
        truthful less specific sentence, which is the right degradation. Nothing asserted
        about the log line here — structlog's stream is bound when a logger is first used and
        both `caplog` and `capsys` measure empty in this file, so an assertion on it would be
        vacuous. It is covered where it is real: the child process above asserts
        `camera_worker_fault` on a real worker's real stdout.
        """
        reporter, camera_id = self._reporter(factory)

        def boom() -> Any:
            raise RuntimeError("the database went away too")

        reporter._factory = boom  # noqa: SLF001 - the failure under test is this call
        reporter.set_fault(A_FAULT)
        reporter._factory = factory  # noqa: SLF001 - read the row back with a working one
        assert self._stored(factory, camera_id) is None


def test_the_audit_document_exists_and_names_its_worst_finding() -> None:
    """The inventory is the deliverable, and a table nobody can find is not one.

    Pinned because the fixes in this file are only the top of it: the document is what says
    where the rest stands, and which rows were deliberately left alone.
    """
    doc = (BACKEND_DIR.parent / "docs" / "failure-messages.md").read_text(encoding="utf-8")
    assert "The single worst thing" in doc
    assert "Camera Offline" in doc
    # The two headings a reader needs to trust it: what was measured, and what was not.
    assert "NOT TRIGGERED" in doc
    assert "Left undone" in doc
