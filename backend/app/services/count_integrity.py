"""When a load's total is known to be lower than what was counted — FS-305, FS-602, FS-604.

## The failure this exists to end

A sack crosses, the FSM decides it, and the ``count_events`` insert fails. `EventCommitter`
does the right thing at every step: the transaction rolls back so the counters still equal
the event log, a red SYSTEM alert row is written in a separate transaction, and the pipeline
queues the draft for another attempt. Every mechanism that should say the total is short
exists.

**And no screen said it.** `GET /api/alerts` served the row, `SessionDetail.alerts` carried
it, and nothing in `frontend/src/` fetched either. So the sack was counted, the write failed,
the load's total was low, and the number an operator acted on looked exactly like a number
that was right. That is the one failure this project ranks above every other: a wrong figure
with nothing on screen to say it is wrong, because nobody goes looking.

## One sack, one row — SAC-91

The first version of this file counted **alert rows** and called them sacks. It was wrong,
and wrong in the direction that matters: it turned a silent wrong count into a *stated* one
that was wrong in a new way.

`SackPipeline._drain_retry_queue` re-attempts every queued draft **once per frame**, and each
re-attempt that fails calls `EventCommitter._raise_system_alert` again. So one lost sack wrote
one alert row per frame until the queue drained, and a load that lost a single sack said
*"5 sacks counted on this load could not be saved"*. Measured on the deployed pilot: six rows
inside 69 seconds on one session — the retry pattern, not six sacks. An operator taking that
to the weighbridge is hunting five sacks that were never lost, which is a worse position than
the silence it replaced, because now there is a number to trust.

The retry mechanism (FSD §13) is correct. It was the reporting that multiplied. Two changes
close it, and both live on the writer's side rather than being patched over here:

* **`_raise_system_alert` coalesces.** A repeat failure of the same draft UPDATES the row it
  already wrote — bumping ``extra["attempts"]`` and refreshing the message — instead of
  inserting a second one. The identity it folds on is ``(session, camera, event_type,
  track_id, vehicle)``: what the COUNTING ENGINE calls one event, not what the table does.
  The table's FS-304 UNIQUE is ``(session, camera, track, type)`` and the FSM's key is
  ``(track, vehicle, type)``, and the difference is not academic — `pipeline.py` documents
  one sack moved between two trucks as reachable and as *dropping a real count*. Folding on
  the table's quadruple alone meant two sacks lost on one track were reported as one, and
  one sack's recovery marked the other one's loss recovered too (review B1).
* **This module counts DISTINCT SACKS, never rows.** Coalescing alone would still be one row
  per sack per *worker restart* — the queue is in memory, so a restarted worker re-attempts
  from the FSM instead and can write a fresh row. Counting the identities rather than the
  rows makes the number right whatever the writer did, which is where a count belongs.

`extra["track_id"]` and ``extra["event_type"]`` are what make that possible, and this is the
consumer they were missing. A row that carries neither cannot be attributed to a sack at all
— see the lower-bound wording below.

## What is outstanding, not what ever failed — SAC-91

The second half of the same defect: a retry that SUCCEEDS left the load flagged for ever,
over a total that was by then correct. The load's page said the figure was short while the
figure was right, which is the same class of lie as saying nothing, and it also destroyed the
argument `Caveats.tsx` used to justify departing from its own "no red" rule — that the total
"*is* smaller than what was observed, by a known mechanism". After a landed retry that is
simply false.

So `EventCommitter` stamps ``extra["resolved_at"]`` when the count for that sack becomes
durable — on a `committed` retry, and on a `duplicate` **whose stored row is this same
sack** — and **the sentence is derived from what is still outstanding**, not from what ever
failed.

That qualification is the whole of review B1 and it is not a detail. `duplicate` says a row
exists for the table's quadruple; it does not say THIS crossing was stored. Where the stored
row is a different vehicle the answer is a dropped count — `pipeline.py` says so twenty lines
from where it is handled — and treating it as durability took a load that was short by two
and made all eight surfaces read clean: row 2j, rebuilt by the fix for row 2j.

The ROW stays in the FS-604 queue with its resolution written on it. FS-604 says nothing
auto-expires, and "a write failed and the retry recovered it" is a real episode a reviewer
should see; what it is not is a reason to tell a weighbridge that today's total is wrong.

## Why the sentence is composed here rather than read off the alert

The alert's own ``message`` is the machine record — ``"Event write failed — count
unchanged: <the exception>"``. It ends in a driver's exception text, which is exactly the
SAC-81 disease: true, useless, pointed nowhere. A load's page is read by the people on the
weighbridge, so the words there have to be about sacks and totals.

So the row stays exactly as it is written (it is what a reviewer and a log reader need) and
this module derives the operator's sentence from it. The server owning the words is the rule
`counting_region.py` and `upload_alerts.py` already follow, for the reason they give: wording
this in the browser would give the mill two versions of one fact, and the count sheet a
third.

## No clock time in the sentence

Deliberate, and not an omission. Every time on a load's page is formatted in the browser;
a time formatted here would be in the server's zone — or would need the plant timezone
threaded in, which can 503 (`dashboard._zone`) and would make the loads table fail on a
mistyped `TZ` that today it survives. One page showing 06:41 beside 01:11 for one moment is
worse than a sentence that names no moment, and the moments are on the FS-604 queue's own
rows, formatted there like every other time in the product.

## Why the fault is recognised structurally, with a fallback

`EventCommitter` stamps ``extra["fault"] = COUNT_WRITE_FAULT`` on the row it writes. Keying
on that rather than on the message text is what stops a reworded sentence silently emptying
this channel.

The message-prefix fallback is not belt-and-braces for its own sake. Rows written before that
stamp existed are sitting in deployed databases now, and a load whose total is short must not
stop saying so because the process that wrote its alert was an older build. An unrecognised
row costs a missing sentence on a load that is genuinely short — the exact failure being
closed.

**Those legacy rows are also why the sentence has a lower-bound form.** A row with no
``track_id`` cannot be attributed to a sack, so a load carrying them cannot be told how many
sacks it lost — and the honest thing is to say so rather than to count the rows, which is the
very mistake SAC-91 exists to undo. The pilot's own table proves the case: six rows, ``extra``
NULL on every one of them, and nothing stored that could settle whether that was one sack or
six.

## What it deliberately does NOT do

**It says nothing about a clean load.** No alerts, alerts that are not count-write failures,
or count-write failures whose retries all landed, and the sentence is ``None`` — not "0 counts
were lost", not a green tick. A page that marks every load trains the mill to scroll past the
mark, and then the one that matters is invisible for the same reason it was before.
`test_alert_surface.py` fails if a load with no outstanding failure gains any sentence at all.

**It does not name a shortfall it cannot support.** Where every outstanding failure carries a
sack identity the count is exact, because the identities are what is being counted. Where any
of them does not, the number becomes a floor and the sentence says the record does not settle
it. Claiming a precise shortfall over rows that cannot supply one is what this file got wrong
the first time.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

#: Written into ``alerts.extra["fault"]`` by `EventCommitter._raise_system_alert`. The
#: structural marker this module keys on.
COUNT_WRITE_FAULT = "count_write_failed"

#: What that alert's message has always begun with. The fallback for rows written before
#: the marker existed — see the module docstring.
COUNT_WRITE_MESSAGE_PREFIX = "Event write failed"

#: ``extra`` keys on a count-write failure row. Named here rather than spelled as literals
#: at each end, because the writer (`services.events`) and the two readers (this module and
#: the FS-604 queue's serialiser) have to agree on them exactly, and a typo in one of three
#: string literals is a channel that silently carries nothing — the shape of failure this
#: whole area exists to close.
TRACK_ID = "track_id"
EVENT_TYPE = "event_type"
#: Which vehicle the sack was going onto — `EventDraft.vehicle_label`, and the field that
#: makes this identity the FSM's rather than the table's.
#:
#: `count_events`' FS-304 UNIQUE is ``(session, camera, track, type)``; the counting engine's
#: idea of one event is ``(track, vehicle, type)``. Those differ for one sack moved between
#: two trucks, which `pipeline.py` documents as reachable and as *dropping a real count* —
#: so the table's key is the wrong identity for this fault in exactly the case the fault
#: matters. Without the vehicle, one sack's write landing marks another sack's loss
#: recovered, and two sacks lost on one track are reported as one.
VEHICLE = "vehicle"
#: When the count for this sack became durable — a landed retry, or a `duplicate` answer,
#: which is FS-304 saying it was already stored. Its presence is what takes the row out of
#: the load's sentence while leaving it in the review queue.
RESOLVED_AT = "resolved_at"
#: How many times the write for this one sack has been attempted and failed. The number the
#: first version of this file mistook for a number of sacks.
ATTEMPTS = "attempts"


class AlertRow(Protocol):
    """The fields read off an alert row.

    A protocol rather than an import of the ORM class: this is called from the API
    serialiser over rows it already holds, and from tests over plain objects. Nothing here
    needs a database session.

    ``camera_id`` is part of the sack identity below and so is part of this contract.
    """

    code: str
    message: str
    started_at: datetime
    camera_id: int | None
    extra: dict | None


#: One lost sack, identified the way the COUNTING ENGINE identifies one event — camera,
#: event type, track and vehicle — rather than the way `count_events` does.
#:
#: The table's UNIQUE is ``(session, camera, track, type)`` and the FSM's key is
#: ``(track, vehicle, type)``. Keying a lost sack on the table's quadruple alone is what let
#: one sack's recovery clear another sack's loss (review B1): two crossings on one track,
#: one stored, one dropped, and every surface clean. The vehicle is the discriminator the
#: engine already has and the row already records.
#:
#: ``None`` in the last position is a row from a build that did not record the vehicle; such
#: rows group among themselves exactly as they did before, so nothing that a deployed
#: database already holds changes meaning.
SackKey = tuple[int | None, str, int, str | None]


def is_count_write_failure(row: AlertRow) -> bool:
    """True for an alert that says a decided count could not be written.

    ``code == "SYSTEM"`` is the guard, and it is the ONLY one — see `_count_integrity` in
    `api/routers/sessions.py`, which used to repeat it in SQL and no longer does. SYSTEM is
    the FS-601 code for three unrelated faults (FS-905 storage thresholds, FS-305 write
    failures, FS-504 clock skew), so the code alone is not the fault; and the marker without
    the code would let a future writer file this fault under a code whose banner contradicts
    it, or — the case actually worth pinning — let a load's *uncertainties* reach a sentence
    that says its total is short. Those say an event inside the count is doubtful; this says
    the count is missing one. `test_alert_surface.py` pins that this check is what separates
    them, over a row carrying the marker under another code.
    """
    if row.code != "SYSTEM":
        return False
    extra = row.extra or {}
    if extra.get("fault") == COUNT_WRITE_FAULT:
        return True
    return row.message.startswith(COUNT_WRITE_MESSAGE_PREFIX)


def is_outstanding(row: AlertRow) -> bool:
    """True for a count-write failure whose count is still not stored.

    The whole difference between "this load lost a sack" and "this load lost a sack and got
    it back". Only the first belongs under a total.
    """
    if not is_count_write_failure(row):
        return False
    return (row.extra or {}).get(RESOLVED_AT) in (None, "")


def sack_key(row: AlertRow) -> SackKey | None:
    """Which sack this row is about, or None when the row cannot say.

    None for the legacy rows described in the module docstring — written before ``extra``
    carried anything — and for any future writer that forgets the identity. It is returned
    rather than guessed, because a guess here becomes a number on a count sheet.
    """
    extra = row.extra or {}
    track = extra.get(TRACK_ID)
    event_type = extra.get(EVENT_TYPE)
    if not isinstance(track, int) or isinstance(track, bool):
        return None
    if not isinstance(event_type, str) or event_type == "":
        return None
    vehicle = extra.get(VEHICLE)
    # Not required, unlike the two above: a row with no vehicle on it still names a sack
    # (this camera, this type, this track) and must keep counting as one. It simply cannot
    # be told apart from another crossing of the same track, which is what carrying `None`
    # in the key says.
    if not isinstance(vehicle, str) or vehicle == "":
        vehicle = None
    return (row.camera_id, event_type, track, vehicle)


def count_write_failures(rows: Iterable[AlertRow]) -> list[AlertRow]:
    """This load's count-write failures, oldest first — resolved ones included.

    The FS-604 queue's view: every episode, whether or not the retry recovered it.
    """
    return sorted(
        (row for row in rows if is_count_write_failure(row)), key=lambda row: row.started_at
    )


@dataclass(frozen=True)
class Outstanding:
    """What is still missing from this load's total.

    ``sacks`` is a count of distinct sacks, never of alert rows. ``exact`` is False when at
    least one outstanding row carried no sack identity, which makes ``sacks`` a floor and
    changes the sentence to say so.
    """

    sacks: int
    exact: bool

    def __bool__(self) -> bool:
        return self.sacks > 0


def outstanding_sack_keys(rows: Iterable[AlertRow]) -> set[SackKey]:
    """The identities of the rows that currently claim to be outstanding.

    What a caller with a database hands to `count_events` to ask the durable question — see
    the ``stored`` argument below. Identity-less rows are absent by construction: there is
    nothing to look up.
    """
    keys: set[SackKey] = set()
    for row in rows:
        if not is_outstanding(row):
            continue
        key = sack_key(row)
        if key is not None:
            keys.add(key)
    return keys


def outstanding(rows: Iterable[AlertRow], *, stored: set[SackKey] | None = None) -> Outstanding:
    """The distinct sacks this load has counted and not stored.

    ``stored`` is the set of sack identities that are DURABLE — read from `count_events`
    itself by a caller that has a database — and it is what makes this answer about the
    count rather than about the bookkeeping (review M3).

    `extra["resolved_at"]` is a stored *description* of durability, written by a best-effort
    second transaction after the count commits. If that transaction does not run — the worker
    dies between the two, or the write fails, whose most likely cause is the very database
    unhealthiness that produced the original failure — the row goes on claiming the load is
    short over a total that is by then correct. `Caveats.tsx` justifies showing this one
    caveat in RED on the claim that "while this sentence is on screen a decided count really
    is not in the database", and a best-effort stamp is not that claim.

    The durable thing is right there and joinable, so it is joined: an outstanding row whose
    sack IS in `count_events` is a recovered one whose stamp never landed. ``None`` means the
    caller could not ask, and then the row's own word is all there is.

    Rows that carry an identity collapse onto it however many of them there are — that is
    the whole point, and it is what makes the answer independent of how many times the retry
    queue ran.

    Rows that carry none cannot be told apart from each other, and — this is the part the
    first version of the floor got wrong (review Mo1) — they cannot be shown to be about a
    DIFFERENT sack from the ones already identified either. Three identified sacks plus one
    identity-less row was reported as *"At least 4"*, and the record supports "at least 3":
    that fourth row may be a fourth sack, or it may be one of the three seen again from a
    build that did not record which. So an identity-less row raises the floor to at least
    one and never adds to a floor already established — `max(identified, 1)` — and `exact`
    goes False, which is what makes the sentence say the record does not settle it.

    Overstating a shortfall is the same defect as understating one: both are numbers the
    stored rows cannot support, printed in the one colour reserved for "this is wrong".
    """
    identified: set[SackKey] = set()
    unidentified = 0
    durable = stored or set()
    for row in rows:
        if not is_outstanding(row):
            continue
        key = sack_key(row)
        if key is None:
            # Cannot be looked up, so it cannot be reconciled either — and a guess in the
            # direction that clears it is a lost sack nothing says. It stays on the floor.
            unidentified += 1
        elif key not in durable:
            identified.add(key)
    if unidentified == 0:
        return Outstanding(sacks=len(identified), exact=True)
    return Outstanding(sacks=max(len(identified), 1), exact=False)


#: The two halves every form of the sentence ends with. One string so a reworded direction
#: cannot end up on the load's page and not on the count sheet.
_DIRECTION = (
    "Check it against the weighbridge before you use this figure, "
    "and see Alerts for what failed and when."
)


def sentence(rows: Sequence[AlertRow], *, stored: set[SackKey] | None = None) -> str | None:
    """The load's count-integrity sentence, or None when there is nothing to say.

    ``stored`` is passed straight to `outstanding` — the durable sack identities, so a
    recovered count whose bookkeeping stamp never landed does not go on claiming the total is
    short. See that function.
    """
    missing = outstanding(rows, stored=stored)
    if not missing:
        return None
    if missing.exact:
        subject = (
            "A sack counted on this load could not be saved"
            if missing.sacks == 1
            else f"{missing.sacks} sacks counted on this load could not be saved"
        )
        return f"{subject}, so this total may be lower than what was counted. {_DIRECTION}"
    # The floor form. It names what is certain — at least this many — and says outright that
    # the record cannot settle the rest, rather than counting rows and calling them sacks.
    subject = (
        "At least one sack counted on this load could not be saved"
        if missing.sacks == 1
        else f"At least {missing.sacks} sacks counted on this load could not be saved"
    )
    return (
        f"{subject}, and the record does not say how many. "
        f"This total may be lower than what was counted. {_DIRECTION}"
    )
