"""Kite data for the market backend: quotes and candles through the system Kite client.

Nothing here logs in. The system client comes from the same helper the worker market
service uses, and history goes through ``CandleIngestion.fetch_raw_records`` (chunked,
rate-limited, nothing persisted).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from backend.market.envelope import MarketInputError, MarketSourceUnavailable

logger = logging.getLogger(__name__)

#: Index name -> Kite quote key. The allow-list for index symbols.
INDEX_KEYS: dict[str, str] = {
    "NIFTY 50": "NSE:NIFTY 50",
    "NIFTY BANK": "NSE:NIFTY BANK",
    "INDIA VIX": "NSE:INDIA VIX",
    "NIFTY FIN SERVICE": "NSE:NIFTY FIN SERVICE",
    "NIFTY MID SELECT": "NSE:NIFTY MID SELECT",
    "NIFTY NEXT 50": "NSE:NIFTY NEXT 50",
    "NIFTY IT": "NSE:NIFTY IT",
    "SENSEX": "BSE:SENSEX",
}
DEFAULT_INDEX_SYMBOLS = ("NIFTY 50", "NIFTY BANK", "INDIA VIX")

#: Public interval -> Kite interval.
INTERVALS: dict[str, str] = {
    "1m": "minute",
    "5m": "5minute",
    "15m": "15minute",
    "1h": "60minute",
    "1D": "day",
}

ClientFactory = Callable[[], Awaitable[Any]]
QuoteCall = Callable[[list[str]], Awaitable[dict[str, Any]]]

QUOTE_MIN_INTERVAL_SECONDS = 3.0
QUOTE_MAX_KEYS = 500
#: The standalone alerts worker is another process with the same Kite key. Before each quote
#: a process takes this short Redis key, so two never land in one second: the second would
#: be refused and stop every quote, protection's included, for ten seconds.
QUOTE_TURN_KEY = "kite:quote:turn"
QUOTE_TURN_SECONDS = 1.1


async def take_quote_turn() -> None:
    """Wait out a quote the other process just sent. Never fails and never waits longer
    than one turn: without Redis the request goes ahead as before."""
    from backend.broker_api.core.redis_events import get_redis

    give_up = time.monotonic() + QUOTE_TURN_SECONDS + 0.1
    try:
        redis = get_redis()
        while time.monotonic() < give_up:
            if await asyncio.wait_for(
                redis.set(QUOTE_TURN_KEY, "1", nx=True, px=int(QUOTE_TURN_SECONDS * 1000)), timeout=0.1
            ):
                return
            await asyncio.sleep(0.05)
    except Exception:  # noqa: BLE001 - a courtesy between processes, never a reason to stop
        logger.debug("quote turn unavailable", exc_info=True)


class QuoteBatcher:
    """Process-wide limiter for ``kite.quote``: one call per window, callers merged.

    Kite allows about one quote request per second per API key and live trading shares the
    key, so market-package callers are spaced at least ``interval`` apart. Keys requested
    while a window is closed are merged into one call (up to ``QUOTE_MAX_KEYS``) and the
    result is fanned back out to each caller.
    """

    def __init__(
        self, interval: float = QUOTE_MIN_INTERVAL_SECONDS, max_keys: int = QUOTE_MAX_KEYS,
        turn: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._turn = turn
        self._interval = interval
        self._max_keys = max_keys
        self._waiters: list[tuple[list[str], asyncio.Future, QuoteCall, Any]] = []
        self._protection: list[tuple[list[str], asyncio.Future, QuoteCall, Any]] = []
        self._blocked_until = float("-inf")
        self._runner: asyncio.Task | None = None
        self._last_call = float("-inf")
        self.calls = 0

    async def request(
        self, keys: list[str], call: QuoteCall, *, protection: bool = False,
        client_factory: ClientFactory | None = None,
    ) -> dict[str, Any]:
        if time.monotonic() < self._blocked_until:
            raise MarketSourceUnavailable("kite", "Quote throttle cooldown")
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        queue = self._protection if protection else self._waiters
        queue.append((list(keys), future, call, call if client_factory is None else client_factory))
        if self._runner is None or self._runner.done():
            self._runner = asyncio.create_task(self._run())
        return await future

    async def _run(self) -> None:
        while self._protection or self._waiters:
            wait = max(self._last_call + self._interval, self._blocked_until) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            if self._turn is not None:
                await self._turn()
            batch: list[tuple[list[str], asyncio.Future]] = []
            unique: dict[str, None] = {}
            batch_call = None
            batch_factory = None
            while self._protection or self._waiters:
                queue = self._protection or self._waiters
                keys, future, call, factory = queue[0]
                if future.done():
                    queue.pop(0)
                    continue
                if batch and (factory != batch_factory or len(unique.keys() | set(keys)) > self._max_keys):
                    break
                if not batch:
                    batch_call, batch_factory = call, factory
                queue.pop(0)
                batch.append((keys, future))
                unique.update(dict.fromkeys(keys))
            if batch_call is None:
                continue
            self._last_call = time.monotonic()
            self.calls += 1
            try:
                result = await batch_call(list(unique)[: self._max_keys])
            except Exception as exc:  # noqa: BLE001 - every merged caller sees the failure
                if getattr(exc, "code", None) == 429 or getattr(exc, "status_code", None) == 429:
                    self._blocked_until = time.monotonic() + 10.0
                for _, future in batch:
                    if not future.done():
                        future.set_exception(exc)
                continue
            for keys, future in batch:
                if not future.done():
                    future.set_result({k: result[k] for k in keys if k in result})


_BATCHER = QuoteBatcher(turn=take_quote_turn)


class _DayBaselines:
    """prev_close / open do not change intraday: remember them per IST trading day."""

    def __init__(self) -> None:
        self._day: str = ""
        self._items: dict[str, dict[str, float]] = {}

    def _roll(self) -> None:
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
        if today != self._day:
            self._day, self._items = today, {}

    def apply(self, key: str, row: dict[str, Any]) -> None:
        """Fill missing prev_close/open from the day's first sighting, and remember them."""
        self._roll()
        known = self._items.setdefault(key, {})
        for field in ("prev_close", "open"):
            if row.get(field) is not None:
                known.setdefault(field, row[field])
            elif field in known:
                row[field] = known[field]
        prev, ltp = row.get("prev_close"), row.get("ltp")
        if prev and ltp is not None:
            row["change"] = ltp - prev
            row["change_pct"] = (ltp - prev) / prev * 100.0


