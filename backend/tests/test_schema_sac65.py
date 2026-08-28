"""SAC-65 — the schema additions, held to what the DATABASE does with them.

Every assertion here runs against a database that `alembic upgrade head` built, and
every insert is raw SQL rather than an ORM model. Both choices are load-bearing:

* A test that read the model classes would pass on a migration that was never written,
  and the migration is what production runs. `test_schema.py` locks the models, the
  migration and the database into one schema (`test_no_drift_...`); this file checks the
  half of the story that reflection cannot see — what happens when a row breaks a rule.
* An insert made through the ORM carries the Python-side `default=` on every column, so
  the `server_default` never fires and a table with no defaults at all would pass a
  defaults test. Naming only the columns a caller must supply is the only way to find out
  what the database itself puts in the rest.

One test breaks that rule on purpose — `site_settings.updated_at` has an `onupdate`, which
lives in SQLAlchemy and not in the database, so the write path is the thing under test
there. It still reads the stored row back with raw SQL.

What is being defended, table by table:

`session_camera_counts` is the per-camera tally a load's single figure is consolidated
from, so three of its properties are arithmetic the rest of the product trusts blindly —
`net_count` is the database's subtraction and not an application's, one camera holds
exactly one row per load, and a deleted load leaves none behind. `site_settings` is one
row because the database says so, not because the code that writes it is careful.
"""

from __future__ import annotations

import os
from datetime import datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


# ── Fixture rows. Unique names per call: `loading_areas.name` is UNIQUE, and a test
#    that silently reused another test's area would be asserting about its rows. ──


def _area(conn: sa.Connection, note: str | None = None) -> int:
    return conn.execute(
        sa.text("INSERT INTO loading_areas (name, note) VALUES (:name, :note) RETURNING id"),
        {"name": f"bay-{uuid4().hex[:8]}", "note": note},
    ).scalar_one()


def _camera(conn: sa.Connection, area_id: int) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO cameras (name, area_id, stream_url)"
            " VALUES (:name, :area, 'rtsp://cam/sac65') RETURNING id"
        ),
        {"name": f"cam-{uuid4().hex[:8]}", "area": area_id},
    ).scalar_one()


def _session(conn: sa.Connection, area_id: int) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO sessions (type, area_id, vehicle_label, status)"
            " VALUES ('LIVE', :area, 'Vehicle 1', 'ACTIVE') RETURNING id"
        ),
        {"area": area_id},
    ).scalar_one()


def _tally(
    conn: sa.Connection, session_id: int, camera_id: int, loaded: int = 0, removed: int = 0
) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO session_camera_counts (session_id, camera_id, loaded_count,"
            " removed_count) VALUES (:s, :c, :loaded, :removed) RETURNING id"
        ),
        {"s": session_id, "c": camera_id, "loaded": loaded, "removed": removed},
    ).scalar_one()


# ── net_count ───────────────────────────────────────────────────────────────


class TestTheDatabaseDoesTheSubtraction:
    """`net_count` is the figure the consolidation compares across cameras.

    A subtraction the application performs is one that some writer eventually gets wrong
    while every screen goes on displaying it with total confidence — a wrong net looks
    exactly like a right one. So it is a generated column, and these tests hold it to the
    property that makes that worth doing: nothing outside the database can set it, and it
    cannot fall out of step with the two columns it comes from.
    """

    def test_five_loaded_and_two_removed_reads_back_as_three(
        self, engine: sa.engine.Engine
    ) -> None:
        with engine.begin() as conn:
            area = _area(conn)
            tally = _tally(conn, _session(conn, area), _camera(conn, area), loaded=5, removed=2)
            assert (
                conn.execute(
                    sa.text("SELECT net_count FROM session_camera_counts WHERE id = :i"),
                    {"i": tally},
                ).scalar_one()
                == 3
            )

    def test_it_follows_an_update_of_its_inputs_with_nobody_touching_it(
        self, engine: sa.engine.Engine
    ) -> None:
        # The realistic failure is not the insert, it is the twentieth count of a load:
        # an UPDATE that bumps loaded_count and forgets net_count. There is no such
        # forgetting available here.
        with engine.begin() as conn:
            area = _area(conn)
            tally = _tally(conn, _session(conn, area), _camera(conn, area), loaded=5, removed=2)
            conn.execute(
                sa.text(
                    "UPDATE session_camera_counts SET loaded_count = 9, removed_count = 4"
                    " WHERE id = :i"
                ),
                {"i": tally},
            )
            assert (
                conn.execute(
                    sa.text("SELECT net_count FROM session_camera_counts WHERE id = :i"),
                    {"i": tally},
                ).scalar_one()
                == 5
            )

    def test_a_caller_cannot_write_it_directly(self, engine: sa.engine.Engine) -> None:
        with engine.begin() as conn:
            area = _area(conn)
            session_id, camera_id = _session(conn, area), _camera(conn, area)
        with engine.connect() as conn:
            with pytest.raises(sa.exc.DatabaseError) as raised:
                conn.execute(
                    sa.text(
                        "INSERT INTO session_camera_counts (session_id, camera_id,"
                        " loaded_count, removed_count, net_count) VALUES (:s, :c, 1, 0, 99)"
                    ),
                    {"s": session_id, "c": camera_id},
                )
            conn.rollback()
        assert "generated column" in str(raised.value)

    def test_it_is_stored_rather_than_recomputed_on_every_read(
        self, engine: sa.engine.Engine
    ) -> None:
        # `attgenerated = 's'` is STORED. The consolidation reads this column for every
        # camera of every load on the dashboard, so it is written once per count rather
        # than recomputed per read — and it matches how `sessions.net_count` is declared,
        # which is what keeps the two comparable.
        with engine.connect() as conn:
            assert (
                conn.execute(
                    sa.text(
                        "SELECT a.attgenerated FROM pg_attribute a JOIN pg_class c"
                        " ON c.oid = a.attrelid WHERE c.relname = 'session_camera_counts'"
                        " AND a.attname = 'net_count'"
                    )
                ).scalar_one()
                == "s"
            )


