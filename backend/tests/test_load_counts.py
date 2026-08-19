"""SAC-67 — what a load's count is, held to what the DATABASE holds.

Every assertion here reads a stored row back. Nothing asserts on a response echoing its
own input, on a mock having been called, or on `CommitResult.status` — the committer's own
report of what it did. SAC-62 shipped with 1,349 tests passing while every uploaded video
counted zero, because the tests asked the pipeline whether it had counted and believed the
answer. So where a count is committed here, the commit's return value is at most a guard
and the assertion is always on `session_camera_counts`, `sessions` or an HTTP payload
built from them.

The four properties this file exists to defend:

* **The fallback.** A load with no per-camera rows reports EXACTLY the number it always
  reported. Proved against a session inserted with raw SQL naming only the columns that
  existed before SAC-65 — a row this build did not write and cannot have shaped to agree
  with itself.
* **The per-camera write is in the SAME transaction as the count.** Proved in the negative
  as well as the positive: a refused commit and a suppressed duplicate must leave the
  tally exactly where it was, which is only possible if it shares the transaction.
* **The highest tally wins, and the disagreement stays readable.** A correction still
  outranks it, and one camera is never reported as an agreement.
* **The two renderings of the rule agree.** `resolve_load_count` (Python) and
  `final_count_sql` (SQL) are driven over the same rows and compared, because the history
  filter uses the second and every screen uses the first.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.models import Camera, CountEvent, LoadingArea, SessionCameraCount, SessionRow
from app.services.counts import (
    SACK_EVENT_COLUMN,
    CameraTally,
    final_count_sql,
    resolve_load_count,
)
from app.services.events import (
    COUNTER_COLUMN,
    EventCommitter,
    EventDraft,
    restore_counters_from_events,
)

pytestmark = pytest.mark.postgres

TS = datetime(2026, 8, 19, 9, 30, tzinfo=UTC)


class _Publisher:
    """A publisher that records nothing anybody asserts on.

    Present because `EventCommitter` needs one, deliberately never inspected: what it was
    asked to publish is the committer's account of itself, and this file only believes the
    database.
    """

    def publish(self, channel: str, message: bytes | str) -> object:
        return 1


@pytest.fixture()
def factory(client: Any) -> Any:
    """A session factory over the same database the HTTP client uses.

    The `client` fixture is what migrates and wipes the schema, so taking the factory
    from it is what stops a count committed here from landing in a different database than
    the one the endpoint under test reads.
    """
    return client.factory


def _area(db: Any, note: str | None = None) -> int:
    area = LoadingArea(name=f"Bay {uuid4().hex[:8]}", note=note)
    db.add(area)
    db.commit()
    return int(area.id)


def _camera(db: Any, area_id: int, name: str, *, counts_sacks: bool = True) -> int:
    camera = Camera(
        name=name,
        area_id=area_id,
        stream_url=f"rtsp://fixture/{uuid4().hex[:6]}",
        status="OK",
        counts_sacks=counts_sacks,
    )
    db.add(camera)
    db.commit()
    return int(camera.id)


def _session(db: Any, area_id: int | None, *, status: str = "ACTIVE") -> int:
    row = SessionRow(
        type="LIVE",
        area_id=area_id,
        vehicle_label="Vehicle 1",
        status=status,
        started_at=TS,
        notes=[],
    )
    db.add(row)
    db.commit()
    return int(row.id)


def _commit(
    factory: Any,
    session_id: int,
    camera_id: int | None,
    count: int,
    *,
    event_type: str = "LOAD",
    first_track: int = 1,
    ts: datetime = TS,
) -> int:
    """Ask for `count` events and return how many were asked for.

    The return value is what was REQUESTED, never what the committer said it did. A test
    compares it against the stored row, so a commit that silently failed shows up as a
    number that does not match rather than as a passing assertion about a status field.
    """
    committer = EventCommitter(factory, _Publisher())
    for offset in range(count):
        committer.commit(
            EventDraft(
                session_id=session_id,
                camera_id=camera_id,
                track_id=first_track + offset,
                vehicle_label="Vehicle 1",
                type=event_type,  # type: ignore[arg-type]
                ts=ts,
                confidence=0.9,
            )
        )
    return count


def _tallies(factory: Any, session_id: int) -> dict[int, tuple[int, int, int]]:
    """The STORED per-camera rows: camera_id -> (loaded, removed, net)."""
    with factory() as db:
        rows = db.execute(
            select(
                SessionCameraCount.camera_id,
                SessionCameraCount.loaded_count,
                SessionCameraCount.removed_count,
                SessionCameraCount.net_count,
            ).where(SessionCameraCount.session_id == session_id)
        ).all()
    return {int(r[0]): (int(r[1]), int(r[2]), int(r[3])) for r in rows}


def _session_counters(factory: Any, session_id: int) -> tuple[int, int, int]:
    with factory() as db:
        row = db.execute(
            select(SessionRow.loaded_count, SessionRow.removed_count, SessionRow.net_count).where(
                SessionRow.id == session_id
            )
        ).one()
    return int(row[0]), int(row[1]), int(row[2])


def _sql_final_count(factory: Any, session_id: int) -> int:
    """`final_count_sql()` as the DATABASE evaluates it, for one load."""
    with factory() as db:
        return int(
            db.execute(select(final_count_sql()).where(SessionRow.id == session_id)).scalar_one()
        )


# ── The fallback: a load from before this build ────────────────────────────


def test_a_load_with_no_per_camera_rows_reports_exactly_what_it_always_reported(
    client: Any, factory: Any
) -> None:
    """The load-bearing case. Every load that finished before this build has NO rows in
    `session_camera_counts`, and that absence must read as "no per-camera evidence".

    The row is inserted with raw SQL naming only the columns that existed before SAC-65,
    so it is a row this build did not shape and cannot agree with by construction — which
    is the whole point: a fixture created through the new write path would have per-camera
    rows and would prove nothing about the year of history that does not.
    """
    with factory() as db:
        area_id = _area(db)
        session_id = int(
            db.execute(
                sa.text(
                    "INSERT INTO sessions (type, area_id, vehicle_label, status,"
                    " loaded_count, removed_count, started_at, ended_at, finalized_at,"
                    " notes)"
                    " VALUES ('LIVE', :area, 'Vehicle 7', 'COMPLETED', 137, 5,"
                    " :ts, :ts, :ts, '[]'::jsonb) RETURNING id"
                ),
                {"area": area_id, "ts": TS},
            ).scalar_one()
        )
        db.commit()

    assert _tallies(factory, session_id) == {}, "the old row must have no per-camera rows"

    # The number it always reported: the generated net_count, 137 - 5.
    with factory() as db:
        stored_net = int(
            db.execute(select(SessionRow.net_count).where(SessionRow.id == session_id)).scalar_one()
        )
    assert stored_net == 132

    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["net_count"] == 132
    assert payload["final_count"] == 132, "the fallback must not change a historical figure"
    assert payload["per_camera"] == []
    assert payload["consolidated"] is None
    # And the SQL rendering agrees, which is what the history filter matches on.
    assert _sql_final_count(factory, session_id) == 132


def test_the_resolution_falls_back_without_a_database_at_all() -> None:
    """The pure form of the same rule, so the fallback is provable without fixtures."""
    resolved = resolve_load_count(corrected_count=None, session_net=132, tallies=[])
    assert (resolved.count, resolved.source) == (132, "session")
    assert resolved.per_camera == ()
    assert resolved.consolidated is None


# ── The per-camera write shares the count's transaction ────────────────────


def test_a_committed_count_stores_the_cameras_own_tally(factory: Any) -> None:
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "Chute A")
        session_id = _session(db, area_id)

    asked = _commit(factory, session_id, camera_id, 7)
    _commit(factory, session_id, camera_id, 2, event_type="REMOVE", first_track=100)

    assert _tallies(factory, session_id) == {camera_id: (asked, 2, asked - 2)}
    # `net_count` is the DATABASE's subtraction, not the application's.
    assert _session_counters(factory, session_id) == (asked, 2, asked - 2)
    with factory() as db:
        stored_ts = db.execute(
            select(SessionCameraCount.last_count_at).where(
                SessionCameraCount.session_id == session_id
            )
        ).scalar_one()
    assert stored_ts == TS, "the event's own timestamp, not the moment of the write"


def test_a_count_refused_by_a_finalised_session_stores_no_tally(factory: Any) -> None:
    """SAC-50's refusal, one level down.

    If the per-camera write were a separate transaction it would land here while the
    session counter did not — a cross-check ahead of the total it is checking, on a load
    an operator has already signed off.
    """
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "Chute A")
        session_id = _session(db, area_id, status="COMPLETED")

    _commit(factory, session_id, camera_id, 3)

    assert _tallies(factory, session_id) == {}
    assert _session_counters(factory, session_id) == (0, 0, 0)


def test_a_suppressed_duplicate_does_not_move_the_tally(factory: Any) -> None:
    """FS-304. The same (session, camera, track, type) twice is one count everywhere.

    This is the positive proof that the tally is inside the transaction: the duplicate is
    rejected by the `count_events` UNIQUE at flush time, and only a shared transaction
    rolls the increment back with it.
    """
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "Chute A")
        session_id = _session(db, area_id)

    _commit(factory, session_id, camera_id, 1, first_track=42)
    _commit(factory, session_id, camera_id, 1, first_track=42)  # the same event again

    assert _tallies(factory, session_id) == {camera_id: (1, 0, 1)}
    assert _session_counters(factory, session_id) == (1, 0, 1)
    with factory() as db:
        assert (
            db.execute(
                select(sa.func.count(CountEvent.id)).where(CountEvent.session_id == session_id)
            ).scalar_one()
            == 1
        )


def test_an_upload_with_no_camera_stores_no_tally_and_still_reports_its_count(
    client: Any, factory: Any
) -> None:
    """An UPLOAD runs over a file, so no camera produced those frames (`camera_id` NULL).

    Such a load has no per-camera evidence and must fall back to its own counters — not
    report zero, which is what a reader of `session_camera_counts` alone would say about
    it.
    """
    with factory() as db:
        row = SessionRow(
            type="UPLOAD", area_id=None, vehicle_label="Upload", status="PROCESSING", notes=[]
        )
        db.add(row)
        db.commit()
        session_id = int(row.id)

    asked = _commit(factory, session_id, None, 4)

    assert _tallies(factory, session_id) == {}
    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["final_count"] == asked
    assert payload["consolidated"] is None


def test_a_presence_event_creates_no_tally(factory: Any) -> None:
    """SAC-41. A HUMAN event is not a sack movement.

    A tally row created by one would be a camera that "counted" nothing, and two of those
    would make a single-counting-camera load render a two-camera agreement — a fabricated
    cross-check.
    """
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "Chute A")
        session_id = _session(db, area_id)

    _commit(factory, session_id, camera_id, 1, event_type="HUMAN")

    assert _tallies(factory, session_id) == {}
    with factory() as db:
        assert (
            db.execute(
                select(SessionRow.human_count).where(SessionRow.id == session_id)
            ).scalar_one()
            == 1
        ), "the presence counter still moved"


def test_the_two_column_maps_cannot_drift() -> None:
    """`counts.SACK_EVENT_COLUMN` is a deliberate copy of two entries in
    `events.COUNTER_COLUMN` (importing back would be a cycle). If a rename moved one and
    not the other, the per-camera tally would freeze while the session counter climbed —
    silently, because both numbers would still look like numbers."""
    for event_type, column in SACK_EVENT_COLUMN.items():
        assert COUNTER_COLUMN[event_type] == column


# ── Two cameras: the cross-check ───────────────────────────────────────────


def test_two_cameras_resolve_to_the_higher_with_the_gap_named(client: Any, factory: Any) -> None:
    with factory() as db:
        area_id = _area(db)
        high = _camera(db, area_id, "Over the bed")
        low = _camera(db, area_id, "Side view")
        session_id = _session(db, area_id)

    high_asked = _commit(factory, session_id, high, 12, first_track=1)
    low_asked = _commit(factory, session_id, low, 9, first_track=1)

    # Stored first: two rows, each the database's own subtraction.
    assert _tallies(factory, session_id) == {high: (12, 0, 12), low: (9, 0, 9)}
    # And the session's own counters hold the SUM of both cameras' events, which is why
    # the resolution exists: 21 sacks were not put on that truck.
    assert _session_counters(factory, session_id)[2] == high_asked + low_asked

    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["final_count"] == 12
    assert [row["camera_id"] for row in payload["per_camera"]] == [high, low], "highest first"
    assert [row["is_highest"] for row in payload["per_camera"]] == [True, False]
    assert payload["per_camera"][0]["camera_name"] == "Over the bed"
    assert payload["consolidated"] == {
        "count": 12,
        "gap": 3,
        "agree": False,
        "note": "3 apart. Using the higher: a camera misses a sack, it does not invent one.",
    }
    assert _sql_final_count(factory, session_id) == 12


def test_two_cameras_that_agree_are_reported_as_agreeing(client: Any, factory: Any) -> None:
    with factory() as db:
        area_id = _area(db)
        first = _camera(db, area_id, "Cam one")
        second = _camera(db, area_id, "Cam two")
        session_id = _session(db, area_id)

    _commit(factory, session_id, first, 5)
    _commit(factory, session_id, second, 5)

    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["consolidated"]["agree"] is True
    assert payload["consolidated"]["gap"] == 0
    assert payload["consolidated"]["note"] == "Both cameras counted 5 — they agree."
    assert [row["is_highest"] for row in payload["per_camera"]] == [True, True], (
        "a tie is a tie; crowning one of them would report a one-sided comparison"
    )


def test_one_camera_is_never_reported_as_an_agreement(client: Any, factory: Any) -> None:
    """Contract §3: `consolidated` is null below two cameras — not a fabricated agreement."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "The only one")
        session_id = _session(db, area_id)

    asked = _commit(factory, session_id, camera_id, 6)

    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["consolidated"] is None
    assert len(payload["per_camera"]) == 1
    assert payload["final_count"] == asked


