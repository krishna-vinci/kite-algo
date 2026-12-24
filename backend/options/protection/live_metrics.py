from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from backend.broker_api.instruments.instruments_repository import options_exchange_for_symbol

from .metrics import option_pnl_metrics
from .models import NET_GREEK_KEYS
from .quote_fallback import QuoteReader, held_option_marks

if TYPE_CHECKING:  # pragma: no cover - import avoids runtime options-model coupling
    from backend.options.execution.models import OptionRunState


TickLoader = Callable[[int], Awaitable[dict[str, Any] | None]]
TokenResolver = Callable[[str, str], Awaitable[int | None]]
#: ``(underlying, expiry_key) -> OptionsMarketService.get_greeks()``'s payload,
#: or ``None`` when no live chain session covers it.
GreeksLoader = Callable[[str, str], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True, eq=False)
class CachedTickLoader:
    """Local stream with a batched fallback for missing or unusable observations."""

    local: dict[int, dict[str, Any]]
    fallback: Callable[[list[int]], Awaitable[dict[int, Any]]]
    quotes: QuoteReader | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    async def __call__(self, token: int) -> dict[str, Any] | None:
        return self.local.get(token)


async def derive_live_option_protection_metrics(
    run: OptionRunState,
    *,
    index_token_resolver: TokenResolver,
    index_tick_loader: TickLoader,
    option_tick_loader: TickLoader,
    now: datetime,
    option_token_resolver: TokenResolver | None = None,
    option_greeks_loader: GreeksLoader | None = None,
    clock: Callable[[], datetime] | None = None,
    max_age_seconds: float = 10.0,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Derive protection metrics from confirmed fills and a complete set of fresh marks."""

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    errors: dict[str, str] = {}
    positions, confirmed = _position_evidence(run)
    if not positions:
        errors["open_positions"] = "run has no open option legs"

    try:
        index_token = await index_token_resolver(_underlying(run), "NSE")
    except Exception:
        index_token = None
    tokens = [index_token]
    for index, position in enumerate(positions):
        try:
            token = await _position_token(position, index, option_token_resolver)
        except Exception:
            token = None
        tokens.append(token)

    coverage = None
    if (
        positions and run.trades and isinstance(option_tick_loader, CachedTickLoader)
        and option_tick_loader.quotes is not None
    ):
        option_prices, coverage = await held_option_marks(
            positions, tokens[1:], option_tick_loader, now, max_age_seconds,
        )
        now = option_tick_loader.clock()
        (index_ltp,) = await _cached_prices(
            [index_token], [index_tick_loader], now, max_age_seconds, clock=clock,
        )
    else:
        loaders = [index_tick_loader] + [option_tick_loader] * len(positions)
        index_ltp, *option_prices = await _cached_prices(tokens, loaders, now, max_age_seconds, clock=clock)
    if index_ltp is None:
        errors["index_ltp"] = "underlying index LTP is missing or older than 10 seconds"

    marks: dict[str, float] = {}
    for index, (position, ltp) in enumerate(zip(positions, option_prices)):
        if ltp is None:
            symbol = position.get("symbol") or f"leg_{index + 1}"
            reason = coverage.get("reason") if coverage else None
            errors[f"option_ltp:{symbol}"] = reason or "option LTP is missing or older than 10 seconds"
        else:
            marks[position["leg_id"]] = ltp

    metrics: dict[str, Any] = {"open_quantity": sum(item["quantity"] for item in positions)}
    if coverage is not None:
        metrics["quote_coverage"] = coverage
    if index_ltp is not None:
        metrics["index_ltp"] = index_ltp
    pnl, pnl_errors = option_pnl_metrics(
        run, positions, marks, require_fill_prices=bool(coverage and coverage["status"] == "degraded"),
    )
    metrics.update(pnl)
    errors.update(pnl_errors)

    if option_greeks_loader is not None:
        if not confirmed:
            errors.update(dict.fromkeys(NET_GREEK_KEYS, "option fills are incomplete or contradict the run's legs"))
            return metrics, errors
        greeks, greeks_error = await _derive_net_greeks(
            run, positions, option_greeks_loader, clock or (lambda: now), max_age_seconds
        )
        metrics.update(greeks)
        if greeks_error is not None:
            errors.update(dict.fromkeys(NET_GREEK_KEYS, greeks_error))

    return metrics, errors


async def _derive_net_greeks(
    run: "OptionRunState",
    positions: list[dict[str, Any]],
    loader: GreeksLoader,
    clock: Callable[[], datetime],
    max_age_seconds: float,
) -> tuple[dict[str, float], str | None]:
    """Open quantities already include lot size. Theta is INR/day, vega INR/IV point."""
    from backend.options.market.greeks import aggregate_run_greeks

    if not positions:
        return {}, "run has no open option legs"

    underlying = _underlying(run)
    expiry_keys = {
        str(leg.get("expiry_key") or "").strip()
        for leg in (run.legs or [])
        if isinstance(leg, dict)
    }
    if not underlying or "" in expiry_keys or len(expiry_keys) != 1:
        return {}, "the run's underlying or expiry is not uniquely known"
    expiry_key = next(iter(expiry_keys))

    try:
        payload = await loader(underlying, expiry_key)
    except Exception:
        return {}, "option greeks session is unavailable"
    if not isinstance(payload, dict):
        return {}, "option greeks session is unavailable"

    if (
        str(payload.get("underlying", underlying)).upper() != underlying.upper()
        or str(payload.get("expiry", expiry_key)) != expiry_key
    ):
        return {}, "option greeks session does not match the run"

    leg_pairs = [
        (
            str(position.get("symbol") or ""),
            float(position["quantity"]) * (1.0 if str(position.get("entry_side")) == "BUY" else -1.0),
        )
        for position in positions
    ]
    result = aggregate_run_greeks(
        leg_pairs, payload.get("contracts") or [], now=clock(), max_age_seconds=max_age_seconds,
        expected_tokens={str(p["symbol"]).upper(): p["instrument_token"] for p in positions},
    )
    if not result["available"]:
        reason = (
            f"one or more open legs' Greeks are future-dated or older than {max_age_seconds:g} seconds"
            if result["reason"] == "stale"
            else "one or more open legs' Greeks are missing or invalid in the chain session"
        )
        return {}, reason
    return {key: result[key.removeprefix("net_")] for key in NET_GREEK_KEYS}, None


async def _position_token(
    position: dict[str, Any],
    index: int,
    token_resolver: TokenResolver | None,
) -> int | None:
    token = position.get("instrument_token")
    if token is not None:
        try:
            return int(token)
        except (TypeError, ValueError):
            return None
    symbol = str(position.get("symbol") or f"leg_{index + 1}")
    if token_resolver is None:
        return None
    resolved = await token_resolver(str(position.get("exchange") or options_exchange_for_symbol(symbol)), symbol)
    if resolved is not None:
        return int(resolved)
    raise ValueError(f"option leg has no instrument token: {symbol}")


async def _cached_prices(
    tokens: list[int | None], loaders: list[TickLoader], now: datetime, max_age_seconds: float,
    *, clock: Callable[[], datetime] | None = None,
) -> list[float | None]:
    ticks = []
    for token, loader in zip(tokens, loaders):
        try:
            ticks.append(await loader(token) if token is not None else None)
        except Exception:
            ticks.append(None)

    def validate(at: datetime) -> list[float | None]:
        return [
            _validated_price(token, tick, at, max_age_seconds) if token is not None else None
            for token, tick in zip(tokens, ticks)
        ]

    # A tick can arrive while resolving tokens. Use one instant for the entire
    # basket and recheck even local hits if Redis adds a wait.
    prices = validate(clock() if clock else now)
    missing: dict[CachedTickLoader, set[int]] = defaultdict(set)
    for token, loader, price in zip(tokens, loaders, prices):
        if token is not None and price is None and isinstance(loader, CachedTickLoader):
            missing[loader].add(token)
    if not missing:
        return prices
    for loader, unresolved in missing.items():
        try:
            fallback = await loader.fallback(sorted(unresolved))
        except Exception:
            continue
        if not isinstance(fallback, dict):
            continue
        for i, token in enumerate(tokens):
            if loaders[i] is loader and token in unresolved and token in fallback:
                ticks[i] = fallback[token]
    return validate(clock() if clock else now)


def _validated_price(token: int, tick: Any, now: datetime, max_age_seconds: float) -> float | None:
    if not isinstance(tick, dict) or tick.get("instrument_token", token) != token:
        return None
    try:
        price = float(tick.get("last_price"))
    except (TypeError, ValueError, OverflowError):
        return None
    if price <= 0 or not isfinite(price):
        return None
    observed_at = _tick_time(tick, "received_at", "exchange_timestamp", "last_trade_time")
    if observed_at is None:
        return None
    moment = now.astimezone(timezone.utc)
    age = (moment - observed_at).total_seconds()
    if age < 0 or age > max_age_seconds:
        return None
    if tick.get("exchange_timestamp") is not None:
        exchanged_at = _tick_time(tick, "exchange_timestamp")
        if exchanged_at is None or not 0 <= (moment - exchanged_at).total_seconds() <= max_age_seconds:
            return None
    return price


def _tick_time(tick: dict[str, Any], *keys: str) -> datetime | None:
    for key in keys:
        value = tick.get(key)
        if value is None:
            continue
        if isinstance(value, datetime):
            parsed = value
        else:
            try:
                if isinstance(value, (int, float)):
                    parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
                else:
                    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except (ValueError, OverflowError, OSError):
                continue
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    return None


def _position_evidence(run: "OptionRunState") -> tuple[list[dict[str, Any]], bool]:
    """Preserve legacy price marks, but require a complete signed ledger for Greeks."""
    leg_by_id = {str(leg.get("leg_id") or ""): leg for leg in run.legs if isinstance(leg, dict)}
    confirmed = bool(run.trades) and len(leg_by_id) == len(run.legs) and "" not in leg_by_id
    net_by_leg: dict[str, int] = defaultdict(int)
    if run.trades:
        for trade in run.trades:
            if not isinstance(trade, dict) or not trade.get("leg_id"):
                confirmed = False
                continue
            leg_id = str(trade["leg_id"])
            quantity = int(trade.get("quantity") or 0)
            side = str(trade.get("transaction_type") or "").upper()
            leg = leg_by_id.get(leg_id)
            if quantity <= 0 or isinstance(trade["quantity"], bool) or side not in {"BUY", "SELL"}:
                confirmed = False
            if isinstance(trade.get("quantity"), float) and quantity != trade["quantity"]:
                confirmed = False
            if leg and any(
                trade.get(key) is not None and leg.get(key) is not None and str(trade[key]) != str(leg[key])
                for key in ("tradingsymbol", "instrument_token")
            ):
                confirmed = False
            net_by_leg[leg_id] += quantity if side == "BUY" else -quantity if side == "SELL" else 0
        # Old generations may have zero balances. Each current leg needs fill evidence.
        confirmed = confirmed and leg_by_id.keys() <= net_by_leg.keys()
    else:
        completed = {str(item) for item in (run.completed_legs or [])}
        for leg in run.legs:
            if not isinstance(leg, dict) or str(leg.get("leg_id") or "") in completed:
                continue
            side = str(leg.get("transaction_type") or "").upper()
            quantity = int(leg.get("quantity") or 0)
            net_by_leg[str(leg.get("leg_id") or "")] += quantity if side == "BUY" else -quantity

    positions: list[dict[str, Any]] = []
    for leg_id, raw_net in net_by_leg.items():
        if raw_net == 0:
            continue
        leg = leg_by_id.get(leg_id, {})
        entry_side = str(leg.get("transaction_type") or ("BUY" if raw_net > 0 else "SELL")).upper()
        if not leg.get("tradingsymbol") or str(leg.get("transaction_type")).upper() not in {"BUY", "SELL"}:
            confirmed = False
        entry_sign = 1 if entry_side == "BUY" else -1
        if raw_net * entry_sign < 0:
            # A leg cannot hold the opposite of its own declared side; treat an
            # inconsistent ledger as unreadable rather than inventing a position.
            confirmed = False
            continue
        positions.append(
            {
                "leg_id": leg_id,
                "symbol": leg.get("tradingsymbol"),
                "exchange": leg.get("exchange") or "NFO",
                "instrument_token": leg.get("instrument_token"),
                "entry_side": entry_side,
                "exposure_sign": -entry_sign,
                "quantity": abs(raw_net),
            }
        )
    return positions, confirmed


def _underlying(run: "OptionRunState") -> str:
    protection = run.protection if isinstance(run.protection, dict) else {}
    return str(protection.get("underlying") or run.metadata.get("underlying") or "")


def open_option_positions(run: "OptionRunState", *, require_confirmed: bool = False) -> list[dict[str, Any]]:
    """Public view of the open-leg evidence used by live metric derivation."""

    positions, confirmed = _position_evidence(run)
    return positions if confirmed or not require_confirmed else []