# ── one row per camera per load ─────────────────────────────────────────────


class TestOneTallyPerCameraPerLoad:
    """With two rows for one camera, MAX over the rows could return the stale one and a
    per-camera breakdown would list the same camera twice with different numbers. The
    writers upsert on this key; the constraint is what makes that true rather than
    intended."""

    def test_a_second_row_for_the_same_camera_is_rejected(self, engine: sa.engine.Engine) -> None:
        with engine.begin() as conn:
            area = _area(conn)
            session_id, camera_id = _session(conn, area), _camera(conn, area)
            _tally(conn, session_id, camera_id, loaded=4)
        with engine.connect() as conn:
            with pytest.raises(IntegrityError) as raised:
                _tally(conn, session_id, camera_id, loaded=7)
            conn.rollback()
        # Named, so this cannot pass because some other constraint happened to fire.
        assert "uq_session_camera_counts_session_camera" in str(raised.value)

    def test_a_second_camera_on_the_same_load_is_allowed(self, engine: sa.engine.Engine) -> None:
        # The cross-check IS several cameras tallying one load, so a constraint that
        # rejected the second camera would be worse than none: it would forbid the
        # feature while looking like a safety measure.
        with engine.begin() as conn:
            area = _area(conn)
            session_id = _session(conn, area)
            _tally(conn, session_id, _camera(conn, area), loaded=47)
            _tally(conn, session_id, _camera(conn, area), loaded=44)
            nets = conn.execute(
                sa.text(
                    "SELECT net_count FROM session_camera_counts WHERE session_id = :s"
                    " ORDER BY net_count DESC"
                ),
                {"s": session_id},
            ).scalars()
            assert list(nets) == [47, 44]

    def test_the_load_lookup_has_its_own_index(self, engine: sa.engine.Engine) -> None:
        # "Every camera's tally for THIS load" is on the path of every load view.
        with engine.connect() as conn:
            indexes = conn.execute(
                sa.text(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'session_camera_counts'"
                )
            ).scalars()
        assert "ix_session_camera_counts_session_id" in set(indexes)


# ── deleting things ─────────────────────────────────────────────────────────


