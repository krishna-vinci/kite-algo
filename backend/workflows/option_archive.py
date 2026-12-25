"""NIFTY option numbers from the five-minute archive the assistant records.

Read-only. ``assistant_option_samples`` is written by
``backend.assistant.observations`` from the option session that is already
running; nothing here records, subscribes or asks the broker. Each row holds the
nearest expiry, five strikes each side of the money.

A number is given only when the sample holds everything it is made of. "Today"
changes are measured from the first sample of the same day, never from
yesterday's close.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import text

from backend.workflows.registry import OPTION_FIELDS

__all__ = ["IV_RANK_SESSIONS", "OptionArchive", "Sample"]

IST = ZoneInfo("Asia/Kolkata")
STEP = timedelta(minutes=5)
#: Two missed samples, and the numbers are not current any more.
MAX_AGE = timedelta(minutes=11)
#: A year of sessions, and the fewest that give a rank worth reading.
IV_YEAR = 252
IV_RANK_SESSIONS = 60


@dataclass(frozen=True)
class Sample:
    slot: datetime
    observed_at: datetime
    expiry: Optional[str]
    near: tuple = ()  # contracts around the money
    contracts: Dict[str, dict] = field(default_factory=dict)  # {key: {option.*: value}}
    chain: Dict[str, float] = field(default_factory=dict)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _iv(leg: dict) -> Optional[float]:
    """The contract's own volatility in percent. A borrowed one is not used."""
    value = _number(leg.get("iv"))
    return 100.0 * value if value and value > 0 and leg.get("iv_source") == "per_strike" else None


def _change(value: Optional[float], start: Optional[float]) -> Optional[float]:
    return None if value is None or not start else 100.0 * (value / start - 1.0)


def _present(values: Dict[str, Optional[float]]) -> Dict[str, float]:
    return {name: value for name, value in values.items() if value is not None}


def _chain_values(payload: dict, legs: List[dict]) -> Dict[str, float]:
    """Numbers about the whole chain. They need every contract near the money."""
    spot, atm = _number(payload.get("spot")), payload.get("atm")
    near = [leg for leg in legs if leg.get("in_window")]
    if payload.get("missing_quotes") or not near or not spot:
        return {}
    pair = {leg["side"]: leg for leg in near if leg.get("strike") == atm}
    call, put = pair.get("CE", {}), pair.get("PE", {})
    ivs, prices = [_iv(call), _iv(put)], [_number(call.get("ltp")), _number(put.get("ltp"))]
    interest = {side: [_number(leg.get("oi")) for leg in near if leg["side"] == side] for side in ("CE", "PE")}
    ratio = None
    if None not in interest["CE"] + interest["PE"] and sum(interest["CE"]):
        ratio = sum(interest["PE"]) / sum(interest["CE"])
    return _present({
        "option.pcr": ratio,
        "option.atm_iv": sum(ivs) / 2 if None not in ivs else None,
        "option.straddle_pct": 100.0 * sum(prices) / spot if None not in prices else None,
    })


