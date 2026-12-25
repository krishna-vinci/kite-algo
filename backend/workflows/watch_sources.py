"""Live numbers for ``watch`` blocks.

Each source looks like a tick feed for one instrument, so the alert engine
needs no second set of rules. A number is produced only when everything it is
made of is fresh; otherwise there is no number and nothing can fire.

Positions and option strategies are read from the records the platform already
keeps. Nothing here writes, places orders or touches live protection.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import text

from backend.alerts.predicates import Observation
from backend.workflows.trading_time import market_hours, to_ist
from backend.workflows.watch import spot_key

__all__ = ["OptionChains", "OptionSource", "PositionBook", "RunSource", "formula_for", "watched_source"]

logger = logging.getLogger("alerts.watch")

#: Every price in one number must be this recent.
MAX_LEG_AGE_S = 15.0
#: Prices change many times a second; the rule is checked at most this often.
MIN_STEP_S = 1.0
#: Strikes each side of the money that are kept streaming, so a move to the next
#: strike has its prices ready.
STRIKES_READY = 3
#: The strike follows spot only once spot is clearly closer to another one, so a
#: price sitting between two strikes does not restart the comparison every tick.
STRIKE_SWITCH = 0.6
#: Option strategy numbers older than this are not used.
MAX_RUN_AGE_S = 30.0
RUN_POLL_S = 2.0

RUN_METRICS = {"pnl": "strategy_mtm", "premium": "combined_premium"}
CLOSED_RUN = ("exited", "settled")


@dataclass(frozen=True)
class Reading:
    value: float
    prev_close: Optional[float] = None
    #: Changes when the number starts describing something else, such as a new strike.
    series: Optional[str] = None


def _json(value: Any, empty: Any) -> Any:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return empty
    return value if isinstance(value, type(empty)) else empty


def _float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


# ---------------------------------------------------------------------------
# combined premium
# ---------------------------------------------------------------------------


def combine(legs: List[tuple], latest: Dict[str, Observation]) -> Optional[Reading]:
    """Sum of ``(instrument, weight)`` prices, or None while any leg is missing."""
    prices = [(latest.get(key), weight) for key, weight in legs]
    if any(price is None for price, _weight in prices):
        return None
    closes = [price.prev_close for price, _weight in prices]
    prev_close = None
    if all(closes):
        total = sum(close * weight for close, (_price, weight) in zip(closes, prices))
        # A percentage of nothing, or of a net credit, has no plain meaning.
        prev_close = round(total, 4) if total > 0 else None
    return Reading(round(sum(price.ltp * weight for price, weight in prices), 4), prev_close)


class OptionChains:
    """Strikes and contract names per underlying and expiry, from the catalog."""

    REFRESH_S = 600.0

    def __init__(self, session_factory: Callable[[], Any], clock: Callable[[], datetime]) -> None:
        self._sessions = session_factory
        self._clock = clock
        self._cache: Dict[str, tuple] = {}

    def chains(self, underlying: str) -> Dict[date, Dict[float, Dict[str, str]]]:
        held = self._cache.get(underlying)
        if held is not None and time.monotonic() - held[0] < self.REFRESH_S:
            return held[1]
        today = to_ist(self._clock()).date()
        chains: Dict[date, Dict[float, Dict[str, str]]] = {}
        with self._sessions() as session:
            rows = session.execute(text(
                "SELECT public_key, strike, option_type, expiry FROM instrument_catalog_records "
                "WHERE underlying = :underlying AND lifecycle_status = 'active' "
                "AND option_type IN ('CE', 'PE') AND expiry >= :today"
            ), {"underlying": underlying, "today": today}).all()
        for key, strike, side, expiry in rows:
            expiry = date.fromisoformat(expiry) if isinstance(expiry, str) else expiry
            chains.setdefault(expiry, {}).setdefault(float(strike), {})[side] = key
        self._cache[underlying] = (time.monotonic(), chains)
        return chains

    def chain(self, spec: dict) -> tuple[Optional[date], Dict[float, Dict[str, str]]]:
        """The expiry in force and its strikes that have both a call and a put."""
        chains = self.chains(spec["underlying"])
        if spec["expiry"] == "nearest":
            now = to_ist(self._clock())
            live = [day for day in chains if day > now.date() or (
                day == now.date() and now.time() < market_hours("NFO", day)[1])]
            expiry = min(live, default=None)
        else:
            expiry = date.fromisoformat(spec["expiry"])
        strikes = chains.get(expiry, {}) if expiry else {}
        return expiry, {strike: pair for strike, pair in strikes.items() if len(pair) == 2}


class AtmFormula:
    """The straddle or strangle nearest to spot. The strike follows spot."""

    def __init__(self, spec: dict, chains: OptionChains) -> None:
        self.spec, self.chains, self.spot = spec, chains, spot_key(spec["underlying"])
        self.at: Optional[tuple] = None  # (expiry, strike)
        self.last_spot: Optional[float] = None

    def _strike(self, expiry: date, strikes: List[float], spot: float) -> float:
        nearest = min(strikes, key=lambda strike: (abs(strike - spot), strike))
        if self.at is None or self.at[0] != expiry or self.at[1] not in strikes:
            return nearest
        current = self.at[1]
        gap = abs(nearest - current)
        return nearest if gap and abs(spot - current) > STRIKE_SWITCH * gap else current

    def _pair(self, strikes: List[float], chain: dict, strike: float) -> Optional[List[tuple]]:
        width, index = self.spec["width"], strikes.index(strike)
        if index < width or index + width >= len(strikes):
            return None
        return [(chain[strikes[index + width]]["CE"], 1), (chain[strikes[index - width]]["PE"], 1)]

    def __call__(self, latest: Dict[str, Observation]) -> Optional[Reading]:
        spot = latest.get(self.spot)
        if spot is None:
            return None
        self.last_spot = spot.ltp
        expiry, chain = self.chains.chain(self.spec)
        if not chain:
            return None
        strikes = sorted(chain)
        strike = self._strike(expiry, strikes, spot.ltp)
        self.at = (expiry, strike)
        legs = self._pair(strikes, chain, strike)
        reading = combine(legs, latest) if legs else None
        # The previous close belongs to yesterday's strike, so there is none here.
        return reading and Reading(reading.value, None, f"{expiry.isoformat()}:{strike:g}")

    def wanted(self) -> List[str]:
        """Prices to stream now: spot, and the contracts around it."""
        if self.last_spot is None:
            return [self.spot]
        _expiry, chain = self.chains.chain(self.spec)
        strikes = sorted(chain)
        if not strikes:
            return [self.spot]
        centre = min(range(len(strikes)), key=lambda i: abs(strikes[i] - self.last_spot))
        reach, width = STRIKES_READY, self.spec["width"]
        keys = [self.spot]
        for side, shift in (("CE", width), ("PE", -width)):
            low, high = centre + shift - reach, centre + shift + reach + 1
            keys += [chain[strike][side] for strike in strikes[max(0, low):max(0, high)]]
        return sorted(set(keys))


# ---------------------------------------------------------------------------
# positions and option strategies
# ---------------------------------------------------------------------------


class PositionBook:
    """Read-only view of open positions, option strategies and their exits."""

    def __init__(self, session_factory: Callable[[], Any]) -> None:
        self._sessions = session_factory

    # -- one position ---------------------------------------------------

    def position(self, spec: dict) -> Optional[dict]:
        """Quantity, average, realised P&L and exit prices; None when unknown."""
        exchange, _, symbol = spec["instrument"].partition(":")
        table, account = (
            ("account_positions", "account_id") if spec["book"] == "live" else ("paper_positions", "account_scope")
        )
        with self._sessions() as session:
            row = session.execute(text(
                f"SELECT net_quantity, average_price, realized_pnl, instrument_token FROM {table} "  # noqa: S608 - fixed names
                f"WHERE {account} = :account AND exchange = :exchange AND tradingsymbol = :symbol "
                "AND product = :product"
            ), {"account": spec["account"], "exchange": exchange, "symbol": symbol,
                "product": spec["product"]}).first()
            if row is None:
                return None
            quantity = int(row[0])
            level = spec.get("level")
            if quantity and spec["measure"] in ("stop", "target") and level is None:
                level = _strategy_level(session, spec, (symbol, row[3]), quantity, _float(row[1]))
        return {"quantity": quantity, "average": _float(row[1]), "realized": _float(row[2]) or 0.0, "level": level}

    # -- one option strategy --------------------------------------------

    def run(self, run_id: str) -> Optional[dict]:
        with self._sessions() as session:
            row = session.execute(text(
                "SELECT status, protection, metadata FROM option_run_states WHERE strategy_run_id = :run_id"
            ), {"run_id": run_id}).first()
        if row is None:
            return None
        metadata = _json(row[2], {})
        return {
            "status": row[0],
            "metrics": _json(metadata.get("protection_metrics"), {}),
            "observations": _json(metadata.get("protection_metric_observations"), {}),
            "rules": exit_rules(_json(row[1], {})),
        }

    def is_open(self, spec: dict) -> Optional[bool]:
        """Whether the watched position is still held. None means not known."""
        if spec["kind"] == "run":
            run = self.run(spec["run_id"])
            return None if run is None else run["status"] not in CLOSED_RUN
        if spec["kind"] == "position":
            held = self.position(spec)
            return None if held is None else held["quantity"] != 0
        return True


def _strategy_level(session: Any, spec: dict, names: tuple, quantity: int, average: Optional[float]) -> Optional[float]:
    """Stop or target price set by the running strategy that holds this position."""
    field = {"stop": "stoploss_pct", "target": "target_pct"}[spec["measure"]]
    rows = session.execute(text(
        "SELECT runtime_state_json FROM algo_worker_runs WHERE status = 'open' AND account_scope = :account"
    ), {"account": spec["account"]}).all()
    levels = set()
    for (state,) in rows:
        config = _json(_json(state, {}).get("backend_protection"), {})
        for item in config.get("positions") or []:
            name = item.get("tradingsymbol") or item.get("symbol") or item.get("instrument_token")
            if name not in names or item.get("product") != spec["product"]:
                continue
            # An old run can still carry exits for a position of another size.
            if abs(int(item.get("quantity") or quantity)) != abs(quantity):
                continue
            pct, entry = _float(item.get(field)), _float(item.get("entry_price")) or average
            if pct is None or not entry:
                continue
            up = (quantity > 0) == (spec["measure"] == "target")
            levels.add(round(entry * (1 + pct / 100 if up else 1 - pct / 100), 4))
    # Two strategies with different exits for one position have no single answer.
    return levels.pop() if len(levels) == 1 else None


def exit_rules(protection: dict) -> List[dict]:
    """Exits of an option strategy that are a level on a measured number."""
    policy = _json(protection.get("protection_policy"), {})
    rules = []
    for rule in policy.get("rules") or protection.get("rules") or []:
        threshold = _float(rule.get("threshold")) if isinstance(rule, dict) else None
        metric = str((rule or {}).get("metric") or "")
        if threshold is None or metric not in _METRIC_UNITS or rule.get("operator") not in ("lte", "gte"):
            continue
        rules.append({
            "key": str(rule.get("key") or metric),
            # The unit is shown with the number, so "Stop loss (₹)" is "Stop loss".
            "label": str(rule.get("label") or metric.replace("_", " ")).partition(" (")[0],
            "metric": metric, "operator": rule["operator"], "threshold": threshold,
            "unit": _METRIC_UNITS[metric],
        })
    return rules


_METRIC_UNITS = {
    "strategy_mtm": "rupees", "residual_mtm": "rupees", "index_ltp": "points", "combined_premium": "points",
    "combined_premium_change_pct": "percent", "premium_change_pct": "percent", "max_profit_captured_pct": "percent",
}


def distance(value: float, threshold: float, operator: str) -> float:
    """How far a number is from its exit. Zero or less means it was reached."""
    return round(value - threshold if operator == "lte" else threshold - value, 4)


class PositionFormula:
    """P&L of one position, or how far its price is from the stop or target."""

    HOLD_S = 3.0

    def __init__(self, spec: dict, book: PositionBook) -> None:
        self.spec, self.book = spec, book
        self._held: tuple[float, Optional[dict]] = (0.0, None)

    def __call__(self, latest: Dict[str, Observation]) -> Optional[Reading]:
        price = latest.get(self.spec["instrument"])
        if price is None:
            return None
        checked, held = self._held
        if not checked or time.monotonic() - checked > self.HOLD_S:
            held = self.book.position(self.spec)
            self._held = (time.monotonic(), held)
        if not held or not held["quantity"] or held["average"] is None:
            return None
        quantity = held["quantity"]
        side = "long" if quantity > 0 else "short"
        if self.spec["measure"] == "pnl":
            return Reading(round(held["realized"] + quantity * (price.ltp - held["average"]), 2), None, side)
        if held["level"] is None:
            return None
        below = (quantity > 0) == (self.spec["measure"] == "stop")
        away = distance(price.ltp, held["level"], "lte" if below else "gte")
        scale = {"rupees": abs(quantity), "percent": 100 / price.ltp if price.ltp else 0}.get(self.spec["unit"], 1)
        return Reading(round(away * scale, 4), None, side)


class RunSource:
    """An option strategy's own numbers, as its protection last measured them."""

    def __init__(self, spec: dict, book: PositionBook, clock: Callable[[], datetime], epoch: str) -> None:
        self.spec, self.book, self.clock, self.epoch_id = spec, book, clock, epoch
        self._started = False
        self._last: Optional[datetime] = None

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False

    def retarget(self, tokens: Dict[int, str]) -> None:
        """No market prices are read here."""

    def wanted(self) -> List[str]:
        return []

    async def next_observation(self) -> Optional[Observation]:
        await asyncio.sleep(RUN_POLL_S)
        return await asyncio.to_thread(self.read) if self._started else None

    def read(self) -> Optional[Observation]:
        run = self.book.run(self.spec["run_id"])
        if run is None or run["status"] in CLOSED_RUN:
            return None
        rule = None
        if self.spec["measure"] == "rule":
            rule = next((r for r in run["rules"] if r["key"] == self.spec["rule"]), None)
            if rule is None or rule["unit"] != self.spec["unit"]:
                return None
        metric = rule["metric"] if rule else RUN_METRICS[self.spec["measure"]]
        seen = _json(run["observations"].get(metric), {})
        value = _float(run["metrics"].get(metric))
        try:
            at = datetime.fromisoformat(str(seen.get("observed_at")))
        except ValueError:
            return None
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        now = self.clock()
        if value is None or not seen.get("available") or not 0 <= (now - at).total_seconds() <= MAX_RUN_AGE_S:
            return None
        if self._last is not None and at <= self._last:
            return None
        self._last = at
        if rule:
            value = distance(value, rule["threshold"], rule["operator"])
        return Observation(ts=at, epoch_id=self.epoch_id, ltp=value, received_at=now)