class TestDeletingALoadOrACamera:
    def test_deleting_a_load_takes_its_per_camera_tallies_with_it(
        self, engine: sa.engine.Engine
    ) -> None:
        # ON DELETE CASCADE on session_id, and the reason it is safe here is that these rows
        # are a projection: the durable record of what was counted is `count_events`. A tally
        # left behind would keep appearing in per-camera aggregates belonging to a load that
        # no longer exists.
        with engine.begin() as conn:
            area = _area(conn)
            session_id = _session(conn, area)
            _tally(conn, session_id, _camera(conn, area), loaded=3)
            _tally(conn, session_id, _camera(conn, area), loaded=2)
            assert self._tally_count(conn, session_id) == 2
            conn.execute(sa.text("DELETE FROM sessions WHERE id = :s"), {"s": session_id})
            assert self._tally_count(conn, session_id) == 0

    def test_deleting_a_camera_a_load_still_credits_keeps_the_tally(
        self, engine: sa.engine.Engine
    ) -> None:
        # SAC-124: no foreign key on `camera_id` any more. The owner chose that any camera is
        # removable and its count history stays, so deleting a camera a load still credits
        # SUCCEEDS and the tally SURVIVES, keeping the camera_id that answers "which camera
        # counted these 47?" — by number, read back through the OUTER JOIN in
        # `services.counts.load_tallies`, once the camera's name is gone. (This used to raise
        # IntegrityError; the RESTRICT it relied on was dropped in f8c1a4b7e2d9.)
        with engine.begin() as conn:
            area = _area(conn)
            camera_id = _camera(conn, area)
            session_id = _session(conn, area)
            _tally(conn, session_id, camera_id, loaded=47)
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM cameras WHERE id = :c"), {"c": camera_id})
        with engine.connect() as conn:
            assert (
                conn.execute(
                    sa.text("SELECT count(*) FROM cameras WHERE id = :c"), {"c": camera_id}
                ).scalar_one()
                == 0
            ), "the camera is gone"
            assert (
                conn.execute(
                    sa.text(
                        "SELECT net_count FROM session_camera_counts"
                        " WHERE session_id = :s AND camera_id = :c"
                    ),
                    {"s": session_id, "c": camera_id},
                ).scalar_one()
                == 47
            ), "its tally survives, still naming the camera by id"

    @staticmethod
    def _tally_count(conn: sa.Connection, session_id: int) -> int:
        return conn.execute(
            sa.text("SELECT count(*) FROM session_camera_counts WHERE session_id = :s"),
            {"s": session_id},
        ).scalar_one()


# ── site_settings ───────────────────────────────────────────────────────────


class TestSiteSettingsHoldsExactlyOneRow:
    """A settings table that CAN hold two rows eventually does, and the second row is
    invisible: readers take the first one they find and do not all order the same way, so
    the site name starts depending on which screen you are on. `CHECK (id = 1)` turns
    that into a failed write at the moment somebody makes the mistake."""

    def test_the_migration_left_one_row_carrying_the_declared_defaults(
        self, engine: sa.engine.Engine
    ) -> None:
        with engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT id, site_name, auto_start_loads, clip_retention_days, updated_at"
                    " FROM site_settings"
                )
            ).all()
        assert len(rows) == 1
        row = rows[0]
        # 90, not 30: FS-904 promises 90 days and a site that never opens Settings has
        # to get what the specification promised. Swept video cannot be recovered.
        assert (row.id, row.site_name, row.auto_start_loads, row.clip_retention_days) == (
            1,
            "Sack Count",
            True,
            90,
        )
        assert row.updated_at is not None

    def test_a_row_with_id_2_is_rejected(self, engine: sa.engine.Engine) -> None:
        with engine.connect() as conn:
            with pytest.raises(IntegrityError) as raised:
                conn.execute(sa.text("INSERT INTO site_settings (id) VALUES (2)"))
            conn.rollback()
        assert "ck_site_settings_single_row" in str(raised.value)

    def test_a_second_row_cannot_reuse_id_1_either(self, engine: sa.engine.Engine) -> None:
        # The CHECK alone would not be enough — it is the CHECK plus the primary key that
        # make "exactly one row" a database fact rather than two thirds of one.
        with engine.connect() as conn:
            with pytest.raises(IntegrityError) as raised:
                conn.execute(sa.text("INSERT INTO site_settings (id) VALUES (1)"))
            conn.rollback()
        assert "site_settings_pkey" in str(raised.value)

    def test_the_one_row_is_editable_in_place(self, engine: sa.engine.Engine) -> None:
        # `PUT /api/site` updates this row; the CHECK constrains `id` and must not stand
        # in the way of editing anything else on it.
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE site_settings SET site_name = 'Krishna Mill',"
                    " auto_start_loads = false, clip_retention_days = 7 WHERE id = 1"
                )
            )
        with engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT site_name, auto_start_loads, clip_retention_days FROM site_settings"
                )
            ).one()
        assert (row.site_name, row.auto_start_loads, row.clip_retention_days) == (
            "Krishna Mill",
            False,
            7,
        )
        # Left as the shipped defaults for whatever runs next in this module.
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE site_settings SET site_name = 'Sack Count',"
                    " auto_start_loads = true, clip_retention_days = 90 WHERE id = 1"
                )
            )

    def test_updated_at_is_stamped_by_sqlalchemy_and_not_by_the_database(
        self, engine: sa.engine.Engine
    ) -> None:
        """`updated_at` has an `onupdate`, and an `onupdate` is not a trigger.

        SQLAlchemy puts `now()` into the UPDATE it emits, so a write through the ORM or
        Core carries the database's clock — but a raw `UPDATE site_settings SET ...` from
        psql or from a migration's `op.execute` leaves the old timestamp standing. This
        test pins both halves, because a stale `updated_at` is invisible: it reads exactly
        like a setting nobody has touched. `uploads.updated_at` works the same way.
        """
        from app.models.tables import SiteSettings

        def stamp() -> datetime:
            with engine.connect() as conn:
                stored = conn.execute(sa.text("SELECT updated_at FROM site_settings")).scalar_one()
            assert isinstance(stored, datetime)
            return stored

        # `now()` is transaction start time, so each write needs its own transaction for
        # the comparison to mean anything.
        first = stamp()
        with engine.begin() as conn:
            conn.execute(sa.update(SiteSettings).values(site_name="Krishna Mill"))
        through_orm = stamp()
        assert through_orm > first

        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE site_settings SET site_name = 'Sack Count' WHERE id = 1"))
        after_raw_sql = stamp()
        assert after_raw_sql == through_orm


