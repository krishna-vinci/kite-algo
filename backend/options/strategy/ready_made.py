from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, get_args

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.broker_api.instruments.instruments_repository import options_exchange_for
from backend.options.market.freshness import (
    OPTION_CHAIN_MAX_AGE_SECONDS,
    OPTION_CHAIN_STALE,
    OPTION_CHAIN_UNAVAILABLE,
    OPTION_GREEKS_UNAVAILABLE,
    _as_datetime,
    _finite,
)
from backend.options.market.greeks import aggregate_run_greeks, build_greeks_view
from backend.options.market.service import OptionsMarketService
from backend.strategies.risk_policy import classify_structure_family, worst_case_loss_inr

Structure = Literal[
    "long_straddle", "short_straddle", "long_strangle", "short_strangle",
    "iron_condor", "bull_call_spread", "bear_put_spread", "buy_call", "buy_put",
]
READY_MADE_STRUCTURES = get_args(Structure)
GREEKS = ("delta", "gamma", "theta", "vega")


class ReadyMadeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    structure: Structure
    underlying: str = Field(default="NIFTY", min_length=1)
    expiry: str = Field(default="nearest", min_length=1)
    distance_strikes: int | None = Field(default=None, ge=0)
    delta: float | None = Field(default=None, gt=0, lt=1)
    wing_width: int = Field(default=2, ge=1)
    lots: int = Field(default=1, ge=1)
    stop_inr: float | None = Field(default=None, ge=0.01)
    target_inr: float | None = Field(default=None, ge=0.01)


def _refusal(code: str, message: str) -> HTTPException:
    status = 503 if code in {OPTION_CHAIN_STALE, OPTION_CHAIN_UNAVAILABLE, OPTION_GREEKS_UNAVAILABLE} else 422
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _selection_inputs(params: ReadyMadeRequest) -> list[dict]:
    structure = params.structure
    if params.delta is not None and params.distance_strikes is not None:
        raise _refusal("READY_MADE_INVALID_DISTANCE", "Choose strike distance or delta.")
    if structure.endswith("straddle") and (params.delta is not None or params.distance_strikes):
        raise _refusal("READY_MADE_INVALID_DISTANCE", "A straddle uses the at-the-money strike.")

    wide = structure.endswith("strangle") or structure == "iron_condor"
    distance = params.distance_strikes if params.distance_strikes is not None else int(wide)
    if wide and params.delta is None and distance == 0:
        raise _refusal("READY_MADE_INVALID_DISTANCE", "Use at least one strike of distance for each side.")
    types = ["CE", "PE"]
    if structure in {"buy_call", "bull_call_spread"}:
        types = ["CE"]
    elif structure in {"buy_put", "bear_put_spread"}:
        types = ["PE"]
    return [
        {
            "option_type": kind,
            **(
                {"delta_target": params.delta if kind == "CE" else -params.delta}
                if params.delta is not None else {"offset": f"OTM{distance}" if distance else "ATM"}
            ),
        }
        for kind in types
    ]


def _outer_strike(rows: list[dict], leg: dict, width: int) -> float:
    kind = leg["option_type"]
    strikes = sorted(
        (row["strike"] for row in rows if row.get(kind.lower()) and row["strike"] is not None),
        reverse=kind == "PE",
    )
    index = strikes.index(leg["strike"]) + width
    if index >= len(strikes):
        raise _refusal("SELECTION_POLICY_UNRESOLVABLE", f"No {kind} contract at the requested wing width.")
    return strikes[index]


def _breakevens(legs: list[dict], credit: float) -> list[float]:
    strikes = sorted({0.0, *(leg["strike"] for leg in legs)})
    values = [
        credit + sum(
            leg["signed_quantity"] * max(0, spot - leg["strike"] if leg["option_type"] == "CE" else leg["strike"] - spot)
            for leg in legs
        )
        for spot in strikes
    ]
    zeros = {spot for spot, value in zip(strikes, values) if abs(value) < 1e-8}
    for left, right, at_left, at_right in zip(strikes, strikes[1:], values, values[1:]):
        if at_left * at_right < 0:
            zeros.add(left - at_left * (right - left) / (at_right - at_left))
    tail_slope = sum(leg["signed_quantity"] for leg in legs if leg["option_type"] == "CE")
    if tail_slope and values[-1] * tail_slope < 0:
        zeros.add(strikes[-1] - values[-1] / tail_slope)
    return sorted({round(spot, 2) for spot in zeros})


