"""SAC-66 · FS-708 — today's figures, checked by counting and then reading them back.

Every clause of FS-708's arithmetic is checked here through the endpoint: the plant-local day
boundary, a running load's sacks counting towards today while the load does not count as
finished, uploads excluded, a failed load's sacks kept, and every load contributing its
resolved figure rather than its session counters.

**The method matters more than the coverage here.** Every day figure in this file is
established by committing a known number of counts through the real `EventCommitter` and
then asking the HTTP endpoint what the day total is. Nothing inspects the aggregation's
internals, and nothing asserts that a helper returned what it was told to return. If the
endpoint summed the wrong column, filtered the wrong statuses, cached its answer, or read
`sessions.net_count` where it should have resolved the per-camera tallies, the number that
comes back over HTTP is simply not the number that was counted.

That is the shape SAC-62 needed and did not have: 1,349 tests passed while every uploaded
video counted zero, because they asked the pipeline what it had done instead of counting
and comparing.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy import select

from app.api.deps import load_settings
from app.api.routers.dashboard import _loads_over
from app.models import Camera, LoadingArea, SessionRow
from app.services.events import EventCommitter, EventDraft

pytestmark = pytest.mark.postgres


class _Publisher:
    def publish(self, channel: str, message: bytes | str) -> object:
        return 1


@pytest.fixture()
def factory(client: Any) -> Any:
    return client.factory


@pytest.fixture(autouse=True)
def _empty_yard(client: Any) -> None:
    """Start every test with no loads anywhere.

    These endpoints answer about the WHOLE mill, so they are the one kind of test that
    cannot be isolated by giving each case its own loading point: another test's truck
    still lands in "sacks today". Without this the assertions would have to be written as
    deltas, and a delta cannot express "the busiest point is null when nothing has been
    loaded" or "a week with no loads is seven zero bars" — which are two of the figures
    contract §6 is most concerned about.

    CASCADE so the count events, per-camera tallies, alerts and corrections go with the
    loads rather than being left pointing at rows that no longer exist.
    """
    with client.factory() as db:
        db.execute(
            sa.text(
                "TRUNCATE loading_areas, cameras, sessions, count_events,"
                " session_camera_counts RESTART IDENTITY CASCADE"
            )
        )
        db.commit()


@pytest.fixture()
def zone() -> ZoneInfo:
    """The plant's timezone, exactly as the endpoint resolves it.

    Read from the same settings loader rather than hard-coded to UTC: a test that assumed
    UTC would pass on this box and fail the moment `TZ` was set to the mill's own zone,
    which is the configuration the product actually ships in.
    """
    return ZoneInfo(load_settings().tz)


def _midday(zone: ZoneInfo, days_ago: int = 0) -> datetime:
    """Noon on a local calendar day — an instant that cannot drift across a day boundary
    while the test runs, whatever hour the suite is executed at."""
    today = datetime.now(zone).date()
    return datetime.combine(today - timedelta(days=days_ago), time(12, 0), tzinfo=zone)


def _area(db: Any) -> int:
    area = LoadingArea(name=f"Bay {uuid4().hex[:8]}")
    db.add(area)
    db.commit()
    return int(area.id)


def _camera(db: Any, area_id: int) -> int:
    camera = Camera(
        name=f"Cam {uuid4().hex[:6]}",
        area_id=area_id,
        stream_url=f"rtsp://fixture/{uuid4().hex[:6]}",
        status="OK",
        counts_sacks=True,
    )
    db.add(camera)
    db.commit()
    return int(camera.id)


def _load(db: Any, area_id: int, started_at: datetime, *, status: str = "ACTIVE") -> int:
    row = SessionRow(
        type="LIVE",
        area_id=area_id,
        vehicle_label="Vehicle 1",
        status=status,
        started_at=started_at,
        notes=[],
    )
    db.add(row)
    db.commit()
    return int(row.id)


def _count(
    factory: Any,
    session_id: int,
    camera_id: int | None,
    sacks: int,
    *,
    event_type: str = "LOAD",
    first_track: int = 1,
    ts: datetime | None = None,
) -> int:
    """Put `sacks` sacks on the truck through the real commit path. Returns the number
    asked for — never the committer's report of what it did."""
    committer = EventCommitter(factory, _Publisher())
    when = ts or datetime.now(UTC)
    for offset in range(sacks):
        committer.commit(
            EventDraft(
                session_id=session_id,
                camera_id=camera_id,
                track_id=first_track + offset,
                vehicle_label="Vehicle 1",
                type=event_type,  # type: ignore[arg-type]
                ts=when,
                confidence=0.9,
            )
        )
    return sacks


