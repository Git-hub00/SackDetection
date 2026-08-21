"""What a counting flag IS on the upload path, when there is no clip behind it — SAC-79.

`on_uncertainty` was wired in exactly one place: `camera_worker.py`, primary camera,
session open. `uploads.py` persisted `result.notes` and never `result.alerts`, so every
uncertainty the FSM decided during an upload was computed, carried on the result and
dropped when the run ended. Measured on the product owner's own two clips: the replay
raises **six uncertainties per clip** and both upload records read `alert_count: 0`.

That is worse on this path than on any other. An upload is what somebody runs to settle
a disputed live count, so it is the surface where an unmarked wrong number does the most
damage — and it was the one surface where the mark was dropped.

## Why this needed a decision rather than a line

An upload has **no ring buffer**. The live path's callback was written to cut a
twenty-second evidence clip around a wall-clock moment; a file being replayed has no such
moment and nothing to cut from. That is a real constraint, and it is why the wiring was
omitted rather than forgotten.

The shape chosen here is **both halves, each doing the job the other cannot**:

* **An alert row per flagged event** (`alerts`), through the same `AlertService` and the
  same FS-601 catalogue codes the live path uses. This is what makes `alert_count` stop
  being 0, what puts the event in the FS-604 review queue, and what keeps the machine
  record — code, session, moment — identical in shape to a live flag so the two cannot
  drift into two different meanings of "flagged".
* **One note on `sessions.notes`** (`FLAGGED_NOTE_KIND`), because the alert rows are not
  rendered on a load's own page and a record nobody sees is the fault this ticket is
  about, one layer further out. The note is what a person reading the load actually sees.

**The kinds stay separate from SAC-75/76's coverage notes**, deliberately. A coverage note
explains why a count could not be *attempted*; this says a specific event *within* a count
is doubtful. They travel on the same channel and are rendered by different lists in
`frontend/src/components/Caveats.tsx`, because collapsing them would lose exactly the
distinction those tickets were about — and a reader who cannot tell "there was no truck
bed" from "one of these nine carries is wrong" has been told less, not more.

## The absent clip is stated, not implied

An upload flag that looked like a live one, with nothing to open, would be a second and
quieter false impression. So `NO_CLIP_EVIDENCE` goes on every row this path writes, and
the note says it in the operator's words. Both name *this path's* reason — a file is
replayed with nothing recording it — which is not the live path's reason (the product
owner withdrew clips, SAC-57). Two different facts, two different sentences: a blank
evidence field cannot distinguish a decision from a failure, and neither can a borrowed
one.
"""

from __future__ import annotations

from typing import Any, Protocol

#: The note kind for a flagged event on a load's record. **Not** one of SAC-75/76's
#: coverage kinds — see the module docstring, and `FLAGGED_EVENT_NOTE_KINDS` in
#: `Caveats.tsx`, which is the list that renders it.
FLAGGED_NOTE_KIND = "COUNTS_FLAGGED_AS_DOUBTFUL"

#: Written into `alerts.extra` on every uncertainty this path raises, overriding the live
#: path's reason (`AlertService.NO_EVIDENCE`) with the one that is true here. The live
#: rows say the clip was withdrawn; these say there was never a recording to cut from.
#: Distinguishing them is the point: a reviewer who finds no clip on an upload flag must
#: be able to see that as a property of uploads rather than as a lost file.
NO_CLIP_EVIDENCE: dict[str, str] = {
    "evidence": "not_recorded",
    "evidence_reason": (
        "an uploaded file is replayed with nothing recording it, so no clip of this "
        "moment was ever going to exist"
    ),
}

#: Said once in the note, in the operator's words rather than the column's.
NO_CLIP_SENTENCE = (
    "There is no video to watch back for these: an uploaded file is analysed without "
    "anything recording it."
)

#: How many moments the note names before it stops listing them. A note is one sentence
#: under a number, and a two-hour file can flag dozens; a sentence listing forty of them
#: is a sentence nobody finishes, which is the same failure as saying nothing, slower.
MAX_LISTED = 10

#: Plain words for each code the FSM can raise (`counting_fsm.AlertCode`). The operator's
#: vocabulary — sacks and trucks — because the load page is read by the people on the
#: weighbridge, and "UNCERTAIN_EXIT" tells them nothing about why their tally differs.
WORDING: dict[str, str] = {
    "UNCERTAIN_CROSSING": "a sack going onto the truck could not be judged with confidence",
    "UNCERTAIN_EXIT": "a sack coming off the truck could not be judged with confidence",
    "UNCERTAIN_ASSIGNMENT": "a sack could not be told which truck it went onto",
}

#: Used when the FSM grows a code this module has not been taught. Vague, and deliberately
#: not silent: an unrecognised flag still means the count has a doubtful event in it, and
#: dropping it here would rebuild the exact hole SAC-79 is closing. `test_upload_alerts.py`
#: asserts every code the FSM can emit has real wording, so this is a floor and not a
#: resting place.
UNKNOWN_WORDING = "a count could not be judged with confidence"


class FlaggedEvent(Protocol):
    """The four fields read off an FSM alert.

    A protocol rather than an import: `counting_fsm.FsmAlert` lives behind the vision
    stack, and this module is reached from the API process too. `ts` is the position in
    the FILE — the only locator an upload has. The live callback is handed the wall clock
    instead, because a ring buffer is indexed by the real world; there is no wall-clock
    moment in a replay anybody can go and look at.
    """

    code: str
    track_id: int
    ts: float
    detail: str


def alert_message(event: FlaggedEvent) -> str:
    """The one line the FS-604 review queue shows for an upload's flag.

    Carries the position in the video, which the live path's message cannot: a live flag
    is findable by its own timestamp, and an upload's is findable only by where it sits in
    the file the operator uploaded.
    """
    words = WORDING.get(event.code, UNKNOWN_WORDING)
    detail = f" — {event.detail}" if event.detail else ""
    return f"{words} (track {event.track_id}, {event.ts:.1f}s into the uploaded video){detail}"


def flagged_note(events: list[Any]) -> dict[str, Any] | None:
    """The sentence a person sees on the load's own page, or None.

    **None when nothing was flagged**, and that is the load-bearing half. An upload that
    raised no uncertainty gains nothing from this feature: a note on every completed
    analysis would train the mill to scroll past it, and then the one that matters is
    invisible for the same reason it was before.
    """
    if not events:
        return None
    listed = events[:MAX_LISTED]
    moments = "; ".join(
        f"{WORDING.get(event.code, UNKNOWN_WORDING)} on track {event.track_id} "
        f"at {event.ts:.1f}s into the video"
        for event in listed
    )
    remainder = len(events) - len(listed)
    if remainder > 0:
        moments = f"{moments}; and {remainder} more"
    subject = (
        "1 count in this analysis was flagged as doubtful"
        if len(events) == 1
        else f"{len(events)} counts in this analysis were flagged as doubtful"
    )
    return {
        "kind": FLAGGED_NOTE_KIND,
        "message": f"{subject}: {moments}. {NO_CLIP_SENTENCE}",
        "at": None,
    }
