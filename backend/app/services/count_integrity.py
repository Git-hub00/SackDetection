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
  track_id, vehicle_key, crossing_ts)``: what the COUNTING ENGINE calls one event, not what
  the table does. The table's FS-304 UNIQUE is ``(session, camera, track, type)`` and the
  FSM's key is ``(track, vehicle_key, type)``, and the difference is not academic —
  `pipeline.py` documents one sack moved between two trucks as reachable and as *dropping a
  real count*. Folding on the table's quadruple alone meant two sacks lost on one track were
  reported as one, and one sack's recovery marked the other one's loss recovered too.

* **This module counts DISTINCT SACKS, never rows.** Coalescing alone would still be one row
  per sack per *worker restart* — the queue is in memory, so a restarted worker re-attempts
  from the FSM instead and can write a fresh row. Counting the identities rather than the
  rows makes the number right whatever the writer did, which is where a count belongs.

`extra["track_id"]` and ``extra["event_type"]`` are what make that possible, and this is the
consumer they were missing. A row that carries neither cannot be attributed to a sack at all
— see the lower-bound wording below.

## The identity has to be per-TRUCK and per-CROSSING — round three

Two rounds of review got the shape of this right and the field wrong, and the second failure
is worth more than the first because it passed a full suite.

**Round two** established that the table's quadruple is the wrong identity. **Round three's
fix keyed on ``draft.vehicle_label``** — and that field is allocated once per session
(`session_store.allocate_vehicle_label`), reaches the pipeline as the single attribute
`CameraPipeline.vehicle_label`, and is stamped onto every draft the session produces. So the
"identity" compared two copies of one string. It could not return "different sack" for any
two drafts a camera worker can emit, and the shipped behaviour was byte for byte what it was
before the fix: two sacks decided, one stored, zero alert rows, no sentence anywhere.

It survived because the **tests were more discriminating than production** — they hand-built
drafts with ``vehicle="Vehicle 1"`` and ``"Vehicle 2"`` inside one session, a distinction the
mill cannot make. A mutation forcing the durability check to return ``True`` unconditionally
was "killed" by those fixtures while being, on every input the pipeline can generate,
*exactly what the code already did*.

Two things follow, and both are load-bearing:

* The discriminator is ``FsmEvent.vehicle_key`` — the engine's own per-truck key — carried as
  a first-class field on `EventDraft` and written onto the alert row. See `VEHICLE_KEY`.
* ``vehicle_key`` alone is still not a crossing. A camera-worker restart reissues track ids
  (`tracker.py` sets ``_next_id = 1``) inside an unchanged session, and one truck can be
  attributed two genuine crossings of one track — so two lost sacks still coalesced into one
  row. The crossing's own instant completes the key. See `CROSSING_TS`.

And the fixture rule that comes out of it: **a test must build its input the way production
builds it, or go through the production path.** `test_alert_surface.py::_draft` now calls
`CameraPipeline._draft`, so a fixture cannot express a distinction a camera worker cannot.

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
row is a different truck's sack, or a different crossing, the answer is a dropped count —
`pipeline.py` says so twenty lines from where it is handled — and treating it as durability
took a load that was short by two and made all eight surfaces read clean: row 2j, rebuilt by
the fix for row 2j.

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

## Two things about the identity a later reader should not have to re-derive

**``event_type`` has FIVE values, not two.** ``LOAD``, ``REMOVE``, ``HUMAN``, ``VEHICLE`` and
``ANIMAL`` (`events.EventType`). The three presence events are one-per-individual on the
table's own UNIQUE, so one track can carry a LOAD, a REMOVE and a VEHICLE at a single instant
on a single truck, and the type is then the only thing separating three identities. Their
existence makes the type's place in the key MORE necessary, not less — which is why it is
compared at both ends and why `test_alert_surface.py` pins a stored LOAD refusing to vouch
for a REMOVE.

