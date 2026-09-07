"""Two cameras on one truck, each with its own traced bed — SAC-67 · FS-103, FS-306.

SAC-117 put two cameras on one loading area and made their counts reconcile. It did not
answer the question an operator asks next: *the bed is not the same shape in the two
pictures*. One camera looks down the length of the trailer, the other across it, and the
polygon that is the truck bed in one is the cab and the yard in the other. A single shared
bed is therefore wrong for at least one of the two cameras — and wrong here means a count
of zero out of a detector that is seeing every sack, because the bed IS the counting
region in fixed-bed mode (FS-306).

`cameras.calibration` was already a per-camera JSONB column rather than a site setting, so
this is not a schema change. What was missing was any test that says so, and a screen:
`ops/first-camera.md` §5 said in writing that *"the dashboard has no bed-tracing screen.
It is an API call"*, which is how the pilot camera came to hold the whole frame as its bed
(SAC-80).

Three things get pinned here, in the order in which a wrong one would bite:

1. **Storage.** Tracing camera B leaves camera A's bed and A's version history untouched.
2. **The pixel region.** Two stored beds become two different regions, and a point in one
   is outside the other — including when the two cameras run at different resolutions,
   because the normalised 0-1 wire format is scaled per camera against that camera's own
   probe.
3. **The pipeline.** The zone each camera counts against is that camera's own bed. This is
   the one that matters, because the first two can both be right while something
   downstream still reads one shared calibration.

The geometry below is two rectangles that do not overlap, which is the point: they stand
for two cameras whose beds share no pixels at all. Both are traced generously (26% and 44%
of their own watched areas), so both are comfortably inside the SAC-80 guard — which is
itself measured per camera, against each camera's OWN watched area.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.models import Camera, LoadingArea

pytestmark = pytest.mark.postgres


#: Down the length of the trailer: a tall bed in the left half of the picture.
A_WATCHED = [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]]
A_BED = [[0.10, 0.30], [0.45, 0.30], [0.45, 0.90], [0.10, 0.90]]
A_BAND = {"y1": 0.30, "y2": 0.90}

#: Across the trailer from the other side: a wide bed in the right half, and a narrower
#: watched area, because this camera also has half the yard in shot.
B_WATCHED = [[0.50, 0.20], [0.98, 0.20], [0.98, 0.90], [0.50, 0.90]]
B_BED = [[0.55, 0.35], [0.92, 0.35], [0.92, 0.75], [0.55, 0.75]]
B_BAND = {"y1": 0.35, "y2": 0.75}

#: In A's bed and outside B's, and the reverse. Normalised, scaled per camera below.
IN_A_ONLY = (0.25, 0.60)
IN_B_ONLY = (0.70, 0.55)


def _body(watched: list[list[float]], bed: list[list[float]], band: dict) -> dict:
    return {"loading_zone": watched, "bed_band": band, "fixed_bed_zone": bed}


@pytest.fixture()
def one_area_two_cameras(api_engine: sa.engine.Engine) -> tuple[int, int, int]:
    """One loading area, two cameras on it, at DIFFERENT resolutions.

    The resolutions differ deliberately. The wire format is normalised 0–1 and each
    camera's own probe is the ruler it is scaled by, so two cameras at one resolution
    would let a shared-scaling bug through: the same fractions would land on the same
    pixels for both and every assertion below would still pass.
    """
    from app.core.db import make_session_factory

    with make_session_factory(api_engine)() as db:
        # Unique per test: `api_engine` is migrated once and not truncated between
        # tests, and `loading_areas.name` is unique.
        tag = uuid4().hex[:8]
        area = LoadingArea(name=f"bay-two-angles-{tag}")
        db.add(area)
        db.flush()
        cameras = [
            Camera(
                name=f"{name}-{tag}",
                area_id=area.id,
                stream_url=f"rtsp://cam/{name}",
                is_primary=primary,
                counts_sacks=True,
                status="OK",
                probe={"width": width, "height": height},
            )
            for name, primary, width, height in (
                ("down-the-trailer", True, 1920, 1080),
                ("across-the-trailer", False, 1280, 720),
            )
        ]
        db.add_all(cameras)
        db.commit()
        return int(area.id), int(cameras[0].id), int(cameras[1].id)


def _stored(api_engine: sa.engine.Engine, camera_id: int) -> dict:
    with api_engine.begin() as conn:
        return conn.execute(
            sa.text("select calibration from cameras where id = :i"), {"i": camera_id}
        ).scalar_one()


def _line_body(watched: list[list[float]], bed: list[list[float]], band: dict, line: dict) -> dict:
    body = _body(watched, bed, band)
    body["counting_line"] = line
    return body


class TestTheCountingLineIsStoredPerCamera:
    """The hand-drawn counting line threads through PUT /calibration into the JSONB, scoped
    to the camera it was drawn on, and a line with no side to cross is refused on write —
    the same silent-zero guard every other shape on this endpoint gets."""

    A_LINE = {"a": [0.5, 0.05], "b": [0.5, 0.95], "inside": [0.9, 0.5]}

    def test_a_saved_line_is_stored_and_leaves_the_other_camera_alone(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        _, cam_a, cam_b = one_area_two_cameras
        assert (
            client.put(
                f"/api/cameras/{cam_a}/calibration",
                json=_line_body(A_WATCHED, A_BED, A_BAND, self.A_LINE),
            ).status_code
            == 200
        )
        # The other camera saves no line, so it must store an explicit null — not the
        # neighbour's line, the exact per-camera-isolation bug the bed test also guards.
        assert (
            client.put(
                f"/api/cameras/{cam_b}/calibration", json=_body(B_WATCHED, B_BED, B_BAND)
            ).status_code
            == 200
        )
        assert _stored(api_engine, cam_a)["current"]["counting_line"] == self.A_LINE
        assert _stored(api_engine, cam_b)["current"]["counting_line"] is None

    def test_a_degenerate_line_is_refused_before_it_can_silence_the_camera(
        self,
        client: TestClient,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        _, cam_a, _ = one_area_two_cameras
        both_ends_one_place = {"a": [0.5, 0.5], "b": [0.5, 0.5], "inside": [0.9, 0.5]}
        resp = client.put(
            f"/api/cameras/{cam_a}/calibration",
            json=_line_body(A_WATCHED, A_BED, A_BAND, both_ends_one_place),
        )
        assert resp.status_code == 422
        assert "counting line" in resp.json()["detail"].lower()


# ── 1. Storage: one write, one camera ─────────────────────────────────────


class TestTracingOneCameraLeavesTheOtherAlone:
    def test_each_camera_holds_the_bed_it_was_given(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        _, cam_a, cam_b = one_area_two_cameras

        assert (
            client.put(
                f"/api/cameras/{cam_a}/calibration", json=_body(A_WATCHED, A_BED, A_BAND)
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/cameras/{cam_b}/calibration", json=_body(B_WATCHED, B_BED, B_BAND)
            ).status_code
            == 200
        )

        # Read from the table rather than the response. A response echoing its own input
        # would pass this with one shared row underneath, which is the bug being excluded.
        assert _stored(api_engine, cam_a)["current"]["fixed_bed_zone"] == A_BED
        assert _stored(api_engine, cam_b)["current"]["fixed_bed_zone"] == B_BED
        assert _stored(api_engine, cam_a)["current"]["bed_band"]["y1"] == 0.30
        assert _stored(api_engine, cam_b)["current"]["bed_band"]["y1"] == 0.35

    def test_the_second_camera_s_history_does_not_pick_up_the_first_s_bed(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        """FS-103 keeps the previous version of a calibration. Per camera.

        A shared history would make the audit trail lie in the most confusing possible
        way: camera B would appear to have been traced twice, once with a bed it never
        held, and the "what changed" question would be unanswerable on either camera.
        """
        _, cam_a, cam_b = one_area_two_cameras
        client.put(f"/api/cameras/{cam_a}/calibration", json=_body(A_WATCHED, A_BED, A_BAND))
        client.put(f"/api/cameras/{cam_b}/calibration", json=_body(B_WATCHED, B_BED, B_BAND))
        # Retrace A only.
        client.put(
            f"/api/cameras/{cam_a}/calibration",
            json=_body(A_WATCHED, A_BED, {"y1": 0.32, "y2": 0.88}),
        )

        assert len(_stored(api_engine, cam_a)["history"]) == 1
        assert _stored(api_engine, cam_b)["history"] == []
        assert _stored(api_engine, cam_b)["current"]["bed_band"]["y1"] == 0.35

    def test_one_camera_traced_leaves_the_other_saying_it_has_no_bed(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        """The half-configured state, which is what an area looks like mid-install.

        It has to be *visible* rather than merely tolerated: the traced camera counts
        against a measured bed and the untraced one falls back to the provisional whole
        frame, so the two cameras are answering different questions about one truck while
        both report healthy. The camera page names the untraced sibling for this reason.
        """
        _, cam_a, cam_b = one_area_two_cameras
        client.put(f"/api/cameras/{cam_a}/calibration", json=_body(A_WATCHED, A_BED, A_BAND))

        assert _stored(api_engine, cam_a)["current"]["fixed_bed_zone"] == A_BED
        assert _stored(api_engine, cam_b) is None

    def test_the_bed_guard_measures_each_camera_against_its_own_watched_area(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        """SAC-80's ratio is per camera, and it has to be.

        `B_BED` is 0.148 of the frame. Against B's own watched area (0.336) that is 44% —
        accepted. Against A's wider watched area (0.81) it would be 18%, and against a bed
        traced to fill B's narrow watched area the ratio would be 100% — refused. A guard
        that reached for one shared watched area would give at least one of the two
        cameras the wrong answer, in whichever direction the shared value happened to lie.
        """
        _, cam_a, cam_b = one_area_two_cameras
        client.put(f"/api/cameras/{cam_a}/calibration", json=_body(A_WATCHED, A_BED, A_BAND))

        # B's own watched area, traced as B's bed: refused, even though the identical
        # polygon is a perfectly ordinary 41% bed inside A's wider watched area.
        refused = client.put(
            f"/api/cameras/{cam_b}/calibration", json=_body(B_WATCHED, B_WATCHED, B_BAND)
        )
        assert refused.status_code == 422
        assert "100% of the watched area" in json.dumps(refused.json())

        accepted = client.put(
            f"/api/cameras/{cam_a}/calibration", json=_body(A_WATCHED, B_WATCHED, A_BAND)
        )
        assert accepted.status_code == 200


class TestTheScreenAndTheServerAgreeOnTheThreshold:
    """SAC-80's ratio is written down twice, and until this class nothing held the two together.

    `BedTracer.tsx` carries `BED_COVERS_WATCHED_WARN` so the screen can disable **Save** before
    a request is made, and `calibration_store.py` carries `BED_COVERS_WATCHED_AREA_RATIO` so the
    server can refuse the write. Independent review mutated the TypeScript copy to 0.99 and to
    a strict `>` and **all 392 frontend tests still passed** — so a bed at exactly 0.95 would
    have got a green *bed traced* pill, an enabled Save, and a 422 from the server.

    Read out of the real file, in the manner of `test_unexplained_zero`'s `COUNT_NOTE_KINDS`
    parity test: it is the weaker claim that the two DECLARATIONS agree, and it catches the
    realistic mistake, which is editing one of them.
    """

    SOURCE = (
        Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "BedTracer.tsx"
    )

    def test_the_two_declarations_are_the_same_number(self) -> None:
        from app.vision.calibration_store import BED_COVERS_WATCHED_AREA_RATIO

        source = self.SOURCE.read_text(encoding="utf-8")
        match = re.search(r"BED_COVERS_WATCHED_WARN\s*=\s*([0-9.]+)", source)
        assert match is not None, "the screen's threshold constant has been renamed or removed"
        assert float(match.group(1)) == BED_COVERS_WATCHED_AREA_RATIO, (
            f"the screen warns at {match.group(1)} and the server refuses at "
            f"{BED_COVERS_WATCHED_AREA_RATIO}: a bed between the two gets a green pill, an "
            "enabled Save, and a 422"
        )

    def test_the_screen_compares_inclusively_like_the_server(self) -> None:
        """`>=`, not `>`. The server's boundary is inclusive — a bed at exactly 0.95 is refused
        — and the mutation to a strict `>` on the screen killed no test either."""
        source = self.SOURCE.read_text(encoding="utf-8")
        comparisons = re.findall(r"(covers|coverage)\s*(>=?|<=?)\s*BED_COVERS_WATCHED_WARN", source)
        assert comparisons, "nothing on the screen compares against the threshold any more"
        assert all(operator == ">=" for _, operator in comparisons), (
            f"the screen compares {comparisons!r}; the server refuses inclusively, so a strict "
            "'>' leaves a bed at exactly the threshold accepted by the screen and refused by "
            "the API"
        )

    def test_the_screens_starting_band_is_the_servers_own_default(self) -> None:
        """The screen draws the bed band and has no control for it, so whatever it holds is
        SAVED for a camera that had no band before.

        It held 0.40–0.90 while `calibration_store.DEFAULT_BED_BAND` — the documented band for
        an uncalibrated camera — is 0.35–0.95. So tracing a watched part on a fresh camera
        quietly narrowed that camera's counting strip, with nothing on any screen or in the
        runbook saying so. Found by independent review.
        """
        from app.vision.calibration_store import DEFAULT_BED_BAND

        source = self.SOURCE.read_text(encoding="utf-8")
        match = re.search(
            r"DEFAULT_BAND\s*=\s*\{\s*y1:\s*([0-9.]+),\s*y2:\s*([0-9.]+)\s*\}", source
        )
        assert match is not None, "the screen's starting band has been renamed or removed"
        assert (float(match.group(1)), float(match.group(2))) == DEFAULT_BED_BAND, (
            f"the screen starts at {match.groups()} and an uncalibrated camera counts against "
            f"{DEFAULT_BED_BAND} — so saving a watched part with no bed silently moves the "
            "strip this camera counts in"
        )

    def test_the_server_really_does_refuse_at_exactly_the_threshold(
        self,
        client: TestClient,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        """The fact the two tests above are parity WITH. A strip 95% of the watched area's
        width: the ratio is 0.95 exactly, and it is refused."""
        _, cam_a, _ = one_area_two_cameras
        unit = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
        at_threshold = [[0.0, 0.0], [0.95, 0.0], [0.95, 1.0], [0.0, 1.0]]
        refused = client.put(
            f"/api/cameras/{cam_a}/calibration", json=_body(unit, at_threshold, A_BAND)
        )
        assert refused.status_code == 422
        assert "95% of the watched area" in json.dumps(refused.json())

        # And a hair under is accepted, so the assertion above is about the boundary and not
        # about the guard firing on everything.
        under = [[0.0, 0.0], [0.94, 0.0], [0.94, 1.0], [0.0, 1.0]]
        assert (
            client.put(
                f"/api/cameras/{cam_a}/calibration", json=_body(unit, under, A_BAND)
            ).status_code
            == 200
        )


class TestAShapeThatCrossesItselfIsRefusedRatherThanMeasured:
    """SAC-80, round 3. **A share of an area cannot exceed 1 — and three versions of this
    measurement each said so and each was measured breaking it.**

    `polygon_area` is ``abs(shoelace) / 2``, and the shoelace sum lets the lobes of a crossed
    polygon cancel. So a crossed WATCHED part reports an area smaller than the region it
    covers, the clipped numerator does not shrink with it, and the ratio climbs: **112%**
    through the real endpoint on a five-cornered watched part with an ordinary rectangle bed,
    and 2.5e15 in the limit — which would have rendered as
    *"covers 246076683639523400% of the watched area"*.

    The fix is not a clamp. A clamp on its own would print 100% about a shape nothing had
    measured. The shape is refused, on the write path and on the screen, with a sentence about
    the crossing — and the clamp is kept underneath as the last line, because this file's
    history is three assertions of a bound that nothing enforced.
    """

    #: Five corners with two edges cutting through each other. The shoelace cancels to 0.194
    #: of the frame while the shape plainly covers more.
    CROSSED = [(0.27, 0.45), (0.84, 0.15), (0.52, 0.06), (0.86, 0.74), (0.34, 0.88)]
    RECTANGLE = [(0.25, 0.28), (0.88, 0.28), (0.88, 0.83), (0.25, 0.83)]
    BOWTIE = [(0.1, 0.1), (0.9, 0.9), (0.9, 0.1), (0.1, 0.9)]

    def test_the_endpoint_refuses_a_watched_part_that_meets_itself_and_says_why(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        _, cam_a, _ = one_area_two_cameras
        response = client.put(
            f"/api/cameras/{cam_a}/calibration",
            json=_body([list(p) for p in self.CROSSED], [list(p) for p in self.RECTANGLE], A_BAND),
        )
        assert response.status_code == 422
        detail = json.dumps(response.json())
        assert "watched area meets itself" in detail
        assert "without doubling back" in detail
        # And emphatically NOT a percentage, which is what it used to answer.
        assert "%" not in detail
        assert _stored(api_engine, cam_a) is None

    def test_the_endpoint_refuses_a_crossed_BED_too(
        self, client: TestClient, one_area_two_cameras: tuple[int, int, int]
    ) -> None:
        """On the WRITE path, and only there. Counting inside a box nobody drew is worth
        stopping before it is stored; refusing to EXPLAIN one already stored is not, which is
        what the test above is about."""
        _, cam_a, _ = one_area_two_cameras
        response = client.put(
            f"/api/cameras/{cam_a}/calibration",
            json=_body(A_WATCHED, [list(p) for p in self.BOWTIE], A_BAND),
        )
        assert response.status_code == 422
        assert "vehicle-bed area meets itself" in json.dumps(response.json())

    def test_an_ordinary_clumsy_outline_is_not_called_crossed(
        self, client: TestClient, one_area_two_cameras: tuple[int, int, int]
    ) -> None:
        """A repeated corner or three corners on one line is a shape somebody drew slightly
        clumsily, and its shoelace area IS its area. Refusing those would refuse ordinary
        tracings, so only a proper crossing counts."""
        from app.vision.geometry import polygon_meets_itself

        assert not polygon_meets_itself(
            [(0.1, 0.1), (0.9, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
        )
        assert not polygon_meets_itself([(0.1, 0.5), (0.5, 0.5), (0.9, 0.5)])
        assert not polygon_meets_itself(
            [
                (0.5, 0.0),
                (0.65, 0.4),
                (1.0, 0.4),
                (0.7, 0.6),
                (0.8, 1.0),
                (0.5, 0.75),
                (0.2, 1.0),
                (0.3, 0.6),
                (0.0, 0.4),
                (0.35, 0.4),
            ]
        )
        _, cam_a, _ = one_area_two_cameras
        wobbly = [[0.05, 0.05], [0.5, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]]
        assert (
            client.put(
                f"/api/cameras/{cam_a}/calibration", json=_body(wobbly, A_BED, A_BAND)
            ).status_code
            == 200
        )

    def test_the_ratio_underneath_the_clamp_stays_within_the_bound(self) -> None:
        """**The clamp is deliberately routed round here, because asserting past it proved
        nothing.**

        The version that shipped for one round asserted `0.0 <= covers <= 1.0` on what
        `bed_covers_the_watched_area` RETURNS — which is `min(1.0, ...)`. Deleting the clamp
        left it green. It could only ever have failed on a NaN or a negative, so it certified
        that a clamp existed, not that anything underneath it was right.

        So this recomputes the ratio the way the function does, WITHOUT the clamp, and asserts
        on that. Now a guard weakened later fails a test instead of being rounded off to 100%
        and printed to an operator as "your bed covers the whole watched area".

        The fuzz runs over GRID-ALIGNED coordinates, and that is the point rather than a
        detail: 30,000 pairs of independent `random()` floats produce no repeated corner, no
        collinear triple and no edge ending on another edge, so they exercise none of the three
        shapes that actually broke this. On a 1/6 grid the same fuzz produced ratios of 3.0 and
        6.5e14 against the guard as it stood one round ago.
        """
        import random
        import sys

        from app.vision.calibration_store import _clip_to_box, polygon_area
        from app.vision.geometry import (
            AREA_THAT_IS_NO_AREA,
            bounding_box,
            polygon_meets_itself,
        )

        #: Ten ulps. The bound is exact in exact arithmetic and NOT exact in floating point:
        #: a watched part lying wholly inside the bed's box divides one area by the same area
        #: computed along a different path, and 1.0000000000000004 comes out. Asserting a bare
        #: `<= 1.0` would fail on that, and rounding the assertion up to `<= 1.1` would stop
        #: distinguishing rounding from the 124.6% this test exists for. Ten ulps is far above
        #: the 2 observed and ~14 orders of magnitude below the smallest real defect.
        ROUNDING = 10 * sys.float_info.epsilon

        def raw_ratio(bed: list[tuple[float, float]], watched: list[tuple[float, float]]):
            """`bed_covers_the_watched_area` with the final `min(1.0, ...)` removed."""
            if len(bed) < 3 or len(watched) < 3:
                return None
            watched_area = polygon_area(watched)
            if watched_area <= AREA_THAT_IS_NO_AREA:
                return None
            if polygon_meets_itself(watched):
                return None
            return polygon_area(_clip_to_box(watched, bounding_box(bed))) / watched_area

        answered = 0
        worst = 0.0
        for grid in (3, 4, 5, 6, 8, 10, 16, 20, 50):
            for seed in (1, 20260827, 99991):
                rng = random.Random(seed)
                for _ in range(600):
                    watched, bed = (
                        [
                            (rng.randrange(grid + 1) / grid, rng.randrange(grid + 1) / grid)
                            for _ in range(rng.randint(3, 9))
                        ]
                        for _ in range(2)
                    )
                    ratio = raw_ratio(bed, watched)
                    if ratio is None:
                        continue
                    answered += 1
                    assert ratio == ratio, (watched, bed)  # noqa: PLR0124 - only NaN differs
                    assert 0.0 <= ratio <= 1.0 + ROUNDING, (grid, seed, watched, bed, ratio)
                    worst = max(worst, ratio)
        assert answered > 3000, f"only {answered} pairs were answerable — check the guards"
        assert worst == pytest.approx(1.0), f"nothing reached the bound; worst was {worst}"
        # And the slack is really only slack: one pair in 4,286 came out above 1, by 2 ulps —
        # a watched part lying wholly inside the bed's box, where numerator and denominator are
        # the same area reached by two different routes. That is what the clamp in
        # `bed_covers_the_watched_area` actually absorbs. The shapes that drove the figure to
        # 112%, 124.6% and 6.5e16% are absorbed by the two guards, not by the clamp, and
        # `test_the_three_shapes_that_each_broke_the_bound_are_each_refused` pins each one.
        assert worst - 1.0 <= ROUNDING, f"excess {worst - 1.0:.3e} is a shape, not rounding"

    #: The one pair in 4,286 whose raw ratio comes out above 1 — by two ulps. The watched part
    #: lies wholly inside the bed's box, so the numerator and the denominator are the same area
    #: reached along two different paths and the division does not land on exactly 1.0.
    TWO_ULPS_OVER = (
        [(0.9, 0.4), (0.1, 0.1), (0.7, 0.6), (0.4, 0.9)],
        [(1.0, 0.4), (0.1, 0.1), (0.5, 0.7), (0.8, 0.3)],
    )

    def test_the_clamp_is_what_absorbs_float_rounding_and_here_is_the_pair(self) -> None:
        """**The clamp, pinned to the one thing it really does.**

        It shipped for a round with no test at all: the fuzz asserted the bound on the value
        `bed_covers_the_watched_area` returns, which is `min(1.0, ...)`, so deleting the clamp
        left every test green. Then the fuzz was moved to the ratio underneath it, which is
        the right place — but that leaves the clamp itself unasserted again.

        This is what it is for, exactly: a raw ratio of 1.0000000000000004, turned into 1.0.
        Not a shape defect, not a percentage over 100 — two ulps of division. The shapes are
        held off by the guards, and `test_the_three_shapes...` pins those.
        """
        from app.vision.calibration_store import (
            _clip_to_box,
            bed_covers_the_watched_area,
            polygon_area,
        )
        from app.vision.geometry import bounding_box

        watched, bed = self.TWO_ULPS_OVER
        raw = polygon_area(_clip_to_box(list(watched), bounding_box(list(bed)))) / polygon_area(
            list(watched)
        )
        assert raw > 1.0, f"this pair no longer overshoots — raw was {raw!r}"
        assert raw == pytest.approx(1.0), f"{raw!r} is a shape defect, not rounding"
        # And what a caller sees is exactly 1.0 — not 1.0000000000000004.
        assert bed_covers_the_watched_area(bed, watched) == 1.0

    def test_the_three_shapes_that_each_broke_the_bound_are_each_refused(self) -> None:
        """The regression suite for the bound, as shapes rather than as a range check.

        Each of these was found in a different review round, each defeated the guard that the
        previous round had just added, and each printed a percentage over 100 to an operator.
        They are listed as literals so that a guard rewritten for one of them cannot quietly
        stop catching the other two.
        """
        from app.vision.calibration_store import bed_covers_the_watched_area, polygon_area
        from app.vision.geometry import polygon_meets_itself

        anywhere = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]

        #: Round 3 — a proper crossing. Printed 112%, and 2.5e15% at the limit.
        crossing = [(0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)]
        #: Round 4 — two lobes pinched at one shared corner, crossing nothing. Printed 124.6%.
        pinched = [
            (0.5, 0.5),
            (0.05, 0.05),
            (0.95, 0.05),
            (0.5, 0.5),
            (0.4, 0.9),
            (0.6, 0.9),
        ]
        #: Round 5 — an edge ending on the MIDDLE of another edge. Printed 6.5e16%.
        t_touch = [
            (0.0, 1.0),
            (0.6, 0.8),
            (0.9, 0.3),
            (0.4, 0.8),
            (0.8, 0.8),
            (0.3, 1.0),
            (0.2, 1.0),
        ]
        #: Round 5 — three corners on one line. Its shoelace area is 2.8e-17, not 0.0, so a
        #: `<= 0` floor let it be a denominator.
        flat = [(0.0, 0.2), (0.5, 0.7), (0.7, 0.9)]

        for name, shape in (("crossing", crossing), ("pinched", pinched), ("t_touch", t_touch)):
            assert polygon_meets_itself(shape), name
            assert bed_covers_the_watched_area(anywhere, shape) is None, name

        # The flat one meets itself nowhere — a triangle cannot. It is refused by area.
        #
        # The figure is pinned, not bounded, because five places in prose quote it as the reason
        # `AREA_THAT_IS_NO_AREA` is not `<= 0` — and four of them quoted a figure exactly
        # TWICE this size for a while, which is not what this shape measures. (The wrong
        # figure is described rather than written, because the loop below now includes this
        # file and would otherwise fail on its own history.) A number in a comment that does
        # not reproduce from the shape beside it is the defect this file is about, in its
        # documentation form; the loose `< 1e-12` bound that was here could not have caught it.
        #
        # **This file is in the loop below, and leaving it out was its own instance of the
        # same defect.** The first version checked geometry.py, calibration_store.py and
        # BedTracer.tsx — every file except the one the check lives in, which was still
        # carrying the doubled figure twice while asserting nobody else did.
        assert not polygon_meets_itself(flat)
        assert polygon_area(flat) == pytest.approx(2.8e-17, rel=0.02), polygon_area(flat)
        assert bed_covers_the_watched_area(anywhere, flat) is None
        # The wrong figure is COMPUTED, never written. It is exactly twice the right one — the
        # shoelace of a degenerate triangle, doubled by leaving out the `/ 2` — and writing it
        # as a literal would make this check fail on its own source the moment this file was
        # added to the loop below, which is what happened on the first attempt.
        measured = f"{polygon_area(flat):.1e}"
        doubled = f"{2 * polygon_area(flat):.1e}"
        assert (measured, doubled) == ("2.8e-17", "5.6e-1" + "7"), (measured, doubled)
        for quoted in (
            Path(__file__),
            Path(__file__).resolve().parents[1] / "app" / "vision" / "geometry.py",
            Path(__file__).resolve().parents[1] / "app" / "vision" / "calibration_store.py",
            Path(__file__).resolve().parents[2]
            / "frontend"
            / "src"
            / "components"
            / "BedTracer.tsx",
            # The frontend TEST file too. It quotes the figure and sat outside this loop —
            # the same "scoped around itself" shape this loop was widened to close, one file
            # over, found by review rather than by the check.
            Path(__file__).resolve().parents[2]
            / "frontend"
            / "src"
            / "__tests__"
            / "bed-tracer.test.tsx",
        ):
            text = quoted.read_text()
            assert doubled not in text, f"{quoted.name} quotes a figure this shape does not give"
            assert measured in text, f"{quoted.name} no longer quotes the measured figure"

    def test_the_clumsy_tracings_an_operator_really_produces_are_still_accepted(self) -> None:
        """The other side of the broadened rule, and the reason it is worth stating.

        Widening "crosses itself" to "meets itself anywhere" risks refusing ordinary work. Two
        things a shaky hand genuinely produces must still pass, and both do because ADJACENT
        edges are exempt: a corner clicked twice in a row, and three corners in a row on one
        line. Both leave the shoelace area correct, which is the only thing the guard protects.
        """
        from app.vision.geometry import polygon_area, polygon_meets_itself

        square = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
        double_clicked = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
        collinear_middle = [(0.1, 0.1), (0.5, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
        closed_by_hand = [*square, (0.1, 0.1)]

        for name, shape in (
            ("double-clicked corner", double_clicked),
            ("three corners on one line", collinear_middle),
            ("first point repeated at the end", closed_by_hand),
        ):
            assert not polygon_meets_itself(shape), name
            assert polygon_area(shape) == pytest.approx(polygon_area(square)), name


class TestWhatTheCoverageFigureActuallyMeasures:
    """`area(watched ∩ box(bed)) / area(watched)` — SAC-80, and arrived at by getting it wrong
    twice. Both wrong versions produced a false SENTENCE, which is why this has its own class.

    **First version: a plain ratio of two areas.** It says nothing about where the shapes are.
    A bed on the left of the picture and a watched part on the right — equal areas, no shared
    pixels — measured 1.0, so the endpoint refused the write claiming the bed *"covers 100% of
    the watched area"* about a bed that is entirely elsewhere.

    **Second version: a bounding-box containment precondition** (answer only when one box
    contains the other). It leaked both ways. It started ACCEPTING a trapezoid watched part
    with a rectangle bed over 98% of it — the placeholder, wearing a shape the precondition did
    not recognise — and it still answered **122%** for an L-shaped watched part with the bed in
    the notch and no shared pixels, a figure a share of an area cannot take.

    **Third version, this one: clip the watched polygon to the bed's box and compare areas.**
    It needs no precondition, and it measures the region the product actually counts in:
    `CameraPipeline._derive_zones` uses `bounding_box(fixed_bed_zone)`, so the BOX is the bed as
    far as counting goes.

    **What it does NOT do is guarantee the bound on its own,** and saying it did was the fourth
    version of a claim this file has never been able to keep. Clipping is correct only if the
    denominator is really the watched part's area, and `polygon_area` is `abs(shoelace) / 2`,
    which it is not for an outline that meets itself. Three separate shapes each got past the
    guard of the day and printed over 100% to an operator — a crossing (112%), two lobes
    pinched at a corner (124.6%), an edge ending on the middle of another (6.5e16%) — and a
    fourth, three corners on one line, got past the `<= 0` area floor with a denominator of
    2.8e-17. The bound is held by `polygon_meets_itself` and `AREA_THAT_IS_NO_AREA` above the
    division, tested by `test_the_three_shapes_that_each_broke_the_bound_are_each_refused`; and
    even then it holds only to within float rounding, which is what the `min` is for.
    """

    LEFT = [(0.0, 0.0), (0.5, 0.0), (0.5, 1.0), (0.0, 1.0)]
    RIGHT = [(0.5, 0.0), (1.0, 0.0), (1.0, 1.0), (0.5, 1.0)]
    WHOLE = [(0.02, 0.02), (0.98, 0.02), (0.98, 0.98), (0.02, 0.98)]
    FRAME = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    #: An L: the bottom strip plus the left column. Its box is the whole unit square.
    L_SHAPE = [(0.0, 0.0), (0.4, 0.0), (0.4, 0.6), (1.0, 0.6), (1.0, 1.0), (0.0, 1.0)]
    #: In the L's notch — inside its BOX, and sharing not one pixel with the L itself.
    NOTCH = [(0.5, 0.05), (0.95, 0.05), (0.95, 0.5), (0.5, 0.5)]
    TRAPEZOID = [(0.2, 0.1), (0.8, 0.1), (0.95, 0.9), (0.05, 0.9)]
    TRAPEZOID_BED = [(0.05, 0.1), (0.95, 0.1), (0.95, 0.9), (0.05, 0.9)]

    def test_two_shapes_that_share_no_pixels_measure_zero(self) -> None:
        from app.vision.calibration_store import bed_covers_the_watched_area, polygon_area

        # Equal areas, so a plain ratio answers 1.0 — which is what the first version did.
        assert polygon_area(self.LEFT) == pytest.approx(polygon_area(self.RIGHT))
        assert bed_covers_the_watched_area(self.RIGHT, self.LEFT) == 0.0

    def test_the_l_shaped_watched_part_measures_zero_and_never_over_one(self) -> None:
        """The case the containment precondition answered **122%** for.

        Clipping answers it for the right reason — the L and the notch share no pixels, so the
        clipped part is empty. It does NOT make the bound structural on its own, which is what
        this docstring used to claim: clipping is only as sound as its denominator, and three
        later rounds each found a shape whose `polygon_area` was not its area. Those are held
        off above the division, not here.
        """
        from app.vision.calibration_store import bed_covers_the_watched_area

        assert bed_covers_the_watched_area(self.NOTCH, self.L_SHAPE) == 0.0

    def test_the_trapezoid_placeholder_is_refused_again(self) -> None:
        """The escape the containment precondition opened: a rectangle bed over a trapezoid
        watched part, covering all of it, with neither box nested in the other."""
        from app.vision.calibration_store import (
            BED_COVERS_WATCHED_AREA_RATIO,
            bed_covers_the_watched_area,
        )

        covers = bed_covers_the_watched_area(self.TRAPEZOID_BED, self.TRAPEZOID)
        assert covers is not None and covers >= BED_COVERS_WATCHED_AREA_RATIO

    def test_the_shape_the_guard_exists_for_is_untouched(self) -> None:
        from app.vision.calibration_store import bed_covers_the_watched_area

        assert bed_covers_the_watched_area(self.WHOLE, self.WHOLE) == pytest.approx(1.0)
        # A bed drawn LARGER than the watched area covers all of it: detections outside the
        # watched part are discarded before the bed is tested, so its effective extent is the
        # whole watched area. 1.0, structurally, not the 104% a raw ratio printed.
        assert bed_covers_the_watched_area(self.FRAME, self.WHOLE) == pytest.approx(1.0)

    def test_the_runbook_example_measures_what_the_constant_says_it_does(self) -> None:
        """§5's own polygons. **0.876, not the 0.856 an earlier version of this suite pinned**
        — because the figure is now the bed's BOX against the watched part rather than the
        bed's outline, and §5's bed is not quite a rectangle. Still comfortably accepted, and
        the constant's docstring carries the re-measured table."""
        from app.vision.calibration_store import bed_covers_the_watched_area

        covers = bed_covers_the_watched_area(
            [(0.08, 0.35), (0.92, 0.35), (0.94, 0.95), (0.06, 0.95)],
            [(0.05, 0.3), (0.95, 0.3), (0.95, 0.97), (0.05, 0.97)],
        )
        assert covers == pytest.approx(0.876, abs=0.001)

    def test_a_self_crossing_bed_is_measured_by_its_box(self) -> None:
        """Four rounds, four answers, and this is the one that holds. Round 2: "covers
        nothing" — false, its box counts. Round 3: 69% and a green "traced" pill — false, the
        server refuses that bed. Round 4 (first attempt): no figure at all — which left the
        camera unexplained, the silent count this ticket is about. What is true: the box is
        the region, so the box is what is measured; and the bed is refused on write."""
        from app.vision.calibration_store import bed_covers_the_watched_area, polygon_area

        bowtie = [(0.1, 0.1), (0.9, 0.9), (0.9, 0.1), (0.1, 0.9)]
        assert polygon_area(bowtie) == pytest.approx(0.0, abs=1e-12)
        covers = bed_covers_the_watched_area(bowtie, self.WHOLE)
        assert covers is not None and 0.6 < covers < 0.75

    def test_a_flat_bed_measures_zero_because_its_box_is_flat(self) -> None:
        from app.vision.calibration_store import bed_covers_the_watched_area

        assert bed_covers_the_watched_area([(0.1, 0.5), (0.5, 0.5), (0.9, 0.5)], self.WHOLE) == 0.0

    def test_a_bed_somewhere_else_entirely_is_no_longer_refused_with_a_false_reason(
        self,
        client: TestClient,
        one_area_two_cameras: tuple[int, int, int],
    ) -> None:
        """Through the endpoint, because the false sentence was the operator-facing harm."""
        _, cam_a, _ = one_area_two_cameras
        response = client.put(
            f"/api/cameras/{cam_a}/calibration",
            json=_body(
                [list(point) for point in self.LEFT],
                [list(point) for point in self.RIGHT],
                A_BAND,
            ),
        )
        body = json.dumps(response.json())
        assert "of the watched area" not in body
        assert "barely narrows anything down" not in body

    def test_the_python_and_the_typescript_agree_on_every_shape_here(self) -> None:
        """One rule, two renderings — the screen prints this figure and the server refuses on
        it, so a disagreement is a screen promising what the API declines. Checked by running
        the TypeScript, not by reading it."""
        import json as _json
        import subprocess

        shapes = [
            ("placeholder", self.WHOLE, self.WHOLE),
            ("engulfing", self.FRAME, self.WHOLE),
            ("disjoint", self.RIGHT, self.LEFT),
            ("l-notch", self.NOTCH, self.L_SHAPE),
            ("trapezoid", self.TRAPEZOID_BED, self.TRAPEZOID),
            ("bowtie", [(0.1, 0.1), (0.9, 0.9), (0.9, 0.1), (0.1, 0.9)], self.WHOLE),
            ("flat", [(0.1, 0.5), (0.5, 0.5), (0.9, 0.5)], self.WHOLE),
            ("tight", [(0.3, 0.4), (0.6, 0.4), (0.6, 0.7), (0.3, 0.7)], self.WHOLE),
            # The four shapes that each defeated a previous version of the guard, as WATCHED
            # parts — where they do damage. Each must come back `null` on both sides. Without
            # these the parity check compares two implementations of the easy cases only, and
            # the screen and the server could disagree on exactly the shapes that broke them.
            ("watched crosses", self.WHOLE, [(0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)]),
            (
                "watched pinched",
                self.WHOLE,
                [(0.5, 0.5), (0.05, 0.05), (0.95, 0.05), (0.5, 0.5), (0.4, 0.9), (0.6, 0.9)],
            ),
            (
                "watched t-touch",
                self.WHOLE,
                [
                    (0.0, 1.0),
                    (0.6, 0.8),
                    (0.9, 0.3),
                    (0.4, 0.8),
                    (0.8, 0.8),
                    (0.3, 1.0),
                    (0.2, 1.0),
                ],
            ),
            ("watched collinear", self.WHOLE, [(0.0, 0.2), (0.5, 0.7), (0.7, 0.9)]),
            # And the two clumsy tracings that must NOT be refused, for the same reason: a
            # screen that refuses what the server accepts is the same defect facing the other
            # way, and it stops an operator saving a bed that is perfectly good.
            (
                "double-clicked corner",
                [(0.3, 0.4), (0.6, 0.4), (0.6, 0.4), (0.6, 0.7), (0.3, 0.7)],
                self.WHOLE,
            ),
            (
                "three corners on one line",
                [(0.3, 0.4), (0.45, 0.4), (0.6, 0.4), (0.6, 0.7), (0.3, 0.7)],
                self.WHOLE,
            ),
        ]
        frontend = Path(__file__).resolve().parents[2] / "frontend"
        script = (
            "import { bedCoverage } from './src/components/BedTracer.tsx';"
            f"const cases = {_json.dumps([[b, w] for _, b, w in shapes])};"
            "console.log(JSON.stringify(cases.map(([bed, watched]) =>"
            "  bedCoverage({ watched, bed, band: { y1: 0.35, y2: 0.95 } }))));"
        )
        run = subprocess.run(  # noqa: S603
            ["npx", "tsx", "-e", script],  # noqa: S607
            cwd=frontend,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert run.returncode == 0, run.stderr[-2000:]
        from app.vision.calibration_store import bed_covers_the_watched_area

        typescript = _json.loads(run.stdout.strip().splitlines()[-1])
        refused = 0
        for (name, bed, watched), theirs in zip(shapes, typescript, strict=True):
            ours = bed_covers_the_watched_area(bed, watched)
            if ours is None or theirs is None:
                assert ours is None and theirs is None, f"{name}: python {ours}, ts {theirs}"
                refused += 1
                continue
            assert theirs == pytest.approx(ours, abs=1e-9), f"{name}: python {ours}, ts {theirs}"
        assert refused == 4, f"{refused} shapes were refused — the four bound-breakers, no more"
        assert bed_covers_the_watched_area(*shapes[-1][1:]) is not None, "clumsy tracing refused"


# ── 2. The pixel region each camera ends up with ──────────────────────────


def _pixels(stored: dict | None, width: int, height: int):  # noqa: ANN202
    from app.vision.calibration_store import calibration_from_stored

    return calibration_from_stored(stored, width, height)


class TestTwoBedsBecomeTwoRegions:
    def test_the_same_fractions_scale_to_each_camera_s_own_frame(self) -> None:
        """A and B run at 1920x1080 and 1280x720. The normalised store is resolution-free
        precisely so that one camera's bed cannot be measured with the other's ruler."""
        stored = {
            "current": {"loading_zone": A_WATCHED, "bed_band": A_BAND, "fixed_bed_zone": A_BED}
        }

        big = _pixels(stored, 1920, 1080)
        small = _pixels(stored, 1280, 720)

        assert big.fixed_bed_zone[0] == pytest.approx((192.0, 324.0))
        assert small.fixed_bed_zone[0] == pytest.approx((128.0, 216.0))
        # Same shape, different rulers — so the fraction of the frame is identical.
        assert big.bed_band == pytest.approx((324.0, 972.0))
        assert small.bed_band == pytest.approx((216.0, 648.0))

    def test_a_sack_in_one_camera_s_bed_is_outside_the_other_s(self) -> None:
        """The consequence of a shared bed, stated as a coordinate.

        These two beds share no pixels. If the pipeline read one calibration for the area,
        one of the two cameras would test every sack against a region the sack is never
        in, and count zero for ever while its detector saw everything.
        """
        from app.vision.geometry import bounding_box

        a_bed = bounding_box(
            _pixels(
                {
                    "current": {
                        "loading_zone": A_WATCHED,
                        "bed_band": A_BAND,
                        "fixed_bed_zone": A_BED,
                    }
                },
                1920,
                1080,
            ).fixed_bed_zone
        )
        b_bed = bounding_box(
            _pixels(
                {
                    "current": {
                        "loading_zone": B_WATCHED,
                        "bed_band": B_BAND,
                        "fixed_bed_zone": B_BED,
                    }
                },
                1920,
                1080,
            ).fixed_bed_zone
        )

        in_a = (IN_A_ONLY[0] * 1920, IN_A_ONLY[1] * 1080)
        in_b = (IN_B_ONLY[0] * 1920, IN_B_ONLY[1] * 1080)
        assert a_bed.contains(in_a) and not b_bed.contains(in_a)
        assert b_bed.contains(in_b) and not a_bed.contains(in_b)

    def test_an_untraced_camera_falls_back_rather_than_borrowing(self) -> None:
        """The untraced sibling gets the documented no-zone fallback, not the other
        camera's bed. `uses_fixed_bed` False is what routes it to the provisional region,
        which still counts (`DEFAULT_BED_BAND`) — the point is that it counts against the
        whole frame it can actually see, not against a shape drawn on another picture."""
        assert _pixels(None, 1280, 720).uses_fixed_bed is False
        assert (
            _pixels(
                {
                    "current": {
                        "loading_zone": A_WATCHED,
                        "bed_band": A_BAND,
                        "fixed_bed_zone": A_BED,
                    }
                },
                1920,
                1080,
            ).uses_fixed_bed
            is True
        )


# ── 3. The zone each camera's own pipeline counts against ─────────────────


class TestEachPipelineCountsAgainstItsOwnBed:
    """Asserted on the pipeline `camera_worker.build_pipeline` actually assembles, for the
    same reason `test_worker_counting_gate.py` is: a test that reads the source text of
    `_calibration(camera, ...)` passes the moment somebody writes that call and keeps
    passing if the value is later dropped on the floor."""

    @staticmethod
    def _vehicle_zone(name: str, calibration: dict | None, width: int, height: int):  # noqa: ANN205
        from app.core.settings import load_settings
        from app.vision.camera_worker import build_pipeline
        from app.vision.pipeline import FIXED_BED_KEY

        camera = Camera(
            id=abs(hash(name)) % 1000 + 1,
            name=name,
            area_id=1,
            stream_url=f"rtsp://cam/{name}",
            is_primary=True,
            counts_sacks=True,
            status="OK",
            probe={"width": width, "height": height},
            calibration=calibration,
        )
        pipeline = build_pipeline(load_settings(), lambda: None, camera, session_id=1)
        zones = pipeline._derive_zones([], frame_size=(width, height))  # noqa: SLF001
        return zones[FIXED_BED_KEY]

    @classmethod
    def _zone(cls, name: str, calibration: dict | None, width: int, height: int):  # noqa: ANN206
        return cls._vehicle_zone(name, calibration, width, height).zone

    def test_two_cameras_in_one_area_count_against_two_different_regions(self) -> None:
        a = self._zone(
            "down-the-trailer",
            {"current": {"loading_zone": A_WATCHED, "bed_band": A_BAND, "fixed_bed_zone": A_BED}},
            1920,
            1080,
        )
        b = self._zone(
            "across-the-trailer",
            {"current": {"loading_zone": B_WATCHED, "bed_band": B_BAND, "fixed_bed_zone": B_BED}},
            1280,
            720,
        )

        assert (a.x1, a.y1, a.x2, a.y2) == pytest.approx((192.0, 324.0, 864.0, 972.0))
        assert (b.x1, b.y1, b.x2, b.y2) == pytest.approx((704.0, 252.0, 1177.6, 540.0))
        assert not a.is_degenerate() and not b.is_degenerate()

    def test_each_region_still_holds_the_sack_meant_for_it(self) -> None:
        """The two assertions above are about numbers; these two are about counting. A
        sack put on the trailer is inside the bed of the camera watching it and outside
        the other's — which is exactly the disagreement SAC-117's reconciliation resolves,
        and it can only resolve a disagreement that each camera is entitled to have."""
        a = self._zone(
            "down-the-trailer",
            {"current": {"loading_zone": A_WATCHED, "bed_band": A_BAND, "fixed_bed_zone": A_BED}},
            1920,
            1080,
        )
        b = self._zone(
            "across-the-trailer",
            {"current": {"loading_zone": B_WATCHED, "bed_band": B_BAND, "fixed_bed_zone": B_BED}},
            1920,
            1080,
        )
        assert a.contains((IN_A_ONLY[0] * 1920, IN_A_ONLY[1] * 1080))
        assert not b.contains((IN_A_ONLY[0] * 1920, IN_A_ONLY[1] * 1080))
        assert b.contains((IN_B_ONLY[0] * 1920, IN_B_ONLY[1] * 1080))
        assert not a.contains((IN_B_ONLY[0] * 1920, IN_B_ONLY[1] * 1080))

    def test_a_traced_bed_carries_bed_traced_and_an_untraced_one_does_not(self) -> None:
        """`bed_traced` gates `FsmParams.max_sack_bed_width_frac`, the one rule that takes
        a sack OFF a count, and it may only apply against a bed somebody measured. Two
        cameras in one area can be on either side of that line at the same time."""
        from app.core.settings import load_settings
        from app.vision.camera_worker import build_pipeline
        from app.vision.pipeline import FIXED_BED_KEY, PROVISIONAL_BED_KEY

        untraced = Camera(
            id=901,
            name="untraced",
            area_id=1,
            stream_url="rtsp://cam/u",
            is_primary=True,
            counts_sacks=True,
            status="OK",
            probe={"width": 1280, "height": 720},
            calibration=None,
        )
        zones = build_pipeline(load_settings(), lambda: None, untraced, session_id=1)._derive_zones(
            [], frame_size=(1280, 720)
        )
        assert FIXED_BED_KEY not in zones
        assert zones[PROVISIONAL_BED_KEY].bed_traced is False

        traced = self._vehicle_zone(
            "traced",
            {"current": {"loading_zone": A_WATCHED, "bed_band": A_BAND, "fixed_bed_zone": A_BED}},
            1920,
            1080,
        )
        assert traced.bed_traced is True
        assert not traced.zone.is_degenerate()


class TestTheSameShapeGetsTheSameAnswerAtEveryResolution:
    """One camera, one stored shape, one answer — whatever size its frames are.

    **"A ratio of two areas is scale-free" is true, and it was not enough.** That sentence sat
    above `bed_covers_the_watched_area` for several rounds as the reason the screen and the
    server could not disagree. The ratio is scale-free; the two GUARDS above the division are
    not. `AREA_THAT_IS_NO_AREA` compares an absolute area against a constant, and
    `polygon_meets_itself` is float arithmetic on the coordinates it is handed. So the write
    path (normalised) and the pipeline path (pixels) were running the same rule on different
    numbers, and a fuzz over eight shape generators found them disagreeing both ways.

    The fix is that `Calibration` carries the shapes as drawn and the share is measured on
    those. This pins it at four real frame sizes including the owner's own 352x288 camera.
    """

    #: The shape the round-7 fuzz found. Normalised it does not meet itself; multiplied up to
    #: 1920x1080 it does, so the same stored calibration answered 0.230 / None / 0.230 at
    #: three resolutions — and the screen, which is always normalised, showed a green pill.
    UNSTABLE = [(2 / 3, 2 / 3), (0.5, 0.0), (1.0, 0.5), (0.0, 1.0)]
    ORDINARY_BED = [(0.3, 0.3), (0.7, 0.3), (0.7, 0.7), (0.3, 0.7)]

    #: 1920x1080 and 1280x720 are the two the branch's own fixtures use; 352x288 and 478x268
    #: are the owner's two real cameras, whose frames are that small.
    SIZES = ((1920, 1080), (1280, 720), (1600, 900), (352, 288), (478, 268))

    def _shares(self, watched: list, bed: list) -> list[float | None]:
        from app.vision.calibration_store import calibration_from_stored

        stored = {
            "current": {
                "loading_zone": [list(point) for point in watched],
                "fixed_bed_zone": [list(point) for point in bed],
                "bed_band": {"y1": 0.3, "y2": 0.9},
            }
        }
        return [
            calibration_from_stored(stored, width, height).bed_covers_watched_share
            for width, height in self.SIZES
        ]

    def test_the_shape_that_answered_three_different_ways_now_answers_once(self) -> None:
        from app.vision.calibration_store import bed_covers_the_watched_area

        shares = self._shares(self.UNSTABLE, self.ORDINARY_BED)
        assert len(set(shares)) == 1, dict(zip(self.SIZES, shares, strict=True))
        # And the one answer is the one the SCREEN gets, bit for bit — not merely a consistent
        # answer of its own. The screen only ever sees normalised numbers, so if the server
        # settled on a different constant value the two would still be describing one camera
        # differently; they would just be doing it at every resolution equally.
        assert shares[0] == bed_covers_the_watched_area(self.ORDINARY_BED, self.UNSTABLE)

    def test_an_ordinary_calibration_is_unchanged_by_all_of_this(self) -> None:
        """The other half: measuring the drawn shapes must not move a normal camera's figure."""
        shares = self._shares(A_WATCHED, A_BED)
        assert len(set(shares)) == 1, dict(zip(self.SIZES, shares, strict=True))
        assert shares[0] is not None and 0.0 < shares[0] < 1.0

    def test_a_calibration_built_by_hand_still_answers_off_its_pixels(self) -> None:
        """The fallback, stated so it is a decision rather than an accident.

        A `Calibration` that never went through `from_normalised` has no drawn shapes to
        measure — test doubles, and nothing the product builds. Those callers keep exactly the
        behaviour they had, which is the only change-free option available.
        """
        from app.vision.pipeline import Calibration

        # In PIXELS — `Calibration.validate()` refuses 0-1 values in a pixel field, which is
        # its own guard against exactly the units confusion this class is about.
        by_hand = Calibration(
            loading_zone=[(0.0, 0.0), (1920.0, 0.0), (1920.0, 1080.0), (0.0, 1080.0)],
            bed_band=(324.0, 972.0),
            fixed_bed_zone=[(384.0, 216.0), (1536.0, 216.0), (1536.0, 864.0), (384.0, 864.0)],
        )
        assert by_hand.drawn_loading_zone is None
        assert by_hand.bed_covers_watched_share == pytest.approx(0.36)


class TestWhatTheTwoBuildersReadOffTheCalibration:
    """`watched_traced` at both ends, because being REQUIRED is not the same as being right.

    `RegionReport.watched_traced`'s own docstring argues it must be required rather than
    defaulted, and gives the reason: defaulted True, every camera with no watched part drawn
    would be handed a note about a shape they never drew, and **no test would notice**. Being
    required forces each caller to pass something; it does not test WHAT. Hardcoding
    `watched_traced=True` at either builder left 476 tests across eight files green.

    So this reads the field off a real `Calibration` the way each builder does, for the two
    calibrations whose answers differ — and it is the wiring, not the predicate, under test.
    """

    #: A watched part that was DRAWN and cannot be measured (it crosses itself), and one that
    #: was never drawn at all. Same bed, same counters — `watched_traced` is the only
    #: difference between them, which is what makes the two outcomes a measurement of it.
    CROSSED = [[0.1, 0.1], [0.9, 0.1], [0.1, 0.9], [0.9, 0.9]]
    DRAWN = {"loading_zone": CROSSED, "bed_band": A_BAND, "fixed_bed_zone": A_BED}
    NONE_DRAWN = {"bed_band": A_BAND, "fixed_bed_zone": A_BED}

    @staticmethod
    def _uploads_answer(stored: dict) -> bool:
        """What the REAL `uploads._region_note` reads, not a copy of its expression.

        The first version of this helper reimplemented the expression, and hardcoding
        `watched_traced=True` in `uploads.py` then left it green — a test asserting a property
        it did not exercise, which is this project's own defect wearing test clothes. It now
        runs the actual builder against a stub pipeline and reads the answer back out of the
        note the builder produces: with no watched part drawn the note is silence, and with one
        drawn that cannot be measured it is `WATCHED_PART_UNUSABLE`. Those two outcomes differ
        ONLY by this field.
        """
        from types import SimpleNamespace

        from app.services.counting_region import NOTE_WATCHED_UNUSABLE
        from app.services.uploads import UploadRunner
        from app.vision.calibration_store import calibration_from_stored

        calibration = calibration_from_stored({"current": stored}, 1920, 1080)
        note = UploadRunner._region_note(
            SimpleNamespace(calibration=calibration, uses_provisional_region=False),
            SimpleNamespace(
                frames_processed=48,
                frames_with_region=48,
                frames_with_sacks=48,
                frames_with_sacks_outside_zone=0,
                frames_with_vehicle_outside_zone=0,
            ),
            1,
        )
        return (note or {}).get("kind") == NOTE_WATCHED_UNUSABLE

    def test_a_drawn_watched_part_reads_true_and_an_absent_one_reads_false(self) -> None:
        # `DRAWN` here is a watched part that MEETS ITSELF, so the builder's answer to
        # "was one drawn" is the only thing separating the two outcomes.
        assert self._uploads_answer(self.DRAWN) is True
        assert self._uploads_answer(self.NONE_DRAWN) is False

    def test_the_live_worker_reads_the_same_answer_off_the_same_calibration(self) -> None:
        """Not a copy of the expression — the real `LoadCoverage` constructor.

        The two builders are separate code and have drifted before; a camera whose upload says
        one thing and whose live load says another is the disagreement `test_live_zero_note.py`
        exists for, arriving by a new route.
        """
        from app.vision.calibration_store import calibration_from_stored
        from app.vision.camera_worker import LoadCoverage

        for name, stored, expected in (
            ("drawn", self.DRAWN, True),
            ("none drawn", self.NONE_DRAWN, False),
        ):
            calibration = calibration_from_stored({"current": stored}, 1920, 1080)
            worker = LoadCoverage(None, camera_id=1, calibration=calibration)
            assert worker._watched_traced is expected, name
            assert self._uploads_answer(stored) is worker._watched_traced, name

    def test_a_caller_with_no_calibration_at_all_reads_false(self) -> None:
        """The defensive path both builders share. False is the honest answer — nothing drawn
        — and it leaves such a run's note exactly where it was before this field existed."""
        from app.vision.camera_worker import LoadCoverage

        assert LoadCoverage(None, camera_id=1, calibration=None)._watched_traced is False


class TestTheCardAndTheTracerDoNotSayTheSameWords:
    """**A stutter that has now been introduced three times, made into a gate.**

    The camera page shows two things about one shape an inch apart: a card note, which says
    what a bad bed means for the COUNT, and the tracer's own sentence under the picture, which
    says what is wrong with the shape and what to redraw. They are deliberately different
    messages, and three review rounds running found them drifting into the same words:

        round 1   both said "100% of the watched part"
        round 2   both said "barely narrows anything down"
        round 4   both said "the box counting happens inside covers",
                  and both said "truck bed crosses itself"

    Each time it was found by reading, fixed by rewording, and reintroduced by the next edit —
    which is what a test is for. Four words is the bar because it is the shortest of the four
    phrases above; at the time of writing the two surfaces share no four-word run at all, so
    the bar costs nothing to hold.
    """

    #: Short domain phrases that are the only natural way to say a thing, and whose repetition
    #: is not a stutter. Empty today, and here so that the fix for a future collision is to
    #: name it deliberately rather than to raise the bar and lose the other three.
    ALLOWED: tuple[str, ...] = ()

    GRAM = 4

    @staticmethod
    def _grams(text: str, size: int) -> set[str]:
        words = re.findall(r"[a-z]+", text.lower())
        return {" ".join(words[i : i + size]) for i in range(len(words) - size + 1)}

    #: The camera page's root component. Everything it transitively renders is in scope; the
    #: set is COMPUTED, not listed — see `_page_sources`.
    #:
    #: A hand-written list was the whole approach for three rounds and was an outside every
    #: time: round 1 of the SAC-122 review found `CameraBanners` missing, and round 2 found
    #: `LoadDialogs` missing from the list that round 1 produced. A list a reviewer can find a
    #: hole in is the same defect as the `<Note>`-only extraction it replaced. So the scope is
    #: now the import closure of this file, which has no outside a React page can reach: a
    #: component renders only if it is imported, so following the imports reaches every
    #: component the operator sees. `BedTracer.tsx` is excluded — it is the OTHER side of the
    #: comparison, and reading it here would make the two sides collide trivially.
    PAGE_ROOT = ("pages", "CameraDetail.tsx")
    EXCLUDE_FROM_PAGE = frozenset({"BedTracer.tsx"})

    #: Inline formatting tags, removed so that emphasis inside a sentence does not split it.
    #:
    #: This closed the escape round 1 of the SAC-122 review found, and that escape was already
    #: LIVE rather than hypothetical: `CameraDetail.tsx` ships
    #: `A green <b>+1</b> marks each sack as it is counted.`, and with the tags left in, the
    #: sentence arrives as three JSX text runs of 8, 2 and 31 characters — none of them a
    #: sentence, all of them under the floor, the whole sentence invisible. Bolding the middle
    #: of any sentence was therefore a way to hide it.
    INLINE_TAG = re.compile(r"</?(?:b|i|em|strong|code|small|u|sub|sup)\s*>", re.I)

    #: Ordinary English function words — the thing that actually separates a sentence from a
    #: list of utility classes.
    #:
    #: **This replaced a rule that was a REGRESSION, caught by review before it merged.** The
    #: rule before it required eight "plain" words matching `[A-Za-z][a-z']*[punct]*`, on the
    #: reasoning that a Tailwind class string is hyphenated and numbered while a sentence is
    #: not. Two things were wrong with that. Prose is hyphenated too —
    #: `Retrace it around the truck-bed, not the frame-band.` has six plain words out of nine
    #: and was DROPPED, while the n-gram comparison below splits on `[a-z]+` and so still sees
    #: the shared run. And it let through what it was written to exclude:
    #: `relative flex hidden block truncate italic underline uppercase sticky visible` is ten
    #: plain words. The rule before THAT — eight words plus one of `.`, `:` or an em dash —
    #: excluded both, and was replaced because a sentence can end in `!`, `?` or nothing.
    #:
    #: Function words are the discriminator that holds in every direction: English prose is
    #: held together by them and a list of class names contains none — but only when they are
    #: counted as WHOLE space-separated tokens. Round 2 of the review found that counting them
    #: as regex fragments let a Tailwind gradient through: `from-blue-500 … to-pink-500` yields
    #: the fragments `from` and `to`, two function words, and passed. `_prose` therefore counts
    #: a function word only where the whole token is one — `from-blue-500` is not the token
    #: `from` — so the gradient scores zero while `it around the truck-bed` still scores three.
    FUNCTION_WORDS = frozenset(
        """
        a an the this that these those it its is are was were be been being has have had
        and or but not no nor of to for with without on in into at from by as so if when
        while until after before because rather than then there their them they you your
        we our will would can cannot could should must may might do does did done
        any every each both either neither some most more less least only also still
        about above below over under again once here what which who whose why how
        """.split()
    )

    #: An `import … from '<relative>'` specifier. Only relative specifiers are followed —
    #: a bare `'react'` is a package, not a file in this tree.
    IMPORT_FROM = re.compile(r"""import[^;]*?from\s+['"](\.[^'"]+)['"]""", re.S)

    @classmethod
    def _frontend_root(cls) -> Path:
        return Path(__file__).resolve().parents[2] / "frontend" / "src"

    @classmethod
    def _resolve_import(cls, importer: Path, spec: str) -> Path | None:
        base = (importer.parent / spec).resolve()
        for ext in (".tsx", ".ts"):
            if base.with_suffix(ext).exists():
                return base.with_suffix(ext)
            if (base / f"index{ext}").exists():
                return base / f"index{ext}"
        return None

    @classmethod
    def _page_sources(cls) -> list[Path]:
        """Every component/page file the camera page transitively renders, `BedTracer` aside.

        The import closure of `CameraDetail.tsx`, restricted to `components/` and `pages/`
        because those are where operator prose lives — an imported hook or api client renders
        nothing. This is the scope that has no outside: adding a component to the page means
        importing it, which puts it here. The two holes review found — `CameraBanners`,
        `LoadDialogs` — are both in the closure and neither had to be named.
        """
        root = cls._frontend_root()
        seen: set[Path] = set()
        stack = [(root / cls.PAGE_ROOT[0] / cls.PAGE_ROOT[1]).resolve()]
        while stack:
            current = stack.pop()
            if current in seen or not current.exists():
                continue
            seen.add(current)
            for spec in cls.IMPORT_FROM.findall(current.read_text()):
                resolved = cls._resolve_import(current, spec)
                if resolved is not None:
                    stack.append(resolved)
        return sorted(
            path
            for path in seen
            if ("/components/" in str(path) or "/pages/" in str(path))
            and path.name not in cls.EXCLUDE_FROM_PAGE
        )

    @classmethod
    def _stripped(cls, src: str) -> str:
        """Comments out, inline formatting tags out. Both sides of the gate use this."""
        body = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)  # block comments quote the sentences
        body = re.sub(r"//[^\n]*", " ", body)  # and so do line comments, on purpose
        return cls.INLINE_TAG.sub("", body)

    @classmethod
    def _merged_literals(cls, body: str) -> list[str]:
        """Quoted literals, with ADJACENT ones joined the way the bundler will join them.

        The tracer side has done this since round 2, because its sentences are written as
        fragments across several lines and matching each fragment separately swept up the code
        between them. The card side did NOT, for four rounds, and round 1 of the SAC-122 review
        found that gap: a tracer sentence written as `'…' + '…' + '…'` on the page arrived as
        three five-word fragments, each below every floor, and the gate stayed green. One
        helper now, used by both, so the two sides cannot drift apart again.
        """
        merged: list[list[object]] = []
        for match in cls.LITERAL.finditer(body):
            text = next(group for group in match.groups() if group is not None)
            gap = body[int(merged[-1][1]) : match.start()] if merged else None
            if gap is not None and re.fullmatch(r"[\s+]*", gap):
                merged[-1][1] = match.end()
                merged[-1][2] = str(merged[-1][2]) + text
            else:
                merged.append([match.start(), match.end(), text])
        return [str(text) for _, _, text in merged]

    #: A quoted literal in any of TypeScript's three forms, tolerating escapes.
    #:
    #: The double-quoted form was missing for a round, and that was an escape rather than an
    #: omission: a `<Note>{"…"}</Note>` carrying a tracer sentence verbatim contributed nothing
    #: to the extraction, dropped out of `cards` entirely, and left `len(cards) == 7` satisfied.
    #: `npm run lint` is `tsc --noEmit` with no ESLint, so nothing else in the repo would have
    #: objected to the quote style either.
    LITERAL = re.compile(r"'((?:[^'\\]|\\.)*)'" r'|"((?:[^"\\]|\\.)*)"' r"|`((?:[^`\\]|\\.)*)`")

    @classmethod
    def _card_notes(cls) -> list[str]:
        """Every run of operator-facing prose on the camera page — wherever it is written.

        **Not "the text inside `<Note>` tags", which is what this was for two rounds.** That
        extraction had an outside, and every escape found since has simply been a way of
        standing in it. Thirteen have been found and closed, each by mutation — writing the
        escaping sentence, watching the gate stay green, then tightening until it goes red.
        The list is here rather than in prose elsewhere so that the count has one home:

             1  `<Note>'…'</Note>`         a single-quoted literal
             2  `<Note>{"…"}</Note>`      a double-quoted one — `LITERAL` matched three forms
                                          and produced nothing for the fourth
             3  `<Note>{`…`}</Note>`      a template literal
             4  `<Note tone="alarm">`     a single prop — the tag regex required no attributes
             5  a sentence outside the source slice this extractor used to read
             6  `const S = '…'` + `{S}`   declared one line away and referenced
             7  `<p className="sub">`     a sibling element on the same card, not a `<Note>`
             8  plain inline text between two tags
             9  `…bed; two edges cross.`  a semicolon, discarded as if it were code
            10  `…nothing fits between`   ending in `!`, `?` or nothing at all
            11  `'Trace …' + 'the part '` adjacent fragments, each below every floor
            12  `A green <b>+1</b> marks` emphasis splitting one sentence into three runs
            13  a sentence in `CameraBanners`, a sibling the page renders — the list of files
                read did not include it
            14  a sentence in `LoadDialogs`, a sibling the round-1 fix STILL did not list —
                which is why the list is now computed rather than written
            15  `from-blue-500 … to-pink-500` a Tailwind gradient, admitted when function words
                were counted as regex fragments rather than whole tokens

        Nine through fifteen were found by independent review after the author had called the
        gate closed — twice. Eleven through fourteen were live holes rather than constructions:
        number twelve is a sentence this page ships today, and fourteen is the escape that ended
        the hand-written list.

        Two sources per file, because prose reaches a React page two ways: as a string literal
        (any quote style, adjacent ones joined) and as JSX text between tags. Comments are
        stripped first — they quote these sentences on purpose — and so are inline formatting
        tags, so `<b>` cannot break a sentence into pieces below the floor.

        What separates a sentence from a label is `FUNCTION_WORDS`, counted as whole tokens.
        Every rule before it — punctuation, then hyphens, then fragment-counted function words
        — was an escape in its own right; that constant's own comment carries the history.
        """
        out = []
        for source in cls._page_sources():
            out.extend(cls._prose_in(source.read_text()))
        return out

    @classmethod
    def _prose_in(cls, src: str) -> list[str]:
        """Both ways prose reaches a React file: string literals, and JSX text between tags."""
        body = cls._stripped(src)
        found = []
        for literal in cls._merged_literals(body):
            got = cls._prose(re.sub(r"\$\{[^}]*\}", " ", literal))
            if got:
                found.append(got)
        # Floor of twelve characters, not forty. Forty was itself an escape: three runs of
        # 8, 2 and 31 characters is what `A green <b>+1</b> marks each sack as it is counted.`
        # used to arrive as. With the tags stripped the sentence rejoins, and the floor now
        # only skips punctuation between tags — the word count does the work.
        for match in re.finditer(r">([^<>{}]{12,})<", body):
            got = cls._prose(match.group(1))
            if got:
                found.append(got)
        return found

    @classmethod
    def _prose(cls, text: str) -> str | None:
        """A run of operator-facing prose, or None if this is code or a label.

        Three tests, and each one is here because something got past its absence:

        * no `=`, `{` or `}` — code that happened to sit between a `>` and a `<`. `;` used to
          be in this set and was removed: a semicolon is ordinary English, and a sentence
          carrying one was thrown away as if it were a statement.
        * eight lowercase words, so a two-word label is not a sentence.
        * two distinct `FUNCTION_WORDS`, as WHOLE tokens, so a list of utility classes is not a
          sentence either. This replaced a punctuation test, then a hyphen test, then a
          fragment-counted version of itself — all three were escapes, see `FUNCTION_WORDS`.
        """
        return cls._prose_with_floor(text, 8)

    @classmethod
    def _prose_with_floor(cls, text: str, min_words: int) -> str | None:
        """The shared prose test, at a caller-chosen word floor. Both surfaces use it.

        Splitting this out is finding B of round 2: the tracer side had its OWN test — five
        words plus one of `.`, `:`, em dash — and so still had the punctuation escape the card
        side had just lost. A `?`-ending or unpunctuated tracer sentence dropped out of the
        comparison, and a card sentence echoing it went uncaught. One test now, one floor
        argument, so the two surfaces cannot disagree about what a sentence is.
        """
        if re.search(r"[={}]", text):
            return None
        text = re.sub(r"\s+", " ", text).strip()
        if len(re.findall(r"[a-z]{2,}", text.lower())) < min_words:
            return None
        # Function words as WHOLE tokens, not regex fragments — see FUNCTION_WORDS. A className
        # fragment like `from-blue-500` is not the token `from`, so it does not count.
        tokens = [word.strip(".,:;!?—()'\"").lower() for word in text.split()]
        if len({token for token in tokens if token in cls.FUNCTION_WORDS}) < 2:
            return None
        return text

    @classmethod
    def _tracer_sentences(cls) -> list[str]:
        """Every operator-facing sentence `tracingProblem` can return.

        The WHOLE module, not a slice of it. The slice version read only what lay between
        `tracingProblem` and `pathFor`, and a sentence declared as a `const` a line above
        `tracingProblem` was simply invisible: the gate never compared it against anything, and
        pinning the sentence COUNT did not help, because the escaped sentence was not in the
        count either. A mutant doing exactly that survived.

        The sentences are written as adjacent literals joined by `+` across several lines, so
        `_merged_literals` joins them the way the bundler will — an earlier version matched
        each fragment separately and swept up the code between them, which turned the gate
        below into a comparison of source text and let "so there is no one region it marks out"
        sit on both surfaces undetected. That helper is now shared with the card side, which
        went four rounds without it and had the same hole as a result.

        The floor is FIVE words here against eight on the card side, and deliberately: these
        are the sentences that must not be borrowed, so the extraction of them is the more
        generous of the two. The DISCRIMINATOR is the same as the card side's \u2014 function words,
        not punctuation \u2014 after round 2 found the old punctuation test here was the card side's
        escape 10 left open on this surface.
        """
        root = cls._frontend_root()
        body = cls._stripped((root / "components" / "BedTracer.tsx").read_text())
        sentences = []
        for raw in cls._merged_literals(body):
            text = cls._prose_with_floor(re.sub(r"\$\{[^}]*\}", " ", raw), 5)
            if text is not None:
                sentences.append(text)
        return sentences

    def test_both_surfaces_were_actually_found(self) -> None:
        """Without this, a renamed component turns the test below into a test of nothing."""
        sources = self._page_sources()
        names = {path.name for path in sources}
        # The import walk actually followed nested renders, not just `CameraDetail`'s own
        # imports. `LoadDialogs` is reached only THROUGH `LoadActions` — it is the file round 2
        # found missing from the hand-written list — so requiring it here is what proves the
        # closure is transitive rather than one level deep. If this fails, the walk broke and
        # every count below is measuring less than the page.
        assert "CameraDetail.tsx" in names, names
        assert "LoadActions.tsx" in names and "LoadDialogs.tsx" in names, sorted(names)
        assert len(sources) >= 10, sorted(names)

        cards, tracer = self._card_notes(), self._tracer_sentences()
        # EXACT counts, not floors — but now over a COMPUTED closure, which changes what the
        # exact number is guarding. A floor used to be unsafe because a sentence could sit in a
        # file the extractor did not read; the closure has no such outside, so the number's job
        # is narrower: notice when a sentence is added to or moved within the rendered page.
        # It is still exact because that is cheap and catches a silent drop. Per file, measured:
        #
        #   CameraDetail.tsx    9   the counting-line toast, the page subtitle, the auto-start
        #                           note, the "+1" legend, the finish-button note, the
        #                           not-connected refusals, and the Start button's hover
        #                           reason. The old bed explainer and its five tracing-state
        #                           notes went when the screen became line-only.
        #   LoadDialogs.tsx     2   what starting and finishing a load will do
        #   SetupDialogs.tsx    4   naming a camera, the two ways the video can get here,
        #                           and what to expect after pressing Add for the second of
        #                           them — see the dated note below
        #   Caveats.tsx         1   sacks already on the truck when the load started
        #   TodayHere.tsx       1   no earlier days to compare with
        #
        # Everything past `CameraDetail` is in scope because it RENDERS on this page, within an
        # inch of the tracer, and a stutter does not care which file a sentence lives in.
        #
        # **2026-08-31: 17 -> 14, by the owner's explicit instruction.** Four runs were DELETED,
        # not moved: the camera page's counts-here / second-view notes and its "no counting line
        # yet" note, and `LoadDialogs`' reconciled-count explanation. The owner asked for those
        # sentences off the screen; the drop is deliberate. This gate compares whatever prose is
        # left against the tracer, so it keeps doing its job at the lower number — a FURTHER
        # unexplained fall is still the silent-drop this exactness is here to catch. Review
        # then put ONE back as a `title` on the disabled Start button: the page no longer says
        # in words why a load cannot be started on a camera that is not sending, and a greyed
        # button with no reason anywhere was what the removal left. Hence 14, not 13.
        #
        # **2026-09-06: 14 -> 17, SAC-82.** Three runs ARRIVED, none moved and none was
        # dropped; `SetupDialogs.tsx` went 1 -> 4 and every other file is unchanged. The
        # add-camera form now asks how the video gets here, so its two options are prose the
        # operator reads and a third sentence explains the one that has no address field:
        #
        #   "This server opens the camera (it has an address reachable from here)"
        #   "This camera cannot be reached from the internet — send its video to the server"
        #   "There is nothing to type. Press Add camera and you will be given the address to
        #    send this camera's video to, and where to read the password from."
        #
        # All three are `TRANSPORT_WORDS`/the RELAY note in `SetupDialogs.tsx`, which the
        # camera page renders through its own add-camera dialog. This gate is about the two
        # surfaces not saying the SAME words, and it goes on doing that at the higher number.
        #
        # **2026-09-07: 17 -> 14.** The same three runs, gone again, and it is the same three
        # — measured, not assumed: `SetupDialogs.tsx` is back to 1 and every other file is
        # unchanged, so nothing moved and nothing else was dropped. The owner removed the
        # transport selector on the grounds that SAC-82 put it there and no request did. The
        # dialog offers one route again, so those two options and the sentence explaining the
        # one with no address field have nothing left to describe. Exactly the arrival above,
        # reversed, which is why this note sits under it rather than replacing it.
        assert len(cards) == 14, f"{len(cards)} prose runs, expected 14 — did one move or arrive?"
        assert len(tracer) == 16, (
            f"{len(tracer)} tracer sentences, expected 16. A new one is fine; update this number "
            "so the change is deliberate"
        )
        # Whole sentences, not fragments: they begin with a capital. The old version also
        # required them to END in a full stop, and that was finding B of round 2 — the tracer's
        # live image label "Live picture from …, to trace the truck bed on" ends in no
        # punctuation, and asserting otherwise here would have re-imposed the exact filter the
        # fix removed. So only the opening is checked.
        assert all(sentence[0].isupper() for sentence in tracer), tracer
        # One landmark from each surface, so a renamed component fails here rather than
        # silently reducing the gate to comparing two empty lists.
        assert any("counting line" in note.lower() for note in cards), cards
        assert any("into the truck" in sentence.lower() for sentence in tracer), tracer

    #: The escapes that were closed by editing `_prose` rather than the extraction, each with
    #: what it must be judged. Fifteen escapes are listed in `_card_notes`; these are the ones
    #: this predicate decides, and they are pinned here so that the next person tightening it
    #: cannot reopen one without a named failure. Mutation found every one of them; this is
    #: what keeps them shut.
    PROSE_CASES: tuple[tuple[bool, str], ...] = (
        # A semicolon is English. The rule used to treat it as a statement separator.
        (True, "Retrace it around the truck bed; the outline you drew is not one."),
        # A sentence can end in nothing at all, or in a question mark.
        (True, "Trace the bed around the truck bed itself and nothing more of the picture"),
        (True, "Did you trace the watched part first, the part of the picture this camera sees?"),
        # Prose is hyphenated too, and the rule that replaced the punctuation test dropped
        # this one — a REGRESSION, caught by review before it merged.
        (True, "Retrace it around the truck-bed, not the frame-band."),
        # What the hyphen rule was written to exclude, and did not: all plain words, no
        # punctuation, no function words. `FUNCTION_WORDS` is what actually rejects it.
        (False, "relative flex hidden block truncate italic underline uppercase sticky visible"),
        # Still code, still not prose.
        (False, "const tracingPill = TRACING_PILL[state] ?? TRACING_PILL.none"),
        # Still a label rather than a sentence: under eight words.
        (False, "Retrace the truck bed"),
    )

    def test_the_rules_that_decide_what_counts_as_a_sentence_are_each_pinned(self) -> None:
        """Each escape this predicate has had, as a case it must now judge correctly.

        Three successive versions of `_prose` were each an escape: `[=;{}]` threw away a
        semicolon, the punctuation requirement threw away a sentence with no full stop, and the
        hyphen requirement that replaced it threw away `truck-bed`. Every one of the three was
        found by someone writing the escaping sentence onto the page and watching the gate stay
        green. This asserts the same thing without needing the page.
        """
        for expected, text in self.PROSE_CASES:
            assert (self._prose(text) is not None) is expected, text

    def test_no_four_word_run_appears_on_both(self) -> None:
        shared: set[str] = set()
        for note in self._card_notes():
            for sentence in self._tracer_sentences():
                shared |= self._grams(note, self.GRAM) & self._grams(sentence, self.GRAM)
        assert sorted(shared - set(self.ALLOWED)) == [], (
            "the camera card and the tracer under it now say the same words, an inch apart, "
            "at the moment an operator is working out what to change"
        )