def normalize_symbol(symbol: str) -> str:
    """Return the Kite key for an allowed index name or an ``EXCHANGE:SYMBOL`` string."""
    text = " ".join(str(symbol or "").strip().upper().split())
    if text in INDEX_KEYS:
        return INDEX_KEYS[text]
    if ":" in text:
        exchange, _, name = text.partition(":")
        if exchange.strip() and name.strip():
            return f"{exchange.strip()}:{name.strip()}"
    if text and text.replace("-", "").replace("&", "").isalnum():
        return f"NSE:{text}"
    raise MarketInputError(f"unsupported symbol '{symbol}'")


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _num(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


async def _default_client() -> Any:
    from backend.api.services.market_data import WorkerMarketDataService

    return await WorkerMarketDataService()._get_system_kite_client()


class KiteSource:
    def __init__(
        self,
        *,
        client_factory: ClientFactory | None = None,
        instruments: Any = None,
        ingestion_factory: Callable[[Any], Any] | None = None,
        batcher: QuoteBatcher | None = None,
    ) -> None:
        self._batcher = batcher or _BATCHER
        self._baselines = _DayBaselines()
        self._client_factory = client_factory or _default_client
        self._instruments = instruments
        self._ingestion_factory = ingestion_factory

    async def _client(self) -> Any:
        try:
            return await self._client_factory()
        except Exception as exc:  # noqa: BLE001 - no Kite session is an upstream outage
            raise MarketSourceUnavailable("kite", f"kite client unavailable: {exc}") from exc

    def _repo(self) -> Any:
        if self._instruments is None:
            from backend.broker_api.instruments.instruments_repository import InstrumentsRepository

            self._instruments = InstrumentsRepository()
        return self._instruments

    async def quote(self, keys: list[str], *, protection: bool = False) -> dict[str, dict[str, Any]]:
        """``kite.quote`` for ``EXCHANGE:SYMBOL`` keys, through the shared limiter/batcher."""
        if not keys:
            return {}
        async def call(batch_keys: list[str]) -> dict[str, dict[str, Any]]:
            # Resolve the session when protection reaches its rate-limit slot.
            client = await self._client()
            raw = await asyncio.to_thread(client.quote, batch_keys)
            return {str(k): dict(v) for k, v in dict(raw or {}).items() if isinstance(v, dict)}

        try:
            return await self._batcher.request(
                keys, call, protection=protection, client_factory=self._client_factory,
            )
        except Exception as exc:  # noqa: BLE001
            raise MarketSourceUnavailable("kite", f"kite quote failed: {exc}") from exc

    async def index_quotes(self, names: list[str]) -> list[dict[str, Any]]:
        keys = [INDEX_KEYS[name] for name in names]
        raw = await self.quote(keys)
        rows: list[dict[str, Any]] = []
        for name, key in zip(names, keys):
            row = raw.get(key)
            if row is None:
                continue
            parsed = _quote_row(name, row)
            self._baselines.apply(key, parsed)
            rows.append(parsed)
        return rows

    async def equity_quotes(self, tradingsymbols: list[str], exchange: str = "NSE") -> dict[str, dict[str, Any]]:
        keys = [f"{exchange}:{symbol}" for symbol in tradingsymbols]
        raw = await self.quote(keys)
        out: dict[str, dict[str, Any]] = {}
        for symbol, key in zip(tradingsymbols, keys):
            if key in raw:
                out[symbol] = _quote_row(symbol, raw[key])
                self._baselines.apply(key, out[symbol])
        return out

    async def option_quotes(
        self, underlying: str, expiry: Any, spot: float, window: int = 15
    ) -> dict[str, Any]:
        """Last price and OI for the strikes within ``window`` of ATM, in one batched quote.

        Strikes and NFO/BFO trading symbols come from the instrument catalog, so this works
        when the live option session has no prices (market closed).
        """
        from backend.broker_api.instruments.instruments_repository import options_exchange_for  # noqa: PLC0415

        repo = self._repo()
        strikes = await asyncio.to_thread(repo.get_distinct_strikes, underlying, expiry)
        picked = repo.window_strikes(strikes, spot, window)
        if not picked:
            raise MarketSourceUnavailable("kite", f"no option strikes in the catalog for {underlying}")
        atm = repo.nearest_strike(strikes, spot)
        instruments = await asyncio.to_thread(repo.get_option_instruments_for_strikes, underlying, expiry, picked)
        exchange = options_exchange_for(underlying)
        raw = await self.quote([f"{exchange}:{i['tradingsymbol']}" for i in instruments])
        legs: dict[tuple[float, str], dict[str, Any]] = {}
        for inst in instruments:
            quote = raw.get(f"{exchange}:{inst['tradingsymbol']}")
            if quote is None:
                continue
            legs[(float(inst["strike"]), str(inst["option_type"]).upper())] = {
                "tsym": inst["tradingsymbol"],
                **parse_option_quote(quote),
            }
        rows = [
            {"strike": strike, "ce": legs.get((strike, "CE")), "pe": legs.get((strike, "PE"))}
            for strike in sorted(picked)
        ]
        return {"atm_strike": atm, "chain": rows}

    async def resolve_token(self, symbol: str) -> int:
        key = normalize_symbol(symbol)
        row = await asyncio.to_thread(self._repo().resolve_market_symbol, key)
        if not row or row.get("instrument_token") is None:
            raise MarketInputError(f"unknown symbol '{symbol}'")
        return int(row["instrument_token"])

    async def history(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """Candles ``[{t, o, h, l, c, v}]`` ascending, ``interval`` is a public one (1m..1D)."""
        kite_interval = INTERVALS[interval]
        token = await self.resolve_token(symbol)
        client = await self._client()
        ingestion = self._build_ingestion(client)
        try:
            records = await ingestion.fetch_raw_records(
                token, kite_interval, _aware(start), _aware(end)
            )
        except Exception as exc:  # noqa: BLE001
            raise MarketSourceUnavailable("kite", f"kite history failed: {exc}") from exc
        if not records:
            raise MarketSourceUnavailable("kite", f"kite returned no candles for {symbol}")
        return [
            {
                "t": _iso(rec.get("date")),
                "o": _num(rec.get("open")),
                "h": _num(rec.get("high")),
                "l": _num(rec.get("low")),
                "c": _num(rec.get("close")),
                "v": int(rec.get("volume") or 0),
            }
            for rec in records
        ]

    def _build_ingestion(self, client: Any) -> Any:
        if self._ingestion_factory is not None:
            return self._ingestion_factory(client)
        from backend.broker_api.market.candle_ingestion import CandleIngestion

        return CandleIngestion(client)


def parse_option_quote(raw: dict[str, Any]) -> dict[str, Any]:
    """Compact leg quote (ltp, oi, volume, prev close, best bid/ask) from a raw ``kite.quote`` entry."""
    depth = raw.get("depth") or {}
    bid = (depth.get("buy") or [{}])[0] or {}
    ask = (depth.get("sell") or [{}])[0] or {}
    return {
        "ltp": _num(raw.get("last_price")),
        "oi": _num(raw.get("oi")),
        "volume": _num(raw.get("volume_traded", raw.get("volume"))),
        "prev_close": _num((raw.get("ohlc") or {}).get("close")),
        "bid": _num(bid.get("price")),
        "bid_qty": _num(bid.get("quantity")),
        "ask": _num(ask.get("price")),
        "ask_qty": _num(ask.get("quantity")),
    }


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _quote_row(symbol: str, raw: dict[str, Any]) -> dict[str, Any]:
    ohlc = raw.get("ohlc") or {}
    ltp = _num(raw.get("last_price"))
    prev_close = _num(ohlc.get("close"))
    change = ltp - prev_close if ltp is not None and prev_close else None
    return {
        "symbol": symbol,
        "ltp": ltp,
        "prev_close": prev_close,
        "open": _num(ohlc.get("open")),
        "high": _num(ohlc.get("high")),
        "low": _num(ohlc.get("low")),
        "change": change,
        "change_pct": (change / prev_close * 100.0) if change is not None and prev_close else None,
    }