def _assert_span(week: list[dict[str, Any]], days: int, zone: ZoneInfo) -> None:
    """A chart of `days` bars, oldest first, ending today — checked against the literals.

    The count and the span are BOTH asserted, and the expected length is the literal 7 or 6
    rather than the endpoint's own constant. Importing `DASHBOARD_WEEK_DAYS` to check the
    length of a list built from `DASHBOARD_WEEK_DAYS` asserts nothing: mutating that
    constant from 7 to 5 left the whole file green, so the front page could silently lose
    two days of history with the suite passing. The span is what makes the length mean
    something — seven bars that stop at the day before yesterday are not last week.
    """
    today = datetime.now(zone).date()
    assert len(week) == days
    assert [bar["day"] for bar in week] == [
        (today - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)
    ]


def _finish(db: Any, session_id: int, started_at: datetime, minutes: int) -> None:
    """Close a load with a real duration, so `duration_s` — the database's own
    subtraction — has something to derive."""
    db.execute(
        sa.update(SessionRow)
        .where(SessionRow.id == session_id)
        .values(
            status="COMPLETED",
            ended_at=started_at + timedelta(minutes=minutes),
            finalized_at=started_at + timedelta(minutes=minutes),
        )
    )
    db.commit()


# ── The front page ─────────────────────────────────────────────────────────