class TestTheScreenQuotesTheServerRatherThanAParaphrase:
    """The frontend proves it shows a 422 verbatim — using a fixture written by hand.

    That test is only as good as its fixture, and its fixture was a sentence the server had
    STOPPED saying: it still read "the vehicle-bed area covers 97% ... so nothing can be told
    apart", which was replaced twice — once because the absolute claim is false at the 95% the
    check fires from, and once because it named the bed's outline for a figure measured on its
    box. A verbatim-passthrough test whose fixture is fiction proves the passthrough and
    nothing about the words.

    So the fixtures now carry the real wording, and this asserts they still match what
    `set_calibration` really raises.
    """

    # The screen is line-only now, so the refusal an operator meets when saving is the
    # degenerate-line one — a line with no side to cross. That is the sentence the frontend
    # fixtures must quote, and it is the one `set_calibration` really raises for such a line.
    FIXTURE = "draw a line with two distinct ends and mark a side clearly to one side of it"

    def test_the_frontend_fixtures_are_the_sentence_the_endpoint_raises(
        self, client: TestClient, one_area_two_cameras: tuple[int, int, int]
    ) -> None:
        _, camera_id, _ = one_area_two_cameras
        whole = [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]]
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json=_line_body(
                whole, None, A_BAND, {"a": [0.5, 0.5], "b": [0.5, 0.5], "inside": [0.9, 0.5]}
            ),
        )
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert self.FIXTURE in detail, detail

        for name, path in (
            ("cameras.test.tsx", ("__tests__", "cameras.test.tsx")),
            ("bed-tracer.test.tsx", ("__tests__", "bed-tracer.test.tsx")),
        ):
            source = (
                Path(__file__).resolve().parents[2].joinpath("frontend", "src", *path)
            ).read_text()
            # The fixtures are written as concatenated literals across lines; rejoin them the
            # way the bundler will and compare against the server's own sentence.
            flat = re.sub(r"'\s*\+\s*\n?\s*'", "", source)
            assert self.FIXTURE in flat, f"{name} no longer quotes the server's real refusal"