class OptionArchive:
    """Today's samples, kept as small numbers and topped up with new rows only."""

    def __init__(self, session_factory: Callable[[], Any]) -> None:
        self._sessions = session_factory
        self._lock = threading.Lock()
        self._day: Optional[date] = None
        self._samples: List[Sample] = []
        self._first: Dict[str, tuple] = {}  # contract -> (first premium, first IV) of the day
        self._past_iv: tuple[Optional[date], List[float]] = (None, [])

    def samples(self, now: datetime) -> List[Sample]:
        """Samples of the newest recorded day up to ``now``, oldest first."""
        with self._lock, self._sessions() as session:
            newest = session.execute(
                text("SELECT max(slot) FROM assistant_option_samples WHERE slot <= :now"), {"now": now}
            ).scalar()
            if newest is None:
                return []
            day = _utc(newest).astimezone(IST).date()
            if day != self._day:
                self._day, self._samples, self._first = day, [], {}
            after = self._samples[-1].slot if self._samples else (
                datetime.combine(day, datetime.min.time(), IST).astimezone(timezone.utc) - STEP)
            rows = session.execute(text(
                "SELECT slot, observed_at, payload FROM assistant_option_samples "
                "WHERE slot > :after AND slot <= :now ORDER BY slot"
            ), {"after": after, "now": now}).all()
            self._samples += [self._read(*row) for row in rows]
            return [sample for sample in self._samples if sample.slot <= now]

    def current(self, now: datetime, hours: Optional[tuple], last_session: Optional[date]) -> List[Sample]:
        """The unbroken run of samples ending now, or [] when they are not current.

        ``hours`` are today's trading hours, or None on a day without trading.
        Outside trading hours the last session's closing samples are current.
        """
        samples = self.samples(now)
        if not samples:
            return []
        newest, local = samples[-1], now.astimezone(IST)
        day = newest.slot.astimezone(IST).date()
        if hours is not None and local.time() >= hours[0]:
            end = min(now, datetime.combine(local.date(), hours[1], IST))
            if day != local.date() or end - newest.observed_at > MAX_AGE:
                return []
        elif day != last_session:
            return []
        run = [newest]
        for sample in reversed(samples[:-1]):
            if run[-1].slot - sample.slot != STEP:
                break
            run.append(sample)
        return run[::-1]

    def iv_rank(self, sample: Sample) -> tuple[Optional[float], int]:
        """Where the at-the-money volatility stands among past closes, 0 to 100,
        and how many past sessions there are. No rank until there are enough."""
        past = self._history(sample.slot.astimezone(IST).date())
        value = sample.chain.get("option.atm_iv")
        if value is None or len(past) < IV_RANK_SESSIONS:
            return None, len(past)
        low, high = min(past), max(past)
        return (max(0.0, min(100.0, 100.0 * (value - low) / (high - low))) if high > low else None), len(past)

    def values(self, sample: Sample, key: Optional[str]) -> Dict[str, float]:
        """Every ``option.*`` number known in one sample for one contract."""
        return {**sample.chain, **(sample.contracts.get(key, {}) if key else {})}

    # ------------------------------------------------------------------
    def _history(self, day: date) -> List[float]:
        with self._lock:
            if self._past_iv[0] == day:
                return self._past_iv[1]
            start = datetime.combine(day, datetime.min.time(), IST)
            with self._sessions() as session:
                rows = session.execute(text(
                    "SELECT payload FROM assistant_option_samples WHERE slot IN ("
                    " SELECT max(slot) FROM assistant_option_samples WHERE slot < :start AND slot >= :since"
                    " GROUP BY CAST(slot AT TIME ZONE 'Asia/Kolkata' AS date)"
                    " ORDER BY 1 DESC LIMIT :limit)"
                ), {"start": start, "since": start - timedelta(days=400), "limit": IV_YEAR}).scalars().all()
            found = [_chain_values(p, p.get("legs") or []).get("option.atm_iv") for p in map(_payload, rows)]
            self._past_iv = (day, [value for value in found if value is not None])
            return self._past_iv[1]

    def _read(self, slot: Any, observed_at: Any, payload: Any) -> Sample:
        payload = _payload(payload)
        legs = payload.get("legs") or []
        spot = _number(payload.get("spot"))
        contracts: Dict[str, dict] = {}
        for leg in legs:
            key = f"NFO:{leg['symbol']}"
            premium, iv, oi = _number(leg.get("ltp")), _iv(leg), _number(leg.get("oi"))
            first = self._first.get(key, (None, None))
            self._first[key] = first = (first[0] or premium, first[1] or iv)
            book = leg.get("book") or {}
            bid, ask = _number(book.get("bid")), _number(book.get("ask"))
            contracts[key] = _present({
                "option.premium": premium,
                "option.premium_change_pct": _change(premium, first[0]),
                "option.oi": oi,
                "option.oi_change_pct": _change(oi, _number(leg.get("oi_first_seen"))),
                "option.iv": iv,
                "option.iv_change": iv - first[1] if iv is not None and first[1] is not None else None,
                "option.from_spot_pct": 100.0 * (float(leg["strike"]) / spot - 1.0) if spot else None,
                "option.spread_pct": 200.0 * (ask - bid) / (ask + bid) if bid and ask and ask >= bid > 0 else None,
            })
        return Sample(
            _utc(slot), _utc(observed_at), payload.get("expiry"),
            tuple(f"NFO:{leg['symbol']}" for leg in legs if leg.get("in_window")),
            contracts, _chain_values(payload, legs),
        )


CHAIN_MEASURES = tuple(name.partition(".")[2] for name, spec in OPTION_FIELDS.items() if spec.get("chain"))


def _payload(raw: Any) -> dict:
    return json.loads(raw) if isinstance(raw, str) else dict(raw or {})


def _utc(value: Any) -> datetime:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
