from __future__ import annotations

from dataclasses import dataclass


ACCOUNT_CLOSE_AUTHORITIES = ("account_close", "kill_switch")


def is_account_close(kind):
    return kind in ACCOUNT_CLOSE_AUTHORITIES


@dataclass(frozen=True)
class ReductionTarget:
    account_id: str
    exchange: str
    tradingsymbol: str
    instrument_token: int
    product: str
    target_qty: int | None
    strategy_id: str | None
    run_id: str | None
    close_side: str | None = None
    retained_own_qty: int = 0


@dataclass(frozen=True)
class ReductionAuthority:
    kind: str
    operation_id: str
    parent_id: str | None
    actor: str
    reason: str


@dataclass(frozen=True)
class ReductionResult:
    status: str
    remaining: int
    orders: list[dict]
    detail: str


@dataclass(frozen=True)
class BrokerPosition:
    exchange: str
    tradingsymbol: str
    instrument_token: int
    product: str
    quantity: int
    day_buy_quantity: int
    day_sell_quantity: int