class OptionSource:
    """One number of the recorded option chain, once for every new sample.

    Samples are five minutes apart. After a missed one, or when the nearest
    expiry changes, the next number starts a new comparison, so nothing is said
    to have crossed a level while nobody was looking."""

    POLL_S = 15.0
    max_gap_s = 660.0  # samples are five minutes apart, so quieter than a price feed

    def __init__(self, spec: dict, archive: Any, clock: Callable[[], datetime], epoch: str) -> None:
        self.spec, self.archive, self.clock, self.epoch_id = spec, archive, clock, epoch
        self._started = False
        self._last: Optional[Any] = None
        self._run = 0

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False

    def retarget(self, tokens: Dict[int, str]) -> None:
        """No market prices are read here."""

    def wanted(self) -> List[str]:
        return []

    async def next_observation(self) -> Optional[Observation]:
        await asyncio.sleep(self.POLL_S)
        return await asyncio.to_thread(self.read) if self._started else None

    def read(self) -> Optional[Observation]:
        from backend.workflows.option_archive import MAX_AGE, STEP

        now = self.clock()
        samples = self.archive.samples(now)
        newest = samples[-1] if samples else None
        if newest is None or now - newest.observed_at > MAX_AGE:
            return None
        if self._last is not None and newest.slot <= self._last.slot:
            return None
        if self.spec["measure"] == "iv_rank":
            value = self.archive.iv_rank(newest)[0]
        else:
            value = self.archive.values(newest, self.spec.get("instrument")).get(f"option.{self.spec['measure']}")
        if value is None:
            return None
        if self._last is not None and (
            newest.slot - self._last.slot != STEP or newest.expiry != self._last.expiry
        ):
            self._run += 1
        self._last = newest
        return Observation(ts=newest.observed_at, epoch_id=f"{self.epoch_id}:{self._run}", ltp=round(value, 4))


