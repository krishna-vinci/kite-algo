from __future__ import annotations

import math
import time
from concurrent.futures import Future
from datetime import date, datetime, time as wall_time, timezone
from threading import Lock
from typing import Any, Callable, Literal, Optional, get_args

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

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
from backend.options.protection.metrics import premium_change_pct
from backend.options.protection.runtime import OPTION_EXIT_PRECEDENCE
from backend.strategies.market_session import IST
from backend.strategies.risk_policy import (
    classify_structure_family, uncovered_ready_made_shorts, worst_case_loss_inr,
)

from .compiler import _infer_strategy_shape, compile_option_strategy_preview
from .models import MetricKind, NormalizedRule, RuleRole, SelectedOptionLeg, StrategyProtectionPreferences

Structure = Literal[
    "long_straddle", "short_straddle", "long_strangle", "short_strangle",
    "iron_condor", "iron_fly", "bull_call_spread", "bear_put_spread", "buy_call", "buy_put",
]
READY_MADE_STRUCTURES = get_args(Structure)
GREEKS = ("delta", "gamma", "theta", "vega")


class LegRequest(BaseModel):
    """One exact contract chosen in the builder."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    option_type: Literal["CE", "PE"]
    strike: float = Field(gt=0)
    side: Literal["BUY", "SELL"]
    lots: int = Field(default=1, ge=1)
    expiry: date


class TrailingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    metric: Literal["strategy_mtm"] = "strategy_mtm"
    activate_at_inr: float = Field(gt=0)
    trail_by_inr: float = Field(gt=0)


class TrailingPctRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    activate_pct: float = Field(gt=0)
    giveback_pct: float = Field(gt=0)


class StrategyExits(BaseModel):
    """Owner exit choices. A field sent as null switches that rule off."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    index_lower: float | None = Field(default=None, gt=0)
    index_upper: float | None = Field(default=None, gt=0)
    premium_stop_pct: float | None = Field(default=None, gt=0)
    premium_target_pct: float | None = Field(default=None, gt=0)
    trailing_pct: TrailingPctRequest | None = None
    time_exit: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    max_loss_inr: float | None = Field(default=None, gt=0)


class ExitsRequest(StrategyExits):
    premium_stop_pts: float | None = Field(default=None, gt=0)
    premium_target_pts: float | None = Field(default=None, gt=0)
    mtm_stop_inr: float | None = Field(default=None, ge=0.01)
    mtm_target_inr: float | None = Field(default=None, ge=0.01)
    trailing: TrailingRequest | None = None

    @model_validator(mode="after")
    def _one_unit_per_premium_rule(self):
        for name in ("premium_stop", "premium_target"):
            if getattr(self, f"{name}_pts") is not None and getattr(self, f"{name}_pct") is not None:
                raise ValueError(f"Give {name} in points or percent, not both.")
        if self.trailing is not None and self.trailing_pct is not None:
            raise ValueError("Give trailing in rupees or percent, not both.")
        return self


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
    legs: list[LegRequest] | None = Field(default=None, min_length=1, max_length=8)
    exits: ExitsRequest | None = None
    use_family_defaults: bool = False
    tag: Literal["plan", "intuition"] | None = None


def _refusal(code: str, message: str) -> HTTPException:
    status = 503 if code in {OPTION_CHAIN_STALE, OPTION_CHAIN_UNAVAILABLE, OPTION_GREEKS_UNAVAILABLE} else 422
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _selection_inputs(params: ReadyMadeRequest) -> list[dict]:
    structure = params.structure
    if params.delta is not None and params.distance_strikes is not None:
        raise _refusal("READY_MADE_INVALID_DISTANCE", "Choose strike distance or delta.")
    if (structure.endswith("straddle") or structure == "iron_fly") and (params.delta is not None or params.distance_strikes):
        raise _refusal("READY_MADE_INVALID_DISTANCE", "This structure uses the at-the-money strike.")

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


