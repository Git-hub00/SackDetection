"""an index for the per-load alert reads — alerts (session_id, code)

Review M1. Two reads look alerts up by load, and neither had an index to use.

`alerts` carried exactly two: `alerts_pkey`, and `ix_alerts_unreviewed (reviewed_at) WHERE
reviewed_at IS NULL` for the FS-604 queue. Nothing else. So every lookup keyed on
`session_id` was a sequential scan of the whole table, and one of them is on the **per-sack
commit path**:

* `EventCommitter._resolve_system_alert` runs on every `committed` count, not only on a
  retry, and `_raise_system_alert` runs on every failure — i.e. when the database is already
  the thing that is struggling.
* `sessions._count_integrity` runs once per page of loads.

Measured on real PostgreSQL with 200 000 rows in `alerts`, `EXPLAIN ANALYZE` on the resolve
lookup gave `Parallel Seq Scan on alerts`, and `EventCommitter.commit()` for one newly
counted sack went from 6.62 ms to 38.61 ms median — **+32 ms per counted sack**. On a machine
whose measured floor is 4.0 fps with one camera, that is throughput, not a micro-benchmark.
And `alerts` only grows: FS-604's own rule is that nothing auto-expires from it.

`(session_id, code)` and not a partial expression index on the JSONB keys, deliberately:

* It is the predicate BOTH readers share. The per-sack lookup adds `extra->>` tests on top,
  and those filter a handful of rows once the composite has cut the table down to one load's
  alerts under one code — a load carries a handful of SYSTEM rows, which is the assumption
  that is true here and was not true of the unbounded read this replaces.
* A partial index whose predicate names `extra->>'fault' = 'count_write_failed'` would be
  smaller and would also be a *second place* the fault marker is written down, silently
  stopping being used the day that string is spelled differently. An index that quietly
  stops applying is a performance regression nobody sees; a composite on two real columns
  cannot fall out of use that way.

## The worst case, where this index does NOT rescue the path

Stated here because a reader of this migration is otherwise told only the good case, and the
justification above rests on an assumption that can stop being true.

**The assumption:** "a load carries a handful of SYSTEM rows", so once `(session_id, code)`
has cut the table down to one load's alerts under one code, the `extra->>` tests filter a
handful. The index is only as selective as that assumption.

**Where it fails:** the cost is continuous in SYSTEM-rows-per-load, not a cliff. When one
load holds a large share of the table's SYSTEM rows, the composite still matches all of them;
every match then costs a heap fetch and a JSONB extraction, and the plan degrades to a
`Gather` over that set. Measured by round three's reviewer at 200 000 rows all on the load
being counted: **+16.7 ms per counted sack with the index present** — against +2.10 ms for
the same table spread over 2 000 loads. Roughly 8× the post-fix cost this change is otherwise
presented as buying, on a machine whose measured floor is 4.0 fps.

That literal shape (200 000 rows on one load) is not reachable today: it would need an alert
per frame for hours, and the SAC-91 coalescing means count-write rows no longer multiply per
retry. What keeps it worth writing down is that `UNCERTAIN_CROSSING` rows are **per crossing**
and FS-604's own rule is that nothing auto-expires — so rows-per-load only grows, and this
index's benefit shrinks as it does. If a load's SYSTEM row count ever becomes large, this
index stops being the fix and the read needs bounding differently.

## Three measurements of the pre-index cost disagree, and none is authoritative

Do not read the "+32 ms" above as a settled figure. Three independent measurements of the
same quantity — added milliseconds per counted sack with no index, on a realistic spread —
exist and do not agree:

| measured by | added per sack, no index |
|---|---|
| round two's review | **+31.99 ms** |
| round three, PR author | **+51.5 ms** |
| round three, reviewer | **+18.6 ms** |

So the honest statement is a **range of roughly +19 ms to +52 ms**, on shared hosts of
unstated and differing parallelism and cache warmth. What all three agree on is the part the
decision actually rests on, and it is reproducible where the absolute numbers are not: the
sign, the plan (`Parallel Seq Scan` without the index, sub-millisecond lookup with it), and
the conclusion that the index is required. This change is justified by the plan, not by any
one of those three numbers.

A fourth measurement is deliberately NOT added here. Another absolute from another host would
narrow nothing and would present as settled a figure the first three show is host-dependent.

Additive and online-safe in intent: a new index on an existing table, no column changes, no
backfill, nothing existing changes meaning. Created without CONCURRENTLY because Alembic runs
migrations in a transaction here and every other index in this schema was created the same
way; on a table this size the lock is brief.
"""

from __future__ import annotations

from alembic import op

revision = "a2c9e15b7d34"
down_revision = "f1b3d76c8e59"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_alerts_session_code", "alerts", ["session_id", "code"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_alerts_session_code", table_name="alerts")
