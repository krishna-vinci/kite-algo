from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from backend.broker_api.instruments.instruments_repository import InstrumentsRepository
from backend.broker_api.core.redis_events import publish_event
from backend.execution_accounting.contracts import signed_cash_flow
from backend.options.execution.basket_margin import system_kite_client


from .charges import PaperChargesCalculator
from .events import paper_order_event_payload, paper_position_event_payload, paper_trade_event_payload
from .margin_engine import OPTION_TYPES, PaperMarginEngine, PaperOptionMargin, quote_option_book
from .models import (
    FundLedgerEntryType,
    PaperAccount,
    PaperFundLedgerEntry,
    PaperOrder,
    PaperOrderSide,
    PaperOrderStatus,
    PaperOrderType,
    PaperPosition,
    PaperPositionLotAttribution,
    PaperTrade,
)
from .repository import SqlAlchemyPaperRepository
from .run_state import PaperRunStateService


#: Upper bound on the injected broker-LTP fallback. A hosted paper order must
#: never block on a slow broker call: past this the order is rejected with the
#: same "no reference price" outcome it has when the tick cache is empty.
LTP_FALLBACK_TIMEOUT_SECONDS = 2.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


class _AtomicBasketRejected(Exception):
    def __init__(self, payload: Dict[str, Any]) -> None:
        super().__init__(payload.get("reason") or "Atomic basket rejected")
        self.payload = payload


