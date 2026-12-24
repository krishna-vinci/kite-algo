"""Durable, position-sized reductions through the single Kite writer."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from functools import partial
from uuid import uuid4

from fastapi import HTTPException

from backend.broker_api.instruments.catalog import InstrumentCatalog
from backend.broker_api.orders import admission, order_event_runtime, realtime_positions_service
from backend.broker_api.orders.autoslice import autoslice_order, autoslice_parent_id
from backend.broker_api.orders.models import PlaceOrderRequest
from backend.broker_api.orders.admission import TERMINAL_ORDER_STATUSES
from backend.broker_api.orders.service import BrokerOrderRejected, KiteTokenException
from backend.broker_api.orders.writer import KiteWriteNotSent, OrderNotSent
from backend.broker_api.session.kite_session import get_client_account_id
from backend.platform.owner_alerts import alert_owner_nowait
from backend.strategies import market_session as sessions
from backend.strategies.attribution import SqlAttributionStore

from .metadata import InstrumentMetadataResolver, MetadataMissing, SUPPORTED_EXCHANGES
from .models import ReductionResult, is_account_close
from .ordering import phase_of
from .positions import HoldingsUnavailable, PositionsUnavailable, cnc_sellable, peer_quantity, read_positions
from .recovery import lock_operation
from .sizing import size_reduction, unreserved_quantity
from .store import ReductionStore

logger = logging.getLogger(__name__)

_WORKING_STATUSES = {
    "OPEN", "OPEN PENDING", "VALIDATION PENDING", "PUT ORDER REQ RECEIVED",
    "MODIFY PENDING", "MODIFY VALIDATION PENDING", "CANCEL PENDING", "TRIGGER PENDING", "AMO REQ RECEIVED",
}
PROTECTIVE_ORDER_TYPES = frozenset({"SL", "SL-M"})
_RETRY_DELAYS = (1, 2, 4)
_TRANSIENT_READS = {
    "POSITIONS_UNAVAILABLE", "HOLDINGS_UNAVAILABLE", "ORDER_BOOK_UNAVAILABLE", "KITE_SESSION_UNAVAILABLE",
    "STRATEGY_BOOK_UNAVAILABLE", "REDUCTION_PREFLIGHT_UNAVAILABLE", "ORDER_FILLS_NOT_ACCOUNTED",
}
_ALERT_STATES = {"blocked", "uncertain", "exhausted", "mismatch", "sign_changed"}


class ReductionBlocked(Exception):
    def __init__(self, code, *, blocking_short=None):
        super().__init__(code)
        self.blocking_short = blocking_short


class ReductionExecutor:
    def __init__(self, *, session_factory, kite_for_account, orders_service, attribution_service,
                 clock=lambda: datetime.now(timezone.utc), sleep=asyncio.sleep, alert=alert_owner_nowait,
                 catalog=None, market_session=sessions.session_state, order_runtime=order_event_runtime,
                 positions_service=realtime_positions_service):
        self.store = ReductionStore(session_factory)
        self.kite_for_account = kite_for_account
        self.orders_service = orders_service
        self.attribution_service = attribution_service
        self.binding_store = SqlAttributionStore(session_factory=session_factory)
        self.clock = clock
        self.sleep = sleep
        self.alert = alert
        self.metadata = InstrumentMetadataResolver(catalog or InstrumentCatalog(session_factory), clock=clock)
        self.market_session = market_session
        self.order_runtime = order_runtime
        self.positions_service = positions_service
        self._tasks = set()
        self._stopping = False

    @staticmethod
    async def _db(func, *args, **kwargs):
        return await asyncio.to_thread(func, *args, **kwargs)

    async def _retry_reads(self, read, *args, **kwargs):
        for attempt in range(len(_RETRY_DELAYS) + 1):
            try:
                return await read(*args, **kwargs)
            except ReductionBlocked as exc:
                cause = exc.__cause__
                while cause is not None:
                    if isinstance(cause, KiteTokenException):
                        raise ReductionBlocked("KITE_SESSION_INVALID") from cause
                    cause = cause.__cause__
                if str(exc) not in _TRANSIENT_READS or attempt >= len(_RETRY_DELAYS):
                    raise
                await self.sleep(_RETRY_DELAYS[attempt])

    async def _tracked(self, op_id, *, recovering, settle_only=False):
        if self._stopping:
            return await self._db(self.store.result, op_id)
        task = asyncio.create_task(self._run(op_id, recovering=recovering, **({"settle_only": True} if settle_only else {})))
        self._tasks.add(task)

        def done(finished):
            self._tasks.discard(finished)
            if not finished.cancelled() and finished.exception():
                exc = finished.exception()
                logger.error("Reduction operation task failed", exc_info=(type(exc), exc, exc.__traceback__))

        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def reduce(self, target, authority) -> ReductionResult:
        if target.target_qty is not None and (type(target.target_qty) is not int or target.target_qty <= 0):
            raise HTTPException(400, "REDUCTION_TARGET_QUANTITY_INVALID")
        if (type(target.retained_own_qty) is not int or target.retained_own_qty < 0
                or (target.retained_own_qty and not target.strategy_id)):
            raise HTTPException(400, "REDUCTION_RETAINED_QUANTITY_INVALID")
        if (not authority.operation_id or bool(target.strategy_id) != bool(target.run_id)
                or target.close_side not in {None, "BUY", "SELL"}):
            raise HTTPException(400, "REDUCTION_IDENTITY_INVALID")
        if self._stopping:
            raise HTTPException(503, "REDUCTION_EXECUTOR_STOPPING")
        op = await self._db(self.store.open_or_resume, target, authority, self.clock())
        return await self._tracked(op["op_id"], recovering=False)

    async def resume(self, op_id, *, settle_only=False):
        return await self._tracked(op_id, recovering=True, settle_only=settle_only)

    async def warm_metadata(self):
        try:
            account_id = await self._db(self._system_account)
            if account_id:
                await self.metadata.warm(await self._kite({"account_id": account_id}))
        except Exception:
            logger.info("Reduction instrument cache will warm when the system session is available", exc_info=True)

    async def recover(self) -> dict[str, int]:
        counts = {"scanned": 0, "recovered": 0, "errors": 0}
        if self._stopping:
            return counts
        pending = await self._db(self.store.recoverable, self.clock())
        counts["scanned"] = len(pending)
        gate = asyncio.Semaphore(4)

        async def resume(op_id):
            async with gate:
                try:
                    result = await self._tracked(op_id, recovering=True)
                    counts["recovered"] += int(result.status in {"closed", "noop"})
                except Exception:
                    counts["errors"] += 1
                    logger.exception("Could not recover reduction %s", op_id)

        await asyncio.gather(*(resume(op_id) for op_id in pending))
        return counts

    async def stop(self, timeout=10):
        self._stopping = True
        if self._tasks:
            _, pending = await asyncio.wait(tuple(self._tasks), timeout=timeout)
            for task in pending:
                task.cancel()

    async def _finish(self, op, state, reason, *, remaining=None, accounted=None, blocking_short=None):
        op_id = op["op_id"]
        notify, protection = await self._db(self.store.finish, op_id, state, reason, remaining=remaining,
                                accounted=accounted, alert=state in _ALERT_STATES, blocking_short=blocking_short)
        result = await self._db(self.store.result, op_id)
        if notify:
            quantity = str(result.remaining) if result.remaining >= 0 else "unknown"
            if state == "uncertain" and result.remaining >= 0:
                quantity = f"unconfirmed, with up to {result.remaining} remaining"
            instruction = (
                "Check the order and trades in Kite before placing another order."
                if state == "uncertain" else
                "Check the position and any working orders in Kite before closing the remainder."
            )
            explanations = {
                "uncertain": "Kite has not confirmed the outcome of an order",
                "exhausted": "three reduction rounds have finished and a position remains",
                "mismatch": "the strategy and Kite show opposite position directions",
                "sign_changed": "the position direction changed",
                "blocked": {
                    "OPERATION_STALE": "the operation is outside its original trading session",
                    "MARKET_CLOSED": "the exchange session is closed",
                    "BROKER_REJECTED": "Kite rejected the reduction",
                    "POSITIONS_UNSTABLE": "the position kept changing before the order could be placed",
                }.get(reason, "the platform could not safely continue the reduction"),
            }
            protection_note = {
                "cancelled": " The stop-loss was cancelled and the position is open without it.",
                "requested": " A stop-loss cancellation was requested. Verify protection in Kite now.",
            }.get(protection, "")
            explanation = explanations.get(state, "the platform could not verify that the position was closed")
            key = f"reduction:{state}:{op_id}" + (f":{protection}" if protection else "")
            self.alert(key=key, title=f"Reduction {state} for {op['tradingsymbol']}",
                       message=f"For {op['tradingsymbol']}, {explanation}. Quantity left is {quantity}."
                               f"{protection_note} {instruction}")
        return result

    def _system_account(self):
        with self.store.session_factory() as db:
            return admission.system_account(db)

    async def _kite(self, op):
        if await self._db(self._system_account) != op["account_id"]:
            raise ReductionBlocked("ACCOUNT_NOT_RECONCILED")
        try:
            kite = await self._db(self.kite_for_account, op["account_id"])
            actual = await self._db(get_client_account_id, kite, session_factory=self.store.session_factory)
        except Exception as exc:
            raise ReductionBlocked("KITE_SESSION_UNAVAILABLE") from exc
        if actual != op["account_id"]:
            raise ReductionBlocked("ACCOUNT_NOT_RECONCILED")
        return kite

    async def _run(self, op_id, *, recovering, settle_only=False):
        op = await self._db(self.store.operation, op_id)
        async with lock_operation(self.store.session_factory, op["chain_key"]) as conn:
            if conn is None:
                return await self._db(self.store.result, op_id)
            op = await self._db(self.store.operation, op_id)
            if op["state"] not in {"open", "working", "partial"} and op["accounting_complete"]:
                return await self._db(self.store.result, op_id)
            if recovering:
                now = self.clock()
                if (op["created_at"].astimezone(sessions.IST).date() < now.astimezone(sessions.IST).date()
                        and not await self._db(self.store.claim_old_recovery_check, op_id, now)):
                    return await self._db(self.store.result, op_id)
            try:
                if op["exchange"] not in SUPPORTED_EXCHANGES:
                    raise ReductionBlocked("EXCHANGE_NOT_SUPPORTED")
                kite = await self._retry_reads(self._kite, op)
                return await self._loop(op, kite, conn, recovering, settle_only=settle_only)
            except admission.CoordinateWorking:
                return await self._finish(op, "working", "COORDINATE_WORKING")
            except ReductionBlocked as exc:
                op = await self._db(self.store.operation, op_id)
                accounted = op["rounds_used"] == 0 or op["accounting_complete"]
                return await self._finish(op, "blocked", str(exc), accounted=accounted, blocking_short=exc.blocking_short)

    async def _session_open(self, op):
        try:
            return (await self._db(self.market_session, op["exchange"], self.clock())).get("open") is True
        except Exception:
            return False

    async def _assert_send_session(self, op, recovering):
        if is_account_close(op.get("authority_kind")) and (op.get("parent_id") or "").startswith("ac_"):
            started = await self._db(self.store.account_close_phase_start, op, self.clock().astimezone(sessions.IST).date())
            if started is None or self.clock() >= datetime.fromisoformat(started) + timedelta(seconds=120):
                raise ReductionBlocked("PHASE_TIMED_OUT")
        open_now = await self._session_open(op)
        if recovering and (
            op["created_at"].astimezone(sessions.IST).date() != self.clock().astimezone(sessions.IST).date()
            or op["state"] not in {"open", "working"} or not open_now
        ):
            raise ReductionBlocked("OPERATION_STALE")
        if not open_now:
            raise ReductionBlocked("MARKET_CLOSED")

    async def _instrument(self, op, kite):
        try:
            return await self.metadata.resolve(kite, op["instrument_token"], op["exchange"], op["tradingsymbol"])
        except MetadataMissing as exc:
            raise ReductionBlocked("INSTRUMENT_METADATA_MISSING") from exc

    @staticmethod
    def _coordinate(row):
        return row["exchange"], row["tradingsymbol"], row["product"]

    @staticmethod
    def _book_scope(op):
        return dict(account_id=op["account_id"], strategy_id=op["strategy_id"], execution_environment="live")

    async def _publish(self, op):
        try:
            book = await self.attribution_service.publish(**self._book_scope(op))
            version = book["projection_version"]
            if type(version) is not int or version <= 0:
                raise ValueError("book version")
            return version
        except Exception as exc:
            raise ReductionBlocked("STRATEGY_BOOK_UNAVAILABLE") from exc

    async def _assert_bound_strategy(self, op):
        binding = await self._db(self.binding_store.run_binding, strategy_run_id=op["run_id"])
        if not binding or any(binding.get(k) != v for k, v in self._book_scope(op).items()):
            raise ReductionBlocked("STRATEGY_RUN_NOT_BOUND")

    async def _own_quantity(self, op):
        if op["strategy_id"] is None:
            return 0
        await self._publish(op)
        try:
            rows = await self.attribution_service.open_positions(**self._book_scope(op))
            matching = [row for row in rows if self._coordinate(row) == self._coordinate(op)]
            if any(row["instrument_token"] != op["instrument_token"] or type(row["net_quantity"]) is not int
                   for row in matching):
                raise ValueError("book coordinate")
            return sum(row["net_quantity"] for row in matching)
        except Exception as exc:
            raise ReductionBlocked("STRATEGY_BOOK_UNAVAILABLE") from exc

    @staticmethod
    def _uses_holdings(op):
        return op["product"] == "CNC" and bool(op["strategy_id"]) and op["authority_kind"] == "owner_flatten"

    def _check_option_ownership(self, op):
        from backend.options.protection.shared_exit import overlapping_contracts
        from .option_stage import OWNER_OPTION_REDUCTION

        # run_id identifies the worker. Only the owner option authority binds
        # its parent to the exact option run being reduced.
        run_id = op["parent_id"] if op["authority_kind"] == OWNER_OPTION_REDUCTION else None
        try:
            with self.store.session_factory() as db:
                shared = overlapping_contracts(
                    db, account_id=op["account_id"], coordinates={self._coordinate(op)},
                    strategy_id=op["strategy_id"], option_run_id=run_id,
                )
        except Exception as exc:
            raise ReductionBlocked("STRATEGY_BOOK_UNAVAILABLE") from exc
        if shared:
            raise ReductionBlocked("OPTION_CONTRACT_OWNERSHIP_CONFLICT")

    async def _sizing(self, op, kite, instrument, *, placement_tag=None):
        own = unreserved_quantity(await self._own_quantity(op), op["retained_own_qty"])
        remaining = None if op["target_qty"] is None else max(0, op["target_qty"] - op["filled_qty"])
        uses_holdings = self._uses_holdings(op)
        for read in range(4):
            try:
                positions = await read_positions(kite)
            except PositionsUnavailable as exc:
                raise ReductionBlocked("POSITIONS_UNAVAILABLE") from exc
            row = positions.get(self._coordinate(op))
            if row and row.instrument_token != op["instrument_token"]:
                raise ReductionBlocked("INSTRUMENT_METADATA_MISSING")
            broker = row.quantity if row else 0
            if op["product"] == "CNC" and (own < 0 or (broker < 0 and not uses_holdings)):
                raise ReductionBlocked("CNC_NEGATIVE_IS_HOLDING_SALE")
            peers = 0
            if own and not is_account_close(op["authority_kind"]) and instrument.instrument_type not in {"CE", "PE"}:
                try:
                    peers = await self._db(peer_quantity, self.store.session_factory, op["account_id"],
                                           self._coordinate(op), "SELL" if own > 0 else "BUY",
                                           strategy_id=op["strategy_id"])
                except PositionsUnavailable as exc:
                    raise ReductionBlocked("STRATEGY_BOOK_UNAVAILABLE") from exc
            if uses_holdings and own > 0:
                try:
                    broker = await cnc_sellable(
                        kite, op["exchange"], op["tradingsymbol"], op["instrument_token"], positions,
                        required_quantity=peers + (own if remaining is None else min(own, remaining)),
                    )
                except HoldingsUnavailable as exc:
                    raise ReductionBlocked("HOLDINGS_UNAVAILABLE") from exc
            if peers and own * broker > 0:
                broker = unreserved_quantity(broker, peers)
                if not broker:
                    raise ReductionBlocked("PEER_INVENTORY_RESERVED")
            sizing = size_reduction(remaining_target=remaining, own=own, broker=broker,
                                    original_side=op["close_side"], lot_size=instrument.lot_size, attributed=bool(op["strategy_id"]))
            if sizing.outcome != "send":
                return sizing, own, broker
            if op["strategy_id"] and not is_account_close(op["authority_kind"]):
                if instrument.instrument_type in {"CE", "PE"}:
                    await self._db(self._check_option_ownership, op)
                    sizing = replace(sizing, option_turnover=(row.day_buy_quantity, row.day_sell_quantity))
                if phase_of(row, instrument) > 1:
                    await self.per_strategy_hedge_block(op, kite, instrument, positions, placement_tag)
            midnight = datetime.combine(self.clock().astimezone(sessions.IST).date(), time.min, sessions.IST)
            accounted = await self._db(self.store.accounted_today, op, sizing.side, midnight, midnight + timedelta(days=1))
            day_quantity = (row.day_sell_quantity if sizing.side == "SELL" else row.day_buy_quantity) if row else 0
            if day_quantity >= accounted:
                return sizing, own, broker
            if read < 3:
                await self.sleep(1)
        raise ReductionBlocked("POSITIONS_LAGGING")

    async def per_strategy_hedge_block(self, op, kite, instrument, positions, placement_tag):
        async def is_related_option(token, exchange, symbol):
            try:
                other = await self.metadata.resolve(kite, token, exchange, symbol)
            except MetadataMissing as exc:
                raise ReductionBlocked("INSTRUMENT_METADATA_MISSING") from exc
            return other.instrument_type in {"CE", "PE"} and other.underlying_key == instrument.underlying_key

        for row in positions.values():
            if row.quantity < 0 and row.exchange in {"NFO", "BFO"} and await is_related_option(
                row.instrument_token, row.exchange, row.tradingsymbol,
            ):
                raise ReductionBlocked("HEDGE_PROTECTS_OPEN_SHORT", blocking_short=row.tradingsymbol)

        book = await self._orders(kite)
        visible_tags = {(self._coordinate(order), tag) for order in book for tag in admission._tags(order)}
        unseen = await self._db(self.store.unseen_derivative_sell_claims, op["account_id"])
        for claim in unseen:
            coordinate = self._coordinate(claim)
            tag = claim["client_order_ref"]
            if tag == placement_tag or (coordinate, tag) in visible_tags:
                continue
            position = positions.get(coordinate)
            if position is None or await is_related_option(
                position.instrument_token, position.exchange, position.tradingsymbol,
            ):
                raise ReductionBlocked("HEDGE_PROTECTS_OPEN_SHORT", blocking_short=claim["tradingsymbol"])

        for order in book:
            if order["exchange"] not in {"NFO", "BFO"} or order.get("transaction_type") != "SELL":
                continue
            if order["status"] in TERMINAL_ORDER_STATUSES:
                filled = admission._number(order.get("filled_quantity"))
                if filled == 0 or (filled is not None and await self._db(
                    self.store.order_accounted, op, order["order_id"], filled,
                )):
                    continue
            else:
                current = positions.get(self._coordinate(order))
                pending = admission._number(order.get("pending_quantity"))
                if pending is not None and current and current.quantity >= pending:
                    continue
            if await is_related_option(order.get("instrument_token"), order["exchange"], order["tradingsymbol"]):
                raise ReductionBlocked("HEDGE_PROTECTS_OPEN_SHORT", blocking_short=order["tradingsymbol"])

    async def _orders(self, kite):
        try:
            orders = await self._db(kite.orders)
            if not isinstance(orders, list) or any(
                not isinstance(row, dict) or not row.get("order_id")
                or not all(row.get(key) for key in ("exchange", "tradingsymbol", "product"))
                for row in orders
            ):
                raise ValueError("order book shape")
            return [row if isinstance(row.get("status"), str) and row["status"] else {**row, "status": "UNKNOWN"}
                    for row in orders]
        except Exception as exc:
            raise ReductionBlocked("ORDER_BOOK_UNAVAILABLE") from exc

    async def _observe(self, op, orders):
        await self.order_runtime.ingest_order_book(op["account_id"], orders)
        await self.order_runtime.process_pending_events()

    async def _history(self, op, kite, order_id):
        try:
            rows = await self._db(kite.order_history, order_id)
            if isinstance(rows, list) and rows and isinstance(rows[-1], dict):
                row = rows[-1]
                if row.get("order_id") == order_id and self._coordinate(row) == self._coordinate(op):
                    return row
        except Exception:
            logger.debug("Kite history unavailable for %s", order_id, exc_info=True)
        return None

    async def _cancel(self, op, kite, row):
        try:
            await self.orders_service.cancel_order(
                kite, row.get("variety") or "regular", row["order_id"], op["op_id"], priority="reduction",
            )
        except Exception:
            # Reconcile history even if the cancel acknowledgement was lost.
            logger.info("Kite cancel did not return an acknowledgement for %s", row["order_id"])

    async def _sync(self, op, kite, ids):
        if ids:
            await self.order_runtime.sync_dirty_orders(
                kite, self.positions_service, account_id=op["account_id"], order_ids=ids, batch_size=len(ids),
            )

    async def _clear_working_orders(self, op, kite, *, cancel, may_cancel=None):
        orders = [row for row in await self._orders(kite) if self._coordinate(row) == self._coordinate(op)]
        if cancel:
            tagged = [row for row in orders if row["status"] in _WORKING_STATUSES and admission._tags(row)]
            if tagged:
                await self._observe(op, tagged)
        allowed_orders = []
        for row in orders:
            if row["status"] in TERMINAL_ORDER_STATUSES:
                filled = admission._number(row.get("filled_quantity"))
                if filled is None:
                    raise ReductionBlocked("ORDER_FILL_EVIDENCE_MISSING")
                if filled and not await self._db(self.store.order_accounted, op, row["order_id"], filled):
                    if cancel:
                        await self._observe(op, [row])
                        await self._sync(op, kite, [row["order_id"]])
                    if not await self._db(self.store.order_accounted, op, row["order_id"], filled):
                        raise ReductionBlocked("ORDER_FILLS_NOT_ACCOUNTED")
                continue
            working = row["status"] in _WORKING_STATUSES
            scope = await self._db(self.store.order_cancel_scope, op, row, preparing_cancel=False)
            if scope in {"other_reduction", "working"}:
                raise admission.CoordinateWorking()
            parent_orders = is_account_close(op["authority_kind"]) and (op.get("parent_id") or "").startswith("ac_")
            if parent_orders and working and row.get("order_type") in PROTECTIVE_ORDER_TYPES:
                # Account close keeps a protective stop until the close has filled,
                # then cancels it itself; the stop never waits on a close that failed.
                continue
            if not working or not cancel or scope != "allowed" or parent_orders:
                raise ReductionBlocked("BROKER_ORDER_WORKING")
            allowed_orders.append(row)
        async def note(state):
            await self._db(self.store.note_protection, op["op_id"], state)

        for row in allowed_orders:
            if may_cancel is not None and not await may_cancel():
                break
            scope = await self._db(self.store.order_cancel_scope, op, row, preparing_cancel=True)
            if scope in {"other_reduction", "working"}:
                raise admission.CoordinateWorking()
            if scope != "allowed":
                raise ReductionBlocked("BROKER_ORDER_WORKING")
            await self.cancel_and_account(op, kite, row, note)
        return bool(allowed_orders)

    async def cancel_and_account(self, op, kite, row, note_protection):
        protective = row.get("order_type") in PROTECTIVE_ORDER_TYPES
        if protective:
            await note_protection("requested")
        await self._cancel(op, kite, row)
        deadline = self.clock() + timedelta(seconds=15)
        while True:
            history = await self._history(op, kite, row["order_id"])
            if history and history.get("status") in TERMINAL_ORDER_STATUSES:
                if protective and history["status"] == "CANCELLED":
                    await note_protection("cancelled")
                await self._observe(op, [history])
                await self._sync(op, kite, [row["order_id"]])
                if await self._db(self.store.order_accounted, op, row["order_id"]):
                    return
            if self.clock() >= deadline:
                raise ReductionBlocked("CANCEL_NOT_ACCOUNTED")
            await self.sleep(1)

    async def _poll_round(self, op, kite, recorded):
        # Use the tag only for lost acknowledgements and the durable claim for
        # membership. Absence in REST never clears a claim.
        deadline = self.clock() + timedelta(seconds=10)
        current, children = await self._db(self.store.update_order, recorded)
        while current["state"] in {"pending", "unknown"}:
            try:
                matches = [row for row in await self._orders(kite)
                           if self._coordinate(row) == self._coordinate(op) and recorded["tag"] in admission._tags(row)]
                if matches:
                    await self._observe(op, matches)
            except ReductionBlocked:
                pass
            current, children = await self._db(self.store.update_order, recorded)
            if current["state"] not in {"pending", "unknown"}:
                break
            if self.clock() >= deadline:
                return None, "uncertain", "BROKER_OUTCOME_UNKNOWN"
            await self.sleep(2)
        if current["state"] == "rejected":
            await self._db(self.store.account_round, op["op_id"], op["rounds_used"], None)
            return current, "blocked", "BROKER_REJECTED"

        def terminal_evidence(current, children):
            return current["state"] == "terminal" and bool(children) and all(
                child["terminal_status"] and child["quantity"] and child["filled"] is not None
                for child in children
            )

        deadline = self.clock() + timedelta(seconds=30)
        cancellation_deadline = None
        while not terminal_evidence(current, children):
            pending = [child for child in children if child["terminal_status"] is None]
            observed = []
            if current["autoslice"]:
                try:
                    known = {child["broker_order_id"] for child in children}
                    observed = [row for row in await self._orders(kite) if self._coordinate(row) == self._coordinate(op) and (
                        row["order_id"] in known or recorded["tag"] in admission._tags(row)
                        or (current["broker_order_id"] and (
                            autoslice_parent_id(row) or row.get("parent_order_id")
                        ) == current["broker_order_id"])
                    )]
                except ReductionBlocked:
                    pass
            seen = {row["order_id"] for row in observed}
            observed.extend([
                row for child in pending if child["broker_order_id"] not in seen
                and (row := await self._history(op, kite, child["broker_order_id"]))
            ])
            if observed:
                await self._observe(op, observed)
            current, children = await self._db(self.store.update_order, recorded)
            if terminal_evidence(current, children):
                break
            if cancellation_deadline is None and self.clock() >= deadline:
                if is_account_close(op["authority_kind"]) and (op.get("parent_id") or "").startswith("ac_") and (
                    await self._db(self.store.account_close_retired, op["parent_id"])
                ):
                    return None, "working", "TERMINAL_EVIDENCE_MISSING"
                physical = {child["broker_order_id"] for child in children}
                cancel_rows = [row for row in observed if row["order_id"] in physical
                               and row.get("status") in _WORKING_STATUSES]
                if not cancel_rows:
                    return None, "working", "TERMINAL_EVIDENCE_MISSING"
                for row in cancel_rows:
                    await self._cancel(op, kite, row)
                cancellation_deadline = self.clock() + timedelta(seconds=15)
            if cancellation_deadline is not None and self.clock() >= cancellation_deadline:
                return None, "working", "TERMINAL_EVIDENCE_MISSING"
            await self.sleep(1)

        accounting_deadline = self.clock() + timedelta(seconds=15)
        while current["fills_accounted_quantity"] != current["filled_quantity"] or any(
            child["accounted"] != child["filled"] for child in children
        ):
            await self._sync(op, kite, [child["broker_order_id"] for child in children])
            current, children = await self._db(self.store.update_order, recorded)
            if current["fills_accounted_quantity"] == current["filled_quantity"] and all(
                child["accounted"] == child["filled"] for child in children
            ):
                break
            if self.clock() >= accounting_deadline:
                return None, "working", "FILLS_NOT_ACCOUNTED"
            await self.sleep(1)
        version = await self._publish(op) if op["strategy_id"] else None
        await self._db(self.store.account_round, op["op_id"], op["rounds_used"], version)
        # A partial autoslice receipt is accounted like any partial close: the loop
        # sizes the remainder and sends the next round under the round cap. Only a
        # slice Kite actually rejected stops the close.
        if any(child["terminal_status"] == "REJECTED" for child in children):
            return current, "blocked", "BROKER_REJECTED"
        return current, None, None

    async def _loop(self, op, kite, conn, recovering, *, settle_only=False):
        interrupted = op["state"]
        unstable = refusals = 0
        while True:
            op = await self._db(self.store.operation, op["op_id"])
            if op["rounds_used"] and not op["accounting_complete"]:
                recorded = await self._db(self.store.round, op["op_id"], op["rounds_used"])
                if recorded is None:
                    return await self._finish(op, "uncertain", "REDUCTION_ROUND_EVIDENCE_MISSING")
                if recorded["state"] == "not_sent" or (
                    recorded["state"] == "rejected" and recorded["broker_status"] == "RATE_LIMIT"
                ):
                    if await self._db(self.store.release_unsent, op["op_id"], op["rounds_used"]):
                        continue
                    return await self._finish(op, "uncertain", "REDUCTION_ROUND_EVIDENCE_MISSING")
                _, state, detail = await self._poll_round(op, kite, recorded)
                if state:
                    if interrupted not in {"open", "working", "partial", "uncertain"}:
                        state = interrupted
                    elif interrupted == "uncertain" and state == "working":
                        state = "uncertain"
                    return await self._finish(op, state, detail)
                op = await self._db(self.store.operation, op["op_id"])

            if op["rounds_used"] and op["accounting_complete"] and interrupted in {"open", "working", "partial", "uncertain"}:
                recorded = await self._db(self.store.round, op["op_id"], op["rounds_used"])
                if recorded is None:
                    return await self._finish(op, "uncertain", "REDUCTION_ROUND_EVIDENCE_MISSING", accounted=False)
                if await self._db(self.store.round_rejected, recorded):
                    return await self._finish(op, "blocked", "BROKER_REJECTED")
            remaining = None if op["target_qty"] is None else max(0, op["target_qty"] - op["filled_qty"])
            if remaining == 0 and interrupted in {"open", "working", "partial", "uncertain"}:
                return await self._finish(op, "closed", "TARGET_ACCOUNTED", remaining=0, accounted=True)
            if interrupted not in {"open", "working", "partial", "uncertain"}:
                return await self._db(self.store.result, op["op_id"])
            if settle_only:
                return await self._finish(op, "blocked", "PHASE_TIMED_OUT", accounted=True)
            if self._stopping:
                return await self._finish(op, "working", "REDUCTION_EXECUTOR_STOPPING")
            await self._assert_send_session(op, recovering)
            instrument = await self._instrument(op, kite)
            if op["strategy_id"]:
                await self._assert_bound_strategy(op)
            sizing, own, broker = await self._retry_reads(self._sizing, op, kite, instrument)
            if sizing.outcome == "send" and op["rounds_used"] < 3:
                async def may_cancel():
                    await self._assert_send_session(op, recovering)
                    fresh, _, _ = await self._sizing(op, kite, instrument)
                    return fresh.outcome == "send"

                rescan = await self._retry_reads(self._clear_working_orders, op, kite, cancel=True,
                                                 may_cancel=may_cancel)
                if rescan:
                    sizing, own, broker = await self._retry_reads(self._sizing, op, kite, instrument)
            if sizing.outcome == "noop":
                if op["strategy_id"] and own and not broker:
                    return await self._finish(op, "noop", "BROKER_POSITION_ABSENT", remaining=abs(own), accounted=True)
                return await self._finish(op, "closed" if op["filled_qty"] else "noop",
                                          "POSITION_FLAT" if not broker else "STRATEGY_POSITION_ABSENT",
                                          remaining=0, accounted=True)
            if sizing.outcome != "send":
                return await self._finish(
                    op, "blocked" if sizing.outcome == "sub_lot" else sizing.outcome,
                    sizing.outcome.upper(), remaining=abs(own if op["strategy_id"] else broker), accounted=True,
                )
            if op["rounds_used"] >= 3:
                return await self._finish(op, "exhausted", "REDUCTION_ROUND_LIMIT", remaining=sizing.quantity, accounted=True)
            round_no = op["rounds_used"] + 1
            tag = "RX" + uuid4().hex[:10].upper()
            if self._uses_holdings(op):
                # A broker availability cap can leave part of this book for a later round or attempt.
                ceiling = own
            else:
                ceiling = min(abs(own), abs(broker)) if op["strategy_id"] else abs(broker)
            record = partial(self._record_claim, op, round_no, tag, sizing, ceiling)

            async def read_preflight():
                try:
                    await conn.fetchval("SELECT 1")
                    if self._stopping:
                        raise ReductionBlocked("REDUCTION_EXECUTOR_STOPPING")
                    if await self._db(self._system_account) != op["account_id"]:
                        raise ReductionBlocked("ACCOUNT_NOT_RECONCILED")
                    await self._assert_send_session(op, recovering)
                    await self._clear_working_orders(op, kite, cancel=False)
                    current_instrument = await self._instrument(op, kite)
                    current, _, _ = await self._sizing(op, kite, current_instrument, placement_tag=tag)
                    # A close and reopen can replace the lot without changing its net.
                    if sizing.option_turnover and current.option_turnover != sizing.option_turnover:
                        raise ReductionBlocked("OPTION_TURNOVER_CHANGED")
                    if current != sizing:
                        raise ReductionBlocked("POSITIONS_CHANGED")
                    await self._assert_send_session(op, recovering)
                    await conn.fetchval("SELECT 1")
                except (ReductionBlocked, OrderNotSent):
                    raise
                except Exception as exc:
                    raise ReductionBlocked("REDUCTION_PREFLIGHT_UNAVAILABLE") from exc

            async def before_send():
                try:
                    await self._retry_reads(read_preflight)
                except ReductionBlocked as exc:
                    raise OrderNotSent(409, str(exc)) from exc

            try:
                await self._place(op, kite, tag, sizing, round_no, record, before_send)
                unstable = refusals = 0
            except admission.CoordinateWorking:
                if await self._db(self.store.round, op["op_id"], round_no) is not None:
                    if not await self._db(self.store.release_unsent, op["op_id"], round_no):
                        return await self._finish(op, "uncertain", "PRE_SEND_OUTCOME_NOT_RECORDED")
                return await self._finish(op, "working", "COORDINATE_WORKING", remaining=sizing.quantity)
            except (OrderNotSent, BrokerOrderRejected) as exc:
                rate_limited = isinstance(exc, BrokerOrderRejected) and exc.broker_code == "RATE_LIMIT"
                if isinstance(exc, BrokerOrderRejected) and not rate_limited:
                    recorded = await self._db(self.store.round, op["op_id"], round_no)
                    if recorded is not None:
                        if recorded["state"] != "rejected":
                            return await self._finish(op, "uncertain", "BROKER_REJECTION_NOT_RECORDED")
                        await self._db(self.store.update_order, recorded)
                        await self._db(self.store.account_round, op["op_id"], round_no, None)
                    return await self._finish(op, "blocked", "BROKER_REJECTED", remaining=sizing.quantity, accounted=True)
                recorded = await self._db(self.store.round, op["op_id"], round_no)
                if recorded and not await self._db(self.store.release_unsent, op["op_id"], round_no):
                    return await self._finish(op, "uncertain", "PRE_SEND_OUTCOME_NOT_RECORDED")
                if exc.detail == "POSITIONS_CHANGED":
                    if unstable < 3:
                        unstable += 1
                        continue
                    return await self._finish(op, "blocked", "POSITIONS_UNSTABLE", remaining=sizing.quantity, accounted=True)
                if isinstance(exc, KiteWriteNotSent) or rate_limited:
                    if refusals < len(_RETRY_DELAYS):
                        await self.sleep(_RETRY_DELAYS[refusals])
                        refusals += 1
                        continue
                detail = "BROKER_RATE_LIMIT" if rate_limited else str(exc.detail)
                return await self._finish(op, "blocked", detail, remaining=sizing.quantity, accounted=True,
                                          blocking_short=getattr(exc.__cause__, "blocking_short", None))
            except Exception:
                if await self._db(self.store.round, op["op_id"], round_no) is None:
                    return await self._finish(op, "blocked", "PLACEMENT_UNAVAILABLE", remaining=sizing.quantity, accounted=True)
                # The committed claim fences this coordinate while the order book is searched.
                logger.info("Reduction placement outcome needs reconciliation, operation %s", op["op_id"])

    def _record_claim(self, op, round_no, tag, sizing, ceiling, db, claim_id):
        self.store.record_order(db, op_id=op["op_id"], round_no=round_no, claim_id=claim_id, tag=tag,
                                qty=sizing.quantity, side=sizing.side, ceiling=ceiling)

    def _guard_account_send(self, op):
        try:
            started = self.store.account_close_phase_start(op, self.clock().astimezone(sessions.IST).date())
        except Exception as exc:
            raise OrderNotSent(409, "ACCOUNT_CLOSE_ENDED") from exc
        if started is None or self.clock() >= datetime.fromisoformat(started) + timedelta(seconds=120):
            raise OrderNotSent(409, "ACCOUNT_CLOSE_ENDED")

    async def _place(self, op, kite, tag, sizing, round_no, record, before_send):
        attribution = None
        if op["strategy_id"]:
            attribution = {
                "strategy_run_id": op["run_id"], "strategy_name": op["strategy_id"], "strategy_family": "reduction",
                "execution_mode": "live", "account_ref": op["account_id"], "entry_surface": "reduction_executor",
                "source": "reduction", "client_order_ref": tag, "metadata": {"reduction_operation_id": op["op_id"]},
            }
        order = PlaceOrderRequest(
            exchange=op["exchange"], tradingsymbol=op["tradingsymbol"], product=op["product"],
            transaction_type=sizing.side, quantity=sizing.quantity, variety="regular", order_type="MARKET",
            market_protection=-1, autoslice=True if autoslice_order(op["exchange"], op["tradingsymbol"], sizing.quantity) else None,
            tag=tag, attribution=attribution,
        )
        await self.orders_service.place_order(
            kite, order, op["op_id"], idempotency_key=f"{op['op_id']}:{round_no}:{tag}",
            session_id="system" if attribution else None, purpose="reduction", priority="reduction",
            claim_source="reduction", before_send=before_send, on_claim=record,
            **({"send_guard": partial(self._guard_account_send, op)}
               if is_account_close(op["authority_kind"]) and (op.get("parent_id") or "").startswith("ac_") else {}),
        )