def test_a_correction_outranks_every_camera(client: Any, factory: Any) -> None:
    """FS-1001. And the cameras' disagreement is still reported underneath it — the
    correction settles what the load counted, it does not un-happen the gap."""
    with factory() as db:
        area_id = _area(db)
        high = _camera(db, area_id, "Over the bed")
        low = _camera(db, area_id, "Side view")
        session_id = _session(db, area_id)

    _commit(factory, session_id, high, 12)
    _commit(factory, session_id, low, 9)
    client.post(f"/api/sessions/{session_id}/end")
    client.post(
        f"/api/sessions/{session_id}/corrections",
        json={"corrected_net": 14, "reason": "counted by hand with the driver"},
    )

    with factory() as db:
        assert (
            db.execute(
                select(SessionRow.corrected_count).where(SessionRow.id == session_id)
            ).scalar_one()
            == 14
        )
    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["final_count"] == 14
    assert payload["consolidated"]["count"] == 12, "the cameras' own figure is unchanged"
    assert payload["consolidated"]["gap"] == 3
    assert _sql_final_count(factory, session_id) == 14


def test_the_history_filter_finds_a_load_by_the_figure_its_page_shows(
    client: Any, factory: Any
) -> None:
    """FS-706. The count an operator types into the filter is the count on the row.

    Before SAC-67 this load would have been findable only by 21 — the sum of both
    cameras' events, a number no screen shows and nobody would type.
    """
    with factory() as db:
        area_id = _area(db)
        high = _camera(db, area_id, "Cam one")
        low = _camera(db, area_id, "Cam two")
        session_id = _session(db, area_id)

    _commit(factory, session_id, high, 12)
    _commit(factory, session_id, low, 9)

    # Scoped to this test's own loading point: other tests in this module create loads
    # that also resolve to 12, and a filter assertion that depended on them not existing
    # would be asserting about the rest of the file rather than about the filter.
    scope = {"area_id": area_id}
    found = client.get("/api/sessions", params={**scope, "count": 12}).json()
    assert [item["id"] for item in found["items"]] == [session_id]
    assert found["items"][0]["final_count"] == 12
    assert client.get("/api/sessions", params={**scope, "count": 21}).json()["items"] == [], (
        "the sum of two cameras' events is not this load's count"
    )
    ranged = client.get("/api/sessions", params={**scope, "count_min": 12, "count_max": 12}).json()
    assert [item["id"] for item in ranged["items"]] == [session_id]


