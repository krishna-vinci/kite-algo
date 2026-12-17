from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import replace

from sqlalchemy import text

from backend.options.execution.durable_store import OWNER_EXIT_ACTION, owner_exit_stage_refusal
from backend.options.execution.lifecycle import mark_closed, mark_exit_previewed, mark_exiting

from .staged_exit import STAGE_SUBMITTED, STAGE_UNKNOWN, StagedStructureExit


def price_paper_option_trades(session_factory, run, *, account_id):
    """Read the actual VWAP of paper plan fills recorded without a price."""
    unpriced = [
        trade for trade in run.trades
        if trade.get("phase") in {"entry", "adjust", "exit"} and not trade.get("price") and trade.get("order_id")
    ]
    if not unpriced:
        return run
    with session_factory() as session:
        rows = session.execute(text("""
            SELECT order_id, SUM(quantity), SUM(price * quantity) / SUM(quantity)
              FROM public.paper_trades
             WHERE account_scope = :account AND order_id = ANY(:ids)
             GROUP BY order_id
        """), {"account": account_id, "ids": [trade["order_id"] for trade in unpriced]})
        by_order = {order_id: (quantity, float(price)) for order_id, quantity, price in rows}
    trades = []
    for trade in run.trades:
        quantity, price = by_order.get(trade.get("order_id"), (0, None))
        if not trade.get("price") and price is not None and quantity == int(trade["quantity"]):
            trade = {**trade, "price": price}
        trades.append(trade)
    return replace(run, trades=trades)


class PaperProtectionExit(StagedStructureExit):
    """Stage paper closes from this run's own fills and paper order receipts."""

    async def submit(self, *, worker_run, trigger, retry_backoff_s=0.0):
        if trigger.get("status") != "triggered":
            return await super().submit(worker_run=worker_run, trigger=trigger, retry_backoff_s=retry_backoff_s)
        run, detail = await asyncio.to_thread(
            self.resolve_run_for_worker_run,
            worker_run_id=str(worker_run["strategy_run_id"]),
            account_id=str(worker_run["account_scope"]),
        )
        if run is None:
            return {"submitted": False, "complete": False, **detail}
        if run.metadata.get("execution_environment") != "paper":
            return {"submitted": False, "complete": False, "reason": "option_run_mode_mismatch"}
        refusal = owner_exit_stage_refusal(run, None)
        if refusal:
            return {"submitted": False, "complete": False, "reason": refusal}
        status = run.status
        if status in ("exited", "settled"):
            return {"submitted": True, "complete": True, "reason": "run_flat", "orders": []}
        if status in {"entered", "cleanup_required"}:
            owned = mark_exiting(mark_exit_previewed(run))
            owned.metadata["paper_protection_exit"] = trigger.get("triggered_rule") or "protection"
            if trigger.get("triggered_rule") == "expiry":
                owned.metadata["exit_reason"] = "expiry"
            if not await asyncio.to_thread(self._runs().save_run_if_status, owned, allowed_from=(status,)):
                return {"submitted": False, "complete": False, "reason": "option_run_state_changed"}
        elif status != "exiting" or not (
            run.metadata.get("paper_protection_exit") or run.metadata.get(OWNER_EXIT_ACTION)
        ):
            return {"submitted": False, "complete": False, "reason": "option_run_not_available_for_protection"}

        result = await super().submit(
            worker_run={**worker_run, "owner_exit_option_run_id": str(run.strategy_run_id)}, trigger=trigger,
            retry_backoff_s=retry_backoff_s,
        )
        if result.get("complete"):
            current = await asyncio.to_thread(self._runs().get_run, str(run.strategy_run_id))
            if current.status == "exiting":
                closed = mark_closed(current)
                closed.completed_legs = []
                await asyncio.to_thread(self._runs().save_run_if_status, closed, allowed_from=("exiting",))
        return result

    def order_fills(self, order_ids, *, account_id):
        with self.session_factory() as session:
            rows = session.execute(text("""
                SELECT t.trade_id, t.order_id, t.quantity, t.price, t.transaction_type,
                       o.tradingsymbol, t.instrument_token, o.product
                  FROM public.paper_trades t
                  JOIN public.paper_orders o USING (account_scope, order_id)
                 WHERE t.account_scope = :account AND t.order_id = ANY(:ids)
                 ORDER BY t.trade_timestamp, t.trade_id
            """), {"account": account_id, "ids": list(order_ids)}).mappings()
            fills = defaultdict(list)
            for row in rows:
                fills[row["order_id"]].append(dict(row))
        return dict(fills)

    def order_terminal_status(self, order_ids, *, account_id):
        with self.session_factory() as session:
            rows = session.execute(text("""
                SELECT order_id, status FROM public.paper_orders
                 WHERE account_scope = :account AND order_id = ANY(:ids)
            """), {"account": account_id, "ids": list(order_ids)})
            return {
                order_id: status.upper() + ("|TERMINAL" if status in {"filled", "cancelled", "rejected", "expired"} else "")
                for order_id, status in rows
            }

    def _resolve_sending_stage(self, run, claim):
        legs = [dict(leg) for leg in claim["legs"]]
        refs = [leg["client_order_ref"] for leg in legs]
        with self.session_factory() as session:
            rows = session.execute(text("""
                SELECT metadata_json->>'client_order_ref', array_agg(order_id)
                  FROM public.paper_orders
                 WHERE account_scope = :account
                   AND metadata_json->>'strategy_run_id' = :worker_run_id
                   AND metadata_json->>'client_order_ref' = ANY(:refs)
                 GROUP BY metadata_json->>'client_order_ref'
            """), {"account": claim["account_id"], "worker_run_id": claim["worker_run_id"], "refs": refs})
            accepted = {ref: ids[0] for ref, ids in rows if len(ids) == 1}
        for leg in legs:
            ref = leg["client_order_ref"]
            if ref in accepted:
                leg["order_id"] = accepted[ref]
        outcomes = [
            {"order_id": leg["order_id"], "state": "accepted", "error": None}
            if leg.get("order_id") else {"state": "unknown"}
            for leg in legs
        ]
        complete = all(row["state"] == "accepted" for row in outcomes)
        return {
            "state": STAGE_SUBMITTED if complete else STAGE_UNKNOWN,
            "reason": "RECONCILED_FROM_PAPER_ORDERS" if complete else "PAPER_ORDER_RECEIPT_MISSING",
            "legs": legs,
            "leg_outcomes": outcomes,
        }
