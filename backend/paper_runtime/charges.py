from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from backend.execution_accounting.contracts import ChargesStatus, ExecutionCostContract


def _paise(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _option_components(turnover: Decimal, exchange: str, side: str, first_fill: bool) -> dict[str, Decimal]:
    """Domestic executed equity options, excluding exercise. https://zerodha.com/charges/"""
    brokerage = Decimal(20 if first_fill else 0)
    txn = turnover * Decimal("0.0003553" if exchange == "NFO" else "0.000325")
    sebi = turnover * Decimal("0.000001")
    return {
        "brokerage": brokerage,
        "exchange_txn_charge": _paise(txn),
        "stt": _paise(turnover * Decimal("0.0015")) if side == "SELL" else Decimal(0),
        "stamp_duty": _paise(turnover * Decimal("0.00003")) if side == "BUY" else Decimal(0),
        "sebi_charge": _paise(sebi),
        "gst": _paise((brokerage + txn + sebi) * Decimal("0.18")),
    }


class PaperChargesCalculator:
    """Lightweight local charges estimate for paper trading."""

    def estimate(
        self,
        *,
        price: Decimal,
        quantity: int,
        instrument_type: str | None = None,
        exchange: str | None = None,
        product: str | None = None,
        side: str | None = None,
    ) -> Decimal:
        return self.estimate_contract(
            price=price, quantity=quantity, instrument_type=instrument_type,
            exchange=exchange, product=product, side=side,
        ).total_charges

    def estimate_contract(
        self,
        *,
        price: Decimal,
        quantity: int,
        instrument_type: str | None = None,
        exchange: str | None = None,
        product: str | None = None,
        side: str | None = None,
        first_fill: bool = True,
    ) -> ExecutionCostContract:
        turnover = Decimal(price or 0) * Decimal(max(int(quantity), 0))
        kind = str(instrument_type or "").upper()
        venue = str(exchange or "").upper()
        direction = str(side or "").upper()
        if kind in {"CE", "PE"} and venue in {"NFO", "BFO"} and direction in {"BUY", "SELL"} and turnover > 0:
            components = _option_components(turnover, venue, direction, first_fill)
        else:
            # Preserve the generic estimate for other products and legacy callers without a side.
            rate = Decimal("0.0003")
            if kind in {"CE", "PE", "FUT"}:
                rate = Decimal("0.0005")
            elif venue == "MCX":
                rate = Decimal("0.0006")
            components = {"brokerage": _paise(turnover * rate)}
        total = sum(components.values())
        return ExecutionCostContract(
            charges_estimate=total,
            **components,
            total_charges=total,
            charges_status=ChargesStatus.ESTIMATED,
            raw={
                "source": "paper_estimator",
                "instrument_type": str(instrument_type or ""),
                "exchange": str(exchange or ""),
                "product": str(product or ""),
            },
        )
