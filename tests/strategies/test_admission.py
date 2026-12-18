"""Admission: deterministic ordered checks with named refusals (G9).

Admission is a pure function of the plan, the policy and the evidence handed to
it. These tests pin the order (first refusal wins), the NULL-means-unenforced
rule, and — most importantly — the places where V1 cannot prove something and
therefore refuses instead of silently treating the axis as satisfied.

SQLite runs with the established ``public.`` ATTACH fixture.
"""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.workflows.repository import Base as _Base
import backend.strategies.models  # noqa: F401  registers the hosted tables
import backend.strategies.attribution_models  # noqa: F401  registers the new tables
from tests.support.approval_holder import seed_hold

G1 = "11111111-1111-1111-1111-111111111111"
T1 = "2026-09-01T00:00:00+00:00"
NOW = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)


#: Admission pins its verdicts to a plan and the evidence handed to it, never to
#: wall time, so the market session is evidence the tests supply. The default
#: says every gated exchange is open; a test that wants a shut market injects
#: ``_closed_session(...)`` on the service instead.
def _open_session(exchange, _now):
    return {"exchange": exchange, "open": True, "reason": "open", "next_open": None}


def _closed_session(reason, *, next_open=None):
    def provider(exchange, _now):
        return {
            "exchange": exchange,
            "open": False,
            "reason": reason,
            "next_open": next_open,
        }

    return provider


class AdmissionTestCase(unittest.TestCase):
    def setUp(self):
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
            cursor.execute(
                """
                CREATE TABLE public.instrument_catalog_generations (
                    id TEXT PRIMARY KEY, status TEXT, published_at TEXT
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE public.instrument_catalog_records (
                    instrument_id TEXT PRIMARY KEY, exchange TEXT, tradingsymbol TEXT,
                    lifecycle_status TEXT NOT NULL DEFAULT 'active',
                    current_generation_id TEXT,
                    instrument_type TEXT, expiry TEXT, lot_size INTEGER, tick_size REAL,
                    underlying TEXT,
                    strike REAL, option_type TEXT
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE public.instrument_broker_mappings (
                    mapping_id TEXT PRIMARY KEY, instrument_id TEXT, broker TEXT,
                    broker_exchange TEXT, broker_symbol TEXT, broker_token INTEGER,
                    valid_from_generation TEXT, valid_to_generation TEXT, is_current INTEGER
                )
                """
            )
            dbapi_connection.commit()

        from backend.strategies.attribution_models import (
            AccountReconciliationVersion,
            OrderRequestStep,
            Strategy,
            StrategyIdea,
            StrategyAdmissionPolicy,
            StrategyPlan,
            StrategyPlanExecutionEvent,
            StrategyPlanOptionRun,
            StrategyPositionProjection,
            StrategyProjectionState,
        )
        from backend.strategies.models import (
            HostedExecutionAudit,
            HostedExecutionGrant,
            SetupLossBreach,
            StrategyIdeaLaunch,
            HostedExecutionRequest,
            HostedExecutionRequestHoldEvent,
            HostedStrategy,
            HostedStrategyVersion,
            StrategyJob,
        )

        _Base.metadata.create_all(
            self.engine,
            tables=[
                StrategyIdea.__table__,
                Strategy.__table__,
                StrategyPlan.__table__,
                StrategyPlanOptionRun.__table__,
                StrategyAdmissionPolicy.__table__,
                HostedExecutionAudit.__table__,
                HostedExecutionGrant.__table__,
                SetupLossBreach.__table__,
                StrategyIdeaLaunch.__table__,
                HostedExecutionRequest.__table__,
                HostedExecutionRequestHoldEvent.__table__,
                OrderRequestStep.__table__,
                StrategyPlanExecutionEvent.__table__,
                AccountReconciliationVersion.__table__,
                StrategyPositionProjection.__table__,
                StrategyProjectionState.__table__,
                # The per-version risk policy (B2.5) resolves from the plan's own
                # frozen version: plan -> proposal -> job -> version.
                HostedStrategy.__table__,
                HostedStrategyVersion.__table__,
                StrategyJob.__table__,
            ],
        )
        self.factory = sessionmaker(bind=self.engine)
        self.service = self._service()

        with self.factory() as session:
            session.execute(
                text(
                    "CREATE TABLE paper_orders ("
                    " account_scope TEXT NOT NULL, order_id TEXT NOT NULL, "
                    " metadata_json TEXT NOT NULL DEFAULT '{}', "
                    " PRIMARY KEY (account_scope, order_id))"
                )
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
                    "VALUES (:id, 'published', :published_at)"
                ),
                {"id": G1, "published_at": T1},
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_records "
                    "(instrument_id, exchange, tradingsymbol, lifecycle_status, current_generation_id) "
                    "VALUES ('inst-REL', 'NSE', 'RELIANCE', 'active', :id)"
                ),
                {"id": G1},
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_broker_mappings "
                    "(mapping_id, instrument_id, broker, broker_exchange, broker_symbol, "
                    " broker_token, valid_from_generation, is_current) "
                    "VALUES ('map-REL', 'inst-REL', 'kite', 'NSE', 'RELIANCE', 100, :id, 1)"
                ),
                {"id": G1},
            )
            session.execute(
                text(
                    "INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                    "VALUES ('stg-A', 'app:o', 'A', 'kite:A', 'active')"
                )
            )
            # The hosted strategy the versions (and the risk-policy chain) hang
            # off. Its id IS the canonical strategy id, as the store binds them.
            session.execute(
                text(
                    "INSERT INTO hosted_strategies "
                    "(id, owner_id, name, template_id, default_execution_mode, "
                    " default_job_kind, default_account_scope, max_duration_s, "
                    " progress_deadline_s, stale_exit_policy, status) "
                    "VALUES ('stg-A', 'app:o', 'A', 'hosted:stg-A', 'paper', 'finite', "
                    " 'kite:A', 3600, 900, 'none', 'active')"
                )
            )
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    def _service(self, *, market_session=None, ledger=None):
        from backend.strategies.admission import AdmissionService
        from backend.options.execution.store import OptionRunStore

        return AdmissionService(
            session_factory=self.factory,
            option_run_store=OptionRunStore(),
            market_session_provider=market_session or _open_session,
            ledger=ledger,
        )

    # -- fixtures -----------------------------------------------------------

    def plan(self, **overrides):
        leg = self._leg()
        values = {
            "plan_id": "plan-1",
            "proposal_id": "prop-1",
            "strategy_id": "stg-A",
            "account_id": "kite:A",
            "plan_kind": "single_instrument",
            "plan_hash": "h" * 64,
            "resolved_plan": {"legs": [leg]},
            "pinned_catalog_generation": G1,
        }
        if "leg" in overrides:
            values["resolved_plan"] = {"legs": [overrides.pop("leg")]}
        values.update(overrides)
        return values

    def _leg(self):
        return {
            "instrument_id": "inst-REL",
            "exchange": "NSE",
            "tradingsymbol": "RELIANCE",
            "broker_exchange": "NSE",
            "broker_symbol": "RELIANCE",
            "broker_token": 100,
            "product": "CNC",
            "signed_quantity": 10,
            "reference_price": 100.0,
        }

    def margin(
        self, *, usable=10000.0, age_seconds=0.0, required_margin_inr=1000.0,
        margin_basis="basket_final"
    ):
        return {
            "usable": usable,
            "required_margin_inr": required_margin_inr,
            "margin_basis": margin_basis,
            "as_of": NOW - timedelta(seconds=age_seconds),
        }

    def policy(self, **overrides):
        values = {"allocation_inr": 1000.0}
        values.update(overrides)
        return self.service.upsert_policy(
            strategy_id="stg-A", account_id="kite:A", updated_by="app:o", **values
        )

    def book(self, quantity, *, canonical_id="inst-REL", token=100, environment="live"):
        """Seed this strategy's attributed book for ONE canonical coordinate.

        Defaults to the plan's own coordinate (``inst-REL``); pass another
        ``canonical_id`` to seed an unrelated held name.
        """
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategy_position_projection "
                    "(account_id, strategy_id, execution_environment, identity_kind, identity_key, "
                    " canonical_instrument_id, product, instrument_token, exchange, tradingsymbol, "
                    " net_quantity, projection_version) "
                    "VALUES ('kite:A', 'stg-A', :env, 'canonical', :key, :key, 'CNC', :token, "
                    " 'NSE', 'RELIANCE', :qty, 1)"
                ),
                {
                    "key": canonical_id,
                    "token": int(token),
                    "qty": int(quantity),
                    "env": str(environment),
                },
            )
            session.commit()

    def book_option_leg(self, canonical_id, quantity):
        """Seed this strategy's attributed book with one held OPTION leg."""
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategy_position_projection "
                    "(account_id, strategy_id, execution_environment, identity_kind, identity_key, "
                    " canonical_instrument_id, product, instrument_token, exchange, tradingsymbol, "
                    " net_quantity, projection_version) "
                    "VALUES ('kite:A', 'stg-A', 'live', 'canonical', :key, :key, 'NRML', 700, "
                    " 'NFO', 'NIFTY26OCT22500CE', :qty, 1)"
                ),
                {"key": canonical_id, "qty": int(quantity)},
            )
            session.commit()

    def publish_state(self, *, at=None, environment="live"):
        """Publish this book (the normal publication marker) at a given instant."""
        moment = at or NOW
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategy_projection_state "
                    "(account_id, strategy_id, execution_environment, projection_version, "
                    " content_sha256, last_rebuild_at, updated_at) "
                    "VALUES ('kite:A', 'stg-A', :env, 1, 'content-hash', :at, :at) "
                    "ON CONFLICT (account_id, strategy_id, execution_environment) DO UPDATE "
                    "SET last_rebuild_at = EXCLUDED.last_rebuild_at, "
                    "    content_sha256 = EXCLUDED.content_sha256"
                ),
                {"at": moment, "env": str(environment)},
            )
            session.commit()

    def seed_plan_row(self, plan_id, *, strategy_id="stg-A"):
        """Reservations FK to a real plan, so the ledger needs one to point at."""
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT OR IGNORE INTO strategy_plans "
                    "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, "
                    " evaluation_kind, strategy_run_id, target_kind, payload, payload_sha256, "
                    " proposal_status, plan_kind, plan_hash, logical_plan, resolved_plan, "
                    " pinned_catalog_generation) "
                    "VALUES (:pid, :prop, :sid, 'kite:A', :prop, 'run_now', 'run-1', "
                    " 'single_instrument', '{}', 'sha', 'validated', 'single_instrument', "
                    " 'h', '{}', '{}', :gen)"
                ),
                {"pid": plan_id, "prop": f"prop-{plan_id}", "sid": strategy_id, "gen": G1},
            )
            session.commit()

    def reserve(
        self,
        notional,
        *,
        status="active",
        strategy_id="stg-A",
        plan_id="plan-old",
        valid_until=None,
    ):
        self.seed_plan_row(plan_id, strategy_id=strategy_id)
        return self._reserve(
            notional,
            status=status,
            strategy_id=strategy_id,
            plan_id=plan_id,
            valid_until=valid_until,
        )

    # -- per-version risk policy fixtures (B2.5) ----------------------------

    def declare_risk_policy(self, risk_policy, *, plan_id="plan-1", strategy_id="stg-A"):
        """Freeze a risk policy on the version the plan was produced under.

        The chain admission resolves is plan -> proposal -> job -> version, so a
        test that wants a DECLARED policy must seed the same chain the platform
        writes: an immutable version, the job that pinned it, and the proposal
        that job submitted the plan through.
        """
        version_id = f"ver-{strategy_id}"
        job_id = f"job-{strategy_id}"
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT OR IGNORE INTO hosted_strategy_versions "
                    "(id, strategy_id, version, source, source_sha256, "
                    " parameters_schema, capabilities_snapshot, risk_policy, created_by) "
                    "VALUES (:vid, :sid, 1, 'print(1)', 'sha', '{}', '{}', "
                    " :policy, 'app:o')"
                ),
                {
                    "vid": version_id,
                    "sid": strategy_id,
                    "policy": (
                        None if risk_policy is None else json.dumps(risk_policy)
                    ),
                },
            )
            session.execute(
                text(
                    "INSERT OR REPLACE INTO strategy_jobs "
                    "(id, strategy_id, version_id, owner_id, account_scope, job_kind, "
                    " execution_mode, desired_state, run_id, attempt, lease_epoch, status, "
                    " params_snapshot, capabilities_snapshot, policy_snapshot, identity_json, "
                    " max_duration_s, progress_deadline_s, logs_discarded) "
                    "VALUES (:jid, :sid, :vid, 'app:o', 'kite:A', 'finite', 'paper', "
                    " 'started', 'run-1', 1, 0, 'running', '{}', '{}', '{}', '{}', 3600, 900, 0)"
                ),
                {"jid": job_id, "sid": strategy_id, "vid": version_id},
            )
            session.execute(
                text(
                    "INSERT OR REPLACE INTO strategy_plans "
                    "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, "
                    " evaluation_kind, job_id, strategy_run_id, target_kind, payload, "
                    " payload_sha256, proposal_status, plan_kind, plan_hash, logical_plan, "
                    " resolved_plan, pinned_catalog_generation) "
                    "VALUES (:pid, :prop, :sid, 'kite:A', :prop, 'run_now', :jid, 'run-1', "
                    " 'option_structure', '{}', 'sha', 'validated', 'option_structure', "
                    " 'h', '{}', '{}', :gen)"
                ),
                {
                    "pid": plan_id,
                    "prop": f"prop-{plan_id}",
                    "sid": strategy_id,
                    "jid": job_id,
                    "gen": G1,
                },
            )
            session.commit()

    def _reserve(
        self,
        notional,
        *,
        status,
        strategy_id,
        plan_id,
        consumed_at=None,
        valid_until=None,
    ):
        self.seed_plan_row(plan_id, strategy_id=strategy_id)
        # The hold lives on the plan's request; ``consumed_at`` is the IMMUTABLE
        # consumption timestamp, and a hold without one carries no proof of when
        # (or whether) its fill landed.
        seed_hold(
            self.factory,
            plan_id=plan_id,
            strategy_id=strategy_id,
            account_id="kite:A",
            status=status,
            notional=notional,
            valid_until=valid_until or NOW + timedelta(hours=1),
            created_at=NOW - timedelta(seconds=30),
            consumed_at=consumed_at,
            request_id=f"res-{plan_id}",
            evaluation_id="eval-x",
            owner_id="app:o",
        )


