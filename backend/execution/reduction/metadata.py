"""Instrument identity for live reductions, including retained catalog exchanges."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from backend.strategies.market_session import IST

SUPPORTED_EXCHANGES = frozenset({"NSE", "BSE", "NFO", "BFO"})


class MetadataMissing(Exception):
    pass


@dataclass(frozen=True)
class ReductionInstrument:
    token: int
    exchange: str
    symbol: str
    lot_size: int
    instrument_type: str
    underlying_key: str


def _validated(token, exchange, symbol, lot, kind, name):
    if type(token) is not int or token <= 0 or type(lot) is not int or lot <= 0:
        return None
    if not isinstance(symbol, str) or not symbol or exchange not in SUPPORTED_EXCHANGES:
        return None
    if exchange in {"NSE", "BSE"} and kind == "EQ":
        return ReductionInstrument(token, exchange, symbol, lot, kind, symbol)
    if exchange in {"NFO", "BFO"} and kind in {"FUT", "CE", "PE"} and isinstance(name, str) and name.strip():
        return ReductionInstrument(token, exchange, symbol, lot, kind, name.strip())
    return None


class InstrumentMetadataResolver:
    def __init__(self, catalog, *, clock=lambda: datetime.now(timezone.utc)):
        self.catalog = catalog
        self.clock = clock
        self._day = None
        self._requests = {}
        self._failed_at = {}

    def _catalog(self, token, exchange, symbol, day):
        try:
            row = (self.catalog.resolve_public_key(f"{exchange}:{symbol}") if token is None
                   else self.catalog.resolve_broker_token(token))
            retained = _validated(row.broker_token, row.exchange, row.tradingsymbol, row.lot_size,
                                  row.instrument_type, row.name)
        except Exception:
            return None, False
        if retained is None or (retained.exchange, retained.symbol) != (exchange, symbol):
            return None, False
        if token is not None and retained.token != token:
            return None, False
        try:
            health = self.catalog.health()
            published = health["published_at"]
            current = (published.astimezone(IST).date() == day and row.catalog_generation == health["generation"]
                       and exchange in health["accepted_exchanges"])
        except Exception:
            current = False
        return retained, current

    @staticmethod
    def _fetch(kite, exchange):
        rows = kite.instruments(exchange)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Invalid Kite instrument list")
        result = {}
        for row in rows:
            if row.get("exchange") != exchange:
                continue
            token = row.get("instrument_token")
            if type(token) is int and token > 0:
                item = _validated(token, exchange, row.get("tradingsymbol"), row.get("lot_size"),
                                  row.get("instrument_type"), row.get("name"))
                result[token] = item if token not in result else None
        return result

    async def _load(self, kite, exchange, day):
        try:
            return await asyncio.to_thread(self._fetch, kite, exchange)
        except Exception:
            if self._day == day:
                self._failed_at[exchange] = self.clock()
            return None

    async def _snapshot(self, kite, exchange, day):
        if self._day != day:
            self._day = day
            self._requests.clear()
            self._failed_at.clear()
        failed = self._failed_at.get(exchange)
        if failed is not None and (self.clock() - failed).total_seconds() >= 30:
            self._requests.pop(exchange, None)
            self._failed_at.pop(exchange)
        task = self._requests.get(exchange)
        if task is None:
            task = asyncio.create_task(self._load(kite, exchange, day))
            self._requests[exchange] = task
        return await asyncio.shield(task)

    async def warm(self, kite):
        day = self.clock().astimezone(IST).date()
        await asyncio.gather(*(self._snapshot(kite, exchange, day) for exchange in SUPPORTED_EXCHANGES))

    async def resolve_by_symbol(self, exchange, symbol):
        """Recover a missing token from today's exact published coordinate."""
        if exchange not in SUPPORTED_EXCHANGES or not symbol:
            raise MetadataMissing
        day = self.clock().astimezone(IST).date()
        item, current = await asyncio.to_thread(self._catalog, None, exchange, symbol, day)
        if not current:
            raise MetadataMissing
        return item

    async def resolve(self, kite, token, exchange, symbol):
        if exchange not in SUPPORTED_EXCHANGES or type(token) is not int or token <= 0:
            raise MetadataMissing
        day = self.clock().astimezone(IST).date()
        retained, current = await asyncio.to_thread(self._catalog, token, exchange, symbol, day)
        if current:
            return retained
        rows = await self._snapshot(kite, exchange, day)
        item = retained if rows is None else rows.get(token)
        if item is None or item.symbol != symbol:
            raise MetadataMissing
        return item