def build_ready_made(
    market: OptionsMarketService, params: ReadyMadeRequest, *, now: datetime | None = None
) -> dict:
    """Price the chosen contracts and return the exact proposal payload and its preview."""
    underlying = params.underlying.upper()
    picks = _selection_inputs(params)
    try:
        chain = market.get_chain(underlying, params.expiry, require_live_spot=True)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        if detail.get("code") == OPTION_CHAIN_STALE:
            raise
        if detail.get("code") == "OPTION_INVALID_EXPIRY_SELECTOR":
            raise _refusal("OPTION_EXPIRY_UNRESOLVABLE", detail["message"]) from exc
        raise _refusal(OPTION_CHAIN_UNAVAILABLE, f"No active chain for {underlying}.") from exc

    moment = now or datetime.now(timezone.utc)
    snapshot_time = _as_datetime(chain.get("updated_at"))
    spot = _finite(chain.get("spot_ltp"))
    rows = chain.get("chain") or []
    if not snapshot_time or not rows or spot is None or spot <= 0 or chain.get("resource_error"):
        raise _refusal(OPTION_CHAIN_UNAVAILABLE, f"No complete chain for {underlying}.")
    if not 0 <= (moment - snapshot_time).total_seconds() <= OPTION_CHAIN_MAX_AGE_SECONDS:
        raise _refusal(OPTION_CHAIN_STALE, f"The chain for {underlying} is stale.")

    underlying, expiry = chain["underlying"], chain["expiry"]

    def resolve(selection: list[dict]) -> list[dict]:
        result = market.resolve_selection(underlying, {"expiry": expiry, "legs": selection})
        if result["updated_at"] != chain["updated_at"]:
            raise _refusal(OPTION_CHAIN_UNAVAILABLE, "The chain changed during selection. Retry the preview.")
        return result["resolved"]

    contracts = resolve(picks)
    structure = params.structure
    atm = _finite(chain.get("atm_strike"))
    wide = structure.endswith("strangle") or structure == "iron_condor"
    if structure.endswith("straddle") and contracts[0]["strike"] != contracts[1]["strike"]:
        raise _refusal("SELECTION_POLICY_UNRESOLVABLE", "Both straddle contracts must share a strike.")
    if wide and (
        atm is None or not contracts[1]["strike"] < atm < contracts[0]["strike"]
    ):
        raise _refusal("SELECTION_POLICY_UNRESOLVABLE", "Select a put below ATM and a call above ATM.")

    is_short = structure.startswith("short_") or structure == "iron_condor"
    sides = ["SELL" if is_short else "BUY"] * len(contracts)
    naked = structure in {"short_straddle", "short_strangle"}
    roles = ["naked" if naked else "short" if is_short else None] * len(contracts)
    if structure == "iron_condor" or structure.endswith("_spread"):
        wings = [
            {"option_type": leg["option_type"], "strike": _outer_strike(rows, leg, params.wing_width)}
            for leg in contracts
        ]
        if not is_short:
            roles[0] = "hedge"
        contracts += resolve(wings)
        sides += ["BUY" if is_short else "SELL"] * len(wings)
        roles += ["hedge" if is_short else "short"] * len(wings)

    packets = {
        packet["token"]: packet for row in rows for kind in ("ce", "pe")
        if (packet := row.get(kind)) and packet.get("token") is not None
    }
    legs, proposal_legs = [], []
    warnings = ["Premium and expiry payoff estimates use chain prices and exclude charges."]
    exchange = options_exchange_for(underlying)
    for contract, side, role in zip(contracts, sides, roles):
        packet = packets.get(contract["instrument_token"]) or {}
        symbol = contract["tradingsymbol"]
        price = _finite(packet.get("ltp"))
        tick_time = _as_datetime(packet.get("updated_at"))
        if price is None or price <= 0 or tick_time is None:
            raise _refusal(OPTION_CHAIN_UNAVAILABLE, f"No current price for {symbol}.")
        if not 0 <= (moment - tick_time).total_seconds() <= OPTION_CHAIN_MAX_AGE_SECONDS:
            raise _refusal(OPTION_CHAIN_STALE, f"The quote for {symbol} is stale.")
        greeks = {key: _finite(packet.get(key)) for key in (*GREEKS, "iv")}
        if any(value is None for value in greeks.values()):
            raise _refusal(OPTION_GREEKS_UNAVAILABLE, f"Greeks are missing for {symbol}.")
        if packet.get("iv_source") == "expiry_fallback":
            warnings.append(f"{symbol} uses an expiry-wide volatility estimate.")

        strike, kind = contract["strike"], contract["option_type"]
        quantity = contract["lot_size"] * params.lots
        legs.append({
            "symbol": symbol, "exchange": exchange, "strike": strike, "option_type": kind,
            "side": side, "role": role, "quantity": quantity, "price": price, "greeks": greeks,
            "signed_quantity": quantity if side == "BUY" else -quantity, "reference_price": price,
        })
        # Pin the strikes used to price the rules. The proposal compiler still
        # resolves and validates these contracts against the chain and catalog.
        proposal_legs.append({
            "side": side, "role": role, "selection": {"option_type": kind, "strike": strike},
            "reference_price": price,
        })

    net_greeks = aggregate_run_greeks(
        [(leg["symbol"], leg["signed_quantity"]) for leg in legs],
        build_greeks_view(rows), now=moment, max_age_seconds=OPTION_CHAIN_MAX_AGE_SECONDS,
    )
    credit = -sum(leg["signed_quantity"] * leg["price"] for leg in legs)
    loss = worst_case_loss_inr(legs)
    profit = worst_case_loss_inr([{**leg, "signed_quantity": -leg["signed_quantity"]} for leg in legs])
    if naked:
        warnings.append("Unhedged shorts can lose more than the stop amount if prices gap.")
    if params.stop_inr is None:
        premium = abs(credit) or sum(leg["quantity"] * leg["price"] for leg in legs)
        stop = premium if naked else premium / 2
        if loss:
            stop = min(stop, loss / 2)
        stop = max(0.01, round(stop, 2))
    else:
        stop = params.stop_inr
    rules = [{
        "key": "stop_loss", "label": "Stop loss (₹)", "metric": "strategy_mtm",
        "role": "hard_stop", "operator": "lte", "threshold": -stop, "action": "exit",
    }]
    if params.target_inr is not None:
        rules.append({
            "key": "profit_target", "label": "Profit target (₹)", "metric": "strategy_mtm",
            "role": "profit_target", "operator": "gte", "threshold": params.target_inr, "action": "exit",
        })
    if loss is not None and stop > loss:
        warnings.append("The stop exceeds the estimated maximum loss at expiry.")
    if profit is not None and params.target_inr is not None and params.target_inr > profit:
        warnings.append("The target exceeds the estimated maximum profit at expiry.")

    return {
        "structure": structure, "underlying": underlying, "expiry": expiry, "spot": spot,
        "updated_at": chain["updated_at"],
        "legs": [
            {key: value for key, value in leg.items() if key not in {"signed_quantity", "reference_price"}}
            for leg in legs
        ],
        "net_premium": {
            "type": "credit" if credit > 0 else "debit" if credit < 0 else "even",
            "amount_inr": round(abs(credit), 2),
            "points": round(credit / min(leg["quantity"] for leg in legs), 6),
        },
        "net_greeks": {key: net_greeks[key] for key in GREEKS},
        "max_loss_inr": None if loss is None else round(loss, 2),
        "max_profit_inr": None if profit is None else round(profit, 2),
        "breakevens": _breakevens(legs, credit),
        "rules": rules,
        "warnings": warnings,
        "risk_policy": {
            "allowed_structure_families": [classify_structure_family(legs)],
            "expiry_policy": ["exit_before_cutoff"],
            "naked_permitted": naked,
        },
        "payload": {
            "underlying": underlying, "expiry": expiry, "product": "NRML",
            "structure_id": structure, "structure_units": params.lots,
            "expiry_policy": "exit_before_cutoff",
            "legs": proposal_legs,
            "protection_policy": {"naked": naked, "rules": rules},
        },
    }