class PolicyRequirementTests(AdmissionTestCase):
    def test_live_without_policy_refuses(self):
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "ADMISSION_POLICY_MISSING")

    def test_live_policy_without_allocation_refuses(self):
        self.policy(allocation_inr=None)
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "ADMISSION_POLICY_MISSING")

    def test_paper_needs_no_policy(self):
        verdict = self.service.evaluate(
            self.plan(), execution_environment="paper", now=NOW,
            paper_funds={"available_funds": 100000.0},
        )
        self.assertTrue(verdict.admitted, verdict.detail)


class AllocationTests(AdmissionTestCase):
    def test_admission_expires_a_lapsed_never_started_reservation_before_capacity(self):
        self.policy(allocation_inr=1000.0)
        self.reserve(
            600.0,
            status="active",
            plan_id="plan-lapsed",
            valid_until=NOW - timedelta(seconds=1),
        )

        verdict = self.service.evaluate(
            self.plan(plan_id="plan-new", proposal_id="prop-new"),
            now=NOW,
            margin_evidence=self.margin(),
        )

        self.assertTrue(verdict.admitted, verdict.detail)
        with self.factory() as session:
            status = session.execute(
                text("SELECT hold_status FROM hosted_execution_requests WHERE request_id=:rid"),
                {"rid": "res-plan-lapsed"},
            ).scalar()
        self.assertEqual(status, "expired")

    def test_a_failed_lapsed_reservation_sweep_does_not_change_admission(self):
        class _FailingLedger:
            def expire_lapsed(self, **kwargs):
                raise RuntimeError("sweep unavailable")

        service = self._service(ledger=_FailingLedger())
        self.policy(allocation_inr=1000.0)

        verdict = service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())

        self.assertTrue(verdict.admitted, verdict.detail)

    def test_allocation_admits_when_projection_fits(self):
        self.policy(allocation_inr=1000.0)
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.detail["plan_requirement_inr"], 1000.0)

    def test_allocation_counts_the_attributed_book(self):
        # The enforced requirement is the INCREMENTAL funding. Growing a held 10
        # to 15 needs only 500 more (not the whole 1500 target), so 1500 admits;
        # growing it to 20 needs 1000 more than the 500 already attributed, so
        # 1000 attributed + 500 pending headroom refuses.
        self.policy(allocation_inr=1500.0)
        self.book(10)
        grow = self.plan(leg={**self._leg(), "signed_quantity": 15})
        verdict = self.service.evaluate(grow, now=NOW, margin_evidence=self.margin())
        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.detail["current_exposure_inr"], 1000.0)
        self.assertEqual(verdict.detail["plan_requirement_inr"], 500.0)

        tighter = self.plan(leg={**self._leg(), "signed_quantity": 20})
        refused = self.service.evaluate(tighter, now=NOW, margin_evidence=self.margin())
        self.assertEqual(refused.refusal_reason, "ALLOCATION_EXCEEDED")
        self.assertEqual(refused.detail["attributed_consumption_inr"], 1000.0)

    def test_reapplying_an_unchanged_target_costs_nothing(self):
        # The deployed doubling: a full-target plan re-applying the book it is
        # already holding was charged the whole book again and refused
        # ALLOCATION_EXCEEDED. Re-applying the unchanged target is now a
        # zero-order, zero-additional-capital operation.
        self.policy(allocation_inr=1000.0)
        self.book(10)
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.detail["plan_requirement_inr"], 0.0)
        self.assertEqual(verdict.detail["incremental_funding_inr"], 0.0)

    def test_a_sell_only_rebalance_funds_nothing_until_it_fills(self):
        # A removal (held 10 -> target 0) releases no cash in admission: the sell
        # contributes zero incremental funding, and the buys that depend on it
        # must fund themselves.
        self.policy(allocation_inr=1100.0)
        self.book(10)
        removal = self.plan(leg={**self._leg(), "signed_quantity": 0})
        verdict = self.service.evaluate(removal, now=NOW, margin_evidence=self.margin())
        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.detail["incremental_funding_inr"], 0.0)
        # And an unfilled sale never becomes headroom for a replacement buy.
        self.reserve(1000.0, status="active", plan_id="plan-a")
        replacement = self.service.evaluate(
            self.plan(leg={**self._leg(), "instrument_id": "inst-REL", "signed_quantity": 11}),
            now=NOW,
            margin_evidence=self.margin(),
        )
        self.assertEqual(replacement.refusal_reason, "ALLOCATION_EXCEEDED")

    def test_allocation_counts_active_reservations_but_not_released_ones(self):
        self.policy(allocation_inr=1500.0)
        self.reserve(600.0, status="active", plan_id="plan-a")
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "ALLOCATION_EXCEEDED")
        self.assertEqual(verdict.detail["active_reserved_inr"], 600.0)

        # A released reservation holds nothing, so the same plan now fits.
        with self.factory() as session:
            session.execute(
                text(
                    "UPDATE hosted_execution_requests SET hold_status='released' "
                    "WHERE plan_id='plan-a'"
                )
            )
            session.commit()
        self.assertTrue(
            self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin()).admitted
        )

    def test_consumed_capacity_is_history_not_a_second_charge(self):
        # A consumed reservation holds capacity until the exposure it backed is
        # actually VISIBLE in the published attributed book. Only then does the
        # position carry the exposure and stop the reservation being charged a
        # second time.
        self.policy(allocation_inr=1500.0)
        consumed_at = NOW - timedelta(seconds=10)
        self._reserve(600.0, status="consumed", strategy_id="stg-A", plan_id="plan-c", consumed_at=consumed_at)
        # A publication that predates the CONSUMPTION event proves nothing about
        # the fill, so the reservation still holds.
        self.publish_state(at=NOW - timedelta(seconds=20))
        refused = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(refused.refusal_reason, "ALLOCATION_EXCEEDED")
        self.assertEqual(refused.detail["consumed_unpublished_inr"], 600.0)
        self.assertEqual(refused.detail["consumed_published_inr"], 0.0)

        # Published AFTER consumption: the position now carries it.
        self.publish_state(at=NOW)
        allowed = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertTrue(allowed.admitted, allowed.detail)
        self.assertEqual(allowed.detail["consumed_published_inr"], 600.0)
        self.assertEqual(allowed.detail["consumed_unpublished_inr"], 0.0)
        self.assertEqual(allowed.detail["consumed_history_inr"], 600.0)

    def test_a_consumed_reservation_without_a_consumption_event_still_holds(self):
        """The reservation row's ``created_at`` is not consumption evidence."""
        self.policy(allocation_inr=1500.0)
        self.reserve(600.0, status="consumed", plan_id="plan-d")
        self.publish_state(at=NOW)
        refused = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(refused.refusal_reason, "ALLOCATION_EXCEEDED")
        self.assertEqual(refused.detail["consumed_unpublished_inr"], 600.0)

    def test_zero_allocation_is_a_real_limit_not_null(self):
        self.policy(allocation_inr=0.0)
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "ALLOCATION_EXCEEDED")

    def test_a_fully_allocated_sell_and_buy_rebalance_is_admitted_but_staged(self):
        """A sell-A / buy-B rebalance on a fully allocated book.

        The budget test is on the POST-PLAN book, so this fits. The funding that
        is not covered by free headroom must come from A's own confirmed release,
        which is reported as a shortfall for the executor to enforce staged -
        never credited as if the projected sale had already paid.
        """
        self.policy(allocation_inr=1000.0)
        self.book(10)  # A: 10 @ 100 = the whole 1000 allocation
        rebalance = self.plan(
            **{
                "resolved_plan": {
                    "legs": [
                        {**self._leg(), "signed_quantity": 0},  # remove A
                        {
                            **self._leg(),
                            "instrument_id": "inst-REL2",
                            "broker_token": 101,
                            "signed_quantity": 10,  # add B for the same notional
                        },
                    ]
                }
            }
        )
        verdict = self.service.evaluate(rebalance, now=NOW, margin_evidence=self.margin())
        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.detail["desired_exposure_inr"], 1000.0)
        self.assertEqual(verdict.detail["free_headroom_inr"], 0.0)
        self.assertEqual(verdict.detail["funding_shortfall_inr"], 1000.0)
        self.assertIs(verdict.detail["requires_staged_financing"], True)
        # The pre-plan shape would have refused the same plan (the old doubling).
        self.assertGreater(verdict.detail["pre_plan_projected_inr"], 1000.0)


