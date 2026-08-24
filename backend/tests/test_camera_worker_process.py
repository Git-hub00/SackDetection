"""The camera worker as a *process*: a stop must reach the shutdown path.

Why this is a separate module from `test_camera_worker.py`, and why it spawns a real
process. The SIGTERM fix has two halves:

1. what the handler raises — pinned by `test_camera_worker.py::TestStoppingSaysSo`;
2. that `run()` installs it, before the phases where a stop actually arrives.

The second half is the load-bearing one, and nothing checked it. `run()` carries
`# pragma: no cover` because it is a process entry point, so no in-process test reaches
the line that wires the handler up. **Measured:** deleting the `_stop_on_sigterm()` call
from `run()` — the entire fix, disconnected — left the backend suite byte-identical to
its baseline (1565 passed, 5 skipped, 1 deselected, both before and after). Tests that
cannot fail when the mechanism is removed are a description of the mechanism, not a test
of it. With this module in place the same deletion fails all five tests below.

So each test here spawns `run()` in a real process, sends it a real `SIGTERM`, and
asserts only on what an operator can see afterwards:

* `Camera.status` is `OFFLINE` in the database — the dashboard's dot;
* `camera_worker_stopped` is on stdout — the line an on-call engineer greps for;
* the process exits 0 with no traceback — a stop is not a crash, and the supervisor
  logs `camera_worker_died` with an exit code for anything else.

Parametrised over *when* the signal lands, because that is the other half of the bug
(SAC-68 finding 7): the handler was installed at the top of `run()` but the
`try/except/finally` began ~120 lines later, so a stop during startup — `load_settings`,
`make_engine`, `build_pipeline`'s model load, adopting an open session — raised
`KeyboardInterrupt` straight out of `run()` past no `finally` at all. That window is not
theoretical: `build_pipeline` loads two ONNX models totalling ~187 MB and is where a
worker spends much of its first few seconds, and Docker's default stop grace is 10 s.

Not marked `slow`: each case is one short-lived child, signalled the moment it reports
having reached the phase under test, so the module costs a few seconds of process
startup rather than any wall-clock wait.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

BACKEND_DIR = Path(__file__).resolve().parents[1]

#: Ceilings, not sleeps. Both are deadlines on a poll, so a passing test costs whatever
#: the child actually costs; they exist only so a hung child fails rather than hangs CI.
REACHED_PHASE_TIMEOUT_S = 60.0
SHUTDOWN_TIMEOUT_S = 30.0

#: The child program. Runs the REAL `camera_worker.run()`; only the pipeline is stubbed.
#:
#: Stubbing `build_pipeline` is what makes this deterministic rather than merely fast:
#: the real one loads two ONNX models and opens an RTSP capture, so which phase a signal
#: landed in would be a matter of timing, and the test would need a model file and a
#: camera to reach the frame loop at all. Everything the stop path itself touches is
#: real — the handler `run()` installs, its `try/except/finally`, `LiveReporter`, and the
#: database and stdout it writes to.
#:
#: Each phase writes a marker file the instant it is entered and then parks, so the
#: parent signals a process that is provably inside that phase instead of after a sleep.
CHILD = r'''
import pathlib
import sys
import time

import app.vision.camera_worker as worker

PHASE, MARKER, CAMERA_ID = sys.argv[1], pathlib.Path(sys.argv[2]), int(sys.argv[3])


def park(phase):
    """Announce this phase and stay in it — if it is the one under test."""
    if phase != PHASE:
        return
    MARKER.write_text(phase)
    while True:
        # A sleep loop rather than one long sleep: the handler runs at the next
        # bytecode boundary either way, but a short one keeps this readable as
        # "parked" rather than "waiting for a timeout".
        time.sleep(0.05)


class StubDetector:
    # SAC-103: run() now publishes the loaded model's name off pipeline.detector. The real
    # CameraPipeline always carries a detector; a faithful stub has to too, or run() raises
    # AttributeError before it reaches the frame loop this test is actually about.
    model_version_name = "scripted-test-detector"
    fallback_active = False


class StubPipeline:
    """Only the surface `run()` touches."""

    def __init__(self):
        self.sink = None
        self.health = None
        self.source = object()  # no `on_waiting`, so run() leaves it alone
        self.detector = StubDetector()
        self.session_id = worker.NO_SESSION
        self.opening_counters = (0, 0)
        # SAC-75: `run()` builds its own `PipelineResult` bounded by `retain`, and asks the
        # calibration whether this camera's truck bed was traced by hand.
        self.retain = 512
        self.calibration = None

    def seed_counters(self, loaded, removed):
        pass

    def iter_frames(self, result):
        # SAC-75: `run()` drives the loop itself now, over a result it holds, so that a
        # load's coverage note can be taken from the counters mid-run. The frame loop is
        # still where a signal has to land, so this is still where the phase parks.
        park("running")
        return iter(())


real_load_settings = worker.load_settings


def load_settings():
    # Before the database exists: the earliest point the handler is installed for.
    park("settings")
    return real_load_settings()


def build_pipeline(settings, factory, camera, session_id):
    # Where the model load is: after the database, before the frame loop.
    park("startup")
    return StubPipeline()


worker.load_settings = load_settings
worker.build_pipeline = build_pipeline
worker.run(CAMERA_ID)
'''


@pytest.fixture(scope="module")
def engine() -> Any:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def camera_id(engine: sa.engine.Engine) -> int:
    """One camera, seeded on `OK` — the status a stop has to change."""
    from app.core.db import make_session_factory
    from app.models import Camera, LoadingArea

    with make_session_factory(engine)() as db:
        area = LoadingArea(name=f"Area {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"Cam {uuid4().hex[:6]}",
            area_id=area.id,
            stream_url="rtsp://fixture/1",
            is_primary=True,
            status="OK",
        )
        db.add(camera)
        db.commit()
        return camera.id


def status_of(engine: sa.engine.Engine, camera_id: int) -> str | None:
    with engine.connect() as conn:
        return conn.execute(
            sa.text("SELECT status FROM cameras WHERE id = :id"), {"id": camera_id}
        ).scalar_one_or_none()


def stopped_by_sigterm(
    phase: str, camera_id: int, tmp_path: Path
) -> subprocess.CompletedProcess[str]:
    """Start a worker, wait until it is in `phase`, SIGTERM it, and return its outcome."""
    marker = tmp_path / f"reached-{phase}"
    env = {
        **os.environ,
        "PYTHONPATH": str(BACKEND_DIR),
        # So the FS-901 stills of a session closed on the way out land in the test's own
        # directory rather than in the configured media root.
        "MEDIA_ROOT": str(tmp_path / "media"),
        # Unbuffered, or a child killed by the signal (the failure this test exists to
        # catch) would lose the very stdout the assertions read.
        "PYTHONUNBUFFERED": "1",
    }
    child = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", CHILD, phase, str(marker), str(camera_id)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + REACHED_PHASE_TIMEOUT_S
        while not marker.exists() and time.monotonic() < deadline:
            if child.poll() is not None:
                out, err = child.communicate()
                pytest.fail(f"child exited before reaching {phase!r} ({child.returncode}):\n{err}")
            time.sleep(0.02)
        assert marker.exists(), f"child never reached {phase!r} within {REACHED_PHASE_TIMEOUT_S}s"
        # The signal every stop of this worker sends: `Process.terminate()` when a camera
        # is removed, and whatever the container runtime or systemd sends a worker run as
        # its own process.
        child.send_signal(signal.SIGTERM)
        try:
            out, err = child.communicate(timeout=SHUTDOWN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            pytest.fail(
                f"worker was still running {SHUTDOWN_TIMEOUT_S}s after SIGTERM during {phase!r}"
            )
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()
    return subprocess.CompletedProcess(child.args, child.returncode, out, err)


class TestSigtermRunsTheShutdownPath:
    """SAC-68 · AC6, through the process boundary rather than around it."""

    @pytest.mark.parametrize("phase", ["running", "startup"])
    def test_the_row_says_offline_afterwards(
        self, phase: str, engine: sa.engine.Engine, camera_id: int, tmp_path: Path
    ) -> None:
        """The outcome that matters. A stale `OK` is what this module exists to prevent.

        `startup` is the case the first fix missed: the handler was installed but the
        `finally` that writes this had not been entered yet, so the exception it raises
        left the row exactly where having no handler at all left it — except now with a
        traceback as well.
        """
        done = stopped_by_sigterm(phase, camera_id, tmp_path)

        assert status_of(engine, camera_id) == "OFFLINE", (
            f"SIGTERM during {phase} left the row on "
            f"{status_of(engine, camera_id)!r}; stdout:\n{done.stdout}\n{done.stderr}"
        )

    @pytest.mark.parametrize("phase", ["running", "startup", "settings"])
    def test_it_says_so_in_the_log_and_exits_clean(
        self, phase: str, engine: sa.engine.Engine, camera_id: int, tmp_path: Path
    ) -> None:
        """`camera_worker_stopped`, exit 0, no traceback — for every phase.

        Including `settings`, which runs before a database connection exists and so
        cannot write the row: what it can still do is end deliberately rather than by
        signal, and say which camera stopped. Exit 0 is what pins the
        `except KeyboardInterrupt`: without it the same shutdown happens, then the
        process dies of an unhandled exception and the supervisor logs
        `camera_worker_died` with a non-zero code for an ordinary stop.
        """
        done = stopped_by_sigterm(phase, camera_id, tmp_path)

        assert "camera_worker_stopped" in done.stdout, (
            f"no stopped line after SIGTERM during {phase}:\n{done.stdout}\n{done.stderr}"
        )
        assert done.returncode == 0, f"exit {done.returncode} for a stop:\n{done.stderr}"
        assert "Traceback" not in done.stderr, f"a stop is not a crash:\n{done.stderr}"