#: The pilot VM camera's stored `fixed_bed_zone`, and its `loading_zone`, byte-identical.
#: Quoted from SAC-80's own description of the machine, and from `ops/first-camera.md` §5
#: and `calibration_store.BED_COVERS_WATCHED_AREA_RATIO`'s justification, which both give
#: this rectangle verbatim.
PILOT_PLACEHOLDER = [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]]


@pytest.fixture()
def one_bay_holding_the_placeholder(api_engine: sa.engine.Engine) -> tuple[int, int]:
    """One loading point, one camera, in the state the pilot VM is in.

    Written straight into the column rather than through the API, and that is the point of
    the fixture: the write guard REFUSES this calibration, so a row holding it can only have
    been written before the guard existed. Every other SAC-80 test drives the endpoint and
    therefore can never reach this row's state.

    One camera, not two, because `auto_sessions_possible` is a property of the loading point:
    a second camera with no bed makes it true whatever this one holds, and the consequence
    under test would be unobservable.
    """
    from app.core.db import make_session_factory

    with make_session_factory(api_engine)() as db:
        tag = uuid4().hex[:8]
        area = LoadingArea(name=f"bay-placeholder-{tag}")
        db.add(area)
        db.flush()
        camera = Camera(
            name=f"pilot-{tag}",
            area_id=area.id,
            stream_url="rtsp://cam/pilot",
            is_primary=True,
            counts_sacks=True,
            status="OK",
            probe={"width": 1920, "height": 1080},
            calibration={
                "current": {
                    "loading_zone": PILOT_PLACEHOLDER,
                    "bed_band": {"y1": 0.35, "y2": 0.95},
                    "ref_frame": True,
                    "fixed_bed_zone": PILOT_PLACEHOLDER,
                    "counting_line": None,
                    "saved_at": "2026-08-01T00:00:00+00:00",
                },
                "history": [],
            },
        )
        db.add(camera)
        db.commit()
        return int(area.id), int(camera.id)