class ExposureTests(AdmissionTestCase):
    def test_a_futures_roll_peer_is_valued_while_an_unrelated_gap_still_refuses(self):
        self.policy(allocation_inr=100000.0)
        self.book(10, canonical_id="inst-OLD", token=700)
        plan = self.plan(
            resolved_plan={
                "target_kind": "target_futures",
                "roll": {"role": "open_new"},
                "legs": [self._leg()],
                "old_legs": [
                    {
                        "instrument_id": "inst-OLD",
                        "product": "CNC",
                        "instrument_type": "FUT",
                        "signed_quantity": 10,
                        "reference_price": 100.0,
                        "lot_size": 1,
                    }
                ],
            }
        )

        exposure = self.service.plan_exposure(plan, execution_environment="live")
        self.assertEqual(exposure["unvalued"], [])
        self.assertEqual(exposure["post_instruments"], 2)
        admitted = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin())
        self.assertTrue(admitted.admitted, admitted.detail)

        # The exception is only for the frozen peer. Any OTHER post-plan
        # coordinate without a price remains unknown evidence and refuses.
        self.book(5, canonical_id="inst-OTHER", token=999)
        refused = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin())
        self.assertEqual(refused.refusal_reason, "POSITION_VALUATION_UNAVAILABLE")
        self.assertEqual(
            refused.detail["unvalued"][0]["coordinate"], ["inst-OTHER", "CNC"]
        )

    def test_a_roll_peer_quantity_mismatch_refuses_against_the_attributed_book(self):
        self.policy(allocation_inr=100000.0)
        self.book(15, canonical_id="inst-OLD", token=700)
        plan = self.plan(
            resolved_plan={
                "target_kind": "target_futures",
                "roll": {"role": "open_new"},
                "legs": [self._leg()],
                "old_legs": [
                    {
                        "instrument_id": "inst-OLD",
                        "product": "CNC",
                        "instrument_type": "FUT",
                        "signed_quantity": 10,
                        "reference_price": 100.0,
                        "lot_size": 1,
                    }
                ],
            }
        )

        exposure = self.service.plan_exposure(plan, execution_environment="live")
        self.assertEqual(
            exposure["roll_peer_mismatches"],
            [
                {
                    "coordinate": ["inst-OLD", "CNC"],
                    "expected_quantity": 10,
                    "attributed_quantity": 15,
                }
            ],
        )
        verdict = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "ROLL_PEER_MISMATCH")
        self.assertEqual(
            verdict.detail["roll_peer_mismatches"],
            exposure["roll_peer_mismatches"],
        )

    def test_an_unpriced_held_coordinate_refuses_instead_of_reading_as_zero(self):
        # A configured notional limit with a held coordinate the plan does not
        # price is unknown evidence: refusing by name is honest, and valuing it as
        # zero would under-state this strategy's own projection.
        self.policy(allocation_inr=100000.0)
        self.book(5, canonical_id="inst-OTHER", token=999)
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "POSITION_VALUATION_UNAVAILABLE")
        self.assertEqual(verdict.detail["unvalued"][0]["coordinate"], ["inst-OTHER", "CNC"])

    def test_an_unattributed_raw_fact_refuses_instead_of_being_ignored(self):
        # A raw (unattributed) projection fact is real exposure the platform
        # cannot reconcile to a canonical instrument. It must refuse, not be
        # counted and dropped.
        self.policy(allocation_inr=100000.0)
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategy_position_projection "
                    "(account_id, strategy_id, execution_environment, identity_kind, identity_key, "
                    " canonical_instrument_id, product, instrument_token, exchange, tradingsymbol, "
                    " net_quantity, projection_version) "
                    "VALUES ('kite:A', 'stg-A', 'live', 'raw', 'era-1:unknown', NULL, 'CNC', 999, "
                    " 'NSE', 'UNKNOWN', 7, 1)"
                )
            )
            session.commit()
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "POSITION_VALUATION_UNAVAILABLE")
        reasons = {entry["reason"] for entry in verdict.detail["unvalued"]}
        self.assertIn("unresolved_projection_fact", reasons)
        self.assertEqual(verdict.detail["unresolved_projection_facts"], 1)

    def test_a_fully_allocated_rebalance_with_no_free_cash_is_staged_not_refused(self):
        """The zero-free-cash sell-A/buy-B rebalance is ADMITTED, staged.

        The account has no spare cash, so the whole incremental requirement must
        come from this plan's own reduction. Admission records the shortfall and
        admits; it never credits a projected sale, and the executor refuses each
        dependent buy unless the reduction actually confirms.
        """
        self.policy(allocation_inr=20000.0)
        self.book(100, environment="paper")  # 100 x 100 = 10000 of RELIANCE held
        self.publish_state(at=NOW, environment="paper")
        buy_leg = {
            "instrument_id": "inst-INFY",
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "broker_exchange": "NSE",
            "broker_symbol": "INFY",
            "broker_token": 200,
            "product": "CNC",
            "signed_quantity": 100,
            "reference_price": 100.0,
        }
        sell_leg = {**self._leg(), "signed_quantity": 0}

        verdict = self.service.evaluate(
            self.plan(
                plan_kind="intent_bundle",
                resolved_plan={"legs": [sell_leg, buy_leg]},
            ),
            execution_environment="paper",
            now=NOW,
            paper_funds={"available_funds": 0.0},
        )

        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertTrue(verdict.detail["staged_financing_lane"])
        self.assertEqual(verdict.detail["staged_financing_shortfall_inr"], 10000.0)
        self.assertEqual(verdict.detail["account_available_inr"], 0.0)

    def test_a_buy_only_plan_with_no_free_cash_is_still_refused(self):
        """Staging needs a reduction to fund: a naked buy keeps the refusal."""
        self.policy(allocation_inr=20000.0)
        # A genuine INCREASE (flat book, buy 10) with no free cash: there is no
        # reduction to stage it against, so the refusal stands.
        verdict = self.service.evaluate(
            self.plan(plan_kind="intent_bundle"),
            execution_environment="paper",
            now=NOW,
            paper_funds={"available_funds": 0.0},
        )

        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "MARGIN_UNAVAILABLE")
        self.assertFalse(verdict.detail["staged_financing_lane"])

    def test_live_staged_rebalance_refuses_by_name(self):
        """The mutation twin: a live ``intent_bundle`` is NOT the staged lane.

        C1.1 admits a live ``target_weights`` rebalance whose cash is short, but
        only that kind. The same shape carried as an ``intent_bundle`` keeps the
        whole-plan cash refusal: it is not a persisted portfolio target, and its
        own lane rule (``LIVE_PLAN_KIND_UNSUPPORTED`` at the adapter) governs it.
        """
        verdict = self._live_staged_verdict(
            plan_kind="intent_bundle",
            margin_evidence=self.margin(usable=0.0),
        )

        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "MARGIN_UNAVAILABLE")
        self.assertTrue(verdict.detail["staged_financing_lane"])

    # -- C1.1 live staged CNC financing -------------------------------------

    def _staged_rebalance_legs(self, *, sell_target=0):
        buy_leg = {
            "instrument_id": "inst-INFY",
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "broker_exchange": "NSE",
            "broker_symbol": "INFY",
            "broker_token": 200,
            "product": "CNC",
            "signed_quantity": 100,
            "reference_price": 100.0,
        }
        sell_leg = {**self._leg(), "signed_quantity": sell_target}
        return sell_leg, buy_leg

    def _live_staged_plan(self, *, plan_kind="target_weights", sell_target=0):
        """Book 100 RELIANCE and freeze the sell-A/buy-B plan under test."""
        self.policy(allocation_inr=20000.0)
        self.book(100)  # 100 x 100 = 10000 of RELIANCE held
        self.publish_state(at=NOW)
        sell_leg, buy_leg = self._staged_rebalance_legs(sell_target=sell_target)
        return self.plan(
            plan_kind=plan_kind,
            resolved_plan={"legs": [sell_leg, buy_leg]},
        )

    def _live_staged_verdict(self, *, plan_kind="target_weights", margin_evidence=None, sell_target=0):
        return self.service.evaluate(
            self._live_staged_plan(plan_kind=plan_kind, sell_target=sell_target),
            execution_environment="live",
            now=NOW,
            margin_evidence=margin_evidence,
        )

    def test_turnover_counts_both_sides_before_a_staged_rebalance(self):
        plan = self._live_staged_plan()
        plan["resolved_plan"]["max_turnover_inr"] = 19999
        verdict = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin(usable=0))
        self.assertEqual(verdict.refusal_reason, "PORTFOLIO_TURNOVER_LIMIT")
        self.assertEqual(verdict.detail["turnover_inr"], 20000)
        plan["resolved_plan"]["max_turnover_inr"] = 20000
        self.assertTrue(self.service.evaluate(plan, now=NOW, margin_evidence=self.margin(usable=0)).admitted)
        plan["resolved_plan"]["legs"][0].pop("reference_price")
        verdict = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin(usable=0))
        self.assertEqual(verdict.refusal_reason, "REFERENCE_PRICE_UNAVAILABLE")

    def test_a_live_zero_free_cash_rebalance_is_admitted_staged(self):
        """The zero-free-cash live sell-A/buy-B is ADMITTED, staged (C1.1 §1).

        Every leg is CNC, at least one reduction and one increase exist, and the
        whole-plan cash is short. The shortfall is funded by the plan's OWN
        confirmed reductions, so admission records ``staged_increase_inr`` exactly
        as paper does and admits; the dependent buy still has to be released on
        evidence.
        """
        verdict = self._live_staged_verdict(margin_evidence=self.margin(usable=0.0))

        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertTrue(verdict.detail["staged_financing_lane"])
        self.assertEqual(verdict.detail["staged_increase_inr"], 10000.0)
        self.assertEqual(verdict.detail["staged_financing_shortfall_inr"], 10000.0)
        self.assertEqual(verdict.detail["account_available_inr"], 0.0)

    def test_live_staged_missing_funds_refuses_and_the_funded_twin_is_admitted(self):
        """Unavailable funds never become headroom; the funded twin stages."""
        plan = self._live_staged_plan()
        refused = self.service.evaluate(
            plan, execution_environment="live", now=NOW, margin_evidence=None
        )
        self.assertFalse(refused.admitted)
        self.assertEqual(refused.refusal_reason, "MARGIN_UNAVAILABLE")
        self.assertTrue(refused.detail["staged_financing_lane"])

        admitted = self.service.evaluate(
            plan,
            execution_environment="live",
            now=NOW,
            margin_evidence=self.margin(usable=5000.0),
        )
        self.assertTrue(admitted.admitted, admitted.detail)
        self.assertTrue(admitted.detail["staged_financing_lane"])
        self.assertEqual(admitted.detail["staged_increase_inr"], 10000.0)
        self.assertEqual(admitted.detail["staged_financing_shortfall_inr"], 5000.0)

    def test_live_staged_stale_funds_refuse_and_the_fresh_twin_stages(self):
        """Stale funds are refused by name; the fresh twin admits as staged."""
        plan = self._live_staged_plan()
        stale = self.service.evaluate(
            plan,
            execution_environment="live",
            now=NOW,
            margin_evidence=self.margin(usable=5000.0, age_seconds=120),
        )
        self.assertFalse(stale.admitted)
        self.assertEqual(stale.refusal_reason, "MARGIN_QUOTE_STALE")

        fresh = self.service.evaluate(
            plan,
            execution_environment="live",
            now=NOW,
            margin_evidence=self.margin(usable=5000.0),
        )
        self.assertTrue(fresh.admitted, fresh.detail)
        self.assertTrue(fresh.detail["staged_financing_lane"])

    def test_a_mixed_product_live_rebalance_is_not_the_staged_lane(self):
        """One non-CNC product keeps the basket outside the CNC staged lane."""
        self.policy(allocation_inr=20000.0)
        self.book(100)
        self.publish_state(at=NOW)
        sell_leg, buy_leg = self._staged_rebalance_legs()
        # The buy leg carries MIS: the basket is now mixed, so it is not the CNC
        # staged lane regardless of the sell/buy shape.
        buy_leg = {**buy_leg, "product": "MIS"}
        verdict = self.service.evaluate(
            self.plan(
                plan_kind="target_weights",
                resolved_plan={"legs": [sell_leg, buy_leg]},
            ),
            execution_environment="live",
            now=NOW,
            margin_evidence=self.margin(usable=0.0),
        )

        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "MARGIN_UNAVAILABLE")
        self.assertFalse(verdict.detail["staged_financing_lane"])
        self.assertIsNone(verdict.detail["staged_increase_inr"])

    def test_a_live_cnc_reduction_crossing_into_a_short_refuses_by_name(self):
        """A CNC reduction that crosses flat opens a short: refused by name."""
        verdict = self._live_staged_verdict(
            margin_evidence=self.margin(usable=0.0), sell_target=-50
        )

        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "STAGED_CNC_SHORT_UNSUPPORTED")
        self.assertTrue(verdict.detail["cnc_short"])

    def test_a_non_cnc_intent_bundle_is_not_staged(self):
        """MIS/NRML bundles must not adopt the CNC portfolio sequencing.

        The same sell-A/buy-B shape in MIS is margined and sequenced by its own
        domain rules, so the generic rule must not classify it as a staged CNC
        rebalance (which would also reorder it).
        """
        self.policy(allocation_inr=20000.0)
        self.book(100, environment="paper")
        self.publish_state(at=NOW, environment="paper")
        mis_buy = {
            "instrument_id": "inst-INFY",
            "exchange": "NSE",
            "tradingsymbol": "INFY",
            "broker_exchange": "NSE",
            "broker_symbol": "INFY",
            "broker_token": 200,
            "product": "MIS",
            "signed_quantity": 100,
            "reference_price": 100.0,
        }
        mis_sell = {**self._leg(), "product": "MIS", "signed_quantity": 0}

        verdict = self.service.evaluate(
            self.plan(
                plan_kind="intent_bundle",
                resolved_plan={"legs": [mis_sell, mis_buy]},
            ),
            execution_environment="paper",
            now=NOW,
            paper_funds={"available_funds": 0.0},
        )

        # The classification is the contract under test: a MIS bundle must never
        # be treated as a staged CNC portfolio (which would also reorder it).
        self.assertFalse(verdict.detail["staged_financing_lane"])
        self.assertIsNone(verdict.detail["staged_increase_inr"])
        self.assertFalse(verdict.admitted)

    def test_admission_sizing_matches_the_executor_for_a_lot_floored_weight_leg(self):
        """Admission and the executor must derive the SAME order quantity.

        The financing contract is only coherent if the number admission funds is
        the number the executor will actually send, so this is a deliberate
        cross-check against ``PaperPlanExecutor._plan_steps`` rather than a
        re-assertion of admission's own arithmetic.
        """
        from backend.strategies.execution import PaperPlanExecutor

        self.policy(allocation_inr=100000.0)
        leg = {
            **self._leg(),
            "signed_quantity": None,
            "target_weight": 0.9,
            "reference_price": 100.0,
            "lot_size": 6,
        }
        plan = self.plan(**{"resolved_plan": {"legs": [leg], "capital_basis_inr": 1000.0}})

        exposure = self.service.plan_exposure(plan, execution_environment="live")
        admitted = exposure["per_instrument"][0]

        executor = PaperPlanExecutor(session_factory=self.factory)
        steps = executor._plan_steps(plan, {})
        _index, _step_leg, quantity, _side = steps[0]

        self.assertEqual(quantity, 6, "0.9 x 1000 / 100 = 9 units, floored to a lot of 6")
        self.assertEqual(admitted["order_quantity"], quantity)
        self.assertEqual(admitted["target_quantity"], 6)
        self.assertEqual(exposure["plan_requirement_inr"], 600.0)

    # -- option adjustments own their whole post-plan book ------------------

    def _option_adjust_plan(self, *, new_price=100.0):
        """An ADJUST whose desired state is one NEW coordinate, not the held one."""
        new_leg = {
            "instrument_id": "inst-NEW",
            "exchange": "NFO",
            "tradingsymbol": "NIFTY26NOV22500CE",
            "product": "NRML",
            "signed_quantity": -50,
            "reference_price": new_price,
            "lot_size": 50,
            "strike": 22500.0,
            "option_type": "CE",
        }
        return self.plan(
            plan_kind="option_structure",
            resolved_plan={
                "legs": [new_leg],
                "option_run": {"phase": "adjust", "option_run_id": "run-opt", "based_on_generation": 1},
            },
        )

    def test_an_option_adjust_releases_the_legs_its_target_does_not_name(self):
        """A roll's OLD generation is released, not 'held unchanged'.

        Leaving it in the post-plan book made the roll refuse
        POSITION_VALUATION_UNAVAILABLE: the released legs carry no reference price
        in the plan that closes them.
        """
        self.policy(allocation_inr=100000.0)
        self.book_option_leg("inst-OLD", -50)
        self.publish_state()
        plan = self._option_adjust_plan()

        exposure = self.service.plan_exposure(plan, execution_environment="live")

        assert exposure["unvalued"] == []
        released = [
            row for row in exposure["per_instrument"] if row["coordinate"][0] == "inst-OLD"
        ]
        assert released, exposure["per_instrument"]
        assert released[0]["target_quantity"] == 0
        assert released[0]["order_quantity"] == 50
        assert released[0]["increases_exposure"] is False
        # Only the leg the target names survives into the post-plan book.
        assert exposure["post_instruments"] == 1
        verdict = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin())
        assert verdict.admitted, verdict.detail

    def test_an_option_adjust_that_names_the_held_coordinate_keeps_it(self):
        """The release rule zeroes only the coordinates the target OMITS: a
        coordinate the desired state names is still the resize the plan describes."""
        self.policy(allocation_inr=100000.0)
        self.book_option_leg("inst-OLD", -50)
        self.publish_state()
        plan = self._option_adjust_plan()
        plan["resolved_plan"]["legs"][0]["instrument_id"] = "inst-OLD"

        exposure = self.service.plan_exposure(plan, execution_environment="live")

        held = [
            row for row in exposure["per_instrument"] if row["coordinate"][0] == "inst-OLD"
        ]
        assert held and held[0]["target_quantity"] == -50
        assert held[0]["order_quantity"] == 0
        assert exposure["post_instruments"] == 1