# ── The two renderings of one rule ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("corrected", "camera_nets"),
    [
        (None, []),  # the fallback
        (None, [7]),  # one camera
        (None, [12, 9]),  # a disagreement
        (None, [5, 5]),  # a tie
        (None, [4, 11, 9]),  # three, unsorted
        (17, [12, 9]),  # a correction over a disagreement
        (17, []),  # a correction with no per-camera evidence
        (0, [3]),  # a correction of zero — falsy, and still a decision
    ],
)
def test_the_sql_and_python_renderings_agree(
    factory: Any, corrected: int | None, camera_nets: list[int]
) -> None:
    """One ranking, two renderings, driven over the same rows.

    `final_count_sql` exists because the history filter cannot load every load to resolve
    it in Python. Two implementations of one rule is the fault this project keeps meeting,
    so they are pinned to each other here rather than trusted to stay in step.
    """
    with factory() as db:
        area_id = _area(db)
        session_id = _session(db, area_id)
        cameras = [_camera(db, area_id, f"Cam {index}") for index in range(len(camera_nets))]
        for camera_id, net in zip(cameras, camera_nets, strict=True):
            db.add(
                SessionCameraCount(
                    session_id=session_id, camera_id=camera_id, loaded_count=net, removed_count=0
                )
            )
        # A session net that matches NOTHING in the per-camera rows, so a rendering that
        # read the wrong column is visible rather than coincidentally right.
        db.execute(
            sa.update(SessionRow)
            .where(SessionRow.id == session_id)
            .values(loaded_count=999, corrected_count=corrected)
        )
        db.commit()

    tallies = [
        CameraTally(camera_id=camera_id, camera_name=f"Cam {camera_id}", net_count=net)
        for camera_id, net in zip(cameras, camera_nets, strict=True)
    ]
    in_python = resolve_load_count(
        corrected_count=corrected, session_net=999, tallies=tallies
    ).count
    assert in_python == _sql_final_count(factory, session_id)


