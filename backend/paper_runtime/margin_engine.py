from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any, Callable, Iterable

from backend.options.execution.basket_margin import basket_margin

from .models import PaperPosition


OPTION_TYPES = {"CE", "PE"}


@dataclass
class PaperOptionMargin:
    source: str
    delta: Decimal
    by_position: dict[tuple[int, str], Decimal]

    @staticmethod
    def key(position: PaperPosition) -> tuple[int, str]:
        return position.instrument_token, position.product

    def metadata(self, position: PaperPosition) -> dict[str, str]:
        return {"margin_source": self.source, "margin_in_use": str(self.by_position[self.key(position)])}


def quote_option_book(
    *,
    kite_client: Callable[[], Any],
    open_positions: Iterable[PaperPosition],
    replacement: PaperPosition,
    current_margin: Callable[[PaperPosition], Decimal],
) -> PaperOptionMargin | None:
    """Reprice the paper option book after one fill, preserving actual hedge quantities."""
    existing = {PaperOptionMargin.key(position): position for position in open_positions
                if str(position.metadata.get("instrument_type") or "").upper() in OPTION_TYPES}
    replaced_key = PaperOptionMargin.key(replacement)
    projected = {**existing, replaced_key: replacement}
    opened = {key: position for key, position in projected.items() if position.net_quantity}
    if not opened:
        # A flat book has no margin. Keep its last source on the closing fill.
        source = replacement.metadata.get("margin_source") or "estimate"
        return PaperOptionMargin(source, -sum(map(current_margin, existing.values()), Decimal(0)), {replaced_key: Decimal(0)})

    orders = [
        {
            "exchange": position.exchange,
            "tradingsymbol": position.tradingsymbol,
            "transaction_type": "BUY" if position.net_quantity > 0 else "SELL",
            "variety": "regular",
            "product": position.product,
            "order_type": "MARKET",
            "quantity": abs(position.net_quantity),
            "price": 0,
            "trigger_price": 0,
        }
        for position in opened.values()
    ]
    try:
        kite = kite_client()
        if kite is None:
            return None
        _, total = basket_margin(kite, orders, consider_positions=False)
    except Exception:
        return None

    # Kite quotes the basket as a whole. Allocate its total by absolute quantity
    # for the position ledger, and put any fractional remainder on the last leg.
    total = total.quantize(Decimal("0.000001"))
    quantity = sum(abs(position.net_quantity) for position in opened.values())
    by_position = {replaced_key: Decimal(0)}
    remaining = total
    last_key = next(reversed(opened))
    for key, position in opened.items():
        share = (total * abs(position.net_quantity) / quantity).quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
        by_position[key] = remaining if key == last_key else share
        remaining -= share
    return PaperOptionMargin("kite_basket", total - sum(map(current_margin, existing.values()), Decimal(0)), by_position)


class PaperMarginEngine:
    """Conservative paper margin model for equities, futures, and options."""

    def required_margin(
        self,
        *,
        side: str,
        product: str,
        quantity: int,
        reference_price: Decimal,
        instrument_type: str | None = None,
    ) -> Decimal:
        qty = Decimal(max(int(quantity), 0))
        price = Decimal(reference_price or 0)
        if qty <= 0 or price <= 0:
            return Decimal("0")

        side_value = str(side or "").upper()
        product_value = str(product or "").upper()
        instrument_value = str(instrument_type or "").upper()
        notional = price * qty

        if instrument_value in OPTION_TYPES:
            if side_value == "BUY":
                return notional
            return notional * Decimal("1.25")
        if instrument_value == "FUT":
            return notional * (Decimal("0.18") if product_value == "MIS" else Decimal("0.35"))
        if product_value == "MIS":
            return notional * Decimal("0.20")
        return notional
