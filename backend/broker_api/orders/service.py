import asyncio
import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from time import monotonic
from typing import Any, Callable, Dict, List, Optional

import requests
from fastapi import HTTPException, Request, Response
from kiteconnect import KiteConnect
try:
    from kiteconnect.exceptions import InputException as KiteInputException
    from kiteconnect.exceptions import KiteException, TokenException as KiteTokenException
except ImportError:  # pragma: no cover - test stubs replace kiteconnect with a bare module

    class KiteException(Exception):
        pass

    class KiteInputException(KiteException):
        """Stand-in so the module imports where kiteconnect is stubbed."""

    class KiteTokenException(KiteException):
        pass
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal, get_db
from backend.broker_api.core.redis_events import get_redis, publish_event, pubsub_iter
from backend.broker_api.instruments.instruments_repository import InstrumentsRepository
from backend.broker_api.orders import admission
from backend.broker_api.orders.live_order_intents import make_client_order_ref
from backend.broker_api.orders.models import *
from backend.broker_api.orders.order_runtime import PositionPnL, order_event_runtime, realtime_positions_service
from backend.broker_api.orders.worker_execution_links import worker_execution_links_store
from backend.broker_api.orders.writer import (
    IDEMPOTENCY_MARGIN_SECONDS,
    IDEMPOTENCY_PROCESSING_TTL_SECONDS,
    KiteWriteNotSent,
    OrderNotSent,
    WritePriority,
    kite_writer,
)
from backend.broker_api.session.kite_session import KITE_HTTP_TIMEOUT_SECONDS, KiteSession, get_kite, get_kite_session_id, get_session_account_id, get_client_account_id

logger = logging.getLogger(__name__)
logger = logging.getLogger(__name__)

API_KEY = os.getenv("KITE_API_KEY")

IDEMPOTENCY_COMPLETED_TTL_SECONDS = max(
    IDEMPOTENCY_PROCESSING_TTL_SECONDS,
    int(os.getenv("KITE_ORDER_IDEMPOTENCY_COMPLETED_TTL_SECONDS", "300")),
)

def get_correlation_id(request: Request) -> str:
    """Dependency to get or generate a correlation ID."""
    corr_id = request.headers.get("X-Correlation-ID")
    if not corr_id:
        corr_id = str(uuid.uuid4())
    return corr_id


def default_market_protection() -> int:
    """The platform default market-protection value for a MARKET / SL-M order.

    Kite refuses a MARKET order sent through the API without market protection
    (``InputException``: "Market orders without market protection are not allowed
    via API"), so the broker boundary supplies one when the caller did not choose
    it. ``-1`` lets Kite pick the band automatically - the same value the
    protection exits already use. An unparseable or out-of-range override is a
    warning plus the ``-1`` default, never an error: a live entry must not fail
    because an operator typed the env var wrong.
    """
    raw = os.getenv("KITE_DEFAULT_MARKET_PROTECTION")
    if raw is None or str(raw).strip() == "":
        return -1
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning("Invalid KITE_DEFAULT_MARKET_PROTECTION %r; using -1", raw)
        return -1
    if not (-1 <= value <= 100):
        logger.warning("Out-of-range KITE_DEFAULT_MARKET_PROTECTION %r; using -1", raw)
        return -1
    return value


class BrokerOrderRejected(HTTPException):
    """A DEFINITE broker refusal: the request never became an order.

    Kite answers a validation failure (for example a MARKET order without market
    protection) with HTTP 400 and names no order id. That is a rejection, not
    transport uncertainty - the order was never created - so the live path may
    settle the step instead of holding capacity against an order that does not
    exist. The ``definite_rejection`` flag carries that meaning to the caller
    explicitly; the broker's own message travels as ``detail`` and is never
    string-matched to decide anything.
    """

    def __init__(self, detail: str, *, broker_code: Optional[str] = None) -> None:
        super().__init__(status_code=400, detail=detail)
        self.definite_rejection = True
        self.broker_code = broker_code


async def run_kite_write_action(
    action_name: str,
    corr_id: str,
    func: Callable[[], Any],
    *,
    meta: Optional[Dict[str, Any]] = None,
    priority: WritePriority = "normal",
    deadline: float | None = None,
    before_send=None,
) -> Any:
    options = {"before_send": before_send} if before_send is not None else {}
    return await kite_writer.execute(action_name, corr_id, func, meta=meta, priority=priority, deadline=deadline, **options)


