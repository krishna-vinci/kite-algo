import { apiFetch } from "@/lib/api/client";
import type { Portfolio, ShareChange, StrategiesOverview, StrategyTrade } from "@/lib/owner/types";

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

export function fetchShareChanges(signal?: AbortSignal) {
  return apiFetch<{ cases: ShareChange[] }>("/api/platform/corporate-actions", { signal });
}

export function confirmShareChange(id: string, ratio: string) {
  return apiFetch(`/api/platform/corporate-actions/${encodeURIComponent(id)}/confirm`, { method: "POST", json: { ratio } });
}

export function dismissShareChange(id: string) {
  return apiFetch(`/api/platform/corporate-actions/${encodeURIComponent(id)}/dismiss`, { method: "POST" });
}
