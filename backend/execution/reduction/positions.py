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

