"""Read-only mutual fund data. Kite Connect does not accept mutual fund orders."""

import asyncio
import logging
from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from kiteconnect import KiteConnect
from pydantic import BaseModel, ConfigDict

from backend.broker_api.session.kite_session import get_kite


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mf", tags=["Mutual Funds"])


class MFOrder(BaseModel):
    model_config = ConfigDict(extra="allow")
    order_id: Optional[str] = None
    tradingsymbol: Optional[str] = None
    transaction_type: Optional[str] = None
    status: Optional[str] = None
    amount: Optional[float] = None
    quantity: Optional[float] = None
    placed_at: Optional[str] = None
    last_instalment_at: Optional[str] = None
    tag: Optional[str] = None


class MFSIP(BaseModel):
    model_config = ConfigDict(extra="allow")
    sip_id: Optional[str] = None
    tradingsymbol: Optional[str] = None
    status: Optional[str] = None
    frequency: Optional[str] = None
    amount: Optional[float] = None
    instalments: Optional[int] = None
    pending_instalments: Optional[int] = None
    completed_instalments: Optional[int] = None
    instalment_day: Optional[int] = None
    tag: Optional[str] = None


class MFHolding(BaseModel):
    model_config = ConfigDict(extra="allow")
    tradingsymbol: Optional[str] = None
    fund: Optional[str] = None
    folio: Optional[str] = None
    quantity: Optional[float] = None
    average_price: Optional[float] = None
    last_price: Optional[float] = None
    pnl: Optional[float] = None


class MFInstrument(BaseModel):
    model_config = ConfigDict(extra="allow")
    tradingsymbol: Optional[str] = None
    amc: Optional[str] = None
    name: Optional[str] = None
    plan: Optional[str] = None
    category: Optional[str] = None
    scheme_type: Optional[str] = None
    settlement_type: Optional[str] = None
    dividend_type: Optional[str] = None
    last_price: Optional[float] = None
    last_price_date: Optional[date] = None
    purchase_allowed: Optional[bool] = None
    redemption_allowed: Optional[bool] = None
    minimum_purchase_amount: Optional[float] = None
    purchase_amount_multiplier: Optional[float] = None
    minimum_additional_purchase_amount: Optional[float] = None
    minimum_redemption_quantity: Optional[float] = None
    redemption_quantity_multiplier: Optional[float] = None


class MutualFundsService:
    def _handle_provider_error(self, action: str, exc: Exception) -> HTTPException:
        logger.error("Mutual fund provider call failed for %s: %s", action, exc, exc_info=True)
        return HTTPException(status_code=502, detail=f"Mutual fund provider {action} failed: {exc}")

    async def list_orders(self, kite: KiteConnect) -> List[MFOrder]:
        try:
            result = await asyncio.to_thread(kite.mf_orders)
            return [MFOrder.model_validate(item) for item in (result or [])]
        except Exception as exc:
            raise self._handle_provider_error("list orders", exc)

    async def get_order(self, kite: KiteConnect, order_id: str) -> MFOrder:
        try:
            result = await asyncio.to_thread(kite.mf_orders, order_id)
            return MFOrder.model_validate(result or {})
        except Exception as exc:
            raise self._handle_provider_error(f"get order {order_id}", exc)

    async def list_sips(self, kite: KiteConnect) -> List[MFSIP]:
        try:
            result = await asyncio.to_thread(kite.mf_sips)
            return [MFSIP.model_validate(item) for item in (result or [])]
        except Exception as exc:
            raise self._handle_provider_error("list sips", exc)

    async def get_sip(self, kite: KiteConnect, sip_id: str) -> MFSIP:
        try:
            result = await asyncio.to_thread(kite.mf_sips, sip_id)
            return MFSIP.model_validate(result or {})
        except Exception as exc:
            raise self._handle_provider_error(f"get sip {sip_id}", exc)

    async def list_holdings(self, kite: KiteConnect) -> List[MFHolding]:
        try:
            result = await asyncio.to_thread(kite.mf_holdings)
            return [MFHolding.model_validate(item) for item in (result or [])]
        except Exception as exc:
            raise self._handle_provider_error("list holdings", exc)

    async def list_instruments(self, kite: KiteConnect) -> List[MFInstrument]:
        try:
            result = await asyncio.to_thread(kite.mf_instruments)
            return [MFInstrument.model_validate(item) for item in (result or [])]
        except Exception as exc:
            raise self._handle_provider_error("list instruments", exc)


mf_service = MutualFundsService()


@router.get("/orders", response_model=List[MFOrder], description="List mutual fund orders")
async def list_mutual_fund_orders(kite: KiteConnect = Depends(get_kite)):
    return await mf_service.list_orders(kite)


@router.get("/orders/{order_id}", response_model=MFOrder, description="Get a mutual fund order")
async def get_mutual_fund_order(order_id: str, kite: KiteConnect = Depends(get_kite)):
    return await mf_service.get_order(kite, order_id)


@router.get("/sips", response_model=List[MFSIP], description="List mutual fund SIPs")
async def list_mutual_fund_sips(kite: KiteConnect = Depends(get_kite)):
    return await mf_service.list_sips(kite)


@router.get("/sips/{sip_id}", response_model=MFSIP, description="Get a mutual fund SIP")
async def get_mutual_fund_sip(sip_id: str, kite: KiteConnect = Depends(get_kite)):
    return await mf_service.get_sip(kite, sip_id)


@router.get("/holdings", response_model=List[MFHolding], description="List mutual fund holdings")
async def list_mutual_fund_holdings(kite: KiteConnect = Depends(get_kite)):
    return await mf_service.list_holdings(kite)


@router.get("/instruments", response_model=List[MFInstrument], description="List mutual fund instruments")
async def list_mutual_fund_instruments(kite: KiteConnect = Depends(get_kite)):
    return await mf_service.list_instruments(kite)