class SendTimeExclusionTests(AdmissionTestCase):
    """The send-time re-evaluation must not double-count the plan's OWN claim.

    A live plan claims a reservation at reserve time; the send gate re-runs
    admission for the same plan. Counting that reservation as capacity held
    BESIDE the plan - and then adding the plan's requirement on top - charges
    the same money twice, refusing every order above half its own limit.
    ``exclude_plan_id`` is the send gate's answer for exactly that.
    """

    def _reserved_plan(self):
        """One ITC-like leg: 1 x 265.65 = 265.65, under a 500 allocation."""
        leg = {
            **self._leg(),
            "instrument_id": "inst-REL",
            "signed_quantity": 1,
            "reference_price": 265.65,
        }
        return self.plan(leg=leg)

    def test_the_plans_own_reservation_is_not_counted_when_excluded(self):
        # The incident shape: gross limit 500, the plan needs 265.65, and its
        # own active 265.65 reservation is the ONLY claim on the book.
        self.policy(allocation_inr=500.0)
        self.reserve(265.65, status="active", plan_id="plan-1")

        verdict = self.service.evaluate(
            self._reserved_plan(),
            now=NOW,
            margin_evidence=self.margin(),
            exclude_plan_id="plan-1",
        )

        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.detail["pending_commitments_inr"], 0.0)
        self.assertEqual(verdict.detail["projected_inr"], 265.65)

    def test_without_exclusion_the_same_plan_is_refused(self):
        # Documents today's behaviour the fix removes: the plan's own claim is
        # summed into ``pending`` and then the requirement is added again, so
        # 265.65 + 265.65 = 531.3 breaches the 500 allocation.
        self.policy(allocation_inr=500.0)
        self.reserve(265.65, status="active", plan_id="plan-1")

        verdict = self.service.evaluate(
            self._reserved_plan(), now=NOW, margin_evidence=self.margin()
        )

        self.assertEqual(verdict.refusal_reason, "ALLOCATION_EXCEEDED")
        self.assertEqual(verdict.detail["active_reserved_inr"], 265.65)
        self.assertEqual(verdict.detail["projected_inr"], 531.3)

    def test_another_plans_reservation_is_still_counted_with_exclusion_set(self):
        # Exclusion is scoped to ONE plan id: a sibling plan's unfilled claim
        # still holds capacity (the live lane must not admit two plans for the
        # same money).
        self.policy(allocation_inr=500.0)
        self.reserve(265.65, status="active", plan_id="plan-other")

        verdict = self.service.evaluate(
            self._reserved_plan(),
            now=NOW,
            margin_evidence=self.margin(),
            exclude_plan_id="plan-1",
        )

        self.assertEqual(verdict.refusal_reason, "ALLOCATION_EXCEEDED")
        self.assertEqual(verdict.detail["pending_commitments_inr"], 265.65)
        self.assertEqual(verdict.detail["projected_inr"], 531.3)


class FailClosedTests(AdmissionTestCase):
    def test_cnc_reductions_need_neither_money_nor_loss_evidence(self):
        self.policy(allocation_inr=0.0, daily_loss_budget_inr=1.0)
        self.book(2)
        for current, target in ((2, 1), (1, 0), (1, 2)):
            with self.subTest(current=current, target=target):
                with self.factory.begin() as session:
                    session.execute(text("UPDATE strategy_position_projection SET net_quantity = :qty"), {"qty": current})
                leg = dict(self._leg(), product="CNC", signed_quantity=target, reference_price=None)
                verdict = self.service.evaluate(
                    self.plan(leg=leg), now=NOW,
                    margin_evidence={"usable": -5.0, "as_of": NOW - timedelta(hours=1)},
                    account_daily_loss_cap_inr=1.0,
                )
                if target < current:
                    self.assertTrue(verdict.admitted, verdict.detail)
                    self.assertEqual(verdict.detail["plan_requirement_inr"], 0.0)
                else:
                    self.assertEqual(verdict.refusal_reason, "REFERENCE_PRICE_UNAVAILABLE")

    def test_live_daily_loss_budget_refuses_as_unavailable(self):
        # A caller that could not read today's realized P&L passes None, and a
        # configured budget then refuses rather than silently not applying.
        self.policy(allocation_inr=100000.0, daily_loss_budget_inr=5000.0)
        verdict = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "DAILY_LOSS_BUDGET_UNAVAILABLE")

    def test_paper_daily_loss_budget_is_enforced_from_paper_evidence(self):
        self.policy(allocation_inr=None, daily_loss_budget_inr=500.0)
        under = self.service.evaluate(
            self.plan(), execution_environment="paper", now=NOW,
            paper_funds={"available_funds": 100000.0}, realized_loss_inr=100.0,
        )
        self.assertTrue(under.admitted, under.detail)
        over = self.service.evaluate(
            self.plan(), execution_environment="paper", now=NOW,
            paper_funds={"available_funds": 100000.0}, realized_loss_inr=900.0,
        )
        self.assertEqual(over.refusal_reason, "DAILY_LOSS_BUDGET_EXCEEDED")

    def test_missing_margin_evidence_refuses(self):
        self.policy(allocation_inr=100000.0)
        verdict = self.service.evaluate(self.plan(), now=NOW)
        self.assertEqual(verdict.refusal_reason, "MARGIN_UNAVAILABLE")

    def test_stale_margin_quote_refuses(self):
        self.policy(allocation_inr=100000.0)
        for age in (120, -1):
            verdict = self.service.evaluate(
                self.plan(), now=NOW, margin_evidence=self.margin(age_seconds=age)
            )
            self.assertEqual(verdict.refusal_reason, "MARGIN_QUOTE_STALE")

    def test_insufficient_margin_refuses(self):
        self.policy(allocation_inr=100000.0)
        verdict = self.service.evaluate(
            self.plan(), now=NOW, margin_evidence=self.margin(usable=10.0)
        )
        self.assertEqual(verdict.refusal_reason, "MARGIN_UNAVAILABLE")

    def test_reference_price_missing_refuses_when_a_notional_axis_is_configured(self):
        self.policy(allocation_inr=100000.0)
        leg = dict(self.plan()["resolved_plan"]["legs"][0])
        leg.pop("reference_price")
        verdict = self.service.evaluate(self.plan(leg=leg), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "REFERENCE_PRICE_UNAVAILABLE")
        self.assertEqual(verdict.detail["missing_for"], ["RELIANCE"])

    def test_catalog_invalid_refuses_and_unrelated_change_does_not(self):
        from backend.strategies.proposals import plan_invalidation_state

        self.policy(allocation_inr=100000.0)
        plan = self.plan()
        # An unrelated newer generation must NOT refuse (Phase 3 derived rule).
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
                    "VALUES ('gen-2', 'published', '2026-09-10T00:00:00+00:00')"
                )
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_records "
                    "(instrument_id, exchange, tradingsymbol, lifecycle_status, current_generation_id) "
                    "VALUES ('inst-OTHER', 'NSE', 'INFY', 'active', 'gen-2')"
                )
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_broker_mappings "
                    "(mapping_id, instrument_id, broker, broker_exchange, broker_symbol, "
                    " broker_token, valid_from_generation, is_current) "
                    "VALUES ('map-OTHER', 'inst-OTHER', 'kite', 'NSE', 'INFY', 200, 'gen-2', 1)"
                )
            )
            session.commit()

        state = plan_invalidation_state(plan, session_factory=self.factory)
        self.assertEqual(state["state"], "valid")
        self.assertTrue(
            self.service.evaluate(plan, now=NOW, margin_evidence=self.margin()).admitted
        )

        # Re-mapping the PINNED instrument refuses.
        with self.factory() as session:
            session.execute(
                text(
                    "UPDATE public.instrument_broker_mappings SET is_current = 0, "
                    "valid_to_generation = 'gen-2' WHERE instrument_id = 'inst-REL'"
                )
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_records "
                    "(instrument_id, exchange, tradingsymbol, lifecycle_status, current_generation_id) "
                    "VALUES ('inst-REL-NEW', 'NSE', 'RELIANCE', 'active', 'gen-2')"
                )
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_broker_mappings "
                    "(mapping_id, instrument_id, broker, broker_exchange, broker_symbol, "
                    " broker_token, valid_from_generation, is_current) "
                    "VALUES ('map-REL2', 'inst-REL-NEW', 'kite', 'NSE', 'RELIANCE', 100, 'gen-2', 1)"
                )
            )
            session.commit()
        verdict = self.service.evaluate(plan, now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "CATALOG_INVALID")


class ProductTests(AdmissionTestCase):
    def test_unknown_product_refuses(self):
        self.policy(allocation_inr=100000.0)
        leg = dict(self.plan()["resolved_plan"]["legs"][0], product="BO")
        verdict = self.service.evaluate(self.plan(leg=leg), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "SESSION_PRODUCT_INVALID")
        self.assertEqual(verdict.detail["invalid_products"], ["BO"])

    def test_known_products_admit(self):
        self.policy(allocation_inr=100000.0)
        for product in ("CNC", "MIS", "NRML"):
            leg = dict(self.plan()["resolved_plan"]["legs"][0], product=product)
            verdict = self.service.evaluate(
                self.plan(leg=leg), now=NOW, margin_evidence=self.margin()
            )
            self.assertTrue(verdict.admitted, (product, verdict.detail))


class OrderingTests(AdmissionTestCase):
    """The order is the contract: the first refusal wins, deterministically."""

    def test_first_refusal_wins(self):
        # No policy AND no margin: the policy check runs first.
        verdict = self.service.evaluate(self.plan(), now=NOW)
        self.assertEqual(verdict.refusal_reason, "ADMISSION_POLICY_MISSING")

        # Policy present, allocation blown AND margin missing: allocation wins.
        self.policy(allocation_inr=10.0)
        verdict = self.service.evaluate(self.plan(), now=NOW)
        self.assertEqual(verdict.refusal_reason, "ALLOCATION_EXCEEDED")

        # Allocation fine, catalog invalid AND margin missing: catalog wins.
        self.policy(allocation_inr=100000.0)
        verdict = self.service.evaluate(
            self.plan(), now=NOW, catalog_state={"state": "invalidated", "reason": "COORDINATE_REMAPPED"}
        )
        self.assertEqual(verdict.refusal_reason, "CATALOG_INVALID")

        # Catalog fine, product invalid AND margin missing: product wins.
        leg = dict(self.plan()["resolved_plan"]["legs"][0], product="BO")
        verdict = self.service.evaluate(self.plan(leg=leg), now=NOW)
        self.assertEqual(verdict.refusal_reason, "SESSION_PRODUCT_INVALID")

        # Everything fine except margin: margin is last, and it still refuses.
        verdict = self.service.evaluate(self.plan(), now=NOW)
        self.assertEqual(verdict.refusal_reason, "MARGIN_UNAVAILABLE")

    def test_verdict_is_repeatable(self):
        self.policy(allocation_inr=100000.0)
        first = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        second = self.service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertEqual(first.as_dict(), second.as_dict())


class MarketSessionTests(AdmissionTestCase):
    """Live orders need an open market session."""

    def test_a_live_increase_outside_the_session_refuses_market_closed(self):
        self.policy(allocation_inr=100000.0)
        service = self._service(
            market_session=_closed_session(
                "after_close", next_open="2026-09-18T09:15:00+05:30"
            )
        )
        verdict = service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "MARKET_CLOSED")
        self.assertEqual(verdict.detail["exchange"], "NSE")
        self.assertEqual(verdict.detail["reason"], "after_close")
        self.assertEqual(verdict.detail["next_open"], "2026-09-18T09:15:00+05:30")

    def test_a_live_reduction_outside_the_session_refuses_market_closed(self):
        self.policy(allocation_inr=100000.0)
        self.book(10)
        service = self._service(market_session=_closed_session("weekend"))
        leg = dict(self._leg(), signed_quantity=0)
        verdict = service.evaluate(self.plan(leg=leg), now=NOW, margin_evidence=self.margin())
        self.assertEqual(verdict.refusal_reason, "MARKET_CLOSED")

    def test_an_unreadable_calendar_refuses_a_live_increase_by_name(self):
        self.policy(allocation_inr=100000.0)
        service = self._service(market_session=_closed_session("calendar_unavailable"))
        verdict = service.evaluate(self.plan(), now=NOW, margin_evidence=self.margin())
        self.assertFalse(verdict.admitted)
        self.assertEqual(verdict.refusal_reason, "MARKET_CALENDAR_UNAVAILABLE")

    def test_paper_is_unchanged_by_a_closed_session(self):
        service = self._service(market_session=_closed_session("weekend"))
        verdict = service.evaluate(
            self.plan(),
            execution_environment="paper",
            now=NOW,
            paper_funds={"available_funds": 100000.0},
        )
        self.assertTrue(verdict.admitted, verdict.detail)


