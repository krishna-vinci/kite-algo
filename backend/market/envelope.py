"""Response envelope shared by every ``/api/market/*`` endpoint."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

from pydantic import BaseModel, Field

MarketSourceName = Literal["kite", "yfinance", "biquote", "zerodha", "derived"]

SOURCE_UNAVAILABLE_CODE = "MARKET_SOURCE_UNAVAILABLE"


class MarketResponse(BaseModel):
    data: Any
    as_of: str
    source: MarketSourceName
    stale: bool = False
    warnings: list[str] = Field(default_factory=list)


class MarketSourceUnavailable(Exception):
    """An upstream failed and there is no last good value to serve."""

    def __init__(self, source: str, message: str = "") -> None:
        super().__init__(message or f"{source} unavailable")
        self.source = source


class MarketInputError(ValueError):
    """Bad caller input that the router turns into HTTP 422."""


def utc_iso(value: datetime | None = None) -> str:
    moment = value or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def clean_json(value: Any) -> Any:
    """Replace NaN/inf with ``None`` so the body is strict JSON."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(v) for v in value]
    return value


def make_envelope(
    data: Any,
    source: MarketSourceName,
    *,
    as_of: str | None = None,
    stale: bool = False,
    warnings: Sequence[str] = (),
) -> dict[str, Any]:
    return MarketResponse(
        data=clean_json(data),
        as_of=as_of or utc_iso(),
        source=source,
        stale=stale,
        warnings=list(warnings),
    ).model_dump(mode="json")


@dataclass
class MarketResult:
    """What every domain function returns; the router turns it into the envelope."""

    data: Any
    source: MarketSourceName
    as_of: str
    stale: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_envelope(self) -> dict[str, Any]:
        return make_envelope(
            self.data, self.source, as_of=self.as_of, stale=self.stale, warnings=self.warnings
        )
