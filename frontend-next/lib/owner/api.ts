import { apiFetch } from "@/lib/api/client";
import type { Portfolio, StrategiesOverview, StrategyTrade } from "@/lib/owner/types";

export function fetchPortfolio(signal?: AbortSignal) {
  return apiFetch<Portfolio>("/api/platform/portfolio", { signal });
}

export function fetchStrategiesOverview(signal?: AbortSignal) {
  return apiFetch<StrategiesOverview>("/api/platform/strategies", { signal });
}

export function fetchStrategyTrades(strategyId: string, signal?: AbortSignal) {
  return apiFetch<{ strategy_id: string; trades: StrategyTrade[] }>(
    `/api/platform/strategies/${encodeURIComponent(strategyId)}/trades`,
    { signal },
  );
}
