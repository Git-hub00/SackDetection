"""Removing a loading point — FS-701.

The Settings screen has always offered Remove on a loading point and nothing was behind
it, so the button answered 405. These tests cover the route and, more importantly, the two
refusals: a loading point that anything still points at must be kept, because cascading
would trade a blocked button for silent history loss.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.postgres


def _area(client, name: str) -> int:
    return client.post("/api/areas", json={"name": name}).json()["id"]


class TestALoadingPointNobodyIsUsing:
    def test_it_deletes_and_is_gone_from_the_list(self, client) -> None:
        area_id = _area(client, "Mistyped point")

        assert client.delete(f"/api/areas/{area_id}").status_code == 204
        assert all(a["id"] != area_id for a in client.get("/api/areas").json())

    def test_deleting_it_twice_is_a_404_not_a_500(self, client) -> None:
        area_id = _area(client, "Gone twice")
        client.delete(f"/api/areas/{area_id}")

        assert client.delete(f"/api/areas/{area_id}").status_code == 404

    def test_a_point_that_never_existed_is_a_404(self, client) -> None:
        assert client.delete("/api/areas/99999").status_code == 404


def _attach_camera(api_engine, area_id: int, name: str) -> None:
    """Insert the row directly, the way the other camera tests do.

    `POST /api/cameras` now runs a REAL probe (SAC-68), so a made-up `rtsp://x/1` is
    correctly refused — which is the endpoint working, not a problem to route around. What
    is under test here is the delete guard, so the camera is put in place the same way
    `test_per_camera_detector.py` does it.
    """
    import sqlalchemy as sa

    from app.core.db import make_session_factory
    from app.models import Camera

    with make_session_factory(api_engine)() as db:
        db.add(Camera(name=name, area_id=area_id, stream_url="rtsp://cam/1", status="OK"))
        db.commit()
        assert db.execute(sa.select(sa.func.count()).select_from(Camera)).scalar_one() >= 1


class TestALoadingPointSomethingPointsAt:
    def test_a_camera_on_it_refuses_with_409_naming_the_camera(self, client, api_engine) -> None:
        """Not a 500 with a constraint name. `cameras.area_id` is NOT NULL with no
        ON DELETE, so the database refuses either way — the difference is whether the
        operator is told the next step."""
        area_id = _area(client, "Has a camera")
        _attach_camera(api_engine, area_id, "Dock cam")

        response = client.delete(f"/api/areas/{area_id}")

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert "Dock cam" in detail, detail
        assert "Move or remove" in detail

    def test_the_point_is_still_there_after_a_refusal(self, client, api_engine) -> None:
        """A refusal that had already half-deleted the row would be worse than a 500."""
        area_id = _area(client, "Survives refusal")
        _attach_camera(api_engine, area_id, "Cam")
        client.delete(f"/api/areas/{area_id}")

        assert any(a["id"] == area_id for a in client.get("/api/areas").json())