def _area(client: TestClient, area_id: int) -> dict:
    return next(row for row in client.get("/api/areas").json() if row["id"] == area_id)


class TestTheCameraThatAlreadyHoldsThePlaceholder:
    """SAC-80's last criterion, and the one the write guard cannot reach.

    `PUT /api/cameras/<id>/calibration` refuses a bed covering 95% or more of the watched
    area **while a watched part is drawn**. It does nothing for the camera that already has
    the placeholder — storage was never rewritten — which is the pilot VM, and it is the
    machine the owner's first real camera test starts from.

    **The qualifier is load-bearing and the unqualified sentence was here for a round.** It
    read *"so no camera can be given the placeholder again"*, and that is false. The guard
    divides by the DRAWN watched polygon, `bed_covers_the_watched_area` answers `None` when
    `loading_zone` is empty, and `None` short-circuits the 422 —
    `if covers is not None and covers >= …` (`app/api/routers/system.py`). `CalibrationIn`
    puts no `min_length` on `loading_zone`, so `[]` is legal, and it means *watch the whole
    frame*. Measured through the real endpoint against a migrated Postgres, this session:
    `loading_zone: []` with this file's own `PILOT_PLACEHOLDER` as the bed answered **200**,
    stored that rectangle verbatim, and left the loading point at
    `auto_sessions_possible: false`. That is the pilot VM's exact shape, accepted today.
    Filed as [SAC-143](https://sharpmindlabs.atlassian.net/browse/SAC-143) rather than
    closed here: it is pre-existing on `main` since `568453a`, and the one-clause fix —
    measure against the region actually watched rather than the polygon drawn — is a
    behaviour change to a counting-adjacent guard and needs its own review.

    **SAC-143 made exactly that change**, and the qualifier above survives it in a narrower
    form. `watched_area_or_whole_frame` substitutes the unit square when no watched part is
    drawn, so `loading_zone: []` with a bed over the whole frame is now a 422 and its stored
    rows carry `TRUCK_BED_COVERS_WATCHED_PART` — `TestTheCameraThatWatchesTheWholeFrame` and
    `TestTheStoredWholeFrameBedIsNoLongerSilent` at the foot of this file. The threshold did
    not move, so **`PILOT_PLACEHOLDER` itself is 0.9216 of the frame and is still accepted
    with no watched part drawn**; it is 1.0 and refused with one, which is what the class
    below asserts. The residual has its own test rather than a note.

    **The boundary is worth stating, because it shows the guard is one condition from
    correct rather than misconceived.** Of the shapes that make the coverage answer `None`,
    only *nothing drawn* also makes `watched_traced` false. A three-corner watched part on
    one line answers `None` too — `polygon_area` gives it 2.8e-17 — but `watched_traced` is
    `len(loading_zone) >= 3` (`app/services/uploads.py`), so it is true, and
    `WATCHED_PART_UNUSABLE` names that load rather than leaving it silent. Measured both
    ways this session: the same `RegionReport` fields with `watched_traced=False` give
    `note() is None`, and with `watched_traced=True` give `WATCHED_PART_UNUSABLE`. The
    collinear outline is also refused on write by a different guard — *"the loading zone
    covers 0 px² of a 1920x1080 frame"* — so the EMPTY watched part is the only one of them
    the endpoint accepts, and the only one that is silent afterwards.

    Both documents tell an operator what to do about it in one sentence: *"Clear it by
    sending `fixed_bed_zone: null` — omitting the field does the same thing — or trace a real
    one"* (`ops/first-camera.md` §5), and the camera page's counting-line card now sends that
    null on every save (`docs/TROUBLESHOOTING.md` §5). Until this class both halves of that
    were prose: nothing anywhere ran the correction, and nothing asserted that running it
    lifts the consequence it is prescribed for.

    The consequence is the second one SAC-80 names and the quieter of the two — a loading
    point reporting `auto_sessions_possible: false` because ANY bed of three or more points
    marks the camera bed-pointed. An operator who switched auto-start on gets no loads and,
    until SAC-80, no reason.
    """

    #: A real bed for this camera, not another whole-frame one: 0.26 of the watched area,
    #: the same generously-traced shape `A_BED` is inside `A_WATCHED`. Used to show the
    #: clearing test is about the null and not about the endpoint refusing everything.
    REAL_WATCHED = A_WATCHED
    REAL_BED = A_BED

    def test_the_stored_placeholder_stops_loads_starting_on_their_own(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """The state the pilot VM is in, read through the API an operator's screen reads."""
        area_id, _ = one_bay_holding_the_placeholder
        assert _area(client, area_id)["auto_sessions_possible"] is False

    def test_sending_null_clears_it_and_loads_can_start_again(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_bay_holding_the_placeholder: tuple[int, int],
    ) -> None:
        """The runbook's own correction, run: `fixed_bed_zone: null`.

        Three things are asserted rather than one, because a fix that only did the first
        would leave the operator exactly where they started. The stored bed goes; the
        loading point stops reporting that loads cannot start on their own; and the
        placeholder is kept in `history`, so the correction is recoverable and auditable
        rather than a silent overwrite of what the camera used to hold.
        """
        area_id, camera_id = one_bay_holding_the_placeholder
        assert _area(client, area_id)["auto_sessions_possible"] is False

        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.REAL_WATCHED,
                "bed_band": A_BAND,
                "fixed_bed_zone": None,
            },
        )
        assert response.status_code == 200, response.text

        stored = _stored(api_engine, camera_id)
        assert stored["current"]["fixed_bed_zone"] is None
        assert _area(client, area_id)["auto_sessions_possible"] is True
        assert stored["history"][-1]["fixed_bed_zone"] == PILOT_PLACEHOLDER

    def test_omitting_the_field_does_the_same_thing(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_bay_holding_the_placeholder: tuple[int, int],
    ) -> None:
        """The other half of the runbook's sentence, and it is not obviously true.

        `fixed_bed_zone` is optional on `CalibrationIn`, and an optional field that is absent
        could reasonably mean *leave what is stored alone* — which on this camera would be
        the difference between a correction and a no-op that reads as one. It does not: the
        endpoint writes a full replacement.
        """
        area_id, camera_id = one_bay_holding_the_placeholder
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": self.REAL_WATCHED, "bed_band": A_BAND},
        )
        assert response.status_code == 200, response.text
        assert _stored(api_engine, camera_id)["current"]["fixed_bed_zone"] is None
        assert _area(client, area_id)["auto_sessions_possible"] is True

    def test_tracing_a_real_bed_instead_leaves_the_camera_bed_pointed(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_bay_holding_the_placeholder: tuple[int, int],
    ) -> None:
        """The runbook offers two corrections and they do not have the same consequence.

        Tracing a real bed takes the camera out of the state SAC-80 is about — the bed no
        longer covers the watched area, so the seventh note stops applying to its loads — and
        it does NOT bring auto-start back, because the camera is still bed-pointed and still
        has no truck in its picture for a load to open against. Asserted so the two remedies
        cannot be read as interchangeable, and so a future change that made a real bed lift
        `auto_sessions_possible` has to say why.
        """
        area_id, camera_id = one_bay_holding_the_placeholder
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": self.REAL_WATCHED,
                "bed_band": A_BAND,
                "fixed_bed_zone": self.REAL_BED,
            },
        )
        assert response.status_code == 200, response.text
        assert _stored(api_engine, camera_id)["current"]["fixed_bed_zone"] == self.REAL_BED
        assert _area(client, area_id)["auto_sessions_possible"] is False

    def test_the_placeholder_cannot_be_written_back_through_the_endpoint(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """What the guard does and does not cover, in one test.

        The row exists, so the guard plainly did not stop it being stored — and the same
        polygons through the endpoint are refused with the measurement in them. That pair is
        the whole reason criterion 8 is a separate criterion from criterion 3.
        """
        _, camera_id = one_bay_holding_the_placeholder
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={
                "loading_zone": PILOT_PLACEHOLDER,
                "bed_band": A_BAND,
                "fixed_bed_zone": PILOT_PLACEHOLDER,
            },
        )
        assert response.status_code == 422
        assert "100% of the watched area" in json.dumps(response.json())


