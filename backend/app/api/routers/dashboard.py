"""Today's figures, for the whole mill and for one loading point (SAC-66, FS-708, §3).

FS-708 is this module: which figures the dashboard states, and the arithmetic underneath each
one. Its first clause is the paragraph immediately below — recomputed on read — and it is a
specification rather than a performance preference.

**Every number here is recomputed on read.** Nothing is cached, nothing is stamped onto a
row at finalisation and read back later. That is the requirement and not a preference: a
day total frozen when the page rendered, sitting beside a live count that has since moved
past it, is precisely the fault the prototype was built to expose — two numbers for one
thing, with nothing on the screen to say which is stale.

Which arithmetic, and why it is the arithmetic the prototype specified:

* **A load belongs to the local calendar day it STARTED on**, in the plant's timezone
  (`TZ`), not UTC's. FS-401 already resets vehicle labels on the plant's day for the same
  reason: in India a UTC boundary would roll the mill's day over at 05:30 local and file
  the morning's loads under yesterday.
* **A running load's sacks count towards today.** They are on the truck already. It does
  NOT count towards "loads finished", because it has not finished — two different numbers
  on purpose, so that an owner adding them up by hand gets the same answer the screen
  shows.
* **Every load's contribution is its RESOLVED count** — `services.counts`, which ranks four
  sources and not three: a correction if one was made, otherwise the reconciled count
  (SAC-117 · FS-507 — each distinct sack counted once across the cameras that saw it),
  otherwise the highest per-camera tally, otherwise `net_count`. So a day total, a week bar
  and the load's own page cannot disagree. A total that summed `sessions.net_count` would,
  for a load watched by two cameras, add the sum of both cameras' events where the load's
  page shows the resolved figure — on a matched two-camera load, the reconciliation.
* **`loads_running` is the one figure that is not about a day.** It counts loads open right
  now whatever day they began, because that is what the words say and it is read against
  the live cards on the same screen: a load that started at 23:50 and is still counting is
  still counting.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AppSettings, DbSession
from app.core.settings import Settings
from app.models import LoadingArea, SessionRow
from app.schemas.api import AreaTodayOut, BusiestAreaOut, DashboardTodayOut, DayBarOut
from app.services.counts import LoadCount, resolve_loads
from app.services.events import OPEN_SESSION_STATUSES

router = APIRouter(tags=["dashboard"])

#: How many bars the front page's chart carries, and how many the loading point's does.
#: Both counts include today as the last entry, so the front page reaches back six days and
#: a loading point five. From the prototype, which draws seven and six; they differ because
#: the narrower card has room for fewer and not because the two mean different things.
DASHBOARD_WEEK_DAYS = 7
AREA_WEEK_DAYS = 6

#: Only LIVE sessions are loads. An UPLOAD session is the analysis of a recording — it has
#: no loading point (`area_id` is NULL) and its footage is usually of another day
#: altogether, so counting it into a day total would add sacks that were never loaded
#: today and, for a re-analysed clip, would add the same sacks twice.
LOAD_TYPE = "LIVE"

#: A load that reached its end. `FAILED` is deliberately not here: it is not finished, it
#: is abandoned, and counting it would inflate "trucks loaded" with records an operator
#: never signed off. Its sacks still count towards the day's total, because those events
#: really happened at that loading point.
FINISHED_STATUS = "COMPLETED"


def _zone(settings: Settings) -> ZoneInfo:
    """The plant's timezone, or a 503 naming the setting that is wrong.

    A bad `TZ` must not silently become UTC. Silently defaulting would put every figure on
    this page on the wrong day boundary while the page looked perfectly healthy — and in a
    +05:30 yard that is a whole shift filed under the wrong date.
    """
    try:
        return ZoneInfo(settings.tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                f"the plant timezone TZ={settings.tz!r} is not a timezone this system "
                f"knows ({exc}); today's figures would be computed on the wrong day "
                "boundary, so they are not being computed at all"
            ),
        ) from exc


def _days(zone: ZoneInfo, count: int) -> list[date]:
    """`count` local calendar days, oldest first, today last."""
    today = datetime.now(zone).date()
    return [today - timedelta(days=offset) for offset in range(count - 1, -1, -1)]


def _loads_over(
    db: Session, zone: ZoneInfo, days: list[date], *, area_id: int | None
) -> list[tuple[SessionRow, date]]:
    """Every load started within these local days, paired with the day it belongs to.

    One query for the whole window rather than one per day: seven queries for seven bars
    would make the front page's cost grow with the size of its chart, and the rows are the
    same rows every figure on the page is derived from.

    The window is converted to instants ONCE, here, so that the SQL filter and the
    day each row is bucketed into cannot disagree about where midnight is.
    """
    start = datetime.combine(days[0], time.min, tzinfo=zone)
    end = datetime.combine(days[-1] + timedelta(days=1), time.min, tzinfo=zone)
    query = select(SessionRow).where(
        SessionRow.type == LOAD_TYPE,
        SessionRow.started_at >= start,
        SessionRow.started_at < end,
    )
    if area_id is not None:
        query = query.where(SessionRow.area_id == area_id)
    rows = db.execute(query).scalars().all()
    # `started_at` is `timestamptz`, so it arrives as an aware instant and the conversion
    # is a real one. A naive column here would silently bucket by UTC.
    return [(row, row.started_at.astimezone(zone).date()) for row in rows if row.started_at]


def _week(
    days: list[date], loads: list[tuple[SessionRow, date]], resolved: dict[int, LoadCount]
) -> list[DayBarOut]:
    """One bar per day, oldest first, every day present.

    A day with no loads is reported as 0 rather than omitted. That is a measured fact — no
    loads means no sacks — and a chart with a missing bar would compress the week and put
    today's bar where yesterday's belongs.
    """
    totals: dict[date, int] = dict.fromkeys(days, 0)
    for row, day in loads:
        if day in totals:
            totals[day] += resolved[int(row.id)].count
    return [DayBarOut(day=day.isoformat(), sacks=totals[day]) for day in days]


def _open_loads_now(db: Session, *, area_id: int | None) -> int:
    """How many loads are open at this moment, whatever day they started."""
    query = select(func.count()).where(
        SessionRow.type == LOAD_TYPE, SessionRow.status.in_(OPEN_SESSION_STATUSES)
    )
    if area_id is not None:
        query = query.where(SessionRow.area_id == area_id)
    return int(db.execute(query.select_from(SessionRow)).scalar_one())


def _busiest(db: Session, today_loads: list[SessionRow]) -> BusiestAreaOut | None:
    """The loading point with the most loads today, or None when there were none.

    None rather than a zero row: "busiest point — , 0 loads" is a claim the mill did not
    make. Ties break on the lowest area id, so the same day's data always names the same
    point rather than whichever one the query happened to return first.
    """
    tally: dict[int, int] = {}
    for row in today_loads:
        if row.area_id is not None:
            tally[int(row.area_id)] = tally.get(int(row.area_id), 0) + 1
    if not tally:
        return None
    area_id = min(tally, key=lambda key: (-tally[key], key))
    area = db.get(LoadingArea, area_id)
    return BusiestAreaOut(
        id=area_id,
        name=area.name if area else f"Loading point {area_id}",
        loads=tally[area_id],
    )


@router.get("/api/dashboard/today", response_model=DashboardTodayOut)
def dashboard_today(db: Session = DbSession, settings: Settings = AppSettings) -> DashboardTodayOut:
    zone = _zone(settings)
    days = _days(zone, DASHBOARD_WEEK_DAYS)
    today = days[-1]
    loads = _loads_over(db, zone, days, area_id=None)
    resolved = resolve_loads(db, [row for row, _day in loads])
    today_loads = [row for row, day in loads if day == today]
    return DashboardTodayOut(
        date=today.isoformat(),
        sacks_today=sum(resolved[int(row.id)].count for row in today_loads),
        loads_finished=sum(1 for row in today_loads if row.status == FINISHED_STATUS),
        loads_running=_open_loads_now(db, area_id=None),
        busiest_area=_busiest(db, today_loads),
        week=_week(days, loads, resolved),
    )


@router.get("/api/areas/{area_id}/today", response_model=AreaTodayOut)
def area_today(
    area_id: int, db: Session = DbSession, settings: Settings = AppSettings
) -> AreaTodayOut:
    """The same arithmetic as the front page, narrowed to one loading point.

    Narrowed rather than re-derived: both endpoints call the same helpers over the same
    rows, so "sacks today" at every point adds up to "sacks today" on the front page. Two
    figures that disagreed would both be doubted, and neither could be checked.
    """
    if db.get(LoadingArea, area_id) is None:
        raise HTTPException(status_code=404, detail="area not found")
    zone = _zone(settings)
    days = _days(zone, AREA_WEEK_DAYS)
    today = days[-1]
    loads = _loads_over(db, zone, days, area_id=area_id)
    resolved = resolve_loads(db, [row for row, _day in loads])
    today_loads = [row for row, day in loads if day == today]
    finished = [row for row in today_loads if row.status == FINISHED_STATUS]

    finished_sacks = sum(resolved[int(row.id)].count for row in finished)
    # Over the loads that FINISHED, not over every load today: the truck being loaded right
    # now has an incomplete count, and dividing by it would drag the average down by an
    # amount that shrinks as the load goes on — a figure that falls while sacks are being
    # added. None when nothing has finished, so the screen says so in words rather than
    # printing an average of zero sacks a truck, which is a claim nobody is making.
    average = _round_half_up(finished_sacks / len(finished)) if finished else None
    # `duration_s` is the database's own subtraction of the two timestamps (SAC-58), so it
    # cannot disagree with the start and end shown beside it. Summed in SECONDS and
    # rounded once: rounding each load to whole minutes first would accumulate up to half
    # a minute of error per load, which on a twenty-load day is visible.
    seconds = sum(int(row.duration_s or 0) for row in finished)
    return AreaTodayOut(
        sacks_today=sum(resolved[int(row.id)].count for row in today_loads),
        loads_finished=len(finished),
        avg_per_load=average,
        minutes_total=_round_half_up(seconds / 60) if seconds else 0,
        week=_week(days, loads, resolved),
    )


def _round_half_up(value: float) -> int:
    """Round half away from zero, as the prototype's `Math.round` does.

    Not Python's `round`, which rounds a half to the even neighbour: 2.5 becomes 2 there
    and 3 on the screen the figures were signed off on. It only differs on an exact half,
    which is exactly the sort of difference that gets found in a meeting rather than in a
    test.
    """
    return math.floor(value + 0.5)
