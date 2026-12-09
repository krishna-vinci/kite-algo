"""Move an attributed cash-equity position from MIS to CNC without a trade."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from time import sleep
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from backend.broker_api.core.timestamps import IST
from backend.broker_api.orders import admission
from backend.broker_api.orders.service import run_kite_write_action
from backend.broker_api.orders.writer import OrderNotSent
from backend.broker_api.session.kite_session import KITE_HTTP_TIMEOUT_SECONDS, get_client_account_id
from backend.execution.reduction.positions import _integer_quantity
from backend.platform.owner_alerts import alert_owner_nowait
from backend.strategies import corporate_actions, market_session, mis_squareoff
from backend.strategies.attribution import PositionKey, SqlAttributionStore, StrategyAttributionService, TradeFact
from backend.strategies.attribution_models import StrategyAttributionAdjustment, StrategyAttributionAdjustmentLine
from backend.strategies.settlement import ExecutionBarrier

REASON = "MIS_TO_CNC_CONVERSION"
STOP_NOTICE = "The intraday stop and square-off no longer cover converted shares."
#: A lost reply counts as "not converted" once Kite has shown unchanged positions for this long.
NOT_APPLIED_AFTER = timedelta(seconds=60)
logger = logging.getLogger(__name__)


class ConversionPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exchange: str
    tradingsymbol: str = Field(min_length=1)
    quantity: int | None = Field(default=None, strict=True)
    old_product: str = "MIS"
    new_product: str = "CNC"
    transaction_type: str = "BUY"


class ConversionResolution(BaseModel):
    converted: bool = Field(strict=True)
    evidence: str = Field(min_length=1, max_length=2000)


class ConversionRequest(ConversionPreview):
    quantity: int = Field(strict=True)
    idempotency_key: str = Field(min_length=1, max_length=200)


def _now():
    return datetime.now(timezone.utc)


def _refuse(code):
    raise OrderNotSent(409, {"code": code})


def _validate(request):
    if (request.old_product, request.new_product, request.transaction_type) != ("MIS", "CNC", "BUY"):
        _refuse("CONVERSION_DIRECTION_UNSUPPORTED")
    if request.exchange not in corporate_actions.CASH_EXCHANGES:
        _refuse("CONVERSION_EQUITY_REQUIRED")
    if request.quantity is not None and not 0 < request.quantity <= 2147483647:
        _refuse("CONVERSION_QUANTITY_INVALID")
    if request.tradingsymbol != request.tradingsymbol.strip().upper():
        _refuse("CONVERSION_SYMBOL_INVALID")


def _session(exchange, now):
    if not market_session.session_state(exchange, now)["open"]:
        _refuse("MARKET_CLOSED")
    schedule = mis_squareoff.squareoff_schedule()
    due = mis_squareoff.interval_squareoff_schedule((exchange,), now, schedule).get(f"{exchange}:MIS")
    if due is None or now + timedelta(seconds=KITE_HTTP_TIMEOUT_SECONDS) >= due:
        _refuse("CONVERSION_SQUAREOFF_DUE")


def pending(db, account, *, symbol=None, strategy=None):
    if db.get_bind().dialect.name != "postgresql":
        return False
    return db.execute(text("""
        SELECT 1 FROM public.strategy_position_conversions
        WHERE account_id = :account AND execution_environment = 'live' AND state IN ('sending', 'unknown')
          AND (CAST(:symbol AS text) IS NULL OR tradingsymbol = :symbol)
          AND (CAST(:strategy AS text) IS NULL OR strategy_id = :strategy)
        LIMIT 1
    """), dict(account=account, symbol=symbol, strategy=strategy)).first() is not None


def protection_state(factory, run_id):
    """A stop must wait for a conversion and size MIS from the published book."""
    with factory() as db:
        if db.get_bind().dialect.name != "postgresql":
            return None
        row = db.execute(text("""
            SELECT account_id, strategy_id, execution_environment
            FROM public.strategy_run_bindings WHERE strategy_run_id = :run
        """), {"run": run_id}).mappings().first()
        if row is None:
            return None
        ExecutionBarrier(factory).lock_book(db, **row)
        if row["execution_environment"] == "live" and pending(db, row["account_id"], strategy=row["strategy_id"]):
            return "pending"
        converted = db.scalar(text("""
            SELECT runtime_state_json ->> 'mis_conversion' FROM public.algo_worker_runs
            WHERE strategy_run_id = :run
        """), {"run": run_id})
        return "converted" if converted == "true" else None


def _view(row):
    evidence = row["evidence"]
    return dict(id=row["id"], status=row["state"], reason=row["reason"], exchange=row["exchange"],
                tradingsymbol=row["tradingsymbol"], quantity=row["quantity"], **evidence["preview"],
                message=(
                    "Kite's result is unknown. Verify it in Kite before resolving this conversion."
                    if row["state"] == "unknown" else STOP_NOTICE if row["state"] == "converted" else None
                ))


def _snapshot(kite, exchange, symbol, token):
    def trades():
        rows = kite.trades()
        if not isinstance(rows, list):
            raise ValueError("Kite trades unavailable")
        return sorted([
            [str(row["order_id"]), str(row["trade_id"]), row["product"], row["transaction_type"],
             _integer_quantity(row["quantity"], "quantity")]
            for row in rows if row["exchange"] == exchange and row["tradingsymbol"] == symbol
        ])

    first = trades()
    payload = kite.positions()
    quantities = {}
    mis_price = 0
    for section in ("day", "net"):
        if not isinstance(payload[section], list):
            raise ValueError("Kite positions unavailable")
        for row in payload[section]:
            if (row["exchange"], row["tradingsymbol"]) != (exchange, symbol):
                continue
            product = row["product"]
            if product not in ("MIS", "CNC"):
                continue
            key = f"{section}_{product}"
            if key in quantities or row["instrument_token"] != token:
                raise ValueError("Kite position identity is ambiguous")
            quantities[key] = _integer_quantity(row["quantity"], "quantity")
            if key == "net_MIS":
                mis_price = float(row.get("last_price") or row.get("average_price") or 0)
    if first != trades():
        raise ValueError("Kite positions changed during the read")
    return ({key: quantities.get(key, 0) for key in ("day_MIS", "day_CNC", "net_MIS", "net_CNC")},
            first, mis_price)


def _broker_open(kite, symbol):
    rows = kite.orders()
    if not isinstance(rows, list):
        raise ValueError("Kite order book unavailable")
    return any(row["exchange"] in corporate_actions.CASH_EXCHANGES and row["tradingsymbol"] == symbol
               and row["product"] in ("MIS", "CNC") and row["status"] not in admission.TERMINAL_ORDER_STATUSES
               for row in rows)


def _live_funds(kite, exchange, symbol, quantity):
    from backend.strategies.plan_pipeline import _live_balance

    if not quantity:
        return 0, 0
    common = dict(exchange=exchange, tradingsymbol=symbol, transaction_type="BUY", variety="regular",
                  order_type="MARKET", quantity=quantity, price=0, trigger_price=0)
    mis, cnc = kite.order_margins([{**common, "product": product} for product in ("MIS", "CNC")])
    mis, cnc = float(mis["total"]), float(cnc["total"])
    cash = _live_balance(kite.margins()["equity"])
    if not all(value is not None and math.isfinite(value) for value in (mis, cnc, cash)) or mis < 0 or cnc <= 0:
        raise ValueError("Kite margin unavailable")
    return max(0, cnc - mis), cash


class PositionConversion:
    def __init__(self, factory, *, kite=None, kite_loader=None, paper=None):
        self.factory = factory
        self.kite = kite
        self.kite_loader = kite_loader
        self.paper = paper
        self.store = SqlAttributionStore(factory)
        self.attribution = StrategyAttributionService(self.store)

    def _existing(self, db, scope, request):
        row = db.execute(text("""
            SELECT * FROM public.strategy_position_conversions
            WHERE account_id = :account_id AND strategy_id = :strategy_id
              AND execution_environment = :execution_environment AND idempotency_key = :key
        """), {**scope, "key": request.idempotency_key}).mappings().first()
        if row and (row["exchange"], row["tradingsymbol"], row["quantity"]) != (
            request.exchange, request.tradingsymbol, request.quantity
        ):
            _refuse("CONVERSION_IDEMPOTENCY_CONFLICT")
        return row

    async def preview(self, scope, request):
        _validate(request)
        return await asyncio.to_thread(self._preview, scope, request)

    def _preview(self, scope, request):
        with self.factory() as db:
            return self._prepare(db, scope, request)[0]

    def _replay(self, scope, request):
        with self.factory() as db:
            row = self._existing(db, scope, request)
            return _view(row) if row else None

    async def convert(self, scope, request, *, job=None):
        _validate(request)
        if not request.idempotency_key.strip():
            _refuse("CONVERSION_IDEMPOTENCY_KEY_REQUIRED")
        previous = await asyncio.to_thread(self._replay, scope, request)
        if previous:
            return previous
        live = scope["execution_environment"] == "live"
        if live:
            from backend.platform import trading_readiness
            from backend.strategies.live_settings import hosted_live_enabled

            if not hosted_live_enabled():
                _refuse("LIVE_DISABLED")
            ready, _ = await trading_readiness.entry_gate()
            if not ready:
                _refuse("LIVE_ENTRY_NOT_READY")
            return await run_kite_write_action(
                "convert_position", request.idempotency_key, lambda: self._send(scope, request, job),
            )
        if scope["execution_environment"] != "paper" or self.paper is None:
            _refuse("CONVERSION_ENVIRONMENT_UNSUPPORTED")
        async with self.paper._account_lock(scope["account_id"]):
            operation = asyncio.create_task(asyncio.to_thread(self._paper, scope, request, job))
            try:
                return await asyncio.shield(operation)
            except asyncio.CancelledError:
                await operation
                raise

    def _guard(self, db, scope, job):
        from backend.strategies.execution_authorization import ExecutionAuthorizationService
        from backend.strategies.execution_requests import ExecutionRequestService
        from backend.strategies.models import HostedStrategyVersion, StrategyJob

        book = {key: scope[key] for key in ("account_id", "strategy_id", "execution_environment")}
        authorization = ExecutionAuthorizationService(self.factory)
        strategy = authorization.lock_strategy(db, scope["strategy_id"])
        if strategy is None or strategy.owner_id != scope["owner_id"]:
            _refuse("CONVERSION_STRATEGY_NOT_FOUND")
        if job is not None:
            current = db.scalar(select(StrategyJob).where(StrategyJob.id == job.id).with_for_update())
            if (current is None or current.status not in ("starting", "running")
                    or ExecutionRequestService(self.factory)._attempt_refusal(db, SimpleNamespace(
                        job_id=job.id, strategy_run_id=job.run_id, status="dispatching",
                        token_id=job.token_id, lease_epoch=job.lease_epoch, attempt=job.attempt,
                    ), _now()) or ExecutionRequestService._interval_request_expired(current, _now())):
                _refuse("CONVERSION_ATTEMPT_INACTIVE")
            binding = self.store.run_binding(strategy_run_id=job.run_id, db=db, strict=True)
            if binding is None or any(binding[key] != scope[key] for key in (*book, "owner_id")):
                _refuse("CONVERSION_ATTEMPT_INACTIVE")
            version = db.get(HostedStrategyVersion, job.version_id)
            policy = authorization.policy_snapshot(db, strategy)
            if version is None or not (job.capabilities_snapshot.get("capabilities") or {}).get("trade"):
                _refuse("CONVERSION_ATTEMPT_INACTIVE")
            verdict = authorization.evaluate(
                strategy_id=strategy.id, mode=strategy.authorization_mode,
                account_id=scope["account_id"], environment=scope["execution_environment"],
                version_id=version.id, source_sha256=version.source_sha256,
                policy_hash=authorization.policy_hash_for(policy), session=db,
            )
            if not verdict["authorized"]:
                _refuse(verdict["refusal_code"])
        ExecutionBarrier(self.factory).lock_book(db, **book)
        protection = db.execute(text("""
            SELECT 1 FROM public.strategy_run_bindings b
            JOIN public.algo_worker_runs r USING (strategy_run_id)
            WHERE b.account_id = :account_id AND b.strategy_id = :strategy_id
              AND b.execution_environment = :execution_environment AND r.status IN ('open', 'exiting')
              AND ((NULLIF(r.runtime_state_json -> 'backend_protection_state' ->> 'exit_claim_id', '') IS NOT NULL
                    AND COALESCE(r.runtime_state_json -> 'backend_protection_state' ->> 'exit_submitted', 'false') <> 'true')
                   OR (r.status = 'exiting' AND r.runtime_state_json ? 'live_exit'))
            LIMIT 1
        """), book).first()
        work = db.execute(text("""
            SELECT 1 FROM public.hosted_execution_requests
            WHERE account_id = :account_id AND strategy_id = :strategy_id
              AND execution_environment = :execution_environment
              AND status IN ('dispatching', 'dispatch_unresolved')
            UNION ALL
            SELECT 1 FROM public.strategy_flatten_operations
            WHERE account_id = :account_id AND strategy_id = :strategy_id
              AND execution_environment = :execution_environment AND status = 'in_progress'
            LIMIT 1
        """), book).first()
        if protection or work:
            _refuse("CONVERSION_EXIT_IN_FLIGHT")

    def _prepare(self, db, scope, request, *, uow=None):
        from backend.platform.owner_views import trade_results
        from backend.strategies import daily_loss
        from backend.strategies.admission import AdmissionService
        from backend.strategies.attribution_models import StrategyAdmissionPolicy
        from backend.strategies.financing import capacity_held

        account, strategy, mode = (scope[key] for key in ("account_id", "strategy_id", "execution_environment"))
        exchange, symbol = request.exchange, request.tradingsymbol
        live = mode == "live"
        if not live and (mode != "paper" or self.paper is None):
            _refuse("CONVERSION_ENVIRONMENT_UNSUPPORTED")
        now = _now()
        _session(exchange, now)
        if live and db.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM public.strategy_corporate_action_events
            WHERE account_id = :account AND tradingsymbol = :symbol AND product = 'CNC'
              AND status IN ('detected', 'escalated'))
        """), dict(account=account, symbol=symbol)):
            _refuse(corporate_actions.REASON)
        runs = self.store.bound_run_ids(account_id=account, strategy_id=strategy, execution_environment=mode, db=db)
        fold, evidence = self.attribution._snapshot_pipeline(account, strategy, mode)
        positions, _ = fold(db, runs)
        matching = [p for p in positions if (p["exchange"], p["tradingsymbol"], p["product"]) == (exchange, symbol, "MIS")]
        if len(matching) != 1:
            _refuse("CONVERSION_MIS_POSITION_UNAVAILABLE")
        leg = matching[0]
        if leg["net_quantity"] < 0:
            _refuse("CONVERSION_SHORT_POSITION")
        token = leg["instrument_token"]
        kind = db.scalar(text("""
            SELECT instrument_type FROM public.instrument_catalog_records
            WHERE CAST(instrument_id AS text) = :identity
        """), {"identity": leg["identity_key"]})
        if leg["identity_kind"] != "canonical" or kind != "EQ":
            _refuse("CONVERSION_EQUITY_REQUIRED")
        if evidence["anomalies"] or evidence["unresolved"]:
            _refuse("CONVERSION_BOOK_UNVERIFIED")
        if live:
            orders, _ = self.store.resolve_owned_orders(account_id=account, db=db)
            fills = daily_loss._live_fills(db, account_id=account, bound_run_ids=runs, owned_orders=orders, strategy_id=strategy)
        else:
            fills = daily_loss._paper_fills(db, account_scope=account, bound_run_ids=runs, strategy_id=strategy)
        prices = trade_results(fills, rounded=False)["open"]
        if {(p["instrument_token"], p["product"]): p["net_quantity"] for p in positions} != {
            key: value[0] for key, value in prices.items()
        }:
            _refuse("CONVERSION_COST_UNVERIFIED")
        if sum(f.signed_quantity for f in fills if f.instrument_token == token and f.product == "MIS"
               and daily_loss.session_date(f.effective_at) == daily_loss.session_date(now)) != leg["net_quantity"]:
            _refuse("CONVERSION_MIS_NOT_TODAY")
        average = prices[token, "MIS"][1]
        if not math.isfinite(average) or average <= 0 or prices.get((token, "CNC"), (0, 0))[0] < 0:
            _refuse("CONVERSION_COST_UNVERIFIED")

        snapshot, trades, exclusive = {}, [], False
        old_paper = new_paper = paper_account = None
        if live:
            if self.kite is None:
                try:
                    self.kite = self.kite_loader(account) if self.kite_loader else None
                except Exception as exc:
                    raise OrderNotSent(503, {"code": "CONVERSION_KITE_UNAVAILABLE"}) from exc
            if self.kite is None:
                _refuse("CONVERSION_KITE_UNAVAILABLE")
            admission.verify_account(db, get_client_account_id(self.kite, session_factory=self.factory), account)
            try:
                if _broker_open(self.kite, symbol):
                    _refuse("CONVERSION_EXIT_IN_FLIGHT")
                snapshot, trades, price = _snapshot(self.kite, exchange, symbol, token)
            except OrderNotSent:
                raise
            except Exception as exc:
                raise OrderNotSent(503, {"code": "CONVERSION_KITE_POSITIONS_UNAVAILABLE"}) from exc
            if min(snapshot["day_MIS"], snapshot["net_MIS"]) < 0:
                _refuse("CONVERSION_SHORT_POSITION")
            # Keep enough shares for all other attributed longs, even if the
            # account has fewer shares than the strategy books together.
            others = db.execute(text("""
                SELECT net_quantity FROM public.strategy_position_projection
                WHERE account_id = :account AND execution_environment = 'live' AND strategy_id <> :strategy
                  AND exchange = :exchange AND tradingsymbol = :symbol AND product = 'MIS'
            """), dict(account=account, strategy=strategy, exchange=exchange, symbol=symbol)).scalars().all()
            manual = sum(
                trade[4] if trade[3] == "BUY" else -trade[4]
                for trade in trades if trade[2] == "MIS" and trade[0] not in orders
            )
            available = min(snapshot["day_MIS"], snapshot["net_MIS"]) - sum(max(0, qty) for qty in others) - max(0, manual)
            exclusive = (
                not others and snapshot["day_MIS"] == snapshot["net_MIS"] == leg["net_quantity"]
                and all(trade[2] != "MIS" or orders.get(trade[0]) in runs for trade in trades)
            )
        else:
            from backend.paper_runtime.repository import PaperRepositoryUnitOfWork

            uow = uow or PaperRepositoryUnitOfWork(repository=self.paper.repository, db=db)
            old_paper, new_paper = (uow.get_position(account, token, product) for product in ("MIS", "CNC"))
            paper_account = uow.get_account(account)
            if old_paper is None or paper_account is None or (new_paper and new_paper.net_quantity < 0):
                _refuse("CONVERSION_PAPER_POSITION_UNAVAILABLE")
            lots = uow.list_open_position_lots(account, instrument_token=token, product="MIS")
            owned = sum(lot.remaining_quantity for lot in lots if self.paper._strategy_identity(lot.metadata) in runs)
            available = min(old_paper.net_quantity, owned)
            price = float(old_paper.metadata.get("last_price") or average)
        available = min(leg["net_quantity"], max(0, available))
        quantity = request.quantity if request.quantity is not None else available
        if quantity > available:
            _refuse("CONVERSION_QUANTITY_UNAVAILABLE")
        if not available and not price:
            price = average
        if not math.isfinite(price) or price <= 0:
            _refuse("CONVERSION_PRICE_UNAVAILABLE")

        cash = 0
        if live:
            try:
                extra, cash = _live_funds(self.kite, exchange, symbol, quantity)
            except Exception as exc:
                raise OrderNotSent(503, {"code": "CONVERSION_FUNDS_UNAVAILABLE"}) from exc
        else:
            released = self.paper._position_margin_in_use(old_paper, instrument_type="EQ", reference_price=Decimal(str(price)))
            released *= Decimal(quantity) / Decimal(old_paper.net_quantity) if quantity else 0
            required = Decimal(str(price)) * quantity
            extra = float(max(0, required - released))
            cash = float(paper_account.available_funds)

        # The same quantity was already in MIS. Revalue the existing share
        # once, and carry the other positions and unspent reservations.
        current = sum(abs(qty) * (price if key[0] == token else basis) for key, (qty, basis) in prices.items())
        held = capacity_held(db, account_id=account, strategy_id=strategy, execution_environment=mode)["held_inr"]
        policy_row = db.get(StrategyAdmissionPolicy, strategy)
        policy = AdmissionService._policy_view(policy_row) if policy_row is not None else {}
        allocation = policy.get("allocation_inr")
        reason = None
        if not quantity:
            reason = "CONVERSION_QUANTITY_UNAVAILABLE"
        elif allocation is None or current + held > float(allocation):
            reason = "CONVERSION_STRATEGY_MONEY_LIMIT"
        elif cash < extra:
            reason = "CONVERSION_INSUFFICIENT_CASH"
        at = _now()
        fact = TradeFact("conversion", "conversion", mode, token, exchange, symbol, "MIS", -quantity, at)
        if self.store.resolve_fact_identity(fact, db=db) != PositionKey(mode, "canonical", leg["identity_key"], "MIS"):
            _refuse("CONVERSION_INSTRUMENT_CHANGED")
        preview = dict(quantity_available=available, extra_cash_inr=round(extra, 2), average_cost_inr=average,
                       stop_quantity_removed=quantity, stop_quantity_remaining=leg["net_quantity"] - quantity,
                       protection_notice=STOP_NOTICE, can_convert=reason is None, refusal_code=reason)
        return preview, dict(token=token, snapshot=snapshot, trades=trades,
                             exclusive=exclusive, preview=preview, reference_price=price,
                             prepared_at=at.isoformat()), (old_paper, new_paper, paper_account)

    def _claim(self, db, scope, request, evidence):
        return db.execute(text("""
            INSERT INTO public.strategy_position_conversions
                (id, account_id, strategy_id, owner_id, execution_environment, exchange, tradingsymbol,
                 quantity, idempotency_key, state, evidence)
            VALUES (:id, :account_id, :strategy_id, :owner_id, :execution_environment, :exchange, :tradingsymbol,
                    :quantity, :key, 'sending', CAST(:evidence AS jsonb))
            RETURNING *
        """), {**scope, "id": str(uuid.uuid4()), "exchange": request.exchange,
               "tradingsymbol": request.tradingsymbol, "quantity": request.quantity,
               "key": request.idempotency_key, "evidence": json.dumps(evidence)}).mappings().one()

    def _send(self, scope, request, job):
        from backend.broker_api.orders.service import kite_writer
        from backend.platform.settings import live_entry_lanes_open

        token = kite_writer.ownership_token()
        with self.factory() as guard:
            key = json.dumps([scope["account_id"], scope["strategy_id"], request.idempotency_key])
            _lock_attempt(guard, key)
            previous = self._existing(guard, scope, request)
            if previous:
                return _view(previous)
            # Cash is shared across shares. One conversion can consume it before
            # the next conversion reads Kite's live balance.
            if not _lock_attempt(guard, f"account:{scope['account_id']}", attempt=True):
                _refuse("CONVERSION_IN_PROGRESS")
            with self.factory.begin() as db:
                db.execute(text("SET LOCAL lock_timeout = '2s'"))
                self._guard(db, scope, job)
                account, symbol = scope["account_id"], request.tradingsymbol
                db.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"),
                           {"key": f"account-close-entry:{account}"})
                if db.execute(text("""
                    SELECT 1 FROM public.account_close_operations
                    WHERE account_id = :account AND state IN ('open', 'working')
                """), {"account": account}).first():
                    _refuse("ACCOUNT_CLOSE_IN_PROGRESS")
                if not live_entry_lanes_open(db, lane="cnc"):
                    _refuse("LIVE_CNC_LANE_CLOSED")
                corporate_actions.lock_share(db, account, symbol)
                if pending(db, account, symbol=symbol):
                    _refuse("CONVERSION_IN_PROGRESS")
                if any(admission.open_claims(db, account_id=account, exchange=exchange, tradingsymbol=symbol, product=product)
                       for exchange in corporate_actions.CASH_EXCHANGES for product in ("MIS", "CNC")) or db.execute(text("""
                    SELECT 1 FROM public.reduction_operations
                    WHERE account_id = :account AND tradingsymbol = :symbol AND exchange IN ('NSE', 'BSE')
                      AND product IN ('MIS', 'CNC') AND state IN ('open', 'working', 'uncertain')
                    LIMIT 1
                """), dict(account=account, symbol=symbol)).first():
                    _refuse("CONVERSION_EXIT_IN_FLIGHT")
                preview, evidence, _ = self._prepare(db, scope, request)
                if not preview["can_convert"]:
                    _refuse(preview["refusal_code"])
                _session(request.exchange, _now())
                row = self._claim(db, scope, request, evidence)
                _lock_attempt(guard, row["id"])
            from kiteconnect.exceptions import InputException, KiteException, OrderException, PermissionException, TokenException

            if token is None or kite_writer.ownership_token() is not token:
                return self._finish(row, "refused", reason="KITE_WRITER_NOT_OWNED")
            try:
                result = self.kite.convert_position(
                    exchange=request.exchange, tradingsymbol=symbol, transaction_type="BUY", position_type="day",
                    quantity=request.quantity, old_product="MIS", new_product="CNC",
                )
                if result is False:
                    return self._finish(row, "refused", reason="CONVERSION_KITE_REFUSED")
            except KiteException as exc:
                definite = isinstance(exc, (InputException, OrderException, PermissionException, TokenException))
                if exc.code == 429 or (definite and 400 <= (exc.code or 0) < 500):
                    return self._finish(row, "refused", reason="CONVERSION_KITE_REFUSED")
                return self._recover(row)
            except Exception:
                logger.warning("Kite conversion response lost for %s", row["id"], exc_info=True)
                return self._recover(row)
            # Preserve the reply independently of publication. A restart after
            # this commit can book an acknowledged transfer even with other holders.
            with self.factory.begin() as db:
                db.execute(text("""
                    UPDATE public.strategy_position_conversions
                    SET evidence = evidence || '{"kite_acknowledged": true}'::jsonb WHERE id = :id
                """), {"id": row["id"]})
            return self._finish(row, "converted")

    def _paper(self, scope, request, job):
        from backend.paper_runtime.models import PaperPosition
        from backend.paper_runtime.repository import PaperRepositoryUnitOfWork

        account, strategy = scope["account_id"], scope["strategy_id"]
        with self.factory() as db:
            self._guard(db, scope, job)
            previous = self._existing(db, scope, request)
            if previous:
                return _view(previous)
            if db.execute(text("""
                SELECT 1 FROM public.paper_orders WHERE account_scope = :account
                  AND exchange = :exchange AND tradingsymbol = :symbol AND product IN ('MIS', 'CNC')
                  AND status IN ('pending', 'open', 'partially_filled') LIMIT 1
            """), dict(account=account, exchange=request.exchange, symbol=request.tradingsymbol)).first():
                _refuse("CONVERSION_EXIT_IN_FLIGHT")
            uow = PaperRepositoryUnitOfWork(repository=self.paper.repository, db=db)
            preview, evidence, (mis, cnc, funds) = self._prepare(db, scope, request, uow=uow)
            if not preview["can_convert"]:
                _refuse(preview["refusal_code"])
            row = self._claim(db, scope, request, evidence)
            token, quantity = evidence["token"], request.quantity
            price = Decimal(str(evidence["reference_price"]))
            basis = Decimal(str(preview["average_cost_inr"]))
            released = self.paper._position_margin_in_use(mis, instrument_type="EQ", reference_price=price)
            released *= Decimal(quantity) / Decimal(mis.net_quantity)
            required = price * quantity
            cnc = cnc or PaperPosition(account_scope=account, exchange=request.exchange, instrument_token=token,
                                       tradingsymbol=request.tradingsymbol, product="CNC")
            for position, delta, margin_delta in ((mis, -quantity, -released), (cnc, quantity, required)):
                old_margin = self.paper._position_margin_in_use(position, instrument_type="EQ", reference_price=price)
                remaining = position.net_quantity + delta
                average = (position.net_quantity * position.average_price + delta * basis) / remaining if remaining else 0
                if remaining and average <= 0:
                    _refuse("CONVERSION_COST_UNVERIFIED")
                uow.upsert_position(position.model_copy(update={
                    "net_quantity": remaining, "average_price": average,
                    "unrealized_pnl": (price - average) * remaining, "updated_at": _now(),
                    "metadata": {**position.metadata, "margin_in_use": str(old_margin + margin_delta),
                                 "last_price": str(price), "instrument_type": "EQ"},
                }))
            runs = self.store.bound_run_ids(account_id=account, strategy_id=strategy, execution_environment="paper", db=db)
            remaining = quantity
            for lot in uow.list_open_position_lots(account, instrument_token=token, product="MIS"):
                if self.paper._strategy_identity(lot.metadata) not in runs:
                    continue
                moved = min(remaining, lot.remaining_quantity)
                left = lot.remaining_quantity - moved
                uow.upsert_position_lot(lot.model_copy(update={"remaining_quantity": left, "closed_at": None if left else _now()}))
                uow.upsert_position_lot(lot.model_copy(update={
                    "lot_id": f"{row['id']}:{lot.lot_id}", "product": "CNC", "open_quantity": moved,
                    "remaining_quantity": moved, "entry_price": basis, "closed_at": None,
                    "metadata": {**lot.metadata, "strategy_id": strategy},
                }))
                remaining -= moved
                if not remaining:
                    break
            if remaining:
                _refuse("CONVERSION_PAPER_POSITION_UNAVAILABLE")
            self.paper._apply_account_delta_uow(
                uow, funds, reserve_delta=required - released, reserve_entry=row["id"], reference_type="conversion",
            )
            return self._publish(db, row, "converted")

    def unknown(self, scope):
        """Conversions whose outcome only the owner can settle."""
        with self.factory() as db:
            rows = db.execute(text("""
                SELECT * FROM public.strategy_position_conversions
                WHERE account_id = :account_id AND strategy_id = :strategy_id AND owner_id = :owner_id
                  AND execution_environment = 'live' AND state = 'unknown' ORDER BY created_at
            """), scope).mappings().all()
        return [_view(row) for row in rows]

    def resolve(self, scope, conversion_id, resolution):
        """Record the owner's verified broker outcome without issuing a write to Kite."""
        if not resolution.evidence.strip():
            _refuse("CONVERSION_RESOLUTION_EVIDENCE_REQUIRED")
        with self.factory() as guard:
            if not _lock_attempt(guard, conversion_id, attempt=True):
                _refuse("CONVERSION_IN_PROGRESS")
            row = guard.execute(text("""
                SELECT * FROM public.strategy_position_conversions
                WHERE id = :id AND account_id = :account_id AND strategy_id = :strategy_id
                  AND owner_id = :owner_id AND execution_environment = :execution_environment
            """), {**scope, "id": conversion_id}).mappings().first()
            if row is None:
                raise OrderNotSent(404, {"code": "CONVERSION_NOT_FOUND"})
            if row["state"] not in ("unknown", "sending"):
                _refuse("CONVERSION_NOT_UNKNOWN")
            if row["evidence"].get("kite_acknowledged"):
                return self._finish(row, "converted")
            return self._finish(
                row, "converted" if resolution.converted else "refused",
                reason=None if resolution.converted else "CONVERSION_OWNER_VERIFIED_NO_CHANGE",
                proof={"owner_evidence": resolution.evidence.strip(), "resolved_by": scope["owner_id"]},
            )

    def _finish(self, row, state, *, reason=None, proof=None):
        if state == "converted":
            # Kite fill times are whole seconds. An order sent after this transfer
            # must replay after it even when the conversion call returns quickly.
            at = datetime.fromisoformat(row["evidence"]["prepared_at"])
            next_second = at.replace(microsecond=0) + timedelta(seconds=1)
            remaining = (next_second - _now()).total_seconds()
            if 0 < remaining <= 1:
                sleep(remaining)
        with self.factory() as db:
            return self._publish(db, row, state, reason=reason, proof=proof)

    def _publish(self, db, row, state, *, reason=None, proof=None):
        changed = db.execute(text("""
            UPDATE public.strategy_position_conversions
            SET state = :state, reason = :reason, updated_at = clock_timestamp(),
                evidence = evidence || CAST(:proof AS jsonb)
            WHERE id = :id RETURNING *
        """), dict(id=row["id"], state=state, reason=reason, proof=json.dumps(proof or {}))).mappings().one()
        if state != "converted":
            db.commit()
            return _view(changed)
        evidence = row["evidence"]
        account, strategy, mode = (row[key] for key in ("account_id", "strategy_id", "execution_environment"))
        at = datetime.fromisoformat(evidence["prepared_at"])
        db.add(StrategyAttributionAdjustment(
            adjustment_id=row["id"], account_id=account, adjustment_kind="owner_reclassification",
            reason_code=REASON, created_by=row["owner_id"],
            evidence={"environment": mode, "average_cost": evidence["preview"]["average_cost_inr"]},
        ))
        db.flush()
        for line, product, delta in ((1, "MIS", -row["quantity"]), (2, "CNC", row["quantity"])):
            db.add(StrategyAttributionAdjustmentLine(
                adjustment_id=row["id"], line_no=line, strategy_id=strategy, owner_id=row["owner_id"],
                account_id=account, instrument_token=evidence["token"], exchange=row["exchange"],
                tradingsymbol=row["tradingsymbol"], product=product, quantity_delta=delta, effective_at=at,
            ))
        db.flush()
        db.execute(text("""
            UPDATE public.algo_worker_runs r
            SET runtime_state_json = runtime_state_json || '{"mis_conversion": true}'::jsonb
            FROM public.strategy_run_bindings b
            WHERE b.strategy_run_id = r.strategy_run_id AND b.strategy_id = :strategy
              AND b.account_id = :account AND b.execution_environment = :mode AND r.status IN ('open', 'exiting')
        """), dict(strategy=strategy, account=account, mode=mode))
        fold, _ = self.attribution._snapshot_pipeline(account, strategy, mode)
        self.store.recompute_publish(account_id=account, strategy_id=strategy, execution_environment=mode,
                                     resolve_and_fold=fold, db=db)
        return _view(changed)

    def _recover(self, row):
        evidence = row["evidence"]
        if evidence.get("kite_acknowledged"):
            return self._finish(row, "converted")
        at = datetime.fromisoformat(evidence["prepared_at"])
        if _now().astimezone(IST).date() == at.astimezone(IST).date():
            try:
                positions, trades, _ = _snapshot(self.kite, row["exchange"], row["tradingsymbol"], evidence["token"])
            except Exception:
                logger.warning("Could not verify conversion %s against Kite", row["id"], exc_info=True)
            else:
                expected = {key: qty + (row["quantity"] if key.endswith("CNC") else -row["quantity"])
                            for key, qty in evidence["snapshot"].items()}
                unchanged = trades == evidence["trades"]
                if evidence["exclusive"] and unchanged and positions == expected:
                    return self._finish(row, "converted", proof={"recovered_from": positions})
                # Waiting longer would leave the shares without their stop. A conversion that
                # still lands later is safe: an MIS exit never exceeds Kite's MIS position.
                if unchanged and positions == evidence["snapshot"] and _now() - at >= NOT_APPLIED_AFTER:
                    alert_owner_nowait(
                        key=f"conversion-not-applied:{row['id']}", title="Shares were not converted to delivery",
                        message=f"Kite still shows the {row['quantity']} {row['tradingsymbol']} as intraday. "
                                "The stop and the sell before market close apply to them again.")
                    return self._finish(row, "refused", reason="CONVERSION_NOT_APPLIED", proof={"recovered_from": positions})
        result = self._finish(row, "unknown", reason="CONVERSION_OUTCOME_UNKNOWN")
        if row["state"] != "unknown":
            alert_owner_nowait(key=f"conversion:{row['id']}", title="Kite conversion outcome unknown",
                               message=f"Check the MIS to CNC conversion of {row['quantity']} {row['tradingsymbol']} in Kite.")
        return result

    def recover_pending(self, account):
        with self.factory() as db:
            rows = db.execute(text("""
                SELECT * FROM public.strategy_position_conversions
                WHERE account_id = :account AND execution_environment = 'live' AND state IN ('sending', 'unknown')
                  AND (state = 'sending' OR created_at >= date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata')
                ORDER BY updated_at LIMIT 4
            """), {"account": account}).mappings().all()
        for candidate in rows:
            with self.factory() as guard:
                if _lock_attempt(guard, candidate["id"], attempt=True):
                    row = guard.execute(text("SELECT * FROM public.strategy_position_conversions WHERE id = :id"),
                                        {"id": candidate["id"]}).mappings().one()
                    if row["state"] in ("sending", "unknown"):
                        self._recover(row)


def _lock_attempt(db, operation, *, attempt=False):
    lock = "pg_try_advisory_xact_lock" if attempt else "pg_advisory_xact_lock"
    return db.scalar(text(f"SELECT {lock}(hashtextextended(:key, 0))"), {"key": f"conversion:{operation}"})


def conversions(db, *, account=None, strategy=None, environment=None):
    """Read the two sides of each immutable position transfer."""
    if db.get_bind().dialect.name != "postgresql":
        return []
    return db.execute(text("""
        SELECT l.*, a.evidence ->> 'environment' AS environment,
               CAST(a.evidence ->> 'average_cost' AS double precision) AS average_cost
        FROM public.strategy_attribution_adjustments a
        JOIN public.strategy_attribution_adjustment_lines l USING (adjustment_id)
        WHERE a.reason_code = :reason
          AND (CAST(:account AS text) IS NULL OR l.account_id = :account)
          AND (CAST(:strategy AS text) IS NULL OR l.strategy_id = :strategy)
          AND (CAST(:environment AS text) IS NULL OR a.evidence ->> 'environment' = :environment)
        ORDER BY l.effective_at, l.adjustment_id, l.line_no
    """), dict(reason=REASON, account=account, strategy=strategy, environment=environment)).mappings().all()
