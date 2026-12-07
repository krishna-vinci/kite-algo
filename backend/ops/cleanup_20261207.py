"""Preview or apply the audited 2026-12-07 live cleanup."""

from __future__ import annotations

import argparse
import json
import uuid
from datetime import datetime
from hashlib import sha256
from importlib import import_module

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.api.services.owner_actions import STATUS_BLOCKED, STATUS_CANCELLED
from backend.broker_api.orders.order_runtime import TERMINAL_ORDER_STATUSES
from backend.broker_api.orders.projection_status import COMPLETE_FROM_FILLS, EXPIRED_EOD_DERIVED
from backend.strategies.attribution import SqlAttributionStore, publish_book_now
from backend.strategies.attribution_models import StrategyProposalJournal
from backend.strategies.execution_requests import ExecutionRequestService
from backend.strategies.live_repair import LiveRepairService, broker_evidence_file
from backend.strategies.market_session import IST
from backend.strategies.reservations import ReservationLedger

REASON = "cleanup-20261207"
RELEASING_PLAN = "864a614d-0703-4c60-b71d-7435293af150"
RELEASING_STEP = "live_sub_629a97be847449f58fb0d1a5c730b578"
UNCERTAIN_PLAN = "8ccd5ab5-2d96-4772-9e05-936d3f34abe7"
UNCERTAIN_STEP = "live_sub_68d43d35cb0644c0b935e550d184658f"
FAILED_INTENT = "lint_ae3610ec022a4b2faa255e606b048fe2"
REQUEST_ID = "f2449eb0-3ef0-4be9-979d-222a983d80f1"
RESERVATION_ID = "f5d9323f-1a11-4a8b-b9b9-bec56f998185"
FLATTEN_IDS = ("877e9bdb-37c8-46f7-be32-03b06ee3e1e7", "b679e9f4-1c32-4a20-a3aa-d4fb7a1e05d1")
BOOK_IDS = ("hs_0f0406063dad4619b94438917ff516b7", "hs_ce31971068164b9d8723193adf7765f7")
ITC = {"exchange": "NSE", "tradingsymbol": "ITC", "product": "MIS"}
REFUSAL_CODE = "RESOLVED_NO_FILL_OWNER_EVIDENCE"

