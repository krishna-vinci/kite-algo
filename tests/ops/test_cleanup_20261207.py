"""Release 0 cleanup against disposable PostgreSQL, with read-only fake Kite."""

import json
import sys
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import psycopg2
from psycopg2 import sql
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.api.services.owner_actions import _broker_projection
from backend.ops import cleanup_20261207 as cleanup
from backend.options.protection.staged_exit import StagedStructureExit
from backend.strategies.attribution import publish_book_now
from backend.strategies.live_repair import LiveRepairRefusal, LiveRepairService

ADMIN = "postgresql://postgres:testonly@127.0.0.1:15433/postgres"
ACCOUNT = "kite:cleanup-test"
ACTOR = "app:owner"
G1 = "20261207-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 7, 19, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=69)
ORDER_HISTORY = "test-buy-history"
ORDER_FILLS = "test-buy-fills"
ORDER_EXPIRED = "test-no-fills"
ORDER_TODAY = "test-today"
kite_factory = None


class FakeKite:
    def __init__(self):
        self.quantity = 0
        self.histories = []
        self.position_reads = 0

    def positions(self):
        self.position_reads += 1
        return {"net": [{**cleanup.ITC, "quantity": self.quantity}]}

    def order_history(self, order_id):
        self.histories.append(order_id)
        if order_id == ORDER_HISTORY:
            return [{"order_id": order_id, "status": "COMPLETE", "filled_quantity": 1}]
        if order_id == ORDER_FILLS:
            raise LookupError("aged out of Kite order history")
        assert order_id == ORDER_EXPIRED
        return []


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    name = f"kite_cleanup_{uuid.uuid4().hex[:12]}"
    with closing(psycopg2.connect(ADMIN)) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = ADMIN.rsplit("/", 1)[0] + "/" + name
    engine = create_engine(dsn, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        # schema.sql supplements a migrated database and references signal_events
        # before creating it. Use the same schema initialization as production.
        monkeypatch.setenv("DATABASE_URL", dsn)
        config = Config("backend/alembic.ini")
        config.set_main_option("script_location", "backend/alembic")
        command.upgrade(config, "head")
        _seed(factory)
        kite = FakeKite()
        monkeypatch.setattr(cleanup, "_now", lambda: NOW)

        def fake_factory(session_factory, account_id):
            assert session_factory is factory and account_id == ACCOUNT
            return kite

        monkeypatch.setattr(cleanup, "_system_kite", lambda *_: pytest.fail("default Kite used"))
        monkeypatch.setattr(sys.modules[__name__], "kite_factory", fake_factory)
        evidence = tmp_path / "tradebook.png"
        evidence.write_bytes(b"owner supplied tradebook fixture")
        yield factory, kite, evidence
    finally:
        engine.dispose()
        with closing(psycopg2.connect(ADMIN)) as admin:
            admin.autocommit = True
            with admin.cursor() as cursor:
                cursor.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _seed(factory):
    with factory.begin() as db:
        db.execute(text(
            "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
            "VALUES (:id, 'published', :date)"
        ), {"id": G1, "date": OLD - timedelta(days=1)})
        for index, (strategy, plan, submission, operation, order) in enumerate(zip(
            cleanup.BOOK_IDS, (cleanup.RELEASING_PLAN, cleanup.UNCERTAIN_PLAN),
            (cleanup.RELEASING_STEP, cleanup.UNCERTAIN_STEP), cleanup.FLATTEN_IDS,
            (ORDER_HISTORY, ORDER_FILLS),
        )):
            run_id = f"run-{index}"
            params = {
                "strategy": strategy, "account": ACCOUNT, "owner": ACTOR, "plan": plan,
                "run": run_id, "proposal": str(uuid.uuid4()), "generation": G1,
                "submission": submission, "step_ref": f"step-{index}", "operation": operation,
                "state": ("releasing", "uncertain")[index], "step_no": index + 1,
                "order": order, "trade": f"trade-{index}", "old": OLD,
            }
            for statement in (
                "INSERT INTO public.strategies (id, owner_id, name, account_scope) "
                "VALUES (:strategy, :owner, :strategy, :account)",
                "INSERT INTO public.hosted_strategies (id, owner_id, name, template_id, default_account_scope, "
                "max_duration_s, progress_deadline_s, stale_exit_policy) "
                "VALUES (:strategy, :owner, :strategy, 'hosted:' || :strategy, :account, 120, 60, 'none')",
                "INSERT INTO public.algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, "
                "execution_mode, status) VALUES (:run, 'closed-token', 'test', :account, 'live', 'closed')",
                "INSERT INTO public.strategy_run_bindings "
                "(strategy_run_id, strategy_id, owner_id, account_id, execution_environment, bound_by, binding_source) "
                "VALUES (:run, :strategy, :owner, :account, 'live', :owner, 'hosted_job')",
                "INSERT INTO public.strategy_proposals "
                "(proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, strategy_run_id, "
                "target_kind, payload, payload_sha256, status) VALUES "
                "(:proposal, :strategy, :account, :run, 'run_now', :run, 'single_instrument', '{}', 'hash', 'validated')",
                "INSERT INTO public.strategy_plans (plan_id, proposal_id, strategy_id, account_id, plan_kind, "
                "plan_hash, logical_plan, resolved_plan, pinned_catalog_generation) "
                "VALUES (:plan, :proposal, :strategy, :account, 'single_instrument', 'hash', '{}', '{}', :generation)",
                "INSERT INTO public.live_plan_submissions (submission_id, plan_id, step_no, step_ref, "
                "strategy_id, account_id, execution_environment, state, delta_snapshot, updated_at) "
                """VALUES (:submission, :plan, :step_no, :step_ref, :strategy, :account, 'live',
                           :state, '{"quantity": 1}', :old)""",
                "INSERT INTO public.strategy_flatten_operations "
                "(operation_id, strategy_id, account_id, execution_environment, status, updated_at) "
                "VALUES (:operation, :strategy, :account, 'live', 'blocked', :old)",
                "INSERT INTO public.worker_live_execution_links (strategy_run_id, account_id, broker_order_id) "
                "VALUES (:run, :account, :order)",
                "INSERT INTO public.order_trade_fills "
                "(account_id, trade_id, order_id, instrument_token, exchange, tradingsymbol, product, "
                "transaction_type, quantity, price, fill_timestamp, applied_to_position) "
                "VALUES (:account, :trade, :order, 424961, 'NSE', 'ITC', 'MIS', 'BUY', 1, 100, :old, true)",
            ):
                db.execute(text(statement), params)

        params.update(
            request=cleanup.REQUEST_ID, reservation=cleanup.RESERVATION_ID, intent=cleanup.FAILED_INTENT,
        )
        db.execute(text(
            "INSERT INTO public.live_order_intents "
            "(intent_id, client_order_ref, account_id, strategy_run_id, strategy_family, strategy_name, "
            "entry_surface, idempotency_key, status) "
            "VALUES (:intent, 'TESTTAG', :account, :run, 'hosted', 'test', 'hosted_plan', :step_ref, 'failed')"
        ), params)
        db.execute(text(
            "INSERT INTO public.strategy_reservations "
            "(reservation_id, plan_id, strategy_id, account_id, evaluation_id, execution_environment, "
            "reserved_notional_inr, valid_until, created_at) "
            "VALUES (:reservation, :plan, :strategy, :account, :run, 'live', 100, :old, :old)"
        ), params)
        db.execute(text(
            "INSERT INTO public.live_plan_executions "
            "(execution_id, plan_id, strategy_id, account_id, execution_environment, lane, state, step_spec) "
            "VALUES ('uncertain-parent', :plan, :strategy, :account, 'live', 'single_instrument', "
            "'executing', CAST(:steps AS jsonb))"
        ), {**params, "steps": json.dumps([{"step_no": 2, "step_ref": params["step_ref"], "quantity": 1}])})
        db.execute(text(
            "INSERT INTO public.hosted_execution_requests "
            "(request_id, owner_id, strategy_id, canonical_strategy_id, account_id, execution_environment, "
            "strategy_run_id, version_id, source_sha256, policy_hash, plan_id, plan_hash, authorization_mode, "
            "status, idempotency_key, request_hash, reservation_id, updated_at) VALUES "
            "(:request, :owner, :strategy, :strategy, :account, 'live', :run, 'test-version', 'hash', "
            "'policy', :plan, 'hash', 'approval_based', 'dispatch_unresolved', 'cleanup-test', 'hash', "
            ":reservation, :old)"
        ), params)
        for order in (ORDER_HISTORY, ORDER_FILLS, ORDER_EXPIRED, ORDER_TODAY):
            db.execute(text(
                "INSERT INTO public.order_state_projection "
                "(account_id, order_id, latest_status, latest_event_timestamp, updated_at) "
                "VALUES (:account, :order, 'PLACED', :at, :at)"
            ), {
                "account": ACCOUNT, "order": order,
                # 18:30 UTC is midnight in IST, even though UTC is still Dec 7.
                "at": NOW if order == ORDER_TODAY else OLD,
            })
    for strategy in cleanup.BOOK_IDS:
        publish_book_now(factory, account_id=ACCOUNT, strategy_id=strategy, execution_environment="live")


def _cli(factory, evidence, capsys, *args):
    if "--apply" in args:
        args += (
            "--actor", ACTOR, "--evidence", str(evidence),
            "--kite-factory", f"{__name__}:kite_factory",
        )
    exit_code = cleanup.main(args, session_factory=factory)
    return exit_code, json.loads(capsys.readouterr().out)


def _audits(factory):
    with factory() as db:
        return db.execute(text(
            "SELECT strategy_id, detail FROM public.strategy_proposal_journal "
            "WHERE event = 'owner_action' AND reason_code = :reason"
        ), {"reason": cleanup.REASON}).mappings().all()


def test_preview_apply_and_reapply(scenario, capsys):
    factory, kite, evidence = scenario
    code, plan = _cli(factory, evidence, capsys, "--dry-run")
    assert code == 0
    items = {item["id"]: item for item in plan["items"]}
    assert len(items) == 11
    assert len(plan["hash"]) == 64
    assert items[cleanup.RESERVATION_ID]["xmin"].isdigit()
    assert [items[sid]["state"] for sid in cleanup.BOOK_IDS] == [1, 1]
    assert f"{ACCOUNT}/{ORDER_TODAY}" not in items
    assert kite.histories == [] and kite.position_reads == 0

    code, _ = _cli(factory, evidence, capsys, "--apply", "--hash", "0" * 64)
    assert code == 2
    assert not _audits(factory)
    assert cleanup.preview(factory) == plan

    code, applied = _cli(factory, evidence, capsys, "--apply", "--hash", plan["hash"])
    assert code == 0, applied
    by_id = {item["id"]: item for item in applied["items"]}
    assert {item["status"] for item in by_id.values()} == {"applied"}
    assert by_id[cleanup.REQUEST_ID]["state"] == "refused"
    assert by_id[cleanup.RELEASING_STEP]["state"] == "residual_abandoned"
    assert by_id[cleanup.UNCERTAIN_STEP]["state"] == "rejected"
    assert by_id[cleanup.RESERVATION_ID]["state"] == "released"
    assert by_id[f"{ACCOUNT}/{ORDER_HISTORY}"]["state"] == "COMPLETE"
    assert by_id[f"{ACCOUNT}/{ORDER_FILLS}"]["state"] == "COMPLETE_FROM_FILLS"
    assert by_id[f"{ACCOUNT}/{ORDER_EXPIRED}"]["state"] == "EXPIRED_EOD_DERIVED"
    assert sorted(kite.histories) == sorted((ORDER_HISTORY, ORDER_FILLS, ORDER_EXPIRED))
    assert kite.position_reads == 2
    audits = _audits(factory)
    assert len(audits) == len(items)
    digest = sha256(evidence.read_bytes()).hexdigest()
    for row in audits:
        assert row["detail"]["actor_id"] == ACTOR
        assert row["detail"]["evidence"]["evidence_sha256"] == digest
        assert row["detail"]["evidence"]["evidence_path"] == str(evidence)
    assert {row["detail"]["evidence"]["item_id"] for row in audits} == set(items)

    with factory.begin() as db:
        assert db.execute(text("SELECT COUNT(*) FROM public.strategy_attribution_adjustment_lines")).scalar_one() == 2
        assert db.execute(text("SELECT status FROM public.strategy_flatten_operations")).scalars().all() == [
            "cancelled", "cancelled",
        ]
        assert db.execute(text(
            "SELECT status, release_reason FROM public.strategy_reservations"
        )).one() == ("released", cleanup.REASON)
        assert db.execute(text("SELECT state FROM public.live_plan_executions")).scalar_one() == "settled"
        assert db.execute(text("SELECT event FROM public.strategy_plan_execution_events ORDER BY event")).scalars().all() == [
            "rejected", "residual_abandoned",
        ]
        assert db.execute(text(
            "SELECT last_seen_filled_quantity, terminal, needs_reconcile FROM public.order_state_projection "
            "WHERE order_id = :id"
        ), {"id": ORDER_FILLS}).one() == (1, True, False)
        assert _broker_projection(db, ACCOUNT, [ORDER_HISTORY])["terminal"] is True
        assert _broker_projection(db, ACCOUNT, [ORDER_FILLS])["terminal"] is False
        assert _broker_projection(db, ACCOUNT, [ORDER_EXPIRED])["terminal"] is False
        db.execute(text(
            "INSERT INTO public.strategy_flatten_operations "
            "(operation_id, strategy_id, account_id, execution_environment, status) "
            "VALUES ('new-open-op', :strategy, :account, 'live', 'in_progress')"
        ), {"strategy": cleanup.BOOK_IDS[0], "account": ACCOUNT})
    stages = StagedStructureExit(session_factory=factory)
    assert stages.order_terminal_status([
        ORDER_HISTORY, ORDER_FILLS, ORDER_EXPIRED,
    ], account_id=ACCOUNT) == {
        ORDER_HISTORY: "COMPLETE|TERMINAL", ORDER_FILLS: "COMPLETE_FROM_FILLS",
        ORDER_EXPIRED: "EXPIRED_EOD_DERIVED",
    }

    code, refreshed = _cli(factory, evidence, capsys, "--dry-run")
    assert code == 0
    assert all(item["state"] == 0 for item in refreshed["items"] if item["action"] == "correct_book")
    code, repeated = _cli(factory, evidence, capsys, "--apply", "--hash", refreshed["hash"])
    assert code == 0, repeated
    assert {item["status"] for item in repeated["items"]} == {"skipped"}
    assert len(_audits(factory)) == len(items)
    assert kite.position_reads == 2


def test_row_changed_after_hash_verification_and_nonflat_book(scenario, capsys, monkeypatch):
    factory, kite, evidence = scenario
    _, plan = _cli(factory, evidence, capsys, "--dry-run")
    real_apply = cleanup.apply

    def apply_with_concurrent_updates(*args):
        with factory.begin() as db:
            db.execute(text(
                "UPDATE public.strategy_flatten_operations SET updated_at = clock_timestamp() "
                "WHERE operation_id = :id"
            ), {"id": cleanup.FLATTEN_IDS[0]})
            db.execute(text(
                "UPDATE public.strategy_reservations SET valid_until = valid_until - interval '1 second'"
            ))
        return real_apply(*args)

    monkeypatch.setattr(cleanup, "apply", apply_with_concurrent_updates)
    kite.quantity = 1
    code, report = _cli(factory, evidence, capsys, "--apply", "--hash", plan["hash"])
    assert code == 1
    by_id = {item["id"]: item for item in report["items"]}
    assert by_id[cleanup.FLATTEN_IDS[0]]["error"] == "row changed after the verified preview"
    assert by_id[cleanup.FLATTEN_IDS[1]]["status"] == "applied"
    assert by_id[cleanup.RESERVATION_ID]["error"] == "row changed after the verified preview"
    assert all(by_id[sid]["error"] == "Kite reports a nonzero ITC MIS net position" for sid in cleanup.BOOK_IDS)
    assert by_id[cleanup.REQUEST_ID]["status"] == "applied"
    assert by_id[f"{ACCOUNT}/{ORDER_FILLS}"]["status"] == "applied"


def test_uncertain_resolution_refuses_a_broker_order(scenario):
    factory, _, evidence = scenario
    with factory.begin() as db:
        db.execute(text(
            "UPDATE public.live_order_intents SET broker_order_id = 'actual-order' WHERE intent_id = :id"
        ), {"id": cleanup.FAILED_INTENT})
    repair = LiveRepairService(factory)
    with pytest.raises(LiveRepairRefusal, match="LIVE_REPAIR_BROKER_ORDER_RECORDED"):
        repair.resolve_uncertain_with_broker_evidence(
            plan_id=cleanup.UNCERTAIN_PLAN, step_no=2, actor=ACTOR, evidence=evidence,
        )
    with factory() as db:
        assert db.execute(text(
            "SELECT state FROM public.live_plan_submissions WHERE submission_id = :id"
        ), {"id": cleanup.UNCERTAIN_STEP}).scalar_one() == "uncertain"
        assert db.execute(text("SELECT COUNT(*) FROM public.strategy_plan_execution_events")).scalar_one() == 0


def test_uncertain_resolution_settles_parent_capacity_by_default(scenario):
    factory, _, evidence = scenario
    result = LiveRepairService(factory).resolve_uncertain_with_broker_evidence(
        plan_id=cleanup.UNCERTAIN_PLAN, step_no=2, actor=ACTOR, evidence=evidence,
    )
    assert result["state"] == "rejected"
    assert result["capacity"]["capacity_released"] is True
    with factory() as db:
        assert db.execute(text(
            "SELECT status, release_reason FROM public.strategy_reservations"
        )).one() == ("released", "owner_broker_evidence")


def test_owner_audit_failure_rolls_back_service_writes(scenario, capsys, monkeypatch):
    factory, _, evidence = scenario
    _, plan = _cli(factory, evidence, capsys, "--dry-run")
    real_audit = cleanup._audit

    def fail_uncertain_audit(db, item, *args, **kwargs):
        if item["id"] == cleanup.UNCERTAIN_STEP:
            raise cleanup.CleanupRefusal("audit unavailable")
        return real_audit(db, item, *args, **kwargs)

    monkeypatch.setattr(cleanup, "_audit", fail_uncertain_audit)
    code, report = _cli(factory, evidence, capsys, "--apply", "--hash", plan["hash"])
    assert code == 1
    by_id = {item["id"]: item for item in report["items"]}
    assert by_id[cleanup.UNCERTAIN_STEP]["error"] == "audit unavailable"
    assert by_id[cleanup.REQUEST_ID]["status"] == "failed"
    assert by_id[cleanup.RESERVATION_ID]["status"] == "failed"
    assert by_id[cleanup.FLATTEN_IDS[0]]["status"] == "applied"
    with factory() as db:
        assert db.execute(text(
            "SELECT state FROM public.live_plan_submissions WHERE submission_id = :id"
        ), {"id": cleanup.UNCERTAIN_STEP}).scalar_one() == "uncertain"
        assert db.execute(text(
            "SELECT COUNT(*) FROM public.strategy_plan_execution_events WHERE event = 'rejected'"
        )).scalar_one() == 0


def test_consumer_poll_keeps_the_hash_but_new_step_evidence_changes_it(scenario, capsys):
    factory, _, evidence = scenario
    _, plan = _cli(factory, evidence, capsys, "--dry-run")

    def touch(assignment):
        with factory.begin() as db:
            db.execute(text(
                f"UPDATE public.live_plan_submissions SET {assignment} WHERE submission_id = :id"
            ), {"id": cleanup.UNCERTAIN_STEP})

    touch("""broker_order_ids = '["found-order"]'::jsonb, updated_at = clock_timestamp()""")
    assert cleanup.preview(factory)["hash"] != plan["hash"]
    touch("broker_order_ids = '[]'::jsonb, updated_at = clock_timestamp()")
    code, report = _cli(factory, evidence, capsys, "--apply", "--hash", plan["hash"])
    assert code == 0, report
    assert {item["status"] for item in report["items"]} == {"applied"}