# ---------------------------------------------------------------------------
# joining several price feeds into one number
# ---------------------------------------------------------------------------


def watched_source(tick_source_class: type) -> type:
    """A tick source that follows several instruments and emits one number."""

    class WatchedSource(tick_source_class):  # type: ignore[misc, valid-type]
        def __init__(self, transport: Any, formula: Callable[[dict], Optional[Reading]], **kwargs: Any) -> None:
            super().__init__(transport, {}, **kwargs)
            self._formula = formula
            self._latest: Dict[str, Observation] = {}
            self._sent: Optional[datetime] = None

        def wanted(self) -> Optional[List[str]]:
            """Instruments to stream when that changes over time, else None."""
            wanted = getattr(self._formula, "wanted", None)
            return wanted() if wanted is not None else None

        def _observation_from_payload(self, payload: Any) -> Optional[Observation]:
            leg = super()._observation_from_payload(payload)
            if leg is None:
                return None
            key = self._tokens[int(payload.get("instrument_token", payload.get("token")))]
            self._latest[key] = leg
            now = self._clock()
            if self._sent is not None and 0 <= (now - self._sent).total_seconds() < MIN_STEP_S:
                return None
            oldest = now - timedelta(seconds=MAX_LEG_AGE_S)
            reading = self._formula({k: seen for k, seen in self._latest.items() if seen.ts >= oldest})
            if reading is None:
                return None
            self._sent = now
            return replace(
                leg, ltp=reading.value, prev_close=reading.prev_close, series=reading.series,
                # A new strike or side is a new thing: nothing is compared across it.
                epoch_id=f"{self._epoch_id}:{reading.series}" if reading.series else self._epoch_id,
            )

    return WatchedSource


def formula_for(spec: dict, chains: OptionChains, book: PositionBook) -> Callable[[dict], Optional[Reading]]:
    if spec["kind"] == "legs":
        legs = [(leg["instrument"], leg["weight"]) for leg in spec["legs"]]
        return lambda latest: combine(legs, latest)
    return AtmFormula(spec, chains) if spec["kind"] == "atm" else PositionFormula(spec, book)
