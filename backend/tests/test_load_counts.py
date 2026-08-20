"""SAC-67 · FS-506, FS-505 — what a load's count is, held to what the DATABASE holds.

FS-506 is the ranking, and the last of the four properties below is the one that keeps its
two renderings honest. FS-505 is the per-camera tally the ranking reads: the second property
is that id's same-transaction rule, proved in the negative as well as the positive.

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
    # And the SENTENCE, which is documented as shown verbatim on every surface. It said
    # "Using the higher: a camera misses a sack, it does not invent one" beside a count of
    # 14 that came from neither camera — a compliant screen printed a claim about its own
    # figure that was false. The gap is still reported; only the clause about which figure
    # the load uses changes.
    note = payload["consolidated"]["note"]
    assert note == (
        "3 apart. This load's count is a correction entered by hand, so neither "
        "camera's figure is being used."
    )
    assert "Using the higher" not in note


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


def test_the_archive_manifest_reports_the_same_count_as_the_screen(
    client: Any, factory: Any, tmp_path: Any
) -> None:
    """The downloadable evidence behind a disputed count must not contradict the page it
    was downloaded from.

    `session.json` reported `sessions.net_count` alone, which on a two-camera load is the
    SUM of both cameras' events — so a zip taken from a load displaying 12 stated 21, with
    no per-camera breakdown to explain the difference and no correction field. An archive
    that outlives the dashboard and disagrees with it is worse than no archive: it is the
    artefact somebody takes into the argument.
    """
    import json
    import zipfile
    from io import BytesIO

    from app.services.session_archive import build_session_zip

    with factory() as db:
        area_id = _area(db)
        high, low = _camera(db, area_id, "Over the bed"), _camera(db, area_id, "Side view")
        session_id = _session(db, area_id)

    _commit(factory, session_id, high, 12)
    _commit(factory, session_id, low, 9)

    with factory() as db:
        payload, _videos, _raw = build_session_zip(db, session_id, media_root=tmp_path)
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        manifest = json.loads(zf.read(f"session-{session_id:06d}/session.json"))
    counts = manifest["counts"]

    on_screen = client.get(f"/api/sessions/{session_id}").json()
    assert counts["count"] == on_screen["final_count"] == 12
    assert counts["count_from"] == "cameras"
    # `net` stays, because `events.csv` adds up to it and the two must remain readable
    # against each other — but it is no longer the figure a reader would quote.
    assert counts["net"] == 21
    # `camera_id` included: "which camera counted these 47" is the question the breakdown
    # exists to answer, and a name alone cannot answer it after a camera is renamed.
    assert [
        (row["camera_id"], row["camera_name"], row["net"], row["is_highest"])
        for row in counts["per_camera"]
    ] == [
        (high, "Over the bed", 12, True),
        (low, "Side view", 9, False),
    ]
    assert counts["consolidated"]["gap"] == 3
    assert counts["consolidated"]["note"] == on_screen["consolidated"]["note"], (
        "one wording, so the zip and the screen cannot describe one disagreement two ways"
    )


def test_a_corrected_loads_archive_reports_the_correction_as_the_count(
    client: Any, factory: Any, tmp_path: Any
) -> None:
    """FS-1001. And it says so in `count_from`, so a reader does not have to infer which
    rule produced the figure from whether the other fields happen to agree."""
    import json
    import zipfile
    from io import BytesIO

    from app.services.session_archive import build_session_zip

    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "The only one")
        session_id = _session(db, area_id)

    _commit(factory, session_id, camera_id, 6)
    client.post(f"/api/sessions/{session_id}/end")
    client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 8})

    with factory() as db:
        payload, _videos, _raw = build_session_zip(db, session_id, media_root=tmp_path)
    with zipfile.ZipFile(BytesIO(payload)) as zf:
        counts = json.loads(zf.read(f"session-{session_id:06d}/session.json"))["counts"]

    assert counts["count"] == 8
    assert counts["count_from"] == "correction"
    assert counts["corrected"] == 8
    assert counts["net"] == 6, "what the camera saw is still in the record"


def test_the_correction_records_the_figure_the_operator_was_shown(
    client: Any, factory: Any
) -> None:
    """FS-1001's audit trail says what was changed and from what.

    `original_net` was `sessions.net_count`, so correcting a two-camera load displaying 12
    recorded an "original" of 21 — a number no screen had ever printed — into the one row
    whose entire purpose is to be quoted later.
    """
    with factory() as db:
        area_id = _area(db)
        high, low = _camera(db, area_id, "Cam one"), _camera(db, area_id, "Cam two")
        session_id = _session(db, area_id)

    _commit(factory, session_id, high, 12)
    _commit(factory, session_id, low, 9)
    shown = client.get(f"/api/sessions/{session_id}").json()["final_count"]
    client.post(f"/api/sessions/{session_id}/end")
    client.post(f"/api/sessions/{session_id}/corrections", json={"corrected_net": 15})

    with factory() as db:
        stored = db.execute(
            sa.text("SELECT original_net, corrected_net FROM corrections WHERE session_id = :sid"),
            {"sid": session_id},
        ).one()
    assert (stored[0], stored[1]) == (shown, 15)
    assert stored[0] == 12, "the figure on the screen, not the sum of both cameras' events"


def test_finishing_a_load_reports_the_count_it_finished_with(client: Any, factory: Any) -> None:
    """Contract non-negotiable #1: a figure never renders as 0 when it is not 0.

    `POST /api/sessions/{id}/end` built its reply from the bare row, so a load that had
    just counted 12 was reported finished with `final_count: 0` while `GET` on the same
    load said 12. Zero is the one default that reads as a real count.
    """
    with factory() as db:
        area_id = _area(db)
        high, low = _camera(db, area_id, "Cam one"), _camera(db, area_id, "Cam two")
        session_id = _session(db, area_id)

    _commit(factory, session_id, high, 12)
    _commit(factory, session_id, low, 9)

    finished = client.post(f"/api/sessions/{session_id}/end")
    assert finished.status_code == 200, finished.text
    assert finished.json()["final_count"] == 12
    # The same load, read three ways, reports one number.
    assert client.get(f"/api/sessions/{session_id}").json()["final_count"] == 12
    listed = client.get("/api/sessions", params={"area_id": area_id}).json()["items"]
    assert [item["final_count"] for item in listed] == [12]


def test_a_load_started_by_hand_reports_a_count_of_zero_because_it_has_counted_nothing(
    client: Any, factory: Any
) -> None:
    """The other side of the same coin, and the reason the field is required rather than
    defaulted: a brand-new load really has counted nothing, and it must be able to say 0
    honestly — which is only meaningful once 0 can no longer arrive by omission."""
    with factory() as db:
        area_id = _area(db)
    started = client.post("/api/sessions/start", json={"area_id": area_id})
    assert started.status_code == 201, started.text
    assert started.json()["final_count"] == 0
    with factory() as db:
        assert int(db.get(SessionRow, started.json()["id"]).net_count) == 0


def test_a_summary_cannot_be_built_without_resolving_the_count(factory: Any) -> None:
    """`final_count` is REQUIRED, and that is a structural guard rather than a behaviour.

    No test can catch "a handler somebody writes next month forgets to set the count" — so
    what is pinned here is the property that makes forgetting impossible: validating a bare
    session row raises instead of quietly producing a payload that says a truck was loaded
    with nothing. With `= 0` restored, the call below succeeds and reports 0 for a load that
    counted 6, which is exactly how `POST /api/sessions/{id}/end` came to do it.

    Zero is the one default that reads as a real count. `alert_count` may default to 0
    because an absent alert count really is none; a sack count may not.
    """
    from pydantic import ValidationError

    from app.schemas.api import SessionSummary

    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id, "Chute A")
        session_id = _session(db, area_id)
    _commit(factory, session_id, camera_id, 6)

    assert SessionSummary.model_fields["final_count"].is_required(), (
        "a default here is a licence to omit the load's count"
    )
    with factory() as db:
        row = db.get(SessionRow, session_id)
        with pytest.raises(ValidationError, match="final_count"):
            SessionSummary.model_validate(row)


def test_each_camera_reports_its_own_put_on_and_taken_off(
    client: Any, factory: Any, tmp_path: Any
) -> None:
    """The figures a load page needs to say "N put on, M taken off" honestly.

    Built as the case that exposed the fault: two cameras counting 40 and 37 with **nothing
    taken off**, so the session columns read loaded 77, removed 0 — and a screen printing
    those under a headline of 40 says "77 put on, 0 taken off" and, in its detail line,
    "Counted 77 / Final count 40". Both are true about the columns and both assert that 37
    sacks came back off a truck nothing came off.

    So the assertions here are on the MEANING, not just the presence: every per-camera row
    is checked against the events that camera committed, the winner's figures are checked
    against what the headline claims, and the session sums are checked to still be the sums —
    because repurposing those columns is what caused SAC-62.
    """
    with factory() as db:
        area_id = _area(db)
        high, low = _camera(db, area_id, "Over the bed"), _camera(db, area_id, "Side view")
        session_id = _session(db, area_id)

    _commit(factory, session_id, high, 40)
    _commit(factory, session_id, low, 37)

    # The stored rows first. Nothing was taken off, on either camera.
    assert _tallies(factory, session_id) == {high: (40, 0, 40), low: (37, 0, 37)}
    # And the session columns are still the sum of both cameras' events, unchanged.
    assert _session_counters(factory, session_id) == (77, 0, 77)

    payload = client.get(f"/api/sessions/{session_id}").json()
    assert payload["final_count"] == 40
    rows = payload["per_camera"]
    assert [
        (r["camera_id"], r["loaded_count"], r["removed_count"], r["net_count"]) for r in rows
    ] == [
        (high, 40, 0, 40),
        (low, 37, 0, 37),
    ]
    winner = next(row for row in rows if row["is_highest"])
    assert winner["loaded_count"] == payload["final_count"], (
        "the winner's own put-on is the headline; the session's 77 is not"
    )
    assert winner["removed_count"] == 0, "nothing came off this truck, and the page must say so"
    assert payload["loaded_count"] == 77, "the session column keeps its own meaning"

    # And the same three figures per camera in the downloadable evidence.
    import json
    import zipfile
    from io import BytesIO

    from app.services.session_archive import build_session_zip

    with factory() as db:
        zip_bytes, _videos, _raw = build_session_zip(db, session_id, media_root=tmp_path)
    with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
        counts = json.loads(zf.read(f"session-{session_id:06d}/session.json"))["counts"]
    assert [
        (r["camera_id"], r["loaded"], r["removed"], r["net"]) for r in counts["per_camera"]
    ] == [
        (high, 40, 0, 40),
        (low, 37, 0, 37),
    ]


def test_a_cameras_own_taken_off_is_its_own_and_not_the_loads(client: Any, factory: Any) -> None:
    """Sacks really coming off, seen by one camera and missed by the other.

    Distinguishes "this camera's removed_count" from any session figure and from any
    constant: a reader that returned the session's `removed_count` would report 2 for both
    cameras, and one that returned 0 would pass the test above while hiding a real removal.
    """
    with factory() as db:
        area_id = _area(db)
        sharp, dull = _camera(db, area_id, "Sharp"), _camera(db, area_id, "Dull")
        session_id = _session(db, area_id)

    _commit(factory, session_id, sharp, 20)
    _commit(factory, session_id, sharp, 2, event_type="REMOVE", first_track=500)
    _commit(factory, session_id, dull, 19)

    assert _tallies(factory, session_id) == {sharp: (20, 2, 18), dull: (19, 0, 19)}
    payload = client.get(f"/api/sessions/{session_id}").json()
    # `dull` wins on NET (19 > 18) even though `sharp` saw more sacks go on — the
    # consolidation compares the net, which is the number of sacks left on the truck.
    rows = {row["camera_id"]: row for row in payload["per_camera"]}
    assert rows[sharp]["removed_count"] == 2
    assert rows[dull]["removed_count"] == 0
    assert payload["final_count"] == 19
    assert rows[dull]["is_highest"] is True and rows[sharp]["is_highest"] is False


class TestPresenceEventsOnTheLoadPage:
    """A person walking past must not make the load's own page unopenable.

    `count_events` holds LOAD and REMOVE rows for sacks, and HUMAN, VEHICLE and ANIMAL
    rows written one-per-individual by the same committer (SAC-41). `CountEventOut.type`
    is `Literal["LOAD", "REMOVE"]`, and `_session_detail` used to select every row for the
    session with no type filter — so `model_validate` raised on the first presence row and
    the whole request answered **500**.

    Measured before the filter existed: a session with two LOAD events returned 200 with
    two events; inserting a single HUMAN row turned the same request into a 500. Reachable
    by any site with people counting switched on, which is an operator-selectable feature
    the product ships and the dashboard reports as "People seen".

    The rows are inserted with raw SQL rather than through the committer, so the fixture
    cannot have been shaped by the code under test — and the counts are chosen so that
    every wrong answer is a different number: 3 sack rows against 4 presence rows, so a
    missing filter yields 7.
    """

    @staticmethod
    def _seed(client: Any, factory: Any) -> int:
        area_id = client.post("/api/areas", json={"name": f"P {uuid4().hex[:6]}"}).json()["id"]
        with factory() as db:
            session_id = int(
                db.execute(
                    sa.text(
                        "INSERT INTO sessions (type, area_id, vehicle_label, status,"
                        " loaded_count, removed_count, human_count, animal_count,"
                        " started_at, ended_at, finalized_at, notes)"
                        " VALUES ('LIVE', :area, 'Vehicle 9', 'COMPLETED', 3, 0, 3, 1,"
                        " :ts, :ts, :ts, '[]'::jsonb) RETURNING id"
                    ),
                    {"area": area_id, "ts": TS},
                ).scalar_one()
            )
            for track, kind in ((1, "LOAD"), (2, "LOAD"), (3, "LOAD")):
                db.execute(
                    sa.text(
                        "INSERT INTO count_events (session_id, camera_id, track_id,"
                        " vehicle_label, type, source, ts, confidence)"
                        " VALUES (:s, NULL, :t, 'Vehicle 9', :k, 'LIVE', :ts, 0.9)"
                    ),
                    {"s": session_id, "t": track, "k": kind, "ts": TS},
                )
            for track, kind in ((11, "HUMAN"), (12, "HUMAN"), (13, "HUMAN"), (21, "ANIMAL")):
                db.execute(
                    sa.text(
                        "INSERT INTO count_events (session_id, camera_id, track_id,"
                        " vehicle_label, type, source, ts, confidence)"
                        " VALUES (:s, NULL, :t, 'Vehicle 9', :k, 'LIVE', :ts, 0.8)"
                    ),
                    {"s": session_id, "t": track, "k": kind, "ts": TS},
                )
            db.commit()
        return session_id

    def test_the_page_still_opens_with_presence_events_in_the_log(
        self, client: Any, factory: Any
    ) -> None:
        session_id = self._seed(client, factory)
        response = client.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200, (
            "a presence row must not 500 the load page; before the type filter it did"
        )

    def test_the_sack_list_holds_only_sack_events(self, client: Any, factory: Any) -> None:
        """Three, not seven. Filtering to the right rows, not merely to valid ones."""
        session_id = self._seed(client, factory)
        events = client.get(f"/api/sessions/{session_id}").json()["events"]
        assert len(events) == 3
        assert {event["type"] for event in events} == {"LOAD"}

    def test_the_presence_figures_are_still_reported(self, client: Any, factory: Any) -> None:
        """Filtered out of the list, not out of the product — the counts still stand.

        This is the assertion that makes the filter a filter rather than a deletion: the
        page must still say three people and one animal were seen.
        """
        session_id = self._seed(client, factory)
        payload = client.get(f"/api/sessions/{session_id}").json()
        assert (payload["human_count"], payload["animal_count"]) == (3, 1)
        assert payload["final_count"] == 3, "the sack count is unaffected by presence rows"

    def test_a_removal_stays_in_the_list_beside_the_loads(self, client: Any, factory: Any) -> None:
        """REMOVE is a sack event, and dropping it would empty the sheet's taken-off rows.

        Added because narrowing the filter to `type == "LOAD"` passed 165 tests: the three
        cases above all use LOAD-only sack rows, so they cannot tell "sack events" from
        "loading events". A sack lifted back off the truck would have disappeared from the
        per-sack list and from the count sheet built off it, while the header kept saying
        one was taken off — a load whose own evidence contradicts its own total.
        """
        area_id = client.post("/api/areas", json={"name": f"P {uuid4().hex[:6]}"}).json()["id"]
        with factory() as db:
            session_id = int(
                db.execute(
                    sa.text(
                        "INSERT INTO sessions (type, area_id, vehicle_label, status,"
                        " loaded_count, removed_count, human_count, started_at, ended_at,"
                        " finalized_at, notes)"
                        " VALUES ('LIVE', :area, 'Vehicle 9', 'COMPLETED', 2, 1, 1,"
                        " :ts, :ts, :ts, '[]'::jsonb) RETURNING id"
                    ),
                    {"area": area_id, "ts": TS},
                ).scalar_one()
            )
            for track, kind in ((41, "LOAD"), (42, "LOAD"), (43, "REMOVE"), (44, "HUMAN")):
                db.execute(
                    sa.text(
                        "INSERT INTO count_events (session_id, camera_id, track_id,"
                        " vehicle_label, type, source, ts, confidence)"
                        " VALUES (:s, NULL, :t, 'Vehicle 9', :k, 'LIVE', :ts, 0.9)"
                    ),
                    {"s": session_id, "t": track, "k": kind, "ts": TS},
                )
            db.commit()
        events = client.get(f"/api/sessions/{session_id}").json()["events"]
        # Three sack rows of four, and both sack types present — not two, and not four.
        assert len(events) == 3
        assert sorted(event["type"] for event in events) == ["LOAD", "LOAD", "REMOVE"]

    def test_every_presence_type_is_excluded_not_just_the_first(
        self, client: Any, factory: Any
    ) -> None:
        """HUMAN, VEHICLE and ANIMAL — a filter naming only one would pass the others."""
        area_id = client.post("/api/areas", json={"name": f"P {uuid4().hex[:6]}"}).json()["id"]
        with factory() as db:
            session_id = int(
                db.execute(
                    sa.text(
                        "INSERT INTO sessions (type, area_id, vehicle_label, status,"
                        " loaded_count, removed_count, started_at, ended_at, finalized_at,"
                        " notes)"
                        " VALUES ('LIVE', :area, 'Vehicle 9', 'COMPLETED', 0, 0,"
                        " :ts, :ts, :ts, '[]'::jsonb) RETURNING id"
                    ),
                    {"area": area_id, "ts": TS},
                ).scalar_one()
            )
            for track, kind in ((31, "HUMAN"), (32, "VEHICLE"), (33, "ANIMAL")):
                db.execute(
                    sa.text(
                        "INSERT INTO count_events (session_id, camera_id, track_id,"
                        " vehicle_label, type, source, ts, confidence)"
                        " VALUES (:s, NULL, :t, 'Vehicle 9', :k, 'LIVE', :ts, 0.7)"
                    ),
                    {"s": session_id, "t": track, "k": kind, "ts": TS},
                )
            db.commit()
        response = client.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200
        assert response.json()["events"] == []