def _explicit_selection(params: ReadyMadeRequest) -> tuple[str, list[dict]]:
    """The exact contracts from the builder, and the single expiry they share."""
    if params.delta is not None or params.distance_strikes is not None or "wing_width" in params.model_fields_set:
        raise _refusal("READY_MADE_LEGS_WITH_SELECTION", "Explicit legs replace delta, strike distance and wing width.")
    legs = params.legs or []
    expiries = {leg.expiry for leg in legs}
    if len(expiries) > 1:
        raise _refusal("READY_MADE_MIXED_EXPIRY", "All legs must share one expiry. Calendar structures are not supported.")
    keys = [(leg.option_type, leg.strike) for leg in legs]
    if len(set(keys)) != len(keys):
        raise _refusal("READY_MADE_DUPLICATE_LEG", "Each strike and option type can appear once.")
    return expiries.pop().isoformat(), [{"option_type": leg.option_type, "strike": leg.strike} for leg in legs]


def _strike_step(rows: list[dict]) -> float:
    strikes = sorted({row["strike"] for row in rows if row.get("strike") is not None})
    gaps = [b - a for a, b in zip(strikes, strikes[1:]) if b > a]
    return min(gaps) if gaps else 1.0


def _atm_iv(chain: dict, rows: list[dict], legs: list[dict]) -> float | None:
    atm = _finite(chain.get("atm_strike"))
    values = []
    for row in rows:
        if atm is not None and row.get("strike") == atm:
            values += [_finite((row.get(kind) or {}).get("iv")) for kind in ("ce", "pe")]
    values = [value for value in values if value and value > 0]
    if not values:
        values = [value for value in (leg["greeks"].get("iv") for leg in legs) if value and value > 0]
    if not values:
        return None
    iv = sum(values) / len(values)
    return iv / 100 if iv > 3 else iv


def _years_to_expiry(expiry: str, now: datetime) -> float:
    # NSE options settle at 15:30 IST, which is 10:00 UTC.
    end = datetime.fromisoformat(expiry).replace(hour=10, tzinfo=timezone.utc)
    return max(0.0, (end - now).total_seconds()) / (365 * 86400)


def _probability_of_profit(legs: list[dict], credit: float, spot: float, iv: float | None, years: float) -> float | None:
    """Chance the structure ends in profit at expiry, with a lognormal spot and zero drift."""
    if iv is None or iv <= 0 or years <= 0 or spot <= 0:
        return None
    spread = iv * math.sqrt(years)

    def below(level: float) -> float:
        if level <= 0:
            return 0.0
        z = (math.log(level / spot) + spread * spread / 2) / spread
        return 0.5 * math.erfc(-z / math.sqrt(2))

    def pnl(level: float) -> float:
        return credit + sum(
            leg["signed_quantity"] * max(0, level - leg["strike"] if leg["option_type"] == "CE" else leg["strike"] - level)
            for leg in legs
        )

    edges = [0.0, *_breakevens(legs, credit)]
    total = 0.0
    for left, right in zip(edges, [*edges[1:], None]):
        middle = (left + right) / 2 if right is not None else max(left, spot) * 1.5 + 1
        if pnl(middle) > 0:
            total += (1.0 if right is None else below(right)) - below(left)
    return round(min(max(total, 0.0), 1.0), 4)


def _round_step(value: float, step: float, *, up: bool) -> float:
    return (math.ceil(value / step) if up else math.floor(value / step)) * step