**Nothing serialises this identity.** `SackKey` is built, compared and discarded in memory: it
is in no schema, no API payload and no column, and `EventCommitter._publish` carries counters
and no identity at all. Only the individual ``extra`` keys are persisted. So the shape of the
key can be changed without a migration or an API version — what constrains changing it is this
module's tests, not a wire format.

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
from datetime import UTC, datetime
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
#: The load's operator-facing name — ``EventDraft.vehicle_label``. Recorded for a reader of
#: the FS-604 queue and for NOTHING ELSE.
#:
#: **It is not a discriminator and must never be used as one.** It is allocated once per
#: session (`session_store.allocate_vehicle_label`), reaches the pipeline as the single field
#: `CameraPipeline.vehicle_label`, and `_draft` stamps that same string onto every draft the
#: session produces. Keying identity on it collapses every sack in a session into one
#: identity — which is what round three found, and what `VEHICLE_KEY` below exists to
#: correct. Kept on the row because a reviewer reading the queue wants the load's name;
#: dropped from every key.
VEHICLE = "vehicle"
#: Which truck the FSM attributed the sack to — ``FsmEvent.vehicle_key``, the counting
#: engine's own per-truck discriminator (`counting_fsm` keys ``(vehicle_key, kind)`` per
#: track when it decides a LOAD).
#:
#: This is the field that makes the identity below the FSM's rather than the table's.
#: `count_events`' FS-304 UNIQUE is ``(session, camera, track, type)``; the engine's idea of
#: one event is ``(track, vehicle_key, type)``. Those differ for one sack moved between two
#: trucks, which `pipeline.py` documents as reachable and as *dropping a real count* — so the
#: table's key is the wrong identity for this fault in exactly the case the fault matters.
#:
#: ``None`` on a row written by a build that recorded only ``VEHICLE``. Such a row cannot be
#: attributed to a truck at all; see `sack_key` for what that costs it.
#:
#: **On a FIXED-BED camera it discriminates nothing, and that is not a defect.** FS-308: where
#: the count is made against an operator-drawn bed rather than a detected truck, `pipeline.py`
#: uses the constant ``FIXED_BED_KEY = "bed"`` — for every truck, on every frame, for the whole
#: session — and derived-mode track ids restart at 1 on a worker restart. So on such a camera
#: four of the identity's five components are constant or reusable, and `CROSSING_TS` is the
#: SOLE separator between two lost sacks.
#:
#: The identity is still right, because the crossing is what one sack IS. What is not safe is
#: a later change made on the assumption that this field always tells two sacks apart — it
#: frequently does not, and on a fixed-bed line it never does. `test_alert_surface.py` exercises
#: the fixed-bed shape with the real constant, so that assumption fails a test rather than a
#: load's total.
VEHICLE_KEY = "vehicle_key"
#: WHICH CROSSING — the instant the pipeline drafted this decided count, as a canonical UTC
#: ISO string (`crossing_stamp`).
#:
#: Camera, type, track and ``vehicle_key`` together still do not name a crossing, and this is
#: the second half of round three's blocker. `tracker.py` sets ``_next_id = 1`` at
#: construction, so a camera-worker restart mid-session reissues track ids while the session
#: and its single label are unchanged; and a truck can be attributed the same
#: ``vehicle_key`` across two genuine crossings of one track. Without a crossing component
#: two sacks lost on one track coalesce into one row and the load is told it lost one.
#:
#: A RETRY is not a new crossing and must not become one. `SackPipeline` queues the draft
#: object itself and `_drain_retry_queue` re-commits that same object, so every attempt at
#: one crossing carries the identical ``ts`` — which is precisely why the draft's own instant
#: is the discriminator here and the *attempt* time (``last_attempt_at``) is not.
#:
#: **On the live path it can neither be absent nor collide**, and that is worth stating so a
#: later reader does not re-derive it. ``draft.ts`` is ``utc_from_ts(frame.ts)`` over a
#: microsecond system clock, so a live draft always carries an instant and two decided
#: crossings do not share one; and ``count_events.ts`` is NOT NULL in the model, in the DDL and
#: in every migration. The ``None`` cases handled below are about rows a DEPLOYED DATABASE
#: already holds — builds that recorded no crossing — and about the malformed ``extra`` shapes
#: JSONB permits. They are not about anything the pipeline can emit today.
CROSSING_TS = "crossing_ts"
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


#: One lost sack — one CROSSING — identified the way the counting engine identifies one
#: event: camera, event type, track, the truck the FSM attributed it to, and which crossing.
#:
#: Round three's blocker was that the fourth position held ``vehicle_label``, a per-session
#: constant, so the key discriminated nothing the pipeline could actually produce. It holds
#: ``vehicle_key`` now — see `VEHICLE_KEY`. The fifth position is the crossing itself, without
#: which two genuine crossings sharing a reissued track id still collapse into one — see
#: `CROSSING_TS`.
#:
#: ``None`` in either of the last two positions is a row that cannot say: a build that did not
#: record the field, or an ``extra`` that is not a JSON object at all. Such rows still name a
#: sack (this camera, this type, this track) and still count as one, but they cannot be told
#: apart from another crossing of the same track — so they make the answer a FLOOR rather
#: than an exact count. `is_discriminating` is that distinction and `outstanding` applies it.
SackKey = tuple[int | None, str, int, str | None, str | None]