def test_the_day_total_is_the_number_of_sacks_that_were_counted(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    with factory() as db:
        first_area, second_area = _area(db), _area(db)
        first_cam, second_cam = _camera(db, first_area), _camera(db, second_area)
        started = _midday(zone)
        first_load = _load(db, first_area, started)
        second_load = _load(db, second_area, started)

    put_on = _count(factory, first_load, first_cam, 41) + _count(
        factory, second_load, second_cam, 17
    )

    today = client.get("/api/dashboard/today").json()
    assert today["sacks_today"] == put_on
    assert today["date"] == datetime.now(zone).date().isoformat()
    assert today["week"][-1] == {"day": today["date"], "sacks": put_on}, "today is the last bar"
    _assert_span(today["week"], 7, zone)


def test_sacks_taken_off_the_truck_come_off_the_day_total(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """A REMOVE is a sack coming back off, so the day total is the net."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        load_id = _load(db, area_id, _midday(zone))

    before = client.get("/api/dashboard/today").json()["sacks_today"]
    put_on = _count(factory, load_id, camera_id, 20)
    taken_off = _count(factory, load_id, camera_id, 3, event_type="REMOVE", first_track=500)

    after = client.get("/api/dashboard/today").json()["sacks_today"]
    assert after - before == put_on - taken_off


def test_the_day_total_is_recomputed_on_every_read(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """Contract §3: never cached.

    A day total frozen at render time sitting beside a live count that has moved past it
    is the fault the prototype was built to expose, so the endpoint is read, one more sack
    is counted, and it is read again.
    """
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        load_id = _load(db, area_id, _midday(zone))

    _count(factory, load_id, camera_id, 5)
    first = client.get("/api/dashboard/today").json()
    _count(factory, load_id, camera_id, 1, first_track=900)
    second = client.get("/api/dashboard/today").json()

    assert second["sacks_today"] == first["sacks_today"] + 1
    assert second["week"][-1]["sacks"] == first["week"][-1]["sacks"] + 1


def test_a_two_camera_load_adds_its_higher_tally_and_not_the_sum(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """SAC-67 reaching the day total.

    Both cameras commit into the same session, so `sessions.net_count` holds the SUM of
    their events — 8 for a truck that took 5 sacks. A day total that summed that column
    would report 8, and the load's own page would report 5. This is the test that makes
    those the same number.
    """
    with factory() as db:
        area_id = _area(db)
        high, low = _camera(db, area_id), _camera(db, area_id)
        load_id = _load(db, area_id, _midday(zone))

    _count(factory, load_id, high, 5)
    _count(factory, load_id, low, 3)

    with factory() as db:
        stored_net = int(
            db.execute(select(SessionRow.net_count).where(SessionRow.id == load_id)).scalar_one()
        )
    assert stored_net == 8, "the session counters really do hold both cameras' events"

    detail = client.get(f"/api/sessions/{load_id}").json()
    today = client.get("/api/dashboard/today").json()
    assert detail["final_count"] == 5
    assert today["sacks_today"] == 5, "the day total is the same figure the load's page shows"


def test_a_running_load_counts_towards_sacks_but_not_towards_loads_finished(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """Two different numbers on purpose, so that an owner adding them up by hand gets the
    same answer the screen shows."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        started = _midday(zone)
        done = _load(db, area_id, started)
        running = _load(db, area_id, started)

    finished_sacks = _count(factory, done, camera_id, 30)
    running_sacks = _count(factory, running, camera_id, 7, first_track=800)
    with factory() as db:
        _finish(db, done, started, minutes=25)

    today = client.get("/api/dashboard/today").json()
    assert today["sacks_today"] == finished_sacks + running_sacks
    assert today["loads_finished"] == 1
    assert today["loads_running"] == 1


def test_the_busiest_point_is_the_one_with_the_most_loads_and_is_null_when_there_are_none(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    empty = client.get("/api/dashboard/today").json()
    assert empty["busiest_area"] is None, (
        "a busiest point of nothing, 0 loads, is a claim the mill did not make"
    )

    with factory() as db:
        busy, quiet = _area(db), _area(db)
        started = _midday(zone)
        for _ in range(3):
            _load(db, busy, started)
        _load(db, quiet, started)
        busy_name = db.get(LoadingArea, busy).name

    today = client.get("/api/dashboard/today").json()
    assert today["busiest_area"] == {"id": busy, "name": busy_name, "loads": 3}


def test_people_seen_today_is_reported_and_never_joined_to_the_sack_total(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """SAC-41. A person is not a unit of cargo."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        load_id = _load(db, area_id, _midday(zone))

    sacks = _count(factory, load_id, camera_id, 12)
    people = _count(factory, load_id, camera_id, 4, event_type="HUMAN", first_track=700)

    today = client.get("/api/dashboard/today").json()
    assert today["people_today"] == people
    assert today["sacks_today"] == sacks, "the people did not land in the sack total"


def test_an_upload_analysis_is_not_a_load_at_a_loading_point(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """An UPLOAD is the analysis of a recording, usually of another day. Counting it into
    today would add sacks nobody loaded today — and re-analysing one clip would add the
    same sacks twice."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        live = _load(db, area_id, _midday(zone))
        upload = SessionRow(
            type="UPLOAD",
            area_id=None,
            vehicle_label="Upload",
            status="PROCESSING",
            started_at=_midday(zone),
            notes=[],
        )
        db.add(upload)
        db.commit()
        upload_id = int(upload.id)

    live_sacks = _count(factory, live, camera_id, 9)
    _count(factory, upload_id, None, 100, first_track=1)

    today = client.get("/api/dashboard/today").json()
    assert today["sacks_today"] == live_sacks
    assert today["loads_running"] == 1, "a PROCESSING upload is not a load being loaded"


def test_a_load_from_yesterday_lands_in_yesterdays_bar(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        yesterday = _midday(zone, days_ago=1)
        old = _load(db, area_id, yesterday)

    old_sacks = _count(factory, old, camera_id, 23)
    with factory() as db:
        _finish(db, old, yesterday, minutes=40)

    today = client.get("/api/dashboard/today").json()
    bars = {bar["day"]: bar["sacks"] for bar in today["week"]}
    assert bars[yesterday.date().isoformat()] == old_sacks
    assert today["sacks_today"] == 0
    assert today["loads_finished"] == 0, "yesterday's finished load is not today's"


def test_a_day_with_no_loads_is_a_zero_bar_and_not_a_missing_one(
    client: Any, zone: ZoneInfo
) -> None:
    """A missing bar would compress the week and put today's column where yesterday's
    belongs. Zero here is measured — no loads means no sacks — not unknown."""
    week = client.get("/api/dashboard/today").json()["week"]
    _assert_span(week, 7, zone)
    assert all(bar["sacks"] == 0 for bar in week)


# ── One loading point ──────────────────────────────────────────────────────


def test_a_loading_points_own_day_is_the_same_arithmetic_narrowed(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    with factory() as db:
        here, elsewhere = _area(db), _area(db)
        here_cam, other_cam = _camera(db, here), _camera(db, elsewhere)
        started = _midday(zone)
        first = _load(db, here, started)
        second = _load(db, here, started)
        other = _load(db, elsewhere, started)

    first_sacks = _count(factory, first, here_cam, 40)
    second_sacks = _count(factory, second, here_cam, 60, first_track=300)
    _count(factory, other, other_cam, 500, first_track=600)
    with factory() as db:
        _finish(db, first, started, minutes=20)
        _finish(db, second, started, minutes=30)

    here_today = client.get(f"/api/areas/{here}/today").json()
    assert here_today["sacks_today"] == first_sacks + second_sacks
    assert here_today["loads_finished"] == 2
    assert here_today["avg_per_load"] == (first_sacks + second_sacks) // 2
    assert here_today["minutes_total"] == 50
    _assert_span(here_today["week"], 6, zone)
    assert here_today["week"][-1]["sacks"] == first_sacks + second_sacks
    # And the front page's total is the two points added together, so no operator can find
    # a figure here that contradicts the one on the dashboard.
    assert client.get("/api/dashboard/today").json()["sacks_today"] == (
        first_sacks + second_sacks + 500
    )


def test_a_point_with_nothing_finished_reports_no_average_rather_than_zero(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """Contract §6: a figure that is unknown says so and never renders as 0. An average of
    zero sacks a truck is a claim, and it is not the one being made."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        load_id = _load(db, area_id, _midday(zone))

    running = _count(factory, load_id, camera_id, 11)

    payload = client.get(f"/api/areas/{area_id}/today").json()
    assert payload["avg_per_load"] is None
    assert payload["loads_finished"] == 0
    assert payload["minutes_total"] == 0
    assert payload["sacks_today"] == running, "the running load's sacks are on the truck"


def test_the_average_ignores_the_load_still_being_loaded(
    client: Any, factory: Any, zone: ZoneInfo
) -> None:
    """Dividing by an unfinished load drags the average down by an amount that shrinks as
    the load goes on — a figure that falls while sacks are being added."""
    with factory() as db:
        area_id = _area(db)
        camera_id = _camera(db, area_id)
        started = _midday(zone)
        done = _load(db, area_id, started)
        running = _load(db, area_id, started)

    finished_sacks = _count(factory, done, camera_id, 100)
    _count(factory, running, camera_id, 2, first_track=400)
    with factory() as db:
        _finish(db, done, started, minutes=10)

    payload = client.get(f"/api/areas/{area_id}/today").json()
    assert payload["avg_per_load"] == finished_sacks
    assert payload["sacks_today"] == finished_sacks + 2


def test_a_loading_point_that_does_not_exist_is_a_404(client: Any) -> None:
    assert client.get("/api/areas/999999/today").status_code == 404


# ── The day boundary is the plant's, not UTC's ─────────────────────────────


def test_a_load_belongs_to_the_plants_calendar_day(factory: Any) -> None:
    """FS-401's rule, applied to the day figures.

    Asserted against a real query over stored rows in a real timezone rather than through
    HTTP, because the property is about a zone this box is not configured with: in
    Asia/Kolkata (+05:30) a load committed at 20:00 UTC belongs to the NEXT local day, and
    a UTC boundary would file the mill's evening under the wrong date. Bucketing by UTC
    would put both of these loads on the same day.
    """
    kolkata = ZoneInfo("Asia/Kolkata")
    evening_utc = datetime(2026, 8, 19, 20, 0, tzinfo=UTC)  # 2026-08-20 01:30 local
    morning_utc = datetime(2026, 8, 19, 6, 0, tzinfo=UTC)  # 2026-08-19 11:30 local
    with factory() as db:
        area_id = _area(db)
        late = _load(db, area_id, evening_utc)
        early = _load(db, area_id, morning_utc)
        days = [date(2026, 8, 19), date(2026, 8, 20)]
        bucketed = {
            int(row.id): day for row, day in _loads_over(db, kolkata, days, area_id=area_id)
        }

    assert bucketed[early] == date(2026, 8, 19)
    assert bucketed[late] == date(2026, 8, 20), (
        "20:00 UTC is half past one the next morning at the mill"
    )


def test_a_timezone_this_system_does_not_know_is_a_503_and_not_a_silent_utc(
    client: Any, factory: Any
) -> None:
    """A bad `TZ` must never quietly become UTC.

    Both halves are asserted because they fail differently. `_zone` raising is the
    mechanism — returning `ZoneInfo("UTC")` instead left every test in this file green,
    while at +05:30 a whole shift would be filed under the wrong date with the page looking
    perfectly healthy. The status code is the other half: a 503 says the figures are being
    refused, and a 500 would read as a broken server rather than a misconfigured one.

    The settings override is reached through `app.dependency_overrides` rather than by
    patching `_zone`, so what is under test is the real guard on the real request path —
    patching the function that raises would be asserting on the mock.
    """
    from app.api.routers.dashboard import _zone

    good = next(
        override()
        for override in client.app.dependency_overrides.values()
        if _is_settings(override)
    )
    bad = good.model_copy(update={"tz": "Mars/Olympus_Mons"})

    with pytest.raises(HTTPException) as raised:
        _zone(bad)
    assert raised.value.status_code == 503
    assert "Mars/Olympus_Mons" in str(raised.value.detail), "the message names the bad value"
    assert _zone(good).key == good.tz, "and a real zone still resolves"

    key = next(
        k for k, override in client.app.dependency_overrides.items() if _is_settings(override)
    )
    client.app.dependency_overrides[key] = lambda: bad
    try:
        with factory() as db:
            area_id = _area(db)
        assert client.get("/api/dashboard/today").status_code == 503
        assert client.get(f"/api/areas/{area_id}/today").status_code == 503
    finally:
        client.app.dependency_overrides[key] = lambda: good


def _is_settings(override: Any) -> bool:
    """Whether this dependency override yields the app's Settings object.

    The conftest fixture keys its override on the ORIGINAL `deps.get_settings`, which this
    module cannot name because the fixture has monkeypatched the attribute — so the entry
    is found by what it returns rather than by its key.
    """
    try:
        return hasattr(override(), "tz")
    except Exception:
        return False
