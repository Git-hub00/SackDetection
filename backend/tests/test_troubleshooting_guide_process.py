"""The one line `docs/TROUBLESHOOTING.md` §3.5(b)'s recovery rests on, tested as a process.

§3.5(b) tells an operator that restarting a camera worker makes it pick up a load it never
heard about. That instruction depends on three consecutive lines of `camera_worker.run()`:

    opening = assignments.current(factory)      # read the open load out of Postgres
    pipeline.session_id = opening
    if gate is not None:
        gate.session_id = opening               # <- the one that decides whether counts land

**`run()` carries `# pragma: no cover` because it is a process entry point**, so nothing
in-process reaches those lines. Measured on this branch: deleting `gate.session_id = opening`
left the whole backend suite green — 1967 passed — while making the recovery §3.5(b)
recommends do nothing at all. A worker restarted mid-load would adopt the load in the
`pipeline` object, draw the right numbers on the video, and commit every sack to `NO_SESSION`.
The operator would follow the instruction, watch the overlay count, and record nothing.

So this module does what `test_camera_worker_process.py` does for the SIGTERM fix: it spawns
`run()` in a real process, stubs only `build_pipeline`, and asserts on **what an operator can
check afterwards** — a row in the database. The sink is the real `SessionGatedSink` over the
real `EventCommitter`, so the assertion is not "the attribute was set" but "the sack landed on
the load the guide said it would land on".

Deleting any of the three lines above fails a test here.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.postgres

BACKEND_DIR = Path(__file__).resolve().parents[1]

#: Deadline on a poll, not a sleep: a passing test costs whatever the child costs.
CHILD_TIMEOUT_S = 120.0

#: The child program. Runs the REAL `camera_worker.run()`.
#:
#: Only `build_pipeline` is stubbed, and its stub keeps the two things this test is about:
#: a real `SessionGatedSink` wrapping a real `EventCommitter` (so `run()`'s
#: `isinstance(pipeline.sink, SessionGatedSink)` holds and a commit really writes), and an
#: `iter_frames` that commits one sack the way the frame loop would.
#:
#: The frame loop commits exactly once and stops, so `run()` falls through to its own
#: `finally` and the process exits 0 without needing a signal.
CHILD = r'''
import json
import sys
from datetime import UTC, datetime

import app.vision.camera_worker as worker
from app.core.db import make_session_factory, make_engine
from app.core.settings import load_settings
from app.services.events import EventCommitter, EventDraft

CAMERA_ID, SESSION_HINT, OUT = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]

settings = load_settings()
factory = make_session_factory(make_engine(settings.database_url))


class Silent:
    """The live push. Down, as it is during the outage this recovery follows."""

    def publish(self, channel, message):
        raise ConnectionError("Error 111 connecting to redis")


class StubPipeline:
    """Only the surface `run()` touches — plus a REAL gated sink."""

    def __init__(self):
        self.sink = worker.SessionGatedSink(EventCommitter(factory, Silent()))
        self.health = None
        self.source = object()          # no `on_waiting`, so run() leaves it alone
        # SAC-103: run() publishes pipeline.detector's model name at start-up; a faithful
        # stand-in for CameraPipeline carries a detector or run() dies before adopting a load.
        self.detector = type(
            "StubDetector",
            (),
            {"model_version_name": "scripted-test-detector", "fallback_active": False},
        )()
        self.session_id = worker.NO_SESSION
        self.opening_counters = (0, 0)
        self.retain = 512
        self.calibration = None

    def seed_counters(self, loaded, removed):
        pass

    def iter_frames(self, result):
        # What the frame loop does with the load the worker adopted at start-up: commit a
        # sack through the gate. The gate is what decides whether it lands.
        commit = self.sink.commit(
            EventDraft(
                session_id=self.sink.session_id or SESSION_HINT,
                camera_id=CAMERA_ID,
                track_id=4242,
                vehicle_label="Vehicle 1",
                type="LOAD",
                ts=datetime.now(UTC),
                confidence=0.9,
            )
        )
        with open(OUT, "w") as handle:
            json.dump(
                {
                    "gate_session_id": self.sink.session_id,
                    "pipeline_session_id": self.session_id,
                    "commit_status": commit.status,
                    "commits_events": self.sink.commits_events,
                },
                handle,
            )
        return iter(())


def build_pipeline(settings, factory_, camera, session_id):
    return StubPipeline()


worker.build_pipeline = build_pipeline
worker.run(CAMERA_ID)
'''


@pytest.fixture(scope="module")
def engine() -> Any:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def seeded(engine: sa.engine.Engine) -> tuple[int, int]:
    """A camera at a loading point with a load already open — the mid-load restart."""
    from app.core.db import make_session_factory
    from app.models import Camera, LoadingArea, SessionRow

    with make_session_factory(engine)() as db:
        area = LoadingArea(name=f"Bay {uuid4().hex[:8]}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"cam-{uuid4().hex[:6]}",
            area_id=area.id,
            stream_url="rtsp://192.0.2.1/1",
            is_primary=True,
            counts_sacks=True,
            status="OK",
        )
        db.add(camera)
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 1",
            status="ACTIVE",
            mode="MANUAL",
            started_at=datetime.now(UTC),
            notes=[],
        )
        db.add(row)
        db.commit()
        return int(camera.id), int(row.id)


def _run_worker(camera_id: int, session_hint: int, tmp_path: Path) -> dict[str, Any]:
    """Start a real worker, let it adopt and commit once, and return what it reported."""
    import json

    out = tmp_path / "adoption.json"
    env = {
        **os.environ,
        "PYTHONPATH": str(BACKEND_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
        "MEDIA_ROOT": str(tmp_path / "media"),
        "PYTHONUNBUFFERED": "1",
    }
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", CHILD, str(camera_id), str(session_hint), str(out)],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT_S,
        check=False,
    )
    assert out.exists(), (
        f"the worker never reached its frame loop (exit {done.returncode}):\n"
        f"{done.stdout[-3000:]}\n{done.stderr[-3000:]}"
    )
    report = json.loads(out.read_text())
    report["returncode"] = done.returncode
    report["stdout"] = done.stdout
    return report


class TestARestartedWorkerAdoptsTheOpenLoad:
    """§3.5(b) step 2's mechanism, through the process boundary rather than around it."""

    def test_the_sack_lands_on_the_load_that_was_already_open(
        self, engine: sa.engine.Engine, seeded: tuple[int, int], tmp_path: Path
    ) -> None:
        """The operator-visible outcome: the load's figure moves after the restart.

        This is the assertion that dies when `gate.session_id = opening` is deleted. Without
        that line the gate holds `NO_SESSION`, the commit comes back `shadow`, and the
        counter never moves — while every other test in the suite still passes.
        """
        camera_id, session_id = seeded
        report = _run_worker(camera_id, session_id, tmp_path)

        assert report["gate_session_id"] == session_id, (
            "the restarted worker's commit sink did not adopt the open load "
            f"(gate held {report['gate_session_id']!r}, the open load is {session_id}). "
            "§3.5(b) tells operators that restarting the camera workers is what makes a "
            "worker pick up a load it never heard about; with the gate unset it picks up "
            "nothing and every sack is discarded as a shadow commit, silently."
        )
        assert report["commits_events"] is True, (
            "the sink is not committing after adoption, so the overlay's "
            "'count not durable' warning is suppressed too — the operator sees a rising "
            "count and gets no record and no warning"
        )
        assert report["commit_status"] == "committed", (
            f"the sack came back {report['commit_status']!r} rather than committed"
        )

        with engine.connect() as conn:
            loaded = conn.execute(
                sa.text("SELECT loaded_count FROM sessions WHERE id = :id"), {"id": session_id}
            ).scalar_one()
        assert loaded == 1, (
            f"the load's own figure is {loaded} after a restarted worker counted one sack. "
            "This is the number an operator reads off the load's page to decide whether the "
            "restart in §3.5(b) worked."
        )

    def test_the_pipeline_adopts_it_too_so_the_video_shows_the_right_load(
        self, seeded: tuple[int, int], tmp_path: Path
    ) -> None:
        """`pipeline.session_id = opening`, the line beside the one above.

        Separate test because it is a separate consequence: the pipeline's id is what the
        burned-in overlay and the uncertainty alerts are attributed to, so losing it puts a
        load's evidence on no load at all even when the counts are landing correctly.
        """
        camera_id, session_id = seeded
        report = _run_worker(camera_id, session_id, tmp_path)
        assert report["pipeline_session_id"] == session_id, (
            f"the pipeline held {report['pipeline_session_id']!r} rather than the open load "
            f"{session_id}; the video and the uncertainty alerts would be attributed to "
            "nothing"
        )

    def test_a_worker_with_no_open_load_adopts_nothing_and_says_so(
        self, engine: sa.engine.Engine, seeded: tuple[int, int], tmp_path: Path
    ) -> None:
        """The other side of the branch, so the test above cannot pass by always adopting.

        With every load closed there is nothing to adopt, and the shipped behaviour is to
        decline — `shadow`, not a commit onto a finished load. That is what makes the
        adoption above a real read of the database rather than a constant.
        """
        camera_id, session_id = seeded
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE sessions SET status='COMPLETED', ended_at=now(), "
                    "finalized_at=now() WHERE id = :id"
                ),
                {"id": session_id},
            )
        report = _run_worker(camera_id, session_id, tmp_path)
        assert report["gate_session_id"] == 0, (
            f"a worker with no open load adopted {report['gate_session_id']!r}"
        )
        assert report["commit_status"] == "shadow"
        with engine.connect() as conn:
            loaded = conn.execute(
                sa.text("SELECT loaded_count FROM sessions WHERE id = :id"), {"id": session_id}
            ).scalar_one()
        assert loaded == 0, "a closed load must not gain a count from a restarting worker"
