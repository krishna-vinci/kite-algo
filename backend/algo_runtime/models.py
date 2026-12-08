from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class ActionType(str, Enum):
    ORDER_INTENT = "order_intent"
class CandleSeriesSpec(BaseModel):
    token: int
    timeframe: str
    lookback: int = 1
    include_forming: bool = False

    @field_validator("token", mode="before")
    @classmethod
    def _normalize_token(cls, value: Any) -> int:
        return int(value)

    @field_validator("timeframe")
    @classmethod
    def _normalize_timeframe(cls, value: str) -> str:
        cleaned = str(value or "").strip().lower()
        if not cleaned:
            raise ValueError("timeframe is required")
        return cleaned

    @field_validator("lookback")
    @classmethod
    def _validate_lookback(cls, value: int) -> int:
        if value < 1:
            raise ValueError("lookback must be >= 1")
        return value

class OrderIntent(BaseModel):
    action_type: Literal[ActionType.ORDER_INTENT] = ActionType.ORDER_INTENT
    intent_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)
    dedupe_key: Optional[str] = None
