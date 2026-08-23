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

## What it deliberately does NOT do

**It says nothing about a clean load.** No alerts, or alerts that are not count-write
failures, and the sentence is ``None`` — not "0 counts were lost", not a green tick. A page
that marks every load trains the mill to scroll past the mark, and then the one that matters
is invisible for the same reason it was before. `test_alert_surface.py` fails if a load with
no such alert gains any sentence at all.

**It does not claim the total is short by exactly N.** One alert row is one failed *attempt*,
and FSD §13's retry queue re-attempts the draft: an attempt that failed and then landed
leaves the row behind as a record of the attempt with the count correct. So the sentence says
what is certainly true — counts here were made and could not be saved, so this total may be
lower than what was counted — and names how many attempts failed. Claiming a precise
shortfall would be a number nobody measured, which is the thing this file exists to refuse.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Protocol

#: Written into ``alerts.extra["fault"]`` by `EventCommitter._raise_system_alert`. The
#: structural marker this module keys on.
COUNT_WRITE_FAULT = "count_write_failed"

#: What that alert's message has always begun with. The fallback for rows written before
#: the marker existed — see the module docstring.
COUNT_WRITE_MESSAGE_PREFIX = "Event write failed"


class AlertRow(Protocol):
    """The three fields read off an alert row.

    A protocol rather than an import of the ORM class: this is called from the API
    serialiser over rows it already holds, and from tests over plain objects. Nothing here
    needs a database session.
    """

    code: str
    message: str
    started_at: datetime
    extra: dict | None


def is_count_write_failure(row: AlertRow) -> bool:
    """True for an alert that says a decided count could not be written.

    ``code == "SYSTEM"`` is checked as well as the marker, not instead of it. SYSTEM is the
    FS-601 code for three unrelated faults (FS-905 storage thresholds, FS-305 write
    failures, FS-504 clock skew), so the code alone is not the fault; and a marker without
    the code would let a future writer file this fault under a code whose banner contradicts
    it.
    """
    if row.code != "SYSTEM":
        return False
    extra = row.extra or {}
    if extra.get("fault") == COUNT_WRITE_FAULT:
        return True
    return row.message.startswith(COUNT_WRITE_MESSAGE_PREFIX)


def count_write_failures(rows: Iterable[AlertRow]) -> list[AlertRow]:
    """This load's count-write failures, oldest first."""
    return sorted(
        (row for row in rows if is_count_write_failure(row)), key=lambda row: row.started_at
    )


def sentence(rows: Sequence[AlertRow]) -> str | None:
    """The load's count-integrity sentence, or None when there is nothing to say."""
    failures = count_write_failures(rows)
    if not failures:
        return None
    subject = (
        "A sack counted on this load could not be saved"
        if len(failures) == 1
        else f"{len(failures)} sacks counted on this load could not be saved"
    )
    return (
        f"{subject}, so this total may be lower than what was counted. "
        "Check it against the weighbridge before you use this figure, "
        "and see Alerts for what failed and when."
    )
