"""SAC-86 — the verification pass the gate ledger cited before it was written.

`GATES.md` and `programs/sack-detection/reviews/SAC-13-decision-memo.md` both state that
a targeted verification pass was performed and both link to
`programs/sack-detection/reviews/SAC-13-verification.md`. **That file had never existed in
any branch**, and the memo asked the human gate to approve partly on the basis of it. The
mitigation the gate was asked to weigh had not been performed.

This module performs it, against the code as it stands today rather than as it stood at
SAC-13.

**Round 1 of this pass claimed "every check is by execution" and one check in twenty-five
actually was.** An independent review measured it: 1 executing, 18 reading source text with
a regex, 4 asserting a constant, 2 incapable of failing at all — and five behaviour-breaking
mutations survived at exit 0, each of them reintroducing the defect class this pass exists to
detect. The claim was the same kind of false claim the pass was created to correct, one level
up. Nothing in this file may be described as verified by execution unless it runs production
code, so **every test here carries a tag as the first word of its docstring**:

* ``EXECUTES``  — calls production code and asserts on what it did.
* ``INSPECTS``  — reads production source (AST, not regex, wherever a regex was evadable).
  A necessary check, and never sufficient: a module that *cites* a rule is not a module that
  *runs* it.
* ``CONSTANT``  — asserts a production constant. Guards a fixture; proves no behaviour.
* ``SCANNER``   — exercises this file's own scanner against synthetic source, so the scanner
  cannot silently start matching nothing (or everything).
* ``GATE``      — refuses to let this pass report success when its executing half was skipped.
* ``SELFCHECK`` — asserts the tag tally below, so the prose and the code cannot drift apart
  again.

The four fixes being verified:

1.  **The live view could never display a frame.** The worker wrote a Redis *key*; the relay
    subscribed to a *channel* of the same name. Zero bytes to the browser under a green
    status dot.
2.  **Uncertainty alerts existed only in memory.** Codes in the FS-601 catalogue had no
    producer, so BRD metric M3 — flagged-error coverage — was zero by construction for those.
3.  **A sack already on the truck was counted as a load.** FS-404 had been written, tested,
    and never called from production.
4.  **An unwatched window was invisible everywhere an operator looks.** Gaps were written
    `PENDING`; only an opt-in worker that is off by default promoted them to `UNVERIFIED`;
    every reader tested for `UNVERIFIED`.

What this pass is NOT: a review round. It checks each fix against the specific claim its
commit made. It does not hunt for new defects — though where a check turned one up, it is
reported rather than dropped.
"""

from __future__ import annotations

import ast
import asyncio
import os
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from app.core.redisbus import frames_key, make_redis
from app.services.alerts import CATALOGUE
from app.services.recovery import GAP_PENDING, GAP_RECOVERED, GAP_UNVERIFIED, NOT_VERIFIED

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "backend/app"
THIS_FILE = Path(__file__).resolve()

#: Set to "1" to acknowledge, deliberately, that only the inspecting half of this pass can
#: run on this host. Without it a host with no Redis or no database makes the pass FAIL
#: rather than report 25 green ticks having executed nothing — see `TestThePassItself`.
INSPECTION_ONLY_ENV = "SAC13_INSPECTION_ONLY"


class InspectionOnlyWarning(UserWarning):
    """Raised by the GATE when the opt-out is used, so `-q` shows it.

    A skip reason is invisible without `-rs` or `-v`. A warning appears in the warnings
    summary at every verbosity, which is what an acknowledged escape hatch needs.
    It is its own class so a caller can turn it into an error with `-W error::...`."""


T0 = datetime(2026, 8, 23, 9, 0, tzinfo=UTC)

#: Fixed camera ids, so the Redis fixture can clean up after itself by name.
CAM_RELAY = 4242
CAM_TTL = 4243
CAM_SILENT = 999_999


def app_sources() -> list[Path]:
    """Every production module. Tests are excluded on purpose: the defect class this pass
    exists to detect is code reachable only from a test."""
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def relpath(path: Path) -> str:
    return path.relative_to(APP).as_posix()


# ======================================================================================
# Fixtures
# ======================================================================================


@pytest.fixture()
def redis_client() -> Any:
    """A real Redis, or a skip. Never a fake.

    The defect Fix 1 addressed was a *name* mismatch between a writer and a reader, and a
    fake that both halves share cannot express it — both would agree on the wrong name. So
    this is the real client, built by the same `make_redis` the worker and the relay use, and
    the test skips rather than passes if no server is reachable.

    Skipped is the honest outcome for one test. Skipped for the whole executing half while
    the run still exits 0 is not, and `TestThePassItself` is what stops that."""
    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    client = make_redis(url)
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001 - any connection failure is a skip
        pytest.skip(f"no Redis at {url}: {exc}")
    keys = [frames_key(cid) for cid in (CAM_RELAY, CAM_TTL, CAM_SILENT)]
    client.delete(*keys)
    try:
        yield client
    finally:
        client.delete(*keys)


@pytest.fixture(scope="module")
def engine() -> Any:
    from tests.dbutil import fresh_migrated_engine

    return fresh_migrated_engine(os.environ["DATABASE_URL"])


@pytest.fixture()
def factory(engine: Any) -> Any:
    """A session factory over a migrated database, with the tables these checks read wiped.

    `alerts` and `gaps` are the two this pass asserts the CONTENTS of — including asserting
    that a table is EMPTY, which another test's row would silently falsify."""
    from app.core.db import make_session_factory

    made = make_session_factory(engine)
    with made() as db:
        db.execute(sa.text("DELETE FROM gaps"))
        db.execute(sa.text("DELETE FROM alerts"))
        db.commit()
    return made


def seed_camera(factory: Any, camera_id: int, **columns: Any) -> int:
    """A real `cameras` row with a chosen id, idempotently."""
    from app.models import Camera, LoadingArea

    with factory() as db:
        row = db.get(Camera, camera_id)
        if row is None:
            area = LoadingArea(name=f"SAC-86 area {camera_id}")
            db.add(area)
            db.flush()
            row = Camera(
                id=camera_id,
                name=f"SAC-86 cam {camera_id}",
                area_id=area.id,
                stream_url="rtsp://fixture/sac86",
                is_primary=True,
                status="OK",
            )
            db.add(row)
        for key, value in columns.items():
            setattr(row, key, value)
        db.commit()
        return int(row.id)


def seed_session(factory: Any, camera_id: int) -> int:
    """A real ACTIVE `sessions` row on the same area as `camera_id`."""
    from app.models import Camera, SessionRow

    with factory() as db:
        camera = db.get(Camera, camera_id)
        assert camera is not None, "seed_camera must run first"
        session = SessionRow(
            type="LIVE",
            area_id=camera.area_id,
            vehicle_label="Vehicle 1",
            status="ACTIVE",
            started_at=T0,
        )
        db.add(session)
        db.commit()
        return int(session.id)


def insert_gap(factory: Any, camera_id: int, session_id: int, status: str, seconds: int) -> None:
    from app.models import Gap

    with factory() as db:
        db.add(
            Gap(
                camera_id=camera_id,
                session_id=session_id,
                started_at=T0,
                ended_at=T0 + timedelta(seconds=seconds),
                status=status,
            )
        )
        db.commit()


def alert_rows(factory: Any) -> list[tuple[str, str]]:
    from app.models import Alert

    with factory() as db:
        return [
            (row.code, row.severity)
            for row in db.execute(sa.select(Alert).order_by(Alert.id)).scalars()
        ]


# ======================================================================================
# The producer scanner — what "a code has a producer" is allowed to mean
# ======================================================================================
#
# Round 1 of this pass called any lexical occurrence of a code a producer. A bare comment
# `# note: "BELOW_FLOOR" ...` therefore made the BELOW_FLOOR finding-test FAIL with "it now
# has a producer — good, delete this test": a false positive that instructs a maintainer to
# delete a live finding. A `Literal[...]` annotation, a dict key and an `==` comparison did
# the same, and that looseness put two codes on the "produced" side of the verdict that
# produce nothing.
#
# A producer is a call that ends in a row in the `alerts` table. Below is every such sink in
# the tree, with the reason it is one, and — just as important — the emitter that looks like
# one and is not.

