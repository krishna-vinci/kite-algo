"""biquote economic calendar (keyless): ``https://biquote.io/api/calendar``."""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

import httpx

from backend.market.envelope import MarketSourceUnavailable

logger = logging.getLogger(__name__)

BIQUOTE_URL = "https://biquote.io/api/calendar"
TIMEOUT_SECONDS = 10.0

Fetcher = Callable[[dict[str, str]], Awaitable[Any]]


async def _http_fetch(params: dict[str, str]) -> Any:
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        response = await client.get(BIQUOTE_URL, params=params)
        response.raise_for_status()
        return response.json()


class BiquoteSource:
    def __init__(self, fetcher: Fetcher | None = None) -> None:
        self._fetch = fetcher or _http_fetch

    async def events(self, params: dict[str, str]) -> list[dict[str, Any]]:
        """Raw biquote event dicts for the query (list, or a list under ``events``/``data``)."""
        try:
            payload = await self._fetch(params)
        except Exception as exc:  # noqa: BLE001
            raise MarketSourceUnavailable("biquote", f"biquote failed: {exc}") from exc
        if isinstance(payload, dict):
            for key in ("events", "data", "results"):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
        if not isinstance(payload, list):
            raise MarketSourceUnavailable("biquote", "biquote returned an unexpected payload")
        return [item for item in payload if isinstance(item, dict)]
