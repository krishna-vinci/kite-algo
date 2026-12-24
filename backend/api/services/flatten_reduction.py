"""The live owner Flatten bridge to the durable reduction ledger."""

import asyncio
import json
from contextlib import asynccontextmanager

from backend.execution.reduction.models import ReductionAuthority, ReductionTarget
from backend.execution.reduction.ordering import next_reduction_attempt
from backend.execution.reduction.recovery import lock_operation
from backend.strategies.corporate_actions import CASH_EXCHANGES, REASON, open_case

LIVE_FLATTEN_TASKS = {}
LIVE_FLATTEN_WAIT_SECONDS = 10
_PENDING = {"open", "working", "partial", "uncertain"}


@asynccontextmanager
async def flatten_lock(session_factory, scope):
    def dialect():
        with session_factory() as db:
            return db.get_bind().dialect.name

    if await asyncio.to_thread(dialect) == "postgresql":
        key = json.dumps([scope["account_id"], scope["strategy_id"], "live"], separators=(",", ":"))
        async with lock_operation(session_factory, f"owner-flatten:{key}") as lock:
            yield lock is not None
    else:
        yield True


def coordinate(row):
    return tuple(row[k] for k in ("exchange", "tradingsymbol", "product"))


def _message(code, product, short):
    if code == "BROKER_POSITION_ABSENT":
        if product == "CNC":
            return "Kite shows no sellable CNC shares for this strategy book."
        return "Kite shows no position, but the strategy still has an attributed quantity."
    if code == "HEDGE_PROTECTS_OPEN_SHORT":
        return f"Close the short {short} first." if short else "Close the related short option first."
    return {
        REASON: "Review the possible share split or bonus before selling this holding.",
        "CONVERSION_IN_PROGRESS": "Wait for the MIS to CNC conversion or verify its outcome in Kite.",
        "MARKET_CLOSED": "The exchange is closed. Try Flatten again when it opens.",
        "HOLDINGS_UNAVAILABLE": "Kite holdings could not be read or validated. Try Flatten again when holdings are available.",
        "POSITION_FLAT": "The strategy book and broker position are flat.",
        "TARGET_ACCOUNTED": "The close filled and its trades are accounted.",
        "STRATEGY_POSITION_ABSENT": "The strategy book is flat.",
        "REDUCTION_ROUND_LIMIT": "The close used all its rounds. A quantity remains.",
        "FLATTEN_RELEASE_SETTLING": "A hosted order was already being released. Wait for its outcome.",
        "FLATTEN_REDUCTION_EXECUTOR_UNAVAILABLE": "The live reduction executor is unavailable.",
        "STRATEGY_RUN_NOT_BOUND": "No live run is bound to this strategy and account.",
    }.get(code, "Check the remaining quantity and orders in Kite before retrying.")


async def close_book(service, scope, book, operation_id, actor, prior_item):
    executor = service.reduction_executor
    detail = dict(book=book, quantity_at_start=prior_item.get("quantity_at_start", abs(book["net_quantity"])),
                  quantity_left=abs(book["net_quantity"]), instrument_id=book["instrument_id"], product=book["product"])
    if executor is None:
        code = "FLATTEN_REDUCTION_EXECUTOR_UNAVAILABLE"
        return "blocked", code, {**detail, "reason": _message(code, book["product"], None)}
    exchange, symbol, product = coordinate(book)
    if product in ("MIS", "CNC") and exchange in CASH_EXCHANGES:
        from backend.strategies.conversion import pending

        def blocked():
            with service.session_factory() as db:
                if pending(db, scope["account_id"], symbol=symbol):
                    return "CONVERSION_IN_PROGRESS"
                if product == "CNC" and open_case(db, scope["account_id"], scope["strategy_id"], symbol):
                    return REASON
                return None

        code = await asyncio.to_thread(blocked)
        if code:
            return "blocked", code, {**detail, "reason": _message(code, product, None)}
    ops = await asyncio.to_thread(executor.store.owner_attempts, operation_id, "owner_flatten")
    options = [dict(op, attempt=int(op["operation_id"].rsplit(":", 1)[-1])) for op in ops
               if coordinate(op) == (exchange, symbol, product)]
    previous = max(options, key=lambda op: op["attempt"], default=None)
    if not book["net_quantity"] and previous is None:
        return "done", None, {**detail, "reason": "The strategy book is flat.", "accounting_complete": True}
    attempt = previous["attempt"] if previous and not book["net_quantity"] else next_reduction_attempt(previous)
    if previous and attempt == previous["attempt"]:
        if previous["state"] in _PENDING or not previous["accounting_complete"]:
            result = await executor.resume(previous["op_id"])
        else:
            result = await asyncio.to_thread(executor.store.result, previous["op_id"])
    else:
        from backend.api.services.owner_actions import latest_bound_run_id

        run_id = await asyncio.to_thread(
            latest_bound_run_id, service.session_factory, account_id=scope["account_id"],
            strategy_id=scope["strategy_id"], execution_environment="live",
        )
        if not run_id:
            code = "STRATEGY_RUN_NOT_BOUND"
            return "blocked", code, {**detail, "reason": _message(code, product, None)}
        identity = f"{operation_id}:{exchange}:{symbol}:{product}:{attempt}"
        target = ReductionTarget(scope["account_id"], exchange, symbol, book["instrument_token"], product,
                                 None, scope["strategy_id"], run_id,
                                 "SELL" if book["net_quantity"] > 0 else "BUY")
        authority = ReductionAuthority("owner_flatten", identity, operation_id, actor, "Owner requested Flatten")
        result = await executor.reduce(target, authority)
    ops = await asyncio.to_thread(executor.store.owner_attempts, operation_id, "owner_flatten")
    entry = next((op for op in ops if coordinate(op) == (exchange, symbol, product)
                  and op["operation_id"].endswith(f":{attempt}")), None)
    remaining = await asyncio.to_thread(service._book_quantity, scope, instrument_id=book["instrument_id"], product=product)
    return _book_evidence(detail, result, entry, remaining, attempt)


