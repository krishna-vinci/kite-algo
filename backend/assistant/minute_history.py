"""Read missing NIFTY minute closes for an interactive question, without ingestion."""

import asyncio
from datetime import datetime, timedelta
from math import isfinite
from time import monotonic

from backend.market.market_hours import IST

MINUTE = timedelta(minutes=1)
CACHE_SECONDS = 90
# One batch per API process. Overlapping questions recheck the cache after waiting.
_batch = asyncio.Lock()
_cache = {}


def _reader(factory):
    from backend.broker_api.market.candle_ingestion import CandleIngestion
    from backend.broker_api.session.kite_session import build_kite_client, get_system_access_token

    with factory() as db:
        token = get_system_access_token(db)
    if not token:
        return None
    return CandleIngestion(build_kite_client(token, session_id="system"))


def _closes(records, opens, wanted):
    """Kite timestamps label minute starts. Never accept a forming or ambiguous bar."""
    values = {}
    conflicts = set()
    for record in records:
        try:
            stamp = record["date"]
            if isinstance(stamp, str):
                stamp = datetime.fromisoformat(stamp)
            if not isinstance(stamp, datetime) or isinstance(record["close"], bool):
                continue
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=IST)
            bucket, offset = divmod(stamp - opens, MINUTE)
            close = float(record["close"])
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        minute = bucket + 1
        if offset or minute not in wanted or not isfinite(close) or close <= 0:
            continue
        if minute in values and values[minute] != close:
            conflicts.add(minute)
        values[minute] = close
    return {m: v for m, v in values.items() if m not in conflicts}


async def supplement(factory, data, symbols, windows, last, max_lag):
    """Use at most one request per missing instrument, including the preceding window."""
    opens = data["opens"]
    usable = [w for w in windows if w < last]
    wanted = set(range(last - max(usable), last + 1))
    wanted.update(last - 2 * w for w in usable if last > 2 * w)
    # Travel and realised volatility need every minute of the first window's
    # comparison period, including when we reuse a longer cached answer.
    first = windows[0]
    if last > 2 * first:
        wanted.update(range(last - 2 * first, last - first))
    # If the last minute is delayed, _endpoint can move both endpoints back.
    # Only ask for that extra context when a requested minute is missing.
    extra = set()
    for end in range(last - 1, max(last - max_lag, windows[0]), -1):
        for w in usable:
            if end > w:
                extra.add(end - w)
            if end > 2 * w:
                extra.add(end - 2 * w)
    used = False
    gaps_seen = set()

    def missing():
        nonlocal used
        jobs = []
        for symbol in symbols:
            prices = data["prices"][symbol]
            if wanted <= prices.keys():
                continue
            key = (opens, data["tokens"][symbol], symbol)
            expires, cached = _cache.get(key, (0, {}))
            if expires > monotonic():
                hits = (wanted | extra).intersection(cached).difference(prices)
                prices.update({m: cached[m] for m in hits})
                used |= bool(hits)
            if not wanted <= prices.keys():
                jobs.append((key, (wanted | extra).difference(prices)))
        return jobs

    async def fetch():
        if not missing():
            return
        async with _batch:
            now = monotonic()
            for key, (expires, _) in list(_cache.items()):
                if expires <= now or key[0] != opens:
                    del _cache[key]
            jobs = missing()
            if not jobs:
                return
            try:
                reader = await asyncio.to_thread(_reader, factory)
            except Exception:
                gaps_seen.add("Kite history could not initialise. Check the connection and retry.")
                return
            if reader is None:
                gaps_seen.add("No Kite session was available. Restore the session before retrying.")
                return

            async def worker():
                nonlocal used
                while jobs:
                    key, gaps = jobs.pop(0)
                    _, token, symbol = key
                    try:
                        records = await reader.fetch_raw_records(
                            token, "minute", opens + (min(gaps) - 1) * MINUTE,
                            opens + max(gaps) * MINUTE - timedelta(seconds=1),
                        )
                    except TimeoutError:
                        gaps_seen.add("Kite history timed out. Retry with fewer stocks or a shorter window.")
                        return
                    except Exception:
                        gaps_seen.add("The Kite history request failed. Retry when the source recovers.")
                        # The historical client already retried throttled calls.
                        return
                    bars = _closes(records, opens, gaps)
                    if not records:
                        gaps_seen.add("Kite returned no bars for part of the window. Check session and listing dates.")
                    elif not bars:
                        gaps_seen.add("Kite returned no verifiable closes for part of the window. Check candle coverage.")
                    if bars:
                        used = True
                        data["prices"][symbol].update(bars)
                        _, cached = _cache.setdefault(key, (monotonic() + CACHE_SECONDS, {}))
                        cached.update(bars)

            # The existing historical limiter also governs all other Kite history use.
            await asyncio.gather(*(worker() for _ in range(min(3, len(jobs)))))

    try:
        async with asyncio.timeout(25):
            await fetch()
    except TimeoutError:
        gaps_seen.add("Kite history timed out. Retry with fewer stocks or a shorter window.")
        missing()  # Pick up completed cache entries even if the wait timed out.
    return used, sorted(gaps_seen)