class OrdersService:
    def _log_context(self, corr_id: str, kite: KiteConnect, **kwargs) -> Dict[str, Any]:
        """Builds a structured log context."""
        session_id = kite.access_token[-6:] if kite.access_token else "unknown"
        context = {"correlation_id": corr_id, "session_suffix": session_id}
        context.update(kwargs)
        return context

    def _idempotency_redis_key(self, session_id: str, idempotency_key: str) -> str:
        return f"idempotency:place_order:{session_id}:{idempotency_key}"

    def _idempotency_body_hash(self, req: PlaceOrderRequest) -> str:
        normalized_body = json.dumps(req.model_dump(exclude_none=True), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(normalized_body.encode("utf-8")).hexdigest()

    async def _begin_idempotent_order(
        self,
        redis_client,
        session_id: str,
        idempotency_key: str,
        body_hash: str,
        response: Optional[Response],
        log_ctx: Dict[str, Any],
    ) -> tuple[str, str | None, PlaceOrderResponse | None]:
        redis_key = self._idempotency_redis_key(session_id, idempotency_key)
        now = datetime.now(timezone.utc).isoformat()
        pending_payload = json.dumps(
            {
                "status": "processing",
                "claim_token": uuid.uuid4().hex,
                "body_hash": body_hash,
                "created_at": now,
                "updated_at": now,
            }
        )

        claimed = await redis_client.set(redis_key, pending_payload, ex=IDEMPOTENCY_PROCESSING_TTL_SECONDS, nx=True)
        if claimed:
            return redis_key, pending_payload, None

        current_raw = await redis_client.get(redis_key)
        if not current_raw:
            raise HTTPException(status_code=503, detail="Unable to confirm idempotency state. Please retry.")

        try:
            current = json.loads(current_raw)
        except Exception:
            raise HTTPException(status_code=503, detail="Invalid idempotency state. Please retry.")

        if current.get("body_hash") != body_hash:
            raise HTTPException(status_code=409, detail="This idempotency key was already used for a different order request.")

        status = current.get("status")
        if status == "completed" and current.get("order_id"):
            order_id = current["order_id"]
            logger.info("Idempotent replay", extra={**log_ctx, "replay": True, "order_id": order_id})
            if response:
                response.headers["Idempotent-Replay"] = "true"
            return redis_key, None, PlaceOrderResponse(order_id=order_id)

        raise HTTPException(
            status_code=409,
            detail="An order with this idempotency key is already processing or awaiting verification.",
        )

    async def _store_completed_idempotent_order(self, redis_client, redis_key: str, body_hash: str, order_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(
            {
                "status": "completed",
                "body_hash": body_hash,
                "order_id": order_id,
                "updated_at": now,
            }
        )
        await redis_client.set(redis_key, payload, ex=IDEMPOTENCY_COMPLETED_TTL_SECONDS)

    async def _store_uncertain_idempotent_order(self, redis_client, redis_key: str, body_hash: str, detail: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(
            {
                "status": "unknown",
                "body_hash": body_hash,
                "detail": detail[:500],
                "updated_at": now,
            }
        )
        await redis_client.set(redis_key, payload, ex=IDEMPOTENCY_COMPLETED_TTL_SECONDS)

    async def _clear_idempotent_order(self, redis_client, redis_key: str, pending_payload: str) -> None:
        # A delayed waiter must never delete a replacement claim.
        await redis_client.eval(
            """
            if redis.call('GET', KEYS[1]) == ARGV[1] then
                return redis.call('DEL', KEYS[1])
            end
            return 0
            """,
            1,
            redis_key,
            pending_payload,
        )

    def _raw_request(self, method: str, url: str, kite: KiteConnect, corr_id: str, **kwargs) -> Any:
        headers = {
            "X-Kite-Version": "3",
            "Authorization": f"token {API_KEY}:{kite.access_token}",
            "X-Correlation-ID": corr_id
        }
        if 'json' in kwargs:
            headers['Content-Type'] = 'application/json'

        log_ctx = self._log_context(corr_id, kite, method=method, url=url)
        logger.info(f"Raw request sent", extra=log_ctx)

        try:
            if method != "GET":
                kwargs.setdefault("timeout", KITE_HTTP_TIMEOUT_SECONDS)
            resp = requests.request(method, url, headers=headers, **kwargs)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code
            detail = f"Provider error: {e.response.text}"
            logger.error(f"Raw request HTTP error", extra={**log_ctx, "status_code": status_code, "detail": detail})
            if status_code in [400, 404, 409]:
                raise HTTPException(status_code=status_code, detail=detail)
            elif status_code in [502, 503, 504]:
                 raise HTTPException(status_code=status_code, detail="Provider timeout or downtime.")
            else:
                raise HTTPException(status_code=502, detail=detail)
        except Exception as e:
            logger.error(f"Raw request failed", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail="An unexpected error occurred with the provider.")

    async def place_order(
        self,
        kite: KiteConnect,
        req: PlaceOrderRequest,
        corr_id: str,
        idempotency_key: Optional[str] = None,
        session_id: Optional[str] = None,
        response: Optional[Response] = None,
        basket_execution_id: Optional[str] = None,
        basket_leg_index: Optional[int] = None,
        *,
        priority: WritePriority = "normal",
        purpose: str = "other",
        claim_source: str = "orders_service",
        allow_unattributed: bool = False,
        on_claim=None,
        send_guard=None,
        before_send=None,
        recovery_key: Optional[str] = None,
    ) -> PlaceOrderResponse:
        log_ctx = self._log_context(corr_id, kite, variety=req.variety.value, symbol=req.tradingsymbol)
        redis_client = None
        cache_key = None
        body_hash = None
        pending_payload = None
        claim_deadline = None
        attribution = None
        intent_created = False
        claim_id = None
        
        if idempotency_key and session_id:
            try:
                redis_client = get_redis()
                body_hash = self._idempotency_body_hash(req)
                # Include all pre-enqueue work in the processing claim's lifetime.
                claim_deadline = (
                    monotonic() + IDEMPOTENCY_PROCESSING_TTL_SECONDS
                    - KITE_HTTP_TIMEOUT_SECONDS - IDEMPOTENCY_MARGIN_SECONDS
                )
                cache_key, pending_payload, replay_response = await self._begin_idempotent_order(
                    redis_client,
                    session_id,
                    # A proven-unsent dispatcher retry can outlive the dead
                    # process's Redis entry. The durable intent keeps its step key.
                    f"{idempotency_key}:{recovery_key}" if recovery_key else idempotency_key,
                    body_hash,
                    response,
                    log_ctx,
                )
                if replay_response:
                    return replay_response
            except HTTPException:
                raise
            except Exception as e:
                logger.error("Redis idempotency guard failed", extra={**log_ctx, "error": str(e)}, exc_info=True)
                raise HTTPException(status_code=503, detail="Idempotency service unavailable. Please retry.")

        logger.info("Placing new order", extra=log_ctx)
        try:
            params = req.model_dump(exclude_none=True)
            attribution_payload = params.pop("attribution", None)
            account_id = await asyncio.to_thread(get_client_account_id, kite, session_factory=SessionLocal)
            if attribution_payload or (session_id and not allow_unattributed):
                from backend.broker_api.orders.live_order_intents import create_live_order_intent, validate_live_order_attribution
                from backend.execution_accounting.kite_costs import build_live_order_cost_contract

                attribution = validate_live_order_attribution({"attribution": attribution_payload or {}})
                if idempotency_key and not attribution.idempotency_key:
                    attribution.idempotency_key = idempotency_key
                params["tag"] = attribution.client_order_ref
                cost_contract = {}
                if account_id and attribution.account_ref == account_id:
                    quote_payload = {key: value for key, value in params.items() if key != "tag"}
                    quote_work = asyncio.to_thread(
                        build_live_order_cost_contract, kite=kite, orders_service=self,
                        order=quote_payload, corr_id=corr_id,
                    )
                    if priority == "reduction":
                        try:
                            quote = await asyncio.wait_for(quote_work, timeout=2)
                        except TimeoutError:
                            from backend.execution_accounting.contracts import ChargesStatus, ExecutionCostContract

                            quote = ExecutionCostContract(
                                charges_status=ChargesStatus.UNAVAILABLE, raw={"error": "Kite cost quote timed out"},
                            )
                    else:
                        quote = await quote_work
                    cost_contract = quote.journal_payload()
                bracket_intent_id = None
                if isinstance(attribution_payload, dict):
                    bracket_intent_id = (
                        attribution_payload.get("bracket_intent_id")
                        or (attribution_payload.get("metadata") or {}).get("bracket_intent_id")
                    )
                await asyncio.to_thread(
                    create_live_order_intent, attribution=attribution,
                    cost_contract=cost_contract,
                    idempotency_key=idempotency_key,
                    basket_execution_id=basket_execution_id,
                    basket_leg_index=basket_leg_index,
                    bracket_intent_id=str(bracket_intent_id or "").strip() or None,
                )
                intent_created = True
            if not account_id or (attribution and attribution.account_ref != account_id):
                raise OrderNotSent(409, "ACCOUNT_NOT_RECONCILED")
            if not params.get("tag"):
                params["tag"] = make_client_order_ref("")
            if purpose == "entry":
                from backend.platform import trading_readiness

                ready, _ = await trading_readiness.entry_gate()
                if not ready:
                    raise OrderNotSent(503, "LIVE_ENTRY_NOT_READY")
            owner_token = kite_writer.ownership_token()
            if owner_token is None:
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")
            sliced = params.get("autoslice") is True
            insert = asyncio.create_task(asyncio.to_thread(
                self._claim_placement, account_id, attribution.account_ref if attribution else None,
                params, purpose=purpose, priority=priority, source=claim_source, autoslice=sliced,
                **({"on_claim": on_claim} if on_claim is not None else {}),
            ))
            try:
                claim_id = await asyncio.shield(insert)
            except asyncio.CancelledError:
                claim_id = await insert
                await self._finish_claim(claim_id, "not_sent")
                raise
            if kite_writer.ownership_token() is not owner_token:
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")

            if (
                claim_source == "hosted_adapter" and attribution and attribution.entry_surface == "hosted_plan"
                and req.product.value == "CNC" and req.transaction_type.value == "SELL"
            ):
                # The writer runs this check right before the order leaves.
                if before_send is None:
                    raise OrderNotSent(409, "Kite holdings could not be verified for this sell")

            variety = params.pop('variety')
            variety_value = variety.value if isinstance(variety, Variety) else str(variety)
            # Kite rejects a MARKET / SL-M order that carries no market protection,
            # so the boundary supplies the platform default when the caller left it
            # unset. An explicit value is kept exactly as given, and LIMIT / SL are
            # never touched. This sits before BOTH send paths below so the plain
            # ``kite.place_order`` and the autoslice ``order.place`` POST send the
            # identical payload.
            if req.order_type in (OrderType.MARKET, OrderType.SL_M) and req.market_protection is None:
                params["market_protection"] = default_market_protection()
            if "autoslice" in params:
                # Kite documents the value as the literal ``true``/``false``.
                params["autoslice"] = "true" if params["autoslice"] else "false"
                # The installed KiteConnect.place_order signature predates
                # autoslice. This is exactly the underlying order.place POST
                # that method builds, with the model-validated field preserved.
                send_order = lambda: kite._post(
                    "order.place",
                    url_args={"variety": variety_value},
                    params=params,
                )
            else:
                send_order = lambda: kite.place_order(
                    variety=variety_value, **params
                )

            strategy_mis_exit = (
                purpose == "other" and priority == "reduction"
                and admission.is_strategy_mis_exit(getattr(req.product, "value", req.product), claim_source)
            )

            def guarded_send():
                if send_guard is not None:
                    send_guard()
                if strategy_mis_exit:
                    from backend.strategies.mis_squareoff import check_live_exit_size

                    check_live_exit_size(
                        SessionLocal,
                        account_id=account_id,
                        run_id=str(attribution.strategy_run_id) if attribution else "",
                        exchange=req.exchange.value,
                        symbol=req.tradingsymbol,
                        signed_quantity=req.quantity if req.transaction_type.value == "BUY" else -req.quantity,
                        require_binding=claim_source == "hosted_adapter",
                        target_quantity=attribution.metadata.get("mis_target_quantity") if attribution else None,
                    )
                return send_order()

            try:
                broker_reply = await run_kite_write_action(
                    "place_order",
                    corr_id,
                    guarded_send if strategy_mis_exit or send_guard is not None else send_order,
                    meta=log_ctx,
                    priority=priority,
                    deadline=claim_deadline,
                    **({"before_send": before_send} if before_send is not None else {}),
                )
            except asyncio.CancelledError:
                # The writer propagates cancellation only before callback handoff.
                await self._finish_claim(claim_id, "not_sent")
                raise
            except KiteException as exc:
                if getattr(exc, "code", None) == 429:
                    raise BrokerOrderRejected(str(exc), broker_code="RATE_LIMIT") from exc
                if purpose == "reduction" and isinstance(exc, KiteTokenException) and exc.code == 403:
                    raise BrokerOrderRejected(str(exc), broker_code="SESSION_INVALID") from exc
                if not isinstance(exc, KiteInputException):
                    raise
                # The order was NEVER created: Kite refused the request itself.
                # Raise the typed rejection so the caller can settle the step as
                # ``rejected`` instead of reading a definite refusal as an unknown
                # transport outcome.
                logger.warning(
                    "Kite rejected the order request",
                    extra={**log_ctx, "error": str(exc)},
                )
                raise BrokerOrderRejected(str(exc)) from exc
            receipt = admission.parse_autoslice_receipt(broker_reply) if sliced else None
            if receipt and receipt.kind == "rejected":
                raise BrokerOrderRejected("Kite refused every autoslice child")
            if receipt:
                order_id = receipt.parent_id or (receipt.children[0] if receipt.children else "")
            elif isinstance(broker_reply, dict):
                order_id = broker_reply.get("order_id")
            else:
                order_id = broker_reply
            if not isinstance(order_id, str) or not order_id.strip():
                raise HTTPException(502, "Kite placement response had no verified order id")
            await self._record_accepted_claim(claim_id, order_id, receipt)
            log_ctx["order_id"] = order_id
            if attribution and attribution.client_order_ref:
                try:
                    await asyncio.to_thread(
                        self._record_live_acceptance, attribution, order_id, params,
                        basket_execution_id, basket_leg_index,
                    )
                except Exception:
                    logger.exception("Failed to mark live order accounting state after broker success", extra=log_ctx)

            if redis_client and cache_key and body_hash:
                try:
                    await self._store_completed_idempotent_order(redis_client, cache_key, body_hash, order_id)
                    logger.info("Cached new order for idempotency", extra=log_ctx)
                except Exception as e:
                    logger.error("Redis SET failed for idempotency cache", extra={**log_ctx, "error": str(e)}, exc_info=True)

            logger.info("Order placed successfully", extra=log_ctx)
            return PlaceOrderResponse(order_id=order_id)
        except HTTPException as e:
            not_sent = isinstance(e, OrderNotSent)
            rejected = e.status_code in {400, 401, 403, 404, 422}
            if claim_id:
                status = e.broker_code if isinstance(e, BrokerOrderRejected) else None
                await self._finish_claim(
                    claim_id, "not_sent" if not_sent else "rejected" if rejected else "unknown",
                    **({"broker_status": status} if status else {}),
                )
            if intent_created and (not_sent or rejected or e.status_code == 409):
                try:
                    from backend.broker_api.orders.live_order_intents import mark_live_order_intent_failed

                    await asyncio.to_thread(
                        mark_live_order_intent_failed,
                        client_order_ref=attribution.client_order_ref,
                        error={
                            "status_code": e.status_code,
                            "detail": e.detail,
                            **({"not_sent": True} if not_sent else {}),
                        },
                    )
                except Exception as mark_error:
                    logger.error("Failed to mark live order intent failed", extra={**log_ctx, "error": str(mark_error)}, exc_info=True)
            if redis_client and cache_key:
                try:
                    if not_sent or e.status_code in {400, 401, 403, 404, 409, 422}:
                        await self._clear_idempotent_order(redis_client, cache_key, pending_payload)
                    else:
                        await self._store_uncertain_idempotent_order(redis_client, cache_key, body_hash or "", str(e.detail))
                except Exception as redis_error:
                    logger.error("Failed to update idempotency state after HTTP error", extra={**log_ctx, "error": str(redis_error)}, exc_info=True)
            raise
        except Exception as e:
            if claim_id:
                await self._finish_claim(claim_id, "unknown")
            if intent_created:
                try:
                    from backend.broker_api.orders.live_order_intents import mark_live_order_intent_failed

                    await asyncio.to_thread(
                        mark_live_order_intent_failed,
                        client_order_ref=attribution.client_order_ref,
                        error={"error": str(e)},
                    )
                except Exception as mark_error:
                    logger.error("Failed to mark live order intent failed", extra={**log_ctx, "error": str(mark_error)}, exc_info=True)
            if redis_client and cache_key:
                try:
                    await self._store_uncertain_idempotent_order(redis_client, cache_key, body_hash or "", str(e))
                except Exception as redis_error:
                    logger.error("Failed to update idempotency state after exception", extra={**log_ctx, "error": str(redis_error)}, exc_info=True)
            logger.error("Failed to place order", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=500, detail=str(e))

    @staticmethod
    def _record_live_acceptance(attribution, order_id, params, basket_execution_id, basket_leg_index):
        from backend.broker_api.orders.autoslice import recover_autoslice_children
        from backend.broker_api.orders.live_order_intents import mark_live_order_intent_placed, seed_live_order_state_projection

        mark_live_order_intent_placed(client_order_ref=attribution.client_order_ref, broker_order_id=order_id)
        seed_live_order_state_projection(
            account_id=attribution.account_ref, broker_order_id=order_id, status="PLACED", order_payload=params,
        )
        worker_execution_links_store.upsert_order_link(
            strategy_run_id=str(attribution.strategy_run_id),
            account_id=str(attribution.account_ref),
            broker_order_id=order_id,
            client_order_ref=str(attribution.client_order_ref),
            basket_execution_id=basket_execution_id,
            basket_leg_index=basket_leg_index,
        )
        if params.get("autoslice") == "true":
            recover_autoslice_children(
                SessionLocal, account_id=str(attribution.account_ref),
                run_id=str(attribution.strategy_run_id), parent_order_id=order_id,
            )

    def _claim_placement(self, account_id, attributed_account, params, *, purpose, priority, source, autoslice, on_claim=None):
        try:
            with SessionLocal.begin() as db:
                admission.verify_account(db, account_id, attributed_account)
                claim_id = admission.claim_write(
                    db, account_id=account_id, exchange=getattr(params["exchange"], "value", params["exchange"]).upper(),
                    tradingsymbol=str(params["tradingsymbol"]).upper(), product=getattr(params["product"], "value", params["product"]).upper(),
                    side=getattr(params["transaction_type"], "value", params["transaction_type"]).upper(), quantity=params["quantity"],
                    purpose=purpose, priority=priority, client_order_ref=params["tag"], source=source, autoslice=autoslice,
                )
                if on_claim is not None:
                    on_claim(db, claim_id)
                return claim_id
        except OrderNotSent:
            raise
        except Exception as exc:
            logger.exception("Could not establish the Kite placement claim")
            raise OrderNotSent(503, "KITE_WRITE_CLAIM_UNAVAILABLE") from exc

    @staticmethod
    async def _finish_claim(claim_id, state, *, broker_status=None):
        def update():
            with SessionLocal.begin() as db:
                admission.mark_claim(db, claim_id, state=state, broker_status=broker_status)

        try:
            await asyncio.to_thread(update)
        except Exception:
            logger.exception("Could not record Kite claim outcome", extra={"claim_id": claim_id})

    @staticmethod
    async def _record_accepted_claim(claim_id, order_id, receipt):
        def update():
            with SessionLocal.begin() as db:
                admission.record_accepted(db, claim_id, order_id, receipt)

        try:
            await asyncio.to_thread(update)
        except Exception:
            logger.exception("Kite accepted an order but its claim update failed", extra={"order_id": order_id})

    def orders(self, kite: KiteConnect, corr_id: str) -> List[Order]:
        log_ctx = self._log_context(corr_id, kite)
        logger.info("Retrieving all orders", extra=log_ctx)
        try:
            order_list = kite.orders()
            return [Order.model_validate(o) for o in order_list]
        except Exception as e:
            logger.error("Failed to retrieve orders", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail="Failed to retrieve orders from provider.")

    def order_history(self, kite: KiteConnect, order_id: str, corr_id: str) -> List[OrderHistoryRecord]:
        log_ctx = self._log_context(corr_id, kite, order_id=order_id)
        logger.info("Retrieving order history", extra=log_ctx)
        try:
            history = kite.order_history(order_id)
            if not history:
                raise HTTPException(status_code=404, detail=f"Order '{order_id}' not found.")
            return [OrderHistoryRecord.model_validate(h) for h in history]
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Failed to retrieve order history", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail=f"Failed to retrieve order history for {order_id}.")

    def order_snapshot(self, kite: KiteConnect, order_id: str, corr_id: str) -> Any:
        log_ctx = self._log_context(corr_id, kite, order_id=order_id)
        logger.info("Fetching order snapshot", extra=log_ctx)
        try:
            todays_orders = kite.orders()
            for order in todays_orders:
                if order.get("order_id") == order_id:
                    logger.info("Found order in today's book", extra=log_ctx)
                    return Order.model_validate(order)
            
            logger.warning("Order not in book, falling back to history", extra=log_ctx)
            history = kite.order_history(order_id)
            if history:
                last_record = history[-1]
                last_record_dict = last_record.copy()
                last_record_dict["fallback"] = True
                logger.info("Found order in history", extra=log_ctx)
                return Order.model_validate(last_record_dict)

            raise HTTPException(status_code=404, detail=f"Order '{order_id}' not found.")
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Failed to get order snapshot", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail=f"Failed to retrieve snapshot for order {order_id}.")

    def order_trades(self, kite: KiteConnect, order_id: str, corr_id: str) -> List[Trade]:
        log_ctx = self._log_context(corr_id, kite, order_id=order_id)
        logger.info("Retrieving order trades", extra=log_ctx)
        try:
            trades = kite.order_trades(order_id)
            return [Trade.model_validate(t) for t in trades]
        except Exception as e:
            logger.error("Failed to retrieve trades for order", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if "not found" in str(e).lower():
                raise HTTPException(status_code=404, detail=f"No trades found for order '{order_id}'.")
            raise HTTPException(status_code=502, detail=f"Failed to retrieve trades for order {order_id}.")

    def trades(self, kite: KiteConnect, corr_id: str) -> List[Trade]:
        log_ctx = self._log_context(corr_id, kite)
        logger.info("Retrieving all trades", extra=log_ctx)
        try:
            trade_list = kite.trades()
            return [Trade.model_validate(t) for t in trade_list]
        except Exception as e:
            logger.error("Failed to retrieve trades", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail="Failed to retrieve trades from provider.")

    def positions(self, kite: KiteConnect, corr_id: str) -> Any:
        log_ctx = self._log_context(corr_id, kite)
        logger.info("Retrieving positions", extra=log_ctx)
        try:
            return kite.positions()
        except Exception as e:
            logger.error("Failed to retrieve positions", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail="Failed to retrieve positions from provider.")

    async def convert_position(
        self,
        kite: KiteConnect,
        req: ConvertPositionRequest,
        corr_id: str,
    ) -> ConvertPositionResponse:
        log_ctx = self._log_context(
            corr_id,
            kite,
            exchange=req.exchange.value,
            tradingsymbol=req.tradingsymbol,
            transaction_type=req.transaction_type.value,
            position_type=req.position_type.value,
            quantity=req.quantity,
            old_product=req.old_product.value,
            new_product=req.new_product.value,
        )
        logger.info("Converting position", extra=log_ctx)
        try:
            payload = req.model_dump(mode="python")
            result = await run_kite_write_action(
                "convert_position",
                corr_id,
                lambda: kite.convert_position(**payload),
                meta=log_ctx,
            )
            logger.info("Position converted successfully", extra=log_ctx)
            return ConvertPositionResponse(data=result)
        except Exception as e:
            logger.error("Failed to convert position", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if isinstance(e, HTTPException):
                raise e
            raise HTTPException(status_code=400, detail=str(e))

    async def modify_order(self, kite: KiteConnect, variety: str, order_id: str, req: ModifyOrderRequest, corr_id: str, parent_order_id: Optional[str] = None) -> dict:
        log_ctx = self._log_context(corr_id, kite, variety=variety, order_id=order_id, parent_order_id=parent_order_id)
        logger.info("Modifying order", extra=log_ctx)
        try:
            payload = req.model_dump(exclude_none=True)
            if parent_order_id:
                payload['parent_order_id'] = parent_order_id
            
            result = await run_kite_write_action(
                "modify_order",
                corr_id,
                lambda: self._raw_request("PUT", f"https://api.kite.trade/orders/{variety}/{order_id}", kite, corr_id, json=payload),
                meta=log_ctx,
            )
            if req.quantity is not None:
                await asyncio.to_thread(self._update_modified_claim, kite, order_id, req.quantity)
            return {"order_id": result.get("data", {}).get("order_id", order_id)}
        except Exception as e:
            logger.error("Failed to modify order", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    @staticmethod
    def _update_modified_claim(kite, order_id, quantity):
        try:
            account_id = get_client_account_id(kite, session_factory=SessionLocal)
            if account_id:
                with SessionLocal.begin() as db:
                    admission.update_modified_quantity(db, account_id, order_id, quantity)
        except Exception:
            logger.exception("Kite modified an order but its claim update failed", extra={"order_id": order_id})

    async def cancel_order(
        self, kite: KiteConnect, variety: str, order_id: str, corr_id: str,
        parent_order_id: Optional[str] = None, *, priority: WritePriority = "normal",
    ) -> dict:
        log_ctx = self._log_context(corr_id, kite, variety=variety, order_id=order_id, parent_order_id=parent_order_id)
        logger.info("Cancelling order", extra=log_ctx)
        try:
            params = {}
            if parent_order_id:
                params['parent_order_id'] = parent_order_id

            result = await run_kite_write_action(
                "cancel_order",
                corr_id,
                lambda: self._raw_request("DELETE", f"https://api.kite.trade/orders/{variety}/{order_id}", kite, corr_id, params=params),
                meta=log_ctx,
                priority=priority,
            )
            return {"order_id": result.get("data", {}).get("order_id", order_id)}
        except Exception as e:
            logger.error("Failed to cancel order", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if "not found" in str(e).lower():
                 raise HTTPException(status_code=404, detail=f"Order '{order_id}' not found or already closed.")
            raise HTTPException(status_code=400, detail=str(e))

    def order_margins(self, kite: KiteConnect, items: List[OrderMarginInput], corr_id: str, mode: Optional[str]) -> List[OrderMarginsResponseItem]:
        log_ctx = self._log_context(corr_id, kite, item_count=len(items), mode=mode)
        logger.info("Calculating order margins", extra=log_ctx)
        try:
            payload = [item.model_dump() for item in items]
            params = {"mode": mode} if mode else {}
            result = self._raw_request("POST", "https://api.kite.trade/margins/orders", kite, corr_id, json=payload, params=params)
            return [OrderMarginsResponseItem.model_validate(r) for r in result.get("data", [])]
        except Exception as e:
            logger.error("Failed to calculate order margins", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    def basket_margins(self, kite: KiteConnect, items: List[OrderMarginInput], consider_positions: bool, corr_id: str, mode: Optional[str]) -> BasketMarginsResponse:
        log_ctx = self._log_context(corr_id, kite, item_count=len(items), consider_positions=consider_positions, mode=mode)
        logger.info("Calculating basket margins", extra=log_ctx)
        try:
            payload = [item.model_dump() for item in items]
            params = {"consider_positions": consider_positions, "mode": mode}
            params = {k: v for k, v in params.items() if v is not None}
            result = self._raw_request("POST", "https://api.kite.trade/margins/basket", kite, corr_id, json=payload, params=params)
            return BasketMarginsResponse.model_validate(result.get("data", {}))
        except Exception as e:
            logger.error("Failed to calculate basket margins", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    def charges_orders(self, kite: KiteConnect, items: List[ChargesOrderInput], corr_id: str) -> List[ChargesOrderResponseItem]:
        log_ctx = self._log_context(corr_id, kite, item_count=len(items))
        logger.info("Calculating order charges", extra=log_ctx)
        try:
            payload = [item.model_dump() for item in items]
            result = self._raw_request("POST", "https://api.kite.trade/charges/orders", kite, corr_id, json=payload)
            return [ChargesOrderResponseItem.model_validate(r) for r in result.get("data", [])]
        except Exception as e:
            logger.error("Failed to calculate order charges", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    def trigger_range(self, kite: KiteConnect, transaction_type: TransactionType, instruments: List[str], corr_id: str) -> Any:
        log_ctx = self._log_context(corr_id, kite, transaction_type=transaction_type.value, instrument_count=len(instruments))
        logger.info("Fetching trigger range", extra=log_ctx)
        try:
            params = [("i", inst) for inst in instruments]
            result = self._raw_request("GET", f"https://api.kite.trade/market/trigger_range?transaction_type={transaction_type.value}", kite, corr_id, params=params)
            return result.get("data", {})
        except Exception as e:
            logger.error("Failed to fetch trigger range", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    async def place_basket(
        self,
        kite: KiteConnect,
        req: BasketOrderRequest,
        corr_id: str,
        session_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        response: Optional[Response] = None,
        basket_execution_id: Optional[str] = None,
        *,
        purpose: str = "other",
        priority: WritePriority = "normal",
        claim_source: str = "orders_service",
        leg_purposes: list[str] | None = None,
    ) -> BasketOrderResponse:
        """
        Place a basket of orders sequentially.
        - If dry_run is True, only returns margin preview.
        - If all_or_none is True, attempts best-effort rollback on first failure.
        Note: Market orders may execute immediately; cancellation isn't guaranteed.
        """
        log_ctx = self._log_context(corr_id, kite, order_count=len(req.orders))
        logger.info("Processing basket order request", extra=log_ctx)

        if not req.orders:
            return BasketOrderResponse(status="success", results=[], errors=[])

        # Dry run: preview margins only
        if req.dry_run:
            try:
                margin_items = [
                    OrderMarginInput(
                        exchange=order.exchange,
                        tradingsymbol=order.tradingsymbol,
                        transaction_type=order.transaction_type,
                        variety=order.variety,
                        product=order.product,
                        order_type=order.order_type,
                        quantity=order.quantity,
                        price=order.price or 0,
                        trigger_price=order.trigger_price or 0,
                    )
                    for order in req.orders
                ]
                margins = self.basket_margins(kite, margin_items, consider_positions=True, corr_id=corr_id, mode="compact")
                return BasketOrderResponse(status="dry_run", results=[], margins=margins)
            except Exception as e:
                logger.error("Failed to preview basket margins", extra={**log_ctx, "error": str(e)}, exc_info=True)
                raise HTTPException(status_code=400, detail=f"Failed to preview margins: {str(e)}")

        # Execute orders sequentially
        results: List[BasketOrderResultItem] = []
        placed: List[Dict[str, Any]] = []  # Track placed orders for rollback
        errors: List[Dict[str, Any]] = []
        basket_snapshot: Optional[Dict[str, Any]] = None

        if session_id:
            from backend.app.database import SessionLocal
            from backend.broker_api.orders.basket_execution import basket_execution_store
            from backend.broker_api.orders.live_order_intents import validate_live_order_attribution

            first_order_payload = req.orders[0].model_dump(mode="json", exclude_none=True)
            first_attribution = validate_live_order_attribution({"attribution": first_order_payload.get("attribution") or {}})
            if not basket_execution_id:
                db = SessionLocal()
                try:
                    basket_snapshot = basket_execution_store.create_live_basket_execution(
                        db,
                        strategy_run_id=first_attribution.strategy_run_id,
                        account_id=first_attribution.account_ref,
                        all_or_none=bool(req.all_or_none),
                        orders=[order.model_dump(mode="json", exclude_none=True) for order in req.orders],
                    )
                    basket_execution_id = str(basket_snapshot.get("basket_execution_id") or "") or None
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
                finally:
                    db.close()

        for idx, order_req in enumerate(req.orders):
            try:
                # Place order using existing service method (with idempotency support)
                child_idempotency_key = f"{idempotency_key}:{idx}" if idempotency_key and session_id else None
                leg_purpose = leg_purposes[idx] if leg_purposes is not None else purpose
                leg_priority = ("reduction" if leg_purpose == "other" else "normal") if leg_purposes is not None else priority
                place_result = await self.place_order(
                    kite,
                    order_req,
                    corr_id,
                    idempotency_key=child_idempotency_key,
                    session_id=session_id,
                    response=response,
                    basket_execution_id=basket_execution_id,
                    basket_leg_index=idx if basket_execution_id else None,
                    purpose=leg_purpose, priority=leg_priority, claim_source=claim_source,
                )

                if basket_execution_id:
                    from backend.app.database import SessionLocal
                    from backend.broker_api.orders.basket_execution import basket_execution_store

                    db = SessionLocal()
                    try:
                        basket_execution_store.mark_leg_working(
                            db,
                            basket_execution_id=basket_execution_id,
                            leg_index=idx,
                            broker_order_id=str(place_result.order_id),
                            client_order_ref=str(getattr(order_req, "tag", "") or "") or None,
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                        raise
                    finally:
                        db.close()
                
                placed.append({"index": idx, "order_id": place_result.order_id, "variety": order_req.variety.value})
                results.append(
                    BasketOrderResultItem(
                        index=idx,
                        tradingsymbol=order_req.tradingsymbol,
                        order_id=place_result.order_id,
                        status="success"
                    )
                )
                logger.info(
                    f"Basket order {idx+1}/{len(req.orders)} placed",
                    extra={**log_ctx, "order_id": place_result.order_id, "symbol": order_req.tradingsymbol}
                )
            except Exception as e:
                err_msg = str(e)
                logger.error(
                    f"Failed to place basket order {idx+1}/{len(req.orders)}",
                    extra={**log_ctx, "symbol": order_req.tradingsymbol, "error": err_msg},
                    exc_info=True
                )
                
                err = {"index": idx, "tradingsymbol": order_req.tradingsymbol, "error": err_msg}
                errors.append(err)
                results.append(
                    BasketOrderResultItem(
                        index=idx,
                        tradingsymbol=order_req.tradingsymbol,
                        status="failed",
                        error=err_msg,
                        not_sent=isinstance(e, OrderNotSent),
                    )
                )

                if basket_execution_id:
                    from backend.app.database import SessionLocal
                    from backend.broker_api.orders.basket_execution import basket_execution_store

                    db = SessionLocal()
                    try:
                        basket_execution_store.mark_leg_submit_failed(
                            db,
                            basket_execution_id=basket_execution_id,
                            leg_index=idx,
                            error_message=err_msg,
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                        raise
                    finally:
                        db.close()

                # Handle all_or_none: attempt rollback
                if req.all_or_none:
                    logger.info("Attempting rollback due to all_or_none policy", extra=log_ctx)
                    rollback_failed = False
                    for p in placed:
                        try:
                            await self.cancel_order(kite, p["variety"], p["order_id"], corr_id)
                            logger.info(f"Rolled back order {p['order_id']}", extra=log_ctx)
                        except Exception as cancel_error:
                            rollback_failed = True
                            logger.error(
                                f"Rollback failed for order {p['order_id']}",
                                extra={**log_ctx, "error": str(cancel_error)},
                                exc_info=True
                            )

                    if basket_execution_id:
                        from backend.app.database import SessionLocal
                        from backend.broker_api.orders.basket_execution import basket_execution_store

                        db = SessionLocal()
                        try:
                            basket_snapshot = basket_execution_store.finalize_submission(
                                db,
                                basket_execution_id=basket_execution_id,
                                rollback_status="failed" if rollback_failed else "completed",
                                action_required=rollback_failed,
                                action_reason="rollback_incomplete" if rollback_failed else None,
                            )
                            db.commit()
                        except Exception:
                            db.rollback()
                            raise
                        finally:
                            db.close()

                    return BasketOrderResponse(
                        status="failed",
                        results=results,
                        errors=errors,
                        note="Best-effort rollback attempted; some orders may already be executed.",
                        basket_execution_id=basket_execution_id,
                        basket_status=(basket_snapshot or {}).get("status"),
                        action_required=bool((basket_snapshot or {}).get("action_required")),
                        action_reason=(basket_snapshot or {}).get("action_reason"),
                    )

        final_status = "success" if not errors else "partial"
        logger.info(f"Basket order completed with status: {final_status}", extra={**log_ctx, "success_count": len(placed), "error_count": len(errors)})
        if basket_execution_id:
            from backend.app.database import SessionLocal
            from backend.broker_api.orders.basket_execution import basket_execution_store

            db = SessionLocal()
            try:
                basket_snapshot = basket_execution_store.finalize_submission(
                    db,
                    basket_execution_id=basket_execution_id,
                    rollback_status="none",
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
        return BasketOrderResponse(
            status=final_status,
            results=results,
            errors=errors,
            basket_execution_id=basket_execution_id,
            basket_status=(basket_snapshot or {}).get("status"),
            action_required=bool((basket_snapshot or {}).get("action_required")),
            action_reason=(basket_snapshot or {}).get("action_reason"),
        )

class GTTService:
    """Service for GTT operations"""
    
    def _log_context(self, corr_id: str, kite: KiteConnect, **kwargs) -> Dict[str, Any]:
        """Builds a structured log context."""
        session_id = kite.access_token[-6:] if kite.access_token else "unknown"
        context = {"correlation_id": corr_id, "session_suffix": session_id}
        context.update(kwargs)
        return context

    def _raw_request(self, method: str, url: str, kite: KiteConnect, corr_id: str, **kwargs) -> Any:
        """Make raw HTTP request to Kite API"""
        headers = {
            "X-Kite-Version": "3",
            "Authorization": f"token {API_KEY}:{kite.access_token}",
            "X-Correlation-ID": corr_id
        }
        if 'json' in kwargs:
            headers['Content-Type'] = 'application/json'

        log_ctx = self._log_context(corr_id, kite, method=method, url=url)
        logger.info(f"GTT raw request sent", extra=log_ctx)

        try:
            if method != "GET":
                kwargs.setdefault("timeout", KITE_HTTP_TIMEOUT_SECONDS)
            resp = requests.request(method, url, headers=headers, **kwargs)
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code
            detail = f"Provider error: {e.response.text}"
            logger.error(f"GTT request HTTP error", extra={**log_ctx, "status_code": status_code, "detail": detail})
            if status_code in [400, 404, 409]:
                raise HTTPException(status_code=status_code, detail=detail)
            elif status_code in [502, 503, 504]:
                raise HTTPException(status_code=status_code, detail="Provider timeout or downtime.")
            else:
                raise HTTPException(status_code=502, detail=detail)
        except Exception as e:
            logger.error(f"GTT request failed", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail="An unexpected error occurred with the provider.")

    async def place_gtt(self, kite: KiteConnect, req: PlaceGTTRequest, corr_id: str) -> PlaceGTTResponse:
        """Place a GTT trigger"""
        log_ctx = self._log_context(corr_id, kite, gtt_type=req.type.value, symbol=req.condition.tradingsymbol)
        logger.info("Placing GTT trigger", extra=log_ctx)

        try:
            # Prepare payload
            payload = {
                "type": req.type.value,
                "condition": req.condition.model_dump(),
                "orders": [order.model_dump() for order in req.orders]
            }

            result = await run_kite_write_action(
                "place_gtt",
                corr_id,
                lambda: self._raw_request(
                    "POST",
                    "https://api.kite.trade/gtt/triggers",
                    kite,
                    corr_id,
                    json=payload,
                ),
                meta=log_ctx,
            )

            trigger_id = result.get("data", {}).get("trigger_id")
            log_ctx["trigger_id"] = trigger_id
            logger.info("GTT trigger placed successfully", extra=log_ctx)

            return PlaceGTTResponse(trigger_id=trigger_id)
        except Exception as e:
            logger.error("Failed to place GTT", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    def get_gtts(self, kite: KiteConnect, corr_id: str) -> List[GTTTrigger]:
        """Retrieve all GTT triggers"""
        log_ctx = self._log_context(corr_id, kite)
        logger.info("Retrieving all GTT triggers", extra=log_ctx)

        try:
            result = self._raw_request(
                "GET",
                "https://api.kite.trade/gtt/triggers",
                kite,
                corr_id
            )

            triggers = result.get("data", [])
            return [GTTTrigger.model_validate(t) for t in triggers]
        except Exception as e:
            logger.error("Failed to retrieve GTTs", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=502, detail="Failed to retrieve GTT triggers from provider.")
            raise e

    def get_gtt(self, kite: KiteConnect, trigger_id: int, corr_id: str) -> GTTTrigger:
        """Retrieve a specific GTT trigger"""
        log_ctx = self._log_context(corr_id, kite, trigger_id=trigger_id)
        logger.info("Retrieving GTT trigger", extra=log_ctx)

        try:
            result = self._raw_request(
                "GET",
                f"https://api.kite.trade/gtt/triggers/{trigger_id}",
                kite,
                corr_id
            )

            trigger = result.get("data", {})
            if not trigger:
                raise HTTPException(status_code=404, detail=f"GTT trigger {trigger_id} not found")

            return GTTTrigger.model_validate(trigger)
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Failed to retrieve GTT", extra={**log_ctx, "error": str(e)}, exc_info=True)
            raise HTTPException(status_code=502, detail=f"Failed to retrieve GTT trigger {trigger_id}")

    async def modify_gtt(self, kite: KiteConnect, trigger_id: int, req: ModifyGTTRequest, corr_id: str) -> PlaceGTTResponse:
        """Modify a GTT trigger"""
        log_ctx = self._log_context(corr_id, kite, trigger_id=trigger_id, gtt_type=req.type.value)
        logger.info("Modifying GTT trigger", extra=log_ctx)

        try:
            # Prepare payload
            payload = {
                "type": req.type.value,
                "condition": req.condition.model_dump(),
                "orders": [order.model_dump() for order in req.orders]
            }

            result = await run_kite_write_action(
                "modify_gtt",
                corr_id,
                lambda: self._raw_request(
                    "PUT",
                    f"https://api.kite.trade/gtt/triggers/{trigger_id}",
                    kite,
                    corr_id,
                    json=payload,
                ),
                meta=log_ctx,
            )

            modified_trigger_id = result.get("data", {}).get("trigger_id")
            logger.info("GTT trigger modified successfully", extra={**log_ctx, "modified_trigger_id": modified_trigger_id})

            return PlaceGTTResponse(trigger_id=modified_trigger_id)
        except Exception as e:
            logger.error("Failed to modify GTT", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

    async def delete_gtt(self, kite: KiteConnect, trigger_id: int, corr_id: str) -> DeleteGTTResponse:
        """Delete a GTT trigger"""
        log_ctx = self._log_context(corr_id, kite, trigger_id=trigger_id)
        logger.info("Deleting GTT trigger", extra=log_ctx)

        try:
            result = await run_kite_write_action(
                "delete_gtt",
                corr_id,
                lambda: self._raw_request(
                    "DELETE",
                    f"https://api.kite.trade/gtt/triggers/{trigger_id}",
                    kite,
                    corr_id,
                ),
                meta=log_ctx,
            )

            deleted_trigger_id = result.get("data", {}).get("trigger_id")
            logger.info("GTT trigger deleted successfully", extra={**log_ctx, "deleted_trigger_id": deleted_trigger_id})

            return DeleteGTTResponse(trigger_id=deleted_trigger_id)
        except Exception as e:
            logger.error("Failed to delete GTT", extra={**log_ctx, "error": str(e)}, exc_info=True)
            if not isinstance(e, HTTPException):
                raise HTTPException(status_code=400, detail=str(e))
            raise e

API_SECRET = os.getenv("KITE_API_SECRET")

ALLOW_WEBHOOK_TEST_MODE = os.getenv("ALLOW_WEBHOOK_TEST_MODE", "false").lower() == "true"

class WebhookService:
    """Service for handling Kite Connect webhook/postback events"""
    
    def _compute_checksum(self, order_id: str, order_timestamp: str) -> str:
        """
        Compute SHA-256 checksum for webhook validation.
        Formula: SHA-256(order_id + order_timestamp + api_secret)
        """
        if not API_SECRET:
            raise HTTPException(
                status_code=500,
                detail="API_SECRET not configured"
            )
        
        # Concatenate: order_id + order_timestamp + api_secret
        data_to_hash = f"{order_id}{order_timestamp}{API_SECRET}"
        
        # Compute SHA-256 hash
        checksum = hashlib.sha256(data_to_hash.encode()).hexdigest()
        
        return checksum
    
    def _validate_checksum(
        self,
        payload: PostbackPayload,
        corr_id: str,
        test_mode: bool = False
    ) -> bool:
        """
        Validate webhook checksum to ensure authenticity.
        Returns True if valid, raises HTTPException if invalid.
        """
        if test_mode:
            logger.warning(
                "Webhook checksum validation BYPASSED (test mode)",
                extra={"correlation_id": corr_id, "order_id": payload.order_id}
            )
            return True
        
        # Compute expected checksum
        expected_checksum = self._compute_checksum(
            payload.order_id,
            payload.order_timestamp
        )
        
        # Validate
        if expected_checksum != payload.checksum:
            logger.error(
                "Webhook checksum validation FAILED",
                extra={
                    "correlation_id": corr_id,
                    "order_id": payload.order_id,
                    "user_id": payload.user_id,
                    "expected_checksum": expected_checksum,
                    "received_checksum": payload.checksum
                }
            )
            raise HTTPException(
                status_code=401,
                detail="Checksum validation failed - unauthorized postback"
            )
        
        logger.info(
            "Webhook checksum validation SUCCESS",
            extra={"correlation_id": corr_id, "order_id": payload.order_id}
        )
        return True
    
    async def store_event(
        self,
        payload: PostbackPayload,
        corr_id: str,
        db: Session
    ) -> Optional[str]:
        """
        Store validated webhook event to database with idempotency.
        Returns event ID if stored, None if duplicate.
        """
        try:
            ingest_result = await order_event_runtime.ingest_webhook_event(payload, corr_id, db)
            if ingest_result.get("duplicate"):
                logger.info(
                    "Duplicate webhook event detected (idempotent)",
                    extra={
                        "correlation_id": corr_id,
                        "order_id": payload.order_id,
                        "status": payload.status,
                    }
                )
                return None

            event_id = str(ingest_result.get("canonical_event_id"))
            if event_id:
                logger.info(
                    "Webhook event stored successfully",
                    extra={
                        "correlation_id": corr_id,
                        "event_id": event_id,
                        "order_id": payload.order_id,
                        "status": payload.status
                    }
                )
                return event_id
            return None
                 
        except Exception as e:
            logger.error(
                "Failed to store webhook event",
                extra={
                    "correlation_id": corr_id,
                    "order_id": payload.order_id,
                    "error": str(e)
                },
                exc_info=True
            )
            raise HTTPException(
                status_code=500,
                detail=f"Failed to store webhook event: {str(e)}"
            )
    
    async def query_events(
        self,
        db: Session,
        order_id: Optional[str] = None,
        user_id: Optional[str] = None,
        status: Optional[str] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0
    ) -> List[OrderEventResponse]:
        """
        Query stored webhook events with filters and pagination.
        """
        try:
            # Build dynamic query
            conditions = []
            params = {"limit": limit, "offset": offset}
            
            if order_id:
                conditions.append("order_id = :order_id")
                params["order_id"] = order_id
            
            if user_id:
                conditions.append("user_id = :user_id")
                params["user_id"] = user_id
            
            if status:
                conditions.append("status = :status")
                params["status"] = status
            
            if start_date:
                conditions.append("event_timestamp >= :start_date")
                params["start_date"] = start_date
            
            if end_date:
                conditions.append("event_timestamp <= :end_date")
                params["end_date"] = end_date
            
            where_clause = " AND ".join(conditions) if conditions else "1=1"
            
            query_sql = text(f"""
                SELECT 
                    id, order_id, user_id, status, event_timestamp, received_at,
                    exchange, tradingsymbol, instrument_token, transaction_type,
                    quantity, filled_quantity, average_price, payload_json
                FROM order_events
                WHERE {where_clause}
                ORDER BY event_timestamp DESC
                LIMIT :limit OFFSET :offset
            """)
            
            result = db.execute(query_sql, params)
            rows = result.fetchall()
            
            # Convert to response models
            events = []
            for row in rows:
                events.append(OrderEventResponse(
                    id=str(row[0]),
                    order_id=row[1],
                    user_id=row[2],
                    status=row[3],
                    event_timestamp=row[4],
                    received_at=row[5],
                    exchange=row[6],
                    tradingsymbol=row[7],
                    instrument_token=row[8],
                    transaction_type=row[9],
                    quantity=row[10],
                    filled_quantity=row[11],
                    average_price=row[12],
                    payload=row[13]
                ))
            
            return events
            
        except Exception as e:
            logger.error(f"Failed to query webhook events: {e}", exc_info=True)
            raise HTTPException(
                status_code=500,
                detail=f"Failed to query events: {str(e)}"
            )