def _book_evidence(detail, result, entry, remaining, attempt):
    product = detail.get("product") or detail["book"]["product"]
    code = result.detail
    blocking_short = ((entry or {}).get("last_error") or {}).get("blocking_short")
    accounted = entry is not None and entry["accounting_complete"]
    if accounted and (result.status == "closed" or (
        result.status == "noop" and code != "BROKER_POSITION_ABSENT" and remaining == 0
    )):
        state = "done"
    elif result.status in {"open", "working", "partial"}:
        state = "in_progress"
    else:
        state = "blocked"
    reason = _message(code, product, blocking_short)
    if state == "done" and remaining == 0 and result.status != "closed":
        reason = "The strategy book is flat."
    return state, None if state == "done" else code or "FLATTEN_REDUCTION_INCOMPLETE", {
        **detail, "quantity_left": None if remaining is None else abs(remaining), "reason": reason,
        "attempt": attempt, "orders": result.orders, "accounting_complete": accounted,
    }


def refresh_items(service, scope, operation):
    executor = service.reduction_executor
    if executor is None:
        return operation["items"]
    ops = executor.store.owner_attempts(operation["operation_id"], "owner_flatten")
    refreshed = []
    for item in operation["items"]:
        detail = item.get("detail") or {}
        book = detail.get("book")
        matching = [row for row in ops if book and coordinate(row) == coordinate(book)]
        if matching:
            entry = max(matching, key=lambda row: int(row["operation_id"].rsplit(":", 1)[-1]))
            result = executor.store.result(entry["op_id"])
            remaining = service._book_quantity(scope, instrument_id=book["instrument_id"], product=book["product"])
            state, code, detail = _book_evidence(detail, result, entry, remaining,
                                                 int(entry["operation_id"].rsplit(":", 1)[-1]))
            item = {**item, "state": state, "reason_code": code, "detail": detail}
        refreshed.append(item)
    return refreshed


def merge_option_stage_items(previous, current, withheld):
    """Keep each option leg's progress across stages and actual broker fills."""
    def key(row):
        return row["tradingsymbol"], row["transaction_type"]

    rows = {key(row): dict(row) for row in previous}
    for hedge in withheld:
        symbol = hedge.get("tradingsymbol")
        quantity = hedge.get("quantity")
        if symbol and isinstance(quantity, int) and quantity > 0:
            rows.setdefault((symbol, "SELL"), {
                "tradingsymbol": symbol, "transaction_type": "SELL", "quantity_at_start": quantity,
                "quantity_left": quantity, "state": "pending", "reason": "The short option must close first.",
            })
    for row in current:
        identity = key(row)
        old = rows.get(identity, {})
        start = old.get("quantity_at_start", row.get("quantity_at_start", row.get("quantity")))
        orders = {order["order_id"]: order
                  for order in [*old.get("physical_orders", []), *row.get("physical_orders", [])]}
        rows[identity] = {**old, **row, "quantity_at_start": start}
        if orders:
            rows[identity]["physical_orders"] = list(orders.values())
            rows[identity]["filled_quantity"] = sum(order["filled_quantity"] for order in orders.values())
    return list(rows.values())