class TestTheCameraThatWatchesTheWholeFrame:
    """SAC-143. The hole SAC-80's guard left one shape over, and closing it.

    `CalibrationIn` puts no `min_length` on `loading_zone`, so `[]` is legal, and it means
    *watch the whole frame*: `Calibration.contains` is `if not self.loading_zone: return
    True` — *"uncalibrated camera monitors the whole frame"*. Before this class,
    `bed_covers_the_watched_area` was handed that empty list, answered `None` for being
    fewer than three points, and `None` short-circuits `covers is not None and covers >= …`
    in `set_calibration`. **Measured through this endpoint on a migrated Postgres before the
    fix**: `loading_zone: []` with `PILOT_PLACEHOLDER` as the bed answered `200`, stored that
    rectangle verbatim, and left the loading point at `auto_sessions_possible: false`.

    The fix substitutes the region actually watched — `watched_area_or_whole_frame` — and
    moves NO threshold. `BED_COVERS_WATCHED_AREA_RATIO` is 0.95 before and after, which is
    why `TestCalibrationGuards` in `test_api.py` still passes unchanged: every bed measured
    against a drawn watched part answers exactly what it answered before.
    """

    #: The whole picture traced as a bed on a camera that watches the whole picture. 1.000.
    WHOLE_FRAME_BED = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    #: `ops/first-camera.md` §5's own worked example, the bed the runbook hands operators.
    RUNBOOK_BED = [[0.08, 0.35], [0.92, 0.35], [0.94, 0.95], [0.06, 0.95]]
    #: Larger than the runbook's and still a real bed with a real boundary. 0.810.
    GENEROUS_BED = [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]]
    BAND = {"y1": 0.35, "y2": 0.95}

    def _put(self, client: TestClient, camera_id: int, bed: list[list[float]]) -> Any:
        return client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": [], "bed_band": self.BAND, "fixed_bed_zone": bed},
        )

    def test_a_bed_over_the_whole_frame_is_refused_with_no_watched_part_drawn(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """The reproduction, now answered. 200 before this change, 422 after.

        The refusal is the SAME sentence the drawn-watched case gets, deliberately: an
        operator who traced the whole picture as a bed has made one mistake whether or not
        they also drew a watched part, and the fix — trace the bed round the truck bed — is
        the same one.
        """
        _, camera_id = one_bay_holding_the_placeholder
        response = self._put(client, camera_id, self.WHOLE_FRAME_BED)
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert "100% of the watched area" in detail, detail
        assert "barely narrows anything down" in detail

    def test_a_bed_one_percent_inside_the_frame_is_refused_too(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """0.960 of the frame. Equality with the frame is not the test — a guard comparing
        coordinates against 0 and 1 rather than measuring an area would wave this through."""
        _, camera_id = one_bay_holding_the_placeholder
        bed = [[0.01, 0.01], [0.99, 0.01], [0.99, 0.99], [0.01, 0.99]]
        assert self._put(client, camera_id, bed).status_code == 422

    def test_the_runbook_s_own_example_bed_is_accepted_on_a_whole_frame_camera(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """**Criterion 5 of SAC-80, carried over to the new case, and the test this whole
        change is most likely to be broken by.**

        `ops/first-camera.md` §5 tells operators to trace *"more generously than feels
        necessary"* and hands out these exact polygons. Against the whole frame this bed
        measures **0.528** — the same shape measures 0.876 against §5's drawn watched part,
        because the denominator is bigger here. A fix that lowered
        `BED_COVERS_WATCHED_AREA_RATIO` far enough to catch the pilot rectangle's 0.922 would
        have to pass 0.810 (`GENEROUS_BED`, below) before it reached this one, so the pair of
        them is what fails first.
        """
        _, camera_id = one_bay_holding_the_placeholder
        assert self._put(client, camera_id, self.RUNBOOK_BED).status_code == 200

    def test_a_generous_real_bed_stays_silent_on_a_whole_frame_camera(
        self,
        client: TestClient,
        api_engine: sa.engine.Engine,
        one_bay_holding_the_placeholder: tuple[int, int],
    ) -> None:
        """0.810 of the frame — larger than the runbook's own example, and still a real bed.

        This is the row that has to hold if the threshold is ever lowered to catch more:
        `min` over what this change refuses is 0.960, and this bed is 0.150 below it. It is
        asserted stored as well as accepted, because a 200 that dropped the bed would satisfy
        a status-code-only assertion while doing the opposite of what this test is named for.
        """
        _, camera_id = one_bay_holding_the_placeholder
        response = self._put(client, camera_id, self.GENEROUS_BED)
        assert response.status_code == 200, response.text
        assert _stored(api_engine, camera_id)["current"]["fixed_bed_zone"] == self.GENEROUS_BED

    def test_the_pilot_rectangle_on_a_whole_frame_camera_is_still_accepted(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """**The residual this change does NOT close, pinned with the number that explains it.**

        `PILOT_PLACEHOLDER` is a 2% inset, so against the whole frame its box covers
        0.96 x 0.96 = **0.9216**, which is below the shipped 0.95 and therefore accepted.
        Against a DRAWN watched part of the same rectangle it is 1.000 and refused
        (`test_the_placeholder_cannot_be_written_back_through_the_endpoint`), so which answer
        this rectangle gets depends on whether a watched part was drawn — and that is worth a
        test rather than a note, because it is the one case a reader of SAC-143 will assume
        was closed.

        Closing it means a threshold at or under 0.9216 for whole-frame cameras, which is a
        second calibrated constant and a second measurement; `watched_area_or_whole_frame`
        states why that measurement was not taken here. **This test asserts today's answer,
        not a desirable one.** A later change that lowers the bar should DELETE it, with the
        measurement that justifies the new bar — not widen it.
        """
        from app.vision.calibration_store import (
            BED_COVERS_WATCHED_AREA_RATIO,
            WHOLE_FRAME_WATCHED,
            bed_covers_the_watched_area,
        )

        covers = bed_covers_the_watched_area(
            [(float(x), float(y)) for x, y in PILOT_PLACEHOLDER], WHOLE_FRAME_WATCHED
        )
        assert covers == pytest.approx(0.9216)
        assert covers < BED_COVERS_WATCHED_AREA_RATIO

        _, camera_id = one_bay_holding_the_placeholder
        assert self._put(client, camera_id, PILOT_PLACEHOLDER).status_code == 200

    def test_no_watched_part_and_no_bed_is_untouched(
        self, client: TestClient, one_bay_holding_the_placeholder: tuple[int, int]
    ) -> None:
        """A camera watching the whole frame with no bed at all is `NO_TRUCK_BED`, a state
        with its own sentence, and the guard must not reach it. The substitution happens
        inside the `fixed_bed_zone is not None` branch, so it cannot — asserted rather than
        argued, because moving the guard one line out would break it silently."""
        _, camera_id = one_bay_holding_the_placeholder
        response = client.put(
            f"/api/cameras/{camera_id}/calibration",
            json={"loading_zone": [], "bed_band": self.BAND},
        )
        assert response.status_code == 200, response.text


class TestTheStoredWholeFrameBedIsNoLongerSilent:
    """SAC-143 step 3: the row the write guard cannot reach.

    A camera stored through the hole above — `loading_zone: []`, a bed over the whole
    picture — had every zero-explanation state disarmed at once. `NO_TRUCK_BED` cannot fire
    because a bed IS traced; `TRUCK_BED_COVERS_WATCHED_PART` could not fire because
    `bed_covers_watched` was `None`; and `WATCHED_PART_UNUSABLE` could not fire because
    `watched_traced` is `len(loading_zone) >= 3`, which is false. So the load carried a count
    of zero with no sentence under it — the outcome `counting_region` exists to make
    impossible.

    The fix arms the seventh state on the same substitution the write guard uses, so the
    figure in the sentence and the figure in the refusal come from one function.
    """

    WHOLE_FRAME_BED = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]

    def _report(self, bed: list[tuple[float, float]], watched: list[tuple[float, float]]) -> Any:
        from app.services.counting_region import RegionReport
        from app.vision.pipeline import Calibration

        calibration = Calibration.from_normalised(
            watched, (0.35, 0.95), width=1920, height=1080, fixed_bed_zone=bed
        )
        return RegionReport(
            frames_analysed=100,
            frames_with_region=100,
            frames_with_sacks=40,
            frames_with_sacks_thrown_away=0,
            frames_with_truck_thrown_away=0,
            bed_traced=bool(calibration.uses_fixed_bed),
            watched_traced=len(calibration.loading_zone or []) >= 3,
            camera_named=True,
            region_provisional=False,
            bed_covers_watched=calibration.bed_covers_watched_share,
        )

    def test_a_zero_on_such_a_camera_is_named_rather_than_silent(self) -> None:
        """The state the pilot VM's hole produces, read the way a load record reads it."""
        from app.services.counting_region import NOTE_BED_COVERS_WATCHED

        report = self._report(self.WHOLE_FRAME_BED, [])
        assert report.watched_traced is False
        assert report.bed_covers_watched == pytest.approx(1.0)
        note = report.note()
        assert note is not None, "a count on this camera is silent again"
        assert note["kind"] == NOTE_BED_COVERS_WATCHED
        assert "covers 100% of the" in note["message"]

    def test_a_real_bed_on_such_a_camera_still_says_nothing(self) -> None:
        """The other half, and the one that would make this note noise. A whole-frame camera
        with a genuinely traced bed — `A_BED`, 0.21 of the frame — is an ordinary camera and
        an ordinary zero on it is an ordinary answer."""
        report = self._report([(float(x), float(y)) for x, y in A_BED], [])
        assert report.bed_covers_watched == pytest.approx(0.21)
        assert report.note() is None

    def test_a_drawn_watched_part_answers_exactly_what_it_answered_before(self) -> None:
        """No threshold moved and no drawn shape re-measured: `A_BED` inside `A_WATCHED` is
        0.26 of it, the figure `test_per_camera_calibration`'s module docstring quotes."""
        report = self._report(
            [(float(x), float(y)) for x, y in A_BED],
            [(float(x), float(y)) for x, y in A_WATCHED],
        )
        assert report.bed_covers_watched == pytest.approx(0.2593, abs=5e-4)
        assert report.note() is None


class TestTheScreenDoesNotAdvertiseAShapeItCannotTrace:
    """SAC-147. `BedTracer.tsx` opened with *"Trace the truck bed on the camera's own
    picture"* and carried a section describing the operator tracing a watched part and a bed,
    while the component hard-coded `bed: []` and rendered four counting-line controls and
    nothing else. Twenty-five review rounds on this repo each found a false sentence; this one
    was the module summary, which is the first thing anyone reads.

    Pinned the way `TestTheScreenAndTheServerAgreeOnTheThreshold` pins the threshold: read out
    of the real file. Nothing else can hold it — the frontend suite needs `frontend/node_modules`,
    which a sparse worktree does not have, so no vitest test could be proven load-bearing here.

    The pin is a COUPLING, not a word ban: the summary may not promise bed tracing *while*
    the component is still building its tracing with an empty bed. Give this screen a bed
    control again and the first assertion stops holding, which is the point.
    """

    SOURCE = (
        Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "BedTracer.tsx"
    )

    #: The one place `BedTracer` builds what it saves. Matched as a pattern rather than as a
    #: literal, the way `test_troubleshooting_guide` matches the same statement, so rewrapping
    #: the line does not fail a test about the prose above it.
    BUILDS = re.compile(r"const\s+traced\s*:\s*Traced\s*=\s*\{([^}]*)\}")

    def test_the_summary_line_does_not_promise_a_bed_the_component_never_traces(self) -> None:
        source = self.SOURCE.read_text(encoding="utf-8")
        built = self.BUILDS.findall(source)
        assert len(built) == 1, f"{len(built)} tracings are built here, not one"
        assert re.search(r"\bbed:\s*\[\s*\]", built[0]), built[0]
        summary = source.splitlines()[1]
        assert summary.startswith(" * "), summary
        assert "truck bed" not in summary, (
            f"the module summary promises a bed while the component saves `bed: []`: {summary}"
        )

    def test_the_retired_claims_are_quoted_rather_than_deleted(self) -> None:
        """This repo retires claims; it does not remove them. Both quotes SAC-147 retired have
        to stay findable, with the marker, or the next reader cannot tell what changed."""
        source = self.SOURCE.read_text(encoding="utf-8")
        for quoted in (
            '~~"Trace the truck bed on the camera\'s own picture"~~',
            '~~"Two shapes, and they are not interchangeable.',
        ):
            assert quoted in source, quoted
        assert source.count("RETIRED 2026-09-06 (SAC-147)") == 3, source.count(
            "RETIRED 2026-09-06 (SAC-147)"
        )

    def test_the_dead_drawing_type_stays_removed(self) -> None:
        """`Drawing` had a declaration and no other mention anywhere under `frontend/src/`.
        The quote of it inside the removal note is indented and backticked, so only a real
        declaration at the start of a line matches."""
        source = self.SOURCE.read_text(encoding="utf-8")
        assert re.search(r"^export type Drawing\b", source, re.MULTILINE) is None