def _default_exits(
    *, family: str, bias: str, spot: float, step: float, sigma_move: float,
    legs: list[dict], credit: float, debit_spread: bool,
) -> StrategyExits:
    lower = upper = None
    stop_pct = target_pct = None
    if family == "neutral_short_premium":
        short_put = min(leg["strike"] for leg in legs if leg["side"] == "SELL" and leg["option_type"] == "PE")
        short_call = max(leg["strike"] for leg in legs if leg["side"] == "SELL" and leg["option_type"] == "CE")
        lower = min(short_put, _round_step(spot, step, up=True)) - step
        upper = max(short_call, _round_step(spot, step, up=False)) + step
        if credit:
            stop_pct, target_pct = 100.0, 50.0
    elif family == "directional":
        reach = max(sigma_move, 0.005 * spot)
        near = max(0.5 * sigma_move, 0.004 * spot)
        down, up = (near, reach) if bias == "bullish" else (reach, near)
        lower = _round_step(spot - down, step, up=False)
        upper = _round_step(spot + up, step, up=True)
        if credit:
            stop_pct, target_pct = 40.0, 50.0 if debit_spread else 100.0
    elif family == "long_vol" and credit:
        stop_pct, target_pct = 30.0, 50.0
    return StrategyExits(
        index_lower=lower if lower is not None and lower > 0 else None, index_upper=upper,
        premium_stop_pct=stop_pct, premium_target_pct=target_pct,
        trailing_pct=TrailingPctRequest(activate_pct=30, giveback_pct=15), time_exit="15:15",
    )


_LEGACY_EXIT_FIELDS = {"premium_stop_pts", "premium_target_pts", "mtm_stop_inr", "mtm_target_inr", "trailing"}
_V2_EXIT_FIELDS = {"trailing_pct", "time_exit", "max_loss_inr"}


def _merge_exits(defaults: dict, params: ReadyMadeRequest) -> ExitsRequest:
    merged = dict(defaults)
    sent = params.exits.model_dump(exclude_unset=True) if params.exits is not None else {}
    for name in ("stop_inr", "target_inr"):
        value = getattr(params, name)
        if value is not None:
            merged[f"mtm_{name}"] = value
    for name in ("premium_stop", "premium_target"):
        if sent.keys() & {f"{name}_pts", f"{name}_pct"}:
            merged[f"{name}_pts"] = None
            merged[f"{name}_pct"] = None
    if "trailing" in sent:
        merged["trailing_pct"] = None
    merged.update(sent)
    return ExitsRequest.model_validate(merged)


def _preferences(exits: ExitsRequest, *, legacy: bool = False) -> StrategyProtectionPreferences:
    trailing = exits.trailing
    prefs = {
        "index_lower_boundary": exits.index_lower,
        "index_upper_boundary": exits.index_upper,
        "combined_premium_stoploss": exits.premium_stop_pts,
        "combined_premium_target": exits.premium_target_pts,
        "basket_mtm_stoploss": exits.mtm_stop_inr,
        "basket_mtm_target": exits.mtm_target_inr,
    }
    disabled = [name for name, value in prefs.items() if value is None]
    stop_pct = exits.premium_stop_pct if legacy else None
    target_pct = exits.premium_target_pct if legacy else None
    if stop_pct is not None and "combined_premium_stoploss" in disabled:
        disabled.remove("combined_premium_stoploss")
    if target_pct is not None and "combined_premium_target" in disabled:
        disabled.remove("combined_premium_target")
    return StrategyProtectionPreferences(
        **prefs,
        disabled_inputs=disabled,
        combined_premium_stoploss_pct=stop_pct,
        combined_premium_target_pct=target_pct,
        trailing_activate_at=trailing.activate_at_inr if trailing else None,
        trailing_trail_by=trailing.trail_by_inr if trailing else None,
    )


def _frozen_rule(rule: NormalizedRule) -> dict:
    frozen = {
        "key": rule.key, "label": rule.label, "metric": rule.metric.value, "role": rule.role.value,
        "operator": rule.operator, "threshold": rule.threshold, "action": "exit",
    }
    if rule.activate_at is not None:
        frozen.update(activate_at=rule.activate_at, trail_by=rule.trail_by)
    return frozen