# ── Recovery rebuilds the tallies from the event log ───────────────────────


def test_restoring_counters_from_events_rebuilds_the_per_camera_tallies(factory: Any) -> None:
    """FS-1101. A session row half-derived from the event log and half remembered from
    before a crash is a row nobody can tell which half of — and that applies to the
    cross-check under the totals as much as to the totals."""
    with factory() as db:
        area_id = _area(db)
        first = _camera(db, area_id, "Cam one")
        second = _camera(db, area_id, "Cam two")
        ghost = _camera(db, area_id, "Cam three")
        session_id = _session(db, area_id)

    _commit(factory, session_id, first, 6)
    _commit(factory, session_id, second, 4)

    with factory() as db:
        # Corrupt every stored figure, including a tally for a camera that never counted:
        # exactly the shape a crash mid-write leaves behind.
        db.execute(
            sa.update(SessionCameraCount)
            .where(SessionCameraCount.session_id == session_id)
            .values(loaded_count=1)
        )
        db.add(
            SessionCameraCount(
                session_id=session_id, camera_id=ghost, loaded_count=99, removed_count=0
            )
        )
        db.execute(sa.update(SessionRow).where(SessionRow.id == session_id).values(loaded_count=0))
        db.commit()

    with factory() as db:
        restore_counters_from_events(db, session_id)
        db.commit()

    assert _tallies(factory, session_id) == {first: (6, 0, 6), second: (4, 0, 4)}, (
        "rebuilt from the events, and the camera with no events left no tally behind"
    )
    assert _session_counters(factory, session_id) == (10, 0, 10)


