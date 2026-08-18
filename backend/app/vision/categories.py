"""SAC-41 · FS-1201: the four things an operator can ask this system to count.

FS-1201 requires that the class, event type, session column and label of each
category be declared together, which is what this module is.

Every surface that has to know about a category — the detector, the trackers, the
overlay, the event committer, the session row, the API, the dashboard — reads it from
here. That is the point of the module. Before it, "which classes exist" was spread
across a `Literal`, two tracker constructors, a colour table and a set of event-type
strings, and adding a fifth would have meant finding all of them.

The reason to insist on that is the operator's actual requirement: **a category whose
checkbox is off must not be detected, drawn or counted.** That is one rule, and one rule
enforced in five places is five chances to enforce it differently. Here it is one table
and a membership test.

## Sack counts events. The other three count individuals.

These are genuinely different questions and the difference cannot be smoothed over:

* A **sack** count answers "how many were loaded onto this vehicle" — a physical event,
  decided by a seven-state machine with dwell thresholds, a bed geometry, ghost
  suppression for cargo that was already there, and REMOVE for a sack taken back off.
* A **human** count cannot mean that. People walk in and out of shot continuously and
  never "settle onto the bed", so there is no loading event to detect. It answers "how
  many different people were seen during this load".

Presenting both as "count" without saying which is which would invite the reading that
14 sacks and 3 people are the same kind of number. They are labelled differently in the
UI for that reason, and `COUNTS_EVENTS` below is what the code branches on rather than
a hard-coded check for the string "sack".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal, get_args

Category = Literal["sack", "human", "vehicle", "animal"]

#: Display order, and the order the checkboxes appear in. Derived from the type so the
#: two cannot drift — a category added to `Category` and forgotten here would otherwise
#: be selectable by the API and invisible in the UI.
ALL_CATEGORIES: tuple[Category, ...] = get_args(Category)

#: The one category counted as loading events rather than as distinct individuals.
COUNTS_EVENTS: frozenset[Category] = frozenset({"sack"})

#: Category → the detection class name that feeds it.
#:
#: `vehicle` maps to `road_vehicle`, not to `vehicle`. The mill model's `vehicle` class
#: is a *session lifecycle* input — a vehicle arriving starts a load and one leaving ends
#: it — and wiring an operator-facing counter to the same name would mean a checkbox
#: could change when loads open and close. The COCO class that answers "how many
#: vehicles came past" is kept separate for that reason.
DETECTION_CLASS: dict[Category, str] = {
    "sack": "sack",
    "human": "human",
    "vehicle": "road_vehicle",
    "animal": "animal",
}

#: Inverse of the above, for going from a detection back to the category it belongs to.
CATEGORY_OF_CLASS: dict[str, Category] = {v: k for k, v in DETECTION_CLASS.items()}

#: Category → the `count_events.type` value. LOAD/REMOVE already exist and belong to
#: sacks; the other three get one event per distinct individual, and the table's
#: existing UNIQUE (session, camera, track, type) is what makes that "distinct" —
#: no second dedup mechanism was added, because two of them would eventually disagree.
EVENT_TYPE: dict[Category, str] = {
    "human": "HUMAN",
    "vehicle": "VEHICLE",
    "animal": "ANIMAL",
}

#: Category → the `sessions` column its total lives in.
SESSION_COLUMN: dict[Category, str] = {
    "sack": "loaded_count",
    "human": "human_count",
    "vehicle": "vehicle_count",
    "animal": "animal_count",
}

#: What the operator is shown. Not derived from the internal name: `road_vehicle` is a
#: safety boundary in the code and a lorry in the loading bay.
LABEL: dict[Category, str] = {
    "sack": "Sacks loaded",
    "human": "People seen",
    "vehicle": "Vehicles seen",
    "animal": "Animals seen",
}

#: What a fresh install counts. All four, because the operator asked for all four; a
#: default of sack-only would make the feature look absent until somebody found the
#: checkboxes. Unselecting is the cheap direction — it makes analysis faster.
DEFAULT_SELECTION: frozenset[Category] = frozenset(ALL_CATEGORIES)

#: Where the selection is stored in `system_state`.
SELECTION_KEY = "detection_categories"


def narrow(values: Iterable[str]) -> frozenset[Category]:
    """Keep only the names that are actually categories.

    A real check at a real boundary, not a typing convenience. The values reaching here
    have come from a JSONB column or from a detector built by another module, and a name
    that is not a category has no counter, no colour and no label — so admitting it would
    produce a tracked object that could never be counted or drawn, which looks exactly
    like the detector having failed.
    """
    wanted = set(values)
    return frozenset(c for c in ALL_CATEGORIES if c in wanted)


def parse_selection(raw: object) -> frozenset[Category]:
    """A stored or posted selection, defensively.

    Returns the DEFAULT on anything unrecognisable rather than raising. The value comes
    out of a JSONB column that a human can edit with psql, and a worker that refused to
    start over a malformed row would take the counting down to protect a checkbox. An
    empty selection, however, is a legitimate choice and is preserved: "count nothing"
    is a thing an operator may mean, and silently substituting "count everything" would
    be the system overriding them.
    """
    if not isinstance(raw, dict):
        return DEFAULT_SELECTION
    selected = raw.get("selected")
    if not isinstance(selected, list):
        return DEFAULT_SELECTION
    known = [c for c in ALL_CATEGORIES if c in selected]
    return frozenset(known)


def to_payload(selection: frozenset[Category]) -> dict[str, list[str]]:
    """The stored form. Sorted into `ALL_CATEGORIES` order so the row is stable —
    a set's iteration order would make an unchanged selection look edited."""
    return {"selected": [c for c in ALL_CATEGORIES if c in selection]}