STEP = """
    SELECT state, updated_at, strategy_id, account_id, step_no, step_ref, detail,
           md5(jsonb_build_array(broker_order_ids, delta_snapshot, detail)::text) AS content
    FROM public.live_plan_submissions
    WHERE submission_id = :id AND plan_id = :plan_id
"""
REQUEST = """
    SELECT status AS state, updated_at, canonical_strategy_id AS strategy_id, account_id, refusal_code
    FROM public.hosted_execution_requests WHERE request_id = :id AND plan_id = :plan_id
"""
RESERVATION = """
    SELECT status AS state, COALESCE(released_at, renewed_at, created_at) AS updated_at,
           xmin::text AS xmin, valid_until, strategy_id, account_id
    FROM public.strategy_reservations WHERE reservation_id = :id AND plan_id = :plan_id
"""
FLATTEN = """
    SELECT status AS state, updated_at, strategy_id, account_id
    FROM public.strategy_flatten_operations WHERE operation_id = :id
"""
BOOK = """
    SELECT s.id AS strategy_id, s.account_scope AS account_id, s.owner_id,
           COALESCE(SUM(p.net_quantity), 0) AS state,
           COUNT(*) FILTER (WHERE p.net_quantity <> 0) AS nonzero_lines,
           GREATEST(ps.updated_at, MAX(p.updated_at)) AS updated_at
    FROM public.strategies s
    LEFT JOIN public.strategy_projection_state ps ON ps.account_id = s.account_scope
        AND ps.strategy_id = s.id AND ps.execution_environment = 'live'
    LEFT JOIN public.strategy_position_projection p ON p.account_id = s.account_scope
        AND p.strategy_id = s.id AND p.execution_environment = 'live'
        AND p.exchange = 'NSE' AND p.tradingsymbol = 'ITC' AND p.product = 'MIS'
    WHERE s.id = :id
    GROUP BY s.id, ps.updated_at
"""
ORDER = """
    SELECT latest_status AS state, updated_at, terminal, last_seen_filled_quantity, dirty_for_trade_sync
    FROM public.order_state_projection WHERE account_id = :account_id AND order_id = :order_id
"""
STALE_ORDERS = """
    SELECT p.account_id, p.order_id, p.latest_status AS state, p.updated_at, p.terminal
    FROM public.order_state_projection p
    WHERE (NOT p.terminal AND (p.updated_at AT TIME ZONE 'Asia/Kolkata')::date < :today)
       OR EXISTS (
           SELECT 1 FROM public.strategy_proposal_journal j
           WHERE j.event = 'owner_action' AND j.reason_code = :reason
             AND j.detail->'evidence'->>'item_id' = p.account_id || '/' || p.order_id
       )
    ORDER BY p.account_id, p.order_id
"""
FIXED_ITEMS = (
    ("abandon_residual", RELEASING_STEP, STEP, RELEASING_PLAN),
    ("resolve_uncertain", UNCERTAIN_STEP, STEP, UNCERTAIN_PLAN),
    ("refuse_request", REQUEST_ID, REQUEST, UNCERTAIN_PLAN),
    ("release_reservation", RESERVATION_ID, RESERVATION, UNCERTAIN_PLAN),
    *(("cancel_flatten", oid, FLATTEN, None) for oid in FLATTEN_IDS),
    *(("correct_book", sid, BOOK, None) for sid in BOOK_IDS),
)
TARGET_STATES = {
    "abandon_residual": ("releasing", "residual_abandoned"),
    "resolve_uncertain": ("uncertain", "rejected"),
    "refuse_request": ("dispatch_unresolved", "refused"),
    "release_reservation": ("active", "released"),
    "cancel_flatten": (STATUS_BLOCKED, STATUS_CANCELLED),
    "correct_book": (1, 0),
}


class CleanupRefusal(RuntimeError):
    pass


def _now():
    return datetime.now(IST)


def _row(db, query, **params):
    return db.execute(text(query), params).mappings().one_or_none()


def _updated_at(row):
    return row["updated_at"].isoformat() if row and row["updated_at"] else None


