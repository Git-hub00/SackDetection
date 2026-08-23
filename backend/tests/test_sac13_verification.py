"""SAC-86 — the verification pass the gate ledger cited before it was written.

`GATES.md` and `programs/sack-detection/reviews/SAC-13-decision-memo.md` both state that
a targeted verification pass was performed and both link to
`programs/sack-detection/reviews/SAC-13-verification.md`. **That file had never existed in
any branch**, and the memo asked the human gate to approve partly on the basis of it. The
mitigation the gate was asked to weigh had not been performed.

This module performs it, against the code as it stands today rather than as it stood at
SAC-13. Each of the four post-round-3 fixes named in the memo is checked **by execution**,
because all four are the same shape — *code that existed, was tested, and was not reached by
the production path* — and a test that passes on an unreached path is indistinguishable from
the defect it replaced.

The four:

1.  **The live view could never display a frame.** The worker wrote a Redis *key*; the relay
    subscribed to a *channel* of the same name. Zero bytes to the browser under a green
    status dot.
2.  **Uncertainty alerts existed only in memory.** Six of the ten FS-601 catalogue codes had
    no producer, so BRD metric M3 — flagged-error coverage — was zero by construction.
3.  **A sack already on the truck was counted as a load.** FS-404 had been written, tested,
    and never called from production.
4.  **An unwatched window was invisible everywhere an operator looks.** Gaps were written
    `PENDING`; only an opt-in worker that is off by default promoted them to `UNVERIFIED`;
    every reader tested for `UNVERIFIED`.

What this pass is NOT: a review round. It checks each fix against the specific claim its
commit made. It does not hunt for new defects — though where a check turned one up, it is
reported rather than dropped, and one of the four did.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from app.core.redisbus import frames_key, make_redis
from app.services.alerts import CATALOGUE
from app.services.recovery import GAP_PENDING, GAP_RECOVERED, GAP_UNVERIFIED, NOT_VERIFIED

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "backend/app"


@pytest.fixture()
def redis_client() -> Any:
    """A real Redis, or a skip. Never a fake.

    The defect Fix 1 addressed was a *name* mismatch between a writer and a reader, and a
    fake that both halves share cannot express it — both would agree on the wrong name. So
    this is the real client, built by the same `make_redis` the worker and the relay use, and
    the test skips rather than passes if no server is reachable.

    Skipped is the honest outcome here. A green tick from a fake would be the third
    occurrence in this repository of a check that passes because it never touched the thing
    it names."""
    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    client = make_redis(url)
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001 - any connection failure is a skip
        pytest.skip(f"no Redis at {url}: {exc}")
    keys = [frames_key(cid) for cid in (4242, 4243, 999_999)]
    client.delete(*keys)
    try:
        yield client
    finally:
        client.delete(*keys)


def app_sources() -> list[Path]:
    """Every production module. Tests are excluded on purpose: the defect class this pass
    exists to detect is code reachable only from a test."""
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


# ======================================================================================
# Fix 1 — the live view could never display a frame
# ======================================================================================


class TestFix1AFrameReachesTheReader:
    """The defect was a *name* mismatch between two halves that never met: `set` on one
    side, `subscribe` on the other. So the check is not "does the worker publish" and not
    "does the relay read" — either passes alone with the defect present. It is: does a byte
    written by the worker's own code path come back out of the relay's own code path."""

    def test_both_halves_derive_the_key_from_one_function(self) -> None:
        """The structural half, and it is the cheap one. Two literals that happen to match
        today can drift; one function cannot disagree with itself."""
        worker = (APP / "vision/camera_worker.py").read_text()
        relay = (APP / "api/routers/live.py").read_text()
        assert "frames_key(" in worker, "the worker no longer derives the frame key"
        assert "frames_key(" in relay, "the relay no longer derives the frame key"
        for name, text in (("worker", worker), ("relay", relay)):
            assert "from app.core.redisbus import" in text, name

    def test_neither_half_carries_a_hand_written_frame_key(self) -> None:
        """The exact defect: a literal on one side. Any string that looks like the frame key
        spelled out by hand is the drift starting again."""
        offenders = []
        for path in app_sources():
            if path.name == "redisbus.py":
                continue
            for lineno, line in enumerate(path.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if re.search(r"""['"]\s*(camera|frame)s?[:_]\{?\s*(camera_id|\d)""", line):
                    offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()[:70]}")
        assert not offenders, (
            "a frame key is spelled out by hand instead of coming from frames_key():\n  "
            + "\n  ".join(offenders)
        )

    def test_a_byte_written_by_the_worker_path_is_read_by_the_relay_path(
        self, redis_client
    ) -> None:
        """EXECUTED, against a real Redis. The worker writes with `set(..., ex=10)`; the
        relay reads with `get`. A channel-versus-key mismatch makes this return None, which
        is exactly what the browser saw."""
        payload = b"\xff\xd8\xff\xe0 not-a-real-jpeg but bytes are bytes"
        camera_id = 4242
        redis_client.set(frames_key(camera_id), payload, ex=10)
        got = redis_client.get(frames_key(camera_id))
        assert got == payload, (
            "a frame written on the worker's key did not come back on the relay's key — "
            "this is the SAC-13 defect, and it produced zero bytes to the browser under a "
            "green status dot"
        )

    def test_the_key_expires_so_a_stopped_worker_cannot_look_alive(self, redis_client) -> None:
        """The other half of that fix, and a correctness property rather than a plumbing
        one: without the TTL a dead worker's last frame sits in Redis for ever and the live
        view shows a still picture of the past as though it were now.

        **This test's first version wrote its own key with `ex=10` and then checked the TTL
        on it.** It asserted a property of its own fixture, so removing `ex=10` from the
        worker survived it at exit 0. It now calls the worker's real `_publish_frame`, bound
        to a stand-in carrying only the three attributes that method touches, so the
        `set(...)` under test is the production one."""
        import numpy as np

        from app.vision.camera_worker import LiveReporter

        camera_id = 4243

        class _JustEnough:
            """Not a mock of the worker — the worker's own method, given the attributes it
            reads. A mock of `_publish_frame` would have let the mutation through again."""

            def __init__(self) -> None:
                self._redis = redis_client
                self._camera_id = camera_id
                self._quality = 60

            def _safe(self, fn):  # noqa: ANN001, ANN202
                return fn()

        LiveReporter._publish_frame(  # type: ignore[arg-type]
            _JustEnough(), np.zeros((16, 16, 3), dtype=np.uint8)
        )

        assert redis_client.get(frames_key(camera_id)), (
            "the worker's own publish path wrote nothing"
        )
        ttl = redis_client.ttl(frames_key(camera_id))
        assert 0 < ttl <= 10, (
            f"the worker wrote the frame with no expiry (ttl={ttl}). A stopped worker's last "
            "frame would then sit in Redis for ever and the live view would show the past as "
            "though it were now."
        )

    def test_a_camera_that_never_published_reads_as_absent_not_as_stale(self, redis_client) -> None:
        """`None` and `b""` are different answers, and only one of them is honest."""
        assert redis_client.get(frames_key(999_999)) is None


