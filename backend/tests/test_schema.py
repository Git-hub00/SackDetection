"""SAC-8 AC1: `alembic upgrade head` produces the full TDD §5 schema.

Runs against real PostgreSQL (CI service container / local server). The
migration is applied programmatically to a clean schema, then verified by
reflection — table by table, constraint by constraint.
"""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy import inspect, text

from tests.dbutil import fresh_migrated_engine

pytestmark = pytest.mark.postgres

EXPECTED_TABLES = {
    "loading_areas",
    "cameras",
    "model_versions",
    "sessions",
    "count_events",
    "alerts",
    "media_assets",
    "corrections",
    "uploads",
    "gaps",
    "system_state",
    "session_camera_counts",
    "site_settings",
    "alembic_version",
}


@pytest.fixture(scope="module")
def engine() -> sa.engine.Engine:
    return fresh_migrated_engine(os.environ["DATABASE_URL"])


def test_all_tables_exist(engine: sa.engine.Engine) -> None:
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES


def test_count_events_dedup_unique_constraint(engine: sa.engine.Engine) -> None:
    uniques = inspect(engine).get_unique_constraints("count_events")
    assert any(
        set(u["column_names"]) == {"session_id", "camera_id", "track_id", "type"} for u in uniques
    ), "FS-304 duplicate-suppression UNIQUE constraint missing"


def test_sessions_net_count_is_generated(engine: sa.engine.Engine) -> None:
    columns = {c["name"]: c for c in inspect(engine).get_columns("sessions")}
    assert columns["net_count"].get("computed") is not None, "net_count must be a generated column"
    with engine.begin() as conn:
        session_id = conn.execute(
            text(
                "INSERT INTO sessions (type, vehicle_label, status, mode, loaded_count,"
                " removed_count, notes) VALUES ('LIVE', 'Vehicle 1', 'ACTIVE', 'AUTO', 7, 2, '[]')"
                " RETURNING id"
            )
        ).scalar_one()
        net = conn.execute(
            text("SELECT net_count FROM sessions WHERE id = :id"), {"id": session_id}
        ).scalar_one()
        assert net == 5


def test_indexes_present(engine: sa.engine.Engine) -> None:
    inspector = inspect(engine)
    session_indexes = {i["name"] for i in inspector.get_indexes("sessions")}
    assert "ix_sessions_started_at_desc" in session_indexes
    assert "ix_sessions_status" in session_indexes
    event_indexes = {i["name"] for i in inspector.get_indexes("count_events")}
    assert "ix_count_events_session_ts" in event_indexes
    alert_indexes = {i["name"] for i in inspector.get_indexes("alerts")}
    assert "ix_alerts_unreviewed" in alert_indexes
    media_indexes = {i["name"] for i in inspector.get_indexes("media_assets")}
    assert "ix_media_assets_retention" in media_indexes


def test_partial_indexes_have_where_clauses(engine: sa.engine.Engine) -> None:
    with engine.connect() as conn:
        rows = dict(
            conn.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes"
                    " WHERE indexname IN ('ix_alerts_unreviewed', 'ix_media_assets_retention')"
                )
            ).all()
        )
    assert "reviewed_at IS NULL" in rows["ix_alerts_unreviewed"]
    assert "retention_until IS NOT NULL" in rows["ix_media_assets_retention"]


def test_no_drift_between_models_migration_and_database(engine: sa.engine.Engine) -> None:
    # Drift-lock: the ORM models, the checked-in migration, and the migrated
    # database must be one schema. Any divergence fails here permanently.
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.models import Base

    with engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diffs == [], f"model/migration drift detected: {diffs}"


def test_confidence_and_progress_are_real_not_double(engine: sa.engine.Engine) -> None:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT table_name, column_name, data_type FROM information_schema.columns"
                " WHERE (table_name, column_name) IN"
                " (('count_events','confidence'), ('uploads','progress'))"
            )
        ).all()
    assert {(r.table_name, r.data_type) for r in rows} == {
        ("count_events", "real"),
        ("uploads", "real"),
    }


def test_sessions_started_at_index_is_desc(engine: sa.engine.Engine) -> None:
    with engine.connect() as conn:
        indexdef = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_sessions_started_at_desc'")
        ).scalar_one()
    assert "started_at DESC" in indexdef


def test_required_defaults(engine: sa.engine.Engine) -> None:
    with engine.begin() as conn:
        area_id = conn.execute(
            text("INSERT INTO loading_areas (name) VALUES ('Area A') RETURNING id")
        ).scalar_one()
        camera = conn.execute(
            text(
                "INSERT INTO cameras (name, area_id, stream_url)"
                " VALUES ('Cam 1', :a, 'rtsp://cam') RETURNING status, below_floor,"
                " recording_policy, is_primary"
            ),
            {"a": area_id},
        ).one()
    assert tuple(camera) == ("UNREACHABLE", False, "OFF", False)
