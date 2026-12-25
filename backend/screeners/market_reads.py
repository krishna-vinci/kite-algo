"""What a scan reads from outside its stored daily candles, only when a rule asks.

- today's prices so far: one quote request for up to 500 stocks, through the app's
  shared quote queue, where position protection always goes first;
- completed candles of 5, 15 or 60 minutes: one history request per stock;
- delivery percentages: the exchange's own end-of-day file.

Nothing is stored, subscribed or sent. Candles live only for the scan. Delivery
files are kept in memory as compact number arrays for a bounded number of days.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import math
import threading
import time
from array import array
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from backend.alerts.predicates import Observation
from backend.workflows.registry import EVENT_FIELDS, NO_EVENT, TIMEFRAME_SECONDS

__all__ = ["MarketReads", "build_market_reads"]

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
QUOTES_PER_REQUEST = 500
QUOTE_SECONDS = 30.0
#: After a refusal the shared queue is closed for ten seconds.
QUOTE_RETRY_SECONDS = 11.0
DELIVERY_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{day:%d%m%Y}.csv"
NSE_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-event-calendar"
NSE_API = "https://www.nseindia.com/api/"
#: Company dates are read again after this long.
EVENTS_FRESH = timedelta(hours=3)
#: How soon after its end a candle may still be missing at the broker.
SETTLING = timedelta(minutes=2)
SETTLE_SECONDS = 5.0
#: 60 tested sessions, a 60-day average before them, and a little room.
DELIVERY_DAYS = 130
#: One scan never waits longer than this for the exchange's files.
DELIVERY_SECONDS = 45.0


def _price(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _moment(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=IST)  # Kite sends exchange time


def build_market_reads(history: Any, warmer: Any, loop: Callable[[], asyncio.AbstractEventLoop]) -> "MarketReads":
    """The production reads: same broker session, limiter and calendar as warming.

    ``loop`` gives the process's main event loop, where the shared quote queue
    lives; scans run on a thread beside it."""
    from backend.market.sources.kite_source import KiteSource
    from backend.strategies.market_session import verified_session_window

    async def client() -> Any:
        return await asyncio.to_thread(lambda: warmer._ingestion().kite)

    source = KiteSource(client_factory=client)

    def quote(keys: List[str]) -> Dict[str, dict]:
        asked = asyncio.run_coroutine_threadsafe(source.quote(keys), loop())
        try:
            return asked.result(QUOTE_SECONDS)
        finally:
            asked.cancel()  # no effect once it has answered

    return MarketReads(
        quote=quote,
        token_for=lambda key: history._token_for(key), ingestion=lambda: warmer._ingestion(),
        hours=lambda day: verified_session_window("NSE", day),
    )


class MarketReads:
    def __init__(
        self,
        *,
        quote: Callable[[List[str]], Dict[str, dict]],
        token_for: Callable[[str], Optional[int]],
        ingestion: Callable[[], Any],
        hours: Callable[[date], Optional[tuple]],
        http: Any = None,
    ) -> None:
        self._quote = quote
        self._token_for = token_for
        self._ingestion = ingestion
        self._hours = hours
        self._http = http
        self._lock = threading.Lock()
        self._symbols: Dict[str, int] = {}
        self._delivery: "OrderedDict[date, Optional[array]]" = OrderedDict()
        self._events: Optional[tuple[datetime, Dict[str, Dict[str, List[date]]]]] = None

    def hours(self, day: date) -> Optional[tuple]:
        """Verified opening and closing time, or None when it is not a trading day
        or the calendar does not say."""
        try:
            return self._hours(day)
        except Exception:
            logger.warning("no verified trading hours for %s", day, exc_info=True)
            return None

    # -- today so far ----------------------------------------------------
    def quotes(self, keys: Sequence[str], now: datetime) -> Dict[str, tuple[Observation, Optional[float]]]:
        """``{stock: (today's unfinished candle, previous close)}``.

        A stock that has not traded today is left out."""
        today = now.astimezone(IST).date()
        out: Dict[str, tuple] = {}
        ordered = sorted(set(keys))
        for start in range(0, len(ordered), QUOTES_PER_REQUEST):
            chunk = ordered[start:start + QUOTES_PER_REQUEST]
            try:
                found = self._quote(chunk)
            except Exception:
                logger.warning("today's prices were refused; asking once more", exc_info=True)
                time.sleep(QUOTE_RETRY_SECONDS)
                found = self._quote(chunk)
            for key, row in (found or {}).items():
                traded, day = _moment(row.get("last_trade_time")), row.get("ohlc") or {}
                prices = [_price(day.get("open")), _price(day.get("high")), _price(day.get("low")), _price(row.get("last_price"))]
                if traded is None or traded.astimezone(IST).date() != today or None in prices:
                    continue
                volume = row.get("volume")
                out[key] = (Observation(
                    ts=datetime.combine(today, datetime.min.time(), IST).astimezone(timezone.utc),
                    epoch_id="today", open=prices[0], high=prices[1], low=prices[2], close=prices[3],
                    volume=float(volume) if isinstance(volume, (int, float)) else None,
                    received_at=traded.astimezone(timezone.utc),
                ), _price(day.get("close")))
        return out

    # -- candles during the day --------------------------------------------
    def candles(self, key: str, timeframe: str, days: Sequence[date], now: datetime) -> List[Observation]:
        """Completed candles of ``days`` up to ``now``, unbroken, oldest first.

        They must follow each other through the verified trading hours. Anything
        before a missing candle is left out, so nothing is compared across a gap."""
        from backend.screeners.candle_warming import _run_sync

        token = self._token_for(key)
        step = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        expected: List[tuple[datetime, datetime]] = []
        for day in sorted(days):
            hours = self.hours(day)
            if hours is None:
                expected = []
                continue
            start, close = (datetime.combine(day, clock, IST) for clock in hours)
            while start < close:
                end = min(start + step, close)
                if end <= now:
                    expected.append((start, end))
                start += step
        if token is None or not expected:
            return []

        def fetch() -> Dict[datetime, dict]:
            rows = _run_sync(lambda: self._ingestion().fetch_raw_records(int(token), timeframe, expected[0][0], now))
            starts = [(_moment(row.get("date")), row) for row in rows or []]
            return {start.astimezone(timezone.utc): row for start, row in starts if start is not None}

        by_start = fetch()
        newest, ended = expected[-1]
        if newest.astimezone(timezone.utc) not in by_start and datetime.now(timezone.utc) - ended < SETTLING:
            time.sleep(SETTLE_SECONDS)  # a scan on the quarter hour can be ahead of the broker
            by_start = fetch()
        kept: List[Observation] = []
        for start, _end in reversed(expected):
            row = by_start.get(start.astimezone(timezone.utc))
            if row is None:
                break
            kept.append(Observation(
                ts=start.astimezone(timezone.utc), epoch_id=timeframe, final=True,
                **{name: float(row[name]) if row.get(name) is not None else None
                   for name in ("open", "high", "low", "close", "volume")},
            ))
        return kept[::-1]

    # -- announced company dates ---------------------------------------------
    def events(self, now: datetime) -> Optional[Callable[[str], Dict[str, float]]]:
        """A lookup of the days to each stock's announced dates, or None when the
        exchange's list could not be read. Only NSE stocks are on it."""
        with self._lock:
            held = self._events
            if held is None or now - held[0] > EVENTS_FRESH:
                found = self._event_lists()
                if found is not None:
                    held = self._events = (now, found)
                elif held is not None and now - held[0] > timedelta(days=1):
                    held = None  # too old to answer for the exchange
        if held is None:
            return None
        dates, today = held[1], now.astimezone(IST).date()

        def days(key: str) -> Dict[str, float]:
            if not key.startswith("NSE:"):
                return {}
            known = dates.get(key[4:], {})
            return {
                field: min((float((day - today).days) for day in known.get(field, ()) if day >= today), default=NO_EVENT)
                for field in EVENT_FIELDS
            }

        return days

    def _event_lists(self) -> Optional[Dict[str, Dict[str, List[date]]]]:
        import requests

        out: Dict[str, Dict[str, List[date]]] = {}

        def note(symbol: Any, field: str, day: Any) -> None:
            try:
                when = datetime.strptime(str(day), "%d-%b-%Y").date()
            except ValueError:
                return  # not fixed yet
            out.setdefault(str(symbol), {}).setdefault(field, []).append(when)

        try:
            session = self._http or requests.Session()
            headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
                       "Accept": "*/*", "Accept-Language": "en", "Referer": NSE_PAGE}
            session.get(NSE_PAGE, headers=headers, timeout=15)  # the list needs this page's cookie
            meetings = session.get(f"{NSE_API}event-calendar?index=equities", headers=headers, timeout=15).json()
            actions = session.get(f"{NSE_API}corporates-corporateActions?index=equities", headers=headers, timeout=15).json()
            for row in meetings:
                if "financial results" in str(row["purpose"]).lower():
                    note(row["symbol"], "event.days_to_results", row["date"])
            for row in actions:
                subject = str(row["subject"]).lower()
                if "dividend" in subject:
                    note(row["symbol"], "event.days_to_dividend", row["exDate"])
                if "bonus" in subject or "split" in subject:
                    note(row["symbol"], "event.days_to_split_or_bonus", row["exDate"])
        except Exception:
            logger.warning("the exchange's list of company dates could not be read", exc_info=True)
            return None
        # Hundreds of companies are always on it, so an empty list is a failed read.
        return out or None

    # -- delivery -----------------------------------------------------------
    def delivery(self, days: Sequence[date]) -> Callable[[str, date], Optional[float]]:
        """A lookup of each stock's delivery percentage on ``days``."""
        started = time.monotonic()
        with self._lock:
            for day in sorted(set(days), reverse=True)[:DELIVERY_DAYS]:
                if self._delivery.get(day) is None:
                    if time.monotonic() - started > DELIVERY_SECONDS:
                        logger.warning("delivery files took too long; older days are left unknown")
                        break
                    self._delivery[day] = self._delivery_file(day)
                self._delivery.move_to_end(day)
            while len(self._delivery) > DELIVERY_DAYS:
                self._delivery.popitem(last=False)
            held = {day: self._delivery.get(day) for day in days}

        def value(key: str, day: date) -> Optional[float]:
            row, at = held.get(day), self._symbols.get(key)
            if row is None or at is None or at >= len(row) or math.isnan(row[at]):
                return None
            return row[at]

        return value

    def _delivery_file(self, day: date) -> Optional[array]:
        import requests

        try:
            response = (self._http or requests).get(
                DELIVERY_URL.format(day=day), headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            if response.status_code != 200:
                logger.warning("no delivery file for %s (HTTP %s)", day, response.status_code)
                return None
            rows = list(csv.DictReader(io.StringIO(response.text), skipinitialspace=True))
        except Exception:
            logger.warning("delivery file for %s could not be read", day, exc_info=True)
            return None
        found: Dict[str, float] = {}
        for row in rows:
            row = {str(name).strip(): str(value or "").strip() for name, value in row.items()}
            try:
                if datetime.strptime(row["DATE1"], "%d-%b-%Y").date() != day:
                    logger.warning("the delivery file for %s is dated %s", day, row["DATE1"])
                    return None
                if row["SERIES"] in ("EQ", "BE"):
                    found[f"NSE:{row['SYMBOL']}"] = float(row["DELIV_PER"])
            except (KeyError, ValueError):
                continue  # no delivery figure for this stock
        if not found:
            return None
        for key in found:
            self._symbols.setdefault(key, len(self._symbols))
        out = array("f", [math.nan]) * len(self._symbols)
        for key, percent in found.items():
            out[self._symbols[key]] = percent
        return out