def _whole_strategy_rules(exits: ExitsRequest, *, debit_spread: bool) -> list[dict]:
    rules = []

    def add(key, label, metric, role, operator, threshold, **extra):
        rules.append(dict(
            key=key, label=label, metric=metric, role=role, operator=operator,
            threshold=threshold, action="exit", **extra,
        ))

    if exits.premium_stop_pct is not None:
        add("premium_stop", "Premium stop", "premium_change_pct", "hard_stop", "lte", -exits.premium_stop_pct)
    if exits.premium_target_pct is not None:
        metric = "max_profit_captured_pct" if debit_spread else "premium_change_pct"
        label = "Maximum profit target" if debit_spread else "Premium target"
        add("premium_target", label, metric, "profit_target", "gte", exits.premium_target_pct)
    if exits.trailing_pct is not None:
        activation = exits.trailing_pct.activate_pct
        add("trailing_stop", "Premium trailing stop", "premium_change_pct", "trailing_stop", "lte",
            activation, activate_at=activation, trail_by=exits.trailing_pct.giveback_pct)
    if exits.time_exit is not None:
        cutoff = wall_time.fromisoformat(exits.time_exit)
        add("time_exit", "Time exit (IST)", "nse_minutes", "hard_stop", "gte", cutoff.hour * 60 + cutoff.minute)
    if exits.max_loss_inr is not None:
        add("max_loss_inr", "Maximum loss", "strategy_mtm", "emergency_guard", "lte", -exits.max_loss_inr)
    return rules


def _rule_view(
    rule: dict, *, spot: float, credit: float, quantity: int, profit: float | None, now: datetime,
) -> dict:
    metric = rule["metric"]
    threshold = rule["threshold"]
    inr = None
    display_threshold = threshold
    downward = rule["operator"] == "lte"
    at_trigger = rule["activate_at"] - rule["trail_by"] if rule["role"] == "trailing_stop" else threshold
    if metric == "index_ltp":
        unit, current = "index", spot
    elif metric == "nse_minutes":
        local = now.astimezone(IST)
        unit, current = "time", local.hour * 60 + local.minute
        display_threshold = f"{int(threshold) // 60:02d}:{int(threshold) % 60:02d}"
    elif metric == "strategy_mtm":
        unit, current, inr = "inr", 0.0, at_trigger
    elif metric == "combined_premium":
        # Legacy point rules still trigger on their absolute mark. Display the
        # equivalent signed P&L as a percentage of the quoted entry premium.
        inr = credit - threshold * quantity
        unit, current = "pct", 0.0
        display_threshold = premium_change_pct(inr, credit)
        downward = not downward
    else:
        unit, current = "pct", 0.0
        basis = profit if metric == "max_profit_captured_pct" else abs(credit)
        if basis:
            inr = at_trigger * basis / 100
    distance = None
    if display_threshold is not None:
        distance = threshold - current if metric == "nse_minutes" else display_threshold - current
        if downward and rule["role"] != "trailing_stop":
            distance = -distance
    return {
        **rule, "unit": unit,
        "threshold": round(display_threshold, 6) if isinstance(display_threshold, (int, float)) else display_threshold,
        "distance_now": None if distance is None else round(distance, 2),
        "inr_at_trigger": None if inr is None else round(inr, 2),
    }


def _legacy_rules(exits: ExitsRequest) -> list[NormalizedRule]:
    rules = []
    if exits.mtm_stop_inr is not None:
        rules.append(NormalizedRule(
            key="stop_loss", label="Stop loss (₹)", metric=MetricKind.STRATEGY_MTM,
            role=RuleRole.HARD_STOP, operator="lte", threshold=-exits.mtm_stop_inr, source="user_input",
        ))
    if exits.mtm_target_inr is not None:
        rules.append(NormalizedRule(
            key="profit_target", label="Profit target (₹)", metric=MetricKind.STRATEGY_MTM,
            role=RuleRole.PROFIT_TARGET, operator="gte", threshold=exits.mtm_target_inr, source="user_input",
        ))
    return rules


def _check_exit_levels(exits: ExitsRequest, spot: float) -> None:
    lower, upper = exits.index_lower, exits.index_upper
    if lower is not None and lower >= spot:
        raise _refusal("READY_MADE_EXIT_INVALID", "The lower index exit must be below the current index.")
    if upper is not None and upper <= spot:
        raise _refusal("READY_MADE_EXIT_INVALID", "The upper index exit must be above the current index.")


