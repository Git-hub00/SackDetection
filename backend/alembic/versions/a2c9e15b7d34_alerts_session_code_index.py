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