def crossing_stamp(moment: datetime) -> str:
    """One crossing's instant, canonical so the two ends can be compared as strings.

    The alert row records this string; `count_events` records a ``timestamptz``. Both are
    normalised through here before they are compared, so the answer does not depend on the
    offset a connection happens to render a timestamp in. A naive datetime is read as UTC,
    which is what `DR-104`'s single time base means everywhere else in this codebase.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC).isoformat()
    return moment.astimezone(UTC).isoformat()


def is_discriminating(key: SackKey) -> bool:
    """Can this key be told apart from another crossing of the same track?

    True only when the row carries BOTH the truck the FSM attributed the sack to and which
    crossing it was. A key missing either is a real sack that cannot be distinguished from a
    second one, and counting such rows as though they were distinguishable is the mistake
    that made two lost sacks read as one.
    """
    return key[3] is not None and key[4] is not None


def _extra(row: AlertRow) -> dict:
    """The row's ``extra`` as a mapping, or an empty one when it is not a JSON object.

    ``alerts.extra`` is JSONB. Nothing writes a scalar or an array there today, but the
    column permits ``null``, ``1``, ``"str"``, ``[]`` and ``true``, and every read in this
    module used to do ``row.extra or {}`` and then ``.get`` — which is an ``AttributeError``
    on any truthy non-object, i.e. HTTP 500 on the loads page for every load on it.

    The whole thesis of this module is that a row it cannot read must still make its load say
    the total is short. So a malformed ``extra`` degrades to "this row tells me nothing":
    `is_count_write_failure` falls through to the message-prefix fallback and still
    recognises the fault, and `sack_key` returns a key with no truck and no crossing on it,
    which makes the load's sentence the honest floor form rather than an exact count. Missing
    information is surfaced as missing — not as a crash, and not as though the row were fine.
    """
    extra = row.extra
    return extra if isinstance(extra, dict) else {}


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
    extra = _extra(row)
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
    return _extra(row).get(RESOLVED_AT) in (None, "")


def sack_key(row: AlertRow) -> SackKey | None:
    """Which sack this row is about, or None when the row cannot say.

    None for the legacy rows described in the module docstring — written before ``extra``
    carried anything, or carrying something that is not a JSON object at all — and for any
    future writer that forgets the identity. It is returned rather than guessed, because a
    guess here becomes a number on a count sheet.

    ``vehicle_key`` and ``crossing_ts`` are read but NOT required, for the same reason
    ``vehicle`` was not: a row lacking them still names a sack (this camera, this type, this
    track) and must keep counting as one. What it cannot do is be told apart from a second
    crossing of the same track — so it carries ``None`` there, `is_discriminating` says so,
    and `outstanding` turns the load's sentence into the floor form instead of an exact
    count. That is the difference between "the record does not settle this" and quietly
    reporting two lost sacks as one.

    ``vehicle_label`` is deliberately absent. It is one string per session, so including it
    would have added a column to the key and no discrimination at all — round three's
    blocker, which is `VEHICLE`'s own note.
    """
    extra = _extra(row)
    track = extra.get(TRACK_ID)
    event_type = extra.get(EVENT_TYPE)
    if not isinstance(track, int) or isinstance(track, bool):
        return None
    if not isinstance(event_type, str) or event_type == "":
        return None
    vehicle_key = extra.get(VEHICLE_KEY)
    if not isinstance(vehicle_key, str) or vehicle_key == "":
        vehicle_key = None
    crossing = extra.get(CROSSING_TS)
    if not isinstance(crossing, str) or crossing == "":
        crossing = None
    return (row.camera_id, event_type, track, vehicle_key, crossing)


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
    #: A key that names a track but cannot name WHICH CROSSING of it. Such keys still count
    #: — they are real lost sacks — but two of them on one track are indistinguishable, so
    #: the total they contribute to is a floor and not an exact figure. Reporting it as exact
    #: is how two lost sacks were read as one (round three, M-A).
    blurred = False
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
            if not is_discriminating(key):
                blurred = True
    if unidentified == 0:
        return Outstanding(sacks=len(identified), exact=not blurred)
    return Outstanding(sacks=max(len(identified), 1), exact=False)


#: The direction every form of the sentence ends with. One string so a reworded direction
#: cannot end up on the load's page and not on the count sheet.
#:
#: It used to end "…and see Alerts for what failed and when." The dedicated Alerts screen
#: has been removed, so that clause pointed the operator at a page that no longer exists;
#: it is dropped rather than repointed, because the sentence already names what failed and
#: the weighbridge check is the action that actually matters.
_DIRECTION = "Check it against the weighbridge before you use this figure."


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