def build_ready_made(
    market: OptionsMarketService, params: ReadyMadeRequest, *, now: datetime | None = None,
) -> dict:
    """Price the chosen contracts and return the exact proposal payload and its preview."""
    underlying = params.underlying.upper()
    explicit = params.legs is not None
    if explicit:
        expiry_request, picks = _explicit_selection(params)
    else:
        expiry_request, picks = params.expiry, _selection_inputs(params)
    try:
        chain = market.get_chain(underlying, expiry_request, require_live_spot=True)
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
        try:
            result = market.resolve_selection(underlying, {"expiry": expiry, "legs": selection})
        except HTTPException as exc:
            if not explicit or exc.status_code == 422:
                raise
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            raise _refusal(detail.get("code") or "OPTION_SELECTION_UNRESOLVABLE", str(detail.get("message") or exc.detail)) from exc
        if result["updated_at"] != chain["updated_at"]:
            raise _refusal(OPTION_CHAIN_UNAVAILABLE, "The chain changed during selection. Retry the preview.")
        return result["resolved"]

    contracts = resolve(picks)
    structure = params.structure
    if explicit:
        sides = [leg.side for leg in params.legs]
        lots_by_leg = [leg.lots for leg in params.legs]
    else:
        atm = _finite(chain.get("atm_strike"))
        wide = structure.endswith("strangle") or structure == "iron_condor"
        if (structure.endswith("straddle") or structure == "iron_fly") and contracts[0]["strike"] != contracts[1]["strike"]:
            raise _refusal("SELECTION_POLICY_UNRESOLVABLE", "Both straddle contracts must share a strike.")
        if wide and (
            atm is None or not contracts[1]["strike"] < atm < contracts[0]["strike"]
        ):
            raise _refusal("SELECTION_POLICY_UNRESOLVABLE", "Select a put below ATM and a call above ATM.")

        is_short = structure.startswith("short_") or structure in {"iron_condor", "iron_fly"}
        sides = ["SELL" if is_short else "BUY"] * len(contracts)
        if structure in {"iron_condor", "iron_fly"} or structure.endswith("_spread"):
            wings = [
                {"option_type": leg["option_type"], "strike": _outer_strike(rows, leg, params.wing_width)}
                for leg in contracts
            ]
            contracts += resolve(wings)
            sides += ["BUY" if is_short else "SELL"] * len(wings)
        lots_by_leg = [1] * len(contracts)

    packets = {
        packet["token"]: packet for row in rows for kind in ("ce", "pe")
        if (packet := row.get(kind)) and packet.get("token") is not None
    }
    legs, proposal_legs = [], []
    warnings = ["Premium and expiry payoff estimates use chain prices and exclude charges."]
    exchange = options_exchange_for(underlying)
    for contract, side, leg_lots in zip(contracts, sides, lots_by_leg):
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
        quantity = contract["lot_size"] * leg_lots * params.lots
        legs.append({
            "symbol": symbol, "exchange": exchange, "strike": strike, "option_type": kind,
            "side": side, "expiry": expiry, "quantity": quantity, "price": price, "greeks": greeks,
            "book": packet.get("book"), "updated_at": tick_time.isoformat(),
            "signed_quantity": quantity if side == "BUY" else -quantity, "reference_price": price,
            "token": contract["instrument_token"], "lot_size": contract["lot_size"], "lots": leg_lots,
        })
        # Pin the strikes used to price the rules. The proposal compiler still
        # resolves and validates these contracts against the chain and catalog.
        proposal_leg = {
            "side": side, "selection": {"option_type": kind, "strike": strike},
            "reference_price": price,
        }
        if explicit:
            proposal_leg["ratio"] = leg_lots
        proposal_legs.append(proposal_leg)

    uncovered = uncovered_ready_made_shorts(legs)
    naked = bool(uncovered)
    for leg, proposal_leg in zip(legs, proposal_legs):
        if leg["side"] == "SELL":
            role = "naked" if (expiry, leg["option_type"]) in uncovered else "short"
        else:
            role = "hedge" if "SELL" in sides else None
        leg["role"] = proposal_leg["role"] = role

    net_greeks = aggregate_run_greeks(
        [(leg["symbol"], leg["signed_quantity"]) for leg in legs],
        build_greeks_view(rows), now=moment, max_age_seconds=OPTION_CHAIN_MAX_AGE_SECONDS,
        expected_tokens={leg["symbol"].upper(): leg["token"] for leg in legs},
    )
    if not net_greeks["available"]:
        raise _refusal(OPTION_GREEKS_UNAVAILABLE, "Cannot verify Greeks for all selected contracts.")
    credit = -sum(leg["signed_quantity"] * leg["price"] for leg in legs)
    loss = worst_case_loss_inr(legs)
    profit = worst_case_loss_inr([{**leg, "signed_quantity": -leg["signed_quantity"]} for leg in legs])
    if naked:
        warnings.append("Unhedged shorts can lose more than the stop amount if prices gap.")
    unit_quantity = min(leg["quantity"] for leg in legs)

    selected = [
        SelectedOptionLeg(
            instrument_token=leg["token"], tradingsymbol=leg["symbol"], strike=leg["strike"],
            option_type=leg["option_type"], transaction_type=leg["side"], ltp=leg["price"],
            lot_size=leg["lot_size"], lots=leg["lots"] * params.lots, quantity=leg["quantity"],
            expiry_key=expiry,
        )
        for leg in legs
    ]
    template_id = None if explicit else structure
    _, inferred_family, bias, *_ = _infer_strategy_shape(
        template_id=template_id, strategy_type=structure, legs=selected,
    )
    family = inferred_family.value.replace("-", "_")

    iv = _atm_iv(chain, rows, legs)
    years = _years_to_expiry(expiry, moment)
    sigma_move = spot * (iv or 0.15) * math.sqrt(years)
    step = _strike_step(rows)
    risk_family = classify_structure_family(legs)
    debit_spread = risk_family == "vertical_spread" and credit < 0
    defaults = _default_exits(
        family=family, bias=bias, spot=spot, step=step, sigma_move=sigma_move,
        legs=legs, credit=round(credit, 8), debit_spread=debit_spread,
    )
    family_defaults = params.exits is not None or params.use_family_defaults
    sent = params.exits.model_fields_set if params.exits is not None else set()
    legacy_inputs = bool(sent & _LEGACY_EXIT_FIELDS or params.model_fields_set & {"stop_inr", "target_inr"})
    use_v2 = family_defaults and (params.use_family_defaults or bool(sent & _V2_EXIT_FIELDS) or not legacy_inputs)

    def compile_rules(exits: ExitsRequest) -> list[NormalizedRule]:
        return compile_option_strategy_preview(
            underlying=underlying, template_id=template_id, strategy_type=structure,
            current_spot=spot, legs=selected, protection_preferences=_preferences(exits, legacy=not use_v2),
        ).rules

    if use_v2:
        effective_defaults = defaults.model_dump()
    else:
        premium = abs(credit) or sum(leg["quantity"] * leg["price"] for leg in legs)
        default_stop = premium if naked else premium / 2
        if loss:
            default_stop = min(default_stop, loss / 2)
        effective_defaults = {"mtm_stop_inr": max(0.01, round(default_stop, 2))}
        if family_defaults:
            target = premium * (0.5 if credit > 0 else 1.0)
            effective_defaults["mtm_target_inr"] = round(min(target, profit) if profit else target, 2) or None
            if family == "neutral_short_premium":
                reach = max(sigma_move, 0.005 * spot)
                effective_defaults.update(
                    index_lower=_round_step(spot - reach, step, up=False),
                    index_upper=_round_step(spot + reach, step, up=True),
                )
            elif family == "directional":
                effective_defaults.update(index_lower=defaults.index_lower, index_upper=defaults.index_upper)
            if family in {"neutral_short_premium", "long_vol"}:
                stop_pct = 100 if family == "neutral_short_premium" else 30
                entry_points = abs(credit) / unit_quantity
                effective_defaults.update(
                    premium_stop_pts=round(entry_points * stop_pct / 100, 2) or None,
                    premium_target_pts=round(entry_points * 0.5, 2) or None,
                )
            if explicit:
                current = {"index_ltp": spot, "combined_premium": round(credit, 2) / unit_quantity, "strategy_mtm": 0.0}
                for rule in compile_rules(ExitsRequest.model_validate(effective_defaults)):
                    value = current[rule.metric.value]
                    if (value <= rule.threshold if rule.operator == "lte" else value >= rule.threshold):
                        if rule.metric == MetricKind.INDEX_LTP:
                            key = "index_lower" if rule.operator == "lte" else "index_upper"
                        elif rule.metric == MetricKind.COMBINED_PREMIUM:
                            key = "premium_stop_pts" if rule.role == RuleRole.HARD_STOP else "premium_target_pts"
                        else:
                            key = "mtm_stop_inr" if rule.role == RuleRole.HARD_STOP else "mtm_target_inr"
                        effective_defaults[key] = None
                        warnings.append(f"Omitted the default {rule.label} because it is already breached at entry.")
    exits = _merge_exits(effective_defaults, params)
    _check_exit_levels(exits, spot)
    if family_defaults:
        rules = [_frozen_rule(rule) for rule in compile_rules(exits)]
    else:
        rules = [_frozen_rule(rule) for rule in _legacy_rules(exits)]
    if use_v2:
        for rule in rules:
            if rule["metric"] == "index_ltp":
                rule["threshold"] = exits.index_lower if rule["operator"] == "lte" else exits.index_upper
        # Explicit index levels can also be used for long-vol baskets.
        if family == "long_vol":
            for key, level, operator in (
                ("index_lower", exits.index_lower, "lte"), ("index_upper", exits.index_upper, "gte"),
            ):
                if level is not None:
                    rules.append(dict(key=key, label=key.replace("_", " "), metric="index_ltp",
                                      role="hard_stop", operator=operator, threshold=level, action="exit"))
        rules.extend(_whole_strategy_rules(exits, debit_spread=debit_spread))
    elif family == "long_vol" and (exits.index_lower is not None or exits.index_upper is not None):
        warnings.append("Index exits do not apply to long volatility structures and were ignored.")
    elif family == "directional" and any(
        value is not None for value in (exits.premium_stop_pts, exits.premium_target_pts, exits.premium_stop_pct, exits.premium_target_pct)
    ):
        warnings.append("Premium exits do not apply to directional structures and were ignored.")
    strategy_exits = exits.model_dump(
        include=set(StrategyExits.model_fields) if use_v2 else set(ExitsRequest.model_fields) - _V2_EXIT_FIELDS,
    )
    stop = exits.mtm_stop_inr
    if loss is not None and stop is not None and stop > loss:
        warnings.append("The stop exceeds the estimated maximum loss at expiry.")
    if profit is not None and exits.mtm_target_inr is not None and exits.mtm_target_inr > profit:
        warnings.append("The target exceeds the estimated maximum profit at expiry.")

    payload = {
        "underlying": underlying, "expiry": expiry, "product": "NRML",
        "structure_id": structure, "structure_units": params.lots,
        "expiry_policy": "exit_before_cutoff",
        "legs": proposal_legs,
        "protection_policy": {"naked": naked, "rules": rules},
    }
    if use_v2:
        payload["protection_policy"]["exits"] = strategy_exits
    if family_defaults:
        payload["protection_policy"]["precedence"] = list(OPTION_EXIT_PRECEDENCE)
    if params.tag:
        payload["metadata"] = {"tag": params.tag}
    result = {
        "structure": structure, "underlying": underlying, "expiry": expiry, "spot": spot,
        "updated_at": chain["updated_at"],
        "family": family, "bias": bias, "tag": params.tag,
        "legs": [
            {key: value for key, value in leg.items() if key not in {"signed_quantity", "reference_price", "token", "lot_size", "lots", "expiry"}}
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
        "pop": _probability_of_profit(legs, credit, spot, iv, years),
        "atm_iv": None if iv is None else round(iv, 4),
        "defaults": defaults.model_dump(),
        "exits": strategy_exits,
        "rules": [_rule_view(rule, spot=spot, credit=credit, quantity=unit_quantity, profit=profit, now=moment)
                  for rule in rules],
        "margin": None,
        "warnings": warnings,
        "risk_policy": {
            "allowed_structure_families": [risk_family],
            "expiry_policy": ["exit_before_cutoff"],
            "naked_permitted": naked,
        },
        "payload": payload,
    }
    return result


_MarginKey = tuple[str, tuple[tuple[str, str, str, int], ...]]
_MARGIN_CACHE: dict[_MarginKey, tuple[float, dict]] = {}
_MARGIN_IN_FLIGHT: dict[_MarginKey, Future[dict | None]] = {}
_MARGIN_LOCK = Lock()
MARGIN_CACHE_SECONDS = 15.0


def _margin_orders(result: dict) -> list[dict]:
    return [
        {
            "exchange": leg["exchange"], "tradingsymbol": leg["symbol"], "transaction_type": leg["side"],
            "variety": "regular", "product": "NRML", "order_type": "MARKET",
            "quantity": leg["quantity"], "price": 0, "trigger_price": 0,
        }
        for leg in result["legs"]
    ]


def with_margin(
    result: dict, loader: Callable[[list[dict]], dict | None], *,
    account_scope: str, clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Reuse a finite broker quote or join the in-flight read for this account and basket."""
    orders = _margin_orders(result)
    key = (account_scope, tuple(sorted(
        (order["exchange"], order["tradingsymbol"], order["transaction_type"], order["quantity"]) for order in orders
    )))
    with _MARGIN_LOCK:
        cached = _MARGIN_CACHE.get(key)
        if cached and clock() - cached[0] < MARGIN_CACHE_SECONDS:
            result["margin"] = dict(cached[1])
            return result
        pending = _MARGIN_IN_FLIGHT.get(key)
        leader = pending is None
        if leader:
            pending = _MARGIN_IN_FLIGHT[key] = Future()
    if leader:
        margin = None
        try:
            quote = loader(orders) or {}
            required, available = _finite(quote.get("required_inr")), _finite(quote.get("available_inr"))
            if required is not None and required >= 0 and available is not None:
                margin = {"required_inr": required, "available_inr": available, "source": quote["source"]}
        except Exception:  # noqa: BLE001 - broker/read failure leaves the rest of the preview available
            pass
        finally:
            with _MARGIN_LOCK:
                if margin is not None:
                    _MARGIN_CACHE.pop(key, None)
                    _MARGIN_CACHE[key] = (clock(), margin)
                    if len(_MARGIN_CACHE) > 64:
                        del _MARGIN_CACHE[next(iter(_MARGIN_CACHE))]
                pending.set_result(margin)
                del _MARGIN_IN_FLIGHT[key]
    margin = pending.result()
    result["margin"] = dict(margin) if margin is not None else None
    if margin is None:
        result["warnings"] = [*result["warnings"], "Margin preview is unavailable."]
    return result


def kite_margin_loader(orders: list[dict], *, account_scope: str) -> dict:
    """Read Kite basket margin and live funds for the authorized account."""
    from backend.options.execution.basket_margin import basket_margin, read_kite_margin
    from backend.strategies.plan_pipeline import _live_balance, _live_kite_for_account

    kite = _live_kite_for_account(account_scope)
    _, final = basket_margin(kite, orders, consider_positions=True)
    available = _live_balance((read_kite_margin(kite.margins) or {}).get("equity"))
    return {"required_inr": float(final), "available_inr": available, "source": "kite_basket"}