def test_the_live_push_carries_the_loads_resolved_count(factory: Any) -> None:
    """The live card and the load's page must show one number.

    `sessions.net_count` is the count of THIS SESSION's events, so with two cameras
    committing into one load it is the sum of both — 8 for a truck that took 5. The push is
    what the dashboard's figure advances on, so it carries the resolved count too, and this
    is the only place the two can be seen to differ.
    """
    with factory() as db:
        area_id = _area(db)
        high, low = _camera(db, area_id, "Cam one"), _camera(db, area_id, "Cam two")
        session_id = _session(db, area_id)

    published: list[str] = []

    class _Recorder:
        def publish(self, channel: str, message: bytes | str) -> object:
            published.append(message if isinstance(message, str) else message.decode())
            return 1

    committer = EventCommitter(factory, _Recorder())
    for camera_id, sacks in ((high, 5), (low, 3)):
        for track in range(sacks):
            committer.commit(
                EventDraft(
                    session_id=session_id,
                    camera_id=camera_id,
                    track_id=track,
                    vehicle_label="Vehicle 1",
                    type="LOAD",
                    ts=TS,
                    confidence=0.9,
                )
            )

    # The stored rows first, so what the push is compared against is the database.
    assert _tallies(factory, session_id) == {high: (5, 0, 5), low: (3, 0, 3)}
    assert _session_counters(factory, session_id)[2] == 8

    last = json.loads(published[-1])
    assert last["net"] == 8, "the session's own events, unchanged"
    assert last["count"] == 5, "and the figure a person should be shown"


def test_the_client_and_the_factory_share_one_database(client: Any, factory: Any) -> None:
    """A guard on this file's own fixtures rather than on the product.

    Every test above writes through `factory` and reads through `client`. If those ever
    pointed at different databases the assertions would compare a row against an empty
    table and most of them would fail loudly — but `test_..._reports_exactly_what_it_...`
    would compare two absences and pass. So the shared database is asserted once, here.
    """
    with factory() as db:
        area_id = _area(db, note="Front weighbridge side")
    listed = client.get("/api/areas").json()
    assert [row["note"] for row in listed if row["id"] == area_id] == ["Front weighbridge side"]
    assert os.environ["DATABASE_URL"]