def preview(session_factory):
    """Return the same ordered, read-only snapshot that apply verifies."""
    items = []
    with session_factory() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        for action, item_id, query, plan_id in FIXED_ITEMS:
            row = _row(db, query, id=item_id, plan_id=plan_id)
            item = {
                "id": item_id, "action": action, "state": row["state"] if row else None,
                "updated_at": _updated_at(row),
            }
            if row and action == "release_reservation":
                item["xmin"] = row["xmin"]
            if row and action == "resolve_uncertain":
                # The outcome consumer bumps updated_at on every poll of this step.
                item["content"] = row["content"]
            if row and action == "correct_book" and row["nonzero_lines"] and not item["state"]:
                item["state"] = "offsetting_lines"
            items.append(item)
        for row in db.execute(text(STALE_ORDERS), {"today": _now().date(), "reason": REASON}).mappings():
            items.append({
                "id": f"{row['account_id']}/{row['order_id']}", "action": "repair_projection",
                "state": row["state"], "updated_at": _updated_at(row), "terminal": row["terminal"],
                "account_id": row["account_id"], "order_id": row["order_id"],
            })
    versions = [
        {
            key: item[key] for key in ("id", "state", "updated_at", "xmin", "terminal", "content")
            if key in item and not (key == "updated_at" and "content" in item)
        }
        for item in items
    ]
    digest = sha256(json.dumps(versions, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"items": items, "hash": digest}


def _check_version(row, item):
    if (
        row is None or row["state"] != item["state"]
        or ("content" not in item and _updated_at(row) != item["updated_at"])
        or ("content" in item and row["content"] != item["content"])
        or ("xmin" in item and row["xmin"] != item["xmin"])
        or ("terminal" in item and row["terminal"] != item["terminal"])
    ):
        raise CleanupRefusal("row changed after the verified preview")


def _locked_row(db, query, item, **params):
    if "content" in item:
        row = _row(db, f"{query} FOR UPDATE", **params)
    else:
        row = _row(
            db, f"{query} AND updated_at = :seen FOR UPDATE",
            seen=item["updated_at"], **params,
        )
    _check_version(row, item)
    return row


def _resolution_proof(db):
    step = _row(db, STEP + " FOR SHARE", id=UNCERTAIN_STEP, plan_id=UNCERTAIN_PLAN)
    if step is None or step["state"] != "rejected":
        raise CleanupRefusal("the uncertain step still needs owner broker evidence")
    detail = step["detail"] or {}
    if detail.get("resolution") != "owner_broker_evidence" or not detail.get("evidence_sha256"):
        raise CleanupRefusal("the uncertain step has no durable owner broker evidence")
    return {key: detail[key] for key in ("resolution", "evidence_path", "evidence_sha256")}


def _audit(db, item, row, actor, evidence, outcome, *, plan_id=None):
    # An account order may have no strategy or ambiguous ownership. Its audit
    # names the account and order without assigning it to a strategy.
    db.add(StrategyProposalJournal(
        id=str(uuid.uuid4()), strategy_id=str(row.get("strategy_id") or ""),
        event="owner_action", reason_code=REASON,
        detail={
            "action": item["action"], "actor_id": actor, "plan_id": plan_id or "",
            "step_no": row.get("step_no"), "run_id": None, "option_run_id": None,
            "evidence": {
                **evidence, **outcome, "reason": REASON, "item_id": item["id"],
                "account_id": row["account_id"], "prior_state": item["state"],
                "prior_updated_at": item["updated_at"],
            },
        },
    ))


def _repair_step(db, item, services, actor, evidence):
    plan_id = RELEASING_PLAN if item["id"] == RELEASING_STEP else UNCERTAIN_PLAN
    params = {"id": item["id"], "plan_id": plan_id}
    plan = _row(db, STEP, **params)
    _check_version(plan, item)
    repair = LiveRepairService(services)
    repair.barrier.lock_book(
        db, account_id=plan["account_id"], strategy_id=plan["strategy_id"], execution_environment="live",
    )
    row = _locked_row(db, STEP, item, **params)
    if plan_id == RELEASING_PLAN:
        if row["step_no"] != 1:
            raise CleanupRefusal("unexpected releasing step number")
        result = repair.abandon_residual(plan_id=plan_id, step_no=1, actor=actor, reason=REASON)
        if result["state"] != "residual_abandoned":
            raise CleanupRefusal("the step requires ordinary order ingestion")
    else:
        intent = _row(
            db, "SELECT status, broker_order_id FROM public.live_order_intents "
                "WHERE intent_id = :id AND account_id = :account_id AND idempotency_key = :step_ref FOR UPDATE",
            id=FAILED_INTENT, account_id=row["account_id"], step_ref=row["step_ref"],
        )
        if intent is None or intent["status"] != "failed" or intent["broker_order_id"] is not None:
            raise CleanupRefusal("the expected failed intent with no broker order is missing")
        # The listed reservation has its own guarded settlement and audit item.
        result = repair.resolve_uncertain_with_broker_evidence(
            plan_id=plan_id, step_no=row["step_no"], actor=actor,
            evidence=evidence["evidence_path"], settle_capacity=False,
        )
        if result["disposition"]["evidence_sha256"] != evidence["evidence_sha256"]:
            raise CleanupRefusal("the evidence file changed during apply")
    return row, {"state": result["state"]}, plan_id


def _release_reservation(db, item, services, actor):
    params = {"id": RESERVATION_ID, "plan_id": UNCERTAIN_PLAN}
    row = _row(db, RESERVATION, **params)
    _check_version(row, item)
    ReservationLedger._lock_account(db, row["account_id"])
    # Reservations have no updated_at. Hold the account and row locks across
    # the xmin check and the ledger's release, including its append-only event.
    row = _row(
        db, RESERVATION + " AND status = :state AND xmin::text = :xmin FOR UPDATE",
        **params, state=item["state"], xmin=item["xmin"],
    )
    _check_version(row, item)
    if row["valid_until"] > _now():
        raise CleanupRefusal("the reservation has not expired")
    proof = _resolution_proof(db)
    step = _row(db, STEP, id=UNCERTAIN_STEP, plan_id=UNCERTAIN_PLAN)
    repair = LiveRepairService(services)
    capacity = repair._settle_capacity(
        plan_id=UNCERTAIN_PLAN, filled=0, actor=actor, release_reason=REASON,
    )
    if not capacity.get("capacity_released"):
        raise CleanupRefusal("the plan has outstanding work or capacity backing exposure")
    repair._record_capacity(plan_id=UNCERTAIN_PLAN, step_no=step["step_no"], capacity=capacity)
    return row, {**proof, "state": "released"}, UNCERTAIN_PLAN


def _correct_book(db, item, services, actor, evidence, client):
    row = _row(db, BOOK, id=item["id"])
    _check_version(row, item)
    net = client(row["account_id"]).positions()["net"]
    if not isinstance(net, list) or any(
        not isinstance(position, dict) or not ITC.keys() <= position.keys() for position in net
    ):
        raise CleanupRefusal("Kite did not return a valid net positions list")
    quantities = [
        position["quantity"] for position in net
        if all(position.get(key) == value for key, value in ITC.items())
    ]
    if any(type(quantity) is not int for quantity in quantities):
        raise CleanupRefusal("Kite returned an invalid ITC MIS quantity")
    if sum(quantities) != 0:
        raise CleanupRefusal("Kite reports a nonzero ITC MIS net position")
    account_id, strategy_id = row["account_id"], row["strategy_id"]
    SqlAttributionStore._lock_projection(db, account_id, strategy_id, "live")
    _check_version(_row(db, BOOK, id=item["id"]), item)
    adjustment = SqlAttributionStore(session_factory=services).create_reclassification(
        account_id=account_id, strategy_id=strategy_id, owner_id=row["owner_id"],
        reason_code=REASON, created_by=actor,
        lines=[{**ITC, "instrument_token": 424961, "quantity_delta": -1}],
        evidence={**evidence, "kite_net_quantity": 0},
    )
    publication = publish_book_now(
        services, account_id=account_id, strategy_id=strategy_id, execution_environment="live",
    )
    if _row(db, BOOK, id=item["id"])["nonzero_lines"]:
        raise CleanupRefusal("the corrected live publication did not reach zero")
    return row, {
        "state": 0, "kite_net_quantity": 0, "adjustment_id": adjustment["adjustment_id"],
        "projection_version": publication["projection_version"],
    }, None


def _history(kite, order_id):
    try:
        history = kite.order_history(order_id)
    except Exception as exc:
        return None, {"history_error": type(exc).__name__}
    for event in reversed(history or []):
        status = str(event.get("status") or "").upper()
        if str(event.get("order_id")) == order_id and status in TERMINAL_ORDER_STATUSES:
            timestamp = event.get("exchange_update_timestamp") or event.get("order_timestamp")
            return event, {"broker_status": status, "broker_event_timestamp": str(timestamp) if timestamp else None}
    return None, {"broker_status": None}


def _repair_projection(db, item, client):
    params = {"account_id": item["account_id"], "order_id": item["order_id"]}
    history, evidence = _history(client(params["account_id"]), params["order_id"])
    row = _locked_row(db, ORDER, item, **params)
    fill_count, fills = db.execute(
        text("SELECT COUNT(*), COALESCE(SUM(quantity), 0) FROM public.order_trade_fills "
             "WHERE account_id = :account_id AND order_id = :order_id"), params,
    ).one()
    if fill_count and fills <= 0:
        raise CleanupRefusal("durable trade fills have a nonpositive total quantity")
    if history:
        rule = "broker_order_history"
        status = evidence["broker_status"]
        broker_filled = int(history.get("filled_quantity") or 0)
        filled = max(broker_filled, fills, row["last_seen_filled_quantity"])
        dirty = filled > fills
        needs_reconcile = broker_filled != filled
        evidence["broker_filled_quantity"] = broker_filled
    elif fill_count:
        rule = "durable_trade_fills"
        status, filled = COMPLETE_FROM_FILLS, fills
        needs_reconcile = False
        dirty = row["last_seen_filled_quantity"] > fills
    else:
        rule = "prior_ist_trading_day"
        status, filled = EXPIRED_EOD_DERIVED, row["last_seen_filled_quantity"]
        needs_reconcile = False
        dirty = row["dirty_for_trade_sync"] or filled > 0
    result = db.execute(
        text(
            "UPDATE public.order_state_projection SET latest_status = :status, terminal = true, "
            "last_seen_filled_quantity = :filled, dirty_for_trade_sync = :dirty, "
            "needs_reconcile = :reconcile, latest_canonical_event_id = NULL, updated_at = NOW() "
            "WHERE account_id = :account_id AND order_id = :order_id AND NOT terminal "
            "AND updated_at = :seen"
        ),
        {**params, "status": status, "filled": filled, "dirty": dirty,
         "reconcile": needs_reconcile, "seen": item["updated_at"]},
    )
    if result.rowcount != 1:
        raise CleanupRefusal("order projection changed during apply")
    strategy_id = db.execute(text(
        "SELECT CASE WHEN COUNT(DISTINCT b.strategy_id) = 1 THEN MIN(b.strategy_id) END "
        "FROM public.strategy_run_bindings b JOIN ("
        "SELECT strategy_run_id FROM public.live_order_intents "
        "WHERE account_id = :account_id AND broker_order_id = :order_id "
        "UNION SELECT strategy_run_id FROM public.worker_live_execution_links "
        "WHERE account_id = :account_id AND broker_order_id = :order_id"
        ") o ON o.strategy_run_id = b.strategy_run_id WHERE b.account_id = :account_id"
    ), params).scalar_one()
    return {**params, "strategy_id": strategy_id}, {
        **evidence, "state": status, "rule": rule, "trade_fill_quantity": fills,
        "trade_fill_count": fill_count, "last_seen_filled_quantity": filled, "order_id": params["order_id"],
    }, None


def _apply_item(session_factory, item, actor, evidence, client):
    action = item["action"]
    with session_factory.begin() as db:
        # Existing services commit and close their own sessions. Their commits
        # release savepoints on this connection, leaving the version check,
        # domain writes and owner audit in one outer transaction.
        services = sessionmaker(
            bind=db.connection(), join_transaction_mode="create_savepoint", expire_on_commit=False,
        )
        plan_id = None
        if action in ("abandon_residual", "resolve_uncertain"):
            row, outcome, plan_id = _repair_step(db, item, services, actor, evidence)
        elif action == "refuse_request":
            plan_id = UNCERTAIN_PLAN
            proof = _resolution_proof(db)
            row = _row(db, REQUEST, id=REQUEST_ID, plan_id=plan_id)
            _check_version(row, item)
            request = ExecutionRequestService(services).finish(
                REQUEST_ID, status="refused", expected_status="dispatch_unresolved", refusal_code=REFUSAL_CODE,
                detail={**proof, "cleanup": "20261207"},
            )
            outcome = {**proof, "state": request["status"], "refusal_code": REFUSAL_CODE}
        elif action == "release_reservation":
            row, outcome, plan_id = _release_reservation(db, item, services, actor)
        elif action == "cancel_flatten":
            row = _locked_row(db, FLATTEN, item, id=item["id"])
            updated = db.execute(
                text(
                    "UPDATE public.strategy_flatten_operations SET status = :cancelled, "
                    "updated_at = NOW() WHERE operation_id = :id AND updated_at = :seen AND status = :blocked"
                ),
                {"id": item["id"], "cancelled": STATUS_CANCELLED, "blocked": STATUS_BLOCKED,
                 "seen": item["updated_at"]},
            )
            if updated.rowcount != 1:
                raise CleanupRefusal("flatten operation changed during apply")
            outcome = {"state": STATUS_CANCELLED}
        elif action == "correct_book":
            row, outcome, plan_id = _correct_book(db, item, services, actor, evidence, client)
        elif action == "repair_projection":
            row, outcome, plan_id = _repair_projection(db, item, client)
        else:
            raise ValueError(f"unknown cleanup action: {action}")
        _audit(db, item, row, actor, evidence, outcome, plan_id=plan_id)
    return outcome


def _system_kite(session_factory, account_id):
    from backend.broker_api.session.kite_session import (
        build_kite_client, get_session_account_id, get_system_access_token,
    )

    with session_factory() as db:
        if get_session_account_id(db, "system") != account_id:
            raise CleanupRefusal("the system Kite session belongs to a different account")
        token = get_system_access_token(db)
    if not token:
        raise CleanupRefusal("no system Kite access token")
    return build_kite_client(token, session_id="system")


def apply(session_factory, plan, actor, evidence, kite_factory):
    clients = {}

    def client(account_id):
        if account_id not in clients:
            clients[account_id] = kite_factory(session_factory, account_id)
        return clients[account_id]

    results = []
    for item in plan["items"]:
        action = item["action"]
        if action == "repair_projection":
            ready, done = not item["terminal"], item["terminal"]
        else:
            prior, final = TARGET_STATES[action]
            ready, done = item["state"] == prior, item["state"] == final
        result = {"id": item["id"], "action": action}
        if done:
            result.update(status="skipped", state=item["state"])
        elif not ready:
            result.update(status="failed", error="unexpected or missing row state", state=item["state"])
        else:
            try:
                outcome = _apply_item(session_factory, item, actor, evidence, client)
                result.update(outcome, status="applied")
            except Exception as exc:
                message = str(exc) if isinstance(exc, CleanupRefusal) else type(exc).__name__
                if hasattr(exc, "reason_code"):
                    message = exc.reason_code
                result.update(status="failed", error=message)
        results.append(result)
    return results


def main(argv=None, *, session_factory=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--hash")
    parser.add_argument("--actor")
    parser.add_argument("--evidence")
    parser.add_argument("--kite-factory", help="test factory, module:callable(session_factory, account_id)")
    args = parser.parse_args(argv)
    if args.apply and not (args.hash and args.actor and args.actor.strip() and args.evidence):
        parser.error("--apply requires --hash, --actor and --evidence")
    if session_factory is None:
        from backend.app.database import SessionLocal

        session_factory = SessionLocal

    plan = preview(session_factory)
    if args.dry_run:
        print(json.dumps(plan, indent=2))
        return 0
    if plan["hash"] != args.hash:
        print(json.dumps({"error": "preview hash changed", "current_hash": plan["hash"]}))
        return 2
    try:
        evidence = broker_evidence_file(args.evidence)
    except (OSError, ValueError) as exc:
        parser.error(f"invalid evidence file ({type(exc).__name__})")
    kite_factory = _system_kite
    if args.kite_factory:
        module, separator, name = args.kite_factory.partition(":")
        if not separator or not module or not name:
            parser.error("--kite-factory must be module:callable")
        kite_factory = getattr(import_module(module), name)
    results = apply(session_factory, plan, args.actor, evidence, kite_factory)
    print(json.dumps({"hash": plan["hash"], "items": results}, indent=2))
    return int(any(result["status"] == "failed" for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
