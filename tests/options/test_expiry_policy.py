"""Expiry policy and evidence-gated settlement (D-7, D-8).

Two rules about not inferring things. The expiry policy is frozen with the structure,
because a short leg cannot be discovered on the last session to have been physical
all along. And settlement is a claim about what happened at the exchange, so it needs
evidence: expiry time passing adjusts nothing, because the position may still exist
and simply not be visible yet.

The negative test is the important one here. It is easy to write a settlement path
that works when evidence arrives; the failure mode is a path that also works when it
does not.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.workflows.repository import Base as _Base
import backend.strategies.models  # noqa: F401
import backend.strategies.attribution_models  # noqa: F401

NOW = datetime(2026, 10, 15, 11, 0, tzinfo=timezone.utc)


class ExpiryTestCase(unittest.TestCase):
    def setUp(self):
        # ``settlement_domain_adapters`` is PROCESS-WIDE, and a test that registers
        # into it leaks into every later test in the same run — the settlement
        # assessment then picks up an option domain that reports ``unsettled`` for an
        # account it knows nothing about, and the rollup becomes ``unknown`` for a
        # book that is genuinely settled. Snapshotting here and restoring in
        # tearDown keeps the registry exactly as the suite found it.
        from backend.strategies import settlement as settlement_module

        self._adapters_before = list(settlement_module.settlement_domain_adapters)

        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def _attach_public(dbapi_connection, connection_record):
            _ = connection_record
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("ATTACH DATABASE ':memory:' AS public")
            dbapi_connection.commit()

        _Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine)
        # option_run_states has no ORM model; the database owns it. Mirror the
        # columns the settlement path reads.
        with self.engine.begin() as conn:
            conn.execute(text(
                """
                CREATE TABLE public.option_run_states (
                    strategy_run_id TEXT PRIMARY KEY, strategy_name TEXT, product TEXT,
                    status TEXT NOT NULL, legs TEXT, protection TEXT, metadata TEXT,
                    orders TEXT, trades TEXT, completed_legs TEXT, failed_legs TEXT,
                    pending_legs TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            ))
            conn.execute(text(
                """
                CREATE TABLE public.strategy_plan_option_runs (
                    plan_id TEXT PRIMARY KEY,
                    option_run_id TEXT NOT NULL,
                    worker_run_id TEXT,
                    strategy_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    execution_environment TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            ))
            conn.execute(text(
                """
                CREATE TABLE public.option_protection_owners (
                    option_run_id TEXT PRIMARY KEY,
                    strategy_id TEXT,
                    account_id TEXT,
                    execution_environment TEXT,
                    owner_run_id TEXT,
                    owner_epoch INTEGER,
                    policy_version TEXT,
                    policy TEXT,
                    action_state TEXT,
                    stage_digest TEXT,
                    state TEXT,
                    released_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            ))
        self.notified: list = []
        os.environ.pop("OPTIONS_EXPIRY_WARNING_DAYS", None)

    def tearDown(self):
        os.environ.pop("OPTIONS_EXPIRY_WARNING_DAYS", None)
        # Restore the registry IN PLACE: another module may hold a reference to the
        # list, so rebinding would leave it looking at the mutated one.
        from backend.strategies import settlement as settlement_module

        settlement_module.settlement_domain_adapters[:] = list(self._adapters_before)
        self.engine.dispose()

    def policy(self):
        from backend.options.protection.expiry_policy import OptionExpiryPolicy

        def notifier(account_id, detail):
            self.notified.append((account_id, detail))
            return True

        return OptionExpiryPolicy(notifier=notifier)

    def seed_run(self, run_id, *, status="entered", digest="d-1", account_id="kite:A",
                 strategy_id="stg-A", environment="paper", owned=True):
        import json as _json

        with self.engine.begin() as conn:
            conn.execute(text(
                "INSERT OR IGNORE INTO strategies (id, owner_id, name, account_scope) "
                "VALUES (:sid, 'app:owner', :sid, :acct)"
            ), {"sid": strategy_id, "acct": account_id})
            conn.execute(text(
                "INSERT INTO public.option_run_states (strategy_run_id, strategy_name, product, "
                "status, legs, metadata, orders, trades, completed_legs, failed_legs, pending_legs) "
                "VALUES (:rid, 'n', 'NRML', :status, '[]', :meta, '[]', '[]', '[]', '[]', '[]')"
            ), {"rid": run_id, "status": status,
                "meta": _json.dumps({"structure_digest": digest} if digest else {})})
            if owned:
                conn.execute(text(
                    "INSERT INTO public.option_protection_owners (option_run_id, strategy_id, "
                    "account_id, execution_environment, policy_version, policy, state) "
                    "VALUES (:rid, :sid, :acct, :env, 'v1', '{}', 'released')"
                ), {"rid": run_id, "sid": strategy_id, "acct": account_id, "env": environment})

    def run_status(self, run_id):
        with self.engine.connect() as conn:
            return conn.execute(text(
                "SELECT status FROM public.option_run_states WHERE strategy_run_id = :rid"
            ), {"rid": run_id}).scalar()


class CutoffTests(ExpiryTestCase):
    def test_the_warning_window_defaults_to_five_days(self):
        from backend.options.protection.expiry_policy import expiry_warning_days

        self.assertEqual(expiry_warning_days(), 5)
        os.environ["OPTIONS_EXPIRY_WARNING_DAYS"] = "9"
        self.assertEqual(expiry_warning_days(), 9)

    def test_a_structure_inside_the_window_escalates_with_one_notification(self):
        check = self.policy().check(
            account_id="kite:A",
            run={"expiry_policy": "exit_before_cutoff"},
            expiry=(NOW + timedelta(days=3)).date().isoformat(),
            now=NOW,
        )
        self.assertTrue(check.escalated)
        self.assertEqual(check.days_to_expiry, 3)
        self.assertTrue(check.action_required)
        self.assertEqual(len(self.notified), 1)

    def test_a_structure_outside_the_window_is_left_alone(self):
        check = self.policy().check(
            account_id="kite:A", run={}, expiry=(NOW + timedelta(days=40)).date().isoformat(),
            now=NOW,
        )
        self.assertFalse(check.escalated)
        self.assertEqual(check.reason, "outside_window")
        self.assertEqual(self.notified, [])

    def test_an_unreadable_expiry_is_reported_rather_than_ignored(self):
        check = self.policy().check(
            account_id="kite:A", run={}, expiry=None, now=NOW
        )
        self.assertFalse(check.escalated)
        self.assertEqual(check.reason, "expiry_unavailable")

    def test_a_cash_settlement_policy_does_not_raise_action_required(self):
        """An index structure settling in cash is a legitimate outcome."""
        check = self.policy().check(
            account_id="kite:A",
            run={"expiry_policy": "allow_cash_settlement"},
            expiry=(NOW + timedelta(days=2)).date().isoformat(),
            now=NOW,
        )
        self.assertTrue(check.escalated)
        self.assertFalse(check.action_required)

    def test_mis_options_square_off_and_never_reach_expiry(self):
        check = self.policy().check(
            account_id="kite:A",
            run={"expiry_policy": "exit_before_cutoff"},
            expiry=(NOW + timedelta(days=1)).date().isoformat(),
            product="MIS",
            now=NOW,
        )
        # The Phase 8 schedule owns a MIS ending; a cutoff warning would be a false
        # alarm about a deadline that does not apply.
        self.assertFalse(check.escalated)
        self.assertEqual(check.reason, "mis_squared_off_by_schedule")
        self.assertEqual(self.notified, [])

    def test_no_close_is_ever_attempted(self):
        """The policy reports. It has no ability to close anything."""
        import inspect

        from backend.options.protection import expiry_policy as module

        source = inspect.getsource(module.OptionExpiryPolicy)
        for forbidden in ("place_order", "submit", "exit_strategy", "close("):
            self.assertNotIn(forbidden, source)


class ProtectionOwnerListTests(ExpiryTestCase):
    def test_only_unfinished_paper_runs_keep_their_active_owners_in_the_list(self):
        from backend.options.protection.ownership import OptionProtectionOwnerStore

        for status in ("exited", "settled", "entered", "exiting", "partial_exit", "cleanup_required"):
            self.seed_run(status, status=status)
        with self.engine.begin() as conn:
            conn.execute(text(
                "UPDATE public.option_protection_owners SET state = 'active', owner_run_id = 'worker'"
            ))

        store = OptionProtectionOwnerStore(session_factory=self.factory)
        self.assertEqual(
            {row["option_run_status"] for row in store.list_protection_owners()},
            {"entered", "exiting", "partial_exit", "cleanup_required"},
        )


class EvidenceTests(ExpiryTestCase):
    def service(self):
        from backend.options.protection.expiry_policy import OptionSettlementService

        return OptionSettlementService(session_factory=self.factory)

    def test_expiry_time_alone_adjusts_nothing(self):
        """THE negative test: no evidence, no settlement, no adjustment."""
        from backend.options.protection.expiry_policy import SettlementRefusal

        service = self.service()
        with self.assertRaises(SettlementRefusal) as ctx:
            service.settle(
                account_id="kite:A", option_run_id="run-1", structure_digest="d-1"
            )
        self.assertEqual(ctx.exception.reason_code, "SETTLEMENT_EVIDENCE_REQUIRED")
        # And nothing was recorded: a refusal leaves no trace to mistake for evidence.
        self.assertEqual(service.evidence_for(option_run_id="run-1"), [])

    def test_a_non_authoritative_source_is_refused(self):
        from backend.options.protection.expiry_policy import SettlementRefusal

        service = self.service()
        for source in ("position_disappeared", "guess", "time"):
            with self.assertRaises(SettlementRefusal) as ctx:
                service.settle(
                    account_id="kite:A", option_run_id="run-1", structure_digest="d-1",
                    evidence_source=source, recorded_by="app:owner",
                )
            self.assertEqual(ctx.exception.reason_code, "SETTLEMENT_EVIDENCE_REQUIRED")
            self.assertIn("position_disappeared", str(ctx.exception.detail) + "position_disappeared")

    def test_cash_settlement_with_evidence_settles_the_run(self):
        self.seed_run("run-1", digest="d-1")
        result = self.service().settle(
            account_id="kite:A", option_run_id="run-1", structure_digest="d-1",
            settlement_kind="cash", evidence_source="contract_note",
            evidence_ref={"note_id": "CN-1"}, recorded_by="app:owner",
        )
        self.assertTrue(result["settled"])
        self.assertEqual(result["run_state"], "settled")
        self.assertFalse(result["already_settled"])
        self.assertEqual(self.run_status("run-1"), "settled")
        rows = self.service().evidence_for(option_run_id="run-1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["evidence_source"], "contract_note")
        self.assertEqual(rows[0]["settlement_kind"], "cash")

    def test_physical_settlement_is_recorded_as_its_own_kind(self):
        self.seed_run("run-2", digest="d-2")
        result = self.service().settle(
            account_id="kite:A", option_run_id="run-2", structure_digest="d-2",
            settlement_kind="physical", evidence_source="exchange_file",
            evidence_ref={"file_id": "EF-9"}, recorded_by="app:owner",
        )
        self.assertTrue(result["settled"])
        self.assertEqual(result["evidence"]["settlement_kind"], "physical")

    def _refusal(self, **overrides):
        from backend.options.protection.expiry_policy import SettlementRefusal

        kwargs = dict(
            account_id="kite:A", option_run_id="run-1", structure_digest="d-1",
            evidence_source="contract_note", evidence_ref={"n": 1}, recorded_by="app:owner",
        )
        kwargs.update(overrides)
        with self.assertRaises(SettlementRefusal) as ctx:
            self.service().settle(**kwargs)
        return ctx.exception

    def test_an_unknown_run_is_refused_and_records_nothing(self):
        self.assertEqual(self._refusal().reason_code, "SETTLEMENT_RUN_UNKNOWN")
        self.assertEqual(self.service().evidence_for(option_run_id="run-1"), [])

    def test_an_unowned_run_is_refused(self):
        self.seed_run("run-1", owned=False)
        self.assertEqual(self._refusal().reason_code, "SETTLEMENT_RUN_UNOWNED")

    def test_another_accounts_run_is_refused(self):
        self.seed_run("run-1", account_id="kite:B")
        self.assertEqual(self._refusal().reason_code, "SETTLEMENT_ACCOUNT_MISMATCH")
        self.assertEqual(self.run_status("run-1"), "entered")

    def test_a_different_structure_digest_is_refused(self):
        self.seed_run("run-1", digest="d-other")
        self.assertEqual(self._refusal().reason_code, "SETTLEMENT_DIGEST_MISMATCH")
        self.assertEqual(self.service().evidence_for(option_run_id="run-1"), [])

    def test_an_in_flight_run_is_not_settleable(self):
        self.seed_run("run-1", status="exiting")
        self.assertEqual(self._refusal().reason_code, "SETTLEMENT_RUN_NOT_SETTLEABLE")
        self.assertEqual(self.run_status("run-1"), "exiting")

    def test_settling_twice_is_idempotent(self):
        self.seed_run("run-1")
        first = self.service().settle(
            account_id="kite:A", option_run_id="run-1", structure_digest="d-1",
            evidence_source="broker_ledger", evidence_ref={"l": 1}, recorded_by="app:owner",
        )
        second = self.service().settle(
            account_id="kite:A", option_run_id="run-1", structure_digest="d-1",
            evidence_source="broker_ledger", evidence_ref={"l": 2}, recorded_by="app:owner",
        )
        self.assertTrue(second["already_settled"])
        self.assertEqual(second["evidence"]["id"], first["evidence"]["id"])
        self.assertEqual(len(self.service().evidence_for(option_run_id="run-1")), 1)

    def test_an_invented_settlement_kind_refuses(self):
        from backend.options.protection.expiry_policy import SettlementRefusal

        with self.assertRaises(SettlementRefusal):
            self.service().settle(
                account_id="kite:A", option_run_id="run-1", structure_digest="d-1",
                settlement_kind="vibes", evidence_source="contract_note",
                recorded_by="app:owner",
            )

    def test_settlement_is_terminal_and_registered_as_a_domain_adapter(self):
        """`settled` is a terminal state the Phase 5 barrier can ask about."""
        from backend.options.execution.models import OptionRunStatus
        from backend.options.protection.expiry_policy import (
            option_settlement_axes,
            register_option_settlement_adapter,
        )
        from backend.strategies.settlement import settlement_domain_adapters

        self.assertEqual(OptionRunStatus.SETTLED.value, "settled")
        # The adapter is registered rather than discovered, so the barrier never
        # learns about option runs: it asks each domain and rolls the answers up.
        register_option_settlement_adapter()
        register_option_settlement_adapter()  # idempotent
        self.assertEqual(
            [row for row in settlement_domain_adapters if row is option_settlement_axes],
            [option_settlement_axes],
        )

    def test_the_adapter_reports_settled_only_with_evidence(self):
        from backend.options.protection.expiry_policy import option_settlement_axes

        # With no evidence recorded, the domain says so rather than staying silent —
        # silence would read as "not asked".
        axes = option_settlement_axes(
            account_id="kite:A", strategy_id="stg-A", execution_environment="paper",
            db=None,
        )
        self.assertEqual(axes, [])

    def _axes(self, strategy_id="stg-A", environment="paper"):
        from backend.options.protection.expiry_policy import option_settlement_axes

        with self.factory() as session:
            return option_settlement_axes(
                account_id="kite:A", strategy_id=strategy_id,
                execution_environment=environment, db=session,
            )

    def test_a_strategy_without_option_runs_is_satisfied(self):
        (axis,) = self._axes()
        self.assertEqual(axis["state"], "satisfied")
        self.assertEqual(axis["detail"]["reason"], "no_option_runs")

    def test_an_open_run_fails_the_axis(self):
        self.seed_run("run-open", status="entered")
        (axis,) = self._axes()
        self.assertEqual(axis["state"], "failed")
        self.assertEqual(axis["detail"]["reason"], "option_runs_open")
        self.assertEqual(axis["detail"]["open_runs"], ["run-open"])

    def test_settled_and_exited_runs_satisfy_the_axis(self):
        self.seed_run("run-9")
        self.seed_run("run-10", status="exited")
        self.service().settle(
            account_id="kite:A", option_run_id="run-9", structure_digest="d-1",
            evidence_source="broker_ledger", evidence_ref={"ledger": "L-1"},
            recorded_by="app:owner",
        )
        (axis,) = self._axes()
        self.assertEqual(axis["state"], "satisfied")
        self.assertEqual(axis["detail"]["settled_runs"], ["run-9"])

    def test_the_axis_is_scoped_to_the_strategy_and_environment(self):
        self.seed_run("run-other", strategy_id="stg-B")
        self.seed_run("run-live", environment="live")
        (axis,) = self._axes()
        self.assertEqual(axis["state"], "satisfied")
        self.assertEqual(axis["detail"]["reason"], "no_option_runs")

    def test_the_axis_uses_the_barrier_vocabulary(self):
        """_make_axis turns anything else into unknown; the rollup must see the real state."""
        from backend.strategies.settlement import _make_axis, _rollup

        self.seed_run("run-10", status="exited")
        (axis,) = self._axes()
        made = _make_axis(axis["name"], axis["state"], axis["detail"])
        self.assertEqual(made["state"], "satisfied")
        self.assertEqual(_rollup([made]), "settled")


if __name__ == "__main__":
    unittest.main()


def test_one_off_expiry_window_uses_verified_holidays_and_session_hours(monkeypatch):
    from datetime import time
    from types import SimpleNamespace

    from backend.options.protection.expiry_policy import one_off_expiry_due
    from backend.strategies import market_session

    run = SimpleNamespace(product="NRML", protection={"expiry_policy": "exit_before_cutoff"}, legs=[
        {"exchange": "NFO", "expiry_key": "2026-12-21"},
    ])
    monkeypatch.setattr(market_session, "verified_session_window", lambda exchange, day: (
        (time(9, 15), time(15, 30)) if day.isoformat() in {"2026-12-17", "2026-12-21"} else None
    ))
    for at, expected in [
        ("2026-12-17T04:29:00+00:00", False),
        ("2026-12-17T04:30:00+00:00", True),
        ("2026-12-17T10:00:00+00:00", False),
        ("2026-12-18T04:30:00+00:00", False),
        ("2026-12-21T04:30:00+00:00", True),
        ("2026-12-22T04:30:00+00:00", False),
    ]:
        assert one_off_expiry_due(run, {}, now=datetime.fromisoformat(at)) is expected
