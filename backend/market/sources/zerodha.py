"""Public context for Market → Events. No broker session or trading-calendar input."""
from __future__ import annotations

import asyncio
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from lxml import etree

from backend.market.deps import MarketDeps
from backend.market.envelope import MarketResult

Feed = Literal["india", "bulletin", "circulars", "disclosures"]
_MARKETS = "https://zerodha.com/markets/"
_LINK_HOSTS = {"zerodha.com", "www.bseindia.com", "nsearchives.nseindia.in", "nsearchives.nseindia.com"}
_IST = ZoneInfo("Asia/Kolkata")


async def _download(feed: Feed) -> bytes:
    url = _MARKETS if feed == "india" else f"https://zerodha.com/marketintel/{feed}/?format=xml"
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.aiter_bytes(65536):
                if len(raw) + len(chunk) > 3_000_000:
                    raise ValueError("oversize market feed")
                raw.extend(chunk)
            return bytes(raw)


def _notices(raw: bytes) -> list[dict]:
    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    if root.tag != "rss" or root.getroottree().docinfo.doctype:
        raise ValueError("expected market RSS")
    rows = []
    for item in root.findall("channel/item")[:60]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        try:
            url = urlsplit(link)
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (ValueError, OverflowError):
            continue
        if not title or not published.tzinfo or url.scheme != "https" or url.netloc not in _LINK_HOSTS:
            continue
        rows.append({"day": published.astimezone(_IST).date().isoformat(), "title": title[:350], "url": link})
    return sorted(rows, key=lambda row: row["day"], reverse=True)[:30]


def _india(raw: bytes) -> list[dict]:
    page = etree.HTML(raw, parser=etree.HTMLParser(encoding="utf-8", no_network=True))
    rows = []
    events = page.xpath('//tr[@data-country="IN"]')
    if not events:
        raise ValueError("unrecognized India calendar")
    for event in events:
        title = (event.findtext('td[@class="event-name"]') or "").strip()
        if not title:
            raise ValueError("missing event name")
        # The source gives a day, never infer a midnight release.
        day = datetime.strptime(event.get("data-date", ""), "%a, %d %b %Y").date()
        level = (event.findtext('td/span') or "").strip()
        if level not in {"High", "Medium", "Low"}:
            raise ValueError("missing event importance")
        if level == "Low":
            continue
        figures = {}
        for cell in event.findall("td"):
            name = cell.get("class", "").strip()
            value = (cell.text or "").strip()
            if name in {"prev", "actual", "unit"} and value and value != "-":
                figures[name] = value[:64]
        rows.append({"day": day.isoformat(), "title": title[:350], "url": _MARKETS,
                     "importance": level, **figures})
    return sorted(rows, key=lambda row: row["day"])


async def get_feed(deps: MarketDeps, feed: Feed) -> MarketResult:
    async def fetch():
        raw = await asyncio.wait_for(_download(feed), timeout=4)
        rows = await asyncio.to_thread(_india if feed == "india" else _notices, raw)
        if feed != "india" and not rows:
            raise ValueError("unrecognized or empty Zerodha feed")
        return rows

    result = await deps.cache.get_or_fetch(
        f"zerodha:{feed}", 900, fetch, source="zerodha", retry_after=30
    )
    rows = result.data
    if feed == "india":
        today = datetime.now(_IST).date().isoformat()
        rows = [row for row in rows if row["day"] >= today][:30]
    return MarketResult(rows, "zerodha", result.as_of, result.stale, result.warnings)
