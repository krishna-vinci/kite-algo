from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class OptionProtectionMetric:
    key: str
    value: float


@dataclass(frozen=True)
class OptionProtectionRuleSpec:
    key: str
    metric: str
    role: str
    operator: Literal["lte", "gte"]
    threshold: float


SUPPORTED_PROTECTION_METRIC_KEYS = {
    "index_ltp",
    "combined_premium",
    "combined_premium_change_pct",
    "premium_change_pct",
    "max_profit_captured_pct",
    "nse_minutes",
    "strategy_mtm",
    "residual_mtm",
    "open_quantity",
    "net_delta",
    "net_vega",
}


class OptionProtectionRuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str | None = None
    metric: str
    role: str | None = None
    operator: str
    threshold: float
    action: Literal["exit"] = "exit"
    label: str | None = None
    required: bool | None = None
    source: str | None = None
    activate_at: float | None = None
    trail_by: float | None = None


class OptionProtectionConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[OptionProtectionRuleModel] = Field(default_factory=list)
    precedence: list[str] = Field(default_factory=list)


class OptionProtectionConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[OptionProtectionRuleModel] = Field(default_factory=list)
    precedence: list[str] = Field(default_factory=list)


class OptionProtectionMetricSnapshotModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index_ltp: float | None = None
    combined_premium: float | None = None
    combined_premium_change_pct: float | None = None
    premium_change_pct: float | None = None
    max_profit_captured_pct: float | None = None
    strategy_mtm: float | None = None
    residual_mtm: float | None = None
    open_quantity: float | int | None = None
    net_delta: float | None = None
    net_vega: float | None = None


class OptionProtectionReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_snapshots: list[OptionProtectionMetricSnapshotModel] = Field(default_factory=list)
    protection: OptionProtectionConfigModel | None = None