# ── defaults ────────────────────────────────────────────────────────────────


class TestDefaultsLandAsDeclared:
    """Every insert below names ONLY the columns a caller must supply. What comes back is
    what the database chose, which is what a row written by code that predates these
    columns will get."""

    def test_a_camera_is_rtsp_and_does_not_count_sacks_until_told_to(
        self, engine: sa.engine.Engine
    ) -> None:
        # 'RTSP' rather than NULL because every camera in the table today is CCTV, so the
        # backfill has a right answer; false rather than true because a camera silently
        # joining the count would change a mill's numbers without anybody choosing it.
        with engine.begin() as conn:
            camera_id = _camera(conn, _area(conn))
            row = conn.execute(
                sa.text("SELECT kind, counts_sacks, is_primary FROM cameras WHERE id = :c"),
                {"c": camera_id},
            ).one()
        assert (row.kind, row.counts_sacks) == ("RTSP", False)
        # `is_primary` is a different question (whose picture is the area's main view) and
        # is untouched by this migration.
        assert row.is_primary is False

    def test_a_loading_point_with_no_note_written_stores_null_not_empty_text(
        self, engine: sa.engine.Engine
    ) -> None:
        # NULL and '' are different states on the screen: one leaves the line out, the
        # other draws a blank one under the name, which reads as a note that was lost.
        with engine.begin() as conn:
            area_id = conn.execute(
                sa.text("INSERT INTO loading_areas (name) VALUES (:n) RETURNING id"),
                {"n": f"bay-{uuid4().hex[:8]}"},
            ).scalar_one()
            assert (
                conn.execute(
                    sa.text("SELECT note FROM loading_areas WHERE id = :a"), {"a": area_id}
                ).scalar_one()
                is None
            )

    def test_a_note_that_was_written_comes_back_verbatim(self, engine: sa.engine.Engine) -> None:
        with engine.begin() as conn:
            area_id = _area(conn, note="Front weighbridge side")
            assert (
                conn.execute(
                    sa.text("SELECT note FROM loading_areas WHERE id = :a"), {"a": area_id}
                ).scalar_one()
                == "Front weighbridge side"
            )

    def test_a_new_tally_starts_at_zero_and_has_not_counted_yet(
        self, engine: sa.engine.Engine
    ) -> None:
        # 0 rather than NULL for the counters: a camera that is counting and has seen
        # nothing has counted zero, and a blank there reads as a number that went missing.
        # NULL for `last_count_at`, because "attached to this load and has contributed
        # nothing so far" is exactly the state the cross-check needs to be able to name.
        with engine.begin() as conn:
            area = _area(conn)
            tally = conn.execute(
                sa.text(
                    "INSERT INTO session_camera_counts (session_id, camera_id)"
                    " VALUES (:s, :c) RETURNING id"
                ),
                {"s": _session(conn, area), "c": _camera(conn, area)},
            ).scalar_one()
            row = conn.execute(
                sa.text(
                    "SELECT loaded_count, removed_count, net_count, last_count_at"
                    " FROM session_camera_counts WHERE id = :i"
                ),
                {"i": tally},
            ).one()
        assert (row.loaded_count, row.removed_count, row.net_count) == (0, 0, 0)
        assert row.last_count_at is None