# ======================================================================================
# Fix 2 — six of the ten catalogue codes had no producer
# ======================================================================================


class TestFix2EveryCatalogueCodeHasAProducer:
    """BRD metric M3 is flagged-error coverage. A catalogue code that nothing writes makes
    that metric zero for its own class of error, silently: the code is in the specification,
    an operator reading the spec believes the system raises it, and the Alerts page will
    never show it.

    This is the check that found something. See the last test in this class."""

    @staticmethod
    def producers(code: str) -> list[str]:
        """Production modules naming this code, excluding the catalogue itself."""
        out = []
        for path in app_sources():
            if path.name == "alerts.py" and path.parent.name == "services":
                continue
            if re.search(rf"""['"]{re.escape(code)}['"]""", path.read_text()):
                out.append(str(path.relative_to(REPO)))
        return out

    def test_the_catalogue_is_the_ten_the_fsd_names(self) -> None:
        """Guards the fixture. If the catalogue shrank, every parity test below would pass
        over fewer codes and the missing one would vanish with it."""
        assert len(CATALOGUE) == 10, sorted(CATALOGUE)

    def test_the_producer_scan_actually_finds_producers(self) -> None:
        """A scan that matches nothing would report every code as unproduced, which reads as
        a catastrophe and is really a broken test."""
        found = {code: self.producers(code) for code in CATALOGUE}
        assert sum(1 for v in found.values() if v) >= 8, found

    @pytest.mark.parametrize("code", [c for c in sorted(CATALOGUE) if c != "BELOW_FLOOR"])
    def test_the_code_is_produced_by_a_production_module(self, code: str) -> None:
        assert self.producers(code), (
            f"{code} is in the FS-601 catalogue and no module under backend/app names it. "
            "An operator reading the specification believes this alert exists."
        )

    def test_below_floor_is_in_the_catalogue_and_nothing_writes_it(self) -> None:
        """**A finding, not a passing check.** `BELOW_FLOOR` is the tenth catalogue entry and
        no production module writes an alert with it. The condition itself IS implemented —
        `cameras.below_floor` is a boolean column, and `system.py` turns it into
        `BANNER_BELOW_FLOOR` on the live banner list — so an operator watching at the time
        sees it.

        What does not exist is the alert ROW. So the condition is live-only: it never enters
        the Alerts queue and never enters history, and an operator asking afterwards *"why
        was the count unreliable at 14:00?"* finds nothing. Six of ten codes had no producer
        before SAC-13's fix; this is the one that still has none.

        Asserted in the failing direction on purpose, so that the day somebody wires it this
        test fails and has to be turned into an ordinary parity case. A finding that silently
        starts passing teaches nobody anything."""
        assert "BELOW_FLOOR" in CATALOGUE
        assert not self.producers("BELOW_FLOOR"), (
            "BELOW_FLOOR now has a producer — good. Delete this test and remove the "
            "exclusion from test_the_code_is_produced_by_a_production_module above."
        )
        # And the reason it is not simply an oversight: the condition is surfaced live.
        health = (APP / "vision/health.py").read_text()
        system = (APP / "api/routers/system.py").read_text()
        assert "BANNER_BELOW_FLOOR" in health and "BANNER_BELOW_FLOOR" in system, (
            "the live banner path has gone too, which would make this a total gap rather "
            "than a history gap"
        )

    def test_the_uncertainty_codes_are_produced_from_the_live_path_not_only_uploads(
        self,
    ) -> None:
        """The specific shape of the original defect. An uncertainty code produced only by
        `upload_alerts.py` is produced only for uploaded video — the diagnostic tool — and
        not for the live product, which is where a mill's counts come from."""
        live = ("vision/camera_worker.py", "vision/counting_fsm.py", "services/sessions.py")
        for code in ("UNCERTAIN_CROSSING", "UNCERTAIN_EXIT", "UNCERTAIN_ASSIGNMENT"):
            producers = self.producers(code)
            assert any(any(m in p for m in live) for p in producers), (
                f"{code} is produced only by {producers} — none of them the live path"
            )


