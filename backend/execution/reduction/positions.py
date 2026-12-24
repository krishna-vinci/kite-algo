from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping
from decimal import Decimal
from numbers import Real
from typing import Any

from .models import BrokerPosition


class PositionsUnavailable(RuntimeError):
    """Fresh broker positions could not be read or validated."""


class HoldingsUnavailable(RuntimeError):
    """Fresh broker holdings could not be read or validated."""


def _integer_quantity(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise PositionsUnavailable(f"position {field} is a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise PositionsUnavailable(f"position {field} is not integral")
        return int(value)
    if isinstance(value, Real):
        numeric = float(value)
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise PositionsUnavailable(f"position {field} is not integral")
        return int(numeric)
    raise PositionsUnavailable(f"position {field} is not a number")


def _required_text(row: Mapping[str, Any], field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise PositionsUnavailable(f"position {field} is missing")
    return value


def _parse_payload(payload: Any) -> dict[tuple[str, str, str], BrokerPosition]:
    if not isinstance(payload, Mapping):
        raise PositionsUnavailable("positions payload is not a mapping")
    net = payload.get("net")
    if not isinstance(net, list):
        raise PositionsUnavailable("positions payload has no net list")

    positions: dict[tuple[str, str, str], BrokerPosition] = {}
    for raw_row in net:
        if not isinstance(raw_row, Mapping):
            raise PositionsUnavailable("position row is not a mapping")
        exchange = _required_text(raw_row, "exchange")
        tradingsymbol = _required_text(raw_row, "tradingsymbol")
        product = _required_text(raw_row, "product")
        key = (exchange, tradingsymbol, product)
        if key in positions:
            raise PositionsUnavailable(f"duplicate position coordinate: {key}")

        positions[key] = BrokerPosition(
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            instrument_token=_integer_quantity(raw_row.get("instrument_token"), "instrument_token"),
            product=product,
            quantity=_integer_quantity(raw_row.get("quantity"), "quantity"),
            day_buy_quantity=_integer_quantity(raw_row.get("day_buy_quantity"), "day_buy_quantity"),
            day_sell_quantity=_integer_quantity(raw_row.get("day_sell_quantity"), "day_sell_quantity"),
        )
    return positions


async def read_positions(kite: Any) -> dict[tuple[str, str, str], BrokerPosition]:
    """Read and validate Kite's fresh net positions, never inferring a flat account."""
    try:
        payload = await asyncio.to_thread(kite.positions)
    except Exception as exc:
        raise PositionsUnavailable("broker positions are unavailable") from exc

    try:
        return _parse_payload(payload)
    except PositionsUnavailable:
        raise
    except Exception as exc:
        raise PositionsUnavailable("positions payload is invalid") from exc


async def read_holding(kite: Any, exchange: str, symbol: str, token: int) -> tuple[int, int, int]:
    """Return unpledged delivery quantity, used quantity and how much of today's sales Kite already took off.

    A demat holding has no exchange: Kite often labels an NSE purchase as BSE,
    with the BSE token. The exact row wins; otherwise the other exchange's row
    for the same symbol is the same holding.
    """
    try:
        payload = await asyncio.to_thread(kite.holdings)
        if not isinstance(payload, list):
            raise ValueError("holdings payload is not a list")
        holdings = {}
        for row in payload:
            if not isinstance(row, Mapping):
                raise ValueError("holding row is not a mapping")
            identity = (_required_text(row, "exchange"), _required_text(row, "tradingsymbol"),
                        _integer_quantity(row.get("instrument_token"), "instrument_token"))
            quantity = _integer_quantity(row.get("quantity"), "quantity")
            t1 = _integer_quantity(row.get("t1_quantity", 0), "t1_quantity")
            used = _integer_quantity(row.get("used_quantity", 0), "used_quantity")
            pledged = _integer_quantity(row.get("collateral_quantity", 0), "collateral_quantity")
            opening = _integer_quantity(row.get("opening_quantity", quantity + t1), "opening_quantity")
            if identity in holdings or identity[2] <= 0 or min(quantity, t1, used, pledged, opening) < 0:
                raise ValueError("duplicate or invalid holding row")
            # Kite can lower ``quantity`` as soon as a holding is sold. What it already took off is not
            # subtracted again (real rows, 9 Dec 2026: 11 opening, 1 sold -> quantity 9, t1 1, used 1).
            holdings[identity] = quantity + t1 - pledged, used, max(0, opening - quantity - t1)
        if (exchange, symbol, token) in holdings:
            return holdings[exchange, symbol, token]
        other = {"NSE": "BSE", "BSE": "NSE"}.get(exchange)
        matches = [row for key, row in holdings.items() if key[:2] == (other, symbol)]
        if len(matches) > 1:
            raise ValueError("ambiguous holding")
        return matches[0] if matches else (0, 0, 0)
    except Exception as exc:
        raise HoldingsUnavailable("broker holdings are unavailable or invalid") from exc


def peer_quantity(factory, account, key, side, *, strategy_id=None, run_id=None):
    """Protect other setups' same-direction units when the broker net has shrunk."""
    from sqlalchemy import select
    from backend.strategies.attribution_models import StrategyPositionProjection as Book, StrategyRunBinding

    exchange, symbol, product = key
    exchanges = ("NSE", "BSE") if product == "CNC" and exchange in {"NSE", "BSE"} else (exchange,)
    try:
        with factory() as db:
            if not strategy_id and run_id:
                strategy_id = db.scalar(select(StrategyRunBinding.strategy_id).where(
                    StrategyRunBinding.strategy_run_id == run_id, StrategyRunBinding.account_id == account,
                    StrategyRunBinding.execution_environment == "live",
                ))
            quantities = db.scalars(select(Book.net_quantity).where(
                Book.account_id == account, Book.execution_environment == "live", Book.strategy_id != strategy_id,
                Book.exchange.in_(exchanges), Book.tradingsymbol == symbol, Book.product == product,
                Book.net_quantity > 0 if side == "SELL" else Book.net_quantity < 0,
            ))
            return sum(abs(quantity) for quantity in quantities)
    except Exception as exc:
        raise PositionsUnavailable("Peer inventory unavailable") from exc


async def cnc_sellable(
    kite: Any, exchange: str, symbol: str, token: int,
    positions: Mapping[tuple[str, str, str], BrokerPosition],
    *, required_quantity: int | None = None,
) -> int:
    position = positions.get((exchange, symbol, "CNC"))
    if position is not None and position.instrument_token != token:
        raise PositionsUnavailable("position instrument token does not match")
    net = position.quantity if position is not None else 0
    try:
        held, used, taken_off = await read_holding(kite, exchange, symbol, token)
    except HoldingsUnavailable:
        other_exchange = {"NSE": "BSE", "BSE": "NSE"}.get(exchange)
        other = positions.get((other_exchange, symbol, "CNC")) if other_exchange else None
        day_net = net + min(0, other.quantity if other else 0)
        if (
            required_quantity is not None and position is not None
            and day_net >= required_quantity > 0 and position.day_sell_quantity >= 0
            and net == position.day_buy_quantity - position.day_sell_quantity
        ):
            return day_net
        raise
    # Kite reports delivery sales in used quantity and/or negative day net. They can describe the
    # same sales, so the larger debit counts, less what Kite already took off the holding.
    return max(0, max(0, net) + held - max(0, max(used, -net) - taken_off))