#: Callee name -> why a literal code in its argument list becomes an `alerts` row.
ROW_SINKS: dict[str, str] = {
    "open_alert": "AlertService.open_alert INSERTs the row",
    "raise_uncertainty": "AlertService.raise_uncertainty = open_alert + close_alert",
    "raise_alert": "SessionStore.raise_alert INSERTs the row",
    "Alert": "the ORM row itself, constructed and committed",
    "FsmAlert": (
        "PipelineResult.alerts, drained to AlertService.raise_uncertainty by the live "
        "worker's on_uncertainty callback and by UploadRunner._flag_uncertainties"
    ),
    "SessionAlert": "SessionManager._alert hands it straight to SessionStore.raise_alert",
}

#: (module path under app/, callee name) -> why. Qualified because the name is ambiguous:
#: `SessionManager._alert` writes the row, and `CameraPipeline._alert` does not.
QUALIFIED_ROW_SINKS: dict[tuple[str, str], str] = {
    ("services/sessions.py", "_alert"): "builds a SessionAlert and calls raise_alert at once",
}

#: Emitters that look like producers and are not. `CameraPipeline._alert` appends to
#: `PipelineResult.system_alerts`, and `on_tick` puts CAMERA_OFFLINE there too — but NOTHING
#: in the tree reads `system_alerts` into a row.
#: `test_nothing_turns_system_alerts_into_an_alert_row` is what keeps this exclusion honest
#: instead of assumed -- and it asserts against this dict by name, so the citation cannot
#: rot into a test that does not exist the way the previous spelling of it had.
NOT_ROW_SINKS: dict[str, str] = {
    "PipelineAlert": "goes to PipelineResult.system_alerts, which nothing drains into a row",
}


def _callee_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def alert_codes_written(source: str, module: str = "") -> dict[str, list[int]]:
    """Every catalogue code passed as a literal to a row-writing sink, and where.

    AST, not text. A comment, a docstring, a `Literal[...]` annotation, a dict key and an
    `==` comparison are all invisible to this by construction — none of them is a `Call`
    with the code in an argument position."""
    found: dict[str, list[int]] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _callee_name(node)
        if name is None:
            continue
        if name not in ROW_SINKS and (module, name) not in QUALIFIED_ROW_SINKS:
            continue
        candidates = [*node.args, *(kw.value for kw in node.keywords if kw.arg in (None, "code"))]
        for arg in candidates:
            if isinstance(arg, ast.Constant) and arg.value in CATALOGUE:
                found.setdefault(str(arg.value), []).append(node.lineno)
    return found


def producers(code: str) -> list[str]:
    """Production modules that write an `alerts` row with this code, excluding the catalogue.

    `services/alerts.py` is excluded because it IS the catalogue: naming a code there is the
    definition of the code, not a producer of it."""
    out = []
    for path in app_sources():
        module = relpath(path)
        if module == "services/alerts.py":
            continue
        if code in alert_codes_written(path.read_text(), module):
            out.append(str(path.relative_to(REPO)))
    return out


# ======================================================================================
# Fix 1 — the live view could never display a frame
# ======================================================================================


class _PublishOnly:
    """Not a mock of the worker — the worker's OWN `_publish_frame`, given the four
    attributes that method touches (`_redis`, `_camera_id`, `_quality`, `_safe`).

    A mock of `_publish_frame` would have let the mutation through again; a fake Redis
    shared with the reader would have agreed with it on the wrong key name."""

    def __init__(self, redis_client: Any, camera_id: int, quality: int = 70) -> None:
        self._redis = redis_client
        self._camera_id = camera_id
        self._quality = quality

    def _safe(self, fn: Any) -> Any:
        return fn()


def _solid_frame(value: int = 0) -> Any:
    """A frame of one grey level, so two publishes are distinguishable after JPEG."""
    import numpy as np

    return np.full((16, 16, 3), value, dtype=np.uint8)


def _publish_through_the_worker(redis_client: Any, camera_id: int, value: int = 0) -> None:
    from app.vision.camera_worker import LiveReporter

    LiveReporter._publish_frame(  # type: ignore[arg-type]
        _PublishOnly(redis_client, camera_id), _solid_frame(value)
    )


async def _relay_parts(monkeypatch: Any, factory: Any, camera_id: int) -> list[bytes]:
    """Drive the REAL relay — `api/routers/live.mjpeg_stream` — and collect what it sends.

    `live.py` does `from app.api.deps import _session_factory, get_settings`, so the names
    to redirect are the ones bound in that module. Everything after that is production:
    the camera lookup, `key = frames_key(camera_id)` at the line the mutation targets, the
    `await client.get(key)`, and the multipart framing."""
    from app.api.deps import load_settings
    from app.api.routers import live as relay

    monkeypatch.setattr(relay, "_session_factory", lambda: factory)
    monkeypatch.setattr(relay, "get_settings", load_settings)
    response = await relay.mjpeg_stream(camera_id)
    parts: list[bytes] = []
    iterator = response.body_iterator
    try:
        while True:
            parts.append(await asyncio.wait_for(iterator.__anext__(), timeout=20.0))
            break
    except StopAsyncIteration:
        pass
    finally:
        await iterator.aclose()
    return parts