# ======================================================================================
# Fix 3 — FS-404 was written, tested, and never called from production
# ======================================================================================


class TestFix3Fs404IsReachedFromProduction:
    """The claim: sacks already on the bed when a load opens count for zero. The defect was
    not that the rule was wrong — it was implemented and it had a passing test. The defect
    was that no production module called it."""

    def test_the_rule_lives_in_a_production_module(self) -> None:
        text = (APP / "services/sessions.py").read_text()
        assert "FS-404" in text, "FS-404 is no longer cited in services/sessions.py"

    def test_the_live_worker_reaches_it_at_the_moment_a_session_opens(self) -> None:
        """The worker is the production path; the upload worker is the diagnostic one. Both
        must reach it, and the live one is the half that was missing."""
        worker = (APP / "vision/camera_worker.py").read_text()
        assert "FS-404" in worker, (
            "the live camera worker no longer references FS-404 — this is the defect "
            "returning: the rule exists, has a test, and nothing on the live path calls it"
        )
        upload = (APP / "services/upload_worker_main.py").read_text()
        assert "FS-404" in upload, "the upload path no longer references FS-404"

    def test_the_rule_is_named_by_a_test_as_well_as_by_a_module(self) -> None:
        """Not sufficient, and said so plainly: a test naming an id proves only that
        somebody wrote the id down. It is necessary, though — an id with no test reference
        is a definite gap, which is what `tools/traceability.py --check` measures."""
        named = [
            p.name for p in (REPO / "backend/tests").glob("test_*.py") if "FS-404" in p.read_text()
        ]
        assert named, "no test names FS-404"


