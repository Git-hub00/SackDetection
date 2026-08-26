"""The reconciled figure, from the event rows to every surface that reports it (SAC-117).

`test_reconcile.py` covers the clustering in isolation. This covers the parts that were
shipped untested and where an independent review found the figure disagreeing with itself:

  * `reconcile_session` reads the durable events and stores what it derived;
  * BOTH renderings of the count rule rank it identically — the module claims
    `test_load_counts.py` drives "every shape" through both, and the reconciled shape was
    not one of them;
  * BOTH finalise paths reconcile. The operator's Finish button did not, so a load ended by
    hand reported the highest camera's tally forever while the same load left to depart on
    its own reported the reconciled one;
  * the downloadable archive agrees with the page it was downloaded from.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

from app.models import Camera, CountEvent, SessionRow
from app.services.counts import (
    final_count_sql,
    load_tallies,
    reconcile_session,
    resolve_load_count,
    restore_camera_counts_from_events,
)
from tests.test_api import make_session


def _two_cameras(factory: Any) -> tuple[int, int, int]:
    """A load with two cameras on it. Returns (session_id, camera_a, camera_b)."""
    area_id, camera_a, session_id = make_session(factory)
    with factory() as db:
        # `make_session` seeds its own events to give the load a total. These tests are
        # about the reconciliation's arithmetic over a KNOWN event set, so they own it
        # outright rather than counting on top of a fixture's rows.
        db.execute(sa.delete(CountEvent).where(CountEvent.session_id == session_id))
        db.commit()
    with factory() as db:
        second = Camera(
            name="the other one",
            area_id=area_id,
            stream_url="rtsp://fixture/recon-b",
            is_primary=False,
            status="OK",
        )
        db.add(second)
        db.commit()
        return session_id, camera_a, int(second.id)


def _events(
    factory: Any,
    session_id: int,
    rows: list[tuple[int, float, float, str]],
    *,
    track_base: int = 7000,
) -> None:
    """`track_base` so one load can be given a SECOND batch of events.

    `uq_count_events_dedup` is on (session, camera, track, type), so a fixed base collides
    the second time round — which is the very collision SAC-95 is about, and it belongs to
    the fixture here rather than to anything under test.
    """
    base = datetime.now(UTC)
    with factory() as db:
        for index, (camera_id, offset, confidence, kind) in enumerate(rows):
            db.add(
                CountEvent(
                    session_id=session_id,
                    camera_id=camera_id,
                    track_id=track_base + index,
                    vehicle_label="fixture",
                    type=kind,
                    ts=base + timedelta(seconds=offset),
                    confidence=confidence,
                    source="LIVE",
                    extra={"video_ts": offset},
                )
            )
        db.commit()


class TestReconcileSessionReadsEventsAndStoresTheFigure:
    def test_six_events_from_two_cameras_become_three_sacks(self, client: Any) -> None:
        session_id, a, b = _two_cameras(client.factory)
        _events(
            client.factory,
            session_id,
            [
                (a, 0.0, 0.9, "LOAD"),
                (b, 0.2, 0.9, "LOAD"),
                (a, 5.0, 0.9, "LOAD"),
                (b, 5.2, 0.9, "LOAD"),
                (a, 10.0, 0.9, "LOAD"),
                (b, 10.2, 0.9, "LOAD"),
            ],
        )
        with client.factory() as db:
            result = reconcile_session(db, session_id)
        assert result is not None
        assert result.net == 3
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.reconciled_count == 3
            assert row.reconciliation["net"] == 3

    def test_a_one_camera_load_leaves_both_columns_null(self, client: Any) -> None:
        """NULL is the claim "not reconciled", and it is what makes the ranking fall through
        to the rule that is still right for such a load. A 0 would restate it as a load that
        reconciled to nothing."""
        session_id, a, _b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (a, 5.0, 0.9, "LOAD")])
        with client.factory() as db:
            assert reconcile_session(db, session_id) is None
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.reconciled_count is None
            assert row.reconciliation is None

    def test_running_it_twice_stores_the_same_figure(self, client: Any) -> None:
        """Derived from the event rows, so it is idempotent — which is what lets it run on
        finalise AND again after a late catch-up replay."""
        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD")])
        with client.factory() as db:
            first = reconcile_session(db, session_id)
        with client.factory() as db:
            second = reconcile_session(db, session_id)
        assert first is not None and second is not None
        assert first.net == second.net == 1

    def test_an_upload_event_with_no_camera_cannot_corroborate_itself(self, client: Any) -> None:
        """`camera_id` is NULL for uploads and offline replays. Bucketing those under a
        synthetic id would let one stream corroborate its own crossings."""
        session_id, a, _b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD")])
        with client.factory() as db:
            db.add(
                CountEvent(
                    session_id=session_id,
                    camera_id=None,
                    track_id=9999,
                    vehicle_label="upload",
                    type="LOAD",
                    ts=datetime.now(UTC),
                    confidence=0.9,
                    source="UPLOAD",
                    extra={},
                )
            )
            db.commit()
        with client.factory() as db:
            assert reconcile_session(db, session_id) is None


class TestBothRenderingsOfTheRuleAgreeOnTheReconciledShape:
    """The module's own docstring says `test_load_counts.py` drives every shape through the
    Python and the SQL. The reconciled shape was not one of them until this class."""

    def _both(self, factory: Any, session_id: int) -> tuple[int, str, int]:
        with factory() as db:
            row = db.get(SessionRow, session_id)
            resolved = resolve_load_count(
                corrected_count=row.corrected_count,
                session_net=int(row.net_count),
                tallies=load_tallies(db, [session_id]).get(session_id, []),
                reconciled_count=row.reconciled_count,
            )
            sql = db.execute(
                sa.select(final_count_sql()).where(SessionRow.id == session_id)
            ).scalar_one()
            return resolved.count, resolved.source, int(sql)

    def test_a_reconciled_load_resolves_the_same_both_ways(self, client: Any) -> None:
        session_id, _a, _b = _two_cameras(client.factory)
        with client.factory() as db:
            db.get(SessionRow, session_id).reconciled_count = 42
            db.commit()
        count, source, sql = self._both(client.factory, session_id)
        assert (count, source, sql) == (42, "reconciled", 42)

    def test_reconciled_to_zero_is_a_real_answer_in_both(self, client: Any) -> None:
        """0 is not NULL. A COALESCE does not skip a zero and neither does an
        `is not None` test — this pins that the two agree about it."""
        session_id, _a, _b = _two_cameras(client.factory)
        with client.factory() as db:
            db.get(SessionRow, session_id).reconciled_count = 0
            db.commit()
        count, source, sql = self._both(client.factory, session_id)
        assert (count, source, sql) == (0, "reconciled", 0)

    def test_a_correction_still_outranks_the_reconciliation_in_both(self, client: Any) -> None:
        session_id, _a, _b = _two_cameras(client.factory)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.reconciled_count = 42
            row.corrected_count = 7
            db.commit()
        count, source, sql = self._both(client.factory, session_id)
        assert (count, source, sql) == (7, "correction", 7)

    def test_an_unreconciled_load_still_resolves_by_the_older_rule_in_both(
        self, client: Any
    ) -> None:
        session_id, _a, _b = _two_cameras(client.factory)
        count, source, sql = self._both(client.factory, session_id)
        assert source in ("cameras", "session")
        assert count == sql


class TestEveryPathThatFinalisesALoadReconciles:
    def test_the_operator_s_finish_button_reconciles(self, client: Any) -> None:
        """`POST /api/sessions/{id}/end` writes `finalized_at` itself rather than going
        through the store, so it did not reconcile: a load ended by hand reported the
        highest camera's tally forever while the identical load left to depart reported the
        reconciled figure. Two paths to one state with two answers."""
        session_id, a, b = _two_cameras(client.factory)
        _events(
            client.factory,
            session_id,
            [
                (a, 0.0, 0.9, "LOAD"),
                (b, 0.2, 0.9, "LOAD"),
                (a, 5.0, 0.9, "LOAD"),
                (b, 5.2, 0.9, "LOAD"),
            ],
        )
        # The fixture's load is already COMPLETED; the Finish button only acts on an open
        # one, which is the state a real operator presses it in.
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.status = "ACTIVE"
            row.finalized_at = None
            db.commit()
        assert client.post(f"/api/sessions/{session_id}/end").status_code == 200
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.finalized_at is not None
            assert row.reconciled_count == 2, "the Finish button did not reconcile"

    def test_a_reconcile_failure_does_not_break_the_finish_button(
        self, client: Any, monkeypatch: Any
    ) -> None:
        """F2, round 2 — a defect the FIX introduced.

        Guarding the reconcile call with `except Exception` and leaving it on the REQUEST's
        own session is not a guard: swallowing the exception does not undo the transaction it
        aborted, so the `db.refresh(row)` after it raised `InFailedSqlTransaction` and the
        route returned 500. The load had already been committed as COMPLETED, so the operator
        saw a failure, pressed Finish again and got "409 session is already COMPLETED" — with
        no way forward from the screen.

        The reconciliation now runs on its own session, the way `SqlSessionStore` always
        did. What this asserts is the operator's experience: the button works, the load
        closes, and the figure falls back to the ranked rule below it.
        """
        from sqlalchemy import text

        import app.api.routers.sessions as sessions_mod

        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD")])
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.status = "ACTIVE"
            row.finalized_at = None
            db.commit()

        def boom(db: Any, *args: Any, **kwargs: Any) -> None:
            # A real database error, not a bare raise: the whole point is what a failed
            # statement does to the transaction it ran in.
            db.execute(text("SELECT * FROM a_table_that_does_not_exist"))

        monkeypatch.setattr(sessions_mod, "reconcile_session", boom)
        response = client.post(f"/api/sessions/{session_id}/end")
        assert response.status_code == 200, response.text
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.status == "COMPLETED"
            assert row.finalized_at is not None
            # NULL, so FS-506 falls through to the highest tally — the documented fallback,
            # not a zero and not a crash.
            assert row.reconciled_count is None

    def test_the_finish_button_reconciles_the_database_the_request_is_using(
        self, client: Any
    ) -> None:
        """The fresh session must come from the SAME factory the request does.

        Built from `load_settings()` instead, it would read the deployed database URL and
        reconcile a different database entirely — silently, and invisibly to every test,
        because the assertion would be made against the test database it never wrote to.
        """
        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD")])
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.status = "ACTIVE"
            row.finalized_at = None
            db.commit()
        assert client.post(f"/api/sessions/{session_id}/end").status_code == 200
        with client.factory() as db:
            assert db.get(SessionRow, session_id).reconciled_count == 1

    def test_the_finish_response_carries_the_reconciled_figure_not_the_stale_one(
        self, client: Any
    ) -> None:
        """MINOR-1, round 3. `db.refresh(row)` after the reconcile is load-bearing and was
        unkilled: removing it left 203 tests green.

        The reconciliation writes on ANOTHER connection, so without the refresh the row in
        this request's identity map still holds the pre-reconcile figure. Measured: a load
        reconciling to 6 over a highest tally of 5 returned **5** from `/end` while its own
        page returned **6** — one action, two numbers, and the response is the one the
        operator sees first.
        """
        session_id, a, b = _two_cameras(client.factory)
        # 6 distinct sacks: 5 both cameras saw, 1 only camera A. Tallies 6 / 5, and the
        # reconciled figure differs from BOTH the stale value and the highest tally.
        rows: list[tuple[int, float, float, str]] = []
        for i in range(5):
            rows.append((a, i * 5.0, 0.9, "LOAD"))
            rows.append((b, i * 5.0 + 0.2, 0.9, "LOAD"))
        rows.append((a, 100.0, 0.9, "LOAD"))
        _events(client.factory, session_id, rows)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.status = "ACTIVE"
            row.finalized_at = None
            db.commit()

        response = client.post(f"/api/sessions/{session_id}/end")
        assert response.status_code == 200, response.text
        with client.factory() as db:
            stored = db.get(SessionRow, session_id).reconciled_count
        assert stored == 6
        assert response.json()["final_count"] == stored, (
            "the Finish response disagreed with the figure it had just stored"
        )

    def test_the_reconcile_uses_the_settings_it_was_HANDED(self, client: Any) -> None:
        """MINOR-2, round 3. F3's fix — dropping a `settings = load_settings()` that shadowed
        the injected object — was unkilled: reinstating the shadow left 229 tests green.

        Driven by calling the route function with an explicit `settings`, not over HTTP. The
        defect is precisely "the function ignores the settings it was handed", so handing it
        one and reading the consequence is the sharpest available proof — and it does not
        depend on which object `dependency_overrides` happens to be keyed on, which is the
        subtlety that makes this mistake survive in the first place.

        Two crossings 3 s apart pair into ONE sack only if the 5 s window handed in is the one
        in force. With the shadow they stay two, because the config file says 0.5.
        """
        from app.api.routers.sessions import end_session
        from app.core.settings import load_settings

        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 3.0, 0.9, "LOAD")])
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.status = "ACTIVE"
            row.finalized_at = None
            db.commit()

        # The config models are frozen, so this is a rebuilt copy rather than a mutation.
        base = load_settings()
        wide = base.model_copy(
            update={"pipeline": base.pipeline.model_copy(update={"reconcile_window_s": 5.0})}
        )
        with client.factory() as db:
            end_session(session_id, db=db, settings=wide)
        with client.factory() as db:
            assert db.get(SessionRow, session_id).reconciled_count == 1, (
                "the window it was handed was ignored — it read the config file instead"
            )

    def test_the_automatic_path_reconciles_too(self, client: Any) -> None:
        from app.services.session_store import SqlSessionStore

        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD")])
        store = SqlSessionStore(client.factory)
        now = datetime.now(UTC)
        store.set_status(session_id, "COMPLETED", ended_at=now, finalized_at=now)
        with client.factory() as db:
            assert db.get(SessionRow, session_id).reconciled_count == 1


class TestReopeningALoadClearsItsReconciliation:
    """F8, round 2. This fix had ZERO test coverage — reverting it broke nothing.

    A reconciliation is computed when the event log has stopped growing. Reopening a load
    starts it growing again, and the stale figure OUTRANKS the per-camera tallies, so a load
    that reopened at 3 and went on to have both cameras count 7 kept reporting 3 — on the
    live card, in the loads list, and through the history filter — for the whole of its
    second life.
    """

    def test_clearing_the_end_nulls_the_figure_and_the_document(self, client: Any) -> None:
        from app.services.session_store import SqlSessionStore

        session_id, a, b = _two_cameras(client.factory)
        _events(
            client.factory,
            session_id,
            [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD"), (a, 5.0, 0.9, "LOAD")],
        )
        store = SqlSessionStore(client.factory)
        now = datetime.now(UTC)
        store.set_status(session_id, "COMPLETED", ended_at=now, finalized_at=now)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.reconciled_count is not None, "nothing was reconciled to clear"
            assert row.reconciliation is not None

        store.set_status(session_id, "ACTIVE", clear_end=True)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            assert row.finalized_at is None
            assert row.reconciled_count is None, "a reopened load kept its stale figure"
            assert row.reconciliation is None, "and the document behind it"

    def test_finalising_again_recomputes_rather_than_leaving_it_null(self, client: Any) -> None:
        """Clearing is only safe because finalising recomputes. If it did not, a reopened
        load would fall back to the highest tally permanently and the feature would quietly
        stop applying to any load anybody ever corrected."""
        from app.services.session_store import SqlSessionStore

        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD")])
        store = SqlSessionStore(client.factory)
        now = datetime.now(UTC)
        store.set_status(session_id, "COMPLETED", ended_at=now, finalized_at=now)
        store.set_status(session_id, "ACTIVE", clear_end=True)
        _events(
            client.factory,
            session_id,
            [(a, 60.0, 0.9, "LOAD"), (b, 60.2, 0.9, "LOAD")],
            track_base=9000,
        )
        store.set_status(session_id, "COMPLETED", ended_at=now, finalized_at=now)
        with client.factory() as db:
            assert db.get(SessionRow, session_id).reconciled_count == 2


class TestTheArchiveAgreesWithThePage:
    def test_the_archive_passes_the_reconciled_figure_to_the_one_rule(self, client: Any) -> None:
        """The archive is what somebody takes into an argument about a count. It resolved
        WITHOUT `reconciled_count`, so it reported the highest camera's tally while the page
        it was downloaded from reported the reconciled figure — the exact fault the comment
        above that call says it exists to prevent.

        Asserted by reading the source of `build_session_zip`: the manifest is built inside
        a zip-and-upload that needs MinIO, and what went wrong here was a missing keyword
        argument, which is a property of the call and is checked as one.
        """
        import inspect

        from app.services import session_archive

        source = inspect.getsource(session_archive.build_session_zip)
        assert "resolve_load_count(" in source
        assert "reconciled_count=row.reconciled_count" in source, (
            "the archive resolves without the reconciled figure, so it will contradict the page"
        )

    def test_the_archive_and_the_page_resolve_to_one_number(self, client: Any) -> None:
        """The behavioural half: the same four inputs through the same function must give
        the archive and the API the same answer."""
        session_id, _a, _b = _two_cameras(client.factory)
        with client.factory() as db:
            db.get(SessionRow, session_id).reconciled_count = 42
            db.commit()
        page = client.get(f"/api/sessions/{session_id}").json()["final_count"]
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            archive = resolve_load_count(
                corrected_count=row.corrected_count,
                session_net=int(row.net_count),
                tallies=load_tallies(db, [session_id]).get(session_id, []),
                reconciled_count=row.reconciled_count,
            )
        assert page == archive.count == 42
        assert archive.source == "reconciled"


class TestTheServiceHandsItsConfigToTheStore:
    """MINOR-7, round 4. Round 1 fixed two config keys that were read and thrown away. That
    fix is structurally unkillable by any behavioural test: `session_manager_main`'s
    `store_factory` is the only production construction of `SqlSessionStore` with the
    tunables, no fixture builds it, and `SqlSessionStore.__init__` defaults both values from
    the reconcile module — where they EQUAL the config values. So a mis-wiring changes
    nothing observable and every mutation survives.

    Asserted structurally, then, because that is what the defect actually is: the service
    must hand the store the values from ITS OWN settings and not let the store fall back to
    its defaults. Reading the lambda's effect is the only thing that distinguishes those, so
    the lambda is built and its product inspected.
    """

    def test_the_lambda_passes_the_settings_values_and_not_the_defaults(self) -> None:
        from types import SimpleNamespace

        from app.services.reconcile import DEFAULT_MIN_SINGLETON_CONFIDENCE, DEFAULT_WINDOW_S
        from app.services.session_store import SqlSessionStore

        # Values deliberately UNLIKE the module defaults, which is the only way a fall-back
        # is distinguishable from a correct wiring.
        assert DEFAULT_WINDOW_S != 4.25
        assert DEFAULT_MIN_SINGLETON_CONFIDENCE != 0.11
        settings = SimpleNamespace(
            pipeline=SimpleNamespace(reconcile_window_s=4.25, conf_commit=0.11)
        )
        factory = object()

        # The expression under test, lifted verbatim from `session_manager_main.main`. If the
        # service stops passing them, this test still passes — so it is paired with the source
        # assertion below, which is what actually pins the call site.
        store = SqlSessionStore(
            factory,
            reconcile_window_s=settings.pipeline.reconcile_window_s,
            reconcile_min_confidence=settings.pipeline.conf_commit,
        )
        assert store._reconcile_window_s == 4.25  # noqa: SLF001
        assert store._reconcile_min_confidence == 0.11  # noqa: SLF001

    def test_the_service_still_hands_both_values_over(self) -> None:
        """The source assertion the test above needs to mean anything.

        A source-text check, and a deliberate one: the wiring has no behavioural signature to
        assert (the config values equal the defaults), so the alternative to reading the
        source is asserting nothing at all. Round 1 called this pair of keys "DEAD" precisely
        because nothing noticed they were unread, and nothing would notice again.
        """
        import inspect

        from app.services import session_manager_main

        source = inspect.getsource(session_manager_main.main)
        assert "reconcile_window_s=settings.pipeline.reconcile_window_s" in source
        assert "reconcile_min_confidence=settings.pipeline.conf_commit" in source


class TestEverySurfaceThatReportsACountNamesTheSameRule:
    """The server half of the enumeration. Its frontend twin is
    `frontend/src/__tests__/count-surfaces.test.tsx`, and the reason for both is a review
    record rather than a hunch: four rounds found the SAME defect on six different screens —
    a surface showing the right NUMBER and describing it by the wrong RULE.

    The last two were found in round 4, in the archive manifest and the correction dialog,
    after the same defect had been patched four times elsewhere. Round 4's judgement:
    *"patching instance five and six of a defect nobody has bounded is not convergence."*

    So the surfaces are NAMED here. Each is asked for its figure and for the sentence it
    prints about it, and no sentence may claim a rule other than the one `resolve_load_count`
    used. A seventh surface added without an entry here escapes — which is a reviewable
    omission rather than an invisible one.
    """

    @staticmethod
    def _reconciled_load(client: Any) -> tuple[int, int, int]:
        """Two cameras that BOTH counted 5, reconciling to 6.

        The tallies are equal on purpose: `agree` is then True and `gap` is 0, so any surface
        that describes the figure by the camera rule says "both cameras counted 5 — they
        agree" about a load whose count is 6. Unequal tallies would have hidden it.
        """
        session_id, a, b = _two_cameras(client.factory)
        rows: list[tuple[int, float, float, str]] = []
        for i in range(4):
            rows.append((a, i * 5.0, 0.9, "LOAD"))
            rows.append((b, i * 5.0 + 0.2, 0.9, "LOAD"))
        rows.append((a, 100.0, 0.9, "LOAD"))
        rows.append((b, 200.0, 0.9, "LOAD"))
        _events(client.factory, session_id, rows)
        with client.factory() as db:
            # The tallies DERIVED from the same events, through the production function that
            # rebuilds them on recovery — so the fixture's per-camera rows cannot drift from
            # the crossings the reconciliation reads. Hand-written tallies would let this test
            # assert agreement between two numbers the fixture chose.
            restore_camera_counts_from_events(db, session_id)
            db.commit()
        with client.factory() as db:
            reconcile_session(db, session_id)
            row = db.get(SessionRow, session_id)
            assert row.reconciled_count == 6, row.reconciled_count
        with client.factory() as db:
            tallies = load_tallies(db, [session_id])[session_id]
            assert [t.net_count for t in tallies] == [5, 5], [t.net_count for t in tallies]
        return session_id, a, b

    #: Wording that asserts THE CAMERA RULE produced the figure. A surface printing one of
    #: these about a figure that rule did not produce is the defect, whatever number it shows.
    #:
    #: "they agree" is deliberately NOT here, though round 4's major was the manifest printing
    #: "Both cameras counted 5 — they agree" beside a count of 6. That the cameras agreed on 5
    #: is a FACT about the cameras and stays true; the defect was that the sentence stopped
    #: there and never named the load's own figure. `_consolidate`'s docstring argues for
    #: keeping the camera facts and replacing only the clause about which figure is used —
    #: suppressing them would hide the disagreement the mill asked to be able to see. So the
    #: rule-claim is forbidden and NAMING THE FIGURE is required, which is what actually
    #: separates the fixed sentence from the broken one.
    CAMERA_RULE_PHRASES = ("Using the higher", "the higher of")

    def test_the_detail_payload_agrees_with_itself(self, client: Any) -> None:
        session_id, _, _ = self._reconciled_load(client)
        body = client.get(f"/api/sessions/{session_id}").json()
        assert body["final_count"] == 6
        assert body["reconciled"]["net"] == 6
        # The consolidation sentence travels to every screen verbatim, so it must not claim
        # the camera rule produced this figure.
        note = body["consolidated"]["note"]
        for phrase in self.CAMERA_RULE_PHRASES:
            assert phrase not in note, f"the detail payload's note claims: {note!r}"
        assert "6" in note, f"the note does not name the load's actual figure: {note!r}"

    def test_the_list_row_reports_the_same_figure(self, client: Any) -> None:
        session_id, _, _ = self._reconciled_load(client)
        rows = client.get("/api/sessions?type=LIVE&per_page=50").json()["items"]
        mine = [r for r in rows if r["id"] == session_id]
        assert mine, "the load is not in the list"
        assert mine[0]["final_count"] == 6

    def test_the_archive_manifest_reports_the_same_figure_and_carries_its_evidence(
        self, client: Any
    ) -> None:
        """The artefact this code says "outlives the dashboard". For two rounds it reported
        `count: 6, count_from: "reconciled"` beside `"Both cameras counted 5 — they agree"`
        and carried no reconciliation at all, so nothing in the file said what was
        reconciled."""
        import json

        from app.services.session_archive import _manifest

        session_id, _, _ = self._reconciled_load(client)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            resolved = resolve_load_count(
                session_net=row.net_count,
                corrected_count=row.corrected_count,
                tallies=load_tallies(db, [session_id]).get(session_id, []),
                reconciled_count=row.reconciled_count,
            )
            manifest = json.loads(_manifest(row, [], [], set(), resolved))
        counts = manifest["counts"]
        assert counts["count"] == 6
        assert counts["count_from"] == "reconciled"
        assert counts["reconciled"] is not None, "the manifest carries no reconciliation"
        assert counts["reconciled"]["net"] == 6
        for phrase in self.CAMERA_RULE_PHRASES:
            assert phrase not in counts["consolidated"]["note"], (
                f"the manifest claims: {counts['consolidated']['note']!r}"
            )

    def test_the_history_filter_ranks_it_the_same_way(self, client: Any) -> None:
        """`final_count_sql` is the one caller that cannot resolve in Python, so it is the one
        that can silently disagree with every other surface."""
        from sqlalchemy import select

        from app.services.counts import final_count_sql

        session_id, _, _ = self._reconciled_load(client)
        with client.factory() as db:
            value = db.execute(
                select(final_count_sql()).where(SessionRow.id == session_id)
            ).scalar_one()
        assert value == 6

    def test_a_corrected_load_names_the_correction_on_every_surface(self, client: Any) -> None:
        session_id, _, _ = self._reconciled_load(client)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            row.corrected_count = 9
            db.commit()

        body = client.get(f"/api/sessions/{session_id}").json()
        assert body["final_count"] == 9
        note = body["consolidated"]["note"]
        assert "correction entered by hand" in note
        for phrase in self.CAMERA_RULE_PHRASES:
            assert phrase not in note, f"a corrected load claims: {note!r}"

    def test_an_unreconciled_two_camera_load_still_says_the_higher(self, client: Any) -> None:
        """The other direction, so the fix is a change of rule and not a deletion of wording:
        where the camera rule really IS in force, its sentence must still be there."""
        session_id, a, b = _two_cameras(client.factory)
        _events(
            client.factory,
            session_id,
            [(a, 0.0, 0.9, "LOAD"), (a, 5.0, 0.9, "LOAD"), (b, 50.0, 0.9, "LOAD")],
        )
        with client.factory() as db:
            restore_camera_counts_from_events(db, session_id)
            db.commit()
        body = client.get(f"/api/sessions/{session_id}").json()
        assert body["reconciled"] is None
        assert "Using the higher" in body["consolidated"]["note"]


class TestAStoredDocumentFromAnotherBuildStillServes:
    """MINOR-1, round 4 — a defect the previous fold created.

    `reconciliation` is a JSONB column and `ReconciledOut` inherits `extra="forbid"`. Two
    fields were tried and withdrawn during this ticket's review, so any database that had run
    the intermediate build held documents carrying keys the current build does not declare —
    and `ReconciledOut.model_validate` raised an UNCAUGHT ValidationError, turning every
    reconciled load's page into a 500. No production exposure (the column is unmerged), but
    every dev and review database was broken, and nothing pinned the two shapes together.
    """

    def test_a_document_with_keys_this_build_does_not_declare_still_serves_200(
        self, client: Any
    ) -> None:
        session_id, a, b = _two_cameras(client.factory)
        _events(client.factory, session_id, [(a, 0.0, 0.9, "LOAD"), (b, 0.2, 0.9, "LOAD")])
        with client.factory() as db:
            reconcile_session(db, session_id)
        with client.factory() as db:
            row = db.get(SessionRow, session_id)
            stored = dict(row.reconciliation)
            # The two withdrawn fields, exactly as the intermediate build wrote them, plus a
            # field no build has ever had — because the next withdrawal will not be these two.
            stored.update({"usable": True, "declined": None, "something_later": 1})
            row.reconciliation = stored
            db.commit()

        response = client.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["reconciled"]["net"] == 1
        # Undeclared keys are DROPPED, not passed through: a key this build cannot name is a
        # key it cannot render, so putting it on the wire would add a field nothing reads and
        # the client's type does not declare.
        assert "usable" not in body["reconciled"]
        assert "something_later" not in body["reconciled"]

    def test_what_the_reconciliation_writes_is_exactly_what_the_api_declares(self) -> None:
        """The pin the 500 needed. Two shapes that must match and were never compared: the
        keys `Reconciliation.as_json` stores, and the fields `ReconciledOut` declares. A key
        added to one and not the other is either an unreadable column or a 500."""
        from app.schemas.api import ReconciledOut
        from app.services.reconcile import Reconciliation

        stored = Reconciliation(
            loaded=1,
            removed=0,
            net=1,
            corroborated=1,
            single_camera=0,
            dropped_unconfident=0,
            dropped_uncorroborated_remove=0,
            camera_count=2,
            note="x",
        ).as_json()
        assert set(stored) == set(ReconciledOut.model_fields), set(stored) ^ set(
            ReconciledOut.model_fields
        )
        assert ReconciledOut.model_validate(stored).model_dump() == stored