class StrategyRiskPolicyTests(AdmissionTestCase):
    """B2.5: the version's declared risk policy, enforced at admission.

    One refusal and one admit twin per gate. The declaration is resolved from the
    plan's OWN frozen version (plan -> proposal -> job -> version), so a declared
    policy is seeded through :meth:`declare_risk_policy` exactly as the platform
    writes it.
    """

    def _option_leg(
        self,
        *,
        side,
        option_type,
        strike,
        quantity=75,
        price,
        instrument_id,
    ):
        return {
            "instrument_id": instrument_id,
            "tradingsymbol": f"NIFTY26OCT{int(strike)}{option_type}",
            "broker_symbol": f"NIFTY26OCT{int(strike)}{option_type}",
            "broker_exchange": "NFO",
            "exchange": "NFO",
            "product": "NRML",
            "instrument_type": option_type,
            "option_type": option_type,
            "strike": float(strike),
            "expiry": "2026-10-29",
            "lot_size": 75,
            "ratio": 1,
            "side": side,
            "quantity": int(quantity),
            "signed_quantity": int(quantity) if side == "BUY" else -int(quantity),
            "reference_price": float(price),
        }

    def _vertical(self, *, unit=75):
        """A covered bear call spread: short 25000 CE, long 26000 CE."""
        return [
            self._option_leg(
                side="SELL", option_type="CE", strike=25000, quantity=unit,
                price=100.0, instrument_id="opt-short-25000CE",
            ),
            self._option_leg(
                side="BUY", option_type="CE", strike=26000, quantity=unit,
                price=80.0, instrument_id="opt-long-26000CE",
            ),
        ]

    def _option_plan(
        self,
        legs,
        *,
        phase="entry",
        option_run_id=None,
        generation=None,
        protection_policy=None,
        frozen_max_loss=None,
        plan_id="plan-1",
    ):
        option_run = {"phase": phase, "option_run_id": option_run_id}
        if generation is not None:
            option_run["based_on_generation"] = int(generation)
        resolved = {
            "target_kind": "option_structure",
            "product": "NRML",
            "expiry": "2026-10-29",
            "expiry_policy": "exit_before_cutoff",
            "legs": legs,
            "option_run": option_run,
        }
        if protection_policy is not None:
            resolved["protection_policy"] = protection_policy
        if frozen_max_loss is not None:
            resolved["max_loss"] = {
                "basis": "worst_case_at_expiry",
                "max_loss_inr": float(frozen_max_loss),
            }
        return self.plan(plan_kind="option_structure", resolved_plan=resolved, plan_id=plan_id)

    def _roll_plan(self, *, old_instrument_id="inst-OLD-25000CE"):
        rolled = [
            self._option_leg(
                side="SELL", option_type="CE", strike=25000, quantity=75,
                price=100.0, instrument_id="inst-NOV-25000CE",
            ),
            self._option_leg(
                side="BUY", option_type="CE", strike=26000, quantity=75,
                price=80.0, instrument_id="inst-NOV-26000CE",
            ),
        ]
        return self._option_plan(
            rolled, phase="adjust", option_run_id="run-opt", generation=1
        )

    def _seed_option_run(self, old_instrument_id, *, trades=None):
        from backend.options.execution.models import OptionRunState

        run = OptionRunState(
            strategy_run_id="run-opt",
            strategy_name="A",
            product="NRML",
            legs=[
                {
                    "leg_id": "plan-open:0",
                    "tradingsymbol": "NIFTY26OCT25000CE",
                    "transaction_type": "SELL",
                    "quantity": 75,
                    "product": "NRML",
                    "metadata": {"instrument_id": old_instrument_id},
                }
            ],
            trades=list(trades or []),
        )
        self.service._option_run_store.save_run(run)

    def _seed_opening_plan(self, *, old_instrument_id, price):
        resolved = {
            "legs": [
                {
                    "instrument_id": old_instrument_id,
                    "tradingsymbol": "NIFTY26OCT25000CE",
                    "product": "NRML",
                    "reference_price": float(price),
                }
            ]
        }
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT OR IGNORE INTO strategy_plans "
                    "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, "
                    " evaluation_kind, strategy_run_id, target_kind, payload, payload_sha256, "
                    " proposal_status, plan_kind, plan_hash, logical_plan, resolved_plan, "
                    " pinned_catalog_generation) "
                    "VALUES ('plan-open', 'prop-plan-open', 'stg-A', 'kite:A', 'plan-open', "
                    " 'run_now', 'run-1', 'option_structure', '{}', 'sha', 'validated', "
                    " 'option_structure', 'h', '{}', :resolved, :gen)"
                ),
                {"resolved": json.dumps(resolved), "gen": G1},
            )
            session.execute(
                text(
                    "INSERT INTO strategy_plan_option_runs "
                    "(plan_id, option_run_id, strategy_id, account_id, "
                    " execution_environment, phase) "
                    "VALUES ('plan-open', 'run-opt', 'stg-A', 'kite:A', 'live', 'entry')"
                )
            )
            session.commit()

    def _admitted(self, plan, **kwargs):
        verdict = self.service.evaluate(
            plan, now=NOW, margin_evidence=self.margin(usable=1000000.0), **kwargs
        )
        self.assertTrue(verdict.admitted, verdict.detail)
        return verdict

    def _refused(self, plan, reason, **kwargs):
        verdict = self.service.evaluate(
            plan, now=NOW, margin_evidence=self.margin(usable=1000000.0), **kwargs
        )
        self.assertFalse(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.refusal_reason, reason)
        return verdict

    # -- the policy must exist ---------------------------------------------

    def test_an_options_entry_without_a_declared_policy_is_refused(self):
        self.policy(allocation_inr=1000000.0)
        self._refused(self._option_plan(self._vertical()), "STRATEGY_RISK_POLICY_MISSING")

    def test_an_options_entry_with_a_declared_policy_is_admitted(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        verdict = self._admitted(self._option_plan(self._vertical()))
        self.assertEqual(verdict.detail["structure_family"], "vertical_spread")

    # -- structure family ---------------------------------------------------

    def test_a_structure_family_the_version_does_not_allow_is_refused(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["straddle"]})
        verdict = self._refused(
            self._option_plan(self._vertical()), "OPTION_STRUCTURE_FAMILY_NOT_ALLOWED"
        )
        self.assertEqual(verdict.detail["structure_family"], "vertical_spread")

    def test_an_allowed_structure_family_is_admitted(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {"allowed_structure_families": ["vertical_spread", "custom"]}
        )
        self._admitted(self._option_plan(self._vertical()))

    def test_an_expiry_policy_outside_the_allow_list_is_refused_by_name(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"expiry_policy": ["allow_cash_settlement"]})
        verdict = self._refused(
            self._option_plan(self._vertical()),
            "OPTION_EXPIRY_POLICY_NOT_ALLOWED",
        )
        self.assertEqual(verdict.detail["expiry_policy"], "exit_before_cutoff")
        self.assertEqual(
            verdict.detail["allowed_expiry_policies"], ["allow_cash_settlement"]
        )

    # -- naked exposure -----------------------------------------------------

    def test_live_ready_made_checks_frozen_hedges_and_lots_under_any_ready_made_label(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"naked_permitted": True})

        def plan(legs, label):
            frozen = self._option_plan(legs, protection_policy=self._index_exit_rule())
            frozen["resolved_plan"]["structure_id"] = label
            return frozen

        short, hedge = self._vertical()
        self._admitted(plan([short, hedge], "long_straddle"))
        for wrong_hedge in ({**hedge, "option_type": "PE"}, {**hedge, "expiry": "2026-11-05"}):
            self._refused(plan([short, wrong_hedge], "iron_condor"), "OPTION_NAKED_NOT_PERMITTED")
        self._refused(plan(self._vertical(unit=150), "iron_condor"), "READY_MADE_LIVE_ONE_LOT_REQUIRED")
        self._refused(plan([short, hedge, dict(hedge)], "buy_call"), "READY_MADE_LIVE_ONE_LOT_REQUIRED")

    def _short_call(self, *, instrument_id="opt-naked-25000CE"):
        return [
            self._option_leg(
                side="SELL", option_type="CE", strike=25000, quantity=75,
                price=100.0, instrument_id=instrument_id,
            )
        ]

    def _short_straddle(self):
        return [
            self._option_leg(
                side="SELL", option_type="CE", strike=25000, quantity=75,
                price=100.0, instrument_id="opt-naked-25000CE",
            ),
            self._option_leg(
                side="SELL", option_type="PE", strike=25000, quantity=75,
                price=100.0, instrument_id="opt-naked-25000PE",
            ),
        ]

    @staticmethod
    def _index_exit_rule():
        return {
            "rules": [
                {
                    "metric": "index_ltp",
                    "operator": "lte",
                    "threshold": 22000.0,
                    "action": "exit",
                }
            ]
        }

    def test_a_naked_target_is_refused_without_a_protection_exit_rule(self):
        self.policy(allocation_inr=1000000.0)
        # A naked option needs a frozen option protection exit rule.
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["short_single"],
                "naked_permitted": True,
            }
        )
        self._refused(
            self._option_plan(self._short_call()), "OPTION_NAKED_REQUIRES_STOP"
        )

    def test_a_declared_naked_structure_is_refused_without_the_version_permission(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["short_single"],
                "naked_permitted": False,
            }
        )
        self._refused(
            self._option_plan(
                self._short_call(), protection_policy={"naked": True, "stop_loss_pct": 25}
            ),
            "OPTION_NAKED_NOT_PERMITTED",
        )

    def test_a_permitted_naked_target_needs_a_frozen_protection_exit_rule(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["short_single"],
                "naked_permitted": True,
            }
        )
        # Permission is present, but no option protection exit rule is frozen.
        self._refused(
            self._option_plan(
                self._short_call(), protection_policy={"naked": True, "stop_loss_pct": 25}
            ),
            "OPTION_NAKED_REQUIRES_STOP",
        )

    def test_uncovered_target_requires_both_version_permission_and_frozen_intent(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({
            "allowed_structure_families": ["short_single"],
            "naked_permitted": True,
            "protection": {"stop_required": True},
        })
        for intent in (None, "true"):
            self._refused(self._option_plan(
                self._short_call(), protection_policy={**self._index_exit_rule(), "naked": intent},
            ), "OPTION_NAKED_NOT_PERMITTED")
        verdict = self._admitted(self._option_plan(
            self._short_call(), protection_policy={**self._index_exit_rule(), "naked": True},
        ))
        self.assertIsNone(verdict.detail["worst_case_loss_inr"])

    def test_option_short_straddle_stop_is_not_permission_to_go_uncovered(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["straddle"]})
        self._refused(self._option_plan(
            self._short_straddle(), protection_policy={**self._index_exit_rule(), "naked": True},
        ), "OPTION_NAKED_NOT_PERMITTED")

    def test_option_short_straddle_without_exit_rule_requires_stop(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["straddle"]})
        self._refused(
            self._option_plan(self._short_straddle()), "OPTION_NAKED_REQUIRES_STOP"
        )

    def test_option_short_straddle_explicit_naked_deny_wins_over_exit_rule(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {"allowed_structure_families": ["straddle"], "naked_permitted": False}
        )
        self._refused(
            self._option_plan(
                self._short_straddle(), protection_policy=self._index_exit_rule()
            ),
            "OPTION_NAKED_NOT_PERMITTED",
        )

    def test_option_missing_entry_premium_refuses_by_name(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        spread = self._vertical()
        spread[0].pop("reference_price")
        self._refused(self._option_plan(spread), "REFERENCE_PRICE_UNAVAILABLE")

    # -- max loss -----------------------------------------------------------

    def test_a_worst_case_over_the_declared_max_loss_is_refused(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "max_loss_inr": 50000.0,
            }
        )
        verdict = self._refused(
            self._option_plan(self._vertical()), "OPTION_MAX_LOSS_EXCEEDED"
        )
        self.assertEqual(verdict.detail["worst_case_loss_inr"], 73500.0)

    def test_a_worst_case_within_the_declared_max_loss_is_admitted(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "max_loss_inr": 100000.0,
            }
        )
        self._admitted(self._option_plan(self._vertical()))

    def test_the_frozen_plan_max_loss_may_only_tighten_further(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "max_loss_inr": 100000.0,
            }
        )
        self._refused(
            self._option_plan(self._vertical(), frozen_max_loss=50000.0),
            "OPTION_MAX_LOSS_EXCEEDED",
        )

    # -- notional, including the roll's overlap peak ------------------------

    def test_a_target_notional_over_the_declared_limit_is_refused(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "notional_limit_inr": 10000.0,
            }
        )
        verdict = self._refused(
            self._option_plan(self._vertical()), "STRATEGY_NOTIONAL_LIMIT_EXCEEDED"
        )
        self.assertEqual(verdict.detail["strategy_target_notional_inr"], 13500.0)

    def test_a_target_notional_within_the_declared_limit_is_admitted(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "notional_limit_inr": 20000.0,
            }
        )
        self._admitted(self._option_plan(self._vertical()))

    def test_a_roll_with_own_fills_within_the_limit_is_admitted(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "notional_limit_inr": 21500.0,
            }
        )
        old_instrument_id = "inst-OLD-25000CE"
        self._seed_option_run(
            old_instrument_id,
            trades=[
                {"leg_id": "plan-open:0", "quantity": 50, "price": 100.0},
                {"leg_id": "plan-open:0", "quantity": 25, "price": 120.0},
            ],
        )
        self.book_option_leg(old_instrument_id, -75)
        self.publish_state()

        verdict = self._admitted(self._roll_plan())
        self.assertEqual(verdict.detail["strategy_roll_peak_notional_inr"], 21500.0)
        self.assertEqual(
            verdict.detail["released_leg_valuation_sources"],
            [
                {
                    "coordinate": [old_instrument_id, "NRML"],
                    "valuation_source": "own_fills",
                }
            ],
        )

    def test_a_roll_with_own_fills_over_the_limit_is_refused(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "notional_limit_inr": 21499.0,
            }
        )
        old_instrument_id = "inst-OLD-25000CE"
        self._seed_option_run(
            old_instrument_id,
            trades=[
                {"leg_id": "plan-open:0", "quantity": 50, "price": 100.0},
                {"leg_id": "plan-open:0", "quantity": 25, "price": 120.0},
            ],
        )
        self.book_option_leg(old_instrument_id, -75)
        self.publish_state()

        verdict = self._refused(
            self._roll_plan(), "STRATEGY_NOTIONAL_LIMIT_EXCEEDED"
        )
        self.assertEqual(verdict.detail["strategy_roll_peak_notional_inr"], 21500.0)

    def test_a_roll_without_fills_uses_the_opening_plan_reference(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "notional_limit_inr": 22500.0,
            }
        )
        old_instrument_id = "inst-OLD-25000CE"
        self._seed_option_run(old_instrument_id)
        self._seed_opening_plan(old_instrument_id=old_instrument_id, price=120.0)
        self.book_option_leg(old_instrument_id, -75)
        self.publish_state()

        verdict = self._admitted(self._roll_plan())
        self.assertEqual(verdict.detail["strategy_roll_peak_notional_inr"], 22500.0)
        self.assertEqual(
            verdict.detail["released_leg_valuation_sources"],
            [
                {
                    "coordinate": [old_instrument_id, "NRML"],
                    "valuation_source": "opening_plan",
                }
            ],
        )

    def test_a_roll_overlap_is_never_checked_against_the_post_plan_book(self):
        """A roll holds BOTH generations; the post-plan book holds only one.

        The released generation carries no price of its own (the plan that closes
        it never names it), so the overlap peak is UNKNOWN rather than the
        post-plan book. A declared notional limit therefore refuses on unknown
        evidence instead of silently bounding the wrong number.
        """
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy(
            {
                "allowed_structure_families": ["vertical_spread"],
                "notional_limit_inr": 25000.0,
            }
        )
        self.book_option_leg("inst-OLD-25000CE", -75)
        self.publish_state()
        # A roll: the same shape on a NEW expiry is a different coordinate set,
        # so the plan releases the old generation and opens the new one.
        rolled = [
            self._option_leg(
                side="SELL", option_type="CE", strike=25000, quantity=75,
                price=100.0, instrument_id="opt-NOV-25000CE",
            ),
            self._option_leg(
                side="BUY", option_type="CE", strike=26000, quantity=75,
                price=80.0, instrument_id="opt-NOV-26000CE",
            ),
        ]
        plan = self._option_plan(
            rolled, phase="adjust", option_run_id="run-opt", generation=1
        )
        verdict = self._refused(plan, "REFERENCE_PRICE_UNAVAILABLE")
        self.assertTrue(verdict.detail["strategy_roll_peak_unavailable"])
        self.assertIsNone(verdict.detail["strategy_roll_peak_notional_inr"])
        self.assertEqual(
            verdict.detail["released_leg_valuation_sources"],
            [
                {
                    "coordinate": ["inst-OLD-25000CE", "NRML"],
                    "valuation_source": "unavailable",
                }
            ],
        )

    # -- risk reduction is never blocked ------------------------------------

    def test_an_exit_is_never_blocked_by_the_risk_policy(self):
        """Closing an uncovered structure is a REDUCTION: no policy can refuse it."""
        self.policy(allocation_inr=1000000.0)
        # Deliberately no declared policy at all: even STRATEGY_RISK_POLICY_MISSING
        # must not fire for work that removes exposure.
        closing = [
            self._option_leg(
                side="BUY", option_type="CE", strike=25000, quantity=75,
                price=100.0, instrument_id="opt-naked-25000CE",
            )
        ]
        verdict = self._admitted(
            self._option_plan(closing, phase="exit", option_run_id="run-opt")
        )
        self.assertNotIn("risk_policy_applies", verdict.detail)

    def test_dispatch_rechecks_the_second_leg_against_another_setups_partial_position(self):
        self._assert_second_leg_conflict(-25)

    def test_live_same_side_overlap_is_refused_at_admission_and_writer_only_for_the_same_product(self):
        self._assert_second_leg_conflict(25)
        with self.factory.begin() as session:
            session.execute(text("UPDATE strategy_position_projection SET product='MIS'"))
        self._admitted(self._option_plan(self._vertical()))

    def test_uncertain_live_option_step_keeps_the_contract_after_the_hold_is_released(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        plan = self._option_plan(self._vertical())
        with self.factory.begin() as session:
            session.execute(text("INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                                 "VALUES ('stg-B', 'app:o', 'B', 'kite:A', 'active')"))
        self.reserve(100, strategy_id="stg-B", plan_id="peer", status="released")
        with self.factory.begin() as session:
            session.execute(text("UPDATE strategy_plans SET plan_kind='option_structure', "
                                 "target_kind='option_structure', resolved_plan=:plan "
                                 "WHERE plan_id='peer'"), {"plan": json.dumps(plan["resolved_plan"])})
            session.execute(text("INSERT INTO order_request_steps "
                                 "(submission_id, plan_id, step_no, step_ref, strategy_id, account_id, "
                                 " execution_environment, state) "
                                 "VALUES ('step', 'peer', 1, 'ref', 'stg-B', 'kite:A', 'live', 'uncertain')"))
        refused = self._refused(plan, "OPTION_DIRECTION_CONFLICT")
        self.assertEqual(refused.detail["conflicting_plan_id"], "peer")
        self.assertEqual(refused.detail["source"], "pending")
        with self.factory.begin() as session:
            session.execute(text("UPDATE order_request_steps SET state='rejected' WHERE plan_id='peer'"))
        self._admitted(plan)

    def test_only_the_bound_live_run_may_continue_on_an_unpublished_option_contract(self):
        from backend.strategies.financing import option_direction_conflict

        self._seed_opening_plan(old_instrument_id="opt-short-25000CE", price=100.0)
        with self.factory.begin() as session:
            session.execute(text("CREATE TABLE public.strategy_plan_option_runs AS "
                                 "SELECT * FROM main.strategy_plan_option_runs"))
            session.execute(text("CREATE TABLE public.option_run_states "
                                 "(strategy_run_id TEXT, product TEXT, status TEXT, legs TEXT, metadata TEXT, trades TEXT)"))
            session.execute(text("INSERT INTO public.option_run_states "
                                 "VALUES ('run-opt', 'NRML', 'entered', :legs, '{}', '[]')"),
                            {"legs": json.dumps([dict(self._vertical()[0], leg_id="short")])})

            def conflict(**kwargs):
                plan = self._option_plan(self._vertical(), **kwargs)
                return option_direction_conflict(session, plan, execution_environment="live")

            self.assertEqual(conflict()["source"], "active_run")
            self.assertIsNone(conflict(plan_id="plan-open"))
            self.assertIsNone(conflict(phase="adjust", option_run_id="run-opt", generation=1))

    def _assert_second_leg_conflict(self, quantity):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        plan = self._option_plan(self._vertical())
        self._admitted(plan)
        self.book_option_leg("opt-long-26000CE", quantity)
        with self.factory() as session:
            session.execute(text("INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                                 "VALUES ('stg-B', 'app:o', 'B', 'kite:A', 'active')"))
            session.execute(text("UPDATE strategy_position_projection SET strategy_id='stg-B', "
                                 "tradingsymbol='NIFTY26OCT26000CE'"))
            session.commit()
        refused = self._refused(plan, "OPTION_DIRECTION_CONFLICT", exclude_plan_id="plan-1")
        self.assertEqual(refused.detail["conflicting_strategy_id"], "stg-B")
        self.assertEqual(refused.detail["tradingsymbol"], "NIFTY26OCT26000CE")
        self.assertEqual(refused.detail["source"], "position")

        # The writer rechecks the entire basket before even its first leg.
        import asyncio
        from types import SimpleNamespace
        from backend.strategies.live_adapter import LivePlanAdapter, OrderNotSent

        adapter = SimpleNamespace(session_factory=self.factory)
        spec = SimpleNamespace(product="NRML", lane="option_structure", increases_exposure=True)
        with self.assertRaises(OrderNotSent) as blocked:
            asyncio.run(LivePlanAdapter._send_preflight(
                adapter, None, plan, self._vertical()[0], spec, 75, "SELL", {}, None
            ))
        self.assertEqual(blocked.exception.detail["code"], "OPTION_DIRECTION_CONFLICT")
        self.assertEqual(blocked.exception.detail["tradingsymbol"], "NIFTY26OCT26000CE")

    def test_hedge_removal_while_the_short_remains_requires_renewed_authority(self):
        self.policy(allocation_inr=1000000.0)
        self.book_option_leg("opt-short-25000CE", -75)
        self.book_option_leg("opt-long-26000CE", 75)
        self.publish_state()
        self.declare_risk_policy({"allowed_structure_families": ["short_single"]})
        for naked in (False, True):
            plan = self._option_plan(
                [self._vertical()[0]], phase="adjust", option_run_id="run-opt", generation=1,
                protection_policy={**self._index_exit_rule(), "naked": naked},
            )
            self._refused(plan, "OPTION_NAKED_NOT_PERMITTED")

    def test_a_risk_reducing_adjust_is_never_blocked_by_the_risk_policy(self):
        self.policy(allocation_inr=1000000.0)
        self.book_option_leg("opt-short-25000CE", -150)
        self.book_option_leg("opt-long-26000CE", 150)
        self.publish_state()
        # Both held coordinates shrink: a pure reduction, so no policy applies.
        plan = self._option_plan(
            self._vertical(unit=75),
            phase="adjust",
            option_run_id="run-opt",
            generation=1,
        )
        verdict = self.service.evaluate(
            plan, now=NOW, margin_evidence=self.margin(usable=1000000.0)
        )
        self.assertTrue(verdict.admitted, verdict.detail)
        self.assertNotIn("risk_policy_applies", verdict.detail)

    def test_shared_grant_respects_investing_cash_and_existing_loss_constraints(self):
        from backend.strategies.execution_authorization import ExecutionAuthorizationService

        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        plan = self._option_plan(self._vertical())
        authorization = ExecutionAuthorizationService(self.factory)
        authorization.set_mode("app:o", "stg-A", "autonomous", actor="app:o")
        pool = {"policy_version": 1, "trading_budget_inr": 90000,
                "investing_reserve_inr": 20000, "cash_buffer_inr": 5000}
        authorization.issue_grant(
            "app:o", "stg-A", actor="app:o", idempotency_key="shared-budget", version_id="ver-stg-A",
            execution_environment="paper", shared_options_funding=pool, now=NOW,
        )

        def evaluate(target, cash):
            return self.service.evaluate(target, now=NOW, execution_environment="paper",
                                         paper_funds={"available_funds": cash})

        accepted = evaluate(plan, 98500)
        self.assertTrue(accepted.admitted, accepted.detail)
        self.assertEqual(accepted.detail["shared_options_funding"]["available_inr"], 73500)
        self.assertEqual(accepted.detail["plan_requirement_inr"], 73500)
        self.assertIsNone(accepted.detail["effective_max_loss_inr"])
        self.assertEqual(evaluate(plan, 98499).refusal_reason, "SHARED_TRADING_BUDGET_EXCEEDED")
        self.assertEqual(evaluate(plan, None).refusal_reason, "SHARED_TRADING_FUNDS_UNAVAILABLE")
        limited = self._option_plan(self._vertical(), frozen_max_loss=5000)
        self.assertEqual(evaluate(limited, 100000).refusal_reason, "OPTION_MAX_LOSS_EXCEEDED")
        self.assertEqual(evaluate(self.plan(), 100000).refusal_reason, "SHARED_OPTIONS_POLICY_MISMATCH")
        self._refused(plan, "ADMISSION_POLICY_MISSING")  # a paper grant grants no live access

    def test_allocated_grant_cannot_spend_the_investing_reserve(self):
        from backend.strategies.execution_authorization import ExecutionAuthorizationService

        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        plan = self._option_plan(self._vertical())
        authorization = ExecutionAuthorizationService(self.factory)
        authorization.set_mode("app:o", "stg-A", "autonomous", actor="app:o")
        authorization.issue_grant(
            "app:o", "stg-A", actor="app:o", idempotency_key="allocated-budget", version_id="ver-stg-A",
            execution_environment="paper", now=NOW, account_funding={
                "policy_version": 1, "trading_budget_inr": 90000,
                "investing_reserve_inr": 20000, "cash_buffer_inr": 5000,
            },
        )
        def evaluate(cash):
            return self.service.evaluate(plan, now=NOW, execution_environment="paper",
                                         paper_funds={"available_funds": cash})

        accepted = evaluate(100000)
        self.assertTrue(accepted.admitted, accepted.detail)
        self.assertEqual(accepted.detail["account_funding"]["available_inr"], 75000)
        self.assertNotIn("shared_options_funding", accepted.detail)
        self.assertEqual(evaluate(25000).refusal_reason, "ACCOUNT_BUDGET_EXCEEDED")

    def test_option_basket_margin_is_reserved_even_without_a_strategy_margin_limit(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"allowed_structure_families": ["vertical_spread"]})
        plan = self._option_plan(self._vertical())
        for usable, reason in [(30000, "MARGIN_UNAVAILABLE"), (35000, None)]:
            verdict = self.service.evaluate(
                plan, now=NOW, margin_evidence=self.margin(usable=usable, required_margin_inr=35000),
            )
            self.assertEqual(verdict.refusal_reason, reason)
            self.assertEqual(verdict.detail["plan_requirement_inr"], 35000)

    def test_live_option_margin_limit_uses_required_margin_and_bites(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"margin_limit_inr": 2000.0})
        plan = self._option_plan(self._vertical())

        over = self.service.evaluate(
            plan,
            now=NOW,
            margin_evidence=self.margin(usable=1000000.0, required_margin_inr=2001.0),
        )
        under = self.service.evaluate(
            plan,
            now=NOW,
            margin_evidence=self.margin(usable=1000000.0, required_margin_inr=1000.0),
        )

        self.assertFalse(over.admitted, over.detail)
        self.assertEqual(over.refusal_reason, "MARGIN_INSUFFICIENT")
        self.assertEqual(over.detail["margin_required_inr"], 2001.0)
        self.assertTrue(under.admitted, under.detail)
        self.assertEqual(under.detail["margin_required_inr"], 1000.0)

    def test_live_option_margin_unavailable_and_stale_have_lane_names(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"margin_limit_inr": 2000.0})
        plan = self._option_plan(self._vertical())

        unavailable = self.service.evaluate(
            plan, now=NOW, margin_evidence=self.margin(usable=1000000.0, required_margin_inr=None)
        )
        stale = self.service.evaluate(
            plan,
            now=NOW,
            margin_evidence=self.margin(
                usable=1000000.0, required_margin_inr=1000.0, age_seconds=61
            ),
        )

        self.assertEqual(
            unavailable.refusal_reason, "LIVE_OPTION_MARGIN_EVIDENCE_UNAVAILABLE"
        )
        self.assertEqual(stale.refusal_reason, "LIVE_OPTION_MARGIN_EVIDENCE_STALE")

    def test_live_roll_peak_exceeds_the_margin_limit(self):
        self.policy(allocation_inr=1000000.0)
        self.declare_risk_policy({"margin_limit_inr": 3000.0})
        plan = self._roll_plan()

        verdict = self.service.evaluate(
            plan,
            now=NOW,
            margin_evidence=self.margin(
                usable=1000000.0,
                required_margin_inr=3001.0,
                margin_basis="roll_peak",
            ),
        )

        self.assertFalse(verdict.admitted, verdict.detail)
        self.assertEqual(verdict.refusal_reason, "MARGIN_INSUFFICIENT")
        self.assertEqual(verdict.detail["margin_basis"], "roll_peak")


class LiveMarginEvidenceReaderTests(unittest.TestCase):
    """The ONE CNC funding reader: funds evidence and honest failure modes.

    The reader feeds admission, so its failure semantics matter as much as its
    happy path: a broker read that genuinely failed is unavailable evidence
    (``None``), while a PROGRAMMING error must surface instead of masquerading as
    "there is no money".
    """

    def _plan(self):
        return {
            "resolved_plan": {
                "legs": [
                    {
                        "instrument_id": "inst-REL",
                        "exchange": "NSE",
                        "tradingsymbol": "RELIANCE",
                        "broker_exchange": "NSE",
                        "broker_symbol": "RELIANCE",
                        "broker_token": 100,
                        "product": "CNC",
                        "signed_quantity": 10,
                        "reference_price": 100.0,
                    }
                ]
            }
        }

    def test_the_reader_reports_cnc_cash_and_the_broker_order_margin(self):
        from backend.strategies import plan_pipeline

        with mock.patch.object(plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()), mock.patch.object(
            plan_pipeline, "_leg_margin_required_inr", lambda *a, **k: 1000.0
        ), mock.patch.object(plan_pipeline, "_cnc_available_cash", lambda *a, **k: 5000.0):
            evidence = plan_pipeline.live_margin_evidence(
                "kite:A", self._plan(), session_factory=lambda: None
            )

        self.assertEqual(evidence["usable"], 5000.0)
        self.assertEqual(evidence["required_inr"], 1000.0)
        self.assertEqual(evidence["required_margin_inr"], 1000.0)
        self.assertEqual(evidence["account_scope"], "kite:A")
        self.assertEqual(evidence["legs"], ["inst-REL"])
        self.assertIn("source", evidence)
        self.assertIsInstance(evidence["as_of"], datetime)

    def test_roll_margin_is_dated_before_either_contract_or_cash_is_read(self):
        from backend.strategies import plan_pipeline

        plan = self._plan()
        plan["resolved_plan"].update(target_kind="target_futures", roll={"role": "open_new"},
                                     old_legs=[{"instrument_id": "old"}])
        clock = mock.Mock(return_value=NOW)

        def read_margin(*args):
            clock.return_value += timedelta(seconds=40)
            return 1000.0

        with mock.patch.object(plan_pipeline, "_live_kite_for_account", return_value=object()), mock.patch.object(
            plan_pipeline, "_leg_margin_required_inr", side_effect=read_margin
        ), mock.patch.object(plan_pipeline, "_cnc_available_cash", return_value=5000), mock.patch.object(
            plan_pipeline, "_utcnow", clock
        ):
            evidence = plan_pipeline.live_margin_evidence("kite:A", plan)
        self.assertEqual(evidence["as_of"], NOW)
        self.assertEqual(clock.return_value - evidence["as_of"], timedelta(seconds=80))

    def test_weighted_rebalance_skips_the_zero_target_without_a_price(self):
        from types import SimpleNamespace
        from backend.strategies.plan_pipeline import _leg_margin_required_inr

        plan = {"resolved_plan": {"capital_basis_inr": 1000}}
        legs = [
            {"tradingsymbol": "EXIT", "target_weight": 0},
            {"tradingsymbol": "ENTRY", "target_weight": 1, "reference_price": 100},
        ]
        with mock.patch("backend.broker_api.orders.service.OrdersService.order_margins",
                        return_value=[SimpleNamespace(total=1000)]) as margins:
            self.assertEqual(_leg_margin_required_inr(object(), "kite:A", plan, legs), 1000)
        self.assertEqual([(leg.tradingsymbol, leg.quantity) for leg in margins.call_args.args[1]], [("ENTRY", 10)])

    def test_a_programming_error_inside_the_reader_propagates(self):
        from backend.strategies import plan_pipeline

        with mock.patch.object(plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()), mock.patch.object(
            plan_pipeline, "_leg_margin_required_inr", lambda *a, **k: 0.0
        ), mock.patch.object(plan_pipeline, "_cnc_available_cash", side_effect=TypeError("bug")):
            with self.assertRaises(TypeError):
                plan_pipeline.live_margin_evidence("kite:A", self._plan())

    def test_a_genuine_read_failure_is_unavailable_evidence(self):
        from backend.strategies import plan_pipeline

        with mock.patch.object(plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()), mock.patch.object(
            plan_pipeline, "_leg_margin_required_inr", lambda *a, **k: 0.0
        ), mock.patch.object(plan_pipeline, "_cnc_available_cash", side_effect=RuntimeError("broker down")):
            self.assertIsNone(plan_pipeline.live_margin_evidence("kite:A", self._plan()))

    def test_cnc_cash_is_read_from_the_portfolio_snapshot(self):
        from backend.strategies.plan_pipeline import _cnc_available_cash

        class _Kite:
            def __init__(self, funds):
                self._funds = funds

            def margins(self):
                return self._funds

            def holdings(self):
                return []

            def positions(self):
                return {"net": [], "day": []}

            def profile(self):
                return {"meta": {}}

        self.assertEqual(_cnc_available_cash(_Kite({"equity": {"available": {"live_balance": 0.0}}}), "kite:A"), 0.0)
        self.assertEqual(
            _cnc_available_cash(_Kite({"equity": {"available": {"live_balance": 1234.5}}}), "kite:A"), 1234.5
        )

    def test_funds_include_todays_deposit_and_exclude_collateral(self):
        from types import SimpleNamespace

        from backend.strategies.plan_pipeline import _cnc_available_cash, _option_available_funds

        funds = {"equity": {"net": 393342.95, "available": {
            "cash": -1102.3, "opening_balance": -1102.3, "intraday_payin": 250000,
            "live_balance": 248897.65, "collateral": 144445.3,
        }}}
        kite = SimpleNamespace(
            margins=lambda: funds, holdings=lambda: [],
            positions=lambda: {"net": [], "day": []}, profile=lambda: {"meta": {}},
        )
        self.assertEqual(_cnc_available_cash(kite, "kite:A"), 248897.65)
        self.assertEqual(_option_available_funds(kite), 248897.65)


class LiveOptionMarginReaderTests(unittest.TestCase):
    """The option reader is a broker BASKET read with honest roll-peak math."""

    @staticmethod
    def _plan(*, old_legs=None):
        resolved = {
            "option_run": {"phase": "entry" if old_legs is None else "adjust"},
            "legs": [
                {
                    "instrument_id": "opt-short",
                    "broker_exchange": "NFO",
                    "broker_symbol": "SHORT",
                    "product": "NRML",
                    "signed_quantity": -75,
                    "reference_price": 100.0,
                },
                {
                    "instrument_id": "opt-long",
                    "broker_exchange": "NFO",
                    "broker_symbol": "LONG",
                    "product": "NRML",
                    "signed_quantity": 75,
                    "reference_price": 40.0,
                },
            ],
        }
        if old_legs is not None:
            resolved["old_legs"] = old_legs
        return {"plan_kind": "option_structure", "resolved_plan": resolved}

    def test_entry_keeps_the_larger_initial_basket_requirement(self):
        from backend.strategies import plan_pipeline

        with mock.patch.object(
            plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()
        ), mock.patch.object(
            plan_pipeline, "_basket_required_inr", lambda *a, **k: (34567.0, 23456.0)
        ), mock.patch.object(
            plan_pipeline, "_option_available_funds", lambda _kite: 123456.0
        ):
            evidence = plan_pipeline.option_live_margin_evidence(
                "kite:A", self._plan(), session_factory=lambda: None
            )

        self.assertEqual(evidence["usable"], 123456.0)
        self.assertEqual(evidence["required_margin_inr"], 34567.0)
        self.assertEqual(evidence["margin_basis"], "basket_initial")
        self.assertEqual(evidence["breakdown"]["final_required_inr"], 23456.0)

    def test_roll_carrys_the_maximum_overlap_basket(self):
        from backend.strategies import plan_pipeline

        with mock.patch.object(
            plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()
        ), mock.patch.object(
            plan_pipeline,
            "_basket_required_inr",
            side_effect=[(24567.0, 23456.0), (34567.0, 31234.0)],
        ), mock.patch.object(
            plan_pipeline, "_option_available_funds", lambda _kite: 40000.0
        ):
            evidence = plan_pipeline.option_live_margin_evidence(
                "kite:A",
                self._plan(old_legs=[{"signed_quantity": -75, "reference_price": 90.0}]),
            )

        self.assertEqual(evidence["required_margin_inr"], 34567.0)
        self.assertEqual(evidence["margin_basis"], "roll_peak")
        self.assertEqual(evidence["breakdown"]["peak_required_inr"], 34567.0)

    def test_a_missing_roll_overlap_is_never_the_final_requirement(self):
        from backend.strategies import plan_pipeline

        with mock.patch.object(
            plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()
        ), mock.patch.object(
            plan_pipeline,
            "_basket_required_inr",
            side_effect=[(24567.0, 23456.0), None],
        ):
            with self.assertRaises(plan_pipeline.OptionMarginEvidenceRefusal) as ctx:
                plan_pipeline.option_live_margin_evidence(
                    "kite:A",
                    self._plan(old_legs=[{"signed_quantity": -75, "reference_price": 90.0}]),
                )
        self.assertEqual(ctx.exception.reason_code, "LIVE_OPTION_ROLL_PEAK_UNAVAILABLE")

    def test_exit_requires_funds_but_not_option_margin(self):
        from backend.strategies import plan_pipeline

        plan = self._plan()
        plan["resolved_plan"]["option_run"]["phase"] = "exit"
        with mock.patch.object(
            plan_pipeline, "_live_kite_for_account", lambda *a, **k: object()
        ), mock.patch.object(
            plan_pipeline, "_basket_required_inr", side_effect=AssertionError("no basket")
        ), mock.patch.object(
            plan_pipeline,
            "_option_available_funds",
            mock.Mock(return_value=123.0),
        ) as funds:
            evidence = plan_pipeline.option_live_margin_evidence("kite:A", plan)

        self.assertEqual(evidence["required_margin_inr"], 0.0)
        self.assertEqual(evidence["usable"], 123.0)
        funds.assert_called_once()

    def test_wrong_broker_account_scope_is_named(self):
        from backend.strategies import plan_pipeline

        class _WrongKite:
            account_scope = "kite:B"

        with mock.patch.object(
            plan_pipeline, "_live_kite_for_account", lambda *a, **k: _WrongKite()
        ):
            with self.assertRaises(plan_pipeline.OptionMarginEvidenceRefusal) as ctx:
                plan_pipeline.option_live_margin_evidence("kite:A", self._plan())
        self.assertEqual(
            ctx.exception.reason_code, "LIVE_OPTION_MARGIN_EVIDENCE_SCOPE_MISMATCH"
        )

    def test_an_absent_or_non_numeric_cash_is_unavailable_never_zero(self):
        from backend.strategies.plan_pipeline import _cnc_available_cash

        class _Kite:
            def __init__(self, funds):
                self._funds = funds

            def margins(self):
                return self._funds

            def holdings(self):
                return []

            def positions(self):
                return {"net": [], "day": []}

            def profile(self):
                return {"meta": {}}

        cases = (
            {},
            {"equity": {}},
            {"equity": {"available": {}}},
            {"equity": {"available": {"live_balance": None}}},
            {"equity": {"available": {"live_balance": "n/a"}}},
            {"equity": {"available": {"live_balance": {"amount": 10}}}},
        )
        for funds in cases:
            with self.subTest(funds=funds):
                self.assertIsNone(_cnc_available_cash(_Kite(funds), "kite:A"))


class DailyLossBudgetTests(AdmissionTestCase):
    """The strategy daily-loss budget and the account-wide cap, at admission.

    Both controls read EVIDENCE (today's realized loss / the broker day P&L); the
    reader that produces that evidence is exercised separately. What matters here
    is the verdict shape: an increase is refused by name, a reduction never is,
    and unreadable cap evidence fails closed.
    """

    def test_a_live_increase_reaching_the_budget_is_refused_by_name(self):
        self.policy(allocation_inr=1000.0, daily_loss_budget_inr=500.0)

        under = self.service.evaluate(
            self.plan(), now=NOW, margin_evidence=self.margin(), realized_loss_inr=499.0
        )
        self.assertTrue(under.admitted, under.detail)

        reached = self.service.evaluate(
            self.plan(), now=NOW, margin_evidence=self.margin(), realized_loss_inr=500.0
        )
        self.assertEqual(reached.refusal_reason, "DAILY_LOSS_BUDGET_EXCEEDED")
        self.assertEqual(reached.detail["realized_loss_inr"], 500.0)

    def test_a_reduction_is_never_blocked_by_a_realized_loss(self):
        # The strategy already holds 20; a target of 10 REDUCES exposure.
        self.policy(allocation_inr=1000.0, daily_loss_budget_inr=500.0)
        self.book(20)
        self.publish_state()
        plan = self.plan()
        exposure = self.service.plan_exposure(plan, execution_environment="live")
        self.assertFalse(
            any(row["increases_exposure"] for row in exposure["per_instrument"]),
            exposure["per_instrument"],
        )

        # A budget of 500 with a 9000 loss must still let a reduction through.
        verdict = self.service.evaluate(
            plan, now=NOW, margin_evidence=self.margin(), realized_loss_inr=9000.0
        )
        self.assertTrue(verdict.admitted, verdict.detail)

    def test_the_account_cap_refuses_a_live_increase(self):
        self.policy(allocation_inr=1000.0)
        under = self.service.evaluate(
            self.plan(),
            now=NOW,
            margin_evidence=self.margin(),
            account_daily_loss_cap_inr=5000.0,
            account_day_pnl_inr=-4999.0,
        )
        self.assertTrue(under.admitted, under.detail)

        reached = self.service.evaluate(
            self.plan(),
            now=NOW,
            margin_evidence=self.margin(),
            account_daily_loss_cap_inr=5000.0,
            account_day_pnl_inr=-5000.0,
        )
        self.assertEqual(reached.refusal_reason, "ACCOUNT_DAILY_LOSS_CAP_REACHED")
        self.assertEqual(reached.detail["evidence"], "read")

    def test_the_account_cap_with_unreadable_evidence_fails_closed(self):
        self.policy(allocation_inr=1000.0)
        verdict = self.service.evaluate(
            self.plan(),
            now=NOW,
            margin_evidence=self.margin(),
            account_daily_loss_cap_inr=5000.0,
            account_day_pnl_inr=None,
        )
        self.assertEqual(verdict.refusal_reason, "ACCOUNT_DAILY_LOSS_CAP_REACHED")
        self.assertEqual(verdict.detail["evidence"], "unavailable")

    def test_unknown_account_settings_refuse_only_live_increases(self):
        self.policy(allocation_inr=1000.0)
        kwargs = dict(now=NOW, margin_evidence=self.margin(), account_loss_settings_unavailable=True)
        verdict = self.service.evaluate(self.plan(), **kwargs)
        self.assertEqual(verdict.refusal_reason, "ACCOUNT_LOSS_SETTINGS_UNAVAILABLE")
        self.book(20)
        self.publish_state()
        reduction = self.service.evaluate(self.plan(), **kwargs)
        self.assertTrue(reduction.admitted, reduction.detail)

    def test_the_account_cap_never_blocks_a_reduction(self):
        self.policy(allocation_inr=1000.0)
        self.book(20)
        self.publish_state()
        verdict = self.service.evaluate(
            self.plan(),
            now=NOW,
            margin_evidence=self.margin(),
            account_daily_loss_cap_inr=5000.0,
            account_day_pnl_inr=-90000.0,
        )
        self.assertTrue(verdict.admitted, verdict.detail)

    def test_the_account_cap_never_applies_to_paper(self):
        self.policy(allocation_inr=None)
        verdict = self.service.evaluate(
            self.plan(),
            execution_environment="paper",
            now=NOW,
            paper_funds={"available_funds": 100000.0},
            account_daily_loss_cap_inr=1.0,
            account_day_pnl_inr=-100000.0,
        )
        self.assertTrue(verdict.admitted, verdict.detail)


def _fill_fact(order_id, instrument_token, product, signed_quantity, price, moment):
    from backend.strategies.daily_loss import FillFact

    return FillFact(
        order_id=order_id,
        instrument_token=instrument_token,
        product=product,
        signed_quantity=signed_quantity,
        price=price,
        effective_at=moment,
    )


class RealizedPnlCalcTests(unittest.TestCase):
    """The average-cost fold behind ``daily_loss_budget_inr`` (pure arithmetic)."""

    DAY = date(2026, 9, 17)

    def _at(self, hour, minute=0):
        from backend.strategies.daily_loss import IST

        return datetime(2026, 9, 17, hour, minute, tzinfo=IST)

    def test_a_buy_then_sell_round_trip_realizes_the_gain(self):
        from backend.strategies.daily_loss import realized_pnl_for_session

        result = realized_pnl_for_session(
            [
                _fill_fact("o1", 100, "CNC", 10, 100.0, self._at(9, 20)),
                _fill_fact("o2", 100, "CNC", -10, 110.0, self._at(14, 0)),
            ],
            session_day=self.DAY,
        )

        self.assertAlmostEqual(result.gross_pnl_inr, 100.0)
        self.assertAlmostEqual(result.charges_inr, 0.0)
        self.assertEqual(result.loss_inr, 0.0)
        self.assertEqual(result.fill_count, 2)

    def test_a_partial_close_realizes_only_the_closed_slice(self):
        from backend.strategies.daily_loss import realized_pnl_for_session

        result = realized_pnl_for_session(
            [
                _fill_fact("o1", 100, "CNC", 10, 100.0, self._at(9, 20)),
                _fill_fact("o2", 100, "CNC", -4, 90.0, self._at(11, 0)),
            ],
            session_day=self.DAY,
        )

        self.assertAlmostEqual(result.gross_pnl_inr, -40.0)
        self.assertAlmostEqual(result.loss_inr, 40.0)

    def test_charges_are_subtracted_for_orders_that_filled_today(self):
        from backend.strategies.daily_loss import realized_pnl_for_session

        result = realized_pnl_for_session(
            [
                _fill_fact("o1", 100, "CNC", 10, 100.0, self._at(9, 20)),
                _fill_fact("o2", 100, "CNC", -10, 90.0, self._at(11, 0)),
            ],
            session_day=self.DAY,
            charges_by_order={"o1": 5.0, "o2": 7.5},
        )

        self.assertAlmostEqual(result.gross_pnl_inr, -100.0)
        self.assertAlmostEqual(result.charges_inr, 12.5)
        self.assertAlmostEqual(result.net_pnl_inr, -112.5)
        self.assertAlmostEqual(result.loss_inr, 112.5)

    def test_an_earlier_days_position_realizes_only_when_it_closes_today(self):
        from backend.strategies.daily_loss import IST, realized_pnl_for_session

        yesterday = datetime(2026, 9, 16, 10, 0, tzinfo=IST)
        result = realized_pnl_for_session(
            [
                _fill_fact("o0", 100, "CNC", 10, 100.0, yesterday),
                _fill_fact("o1", 100, "CNC", -10, 90.0, self._at(11, 0)),
            ],
            session_day=self.DAY,
        )

        # Only the closing fill's realized -100 is today's loss; yesterday's open
        # is not a fill of today.
        self.assertAlmostEqual(result.gross_pnl_inr, -100.0)
        self.assertEqual(result.fill_count, 1)

    def test_the_session_day_is_the_ist_calendar_day(self):
        from backend.strategies.daily_loss import session_date

        # 19:00 UTC on the 16th is 00:30 IST on the 17th.
        self.assertEqual(
            session_date(datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc)),
            date(2026, 9, 17),
        )


class StrategyDailyLossReaderTests(unittest.TestCase):
    """The DB reader wiring: attributed live fills and their order-level charges."""

    NOW = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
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
            cursor.execute(
                "CREATE TABLE public.order_trade_fills ("
                " account_id TEXT, trade_id TEXT, order_id TEXT, instrument_token INTEGER,"
                " product TEXT, transaction_type TEXT, quantity INTEGER, price REAL,"
                " fill_timestamp TEXT)"
            )
            cursor.execute(
                "CREATE TABLE public.worker_live_execution_links ("
                " account_id TEXT, broker_order_id TEXT, strategy_run_id TEXT, trade_id TEXT)"
            )
            cursor.execute(
                "CREATE TABLE public.live_order_intents ("
                " account_id TEXT, broker_order_id TEXT, strategy_run_id TEXT,"
                " cost_contract_json TEXT)"
            )
            dbapi_connection.commit()

        from backend.strategies.attribution_models import Strategy, StrategyIdea, StrategyRunBinding

        _Base.metadata.create_all(
            self.engine,
            tables=[StrategyIdea.__table__, Strategy.__table__, StrategyRunBinding.__table__],
        )
        self.factory = sessionmaker(bind=self.engine)
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                    "VALUES ('stg-A', 'app:o', 'A', 'kite:A', 'active')"
                )
            )
            session.execute(
                text(
                    "INSERT INTO strategy_run_bindings "
                    "(strategy_run_id, strategy_id, owner_id, account_id, "
                    " execution_environment, bound_by, binding_source) "
                    "VALUES ('run-1', 'stg-A', 'app:o', 'kite:A', 'live', 'app:o', 'hosted_job')"
                )
            )
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    def _link(self, order_id, *, run_id="run-1"):
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.worker_live_execution_links "
                    "(account_id, broker_order_id, strategy_run_id, trade_id) "
                    "VALUES ('kite:A', :order_id, :run_id, NULL)"
                ),
                {"order_id": order_id, "run_id": run_id},
            )
            session.commit()

    def _fill(self, *, trade_id, order_id, transaction_type, quantity, price, at):
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.order_trade_fills "
                    "(account_id, trade_id, order_id, instrument_token, product, "
                    " transaction_type, quantity, price, fill_timestamp) "
                    "VALUES ('kite:A', :trade_id, :order_id, 100, 'CNC', "
                    " :transaction_type, :quantity, :price, :at)"
                ),
                {
                    "trade_id": trade_id,
                    "order_id": order_id,
                    "transaction_type": transaction_type,
                    "quantity": quantity,
                    "price": price,
                    "at": at,
                },
            )
            session.commit()

    def test_a_round_trip_reads_back_as_a_loss_net_of_recorded_charges(self):
        from backend.strategies import daily_loss

        self._link("o1")
        self._link("o2")
        self._fill(
            trade_id="t1", order_id="o1", transaction_type="BUY",
            quantity=10, price=100.0, at="2026-09-17T04:00:00+00:00",
        )
        self._fill(
            trade_id="t2", order_id="o2", transaction_type="SELL",
            quantity=10, price=90.0, at="2026-09-17T06:00:00+00:00",
        )
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.live_order_intents "
                    "(account_id, broker_order_id, strategy_run_id, cost_contract_json) "
                    "VALUES ('kite:A', 'o2', 'run-1', :payload)"
                ),
                {"payload": json.dumps({"total_charges": 12.5})},
            )
            session.commit()

        loss = daily_loss.strategy_daily_realized_loss_inr(
            account_id="kite:A",
            strategy_id="stg-A",
            execution_environment="live",
            session_factory=self.factory,
            now=self.NOW,
        )

        self.assertAlmostEqual(loss, 112.5)

    def test_another_strategys_fills_are_not_this_strategys_loss(self):
        from backend.strategies import daily_loss

        self._link("o1", run_id="run-other")
        self._fill(
            trade_id="t1", order_id="o1", transaction_type="BUY",
            quantity=10, price=100.0, at="2026-09-17T04:00:00+00:00",
        )

        loss = daily_loss.strategy_daily_realized_loss_inr(
            account_id="kite:A",
            strategy_id="stg-A",
            execution_environment="live",
            session_factory=self.factory,
            now=self.NOW,
        )

        self.assertEqual(loss, 0.0)

    def test_an_unreadable_source_is_none_never_a_zero(self):
        from backend.strategies import daily_loss

        bare = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        try:
            bare_factory = sessionmaker(bind=bare)
            loss = daily_loss.strategy_daily_realized_loss_inr(
                account_id="kite:A",
                strategy_id="stg-A",
                execution_environment="live",
                session_factory=bare_factory,
                now=self.NOW,
            )
            self.assertIsNone(loss)
        finally:
            bare.dispose()


if __name__ == "__main__":
    unittest.main()