class PaperTradingService:
    def __init__(
        self,
        *,
        repository: SqlAlchemyPaperRepository | None = None,
        instruments_repository: InstrumentsRepository | None = None,
        market_data_runtime: Any | None = None,
        ltp_fallback: Callable[[str, str], Awaitable[Optional[float]]] | None = None,
        margin_engine: PaperMarginEngine | None = None,
        option_margin_kite: Callable[[], Any] | None = None,
        charges_calculator: PaperChargesCalculator | None = None,
        journal_service: Any | None = None,
        default_starting_balance: Decimal | str | float = Decimal("1000000"),
        default_slippage_bps: Decimal | str | float = Decimal("0"),
    ) -> None:
        self.repository = repository or SqlAlchemyPaperRepository()
        self.instruments_repository = instruments_repository or InstrumentsRepository()
        self.market_data_runtime = market_data_runtime
        self.ltp_fallback = ltp_fallback
        self.margin_engine = margin_engine or PaperMarginEngine()
        self.option_margin_kite = option_margin_kite or self._system_kite_for_option_margin
        self.charges_calculator = charges_calculator or PaperChargesCalculator()
        self.journal_service = journal_service
        self.default_starting_balance = Decimal(str(default_starting_balance))
        #: Market-style fills move this many bps against the trader; a paper
        #: account's ``metadata.slippage_bps`` overrides it. 0 keeps fills exact.
        self.default_slippage_bps = Decimal(str(default_slippage_bps))
        self.run_state_service = PaperRunStateService(self.repository)
        self._account_locks: Dict[str, asyncio.Lock] = {}

    async def ensure_account(self, account_scope: str, *, starting_balance: Decimal | None = None) -> PaperAccount:
        account = await asyncio.to_thread(self.repository.get_account, account_scope)
        if account is not None:
            return account
        now = _utcnow()
        return await asyncio.to_thread(
            self.repository.upsert_account,
            PaperAccount(
                account_scope=account_scope,
                starting_balance=starting_balance if starting_balance is not None else self.default_starting_balance,
                available_funds=starting_balance if starting_balance is not None else self.default_starting_balance,
                blocked_funds=Decimal("0"),
                realized_pnl=Decimal("0"),
                metadata={},
                created_at=now,
                updated_at=now,
            ),
        )

    async def place_order(self, *, account_scope: str, order_payload: Dict[str, Any], attribution: Dict[str, Any]) -> Dict[str, Any]:
        async with self._account_lock(account_scope):
            return await self._place_order_locked(account_scope=account_scope, order_payload=order_payload, attribution=attribution)

    async def _place_order_locked(self, *, account_scope: str, order_payload: Dict[str, Any], attribution: Dict[str, Any]) -> Dict[str, Any]:
        attribution = self._merged_attribution(attribution, (order_payload or {}).get("metadata"))
        request = self._normalize_order_request(order_payload)
        account = await self.ensure_account(account_scope)
        instrument = await asyncio.to_thread(
            self.instruments_repository.get_instrument_by_exchange_symbol,
            request["exchange"],
            request["tradingsymbol"],
        )
        if not instrument:
            return await self._reject_order(account_scope, request, attribution, reason=f"Instrument not found for {request['exchange']}:{request['tradingsymbol']}")

        market_snapshot = await self._market_snapshot(
            int(instrument["instrument_token"]),
            exchange=request["exchange"],
            tradingsymbol=request["tradingsymbol"],
        )
        if str(instrument.get("instrument_type") or "").upper() in OPTION_TYPES:
            return await self._place_option_order(account, request, instrument, market_snapshot, attribution)

        existing_position = await asyncio.to_thread(
            self.repository.get_position,
            account_scope,
            int(instrument["instrument_token"]),
            request["product"],
        )
        if not await asyncio.to_thread(self._conversion_exit_allowed, account_scope, request, attribution, existing_position):
            return await self._reject_order(account_scope, request, attribution, reason="The strategy's share quantity changed")
        reference_price = self._reference_price(request=request, instrument=instrument, market_snapshot=market_snapshot)
        if reference_price <= 0:
            return await self._reject_order(account_scope, request, attribution, reason="No reference price available for paper execution")

        lot_size = int(instrument.get("lot_size") or 1)
        if lot_size > 1 and int(request["quantity"]) % lot_size != 0:
            return await self._reject_order(account_scope, request, attribution, reason=f"Quantity must be a multiple of lot size {lot_size}")

        old_margin = self._position_margin(existing_position, instrument_type=instrument.get("instrument_type"), reference_price=reference_price)
        hypothetical = self._apply_fill_to_position(account_scope=account_scope, position=existing_position, request=request, fill_price=reference_price, instrument=instrument)
        new_margin = self._position_margin(hypothetical, instrument_type=instrument.get("instrument_type"), reference_price=reference_price)
        incremental_margin = max(new_margin - old_margin, Decimal("0"))
        cost_contract = self.charges_calculator.estimate_contract(
            price=reference_price,
            side=request["transaction_type"],
            quantity=request["quantity"],
            instrument_type=instrument.get("instrument_type"),
            exchange=request["exchange"],
            product=request["product"],
        )
        estimated_charges = cost_contract.total_charges
        required_cash = incremental_margin + estimated_charges
        if account.available_funds < required_cash and not self._reduces_risk(existing_position, hypothetical):
            return await self._reject_order(account_scope, request, attribution, reason="Insufficient paper funds or margin")

        order = PaperOrder(
            account_scope=account_scope,
            order_id=f"PAPER-{uuid.uuid4().hex[:12].upper()}",
            instrument_token=int(instrument["instrument_token"]),
            exchange=request["exchange"],
            tradingsymbol=request["tradingsymbol"],
            product=request["product"],
            transaction_type=str(request["transaction_type"]).lower(),
            order_type=str(request["order_type"]).replace("-", "_").lower(),
            quantity=request["quantity"],
            price=Decimal(str(request["price"])) if request.get("price") is not None else None,
            trigger_price=Decimal(str(request["trigger_price"])) if request.get("trigger_price") is not None else None,
            status=PaperOrderStatus.PENDING,
            metadata={
                **attribution,
                "reserved_margin": str(incremental_margin),
                "estimated_charges": str(estimated_charges),
                "cost_contract": cost_contract.journal_payload(),
                "instrument_type": str(instrument.get("instrument_type") or ""),
                "lot_size": lot_size,
                "price_source": self._reference_price_source(request=request, instrument=instrument, market_snapshot=market_snapshot),
            },
        )
        order = await asyncio.to_thread(self.repository.insert_order, order)
        await self._record_journal_order(order)
        account = await self._apply_account_delta(account, reserve_delta=incremental_margin, reserve_entry=order.order_id)
        await publish_event("paper.orders.events", paper_order_event_payload(event_type="accepted", order=order))
        order = await self._persist_stop_limit_trigger_state(order=order, request=request, market_snapshot=market_snapshot)

        if self._should_fill_immediately(order, request=request, market_snapshot=market_snapshot):
            fill_price = self._fill_price(order, market_snapshot=market_snapshot, fallback=reference_price, account=account)
            return await self._fill_order_progressively(order=order, account=account, request=request, instrument=instrument, fill_price=fill_price, existing_position=existing_position)

        pending_order = order.model_copy(update={"status": PaperOrderStatus.OPEN, "updated_at": _utcnow()})
        pending_order = await asyncio.to_thread(self.repository.update_order, pending_order)
        await publish_event("paper.orders.events", paper_order_event_payload(event_type="open", order=pending_order))
        return {"mode": "paper", "status": "accepted", "order": pending_order.model_dump(mode="json")}

    async def _place_option_order(self, account, request, instrument, market_snapshot, attribution):
        from .partial_fills import partial_fill_ratio

        progressive = partial_fill_ratio() < 1.0
        events = []

        def place():
            with self.repository.unit_of_work() as uow:
                result, _ = self._place_order_locked_uow(
                    uow=uow, account_scope=account.account_scope, account=account, request=request,
                    instrument=instrument, market_snapshot=market_snapshot, attribution=attribution,
                    staged_events=events, defer_fill=progressive,
                )
                if result["status"] == "rejected" and not events:
                    order = uow.insert_order(PaperOrder.model_validate(result["order"]))
                    result["order"] = order.model_dump(mode="json")
                    events.append(("paper.orders.events", paper_order_event_payload(event_type="rejected", order=order)))
                return result

        result = await asyncio.to_thread(place)
        await self._publish_staged_results(events, [result])
        if progressive and result["status"] == "accepted":
            order = PaperOrder.model_validate(result["order"])
            if self._should_fill_immediately(order, request=request, market_snapshot=market_snapshot):
                account = await self.ensure_account(account.account_scope)
                price = self._reference_price(request=request, instrument=instrument, market_snapshot=market_snapshot)
                return await self._fill_order_progressively(
                    order=order, account=account, request=request, instrument=instrument,
                    fill_price=self._fill_price(order, market_snapshot=market_snapshot, fallback=price, account=account),
                    existing_position=None,  # The option fill transaction re-reads it.
                )
        return result

    async def place_basket(self, *, account_scope: str, basket_payload: Dict[str, Any], attribution: Dict[str, Any]) -> Dict[str, Any]:
        async with self._account_lock(account_scope):
            return await self._place_basket_locked(account_scope=account_scope, basket_payload=basket_payload, attribution=attribution)

    async def _place_basket_locked(self, *, account_scope: str, basket_payload: Dict[str, Any], attribution: Dict[str, Any]) -> Dict[str, Any]:
        orders = list((basket_payload or {}).get("orders") or [])
        all_or_none = bool((basket_payload or {}).get("all_or_none"))
        attribution = self._merged_attribution(attribution, (basket_payload or {}).get("metadata"))
        if all_or_none:
            return await self._place_basket_all_or_none_atomic(account_scope=account_scope, orders=orders, attribution=attribution)
        results: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []
        for raw_order in orders:
            result = await self._place_order_locked(
                account_scope=account_scope,
                order_payload=raw_order,
                attribution=self._merged_attribution(attribution, (raw_order or {}).get("metadata")),
            )
            results.append(result)
            if result.get("status") == "rejected":
                failures.append(result)
                if all_or_none:
                    break
        overall = "success" if not failures else ("failed" if len(failures) == len(results) else "partial")
        return {"mode": "paper", "status": overall, "results": results, "errors": failures}

    async def _place_basket_all_or_none_atomic(self, *, account_scope: str, orders: List[Dict[str, Any]], attribution: Dict[str, Any]) -> Dict[str, Any]:
        prepared: List[Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], Dict[str, Any]]] = []
        for raw_order in orders:
            request = self._normalize_order_request(raw_order)
            order_attribution = self._merged_attribution(attribution, (raw_order or {}).get("metadata"))
            instrument = await asyncio.to_thread(
                self.instruments_repository.get_instrument_by_exchange_symbol,
                request["exchange"],
                request["tradingsymbol"],
            )
            if not instrument:
                rejected = self._build_rejected_result(
                    account_scope,
                    request,
                    attribution,
                    reason=f"Instrument not found for {request['exchange']}:{request['tradingsymbol']}",
                )
                return {"mode": "paper", "status": "failed", "results": [], "errors": [rejected]}
            market_snapshot = await self._market_snapshot(
                int(instrument["instrument_token"]),
                exchange=request["exchange"],
                tradingsymbol=request["tradingsymbol"],
            )
            prepared.append((request, instrument, market_snapshot, order_attribution))

        try:
            staged_events, staged_results = await asyncio.to_thread(self._execute_atomic_basket, account_scope, prepared)
        except _AtomicBasketRejected as exc:
            return {"mode": "paper", "status": "failed", "results": [], "errors": [exc.payload]}
        await self._publish_staged_results(staged_events, staged_results)
        return {"mode": "paper", "status": "success", "results": staged_results, "errors": []}

    def _execute_atomic_basket(self, account_scope, prepared):
        staged_events: List[Tuple[str, Dict[str, Any]]] = []
        staged_results: List[Dict[str, Any]] = []
        with self.repository.unit_of_work() as uow:
                account = uow.get_account(account_scope)
                if account is None:
                    now = _utcnow()
                    account = uow.upsert_account(
                        PaperAccount(
                            account_scope=account_scope,
                            starting_balance=self.default_starting_balance,
                            available_funds=self.default_starting_balance,
                            blocked_funds=Decimal("0"),
                            realized_pnl=Decimal("0"),
                            metadata={},
                            created_at=now,
                            updated_at=now,
                        )
                    )

                for request, instrument, market_snapshot, order_attribution in prepared:
                    result, account = self._place_order_locked_uow(
                        uow=uow,
                        account_scope=account_scope,
                        account=account,
                        request=request,
                        instrument=instrument,
                        market_snapshot=market_snapshot,
                        attribution=order_attribution,
                        staged_events=staged_events,
                    )
                    staged_results.append(result)

                    if result.get("status") == "rejected":
                        raise _AtomicBasketRejected(result)
        return staged_events, staged_results

    async def _publish_staged_results(self, staged_events, staged_results):
        for topic, payload in staged_events:
            await publish_event(topic, payload)
        for result in staged_results:
            order_payload = result.get("order") or {}
            trade_payload = result.get("trade") or {}
            if order_payload:
                await self._record_journal_order(PaperOrder.model_validate(order_payload))
            if trade_payload:
                await self._record_journal_trade(PaperTrade.model_validate(trade_payload))

    async def process_tick(self, tick: Dict[str, Any]) -> None:
        instrument_token = int(tick.get("instrument_token") or 0)
        if instrument_token <= 0:
            return
        pending_orders = await asyncio.to_thread(self.repository.list_pending_orders_for_instrument, instrument_token)
        for order in pending_orders:
            request = self._request_from_paper_order(order)
            order = await self._persist_stop_limit_trigger_state(order=order, request=request, market_snapshot=tick)
            if not self._order_should_trigger(order, request=request, market_snapshot=tick):
                continue
            async with self._account_lock(order.account_scope):
                if order.status == PaperOrderStatus.PARTIALLY_FILLED.value:
                    # Another tick or cancellation may have settled this
                    # remainder while this tick waited for the account lock.
                    current = await asyncio.to_thread(self.repository.get_order, order.account_scope, order.order_id)
                    if not current or current.status != order.status or current.filled_quantity != order.filled_quantity:
                        continue
                account = await self.ensure_account(order.account_scope)
                existing_position = await asyncio.to_thread(self.repository.get_position, order.account_scope, order.instrument_token, order.product)
                instrument = await asyncio.to_thread(self.instruments_repository.get_instrument_by_exchange_symbol, order.exchange, order.tradingsymbol or "")
                if not instrument:
                    continue
                fill_price = self._fill_price(order, market_snapshot=tick, fallback=Decimal(str(tick.get("last_price") or 0)), account=account)
                await self._fill_order_progressively(order=order, account=account, request=request, instrument=instrument, fill_price=fill_price, existing_position=existing_position)

        positions = await asyncio.to_thread(self.repository.list_open_positions_for_instrument, instrument_token)
        for position in positions:
            async with self._account_lock(position.account_scope):
                await self._mark_to_market(position, tick)

    async def cancel_order(self, *, account_scope: str, paper_order_id: str) -> Dict[str, Any]:
        """Cancel a paper order's unexecuted remainder (the paper cancel boundary).

        A paper order that is ``open`` or ``partially_filled`` still has a
        remainder that is not the book's: cancelling it makes the order terminal
        WITHOUT touching the quantity that already filled. A ``filled`` order has
        nothing to cancel, and an already-terminal order returns its own status
        unchanged, so a repeated cancel is safe (the caller still verifies the
        terminal state from its own durable read rather than from this answer).

        Returns the platform's own words - ``status`` plus the order payload - and
        never fabricates a fill, a rejection or a zero remainder.
        """
        async with self._account_lock(account_scope):
            order = await asyncio.to_thread(
                self.repository.get_order, account_scope, str(paper_order_id)
            )
            if order is None:
                return {
                    "mode": "paper",
                    "status": "unknown",
                    "reason": "paper_order_unknown",
                    "order_id": str(paper_order_id),
                }
            current = str(order.status or "")
            terminal = {
                PaperOrderStatus.FILLED.value,
                PaperOrderStatus.CANCELLED.value,
                PaperOrderStatus.REJECTED.value,
                PaperOrderStatus.EXPIRED.value,
            }
            if current in terminal:
                return {
                    "mode": "paper",
                    "status": current,
                    "order": order.model_dump(mode="json"),
                }
            progress = await self._cancel_fill_remainder(
                account_scope=account_scope, paper_order_id=str(paper_order_id)
            )
            filled = (
                int(progress["filled_quantity"]) if progress else int(order.filled_quantity or 0)
            )
            cancelled = order.model_copy(
                update={
                    "status": PaperOrderStatus.CANCELLED,
                    "filled_quantity": filled,
                    "pending_quantity": 0,
                    "completed_at": _utcnow(),
                    "updated_at": _utcnow(),
                }
            )
            cancelled = await asyncio.to_thread(self.repository.update_order, cancelled)
            await publish_event(
                "paper.orders.events",
                paper_order_event_payload(event_type="cancelled", order=cancelled),
            )
            return {
                "mode": "paper",
                "status": PaperOrderStatus.CANCELLED.value,
                "order": cancelled.model_dump(mode="json"),
                "progress": progress,
            }

    async def _cancel_fill_remainder(
        self, *, account_scope: str, paper_order_id: str
    ) -> Optional[Dict[str, Any]]:
        """Mark the order's progress row cancelled with a ZERO remainder.

        ``None`` means the order never had a progress row, which is the
        pre-G12 instant-fill shape: the order row alone already says everything.
        """
        store = self._fill_progress_store()
        progress = await asyncio.to_thread(
            store.cancel, account_scope=str(account_scope), paper_order_id=str(paper_order_id)
        )
        if progress is None:
            return None
        return {
            "paper_order_id": progress.paper_order_id,
            "filled_quantity": int(progress.filled_quantity),
            "remaining_quantity": int(progress.remaining_quantity),
            "status": str(progress.status),
        }

    def _fill_progress_store(self) -> Any:
        """The service's fill-progress store, bound to ITS repository's database."""
        from backend.paper_runtime.partial_fills import PaperFillProgressStore

        store = getattr(self, "_fill_progress", None)
        if store is None:
            store = PaperFillProgressStore(
                session_factory=getattr(self.repository, "session_factory", None)
            )
            self._fill_progress = store
        return store

    async def list_orders(self, account_scope: str, *, strategy_tag: str | None = None, algo_instance_id: str | None = None, limit: int = 200) -> List[PaperOrder]:
        orders = await asyncio.to_thread(self.repository.list_orders, account_scope, limit=limit)
        return [order for order in orders if self._matches_attribution(order.metadata, strategy_tag=strategy_tag, algo_instance_id=algo_instance_id)]

    async def list_trades(self, account_scope: str, *, strategy_tag: str | None = None, algo_instance_id: str | None = None, limit: int = 500) -> List[PaperTrade]:
        trades = await asyncio.to_thread(self.repository.list_trades, account_scope, limit=limit)
        return [trade for trade in trades if self._matches_attribution(trade.metadata, strategy_tag=strategy_tag, algo_instance_id=algo_instance_id)]

    async def list_positions(self, account_scope: str, *, only_open: bool = False) -> List[PaperPosition]:
        return await asyncio.to_thread(self.repository.list_positions, account_scope, only_open=only_open)

    async def get_strategy_summary(self, account_scope: str) -> Dict[str, Any]:
        account = await self.ensure_account(account_scope)
        positions = await self.list_positions(account_scope, only_open=False)
        orders = await asyncio.to_thread(self.repository.list_orders, account_scope, limit=1000)
        trades = await asyncio.to_thread(self.repository.list_trades, account_scope, limit=2000)

        open_positions = [position for position in positions if int(position.net_quantity) != 0]
        strategy_groups: Dict[str, Dict[str, Any]] = {}

        def ensure_group(strategy_id: str, *, fallback_label: str = "Manual strategy") -> Dict[str, Any]:
            group = strategy_groups.get(strategy_id)
            if group is None:
                group = {
                    "strategy_id": strategy_id,
                    "strategy_run_id": strategy_id,
                    "display_name": fallback_label,
                    "mode": "paper",
                    "strategy_tag": None,
                    "algo_instance_id": None,
                    "status": "closed",
                    "is_open": False,
                    "leg_count": 0,
                    "open_leg_count": 0,
                    "net_quantity": 0,
                    "unrealized_pnl": 0.0,
                    "realized_pnl": 0.0,
                    "margin_in_use": 0.0,
                    "last_updated_at": None,
                    "last_event_at": None,
                    "summary_fields": [],
                    "capabilities": {
                        "can_edit_risk": False,
                        "edit_risk_reason": "No editable risk controls available",
                        "can_exit_strategy": False,
                        "exit_reason": "Strategy-level exit requires a monitored paper strategy id",
                    },
                    "positions": [],
                    "orders": [],
                    "trades": [],
                    "timeline": [],
                }
                strategy_groups[strategy_id] = group
            return group

        for position in positions:
            metadata = await self._strategy_group_metadata_for_position(position, orders=orders, trades=trades)
            strategy_id = str(metadata.get("_group_strategy_id") or self._strategy_identity(metadata) or f"manual:{position.instrument_token}:{position.product}")
            tag = str(metadata.get("strategy_tag") or "")
            display_name = str(metadata.get("_group_display_name") or (tag.replace("_", " ").title() if tag else (position.tradingsymbol or strategy_id)))
            group = ensure_group(strategy_id, fallback_label=display_name)
            group["strategy_run_id"] = group.get("strategy_run_id") or strategy_id
            group["strategy_tag"] = group["strategy_tag"] or (tag or None)
            group["algo_instance_id"] = group["algo_instance_id"] or metadata.get("algo_instance_id")
            group["capabilities"] = self._merge_group_capabilities(group["capabilities"], metadata)
            group["leg_count"] += 1
            if int(position.net_quantity) != 0:
                group["open_leg_count"] += 1
                group["status"] = "open"
                group["is_open"] = True
            group["net_quantity"] += int(position.net_quantity)
            group["unrealized_pnl"] += float(position.unrealized_pnl)
            group["realized_pnl"] += float(position.realized_pnl)
            group["margin_in_use"] += float(metadata.get("margin_in_use") or 0)
            updated_at = position.updated_at.isoformat() if position.updated_at else None
            if updated_at and (group["last_updated_at"] is None or updated_at > group["last_updated_at"]):
                group["last_updated_at"] = updated_at
            if updated_at and (group["last_event_at"] is None or updated_at > group["last_event_at"]):
                group["last_event_at"] = updated_at
            group["positions"].append(
                {
                    "instrument_token": position.instrument_token,
                    "tradingsymbol": position.tradingsymbol,
                    "product": position.product,
                    "exchange": position.exchange,
                    "net_quantity": int(position.net_quantity),
                    "average_price": float(position.average_price),
                    "last_price": float(metadata.get("last_price") or 0),
                    "unrealized_pnl": float(position.unrealized_pnl),
                    "realized_pnl": float(position.realized_pnl),
                    "side": "LONG" if int(position.net_quantity) > 0 else ("SHORT" if int(position.net_quantity) < 0 else "FLAT"),
                    "metadata": metadata,
                }
            )
            group["timeline"].append(
                {
                    "kind": "position_mark",
                    "timestamp": updated_at,
                    "label": f"{position.tradingsymbol or position.instrument_token} mark updated",
                }
            )

        for order in orders:
            metadata = dict(order.metadata or {})
            strategy_id = str(
                metadata.get("strategy_run_id")
                or metadata.get("option_strategy_id")
                or metadata.get("strategy_id")
                or metadata.get("algo_instance_id")
                or f"manual:{order.instrument_token}:{order.product}"
            )
            tag = str(metadata.get("strategy_tag") or "")
            display_name = tag.replace("_", " ").title() if tag else (order.tradingsymbol or strategy_id)
            group = ensure_group(strategy_id, fallback_label=display_name)
            group["strategy_run_id"] = group.get("strategy_run_id") or strategy_id
            group["strategy_tag"] = group["strategy_tag"] or (tag or None)
            group["algo_instance_id"] = group["algo_instance_id"] or metadata.get("algo_instance_id")
            group["orders"].append(
                {
                    "order_id": order.order_id,
                    "tradingsymbol": order.tradingsymbol,
                    "transaction_type": str(order.transaction_type),
                    "quantity": int(order.quantity),
                    "status": str(order.status),
                    "average_price": float(order.average_price) if order.average_price is not None else None,
                    "placed_at": order.placed_at.isoformat() if order.placed_at else None,
                    "metadata": metadata,
                }
            )
            placed_at = order.placed_at.isoformat() if order.placed_at else None
            if placed_at and (group["last_event_at"] is None or placed_at > group["last_event_at"]):
                group["last_event_at"] = placed_at
            group["timeline"].append(
                {
                    "kind": "order",
                    "timestamp": placed_at,
                    "label": f"{order.transaction_type} {order.tradingsymbol or order.instrument_token} {order.status}",
                }
            )

        for trade in trades:
            metadata = dict(trade.metadata or {})
            strategy_id = str(
                metadata.get("strategy_run_id")
                or metadata.get("option_strategy_id")
                or metadata.get("strategy_id")
                or metadata.get("algo_instance_id")
                or f"manual:{trade.instrument_token}"
            )
            tag = str(metadata.get("strategy_tag") or "")
            display_name = tag.replace("_", " ").title() if tag else strategy_id
            group = ensure_group(strategy_id, fallback_label=display_name)
            group["strategy_run_id"] = group.get("strategy_run_id") or strategy_id
            group["strategy_tag"] = group["strategy_tag"] or (tag or None)
            group["algo_instance_id"] = group["algo_instance_id"] or metadata.get("algo_instance_id")
            group["trades"].append(
                {
                    "trade_id": trade.trade_id,
                    "order_id": trade.order_id,
                    "instrument_token": trade.instrument_token,
                    "transaction_type": str(trade.transaction_type),
                    "quantity": int(trade.quantity),
                    "price": float(trade.price),
                    "trade_timestamp": trade.trade_timestamp.isoformat() if trade.trade_timestamp else None,
                    "metadata": metadata,
                }
            )
            trade_timestamp = trade.trade_timestamp.isoformat() if trade.trade_timestamp else None
            if trade_timestamp and (group["last_event_at"] is None or trade_timestamp > group["last_event_at"]):
                group["last_event_at"] = trade_timestamp
            group["timeline"].append(
                {
                    "kind": "trade",
                    "timestamp": trade_timestamp,
                    "label": f"{trade.transaction_type} fill {trade.quantity} @ {float(trade.price):.2f}",
                }
            )

        for group in strategy_groups.values():
            if not group["is_open"]:
                group["status"] = "closed"

        grouped = sorted(
            strategy_groups.values(),
            key=lambda item: (not item["is_open"], -(len(item["timeline"]) or 0), item["last_event_at"] or ""),
        )

        return {
            "account": {
                "account_scope": account.account_scope,
                "currency": account.currency,
                "starting_balance": float(account.starting_balance),
                "available_funds": float(account.available_funds),
                "blocked_funds": float(account.blocked_funds),
                "realized_pnl": float(account.realized_pnl),
                "unrealized_pnl": float(sum(Decimal(position.unrealized_pnl) for position in open_positions)),
                "open_position_count": len(open_positions),
            },
            "strategies": grouped,
        }

    async def get_strategy_run_settlement_readonly(
        self, account_scope: str, strategy_run_id: str
    ) -> Optional[Dict[str, Any]]:
        """Read-only settlement evidence for a strategy run.

        Unlike :meth:`get_strategy_run_pnl` this **does not call
        ``ensure_account``** — reconciliation must not create account state. It
        returns the durable run state plus the attributed order/pending-order
        counts needed to distinguish confirmed-empty from unknown exposure and
        settled from outstanding work. Returns ``None`` only for a blank run id.
        """
        normalized_strategy_run_id = str(strategy_run_id or "").strip()
        if not normalized_strategy_run_id:
            return None
        run_state = await asyncio.to_thread(
            self.run_state_service.get_run_state, account_scope, normalized_strategy_run_id
        )
        # Authoritative strategy-attributed order query (not a capped account-wide
        # scan); ``coverage_complete`` is False when the result was truncated.
        orders, coverage_complete = await asyncio.to_thread(
            self.repository.list_orders_for_strategy,
            account_scope,
            normalized_strategy_run_id,
            limit=5000,
        )
        pending_statuses = {
            PaperOrderStatus.PENDING.value,
            PaperOrderStatus.OPEN.value,
            PaperOrderStatus.PARTIALLY_FILLED.value,
        }
        pending = [
            order
            for order in orders
            if str(getattr(order.status, "value", order.status)) in pending_statuses
        ]
        return {
            "account_scope": account_scope,
            "strategy_run_id": normalized_strategy_run_id,
            "run_state": run_state,
            "order_count": len(orders),
            "pending_order_count": len(pending),
            "coverage_complete": bool(coverage_complete),
        }

    async def get_strategy_run_pnl(self, account_scope: str, strategy_run_id: str) -> Dict[str, Any] | None:
        normalized_strategy_run_id = str(strategy_run_id or "").strip()
        if not normalized_strategy_run_id:
            raise ValueError("strategy_run_id is required")
        account = await self.ensure_account(account_scope)
        strategy = await asyncio.to_thread(self.run_state_service.get_run_state, account_scope, normalized_strategy_run_id)
        if strategy is None:
            summary = await self.get_strategy_summary(account_scope)
            for legacy in summary.get("strategies", []):
                if str(legacy.get("strategy_run_id") or legacy.get("strategy_id") or "") == normalized_strategy_run_id:
                    return {
                        "currency": summary.get("account", {}).get("currency") or "INR",
                        "account_scope": summary.get("account", {}).get("account_scope") or account_scope,
                        "strategy": legacy,
                    }
            return None
        return {
            "currency": account.currency,
            "account_scope": account.account_scope,
            "strategy": strategy,
        }

    async def exit_strategy(self, *, account_scope: str, strategy_id: str) -> Dict[str, Any]:
        normalized_strategy_id = str(strategy_id or "").strip()
        if not normalized_strategy_id:
            raise ValueError("strategy_id is required")
        if normalized_strategy_id.startswith("manual:"):
            return {
                "mode": "paper",
                "status": "blocked",
                "strategy_id": normalized_strategy_id,
                "results": [],
                "message": "Strategy-level exit is unavailable for manual paper activity",
            }
        if normalized_strategy_id.startswith("unsupported:"):
            return {
                "mode": "paper",
                "status": "blocked",
                "strategy_id": normalized_strategy_id,
                "results": [],
                "message": "Strategy-level exit is disabled because the open position attribution is ambiguous",
            }

        run_state = await asyncio.to_thread(self.run_state_service.get_run_state, account_scope, normalized_strategy_id)
        linked_positions = [
            position
            for position in list((run_state or {}).get("positions") or [])
            if _to_int(position.get("net_quantity")) != 0
        ]
        open_positions = await self.list_positions(account_scope, only_open=True)
        orders = await asyncio.to_thread(self.repository.list_orders, account_scope, limit=1000)
        trades = await asyncio.to_thread(self.repository.list_trades, account_scope, limit=2000)
        legacy_positions = []
        for position in open_positions:
            metadata = await self._strategy_group_metadata_for_position(position, orders=orders, trades=trades)
            if str(metadata.get("_group_strategy_id") or self._strategy_identity(metadata) or "") == normalized_strategy_id:
                legacy_positions.append(position)
        if not linked_positions and not legacy_positions:
            return {"mode": "paper", "status": "noop", "strategy_id": normalized_strategy_id, "results": [], "message": "No open paper positions found for strategy"}

        if run_state and run_state.get("is_stale"):
            return {
                "mode": "paper",
                "status": "blocked",
                "strategy_id": normalized_strategy_id,
                "results": [],
                "message": "Strategy-level exit is blocked because the paper run exposure no longer reconciles cleanly with account-level positions",
                "stale_reasons": list(run_state.get("stale_reasons") or []),
            }

        lot_ambiguity_reasons = await self._resolve_strategy_exit_lot_ambiguity(
            account_scope=account_scope,
            strategy_id=normalized_strategy_id,
            linked_positions=linked_positions,
        )
        if lot_ambiguity_reasons:
            return {
                "mode": "paper",
                "status": "blocked",
                "strategy_id": normalized_strategy_id,
                "results": [],
                "message": "Strategy-level exit is blocked because open lots cannot be safely attributed for this strategy",
                "stale_reasons": lot_ambiguity_reasons,
            }

        exit_position_map: Dict[Tuple[int, str], Dict[str, Any]] = {
            (int(position.get("instrument_token") or 0), str(position.get("product") or "")): dict(position)
            for position in linked_positions
        }
        for legacy_position in legacy_positions:
            key = (int(legacy_position.instrument_token), str(legacy_position.product))
            current = exit_position_map.get(key)
            legacy_qty = abs(int(legacy_position.net_quantity))
            current_qty = abs(_to_int((current or {}).get("net_quantity")))
            lots = await asyncio.to_thread(
                self.repository.list_open_position_lots,
                account_scope,
                instrument_token=legacy_position.instrument_token,
                product=legacy_position.product,
            )
            lot_identities = {self._strategy_identity(dict(lot.metadata or {})) for lot in lots if self._strategy_identity(dict(lot.metadata or {}))}
            legacy_override_safe = bool(lots) and lot_identities == {normalized_strategy_id}
            if current is None or (legacy_override_safe and legacy_qty > current_qty):
                exit_position_map[key] = {
                    "instrument_token": legacy_position.instrument_token,
                    "exchange": legacy_position.exchange,
                    "tradingsymbol": legacy_position.tradingsymbol,
                    "product": legacy_position.product,
                    "net_quantity": int(legacy_position.net_quantity),
                }
        # Short legs first: buy back the shorts before the long hedges are sold.
        linked_positions = sorted(
            (position for position in exit_position_map.values() if _to_int(position.get("net_quantity")) != 0),
            key=lambda position: _to_int(position.get("net_quantity")) > 0,
        )
        if not linked_positions:
            return {"mode": "paper", "status": "noop", "strategy_id": normalized_strategy_id, "results": [], "message": "No open paper positions found for strategy"}

        exit_orders = []
        run_state_payload = dict(run_state or {})
        algo_instance_id = run_state_payload.get("algo_instance_id")
        strategy_tag = run_state_payload.get("strategy_tag")
        for position in linked_positions:
            side = "BUY" if _to_int(position.get("net_quantity")) < 0 else "SELL"
            exit_orders.append(
                {
                        "exchange": position.get("exchange"),
                        "tradingsymbol": position.get("tradingsymbol"),
                        "product": position.get("product"),
                        "transaction_type": side,
                        "order_type": "MARKET",
                        "quantity": abs(_to_int(position.get("net_quantity"))),
                        "metadata": {
                            "strategy_run_id": normalized_strategy_id,
                            "option_strategy_id": normalized_strategy_id,
                            "algo_instance_id": algo_instance_id,
                            "strategy_tag": strategy_tag,
                            "exit_for": normalized_strategy_id,
                    },
                }
            )

        result = await self.place_basket(
            account_scope=account_scope,
            basket_payload={"orders": exit_orders, "all_or_none": True},
            attribution={
                "source": "paper-page-exit",
                "strategy_tag": strategy_tag,
                "strategy_run_id": normalized_strategy_id,
                "option_strategy_id": normalized_strategy_id,
                "algo_instance_id": algo_instance_id,
                "notes": f"exit-strategy:{normalized_strategy_id}",
            },
        )
        result["strategy_id"] = normalized_strategy_id
        return result

    async def get_account_summary(self, account_scope: str) -> Dict[str, Any]:
        account = await self.ensure_account(account_scope)
        positions = await self.list_positions(account_scope, only_open=True)
        unrealized = sum((Decimal(position.unrealized_pnl) for position in positions), Decimal("0"))
        return {
            "account_scope": account.account_scope,
            "currency": account.currency,
            "starting_balance": float(account.starting_balance),
            "available_funds": float(account.available_funds),
            "blocked_funds": float(account.blocked_funds),
            "realized_pnl": float(account.realized_pnl),
            "unrealized_pnl": float(unrealized),
            "open_position_count": len(positions),
        }

    async def reset_account(self, account_scope: str, *, starting_balance: Decimal | None = None) -> Dict[str, Any]:
        balance = Decimal(str(starting_balance if starting_balance is not None else self.default_starting_balance))
        now = _utcnow()
        await asyncio.to_thread(self.repository.clear_account_scope, account_scope)
        account = await asyncio.to_thread(
            self.repository.upsert_account,
            PaperAccount(
                account_scope=account_scope,
                starting_balance=balance,
                available_funds=balance,
                blocked_funds=Decimal("0"),
                realized_pnl=Decimal("0"),
                metadata={"reset_at": now.isoformat()},
                created_at=now,
                updated_at=now,
            ),
        )
        return {"account": account.model_dump(mode="json")}

    async def set_practice_cash(self, account_scope: str, *, amount: Decimal) -> Dict[str, Any]:
        """Set the paper cash to ``amount`` only while the account holds nothing.

        Unlike :meth:`reset_account` this keeps orders, trades and the ledger. With an open
        position or open order the balance is left alone and ``changed`` is False.
        """
        amount = Decimal(str(amount))
        if amount <= 0:
            raise ValueError("Practice money must be more than zero")
        async with self._account_lock(account_scope):
            account = await self.ensure_account(account_scope)
            positions = await self.list_positions(account_scope, only_open=True)
            orders = await asyncio.to_thread(self.repository.list_orders, account_scope, limit=1000)
            live_states = {PaperOrderStatus.PENDING.value, PaperOrderStatus.OPEN.value, PaperOrderStatus.PARTIALLY_FILLED.value}
            open_orders = [order for order in orders if str(getattr(order.status, "value", order.status)) in live_states]
            changed = not positions and not open_orders
            if changed:
                delta = amount - Decimal(account.available_funds)

                def apply() -> PaperAccount:
                    with self.repository.unit_of_work() as uow:
                        updated = uow.upsert_account(
                            account.model_copy(
                                update={
                                    "starting_balance": amount,
                                    "available_funds": amount,
                                    "blocked_funds": Decimal("0"),
                                    "realized_pnl": Decimal("0"),
                                    "updated_at": _utcnow(),
                                }
                            )
                        )
                        if delta != 0:
                            uow.append_fund_ledger_entry(
                                PaperFundLedgerEntry(
                                    account_scope=account_scope,
                                    entry_type=FundLedgerEntryType.CREDIT if delta > 0 else FundLedgerEntryType.DEBIT,
                                    amount=abs(delta),
                                    balance_after=updated.available_funds,
                                    reference_type="practice_money",
                                    reference_id=account_scope,
                                    notes="practice money set from the ready-made options page",
                                )
                            )
                        return updated

                account = await asyncio.to_thread(apply)
        return {
            "changed": changed,
            "account_scope": account.account_scope,
            "available_funds": float(account.available_funds),
            "blocked_funds": float(account.blocked_funds),
        }

    async def active_market_tokens(self) -> List[int]:
        return await asyncio.to_thread(self.repository.list_active_market_tokens)

    def _merged_attribution(self, attribution: Dict[str, Any], *metadata_sources: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = dict(attribution or {})
        for metadata in metadata_sources:
            if not metadata:
                continue
            for key in ("journal_run_id", "journal_ref", "strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag"):
                if key not in merged or merged.get(key) in (None, ""):
                    value = metadata.get(key)
                    if value not in (None, ""):
                        merged[key] = value
        return merged

    def _resolve_journal_run_id(self, attribution: Optional[Dict[str, Any]]) -> Optional[str]:
        if self.journal_service is None:
            return None
        payload = dict(attribution or {})
        try:
            resolved = self.journal_service.resolve_run_id(
                journal_run_id=payload.get("journal_run_id"),
                journal_ref=payload.get("journal_ref"),
            )
            if resolved:
                return resolved
            if str(payload.get("execution_mode") or "").strip().lower() == "paper" and str(payload.get("strategy_run_id") or "").strip():
                return self.journal_service.ensure_paper_strategy_run(attribution=payload)
            return None
        except Exception:
            return None

    async def _record_journal_order(self, order: PaperOrder) -> None:
        run_id = self._resolve_journal_run_id(order.metadata)
        if not run_id or self.journal_service is None:
            return
        await asyncio.to_thread(self.journal_service.record_paper_order, run_id=run_id, order_id=order.order_id)

    async def _record_journal_trade(self, trade: PaperTrade) -> None:
        run_id = self._resolve_journal_run_id(trade.metadata)
        if not run_id or self.journal_service is None:
            return
        metadata = dict(trade.metadata or {})
        estimated_charges = Decimal(str(metadata.get("estimated_charges") or "0"))
        cost_contract = metadata.get("cost_contract") if isinstance(metadata.get("cost_contract"), dict) else {}
        taxes_amount = Decimal(str(cost_contract.get("total_taxes") or "0"))
        total_charges = Decimal(str(cost_contract.get("total_charges") or estimated_charges))
        fees_amount = total_charges - taxes_amount
        gross_cash_flow = signed_cash_flow(
            side=str(trade.transaction_type),
            price=Decimal(trade.price),
            quantity=int(trade.quantity),
        )
        await asyncio.to_thread(
            self.journal_service.record_paper_trade,
            run_id=run_id,
            trade_id=trade.trade_id,
            order_id=trade.order_id,
            trade_timestamp=trade.trade_timestamp,
            side=str(trade.transaction_type),
            quantity=int(trade.quantity),
            price=trade.price,
            gross_cash_flow=gross_cash_flow,
            fees_amount=fees_amount,
            taxes_amount=taxes_amount,
            slippage_amount=Decimal("0"),
            payload=metadata,
        )

    async def _market_snapshot(
        self,
        instrument_token: int,
        *,
        exchange: Optional[str] = None,
        tradingsymbol: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self.market_data_runtime is not None:
            tick = await self.market_data_runtime.get_tick(instrument_token)
            if tick:
                return {**dict(tick), "price_source": "tick"}
            last_price = await self.market_data_runtime.get_last_price(instrument_token)
            if last_price is not None:
                return {"last_price": last_price, "price_source": "cached_last_price"}
        # No live tick and no cached last price (or no runtime at all): fall back
        # to a fresh broker LTP so a hosted paper MARKET order can still price,
        # exactly as the worker/SDK quotes route does when its tick lookup misses.
        fallback_price = await self._broker_ltp_price(exchange=exchange, tradingsymbol=tradingsymbol)
        if fallback_price is not None:
            return {"last_price": fallback_price, "price_source": "broker_ltp"}
        return {}

    async def _broker_ltp_price(self, *, exchange: Optional[str], tradingsymbol: Optional[str]) -> Optional[float]:
        """Bounded broker-LTP fallback; any error/timeout behaves as "no price"."""
        if self.ltp_fallback is None:
            return None
        market = str(exchange or "").strip()
        symbol = str(tradingsymbol or "").strip()
        if not market or not symbol:
            return None
        try:
            price = await asyncio.wait_for(
                self.ltp_fallback(market, symbol),
                timeout=LTP_FALLBACK_TIMEOUT_SECONDS,
            )
        except Exception:
            return None
        if price is None:
            return None
        try:
            value = float(price)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _reference_price_source(self, *, request: Dict[str, Any], instrument: Dict[str, Any], market_snapshot: Dict[str, Any]) -> str:
        """Which branch :meth:`_reference_price` priced from (for order metadata)."""
        order_type = str(request["order_type"]).upper()
        if order_type in {"LIMIT", "SL"} and request.get("price") is not None:
            return "limit_price"
        if order_type == "SL-M" and request.get("trigger_price") is not None:
            return "trigger_price"
        if market_snapshot.get("last_price") is not None:
            return str(market_snapshot.get("price_source") or "tick")
        if instrument.get("last_price") is not None:
            return "instrument_last_price"
        return "unavailable"

    def _reference_price(self, *, request: Dict[str, Any], instrument: Dict[str, Any], market_snapshot: Dict[str, Any]) -> Decimal:
        if str(request["order_type"]).upper() in {"LIMIT", "SL"} and request.get("price") is not None:
            return Decimal(str(request["price"]))
        if str(request["order_type"]).upper() == "SL-M" and request.get("trigger_price") is not None:
            return Decimal(str(request["trigger_price"]))
        if market_snapshot.get("last_price") is not None:
            return Decimal(str(market_snapshot["last_price"]))
        if instrument.get("last_price") is not None:
            return Decimal(str(instrument["last_price"]))
        return Decimal("0")

    def _position_margin(self, position: PaperPosition | None, *, instrument_type: Any, reference_price: Decimal) -> Decimal:
        if position is None or int(position.net_quantity) == 0:
            return Decimal("0")
        side = "BUY" if int(position.net_quantity) > 0 else "SELL"
        return self.margin_engine.required_margin(
            side=side,
            product=position.product,
            quantity=abs(int(position.net_quantity)),
            reference_price=reference_price if reference_price > 0 else Decimal(position.average_price or 0),
            instrument_type=str(instrument_type or position.metadata.get("instrument_type") or ""),
        )

    def _position_margin_in_use(self, position: PaperPosition | None, *, instrument_type: Any, reference_price: Decimal) -> Decimal:
        if position is None or int(position.net_quantity) == 0:
            return Decimal("0")
        metadata = dict(position.metadata or {})
        raw_margin = metadata.get("margin_in_use")
        if raw_margin not in (None, ""):
            try:
                parsed = Decimal(str(raw_margin))
                if parsed >= 0:
                    return parsed
            except Exception:
                pass
        return self._position_margin(position, instrument_type=instrument_type, reference_price=reference_price)

    def _system_kite_for_option_margin(self) -> Any | None:
        session_factory = getattr(self.repository, "session_factory", None)
        return system_kite_client(session_factory) if session_factory else None

    def _option_margin(self, uow, existing, position, price, *, requote=True) -> PaperOptionMargin:
        def current_margin(other):
            return self._position_margin_in_use(other, instrument_type=None, reference_price=Decimal(other.average_price))

        if requote:
            open_positions = uow.list_positions(position.account_scope, only_open=True)
            margin = quote_option_book(
                kite_client=self.option_margin_kite, open_positions=open_positions,
                replacement=position, current_margin=current_margin,
            )
            if margin is not None:
                return margin
        instrument_type = position.metadata["instrument_type"]
        estimated = self._position_margin(position, instrument_type=instrument_type, reference_price=price)
        old_margin = self._position_margin_in_use(existing, instrument_type=instrument_type, reference_price=price)
        return PaperOptionMargin("estimate", estimated - old_margin, {PaperOptionMargin.key(position): estimated})

    def _apply_fill_to_position(self, *, account_scope: str, position: PaperPosition | None, request: Dict[str, Any], fill_price: Decimal, instrument: Dict[str, Any]) -> PaperPosition:
        side = 1 if str(request["transaction_type"]).upper() == "BUY" else -1
        qty = int(request["quantity"])
        existing_qty = int(position.net_quantity) if position is not None else 0
        avg_price = Decimal(position.average_price) if position is not None else Decimal("0")
        realized_pnl = Decimal(position.realized_pnl) if position is not None else Decimal("0")
        buy_qty = int(position.buy_quantity) if position is not None else 0
        sell_qty = int(position.sell_quantity) if position is not None else 0
        buy_value = Decimal(position.buy_value) if position is not None else Decimal("0")
        sell_value = Decimal(position.sell_value) if position is not None else Decimal("0")

        if side > 0:
            buy_qty += qty
            buy_value += fill_price * Decimal(qty)
        else:
            sell_qty += qty
            sell_value += fill_price * Decimal(qty)

        if existing_qty == 0 or (existing_qty > 0 and side > 0) or (existing_qty < 0 and side < 0):
            new_qty = existing_qty + (side * qty)
            weighted_base_qty = abs(existing_qty)
            new_avg = fill_price if weighted_base_qty == 0 else ((avg_price * Decimal(weighted_base_qty)) + (fill_price * Decimal(qty))) / Decimal(abs(new_qty))
        else:
            closing_qty = min(abs(existing_qty), qty)
            if existing_qty > 0:
                realized_pnl += (fill_price - avg_price) * Decimal(closing_qty)
            else:
                realized_pnl += (avg_price - fill_price) * Decimal(closing_qty)
            remaining_qty = qty - closing_qty
            new_qty = existing_qty + (side * qty)
            if new_qty == 0:
                new_avg = Decimal("0")
            elif remaining_qty > 0 and ((new_qty > 0 and side > 0) or (new_qty < 0 and side < 0)):
                new_avg = fill_price
            else:
                new_avg = avg_price

        last_price = fill_price
        unrealized = Decimal("0")
        if new_qty > 0:
            unrealized = (last_price - new_avg) * Decimal(new_qty)
        elif new_qty < 0:
            unrealized = (new_avg - last_price) * Decimal(abs(new_qty))

        metadata = dict(position.metadata if position is not None else {})
        metadata["instrument_type"] = str(instrument.get("instrument_type") or "")
        metadata["last_price"] = str(last_price)

        return PaperPosition(
            account_scope=position.account_scope if position is not None else account_scope,
            instrument_token=int(instrument["instrument_token"]),
            product=request["product"],
            exchange=request["exchange"],
            tradingsymbol=request["tradingsymbol"],
            net_quantity=new_qty,
            average_price=new_avg,
            buy_quantity=buy_qty,
            sell_quantity=sell_qty,
            buy_value=buy_value,
            sell_value=sell_value,
            realized_pnl=realized_pnl,
            unrealized_pnl=unrealized,
            updated_at=_utcnow(),
            metadata=metadata,
        )


    async def _fill_order_progressively(
        self,
        *,
        order: PaperOrder,
        account: PaperAccount,
        request: Dict[str, Any],
        instrument: Dict[str, Any],
        fill_price: Decimal,
        existing_position: PaperPosition | None,
    ) -> Dict[str, Any]:
        """Fill the order, possibly across several tranches (G12).

        With a fill ratio below 1 an order fills part of its remainder per attempt
        and stays open, so the book moves the way a real one does: several
        ``paper_trades`` rows, an unexecuted remainder, and an order the executor
        must treat as in-flight rather than done.

        The accounting is not re-implemented here: each tranche goes through the
        existing full-fill path with the tranche's quantity, so position, margin,
        charges, ledger entries and lot attribution all behave exactly as before.
        Only the order row differs afterwards, because its status is what says
        there is more to do.
        """
        from backend.paper_runtime.partial_fills import next_tranche, partial_fill_ratio

        ratio = partial_fill_ratio()
        if (ratio >= 1.0 and not order.filled_quantity) or not order.account_scope:
            # 1.0 is the pre-existing behaviour: one instant, full fill.
            return await self._fill_order(
                order=order, account=account, request=request, instrument=instrument,
                fill_price=fill_price, existing_position=existing_position,
            )

        # Bind to the repository's session factory, not the ambient default: the
        # service's database is whatever its repository was built with, and a
        # store that reached for SessionLocal would write to a different one.
        store = self._fill_progress_store()
        progress = await asyncio.to_thread(
            store.start,
            account_scope=order.account_scope,
            paper_order_id=order.order_id,
            quantity=order.quantity,
        )
        if not progress.is_open or progress.filled_quantity != order.filled_quantity:
            raise RuntimeError("Inconsistent paper order fill progress")
        tranche = next_tranche(progress.remaining_quantity, ratio)
        result = await self._fill_order(
            order=order, account=account, request={**request, "quantity": tranche}, instrument=instrument,
            fill_price=fill_price, existing_position=existing_position,
        )
        if result["status"] in {"filled", "partially_filled"}:
            await asyncio.to_thread(
                store.record_fill,
                account_scope=order.account_scope,
                paper_order_id=order.order_id,
                filled_quantity=tranche,
                quantity=order.quantity,
            )
        return result

    @staticmethod
    def _fill_metadata(order: PaperOrder) -> Dict[str, Any]:
        # Release the reservation once. Equity option fees are repriced per fill below.
        if order.filled_quantity:
            return {**order.metadata, "reserved_margin": "0", "estimated_charges": "0", "cost_contract": {}}
        return dict(order.metadata)

    @staticmethod
    def _order_after_fill(order: PaperOrder, quantity: int, price: Decimal) -> PaperOrder:
        filled = order.filled_quantity + quantity
        remaining = order.quantity - filled
        average = ((order.average_price or Decimal("0")) * order.filled_quantity + price * quantity) / filled
        now = _utcnow()
        return order.model_copy(update={
            "status": PaperOrderStatus.PARTIALLY_FILLED if remaining else PaperOrderStatus.FILLED,
            "filled_quantity": filled, "pending_quantity": remaining, "average_price": average,
            "updated_at": now, "completed_at": None if remaining else now,
        })

    async def _fill_order(
        self,
        *,
        order: PaperOrder,
        account: PaperAccount,
        request: Dict[str, Any],
        instrument: Dict[str, Any],
        fill_price: Decimal,
        existing_position: PaperPosition | None,
    ) -> Dict[str, Any]:
        if str(instrument.get("instrument_type") or "").upper() in OPTION_TYPES:
            events = []

            def fill():
                with self.repository.unit_of_work() as uow:
                    current = uow.get_position(order.account_scope, order.instrument_token, order.product)
                    result, _ = self._fill_order_uow(
                        uow=uow, order=order, account=account, request=request, instrument=instrument,
                        fill_price=fill_price, existing_position=current, staged_events=events,
                    )
                    return result

            result = await asyncio.to_thread(fill)
            await self._publish_staged_results(events, [result])
            return result

        fill_metadata = self._fill_metadata(order)
        reserved_margin = Decimal(str(fill_metadata.get("reserved_margin") or "0"))
        old_margin = self._position_margin_in_use(existing_position, instrument_type=instrument.get("instrument_type"), reference_price=fill_price)
        new_position = self._apply_fill_to_position(account_scope=order.account_scope, position=existing_position, request=request, fill_price=fill_price, instrument=instrument)
        new_position = new_position.model_copy(update={"account_scope": order.account_scope})
        new_margin = self._position_margin(new_position, instrument_type=instrument.get("instrument_type"), reference_price=fill_price)
        margin_adjustment = new_margin - (old_margin + reserved_margin)
        charges = Decimal(str(fill_metadata.get("estimated_charges") or "0"))
        projected_available = Decimal(account.available_funds) - margin_adjustment - charges
        if projected_available < 0 and not self._reduces_risk(existing_position, new_position):
            rejected = order.model_copy(update={"status": PaperOrderStatus.REJECTED, "updated_at": _utcnow(), "metadata": {**order.metadata, "rejection_reason": "Insufficient funds for fill-time margin adjustment"}})
            rejected = await asyncio.to_thread(self.repository.update_order, rejected)
            await self._apply_account_delta(account, reserve_delta=-reserved_margin, reserve_entry=rejected.order_id)
            await publish_event("paper.orders.events", paper_order_event_payload(event_type="rejected", order=rejected))
            return {"mode": "paper", "status": "rejected", "reason": "Insufficient funds for fill-time margin adjustment", "order": rejected.model_dump(mode="json")}

        if margin_adjustment != 0:
            account = await self._apply_account_delta(account, reserve_delta=margin_adjustment, reserve_entry=order.order_id)
        account = await self._apply_cash_delta(account, delta=-charges, entry_type=FundLedgerEntryType.DEBIT, reference_id=order.order_id, notes="paper_trade_charges")

        realized_delta = Decimal(new_position.realized_pnl) - Decimal(existing_position.realized_pnl if existing_position is not None else 0)
        if realized_delta != 0:
            account = await self._apply_cash_delta(
                account,
                delta=realized_delta,
                entry_type=FundLedgerEntryType.CREDIT if realized_delta > 0 else FundLedgerEntryType.DEBIT,
                reference_id=order.order_id,
                notes="paper_realized_pnl",
            )
            account = account.model_copy(update={"realized_pnl": Decimal(account.realized_pnl) + realized_delta, "updated_at": _utcnow()})
            account = await asyncio.to_thread(self.repository.upsert_account, account)

        quantity = int(request["quantity"])
        completed = self._order_after_fill(order, quantity, fill_price)
        status = completed.status.value
        completed = await asyncio.to_thread(self.repository.update_order, completed)
        trade = await asyncio.to_thread(
            self.repository.insert_trade,
            PaperTrade(
                account_scope=order.account_scope,
                trade_id=f"PTRD-{uuid.uuid4().hex[:12].upper()}",
                order_id=order.order_id,
                instrument_token=order.instrument_token,
                transaction_type=order.transaction_type,
                quantity=quantity,
                price=fill_price,
                trade_timestamp=_utcnow(),
                metadata={
                    **fill_metadata,
                    "exchange": order.exchange,
                    "tradingsymbol": order.tradingsymbol,
                    "product": order.product,
                },
            ),
        )
        await self._record_journal_trade(trade)
        lot_side = self._paper_side_value(order.transaction_type)
        exit_strategy_id = str((order.metadata or {}).get("exit_for") or "").strip() or None
        if lot_side == PaperOrderSide.BUY.value:
            await asyncio.to_thread(
                self.repository.upsert_position_lot,
                PaperPositionLotAttribution(
                    account_scope=order.account_scope,
                    lot_id=f"PLOT-{uuid.uuid4().hex[:12].upper()}",
                    instrument_token=order.instrument_token,
                    product=order.product,
                    source_trade_id=trade.trade_id,
                    source_order_id=order.order_id,
                    open_quantity=quantity,
                    remaining_quantity=quantity,
                    entry_price=fill_price,
                    opened_at=trade.trade_timestamp,
                    metadata=dict(order.metadata or {}),
                ),
            )
        else:
            await self._consume_position_lots(
                account_scope=order.account_scope,
                instrument_token=order.instrument_token,
                product=order.product,
                quantity=quantity,
                preferred_strategy_id=exit_strategy_id,
                strict_preference=bool(exit_strategy_id),
            )
        new_position.metadata["margin_in_use"] = str(new_margin)
        new_position.metadata["last_price"] = str(fill_price)
        new_position.metadata.update(
            {
                key: value
                for key, value in dict(order.metadata or {}).items()
                if key in {"strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag", "journal_run_id", "journal_ref", "source", "notes"}
                and value not in (None, "")
            }
        )
        new_position = await asyncio.to_thread(self.repository.upsert_position, new_position)
        await publish_event("paper.orders.events", paper_order_event_payload(event_type=status, order=completed))
        await publish_event("paper.trades.events", paper_trade_event_payload(event_type="filled", trade=trade))
        await publish_event("paper.positions.events", paper_position_event_payload(event_type="updated", position=new_position))
        return {
            "mode": "paper",
            "status": status,
            "order": completed.model_dump(mode="json"),
            "trade": trade.model_dump(mode="json"),
            "position": new_position.model_dump(mode="json"),
        }

    async def _mark_to_market(self, position: PaperPosition, tick: Dict[str, Any]) -> None:
        last_price = Decimal(str(tick.get("last_price") or 0))
        if last_price <= 0:
            return
        average_price = Decimal(position.average_price)
        unrealized = Decimal("0")
        if int(position.net_quantity) > 0:
            unrealized = (last_price - average_price) * Decimal(int(position.net_quantity))
        elif int(position.net_quantity) < 0:
            unrealized = (average_price - last_price) * Decimal(abs(int(position.net_quantity)))
        updated = position.model_copy(update={"unrealized_pnl": unrealized, "updated_at": _utcnow(), "metadata": {**position.metadata, "last_price": str(last_price)}})
        updated = await asyncio.to_thread(self.repository.upsert_position, updated)
        await publish_event("paper.positions.events", paper_position_event_payload(event_type="mark_to_market", position=updated))

    def _place_order_locked_uow(
        self,
        *,
        uow: Any,
        account_scope: str,
        account: PaperAccount,
        request: Dict[str, Any],
        instrument: Dict[str, Any],
        market_snapshot: Dict[str, Any],
        attribution: Dict[str, Any],
        staged_events: List[Tuple[str, Dict[str, Any]]],
        defer_fill: bool = False,
    ) -> Tuple[Dict[str, Any], PaperAccount]:
        existing_position = uow.get_position(account_scope, int(instrument["instrument_token"]), request["product"])
        if not self._conversion_exit_allowed(account_scope, request, attribution, existing_position, uow=uow):
            return self._build_rejected_result(account_scope, request, attribution, reason="The strategy's share quantity changed"), account
        reference_price = self._reference_price(request=request, instrument=instrument, market_snapshot=market_snapshot)
        if reference_price <= 0:
            return self._build_rejected_result(account_scope, request, attribution, reason="No reference price available for paper execution"), account

        lot_size = int(instrument.get("lot_size") or 1)
        if lot_size > 1 and int(request["quantity"]) % lot_size != 0:
            return self._build_rejected_result(account_scope, request, attribution, reason=f"Quantity must be a multiple of lot size {lot_size}"), account

        hypothetical = self._apply_fill_to_position(account_scope=account_scope, position=existing_position, request=request, fill_price=reference_price, instrument=instrument)
        option_margin = None
        margin_metadata = {}
        if str(instrument.get("instrument_type") or "").upper() in OPTION_TYPES:
            option_margin = self._option_margin(uow, existing_position, hypothetical, reference_price)
            margin_metadata = {"margin_source": option_margin.source}
            incremental_margin = max(option_margin.delta, Decimal("0"))
        else:
            old_margin = self._position_margin(existing_position, instrument_type=instrument.get("instrument_type"), reference_price=reference_price)
            new_margin = self._position_margin(hypothetical, instrument_type=instrument.get("instrument_type"), reference_price=reference_price)
            incremental_margin = max(new_margin - old_margin, Decimal("0"))
        cost_contract = self.charges_calculator.estimate_contract(
            price=reference_price,
            side=request["transaction_type"],
            quantity=request["quantity"],
            instrument_type=instrument.get("instrument_type"),
            exchange=request["exchange"],
            product=request["product"],
        )
        estimated_charges = cost_contract.total_charges
        required_cash = incremental_margin + estimated_charges
        if account.available_funds < required_cash and not self._reduces_risk(existing_position, hypothetical):
            return self._build_rejected_result(account_scope, request, {**attribution, **margin_metadata}, reason="Insufficient paper funds or margin"), account

        order = PaperOrder(
            account_scope=account_scope,
            order_id=f"PAPER-{uuid.uuid4().hex[:12].upper()}",
            instrument_token=int(instrument["instrument_token"]),
            exchange=request["exchange"],
            tradingsymbol=request["tradingsymbol"],
            product=request["product"],
            transaction_type=str(request["transaction_type"]).lower(),
            order_type=str(request["order_type"]).replace("-", "_").lower(),
            quantity=request["quantity"],
            price=Decimal(str(request["price"])) if request.get("price") is not None else None,
            trigger_price=Decimal(str(request["trigger_price"])) if request.get("trigger_price") is not None else None,
            status=PaperOrderStatus.PENDING,
            metadata={
                **attribution,
                **margin_metadata,
                "reserved_margin": str(incremental_margin),
                "estimated_charges": str(estimated_charges),
                "cost_contract": cost_contract.journal_payload(),
                "instrument_type": str(instrument.get("instrument_type") or ""),
                "lot_size": lot_size,
                "price_source": self._reference_price_source(request=request, instrument=instrument, market_snapshot=market_snapshot),
            },
        )
        order = uow.insert_order(order)
        account = self._apply_account_delta_uow(uow, account, reserve_delta=incremental_margin, reserve_entry=order.order_id)
        staged_events.append(("paper.orders.events", paper_order_event_payload(event_type="accepted", order=order)))
        order = self._persist_stop_limit_trigger_state_uow(uow, order=order, request=request, market_snapshot=market_snapshot)

        if defer_fill or not self._should_fill_immediately(order, request=request, market_snapshot=market_snapshot):
            pending_order = order.model_copy(update={"status": PaperOrderStatus.OPEN, "updated_at": _utcnow()})
            pending_order = uow.update_order(pending_order)
            staged_events.append(("paper.orders.events", paper_order_event_payload(event_type="open", order=pending_order)))
            return {"mode": "paper", "status": "accepted", "order": pending_order.model_dump(mode="json")}, account

        fill_price = self._fill_price(order, market_snapshot=market_snapshot, fallback=reference_price, account=account)
        return self._fill_order_uow(
            uow=uow,
            order=order,
            account=account,
            request=request,
            instrument=instrument,
            fill_price=fill_price,
            existing_position=existing_position,
            staged_events=staged_events,
            option_margin=option_margin,
        )

    def _fill_order_uow(
        self,
        *,
        uow: Any,
        order: PaperOrder,
        account: PaperAccount,
        request: Dict[str, Any],
        instrument: Dict[str, Any],
        fill_price: Decimal,
        existing_position: PaperPosition | None,
        staged_events: List[Tuple[str, Dict[str, Any]]],
        option_margin: PaperOptionMargin | None = None,
    ) -> Tuple[Dict[str, Any], PaperAccount]:
        fill_metadata = self._fill_metadata(order)
        reserved_margin = Decimal(str(fill_metadata.get("reserved_margin") or "0"))
        new_position = self._apply_fill_to_position(account_scope=order.account_scope, position=existing_position, request=request, fill_price=fill_price, instrument=instrument)
        new_position = new_position.model_copy(update={"account_scope": order.account_scope})
        if str(instrument.get("instrument_type") or "").upper() in OPTION_TYPES:
            if order.exchange.upper() in {"NFO", "BFO"}:
                cost = self.charges_calculator.estimate_contract(
                    price=fill_price, quantity=request["quantity"], instrument_type=instrument["instrument_type"],
                    exchange=order.exchange, product=order.product, side=request["transaction_type"],
                    first_fill=not order.filled_quantity,
                )
                cost.raw["scope"] = "fill"
                fill_metadata.update(estimated_charges=str(cost.total_charges), cost_contract=cost.journal_payload())
            if option_margin is None or option_margin.source == "estimate":
                option_margin = self._option_margin(uow, existing_position, new_position, fill_price, requote=option_margin is None)
            margin_adjustment = option_margin.delta - reserved_margin
            new_margin = option_margin.by_position[PaperOptionMargin.key(new_position)]
            order = order.model_copy(update={"metadata": {**order.metadata, "margin_source": option_margin.source}})
            fill_metadata["margin_source"] = option_margin.source
        else:
            old_margin = self._position_margin_in_use(existing_position, instrument_type=instrument.get("instrument_type"), reference_price=fill_price)
            new_margin = self._position_margin(new_position, instrument_type=instrument.get("instrument_type"), reference_price=fill_price)
            margin_adjustment = new_margin - (old_margin + reserved_margin)
        charges = Decimal(str(fill_metadata.get("estimated_charges") or "0"))

        projected_available = Decimal(account.available_funds) - margin_adjustment - charges
        if projected_available < 0 and not self._reduces_risk(existing_position, new_position):
            reason = "Insufficient funds for fill-time margin adjustment"
            if option_margin is None:
                return self._build_rejected_result(order.account_scope, request, dict(order.metadata or {}), reason=reason), account
            rejected = uow.update_order(order.model_copy(update={
                "status": PaperOrderStatus.REJECTED, "updated_at": _utcnow(),
                "metadata": {**order.metadata, "rejection_reason": reason},
            }))
            account = self._apply_account_delta_uow(uow, account, reserve_delta=-reserved_margin, reserve_entry=order.order_id)
            staged_events.append(("paper.orders.events", paper_order_event_payload(event_type="rejected", order=rejected)))
            return {"mode": "paper", "status": "rejected", "reason": reason, "order": rejected.model_dump(mode="json")}, account

        if margin_adjustment != 0:
            account = self._apply_account_delta_uow(uow, account, reserve_delta=margin_adjustment, reserve_entry=order.order_id)
        account = self._apply_cash_delta_uow(
            uow,
            account,
            delta=-charges,
            entry_type=FundLedgerEntryType.DEBIT,
            reference_id=order.order_id,
            notes="paper_trade_charges",
        )

        realized_delta = Decimal(new_position.realized_pnl) - Decimal(existing_position.realized_pnl if existing_position is not None else 0)
        if realized_delta != 0:
            account = self._apply_cash_delta_uow(
                uow,
                account,
                delta=realized_delta,
                entry_type=FundLedgerEntryType.CREDIT if realized_delta > 0 else FundLedgerEntryType.DEBIT,
                reference_id=order.order_id,
                notes="paper_realized_pnl",
            )
            account = account.model_copy(update={"realized_pnl": Decimal(account.realized_pnl) + realized_delta, "updated_at": _utcnow()})
            account = uow.upsert_account(account)

        quantity = int(request["quantity"])
        completed = self._order_after_fill(order, quantity, fill_price)
        status = completed.status.value
        completed = uow.update_order(completed)
        trade = uow.insert_trade(
            PaperTrade(
                account_scope=order.account_scope,
                trade_id=f"PTRD-{uuid.uuid4().hex[:12].upper()}",
                order_id=order.order_id,
                instrument_token=order.instrument_token,
                transaction_type=order.transaction_type,
                quantity=quantity,
                price=fill_price,
                trade_timestamp=_utcnow(),
                metadata={
                    **fill_metadata,
                    "exchange": order.exchange,
                    "tradingsymbol": order.tradingsymbol,
                    "product": order.product,
                },
            )
        )
        lot_side = self._paper_side_value(order.transaction_type)
        exit_strategy_id = str((order.metadata or {}).get("exit_for") or "").strip() or None
        if lot_side == PaperOrderSide.BUY.value:
            uow.upsert_position_lot(
                PaperPositionLotAttribution(
                    account_scope=order.account_scope,
                    lot_id=f"PLOT-{uuid.uuid4().hex[:12].upper()}",
                    instrument_token=order.instrument_token,
                    product=order.product,
                    source_trade_id=trade.trade_id,
                    source_order_id=order.order_id,
                    open_quantity=quantity,
                    remaining_quantity=quantity,
                    entry_price=fill_price,
                    opened_at=trade.trade_timestamp,
                    metadata=dict(order.metadata or {}),
                )
            )
        else:
            self._consume_position_lots_uow(
                uow,
                account_scope=order.account_scope,
                instrument_token=order.instrument_token,
                product=order.product,
                quantity=quantity,
                preferred_strategy_id=exit_strategy_id,
                strict_preference=bool(exit_strategy_id),
            )
        new_position.metadata["margin_in_use"] = str(new_margin)
        if option_margin is not None:
            new_position.metadata.update(option_margin.metadata(new_position))
            if len(option_margin.by_position) > 1:
                for position in uow.list_positions(order.account_scope, only_open=True):
                    key = PaperOptionMargin.key(position)
                    if key in option_margin.by_position and key != PaperOptionMargin.key(new_position):
                        updated = uow.upsert_position(position.model_copy(update={
                            "metadata": {**position.metadata, **option_margin.metadata(position)},
                        }))
                        staged_events.append(("paper.positions.events", paper_position_event_payload(event_type="updated", position=updated)))
        new_position.metadata["last_price"] = str(fill_price)
        new_position.metadata.update(
            {
                key: value
                for key, value in dict(order.metadata or {}).items()
                if key in {"strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag", "journal_run_id", "journal_ref", "source", "notes"}
                and value not in (None, "")
            }
        )
        new_position = uow.upsert_position(new_position)

        staged_events.append(("paper.orders.events", paper_order_event_payload(event_type=status, order=completed)))
        staged_events.append(("paper.trades.events", paper_trade_event_payload(event_type="filled", trade=trade)))
        staged_events.append(("paper.positions.events", paper_position_event_payload(event_type="updated", position=new_position)))

        return {
            "mode": "paper",
            "status": status,
            "order": completed.model_dump(mode="json"),
            "trade": trade.model_dump(mode="json"),
            "position": new_position.model_dump(mode="json"),
        }, account

    def _apply_account_delta_uow(
        self, uow: Any, account: PaperAccount, *, reserve_delta: Decimal, reserve_entry: str,
        reference_type: str = "order",
    ) -> PaperAccount:
        if reserve_delta == 0:
            return account
        new_account = account.model_copy(
            update={
                "available_funds": Decimal(account.available_funds) - reserve_delta,
                "blocked_funds": Decimal(account.blocked_funds) + reserve_delta,
                "updated_at": _utcnow(),
            }
        )
        new_account = uow.upsert_account(new_account)
        uow.append_fund_ledger_entry(
            PaperFundLedgerEntry(
                account_scope=account.account_scope,
                entry_type=FundLedgerEntryType.RESERVE if reserve_delta > 0 else FundLedgerEntryType.RELEASE,
                amount=abs(reserve_delta),
                balance_after=new_account.available_funds,
                reference_type=reference_type,
                reference_id=reserve_entry,
                notes="paper_margin_adjustment",
            )
        )
        return new_account

    def _apply_cash_delta_uow(
        self,
        uow: Any,
        account: PaperAccount,
        *,
        delta: Decimal,
        entry_type: FundLedgerEntryType,
        reference_id: str,
        notes: str,
    ) -> PaperAccount:
        if delta == 0:
            return account
        new_account = account.model_copy(update={"available_funds": Decimal(account.available_funds) + delta, "updated_at": _utcnow()})
        new_account = uow.upsert_account(new_account)
        uow.append_fund_ledger_entry(
            PaperFundLedgerEntry(
                account_scope=account.account_scope,
                entry_type=entry_type,
                amount=abs(delta),
                balance_after=new_account.available_funds,
                reference_type="order",
                reference_id=reference_id,
                notes=notes,
            )
        )
        return new_account

    def _build_rejected_result(self, account_scope: str, request: Dict[str, Any], attribution: Dict[str, Any], *, reason: str) -> Dict[str, Any]:
        order = PaperOrder(
            account_scope=account_scope,
            order_id=f"PAPER-{uuid.uuid4().hex[:12].upper()}",
            instrument_token=int((attribution.get("instrument_token") or 0)),
            exchange=request["exchange"],
            tradingsymbol=request["tradingsymbol"],
            product=request["product"],
            transaction_type=str(request["transaction_type"]).lower(),
            order_type=str(request["order_type"]).replace("-", "_").lower(),
            quantity=request["quantity"],
            status=PaperOrderStatus.REJECTED,
            metadata={**attribution, "rejection_reason": reason},
        )
        return {"mode": "paper", "status": "rejected", "reason": reason, "order": order.model_dump(mode="json")}

    async def _apply_account_delta(self, account: PaperAccount, *, reserve_delta: Decimal, reserve_entry: str) -> PaperAccount:
        if reserve_delta == 0:
            return account
        new_account = account.model_copy(
            update={
                "available_funds": Decimal(account.available_funds) - reserve_delta,
                "blocked_funds": Decimal(account.blocked_funds) + reserve_delta,
                "updated_at": _utcnow(),
            }
        )
        new_account = await asyncio.to_thread(self.repository.upsert_account, new_account)
        await asyncio.to_thread(
            self.repository.append_fund_ledger_entry,
            PaperFundLedgerEntry(
                account_scope=account.account_scope,
                entry_type=FundLedgerEntryType.RESERVE if reserve_delta > 0 else FundLedgerEntryType.RELEASE,
                amount=abs(reserve_delta),
                balance_after=new_account.available_funds,
                reference_type="order",
                reference_id=reserve_entry,
                notes="paper_margin_adjustment",
            ),
        )
        return new_account

    async def _consume_position_lots(
        self,
        *,
        account_scope: str,
        instrument_token: int,
        product: str,
        quantity: int,
        preferred_strategy_id: str | None = None,
        strict_preference: bool = False,
    ) -> None:
        remaining = max(0, int(quantity))
        if remaining <= 0:
            return
        lots = await asyncio.to_thread(
            self.repository.list_open_position_lots,
            account_scope,
            instrument_token=instrument_token,
            product=product,
        )
        ordered_lots = self._ordered_lots_for_consumption(
            lots,
            preferred_strategy_id=preferred_strategy_id,
            strict_preference=strict_preference,
        )
        for lot in ordered_lots:
            if remaining <= 0:
                break
            available = int(lot.remaining_quantity)
            if available <= 0:
                continue
            consumed = min(available, remaining)
            updated = lot.model_copy(
                update={
                    "remaining_quantity": available - consumed,
                    "closed_at": _utcnow() if available - consumed == 0 else lot.closed_at,
                }
            )
            await asyncio.to_thread(self.repository.upsert_position_lot, updated)
            remaining -= consumed

    def _consume_position_lots_uow(
        self,
        uow: Any,
        *,
        account_scope: str,
        instrument_token: int,
        product: str,
        quantity: int,
        preferred_strategy_id: str | None = None,
        strict_preference: bool = False,
    ) -> None:
        remaining = max(0, int(quantity))
        if remaining <= 0:
            return
        lots = uow.list_open_position_lots(account_scope, instrument_token=instrument_token, product=product)
        ordered_lots = self._ordered_lots_for_consumption(
            lots,
            preferred_strategy_id=preferred_strategy_id,
            strict_preference=strict_preference,
        )
        for lot in ordered_lots:
            if remaining <= 0:
                break
            available = int(lot.remaining_quantity)
            if available <= 0:
                continue
            consumed = min(available, remaining)
            updated = lot.model_copy(
                update={
                    "remaining_quantity": available - consumed,
                    "closed_at": _utcnow() if available - consumed == 0 else lot.closed_at,
                }
            )
            uow.upsert_position_lot(updated)
            remaining -= consumed

    def _conversion_exit_allowed(self, account, request, attribution, position, *, uow=None):
        if (
            request["transaction_type"] != "SELL" or request["product"] not in ("MIS", "CNC")
            or not (attribution.get("reduces_long") or attribution.get("exit_for"))
        ):
            return True
        from sqlalchemy import text

        from backend.paper_runtime.repository import PaperRepositoryUnitOfWork
        from backend.strategies.attribution import SqlAttributionStore

        factory = getattr(self.repository, "session_factory", None)
        if factory is None:  # a repository without a database holds no conversions
            return True

        def check(unit):
            db = unit.db
            if db.get_bind().dialect.name != "postgresql":
                return True
            run = self._strategy_identity(attribution)
            store = SqlAttributionStore(factory)
            scope = store.run_binding(strategy_run_id=run, db=db, strict=True)
            if scope is None or scope["account_id"] != account or scope["execution_environment"] != "paper":
                return True
            strategy = scope["strategy_id"]
            changed = db.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM public.strategy_position_conversions
                    WHERE account_id = :account AND strategy_id = :strategy AND execution_environment = 'paper'
                      AND tradingsymbol = :symbol AND exchange = :exchange AND state = 'converted')
            """), dict(account=account, strategy=strategy, symbol=request["tradingsymbol"], exchange=request["exchange"]))
            if not changed:
                return True
            if position is None or position.net_quantity < request["quantity"]:
                return False
            runs = {run} if attribution.get("exit_for") else store.bound_run_ids(
                account_id=account, strategy_id=strategy, execution_environment="paper", db=db,
            )
            lots = unit.list_open_position_lots(account, instrument_token=position.instrument_token, product=request["product"])
            if sum(lot.remaining_quantity for lot in lots if self._strategy_identity(lot.metadata) in runs) < request["quantity"]:
                return False
            if not attribution.get("exit_for"):
                attribution["exit_for"] = strategy
            return True

        if uow is not None:
            return check(uow)
        with factory() as db:
            return check(PaperRepositoryUnitOfWork(repository=self.repository, db=db))

    def _ordered_lots_for_consumption(
        self,
        lots: List[PaperPositionLotAttribution],
        *,
        preferred_strategy_id: str | None,
        strict_preference: bool,
    ) -> List[PaperPositionLotAttribution]:
        normalized_preferred = str(preferred_strategy_id or "").strip()
        if not normalized_preferred:
            return list(lots)
        preferred: List[PaperPositionLotAttribution] = []
        others: List[PaperPositionLotAttribution] = []
        for lot in lots:
            metadata = dict(lot.metadata or {})
            if self._strategy_identity(metadata) == normalized_preferred or metadata.get("strategy_id") == normalized_preferred:
                preferred.append(lot)
            else:
                others.append(lot)
        if strict_preference:
            return preferred
        return preferred + others

    async def _resolve_strategy_exit_lot_ambiguity(
        self,
        *,
        account_scope: str,
        strategy_id: str,
        linked_positions: List[Dict[str, Any]],
    ) -> List[str]:
        reasons: List[str] = []
        for position in linked_positions:
            instrument_token = _to_int(position.get("instrument_token"))
            product = str(position.get("product") or "")
            if instrument_token <= 0 or not product:
                continue
            lots = await asyncio.to_thread(
                self.repository.list_open_position_lots,
                account_scope,
                instrument_token=instrument_token,
                product=product,
            )
            if not lots:
                continue
            matching_qty = 0
            unknown_qty = 0
            foreign: Dict[str, int] = {}
            for lot in lots:
                remaining_qty = max(0, int(lot.remaining_quantity))
                if remaining_qty <= 0:
                    continue
                identity = self._strategy_identity(dict(lot.metadata or {}))
                if identity == strategy_id:
                    matching_qty += remaining_qty
                elif not identity:
                    unknown_qty += remaining_qty
                else:
                    foreign[identity] = foreign.get(identity, 0) + remaining_qty
            requested_qty = abs(_to_int(position.get("net_quantity")))
            if unknown_qty > 0:
                reasons.append(
                    f"unresolved_lots:{instrument_token}:{product}:missing_strategy_identity_qty={unknown_qty}"
                )
            if foreign and matching_qty < requested_qty:
                foreign_ids = ",".join(sorted(foreign.keys()))
                reasons.append(
                    f"ambiguous_lots:{instrument_token}:{product}:foreign_strategies={foreign_ids}"
                )
            if matching_qty < requested_qty:
                reasons.append(
                    f"insufficient_attributed_lots:{instrument_token}:{product}:needed={requested_qty}:matched={matching_qty}"
                )
        return reasons

    async def _apply_cash_delta(
        self,
        account: PaperAccount,
        *,
        delta: Decimal,
        entry_type: FundLedgerEntryType,
        reference_id: str,
        notes: str,
    ) -> PaperAccount:
        if delta == 0:
            return account
        new_account = account.model_copy(update={"available_funds": Decimal(account.available_funds) + delta, "updated_at": _utcnow()})
        new_account = await asyncio.to_thread(self.repository.upsert_account, new_account)
        await asyncio.to_thread(
            self.repository.append_fund_ledger_entry,
            PaperFundLedgerEntry(
                account_scope=account.account_scope,
                entry_type=entry_type,
                amount=abs(delta),
                balance_after=new_account.available_funds,
                reference_type="order",
                reference_id=reference_id,
                notes=notes,
            ),
        )
        return new_account

    async def _reject_order(self, account_scope: str, request: Dict[str, Any], attribution: Dict[str, Any], *, reason: str) -> Dict[str, Any]:
        order = await asyncio.to_thread(
            self.repository.insert_order,
            PaperOrder(
                account_scope=account_scope,
                order_id=f"PAPER-{uuid.uuid4().hex[:12].upper()}",
                instrument_token=int((attribution.get("instrument_token") or 0)),
                exchange=request["exchange"],
                tradingsymbol=request["tradingsymbol"],
                product=request["product"],
                transaction_type=str(request["transaction_type"]).lower(),
                order_type=str(request["order_type"]).replace("-", "_").lower(),
                quantity=request["quantity"],
                status=PaperOrderStatus.REJECTED,
                metadata={**attribution, "rejection_reason": reason},
            ),
        )
        await publish_event("paper.orders.events", paper_order_event_payload(event_type="rejected", order=order))
        return {"mode": "paper", "status": "rejected", "reason": reason, "order": order.model_dump(mode="json")}

    def _matches_attribution(self, metadata: Dict[str, Any], *, strategy_tag: str | None, algo_instance_id: str | None) -> bool:
        if strategy_tag and str(metadata.get("strategy_tag") or "") != strategy_tag:
            return False
        if algo_instance_id and str(metadata.get("algo_instance_id") or "") != algo_instance_id:
            return False
        return True

    def _position_strategy_metadata(
        self,
        position: PaperPosition,
        *,
        orders: List[PaperOrder],
        trades: List[PaperTrade],
    ) -> Dict[str, Any]:
        metadata = dict(position.metadata or {})
        if any(metadata.get(key) not in (None, "") for key in ("strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag")):
            return metadata

        candidates: List[tuple[datetime, Dict[str, Any]]] = []
        for order in orders:
            if order.instrument_token != position.instrument_token or order.product != position.product:
                continue
            order_meta = dict(order.metadata or {})
            if not any(order_meta.get(key) not in (None, "") for key in ("strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag")):
                continue
            candidates.append((order.updated_at or order.placed_at or _utcnow(), order_meta))
        for trade in trades:
            if trade.instrument_token != position.instrument_token:
                continue
            trade_meta = dict(trade.metadata or {})
            if not any(trade_meta.get(key) not in (None, "") for key in ("strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag")):
                continue
            candidates.append((trade.trade_timestamp or _utcnow(), trade_meta))

        if not candidates:
            return metadata
        candidates.sort(key=lambda item: item[0], reverse=True)
        inferred = dict(candidates[0][1])
        inferred.update(metadata)
        return inferred

    async def _strategy_group_metadata_for_position(
        self,
        position: PaperPosition,
        *,
        orders: List[PaperOrder],
        trades: List[PaperTrade],
    ) -> Dict[str, Any]:
        metadata = dict(position.metadata or {})
        if int(position.net_quantity) != 0:
            lots = await asyncio.to_thread(
                self.repository.list_open_position_lots,
                position.account_scope,
                instrument_token=position.instrument_token,
                product=position.product,
            )
            if lots:
                resolved = self._resolve_open_position_lot_grouping(position, lots)
                if resolved is not None:
                    resolved.update(
                        {
                            key: value
                            for key, value in metadata.items()
                            if key not in resolved and value not in (None, "")
                        }
                    )
                    return resolved
        inferred = self._position_strategy_metadata(position, orders=orders, trades=trades)
        if any(
            inferred.get(key) not in (None, "")
            for key in ("strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id", "strategy_tag")
        ):
            inferred.setdefault("can_exit_strategy", False)
            inferred.setdefault("exit_reason", "Strategy-level exit requires a monitored paper strategy id")
            return inferred
        fallback = dict(inferred)
        fallback.update(
            {
                "_group_strategy_id": f"manual:{position.instrument_token}:{position.product}",
                "_group_display_name": f"Manual basket · {position.tradingsymbol or position.instrument_token}",
                "can_exit_strategy": False,
                "exit_reason": "Strategy-level exit is unavailable for manual paper activity",
            }
        )
        return fallback

    def _resolve_open_position_lot_grouping(
        self,
        position: PaperPosition,
        lots: List[PaperPositionLotAttribution],
    ) -> Dict[str, Any] | None:
        identities: Dict[str, Dict[str, Any]] = {}
        missing_identity = False
        for lot in lots:
            metadata = dict(lot.metadata or {})
            identity = self._strategy_identity(metadata)
            if not identity:
                missing_identity = True
                continue
            current = identities.get(identity)
            if current is None or (lot.opened_at or _utcnow()) >= (current.get("_opened_at") or _utcnow()):
                identities[identity] = {
                    **metadata,
                    "_opened_at": lot.opened_at,
                }

        if len(identities) == 1 and not missing_identity:
            resolved = dict(next(iter(identities.values())))
            resolved.pop("_opened_at", None)
            resolved.setdefault("can_exit_strategy", False)
            resolved.setdefault("exit_reason", "Strategy-level exit requires a monitored paper strategy id")
            return resolved

        if len(identities) > 1:
            strategy_ids = sorted(identities.keys())
            return {
                "_group_strategy_id": f"unsupported:{position.instrument_token}:{position.product}",
                "_group_display_name": f"Unsupported shared position · {position.tradingsymbol or position.instrument_token}",
                "strategy_tag": None,
                "algo_instance_id": None,
                "can_exit_strategy": False,
                "exit_reason": f"Strategy-level exit is disabled because this open position is shared across multiple strategy ids: {', '.join(strategy_ids)}",
            }

        if missing_identity:
            return {
                "_group_strategy_id": f"manual:{position.instrument_token}:{position.product}",
                "_group_display_name": f"Manual basket · {position.tradingsymbol or position.instrument_token}",
                "strategy_tag": None,
                "algo_instance_id": None,
                "can_exit_strategy": False,
                "exit_reason": "Strategy-level exit is unavailable for manual paper activity",
            }
        return None

    def _strategy_identity(self, metadata: Dict[str, Any]) -> str | None:
        for key in ("strategy_run_id", "option_strategy_id", "strategy_id", "algo_instance_id"):
            value = str(metadata.get(key) or "").strip()
            if value:
                return value
        return None

    def _merge_group_capabilities(self, current: Dict[str, Any], metadata: Dict[str, Any]) -> Dict[str, Any]:
        merged = dict(current or {})
        if "can_edit_risk" in metadata:
            merged["can_edit_risk"] = bool(metadata.get("can_edit_risk"))
        if metadata.get("edit_risk_reason") not in (None, ""):
            merged["edit_risk_reason"] = metadata.get("edit_risk_reason")
        if "can_exit_strategy" in metadata:
            merged["can_exit_strategy"] = bool(metadata.get("can_exit_strategy"))
        if metadata.get("exit_reason") not in (None, ""):
            merged["exit_reason"] = metadata.get("exit_reason")
        return merged

    def _should_fill_immediately(self, order: PaperOrder, *, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> bool:
        return self._request_should_fill_immediately(request=request, market_snapshot=market_snapshot)

    def _request_should_fill_immediately(self, *, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> bool:
        if str(request["order_type"]).upper() == "MARKET":
            return True
        return self._order_should_trigger(None, request=request, market_snapshot=market_snapshot)

    def _order_should_trigger(self, order: PaperOrder | None, *, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> bool:
        last_price = Decimal(str(market_snapshot.get("last_price") or 0))
        if last_price <= 0:
            return False
        if str(request["order_type"]).upper() == "MARKET":
            return order is not None and order.status == PaperOrderStatus.PARTIALLY_FILLED.value
        if str(request["order_type"]).upper() == "LIMIT":
            return self._limit_order_fillable(request=request, market_snapshot=market_snapshot)
        if str(request["order_type"]).upper() == "SL":
            stop_triggered = bool((order.metadata or {}).get("stop_triggered")) if order is not None else self._stop_limit_trigger_reached(request=request, market_snapshot=market_snapshot)
            return stop_triggered and self._limit_order_fillable(request=request, market_snapshot=market_snapshot)
        if str(request["order_type"]).upper() == "SL-M":
            trigger_price = Decimal(str(request.get("trigger_price") or 0))
            if str(request["transaction_type"]).upper() == "BUY":
                return last_price >= trigger_price
            return last_price <= trigger_price
        return False

    def _stop_limit_trigger_reached(self, *, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> bool:
        last_price = Decimal(str(market_snapshot.get("last_price") or 0))
        trigger_price = Decimal(str(request.get("trigger_price") or 0))
        if last_price <= 0 or trigger_price <= 0:
            return False
        if str(request["transaction_type"]).upper() == "BUY":
            return last_price >= trigger_price
        return last_price <= trigger_price

    def _limit_order_fillable(self, *, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> bool:
        last_price = Decimal(str(market_snapshot.get("last_price") or 0))
        limit_price = Decimal(str(request.get("price") or 0))
        if limit_price <= 0 or last_price <= 0:
            return False
        depth = market_snapshot.get("depth") or {}
        buy_depth = depth.get("buy") or []
        sell_depth = depth.get("sell") or []
        if str(request["transaction_type"]).upper() == "BUY":
            best_sell = Decimal(str(sell_depth[0].get("price") or 0)) if sell_depth else Decimal("0")
            if best_sell > 0:
                return best_sell <= limit_price
            return last_price <= limit_price
        best_buy = Decimal(str(buy_depth[0].get("price") or 0)) if buy_depth else Decimal("0")
        if best_buy > 0:
            return best_buy >= limit_price
        return last_price >= limit_price

    @staticmethod
    def _reduces_risk(existing: PaperPosition | None, hypothetical: PaperPosition) -> bool:
        """True when a fill only shrinks an open position, without flipping its side."""
        if existing is None or int(existing.net_quantity) == 0:
            return False
        before, after = int(existing.net_quantity), int(hypothetical.net_quantity)
        return abs(after) < abs(before) and (after == 0 or (after > 0) == (before > 0))

    def _slippage_bps(self, account: PaperAccount | None) -> Decimal:
        raw = (account.metadata or {}).get("slippage_bps") if account is not None else None
        try:
            return max(Decimal(str(raw)), Decimal("0")) if raw not in (None, "") else self.default_slippage_bps
        except Exception:  # noqa: BLE001 - a bad setting falls back to the default
            return self.default_slippage_bps

    def _fill_price(self, order: PaperOrder, *, market_snapshot: Dict[str, Any], fallback: Decimal, account: PaperAccount | None = None) -> Decimal:
        price = self._raw_fill_price(order, market_snapshot=market_snapshot, fallback=fallback)
        bps = self._slippage_bps(account)
        order_type = self._paper_order_type_value(order.order_type)
        if bps <= 0 or order_type in (PaperOrderType.LIMIT.value, PaperOrderType.SL.value):
            return price
        sign = Decimal("1") if self._paper_side_value(order.transaction_type) == PaperOrderSide.BUY.value else Decimal("-1")
        return price * (Decimal("1") + sign * bps / Decimal("10000"))

    def _raw_fill_price(self, order: PaperOrder, *, market_snapshot: Dict[str, Any], fallback: Decimal) -> Decimal:
        depth = market_snapshot.get("depth") or {}
        buy_depth = depth.get("buy") or []
        sell_depth = depth.get("sell") or []
        order_type = self._paper_order_type_value(order.order_type)
        side = self._paper_side_value(order.transaction_type)
        if order_type == PaperOrderType.MARKET.value:
            if side == PaperOrderSide.BUY.value and sell_depth:
                return Decimal(str(sell_depth[0].get("price") or fallback))
            if side == PaperOrderSide.SELL.value and buy_depth:
                return Decimal(str(buy_depth[0].get("price") or fallback))
            return fallback
        if order_type == PaperOrderType.LIMIT.value and order.price is not None:
            return Decimal(order.price)
        if order_type == PaperOrderType.SL.value and order.price is not None:
            return Decimal(order.price)
        if order_type == PaperOrderType.SL_M.value:
            if side == PaperOrderSide.BUY.value and sell_depth:
                return Decimal(str(sell_depth[0].get("price") or fallback))
            if side == PaperOrderSide.SELL.value and buy_depth:
                return Decimal(str(buy_depth[0].get("price") or fallback))
            return fallback
        return Decimal(str(market_snapshot.get("last_price") or fallback))

    def _request_from_paper_order(self, order: PaperOrder) -> Dict[str, Any]:
        transaction_type = self._paper_side_value(order.transaction_type).upper()
        order_type = self._paper_order_type_value(order.order_type)
        return {
            "exchange": order.exchange,
            "tradingsymbol": order.tradingsymbol or "",
            "transaction_type": transaction_type,
            "variety": "regular",
            "product": order.product,
            "order_type": ("SL-M" if order_type == PaperOrderType.SL_M.value else order_type.upper()),
            "quantity": order.quantity,
            "price": float(order.price) if order.price is not None else None,
            "trigger_price": float(order.trigger_price) if order.trigger_price is not None else None,
        }

    def _paper_order_type_value(self, value: Any) -> str:
        return value.value if hasattr(value, "value") else str(value or "").lower()

    def _paper_side_value(self, value: Any) -> str:
        return value.value if hasattr(value, "value") else str(value or "").lower()

    async def _persist_stop_limit_trigger_state(self, *, order: PaperOrder, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> PaperOrder:
        if self._paper_order_type_value(order.order_type) != PaperOrderType.SL.value:
            return order
        if bool((order.metadata or {}).get("stop_triggered")):
            return order
        if not self._stop_limit_trigger_reached(request=request, market_snapshot=market_snapshot):
            return order
        updated = order.model_copy(
            update={
                "updated_at": _utcnow(),
                "metadata": {**dict(order.metadata or {}), "stop_triggered": True, "stop_triggered_at": _utcnow().isoformat()},
            }
        )
        return await asyncio.to_thread(self.repository.update_order, updated)

    def _persist_stop_limit_trigger_state_uow(self, uow: Any, *, order: PaperOrder, request: Dict[str, Any], market_snapshot: Dict[str, Any]) -> PaperOrder:
        if self._paper_order_type_value(order.order_type) != PaperOrderType.SL.value:
            return order
        if bool((order.metadata or {}).get("stop_triggered")):
            return order
        if not self._stop_limit_trigger_reached(request=request, market_snapshot=market_snapshot):
            return order
        updated = order.model_copy(
            update={
                "updated_at": _utcnow(),
                "metadata": {**dict(order.metadata or {}), "stop_triggered": True, "stop_triggered_at": _utcnow().isoformat()},
            }
        )
        return uow.update_order(updated)

    def _account_lock(self, account_scope: str) -> asyncio.Lock:
        lock = self._account_locks.get(account_scope)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[account_scope] = lock
        return lock


    def _normalize_order_request(self, order_payload: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(order_payload or {})
        required = ["exchange", "tradingsymbol", "transaction_type", "product", "order_type", "quantity"]
        missing = [field for field in required if payload.get(field) in (None, "")]
        if missing:
            raise ValueError(f"Paper order missing required field(s): {', '.join(missing)}")
        quantity = int(payload["quantity"])
        if quantity <= 0:
            raise ValueError("Paper order quantity must be > 0")
        order_type = str(payload["order_type"]).upper()
        if order_type == "LIMIT" and payload.get("price") is None:
            raise ValueError("Paper LIMIT order requires price")
        if order_type == "SL" and (payload.get("price") is None or payload.get("trigger_price") is None):
            raise ValueError("Paper SL order requires price and trigger_price")
        if order_type == "SL-M" and payload.get("trigger_price") is None:
            raise ValueError("Paper SL-M order requires trigger_price")
        return {
            "exchange": str(payload["exchange"]).upper(),
            "tradingsymbol": str(payload["tradingsymbol"]).strip().upper(),
            "transaction_type": str(payload["transaction_type"]).upper(),
            "variety": str(payload.get("variety") or "regular"),
            "product": str(payload["product"]).upper(),
            "order_type": order_type,
            "quantity": quantity,
            "price": payload.get("price"),
            "trigger_price": payload.get("trigger_price"),
        }