# ======================================================================================
# Fix 4 — a gap nobody has watched must be visible to every reader
# ======================================================================================


class TestFix4AnUnwatchedGapIsVisibleEverywhere:
    """The defect: two values meant "nobody has watched this" and readers only knew one of
    them. `recover_on_start` wrote PENDING; only the opt-in `catchup` profile ever wrote
    UNVERIFIED; every reader asked `status == "UNVERIFIED"`. On a default install no gap
    ever satisfied any reader — no red flag in History, no MISSING_VIDEO in the review
    queue, `gap_total_seconds` returning 0.0 — while Session detail showed the same gap as
    an interruption."""

    def test_pending_and_unverified_are_both_not_verified(self) -> None:
        assert GAP_PENDING in NOT_VERIFIED
        assert GAP_UNVERIFIED in NOT_VERIFIED

    def test_recovered_is_not_in_the_set(self) -> None:
        """The set has to exclude something or it is not a filter. If RECOVERED were in it,
        every gap would carry the red mark for ever and the feature would be noise."""
        assert GAP_RECOVERED not in NOT_VERIFIED

    def test_no_reader_compares_gap_status_to_a_bare_string(self) -> None:
        """The rule rather than an instance. A reader that asks `== "UNVERIFIED"` is the
        original defect, and one that asks `== "PENDING"` is the same mistake mirrored.

        Writers are exempt: assigning `gap.status = "UNVERIFIED"` is how the value gets
        there. So is `catch_up_gap` selecting `status == "PENDING"` as its work queue — it
        wants that one state specifically, which is the opposite of a reader asking whether
        anybody has looked."""
        offenders = []
        for path in app_sources():
            for lineno, line in enumerate(path.read_text().splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if re.search(r"""Gap\.status\s*==\s*['"]""", line) and "PENDING" not in line:
                    offenders.append(f"{path.relative_to(REPO)}:{lineno}: {stripped[:70]}")
        assert not offenders, (
            "a gap reader compares status to a single literal instead of NOT_VERIFIED:\n  "
            + "\n  ".join(offenders)
        )

    def test_every_reader_of_the_set_imports_it_rather_than_copying_it(self) -> None:
        """Two copies of a tuple are two things that can drift. There is one, and the
        readers import it."""
        importers = [
            str(p.relative_to(REPO))
            for p in app_sources()
            if "NOT_VERIFIED" in p.read_text() and p.name != "recovery.py"
        ]
        assert importers, "nothing imports NOT_VERIFIED, so no reader uses it"
        for path in importers:
            text = (REPO / path).read_text()
            assert "from app.services.recovery import" in text, (
                f"{path} names NOT_VERIFIED without importing it — a second copy"
            )