class TestFix1AFrameReachesTheReader:
    """The defect was a *name* mismatch between two halves that never met: `set` on one
    side, `subscribe` on the other. So the check is not "does the worker publish" and not
    "does the relay read" — either passes alone with the defect present. It is: does a byte
    written by the worker's own code path come back out of the relay's own code path.

    Round 1 asserted exactly that sentence and did not do it. Its test called
    `redis_client.set(...)` and then `redis_client.get(...)` *itself*, both sides from one
    call to one function — so the right answer and the wrong answer were the same value, and
    pointing the relay at `frames_key(cid) + ":v2"` survived at exit 0."""

    def test_both_halves_derive_the_key_from_one_function(self) -> None:
        """INSPECTS. The cheap structural half. Two literals that happen to match today can
        drift; one function cannot disagree with itself. Not sufficient on its own, which is
        what the two executing tests below are for."""
        worker = (APP / "vision/camera_worker.py").read_text()
        relay = (APP / "api/routers/live.py").read_text()
        assert "frames_key(" in worker, "the worker no longer derives the frame key"
        assert "frames_key(" in relay, "the relay no longer derives the frame key"
        for name, text in (("worker", worker), ("relay", relay)):
            assert "from app.core.redisbus import" in text, name

    def test_neither_half_carries_a_hand_written_frame_key(self) -> None:
        """INSPECTS. The exact defect: a bus key spelled out by hand on one side.

        AST over string constants, not a regex over lines. The round-1 regex
        (`['"]\\s*(camera|frame)s?[:_]\\{?\\s*(camera_id|\\d)`) required the id to follow the
        colon inside the same literal, so `"frames:" + str(camera_id)` walked straight
        through it. A string that *begins* with a bus namespace is the thing being banned,
        however the id gets appended afterwards."""
        banned = ("frames:", "uframes:", "lag:", "obs:")
        offenders = []
        for path in app_sources():
            if relpath(path) == "core/redisbus.py":
                continue
            tree = ast.parse(path.read_text())
            # A module-level `NAME = "obs:area:{area_id}"` is a single definition that every
            # publisher and subscriber imports, which is the same guarantee redisbus gives --
            # so it is not what this test is looking for. What it IS looking for is the same
            # key spelled again at a USE site, because SAC-13 was two call sites disagreeing
            # about a name, not a constant existing. Exempting the definition keeps an inline
            # `redis.publish("obs:area:5", ...)` failing, which is the case that matters.
            defined_at_module_level = {
                id(target_value)
                for statement in tree.body
                if isinstance(statement, (ast.Assign, ast.AnnAssign))
                for target_value in [statement.value]
                if target_value is not None
            }
            for node in ast.walk(tree):
                if id(node) in defined_at_module_level:
                    continue
                text: str | None = None
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    text = node.value
                elif isinstance(node, ast.JoinedStr) and node.values:
                    head = node.values[0]
                    if isinstance(head, ast.Constant) and isinstance(head.value, str):
                        text = head.value
                if text is not None and text.startswith(banned):
                    offenders.append(f"{relpath(path)}:{node.lineno}: {text[:40]!r}")
        assert not offenders, (
            "a Redis bus key is spelled out by hand instead of coming from redisbus:\n  "
            + "\n  ".join(offenders)
        )

    @pytest.mark.postgres
    async def test_a_frame_the_worker_published_comes_back_out_of_the_relay(
        self, redis_client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """EXECUTES. The worker's real `LiveReporter._publish_frame` writes; the relay's real
        `mjpeg_stream` reads. Two different production functions, neither standing in for the
        other, so a key/channel or a key/key mismatch between them makes this fail — which is
        precisely what the browser saw: a 200 that streamed zero bytes under a green dot."""
        seed_camera(factory, CAM_RELAY)
        _publish_through_the_worker(redis_client, CAM_RELAY)

        parts = await _relay_parts(monkeypatch, factory, CAM_RELAY)

        assert parts, (
            "the relay sent nothing for a camera whose frame the worker had just published. "
            "This is the SAC-13 defect: the reader is looking somewhere the writer does not "
            "write, and the operator sees zero bytes under a green status dot."
        )
        assert b"Content-Type: image/jpeg" in parts[0]
        published = redis_client.get(frames_key(CAM_RELAY))
        assert published and published in parts[0], (
            "the relay sent a part that does not contain the bytes the worker wrote"
        )

    @pytest.mark.postgres
    async def test_the_relay_sends_nothing_for_a_camera_that_never_published(
        self, redis_client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """EXECUTES. The negative half, and the reason the positive one can fail: the relay
        distinguishes "no frame" from "a frame", so a test that passes above is reporting a
        byte that really travelled rather than a generator that yields regardless."""
        seed_camera(factory, CAM_SILENT)
        assert redis_client.get(frames_key(CAM_SILENT)) is None

        parts = await _relay_parts(monkeypatch, factory, CAM_SILENT)

        assert parts == [], f"the relay invented a frame for a silent camera: {parts!r}"

    @pytest.mark.postgres
    async def test_the_relay_keeps_following_the_key_after_the_first_frame(
        self, redis_client: Any, factory: Any, monkeypatch: Any
    ) -> None:
        """EXECUTES. The third relay case, and the only one that drives the relay's LOOP
        rather than its first iteration: publish, take a part, publish a different frame,
        take the next part. The second part must carry the second frame.

        A relay that reads the key once and then repeats what it has serves a motionless
        picture for ever — the SAC-13 outcome with the sign flipped. The browser is not
        blank, it is *confidently wrong*: a still of the past under a green dot, which is
        worse, because a blank tile is at least visibly broken. `FRAME_TIMEOUT_S` exists so
        a stopped worker ends the response instead of leaving that still on screen, and this
        is the property that makes it meaningful.

        The two cases above cannot fail on this. Both publish once and read one part, so a
        relay that never re-read the key would pass them both.

        First written a weaker way — both frames published before the relay started, then
        one part read — and a mutation that made the relay cache its first read **survived**
        at exit 0, because with both writes already done the first read was the newest. The
        docstring claimed a property the test could not lose. Recorded because that is the
        defect this pass exists to detect, met once more inside the pass itself."""
        seed_camera(factory, CAM_RELAY)
        _publish_through_the_worker(redis_client, CAM_RELAY, value=0)
        first = redis_client.get(frames_key(CAM_RELAY))

        from app.api.deps import load_settings
        from app.api.routers import live as relay

        monkeypatch.setattr(relay, "_session_factory", lambda: factory)
        monkeypatch.setattr(relay, "get_settings", load_settings)
        response = await relay.mjpeg_stream(CAM_RELAY)
        iterator = response.body_iterator
        try:
            opening = await asyncio.wait_for(iterator.__anext__(), timeout=20.0)
            assert first and first in opening, "the relay did not send the frame on the key"

            _publish_through_the_worker(redis_client, CAM_RELAY, value=255)
            second = redis_client.get(frames_key(CAM_RELAY))
            assert second and second != first, (
                "the fixture published the same bytes twice, so this test cannot tell a "
                "followed key from a frozen one"
            )

            try:
                following = await asyncio.wait_for(iterator.__anext__(), timeout=20.0)
            except StopAsyncIteration:
                # A relay that stopped re-reading the key sees no new frame, idles out and
                # ENDS the response. That is the same fault as sending the stale bytes, and
                # a bare StopAsyncIteration says nothing about it — so it is turned into
                # the sentence below rather than raised as a traceback.
                following = b""
        finally:
            await iterator.aclose()

        assert second in following, (
            "the relay never sent the second frame: it is not following the key, so the "
            "live view holds the first picture it ever received and an operator watches a "
            f"still of the past under a green status dot (it sent {len(following)} bytes)"
        )
        assert first not in following, "the relay re-sent the superseded frame"

    def test_the_key_expires_so_a_stopped_worker_cannot_look_alive(self, redis_client: Any) -> None:
        """EXECUTES. A correctness property rather than a plumbing one: without the TTL a
        dead worker's last frame sits in Redis for ever and the live view shows a still
        picture of the past as though it were now.

        This test's first version wrote its own key with `ex=10` and then checked the TTL on
        it. It asserted a property of its own fixture, so removing `ex=10` from the worker
        survived it at exit 0. It calls the worker's real method now."""
        _publish_through_the_worker(redis_client, CAM_TTL)

        assert redis_client.get(frames_key(CAM_TTL)), "the worker's own publish path wrote nothing"
        ttl = redis_client.ttl(frames_key(CAM_TTL))
        assert 0 < ttl <= 10, (
            f"the worker wrote the frame with no expiry (ttl={ttl}). A stopped worker's last "
            "frame would then sit in Redis for ever and the live view would show the past as "
            "though it were now."
        )


# ======================================================================================
# Fix 2 — catalogue codes with no producer
# ======================================================================================

#: The codes no production module writes an `alerts` row for. **Not a new finding**: all
#: three are already recorded in `programs/sack-detection/reviews/SAC-15-round-1.md:50-57`,
#: whose producer table lists five codes with "**nothing**" against them. SAC-13 gave two of
#: those five (UNCERTAIN_CROSSING, UNCERTAIN_EXIT) a producer. These are the three it did not.
NO_PRODUCER = ("BELOW_FLOOR", "CAMERA_OFFLINE", "POOR_VIEW")

#: Synthetic source for the scanner test. Every line here names a catalogue code and none of
#: them writes a row; round 1's substring scan counted all six as producers.
NOT_A_PRODUCER_SOURCE = '''
"""A docstring that mentions "BELOW_FLOOR" and CAMERA_OFFLINE."""
from typing import Literal

# note: "BELOW_FLOOR" is orange, see FS-102
Status = Literal["POOR_VIEW", "CAMERA_OFFLINE"]
STATUS_FROM_ALERT = {"CAMERA_OFFLINE": "OFFLINE", "POOR_VIEW": "POOR_VIEW"}


def read(camera, result) -> bool:
    if camera.status == "POOR_VIEW":
        return True
    result.system_alerts.append(PipelineAlert(code="CAMERA_OFFLINE", message="x"))
    return spec_for("BELOW_FLOOR") is not None
'''

#: Synthetic source for the other direction: a scanner that matches nothing would report
#: every code as unproduced, which reads as a catastrophe and is really a broken test.
IS_A_PRODUCER_SOURCE = """
def go(alert_service, db):
    alert_service.open_alert("STORAGE", message="nearly full")
    db.add(Alert(code="SYSTEM", severity="red"))
    return FsmAlert(code="UNCERTAIN_EXIT", track_id=1, ts=0.0)
"""


class TestFix2EveryCatalogueCodeHasAProducer:
    """BRD metric M3 is flagged-error coverage. A catalogue code that nothing writes makes
    that metric zero for its own class of error, silently.

    **This section is predominantly INSPECTS and says so.** What can be checked by execution
    here is that the in-memory-to-row drain exists (the actual Fix 2 claim) and that the three
    codes with no producer are surfaced the way this pass says they are. Whether every literal
    the scanner finds is genuinely reached at run time is not checked, and the live worker's
    own `on_uncertainty` closure is not reached by this pass at all — it is built inside
    `build_pipeline`, behind a real detector. That is listed as unverified in the write-up."""

    def test_the_catalogue_is_the_eleven_the_fsd_names_plus_sac88(self) -> None:
        """CONSTANT. Guards the fixture. If the catalogue shrank, every parity test below
        would pass over fewer codes and a missing one would vanish with it.

        Ten are the FS-601 codes. The eleventh is SAC-88's `PRIMARY_CHANGED`, which is not
        a counting uncertainty at all — it is a configuration change that can take a
        camera off the count — and it lives in the same catalogue so the review queue
        renders it the same way. Raising this number is a deliberate act; this test
        failing is how an accidental one gets noticed."""
        assert len(CATALOGUE) == 11, sorted(CATALOGUE)

    def test_the_producer_scan_reads_calls_and_not_prose(self) -> None:
        """SCANNER. Both directions, on synthetic source.

        The first half is the false positive the review found: a bare comment
        `# note: "BELOW_FLOOR" ...` made round 1's finding-test FAIL with *"BELOW_FLOOR now
        has a producer — good. Delete this test"* — a false positive whose message instructs
        a maintainer to delete a live finding. A `Literal[...]`, a dict key, an `==` and a
        `PipelineAlert` did the same, and two of the codes on the "produced" side of round
        1's verdict were there on the strength of exactly that.

        The second half is the opposite failure: a scanner that matches nothing reports every
        code as unproduced, which reads as a catastrophe and is really a broken test."""
        assert alert_codes_written(NOT_A_PRODUCER_SOURCE) == {}, (
            "the scan counted prose, an annotation, a dict key, a comparison or an "
            "undrained emitter as a producer"
        )
        assert set(alert_codes_written(IS_A_PRODUCER_SOURCE)) == {
            "STORAGE",
            "SYSTEM",
            "UNCERTAIN_EXIT",
        }, alert_codes_written(IS_A_PRODUCER_SOURCE)

    @pytest.mark.parametrize("code", [c for c in sorted(CATALOGUE) if c not in NO_PRODUCER])
    def test_the_code_is_written_to_an_alert_row_by_a_production_module(self, code: str) -> None:
        """INSPECTS. A call that ends in a row, not a mention."""
        assert producers(code), (
            f"{code} is in the FS-601 catalogue and no module under backend/app passes it to "
            "anything that writes an alerts row."
        )

    @pytest.mark.parametrize("code", NO_PRODUCER)
    def test_the_code_with_no_producer_still_has_none(self, code: str) -> None:
        """INSPECTS. **A finding, not a passing check**, and asserted in the failing direction
        on purpose: the day somebody wires one of these, this fails and has to be moved into
        the parity list above. A finding that silently starts passing teaches nobody anything.

        Already recorded at `SAC-15-round-1.md:50-57`. What round 1 of this pass got wrong was
        the scope: it named `BELOW_FLOOR` alone and called it new, because its substring scan
        counted a `Literal[...]` annotation and a dict key as producers for the other two."""
        assert code in CATALOGUE
        found = producers(code)
        assert not found, (
            f"{code} now has a producer ({found}) — good. Move it out of NO_PRODUCER and into "
            "test_the_code_is_written_to_an_alert_row_by_a_production_module."
        )

    def test_nothing_turns_system_alerts_into_an_alert_row(self) -> None:
        """INSPECTS. The exclusion that the verdict above rests on, kept honest.

        `CameraPipeline.on_tick` builds `PipelineAlert(code="CAMERA_OFFLINE", ...)` and
        `_alert` builds one for SYSTEM; both go onto `PipelineResult.system_alerts`. The
        scanner does not treat that as a producer, and it is only entitled to do that while
        nothing reads `system_alerts` into a row. If a drain appears, this fails and the
        CAMERA_OFFLINE verdict has to be re-taken."""
        # NOT_ROW_SINKS is the prose form of this exclusion, so assert against it rather than
        # letting it sit next to the scanner as an unchecked claim. Every emitter listed there
        # must (a) still exist in the tree and (b) still be absent from the sink tables the
        # scanner trusts -- otherwise the same callee is documented as harmless and counted as
        # a producer at the same time.
        for emitter in NOT_ROW_SINKS:
            cited = [relpath(q) for q in app_sources() if emitter in q.read_text()]
            assert cited, (
                f"NOT_ROW_SINKS excuses {emitter!r}, which no longer exists in backend/app. "
                "Either it was renamed and the exclusion is stale, or it is gone and the "
                "exclusion is claiming coverage of nothing."
            )
            assert emitter not in ROW_SINKS, (
                f"{emitter!r} is in both ROW_SINKS and NOT_ROW_SINKS: the scanner counts it as "
                "a producer while this dict says it writes no row. One of them is wrong."
            )
            assert not any(name == emitter for _, name in QUALIFIED_ROW_SINKS), (
                f"{emitter!r} is excused by NOT_ROW_SINKS and also a QUALIFIED_ROW_SINK"
            )

        readers = sorted({relpath(p) for p in app_sources() if "system_alerts" in p.read_text()})
        assert readers == ["vision/pipeline.py"], (
            "something outside the pipeline now touches PipelineResult.system_alerts: "
            f"{readers}. If it writes an alerts row, CAMERA_OFFLINE has a producer and "
            "NO_PRODUCER is wrong."
        )

    def test_the_live_worker_wires_the_uncertainty_callback(self) -> None:
        """INSPECTS. The wiring that was missing, named precisely.

        Fix 2's defect was that the FSM's alerts went into `result.alerts` and were read by
        nothing. The hook that reads them on the live path is `CameraPipeline.on_uncertainty`,
        and `camera_worker` assigning it is the half that did not exist. Checked as an
        assignment in the AST rather than as a substring, so a mention in a comment is not
        mistaken for the wiring."""
        wired = []
        for node in ast.walk(ast.parse((APP / "vision/camera_worker.py").read_text())):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr == "on_uncertainty":
                    wired.append(node.lineno)
        assert wired, (
            "nothing in the live camera worker assigns pipeline.on_uncertainty — the FSM's "
            "alerts go into result.alerts and are read by nobody, which is the Fix 2 defect"
        )

    @pytest.mark.postgres
    def test_the_upload_path_turns_in_memory_uncertainties_into_alert_rows(
        self, factory: Any
    ) -> None:
        """EXECUTES. The actual Fix 2 claim — "they existed only in memory" — on the one drain
        this pass can reach without a detector: `UploadRunner._flag_uncertainties`.

        Real `FsmAlert` objects in, real `AlertService` in, real rows out of the real
        database. The severity is not the caller's to choose, so it also shows the catalogue
        being consulted rather than a colour being passed in."""
        from app.services.alerts import AlertService
        from app.services.uploads import UploadRunner
        from app.vision.counting_fsm import FsmAlert

        camera_id = seed_camera(factory, CAM_RELAY)
        session_id = seed_session(factory, camera_id)

        class _AlertsOnly:
            """The one attribute `_flag_uncertainties` touches."""

            def __init__(self) -> None:
                self._alerts = AlertService(factory)

        class _ResultWithAlerts:
            def __init__(self, alerts: list[Any]) -> None:
                self.alerts = alerts

        note = UploadRunner._flag_uncertainties(  # type: ignore[arg-type]
            _AlertsOnly(),
            session_id,
            _ResultWithAlerts(
                [
                    FsmAlert(code="UNCERTAIN_CROSSING", track_id=11, ts=1.5, detail="low conf"),
                    FsmAlert(code="UNCERTAIN_EXIT", track_id=12, ts=2.5, detail="box jumped"),
                ]
            ),
        )

        rows = alert_rows(factory)
        assert sorted(rows) == [
            ("UNCERTAIN_CROSSING", "orange"),
            ("UNCERTAIN_EXIT", "orange"),
        ], f"the uncertainties stayed in memory: {rows}"
        assert note is not None, "nothing was written on the load for a person to read"

    @pytest.mark.postgres
    def test_camera_offline_and_poor_view_become_a_camera_status_and_never_a_row(
        self, factory: Any
    ) -> None:
        """EXECUTES. The finding, by execution rather than by grep.

        `LiveReporter.on_alert` is the live worker's whole alert sink. Run it with the two
        condition codes and what changes is `cameras.status`; the `alerts` table stays empty.
        So neither condition ever enters the FS-604 review queue or history, and an operator
        asking afterwards *"why was the count unreliable at 14:00?"* finds nothing.

        Asserted in the failing direction, like the scan above: the day either code writes a
        row, this fails and the verdict is re-taken."""
        from app.api.deps import load_settings
        from app.models import Camera
        from app.vision.camera_worker import LiveReporter

        camera_id = seed_camera(factory, CAM_RELAY, status="OK")
        with factory() as db:
            camera = db.get(Camera, camera_id)
            assert camera is not None
            db.expunge(camera)

        reporter = LiveReporter(load_settings(), factory, camera)
        reporter.on_alert("CAMERA_OFFLINE", "Camera Offline", 0.0)
        with factory() as db:
            offline = db.get(Camera, camera_id)
            assert offline is not None
            assert offline.status == "OFFLINE", "the worker's alert sink wrote no status either"
        reporter.on_alert("POOR_VIEW", "Poor Camera View", 1.0)
        with factory() as db:
            poor = db.get(Camera, camera_id)
            assert poor is not None
            assert poor.status == "POOR_VIEW"

        assert alert_rows(factory) == [], (
            "CAMERA_OFFLINE or POOR_VIEW now writes an alerts row — good. This finding is "
            f"out of date and NO_PRODUCER must be re-taken. Rows: {alert_rows(factory)}"
        )

    @pytest.mark.postgres
    def test_below_floor_reaches_the_live_banner_and_no_further(self, factory: Any) -> None:
        """EXECUTES (the banner half). The distinction that IS the finding: the *condition* is
        implemented and an operator watching at the time sees it. What does not exist is the
        alert **row**, so the condition is live-only — never in the Alerts queue, never in
        history.

        The banner half runs the real `api/routers/system._banners_for` against a real
        `cameras` row. The "no row" half is the scan above, and is inspection, not execution:
        proving a negative about every code path is not something this pass does."""
        from app.api.deps import load_settings
        from app.api.routers.system import _banners_for
        from app.models import Camera
        from app.vision.health import BANNER_BELOW_FLOOR

        camera_id = seed_camera(factory, CAM_TTL, status="OK", below_floor=True, analysis_fps=None)
        with factory() as db:
            camera = db.get(Camera, camera_id)
            assert camera is not None
            banners = _banners_for(camera, load_settings())

        assert BANNER_BELOW_FLOOR in banners, (
            "the live banner path has gone too, which would make this a total gap rather "
            f"than a history gap. Banners: {banners}"
        )
        assert alert_rows(factory) == [], "reading a banner wrote an alert row"


# ======================================================================================
# Fix 3 — FS-404 was written, tested, and never called from production
# ======================================================================================


def _sack_on_the_bed(track_id: int = 7, video_ts: float = 0.0) -> Any:
    from app.vision.observations import FrameObservation, TrackedObject

    return FrameObservation(
        camera_id=CAM_RELAY,
        ts=1_000.0 + video_ts,
        video_ts=video_ts,
        model_version_name="sac86-fixture",
        sacks=[
            TrackedObject(
                track_id=track_id,
                class_name="sack",
                bbox=(4.0, 4.0, 6.0, 6.0),
                confidence=0.9,
                zones={"v1": True},
            )
        ],
        vehicles=[],
    )


class TestFix3Fs404IsReachedFromProduction:
    """The claim: sacks already on the bed when a load opens count for zero. The defect was
    not that the rule was wrong — it was implemented and it had a passing test. The defect
    was that no production module called it.

    Round 1 checked that with three substring searches for the string `FS-404`, and **every
    occurrence of `FS-404` in all three modules is inside a comment or a docstring**. So
    deleting the only live call site survived at exit 0, and so did switching the upload
    path's adoption off. Both are checked by running the code now."""

    @pytest.mark.postgres
    def test_the_live_worker_adopts_the_cargo_already_on_the_bed_when_a_session_opens(
        self, factory: Any
    ) -> None:
        """EXECUTES. The real `FrameHandler.__call__` — the live worker's per-frame callback —
        driven across the assignment transition that is the only moment it can adopt, with a
        real `CountingFsm` behind it and a real session row in front of it.

        Two things are asserted because the defect broke both: the sack becomes a ghost
        (contribution zero, so it is not counted as a fresh load) and `preexisting_sacks` is
        set on the session (the operator's cue that NET means "loaded during this session").
        Deleting the call site leaves the sack counted and the badge unset — an over-count on
        a session record that looks clean."""
        from app.models import SessionRow
        from app.vision.camera_worker import NO_SESSION, FrameHandler
        from app.vision.counting_fsm import CountingFsm, FsmParams

        camera_id = seed_camera(factory, CAM_RELAY)
        session_id = seed_session(factory, camera_id)
        fsm = CountingFsm(FsmParams())

        class _PipelineWithARealFsm:
            def __init__(self) -> None:
                self.fsm = fsm
                self.session_id = NO_SESSION

        class _AssignedOnce:
            def __init__(self, value: int) -> None:
                self._value: int | None = value

            def poll(self) -> int | None:
                value, self._value = self._value, None
                return value

            def reconcile(self, _factory: object, _now: float) -> int | None:
                """SAC-92 seam; None because this test scripts pub/sub."""
                return None

        class _CoverageThatRecords:
            def __init__(self) -> None:
                self.followed: list[int] = []

            def follow(self, session: int, result: Any) -> None:
                self.followed.append(session)

        class _JustEnough:
            """The attributes `FrameHandler.__call__` touches, and nothing else. A mock of
            `_adopt_preexisting` would have let the mutation through again."""

            def __init__(self) -> None:
                self._assignments = _AssignedOnce(session_id)
                self._pipeline = _PipelineWithARealFsm()
                self._gate = None
                self._factory = factory
                self._camera_id = camera_id
                self._result = None
                self._reporter = None
                self._images = None
                # FS-902: FrameHandler.__call__ now also drives a session recorder. A mock
                # of "the attributes it touches, and nothing else" has to carry this one too,
                # or the method AttributeErrors before it ever reaches the adoption it tests.
                self._recorder = None
                # SAC-59: and the auto-archiver it triggers on a load closing. Same reason —
                # `__call__` reads `self._archiver` on every transition.
                self._archiver = None
                self.coverage = _CoverageThatRecords()

        handler = _JustEnough()
        FrameHandler.__call__(handler, _sack_on_the_bed(), None)  # type: ignore[arg-type]

        assert handler.coverage.followed == [session_id], "the assignment transition never ran"
        track = fsm.tracks.get(7)
        assert track is not None and track.is_ghost, (
            "a sack already on the bed when the load opened was NOT adopted, so it will be "
            "counted as a fresh load the first time it moves. This is FS-404 absent from the "
            "running system — the exact defect Fix 3 claims to have closed."
        )
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.preexisting_sacks is True, (
                "preexisting_sacks was never set, so the session record reads as a clean "
                "total on a truck that arrived part-loaded"
            )

    def test_the_pipeline_honours_the_adopt_flag_in_both_directions(self) -> None:
        """EXECUTES. `CameraPipeline._maybe_adopt_preexisting` — the path an upload takes,
        which has no session-open moment for the session manager to act on.

        Both directions, because a flag that changes nothing is a flag that can be flipped
        without a test noticing: on, the standing cargo is adopted and the badge callback
        fires; off, nothing happens and every sack in the first frame is a fresh load."""
        from app.vision.counting_fsm import CountingFsm, FsmParams, VehicleZone
        from app.vision.geometry import Box
        from app.vision.pipeline import CameraPipeline

        zones = {"v1": VehicleZone(vehicle_key="v1", zone=Box(0.0, 0.0, 10.0, 10.0))}

        class _JustEnough:
            """The attributes `_maybe_adopt_preexisting` reads."""

            def __init__(self, *, enabled: bool) -> None:
                self.adopt_preexisting_on_start = enabled
                self._preexisting_done = False
                self._first_media_ts: float | None = None
                self.fsm = CountingFsm(FsmParams())
                self.session_id = 1
                self.source_tag = "UPLOAD"
                self.badged: list[int] = []

            def on_preexisting(self, adopted: list[int]) -> None:
                self.badged.extend(adopted)

            def _safe_call(self, callback: Any, *args: Any, result: Any = None) -> bool:
                if callback is not None:
                    callback(*args)
                return True

        on = _JustEnough(enabled=True)
        CameraPipeline._maybe_adopt_preexisting(on, _sack_on_the_bed(), zones)  # type: ignore[arg-type]
        assert on.badged == [7], "adoption is on and the cargo already on the bed was not adopted"
        assert on.fsm.tracks[7].is_ghost

        off = _JustEnough(enabled=False)
        CameraPipeline._maybe_adopt_preexisting(off, _sack_on_the_bed(), zones)  # type: ignore[arg-type]
        assert off.badged == [] and off.fsm.tracks == {}, (
            "the flag is not what decides adoption, so switching it off is untestable"
        )

    @pytest.mark.postgres
    def test_the_pipeline_the_upload_worker_builds_adopts_the_standing_load(
        self, factory: Any, monkeypatch: Any
    ) -> None:
        """EXECUTES. `build_pipeline_factory` — the upload worker's real assembler — run to
        get a real `CameraPipeline`, which then adopts through its own
        `_maybe_adopt_preexisting` and sets the badge through the real
        `_preexisting_badge` closure on a real session row.

        This is the case that was missing. `adopt_preexisting_on_start=False` was killed only
        by reading the AST for the literal, and an AST check cannot tell a flag that is
        passed from a flag that is obeyed: the argument could be renamed, or the constructor
        could stop reading it, with the read-the-source test still green. Here the value
        travels the whole way — config to constructor to adoption to the `preexisting_sacks`
        column — so the upload path's FS-404 compliance is asserted by what the code did.

        Only the detector is stood in for, because resolving one loads model weights. It
        contributes a `model_version_name` and nothing this test asserts on."""
        from app.api.deps import load_settings
        from app.models import SessionRow
        from app.services import upload_worker_main
        from app.vision.counting_fsm import VehicleZone
        from app.vision.geometry import Box

        camera_id = seed_camera(factory, CAM_RELAY)
        session_id = seed_session(factory, camera_id)

        class _DetectorStub:
            model_version_name = "sac86-fixture"

        monkeypatch.setattr(upload_worker_main, "_detector", lambda *a, **k: _DetectorStub())
        make = upload_worker_main.build_pipeline_factory(load_settings(), factory)
        pipeline = make(session_id=session_id, path=Path("/nonexistent/sac86.mp4"))

        assert pipeline.adopt_preexisting_on_start is True, (
            "the upload worker built a pipeline with FS-404 adoption switched off: every "
            "sack already on the bed in the first frame is counted as a fresh load, in the "
            "direction that inflates the number a dispute is being settled with"
        )
        zones = {"v1": VehicleZone(vehicle_key="v1", zone=Box(0.0, 0.0, 10.0, 10.0))}
        pipeline._maybe_adopt_preexisting(_sack_on_the_bed(), zones)

        adopted = pipeline.fsm.tracks.get(7)
        assert adopted is not None and adopted.is_ghost, (
            "the pipeline the upload worker builds did not adopt the cargo already on the "
            "bed, so FS-804's 'identical pipeline' is a pipeline missing one rule"
        )
        with factory() as db:
            row = db.get(SessionRow, session_id)
            assert row is not None and row.preexisting_sacks is True, (
                "the upload worker's own on_preexisting callback never set the badge, so an "
                "upload of a part-loaded truck reports a net with nothing to explain it"
            )

    def test_the_upload_worker_asks_the_pipeline_to_adopt(self) -> None:
        """INSPECTS. No longer the only check on this: the executing test above now
        builds the same pipeline and adopts through it. This one is kept because it reads
        **every** call site passing the keyword, including one the executing test does not
        construct, and it fails on a `False` that the constructor has stopped reading.

        It was the whole of Fix 3's upload coverage in round 1, and that was the weakness:
        an AST check cannot tell a flag that is passed from a flag that is obeyed.

        FS-804 promises an uploaded video is analysed by the identical pipeline. With this
        `False` it is analysed by a pipeline missing one rule, in the direction that inflates
        the number a dispute is being settled with — measured at two false +1s inside the
        first three seconds of real mill footage."""
        source = (APP / "services/upload_worker_main.py").read_text()
        values = [
            keyword.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            for keyword in node.keywords
            if keyword.arg == "adopt_preexisting_on_start"
        ]
        assert values, "the upload worker no longer asks the pipeline to adopt at all"
        for value in values:
            assert isinstance(value, ast.Constant) and value.value is True, (
                "the upload path builds its pipeline with adoption switched off: every sack "
                "already on the bed in the first frame is counted as a fresh load"
            )

    @pytest.mark.parametrize(
        "module",
        ["services/sessions.py", "vision/camera_worker.py", "services/upload_worker_main.py"],
    )
    def test_fs404_is_cited_where_traceability_expects_it(self, module: str) -> None:
        """INSPECTS and weak on purpose — a citation, not behaviour. It is kept because
        `tools/traceability.py --check` measures exactly this and an id with no reference is a
        definite gap. The behaviour is covered by the two executing tests above; round 1's
        error was presenting three checks of this shape as a verdict of HOLDS."""
        assert "FS-404" in (APP / module).read_text(), f"FS-404 is no longer cited in {module}"

    def test_fs404_is_named_by_a_test_other_than_this_one(self) -> None:
        """INSPECTS. Round 1's version globbed `backend/tests/test_*.py` for `FS-404` — and
        its own file contains `FS-404` eight times, so it matched itself and could not fail.
        Self-exclusion is what makes it a check rather than a tautology."""
        named = sorted(
            path.name
            for path in (REPO / "backend/tests").glob("test_*.py")
            if path.resolve() != THIS_FILE and "FS-404" in path.read_text()
        )
        assert named, "no test outside this pass names FS-404"


# ======================================================================================
# Fix 4 — a gap nobody has watched must be visible to every reader
# ======================================================================================

#: Every production function that asks "has anybody looked at this window?". All three are
#: run against a real database below; a mutation to any one of them fails a named test.
#:
#: This tuple is ASSERTED, not merely stated: `test_no_reader_narrows_gap_status_to_a_single_state`
#: collects every function in `backend/app` that touches `Gap.status`, subtracts the work queues,
#: and requires the remainder to be exactly this. A fourth reader added anywhere in the tree
#: fails that test until it is listed here and given execution in `_read_gap_flags`, which is the
#: whole point of writing the list down. Round 3 found it declared and never read.
GAP_READERS = (
    "services/recovery.py:session_is_unverified",
    "services/recovery.py:gap_total_seconds",
    "api/routers/sessions.py:_unverified_sessions",
)

#: The one function entitled to compare `Gap.status` to a single literal, and why: it is a
#: WORK QUEUE, not a reader. `catch_up_gap` wants that one state specifically, which is the
#: opposite of a reader asking whether anybody has looked. Exempted by NAME.
#:
#: Round 1 exempted it by skipping any line containing the word `PENDING`, while its own
#: docstring named `== "PENDING"` as "the same mistake mirrored" — a guard that exempts the
#: case it describes, and the sixth of those found on this project.
WORK_QUEUES = {("services/recovery.py", "pending_gaps")}


def _read_gap_flags(factory: Any, session_id: int) -> tuple[bool, float, set[int]]:
    """All three production readers, run for real."""
    from app.api.routers.sessions import _unverified_sessions
    from app.services.recovery import gap_total_seconds, session_is_unverified

    with factory() as db:
        return (
            session_is_unverified(db, session_id),
            gap_total_seconds(db, session_id),
            _unverified_sessions(db, [session_id]),
        )


class TestFix4AnUnwatchedGapIsVisibleEverywhere:
    """The defect: two values meant "nobody has watched this" and readers only knew one of
    them. `recover_on_start` wrote PENDING; only the opt-in `catchup` profile ever wrote
    UNVERIFIED; every reader asked `status == "UNVERIFIED"`. On a default install no gap ever
    satisfied any reader — no red flag in History, no MISSING_VIDEO in the review queue,
    `gap_total_seconds` returning 0.0 — while Session detail showed the same gap as an
    interruption."""

    def test_pending_and_unverified_are_both_not_verified(self) -> None:
        """CONSTANT. BR-19 says never assume zero movement in a gap, and "we have not looked
        yet" is not a verification, so PENDING belongs in the set."""
        assert GAP_PENDING in NOT_VERIFIED
        assert GAP_UNVERIFIED in NOT_VERIFIED

    def test_recovered_is_not_in_the_set(self) -> None:
        """CONSTANT. The set has to exclude something or it is not a filter. If RECOVERED were
        in it, every gap would carry the red mark for ever and the feature would be noise."""
        assert GAP_RECOVERED not in NOT_VERIFIED

    @pytest.mark.postgres
    @pytest.mark.parametrize("status", [GAP_PENDING, GAP_UNVERIFIED])
    def test_every_reader_flags_a_gap_nobody_watched(self, factory: Any, status: str) -> None:
        """EXECUTES. A real gap row in a real database, through all three production readers,
        in BOTH states that mean "nobody has looked".

        Both states is the point. A reader narrowed to `("UNVERIFIED",)` passes the second
        case and fails the first; one narrowed to `== "PENDING"` does the reverse. Round 1
        checked neither, and both mutations survived at exit 0."""
        camera_id = seed_camera(factory, CAM_RELAY)
        session_id = seed_session(factory, camera_id)
        insert_gap(factory, camera_id, session_id, status, seconds=90)

        unverified, seconds, flagged = _read_gap_flags(factory, session_id)

        assert unverified is True, (
            f"a {status} gap does not mark its session unverified: no red flag in History and "
            "no MISSING_VIDEO in the FS-604 review queue for a window nobody watched"
        )
        assert seconds == pytest.approx(90.0), (
            f"gap_total_seconds reports {seconds} for 90 unwatched seconds — the figure an "
            "operator uses to decide whether to trust a count"
        )
        assert flagged == {session_id}, "the History page does not flag the session"

    @pytest.mark.postgres
    def test_no_reader_flags_a_recovered_gap(self, factory: Any) -> None:
        """EXECUTES. The other direction, and it matters as much: a set that excludes nothing
        is not a filter, and every gap would carry the red mark for ever."""
        camera_id = seed_camera(factory, CAM_RELAY)
        session_id = seed_session(factory, camera_id)
        insert_gap(factory, camera_id, session_id, GAP_RECOVERED, seconds=90)

        unverified, seconds, flagged = _read_gap_flags(factory, session_id)

        assert unverified is False, "a recovered gap still marks its session unverified"
        assert seconds == 0.0, f"a recovered gap counts {seconds} unwatched seconds"
        assert flagged == set(), "the History page flags a session whose gap was recovered"

    def test_no_reader_narrows_gap_status_to_a_single_state(self) -> None:
        """INSPECTS AST. Two shapes, because round 1 saw neither of them.

        `Gap.status == "..."` was matched by a regex that then **skipped any line containing
        PENDING** — so `== "PENDING"` walked through the guard whose own docstring named it.
        And `Gap.status.in_((...))` was not looked for at all, so a reader narrowed to
        `.in_(("UNVERIFIED",))` was invisible. Exemption is by function name now, not by
        substring."""
        offenders = []
        touches_gap_status: list[str] = []
        for path in app_sources():
            module = relpath(path)
            tree = ast.parse(path.read_text())
            for function in ast.walk(tree):
                # Both node types, always. An `async def` reader is an `ast.AsyncFunctionDef`
                # and matches neither branch of an `ast.FunctionDef` check, so this guard used
                # to let a planted `async def` reader narrowing to `== "UNVERIFIED"` through at
                # exit 0 while the identical function spelled `def` failed. Every reader in the
                # tree happens to be sync today, so no verdict was ever false -- but the guard
                # was one keyword away from being blind, which is the defect this whole file
                # exists to catch. `TestThePassItself` now asserts it for every walk here.
                if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                if any(
                    isinstance(node, ast.Attribute) and _is_gap_status(node)
                    for node in ast.walk(function)
                ):
                    touches_gap_status.append(f"{module}:{function.name}")
                if (module, function.name) in WORK_QUEUES:
                    continue
                for node in ast.walk(function):
                    # `where` is built inside the branches, not before them: ast.walk yields
                    # nodes with no position at all (ast.arguments among them), so touching
                    # .lineno up here raised AttributeError on the first function it met.
                    if isinstance(node, ast.Compare) and _is_gap_status(node.left):
                        if any(isinstance(c, ast.Constant) for c in node.comparators):
                            where = f"{module}:{function.name}:{node.lineno}"
                            offenders.append(f"{where}: Gap.status == a single literal")
                    if isinstance(node, ast.Call) and _is_gap_status_in(node):
                        if not any(
                            isinstance(a, ast.Name) and a.id == "NOT_VERIFIED" for a in node.args
                        ):
                            where = f"{module}:{function.name}:{node.lineno}"
                            offenders.append(f"{where}: Gap.status.in_ a literal set")
        assert not offenders, (
            "a gap reader narrows status to one state instead of asking NOT_VERIFIED:\n  "
            + "\n  ".join(offenders)
        )
        # GAP_READERS was declared and read by nothing until round 3 said so. Pin it: the set
        # of functions this guard actually walked, minus the work queues, IS the reader list.
        # A new reader appearing anywhere in `backend/app` now fails here until somebody adds
        # it to GAP_READERS and gives it a real row in `_read_gap_flags` -- which is the only
        # thing that makes "all readers are covered" mean anything.
        queues = {f"{module}:{name}" for module, name in WORK_QUEUES}
        assert sorted(set(touches_gap_status) - queues) == sorted(GAP_READERS), (
            "the set of production functions reading Gap.status is no longer the set this pass "
            f"executes. Walked {sorted(set(touches_gap_status) - queues)}; GAP_READERS declares "
            f"{sorted(GAP_READERS)}. A reader missing from GAP_READERS is a reader nothing here "
            "runs against a real gap row -- exactly the blindness this pass exists to catch."
        )

    def test_every_reader_of_the_set_imports_it_rather_than_copying_it(self) -> None:
        """INSPECTS. Two copies of a tuple are two things that can drift. There is one, and
        the readers import it."""
        importers = [
            relpath(p)
            for p in app_sources()
            if "NOT_VERIFIED" in p.read_text() and p.name != "recovery.py"
        ]
        assert importers, "nothing imports NOT_VERIFIED, so no reader uses it"
        for module in importers:
            text = (APP / module).read_text()
            assert "from app.services.recovery import" in text, (
                f"{module} names NOT_VERIFIED without importing it — a second copy"
            )


def _is_gap_status(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "status"
        and isinstance(node.value, ast.Name)
        and node.value.id == "Gap"
    )


def _is_gap_status_in(node: ast.Call) -> bool:
    func = node.func
    return isinstance(func, ast.Attribute) and func.attr == "in_" and _is_gap_status(func.value)


# ======================================================================================
# The pass itself
# ======================================================================================

#: How many test FUNCTIONS in this module carry each tag. Parametrised functions count once
#: here; the collected-item count is higher and is quoted from an actual run in the write-up.
#
# 12 EXECUTES, and the arithmetic is worth writing down because two rounds got it wrong in
# opposite directions.
#
# Round 1 declared 10 against 1. Round 2 declared 8 against 10 -- it lowered the number,
# which read as the honest direction, but 8 was what `_tagged_tests` COUNTED, and that
# counter walked `ast.FunctionDef` only. The two `async def` relay tests were invisible to
# it. So the correction to 8 was not measured either: it reconciled the declaration with a
# blind tally, and the two tests it declared missing were in the file all along.
#
# 10 were there when this round started. The two added here are new and genuinely execute:
# `test_the_relay_opens_on_the_newest_frame_and_not_a_stale_one` and
# `test_the_pipeline_the_upload_worker_builds_adopts_the_standing_load` -- the second
# because `adopt_preexisting_on_start=False` had died only by an AST read of the literal,
# and an AST read cannot tell a flag that is passed from a flag that is obeyed.
DECLARED_TAGS: dict[str, int] = {
    "EXECUTES": 12,
    "INSPECTS": 11,
    "CONSTANT": 3,
    "SCANNER": 1,
    "GATE": 1,
    "SELFCHECK": 1,
}


def _unreachable() -> list[str]:
    """Why the executing half cannot run here, if it cannot."""
    reasons = []
    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    try:
        make_redis(url).ping()
    except Exception as exc:  # noqa: BLE001 - any failure means the executing half is out
        reasons.append(f"no Redis at {url}: {exc}")
    database = os.environ.get("DATABASE_URL", "")
    try:
        with sa.create_engine(database, future=True).connect() as connection:
            connection.execute(sa.text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        reasons.append(f"no database at {database}: {exc}")
    return reasons


def _test_functions() -> list[Any]:
    """Every test function in this module — `async def` ones included.

    **`ast.FunctionDef` alone was the bug, and it is the bug this whole file is about.** An
    `async def` test is an `ast.AsyncFunctionDef` and matches neither branch of that check,
    so the two relay tests — the only tests that drive the relay, and the only ones that can
    fail when the relay reads a key nobody writes — were invisible to the tally. The
    declaration was then lowered to 8 to match what the blind counter saw, and the number
    looked honest precisely because the counter could not see the two it was missing.

    A tally that cannot see a whole class of the thing it counts is a dead guard, like a
    status check that skips the line naming the state it is looking for. Both node types
    now, and `TestThePassItself` asserts that async tests are still visible."""
    tree = ast.parse(THIS_FILE.read_text())
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.name.startswith("test_")
    ]


def _blind_function_def_checks() -> list[str]:
    """Every `isinstance(..., ast.FunctionDef)` in THIS file that forgot `AsyncFunctionDef`.

    The general lesson, not just the instance: **an AST check that enumerates node types is
    blind to the ones it forgot.** Twice on this ticket the forgotten type was
    `ast.AsyncFunctionDef` — first in the tag tally, then in the Fix 4 narrowing guard, where
    a planted `async def` reader narrowing `Gap.status == "UNVERIFIED"` passed at exit 0 while
    the identical `def` failed. Reviewing for it does not scale; asserting it does. Any future
    walk here that filters function definitions must name both node types or fail this."""
    tree = ast.parse(THIS_FILE.read_text())
    blind = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _callee_name(node) == "isinstance"):
            continue
        if len(node.args) != 2:
            continue
        named = {child.attr for child in ast.walk(node.args[1]) if isinstance(child, ast.Attribute)}
        if "FunctionDef" in named and "AsyncFunctionDef" not in named:
            blind.append(f"{THIS_FILE.name}:{node.lineno}")
    return blind


def _tagged_tests() -> dict[str, list[str]]:
    """Every test function in this module, by the tag its docstring opens with."""
    out: dict[str, list[str]] = {}
    for node in _test_functions():
        doc = ast.get_docstring(node) or ""
        tag = doc.split(".", 1)[0].split(" ", 1)[0].strip()
        out.setdefault(tag, []).append(node.name)
    return out


class TestThePassItself:
    """Round 1 recorded its verdicts by exit code, and an exit code cannot tell `25 passed`
    from `22 passed, 3 skipped`. On a host with no Redis the pass reported success having
    executed none of Fix 1, and the document said "every check is by execution"."""

    def test_no_verdict_may_be_recorded_unless_the_executing_half_can_run(self) -> None:
        """GATE. Fails — deliberately, loudly — when the services this pass executes against
        are absent, so a green run cannot mean "nothing was executed".

        `SAC13_INSPECTION_ONLY=1` is the acknowledged escape hatch: it turns the failure into
        a skip whose reason names what was NOT checked, for someone who genuinely wants the
        inspecting half alone. What it must never do is stay silent.

        Round 3 found that under the documented `-q` invocation it *was* silent: pytest prints
        skip reasons only with `-rs` or `-v`, so the only difference an opt-out run showed was
        one more `s` in the progress line. An escape hatch whose whole purpose is to be noticed
        must be noticed at the verbosity people actually use, so the acknowledgement is now
        raised as a warning as well. The warnings summary is printed under `-q`."""
        reasons = _unreachable()
        if not reasons:
            return
        detail = "; ".join(reasons)
        if os.environ.get(INSPECTION_ONLY_ENV) == "1":
            warnings.warn(
                f"SAC-13 VERIFICATION PASS: INSPECTION ONLY ({INSPECTION_ONLY_ENV}=1). "
                "The executing half did not run: Fix 1 is not verified at all, and Fix 2's "
                "drain, Fix 3's live adoption and all of Fix 4's readers are unverified in "
                f"this run. NO VERDICT MAY BE RECORDED FROM IT. ({detail})",
                InspectionOnlyWarning,
                stacklevel=1,
            )
            pytest.skip(
                f"{INSPECTION_ONLY_ENV}=1 — INSPECTION ONLY. Fix 1 is not verified at all, and "
                "Fix 2's drain, Fix 3's live adoption and all of Fix 4's readers are "
                f"unverified in this run. No verdict may be recorded from it. ({detail})"
            )
        pytest.fail(
            "REFUSING TO RECORD A VERDICT. The executing half of this pass cannot run here, "
            f"so a passing exit code would mean nothing: {detail}. Start the services, or set "
            f"{INSPECTION_ONLY_ENV}=1 to acknowledge that only the inspecting half ran."
        )

    def test_every_test_here_declares_whether_it_executes_or_only_reads(self) -> None:
        """SELFCHECK. The document says how much of this pass executes production code. That
        number came from a reviewer counting by hand last time, and the document's own claim
        contradicted it. It is asserted here so the two cannot drift again."""
        # The tally counted `ast.FunctionDef` only, so every `async def` test was invisible
        # to it and the declaration was lowered to match the blind count. This assertion is
        # the guard against that returning: if the walker stops seeing async tests, the two
        # relay tests -- the only checks that can fail when the relay reads a key nobody
        # writes -- disappear from the count without anything going red.
        asynchronous = [n.name for n in _test_functions() if isinstance(n, ast.AsyncFunctionDef)]
        assert asynchronous, (
            "no async test is visible to this tally. Either the walker is blind to "
            "ast.AsyncFunctionDef again, or the relay tests are gone and Fix 1 has no "
            "executing check at all. Both are the same failure: a number nobody measured."
        )
        blind = _blind_function_def_checks()
        assert not blind, (
            "an AST check in this file filters ast.FunctionDef without ast.AsyncFunctionDef, "
            f"so `async def` is invisible to it: {blind}. That exact omission hid two async "
            "relay tests from the tag tally, and left the Fix 4 narrowing guard passing a "
            "planted async gap reader at exit 0. An AST check that enumerates node types is "
            "blind to the ones it forgot; name both."
        )
        tagged = _tagged_tests()
        unknown = {tag: names for tag, names in tagged.items() if tag not in DECLARED_TAGS}
        assert not unknown, (
            "a test here opens its docstring with something that is not one of "
            f"{sorted(DECLARED_TAGS)}: {unknown}"
        )
        counted = {tag: len(names) for tag, names in tagged.items()}
        assert counted == DECLARED_TAGS, (
            "the execute-vs-inspect tally has changed and the write-up now overstates or "
            f"understates it. Counted {counted}, declared {DECLARED_TAGS}."
        )
        assert sum(counted.values()) == len(_test_functions()), (
            "a test function carries no tag at all and so is in no bucket above"
        )
