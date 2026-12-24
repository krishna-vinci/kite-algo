"""Audited reassignment of an individual live fill between option runs."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from backend.broker_api.core.timestamps import parse_kite_timestamp
from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService


class ReassignmentConflict(ValueError):
    pass


def _order_members(order):
    yield order
    for leg in order.get("legs") or ():
        yield leg
        yield from leg.get("physical_orders") or ()
        yield from leg.get("children") or ()


def option_order_ids(run: dict) -> set[str]:
    return {
        str(row["order_id"])
        for order in [*(run.get("orders") or ()), *(run.get("trades") or ())]
        for row in _order_members(order)
        if row.get("order_id")
    }


def _signed(row) -> int:
    quantity = abs(int(row.get("quantity") or 0))
    return quantity if str(row.get("transaction_type") or "").upper() == "BUY" else -quantity


def _is_fill(row, fill) -> bool:
    return str(row.get("order_id") or "") == fill["order_id"] and str(row.get("trade_id") or "") == fill["trade_id"]


def _source_step(db, scope, fill, run) -> dict | None:
    rows = db.execute(text("""
        SELECT steps.plan_id, steps.step_no, steps.broker_order_ids, steps.state
        FROM public.order_request_steps steps
        JOIN public.strategy_plan_option_runs b USING (plan_id)
        WHERE b.option_run_id = :run_id AND b.account_id = :account
          AND b.execution_environment = 'live' AND jsonb_exists(steps.broker_order_ids, :order_id)
    """), {
        "run_id": scope["option_run_id"], "account": scope["account_id"], "order_id": fill["order_id"],
    }).mappings().all()
    if not rows:
        return None
    if len(rows) != 1 or rows[0]["state"] not in {"filled", "rejected", "residual_abandoned"}:
        raise ReassignmentConflict("Original plan step has unresolved broker work")
    row = rows[0]
    plan_id = str(row["plan_id"])
    candidates = {
        str(trade["leg_id"]) for trade in run["trades"]
        if str(trade.get("plan_id") or "") == plan_id and trade.get("step_no") == row["step_no"]
        and trade.get("leg_id")
    }
    if len(candidates) != 1:
        raise ReassignmentConflict("Original plan step has ambiguous leg evidence")
    if not db.scalar(text("""
        SELECT bool_and(instrument_token = :token AND product = :product AND transaction_type = :side)
        FROM public.order_trade_fills
        WHERE account_id = :account AND order_id = ANY(:orders)
    """), {
        "account": scope["account_id"], "orders": row["broker_order_ids"], "token": fill["instrument_token"],
        "product": fill["product"], "side": fill["transaction_type"],
    }):
        raise ReassignmentConflict("Broker step fills disagree on contract, product or side")
    return {"plan_id": plan_id, "step_no": row["step_no"], "leg_id": candidates.pop(), "order_ids": row["broker_order_ids"]}


def _target_trade(fill, run, leg_id: str) -> dict:
    leg = next((leg for leg in run["legs"] if str(leg.get("leg_id")) == leg_id), None)
    if leg is None:
        raise LookupError("Target leg not found")
    if (
        leg.get("tradingsymbol") != fill["tradingsymbol"]
        or leg.get("exchange", "NFO") != fill["exchange"]
        or (leg.get("product") or run["product"]) != fill["product"]
        or (leg.get("instrument_token") is not None and int(leg["instrument_token"]) != fill["instrument_token"])
        or str(leg.get("transaction_type") or "").upper() == fill["transaction_type"]
    ):
        raise ReassignmentConflict("Fill is incompatible with the target leg")
    target_trades = [
        trade for trade in run["trades"] if str(trade.get("leg_id") or "") == leg_id and not _is_fill(trade, fill)
    ]
    if any(_is_fill(trade, fill) and str(trade.get("leg_id") or "") != leg_id for trade in run["trades"]):
        raise ReassignmentConflict("Target already records the fill on a different leg")
    fill_at = fill["fill_timestamp"]
    position = current_position = 0
    for trade in target_trades:
        current_position += _signed(trade)
        at = parse_kite_timestamp(trade.get("fill_timestamp") or trade.get("trade_timestamp") or trade.get("recorded_at"))
        if at is None:
            raise ReassignmentConflict("Target leg has undated fill evidence")
        if at <= fill_at:
            position += _signed(trade)
    signed_fill = _signed(fill)
    if (
        position * signed_fill >= 0 or abs(position) < abs(signed_fill)
        or current_position * signed_fill >= 0 or abs(current_position) < abs(signed_fill)
    ):
        raise ReassignmentConflict("Fill does not reduce the target leg's proven position")
    return {
        "leg_id": leg_id, "order_id": fill["order_id"], "trade_id": fill["trade_id"],
        "tradingsymbol": fill["tradingsymbol"], "transaction_type": fill["transaction_type"],
        "quantity": fill["quantity"], "price": float(fill["price"]),
        "fill_timestamp": fill_at.isoformat(), "recorded_at": fill_at.isoformat(),
        "source": "journal_fill_reassignment",
    }


def reassign_live_fill(
    session_factory, *, trade_id: str, order_id: str, from_option_run_id: str,
    to_option_run_id: str, to_leg_id: str, actor: str, reason: str, dry_run: bool = True,
) -> dict[str, Any]:
    """Preview or atomically publish a correction over the same broker fill."""
    actor, reason = actor.strip(), reason.strip()
    if not actor or not reason or from_option_run_id == to_option_run_id:
        raise ValueError("Distinct option runs, actor and reason are required")
    response = dict(
        trade_id=trade_id, order_id=order_id, from_option_run_id=from_option_run_id,
        to_option_run_id=to_option_run_id, to_leg_id=to_leg_id, actor=actor, reason=reason,
        dry_run=dry_run, reassignment_id=None,
    )
    run_ids = sorted([from_option_run_id, to_option_run_id])
    store = SqlAttributionStore(session_factory)
    with session_factory() as db, db.begin():
        scope = {
            row["option_run_id"]: row for row in db.execute(text("""
                SELECT p.option_run_id, p.account_id, p.strategy_id, p.worker_run_id
                FROM public.strategy_plan_option_runs p
                JOIN public.strategy_run_bindings b ON b.strategy_run_id = p.worker_run_id
                    AND b.strategy_id = p.strategy_id AND b.account_id = p.account_id
                    AND b.execution_environment = p.execution_environment
                WHERE p.option_run_id = ANY(:runs) AND p.phase = 'entry'
                  AND p.execution_environment = 'live' AND b.owner_id = :actor
            """), {"runs": run_ids, "actor": actor}).mappings()
        }
        if len(scope) != 2:
            raise LookupError("Option run not found")
        source, target = scope[from_option_run_id], scope[to_option_run_id]
        account = source["account_id"]
        if target["account_id"] != account:
            raise ReassignmentConflict("Option runs belong to different accounts")
        if not dry_run:
            from backend.broker_api.orders.admission import lock_fill_evidence

            for strategy_id in sorted({source["strategy_id"], target["strategy_id"]}):
                store._lock_projection(db, account, strategy_id, "live")
            lock_fill_evidence(db, account)
        fill = db.execute(text("""
            SELECT * FROM public.order_trade_fills WHERE account_id = :account
              AND trade_id = :trade_id AND order_id = :order_id
        """), {"account": account, "trade_id": trade_id, "order_id": order_id}).mappings().one_or_none()
        if fill is None:
            raise LookupError("Broker fill not found")
        response["quantity"] = fill["quantity"]
        correction = store.live_trade_reassignments(db, account).get(trade_id)
        if correction:
            if any(correction[field] != response[field] for field in (
                "order_id", "from_option_run_id", "to_option_run_id", "to_leg_id", "actor", "reason",
            )):
                raise ReassignmentConflict("Fill already has an audited reassignment")
            return {**response, "reassignment_id": str(correction["id"])}

        runs = {
            row["strategy_run_id"]: row for row in db.execute(text("""
                SELECT * FROM public.option_run_states
                WHERE strategy_run_id = ANY(:runs) ORDER BY strategy_run_id
            """ + ("" if dry_run else " FOR UPDATE")), {"runs": run_ids}).mappings()
        }
        source_run, target_run = runs[from_option_run_id], runs[to_option_run_id]
        owners, _ = store.resolve_owned_orders(account_id=account, db=db)
        original_worker = owners.get(order_id)
        original_binding = store.run_binding(strategy_run_id=original_worker, db=db) if original_worker else None
        if not original_binding or original_binding["strategy_id"] != source["strategy_id"]:
            raise ReassignmentConflict("Original broker order ownership does not match the source strategy")
        source_step = _source_step(db, source, fill, source_run)
        if source_step is None and order_id not in option_order_ids(source_run):
            raise ReassignmentConflict("Original broker order does not belong to the source option run")
        target_trade = _target_trade(fill, target_run, to_leg_id)
        if dry_run:
            return response

        evidence = {
            "source_step": source_step, "target_trade": target_trade,
            "source_ledger_records": [dict(row) for row in source_run["trades"] if _is_fill(row, fill) or (
                source_step and str(row.get("plan_id")) == source_step["plan_id"]
                and row.get("step_no") == source_step["step_no"]
            )],
        }
        correction_id = db.scalar(text("""
            INSERT INTO public.journal_fill_reassignments (
                account_id, trade_id, order_id, original_worker_run_id, from_option_run_id,
                to_option_run_id, to_worker_run_id, to_leg_id, actor, reason, evidence
            ) VALUES (
                :account, :trade_id, :order_id, :original_worker, :from_option_run_id,
                :to_option_run_id, :target_worker, :to_leg_id, :actor, :reason, CAST(:evidence AS jsonb)
            ) RETURNING id
        """), {**response, "account": account, "original_worker": original_worker,
               "target_worker": target["worker_run_id"], "evidence": json.dumps(evidence)})
        # The database applies the audited ownership on this write and on later ledger replays.
        db.execute(text("""
            UPDATE public.option_run_states SET trades = trades, updated_at = now(),
                metadata = metadata - 'protection_metrics' - 'protection_metric_observations'
            WHERE strategy_run_id = ANY(:runs)
        """), {"runs": run_ids})
        StrategyAttributionService(store).publish_reassigned_live_books(
            db, account_id=account, strategy_ids=[source["strategy_id"], target["strategy_id"]],
        )
        from backend.journaling.repository import JournalRepository

        JournalRepository(session_factory).repair_fill_episodes(db=db)
        return {**response, "reassignment_id": str(correction_id)}
