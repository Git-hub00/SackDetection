"""What a browser actually receives — FS-602, FS-604, FS-305.

Separate from `test_alert_surface.py` because that file owns a function-scoped
`fresh_migrated_engine`, which DROPS the schema, and `conftest`'s `client` holds a
module-scoped one over the same database. One module cannot have both without the
teardown of one erasing the other's fixture mid-run.

These are the layer the last message was lost in. `docs/failure-messages.md` opens on it:
the SAC-81 sentence "was correct in `sources.py` and was destroyed one layer up in
`client.ts`, so a message judged by reading the code is not audited". The router, the
serialiser and the component each get a chance to lose a sentence, so each is asked
directly what it hands over.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.models import Alert, Camera, LoadingArea, SessionRow
from app.services import count_integrity

pytestmark = pytest.mark.postgres

TS = datetime(2026, 8, 14, 10, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_alerts_from_the_last_test(client: Any) -> Any:
    """An empty alerts table before each test.

    `conftest`'s `client` holds a MODULE-scoped engine, so rows survive between tests here.
    Two of these tests assert on a whole LIST — which is the assertion that matters, because
    a filter that happens to be right about one row and wrong about the rest passes any
    membership check — and a list assertion cannot be made against a table the previous test
    left rows in.

    Only `alerts` is emptied. The sessions and cameras each test seeds carry generated names
    and are referenced by id, so they cost nothing by staying; deleting them would mean
    knowing every foreign key that points at them, which is a second copy of the schema in a
    fixture.
    """
    import sqlalchemy as sa

    with client.factory() as db:
        db.execute(sa.text("DELETE FROM alerts"))
        db.commit()
    return client


def _seed(factory: Any) -> tuple[int, int]:
    """One camera and one finished load. Returns (camera_id, session_id)."""
    with factory() as db:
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
        db.flush()
        row = SessionRow(
            type="LIVE",
            area_id=area.id,
            vehicle_label="Vehicle 1",
            status="COMPLETED",
            loaded_count=9,
            removed_count=0,
            started_at=TS - timedelta(minutes=30),
            finalized_at=TS,
            notes=[],
        )
        db.add(row)
        db.commit()
        return int(camera.id), int(row.id)


def _lost_count(factory: Any, session_id: int, camera_id: int) -> int:
    """The alert row a failed count write leaves, exactly as `EventCommitter` writes it."""
    with factory() as db:
        row = Alert(
            session_id=session_id,
            camera_id=camera_id,
            code="SYSTEM",
            severity="red",
            message="Event write failed — count unchanged: connection reset by peer",
            started_at=TS,
            ended_at=TS,
            extra={
                "fault": count_integrity.COUNT_WRITE_FAULT,
                "event_type": "LOAD",
                "track_id": 4,
            },
        )
        db.add(row)
        db.commit()
        return int(row.id)


class TestTheLoadsPayloadCarriesTheSentence:
    def test_the_detail_endpoint_says_the_total_may_be_short(self, client: Any) -> None:
        camera_id, session_id = _seed(client.factory)
        _lost_count(client.factory, session_id, camera_id)

        body = client.get(f"/api/sessions/{session_id}").json()
        assert body["count_integrity"] is not None
        assert "could not be saved" in body["count_integrity"]
        # The driver's own words stay on the alert row, where a log reader wants them, and
        # off the sentence a mill reads.
        assert "connection reset" not in body["count_integrity"]
        assert "connection reset" in body["alerts"][0]["message"]

    def test_the_list_endpoint_carries_it_too(self, client: Any) -> None:
        """The gap `Caveats.tsx` names, closed.

        `notes` is detail-only, so a row in the loads table cannot know why a figure is
        odd. Somebody scanning yesterday's loads for the one that disagrees with the
        weighbridge is exactly who needs this on the list payload.
        """
        camera_id, session_id = _seed(client.factory)
        _lost_count(client.factory, session_id, camera_id)

        rows = client.get("/api/sessions").json()["items"]
        row = next(item for item in rows if item["id"] == session_id)
        assert row["count_integrity"] is not None

    def test_the_two_endpoints_say_the_same_thing(self, client: Any) -> None:
        """One derivation, called twice. Two would eventually disagree."""
        camera_id, session_id = _seed(client.factory)
        _lost_count(client.factory, session_id, camera_id)

        detail = client.get(f"/api/sessions/{session_id}").json()["count_integrity"]
        rows = client.get("/api/sessions").json()["items"]
        listed = next(item for item in rows if item["id"] == session_id)["count_integrity"]
        assert detail == listed

    def test_a_clean_load_is_null_on_both(self, client: Any) -> None:
        """A clean run stays clean. The test that fails if the mark goes on every load."""
        _, session_id = _seed(client.factory)

        assert client.get(f"/api/sessions/{session_id}").json()["count_integrity"] is None
        rows = client.get("/api/sessions").json()["items"]
        row = next(item for item in rows if item["id"] == session_id)
        assert row["count_integrity"] is None

    def test_the_sentence_lands_on_the_load_that_lost_the_count(self, client: Any) -> None:
        """MY-12. Each sentence is filed against ITS OWN load, over a page of several.

        A mutation writing every sentence against `session_ids[0]` survived the whole suite,
        because every test of this endpoint had exactly one load on the page — so "the load
        that lost the count" and "the first load on the page" were the same row and nothing
        could tell them apart. On a real History page they are not: the mutation puts
        *"check it against the weighbridge"* on a clean load and takes it off the short one,
        which is both halves of the failure this work exists to close, at once.

        The short load is deliberately NOT first. The endpoint orders `started_at DESC`, so
        the clean load is given the later time and the order is asserted rather than assumed
        — a test that let the two coincide again would go quietly vacuous.
        """
        camera_id, short_id = _seed(client.factory)
        _, clean_id = _seed(client.factory)
        with client.factory() as db:
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == short_id)
                .values(started_at=TS + timedelta(days=9))
            )
            db.execute(
                sa.update(SessionRow)
                .where(SessionRow.id == clean_id)
                .values(started_at=TS + timedelta(days=10))
            )
            db.commit()
        _lost_count(client.factory, short_id, camera_id)

        items = client.get("/api/sessions").json()["items"]
        ids = [item["id"] for item in items]
        assert ids[0] == clean_id, "the clean load is first, or this test proves nothing"
        assert ids[1] == short_id

        by_id = {item["id"]: item["count_integrity"] for item in items}
        assert by_id[short_id] is not None, "the load that lost the count says so"
        assert by_id[clean_id] is None, "and the load that did not, does not"

    def test_an_uncertainty_on_the_load_leaves_it_null(self, client: Any) -> None:
        """A flagged crossing is not a lost count, on the wire as well as in the service."""
        camera_id, session_id = _seed(client.factory)
        with client.factory() as db:
            db.add(
                Alert(
                    session_id=session_id,
                    camera_id=camera_id,
                    code="UNCERTAIN_CROSSING",
                    severity="orange",
                    message="a sack going onto the truck could not be judged with confidence",
                    started_at=TS,
                    ended_at=TS,
                )
            )
            db.commit()

        body = client.get(f"/api/sessions/{session_id}").json()
        assert body["alert_count"] == 1, "the flag is on the record"
        assert body["count_integrity"] is None, "and it is not a claim the total is short"


class TestTheAlertsEndpointAnswersTwoDifferentQuestions:
    def test_active_is_not_unreviewed(self, client: Any) -> None:
        """The FS-602 strip and the FS-604 queue must not be able to answer for each other.

        Three rows spanning the cases: a condition still open, a condition that ended and
        nobody read, and a condition still open that somebody ticked. Each list is asserted
        as a SET, so a filter that happened to be right for one row cannot pass.
        """
        camera_id, session_id = _seed(client.factory)
        lost = _lost_count(client.factory, session_id, camera_id)
        with client.factory() as db:
            open_unread = Alert(
                camera_id=camera_id,
                code="CAMERA_OFFLINE",
                severity="red",
                message="nothing since 06:31",
                started_at=TS,
            )
            open_read = Alert(
                camera_id=camera_id,
                code="POOR_VIEW",
                severity="orange",
                message="the view is obstructed",
                started_at=TS,
                reviewed_at=TS,
            )
            db.add_all([open_unread, open_read])
            db.commit()
            open_unread_id, open_read_id = int(open_unread.id), int(open_read.id)

        active = {row["id"] for row in client.get("/api/alerts", params={"active": True}).json()}
        queue = {row["id"] for row in client.get("/api/alerts", params={"unreviewed": True}).json()}

        # Still happening: both open conditions, including the one already read.
        assert active == {open_unread_id, open_read_id}
        # Nobody has looked: the lost count and the unread outage, not the ticked one.
        assert queue == {lost, open_unread_id}
        # And the fact that made row 2j invisible to a banner: the lost count is in the
        # queue and can never be on the strip.
        assert lost not in active

    def test_reviewing_takes_a_row_out_of_the_queue_and_not_off_the_strip(
        self, client: Any
    ) -> None:
        camera_id, _ = _seed(client.factory)
        with client.factory() as db:
            row = Alert(
                camera_id=camera_id,
                code="CAMERA_OFFLINE",
                severity="red",
                message="nothing since 06:31",
                started_at=TS,
            )
            db.add(row)
            db.commit()
            alert_id = int(row.id)

        assert client.post(f"/api/alerts/{alert_id}/review").status_code == 200

        queue = {r["id"] for r in client.get("/api/alerts", params={"unreviewed": True}).json()}
        active = {r["id"] for r in client.get("/api/alerts", params={"active": True}).json()}
        assert alert_id not in queue, "FS-604: it is out of the queue"
        assert alert_id in active, "FS-602: and the camera is still down, so the banner stays"

    def test_the_catalogue_heading_is_on_the_wire(self, client: Any) -> None:
        """The words the strip renders verbatim. Without this the banner is blank.

        Asked of the endpoint rather than the schema, because a `response_model` that
        dropped the field is exactly the layer this suite exists to check.
        """
        camera_id, _ = _seed(client.factory)
        with client.factory() as db:
            db.add(
                Alert(
                    camera_id=camera_id,
                    code="CAMERA_OFFLINE",
                    severity="red",
                    message="nothing since 06:31",
                    started_at=TS,
                )
            )
            db.commit()

        row = client.get("/api/alerts", params={"active": True}).json()[0]
        assert row["banner"] == "Camera Offline — Sack Count May Be Incomplete"
        assert row["severity"] == "red"

    def test_the_lost_count_row_names_which_count_it_was(self, client: Any) -> None:
        """`extra` reaches the reviewer. The event never landed, so this row is all there is."""
        camera_id, session_id = _seed(client.factory)
        _lost_count(client.factory, session_id, camera_id)

        row = client.get("/api/alerts", params={"unreviewed": True}).json()[0]
        assert row["extra"]["event_type"] == "LOAD"
        assert row["extra"]["track_id"] == 4
        assert row["banner"] == "System error — counts may be affected"
        # The catalogue heading is true of all three faults SYSTEM covers and is therefore
        # weaker than this row's own fact. The row's message is where the fault is named.
        assert "count unchanged" in row["message"]

    def test_reviewing_announces_itself_so_other_dashboards_stop_counting_it(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """`open_alert` and `close_alert` publish; this did not.

        So the FS-604 badge went stale on every OTHER open dashboard the moment somebody
        ticked a row, until its next poll. Measured in a browser on this build before the
        publish existed: the rail read 3 over a list of 2.

        `event: "reviewed"` and not `closed`, because they are different facts — a camera
        somebody has ticked is still offline, and a client that treated this as the
        condition ending would drop a banner that is still true.
        """
        camera_id, _ = _seed(client.factory)
        with client.factory() as db:
            row = Alert(
                camera_id=camera_id,
                code="CAMERA_OFFLINE",
                severity="red",
                message="nothing since 06:31",
                started_at=TS,
            )
            db.add(row)
            db.commit()
            alert_id = int(row.id)

        published: list[tuple[str, str]] = []

        class Spy:
            def publish(self, channel: str, message: bytes | str) -> object:
                published.append(
                    (channel, message if isinstance(message, str) else message.decode())
                )
                return 1

        import app.core.redisbus as redisbus

        monkeypatch.setattr(redisbus, "make_redis", lambda _url: Spy())

        assert client.post(f"/api/alerts/{alert_id}/review").status_code == 200

        assert [channel for channel, _ in published] == ["ws:alerts"]
        payload = json.loads(published[0][1])
        assert payload["t"] == "alert"
        assert payload["event"] == "reviewed"
        assert payload["id"] == alert_id

    def test_reviewing_twice_announces_once(self, client: Any, monkeypatch: Any) -> None:
        """The stamp is idempotent, so the announcement has to be too.

        A second POST that re-published would make every dashboard refetch for a change
        that did not happen — cheap here, and the shape of a loop somewhere else.
        """
        camera_id, _ = _seed(client.factory)
        with client.factory() as db:
            row = Alert(
                camera_id=camera_id,
                code="CAMERA_OFFLINE",
                severity="red",
                message="nothing since 06:31",
                started_at=TS,
            )
            db.add(row)
            db.commit()
            alert_id = int(row.id)

        sent: list[str] = []

        class Spy:
            def publish(self, channel: str, message: bytes | str) -> object:
                sent.append(channel)
                return 1

        import app.core.redisbus as redisbus

        monkeypatch.setattr(redisbus, "make_redis", lambda _url: Spy())
        client.post(f"/api/alerts/{alert_id}/review")
        client.post(f"/api/alerts/{alert_id}/review")
        assert sent == ["ws:alerts"]

    def test_a_dead_redis_does_not_refuse_the_review(self, client: Any, monkeypatch: Any) -> None:
        """The stamp is durable and every client polls; this is promptness, not correctness.

        An operator ticking an alert must not get a 500 because Redis blinked — the same
        rule `_announce_assignment` states about End Loading.
        """
        camera_id, _ = _seed(client.factory)
        with client.factory() as db:
            row = Alert(
                camera_id=camera_id,
                code="CAMERA_OFFLINE",
                severity="red",
                message="nothing since 06:31",
                started_at=TS,
            )
            db.add(row)
            db.commit()
            alert_id = int(row.id)

        import app.core.redisbus as redisbus

        def explode(_url: str) -> Any:
            raise ConnectionError("redis is not answering")

        monkeypatch.setattr(redisbus, "make_redis", explode)

        assert client.post(f"/api/alerts/{alert_id}/review").status_code == 200
        queue = {r["id"] for r in client.get("/api/alerts", params={"unreviewed": True}).json()}
        assert alert_id not in queue, "the stamp landed regardless"

    def test_the_queue_can_be_filtered_the_four_ways_fs604_names(self, client: Any) -> None:
        """Session, camera and type on the server; date is applied by the screen.

        FS-604 names four filters. Three are query parameters and the fourth is not, which
        is stated here rather than left for somebody to discover: the review screen filters
        the fetched page by day in the browser, the way the Loads screen does, and prints
        how many rows that page holds so "no match here" cannot read as "no such alert".
        """
        camera_id, session_id = _seed(client.factory)
        lost = _lost_count(client.factory, session_id, camera_id)

        by_session = client.get("/api/alerts", params={"session_id": session_id}).json()
        by_camera = client.get("/api/alerts", params={"camera_id": camera_id}).json()
        by_code = client.get("/api/alerts", params={"code": "SYSTEM"}).json()
        for rows in (by_session, by_camera, by_code):
            assert [row["id"] for row in rows] == [lost]
        assert client.get("/api/alerts", params={"code": "POOR_VIEW"}).json() == []
