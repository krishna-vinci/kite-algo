from __future__ import annotations

import asyncio
import uuid
from typing import Any, Callable, Dict, Optional

from fastapi import Response

from backend.broker_api.orders import BasketOrderRequest, OrdersService, PlaceOrderRequest
from backend.broker_api.session.kite_session import KiteSession, build_kite_client

from backend.app.database import SessionLocal

from .models import OrderIntent


class KiteOrdersIntentHandler:
    def __init__(self, *, orders_service: Optional[OrdersService] = None, session_factory: Callable[..., Any] = SessionLocal) -> None:
        self.orders_service = orders_service or OrdersService()
        self.session_factory = session_factory

    async def handle(self, intent: OrderIntent, *, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = dict(intent.payload)
        session_id = str(payload.get("session_id") or "").strip()
        if not session_id:
            raise ValueError("order_intent payload must include session_id")

        kite = await asyncio.to_thread(self._load_kite_client, session_id)
        corr_id = str(payload.get("correlation_id") or f"algo-intent-{uuid.uuid4()}")
        idempotency_key = intent.dedupe_key or payload.get("idempotency_key")
        response = Response()

        reducing = (context or {}).get("increases_exposure") is False
        purpose = "other" if reducing else "entry"
        priority = "reduction" if reducing else "normal"
        if intent.intent_type == "place_order":
            order_payload = payload.get("order") or {}
            req = PlaceOrderRequest.model_validate(order_payload)
            preflight = (context or {}).get("before_send")

            async def before_send():
                await preflight(kite)

            result = await self.orders_service.place_order(
                kite,
                req,
                corr_id,
                idempotency_key=idempotency_key,
                session_id=session_id,
                response=response, purpose=purpose, priority=priority, claim_source="hosted_adapter",
                **({"on_claim": context["on_claim"]} if context and context.get("on_claim") is not None else {}),
                **({"send_guard": context["send_guard"]} if context and context.get("send_guard") is not None else {}),
                **({"before_send": before_send} if preflight is not None else {}),
                **({"recovery_key": context["recovery_key"]} if context and context.get("recovery_key") else {}),
            )
            return {"mode": "live", "intent_type": intent.intent_type, "result": result.model_dump(mode="json")}

        if intent.intent_type == "place_basket":
            basket_payload = payload.get("basket") or payload
            req = BasketOrderRequest.model_validate(basket_payload)
            result = await self.orders_service.place_basket(
                kite,
                req,
                corr_id,
                session_id=session_id,
                idempotency_key=idempotency_key,
                response=response, purpose=purpose, priority=priority, claim_source="hosted_adapter",
            )
            return {"mode": "live", "intent_type": intent.intent_type, "result": result.model_dump(mode="json")}

        if intent.intent_type == "cancel_order":
            # The platform's bounded cancel boundary for an order id ALREADY
            # known through ingestion/intents (a timed-out gated LIMIT). It is
            # the same handler that placed the order, so the same fake broker in
            # tests and the same session/broker wiring in production serve it.
            order_payload = payload.get("order") or {}
            order_id = str(order_payload.get("order_id") or "").strip()
            if not order_id:
                raise ValueError("cancel_order payload must include order.order_id")
            result = await self.orders_service.cancel_order(
                kite,
                str(order_payload.get("variety") or "regular"),
                order_id,
                corr_id, priority="reduction",
            )
            return {"mode": "live", "intent_type": intent.intent_type, "result": result}

        raise ValueError(f"Unsupported order intent type '{intent.intent_type}'")

    def _load_kite_client(self, session_id: str):
        db = self.session_factory()
        try:
            session = db.query(KiteSession).filter_by(session_id=session_id).first()
            if session is None or not getattr(session, "access_token", None):
                raise ValueError(f"No Kite session found for session_id '{session_id}'")
            return build_kite_client(session.access_token, session_id=session_id)
        finally:
            db.close()
