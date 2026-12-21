import { apiFetch } from "@/lib/api/client";
import type { KeepPreview, KeepResult, Portfolio, ShareChange, StrategiesOverview, StrategyTrade } from "@/lib/owner/types";

export function fetchPortfolio(signal?: AbortSignal) {
  return apiFetch<Portfolio>("/api/platform/portfolio", { signal });
}

export function fetchStrategiesOverview(signal?: AbortSignal) {
  return apiFetch<StrategiesOverview>("/api/platform/strategies", { signal });
}

export type PracticeHoldings = {
  marks: Record<string, { token: number; close: string | number | null; day: string | null }>;
  reason: {
    day: string;
    breadth: number;
    momentum_fraction: number;
    trend_sessions: number;
    ranks: Record<string, number>;
    pullbacks: string[];
  } | null;
};

export function fetchPracticeHoldings(strategyId: string, signal?: AbortSignal) {
  return apiFetch<PracticeHoldings>(
    `/api/platform/strategies/${encodeURIComponent(strategyId)}/practice-holdings`,
    { signal },
  );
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

const keepPath = (strategyId: string) => `/api/strategies/${encodeURIComponent(strategyId)}/owner-actions/conversion`;

type Share = { exchange: string; symbol: string };

export function previewKeepOvernight(strategyId: string, share: Share, quantity: number, signal?: AbortSignal) {
  const query = new URLSearchParams({ exchange: share.exchange, tradingsymbol: share.symbol, quantity: String(quantity) });
  return apiFetch<KeepPreview>(`${keepPath(strategyId)}?${query.toString()}`, { signal });
}

export function keepOvernight(strategyId: string, share: Share, quantity: number, key: string) {
  return apiFetch<KeepResult>(keepPath(strategyId), {
    method: "POST",
    json: { exchange: share.exchange, tradingsymbol: share.symbol, quantity, idempotency_key: key },
  });
}

export function fetchUnknownKeeps(strategyId: string, signal?: AbortSignal) {
  return apiFetch<{ conversions: KeepResult[] }>(`${keepPath(strategyId)}/unknown`, { signal });
}

export function resolveKeep(strategyId: string, id: string, converted: boolean) {
  return apiFetch<KeepResult>(`${keepPath(strategyId)}/${encodeURIComponent(id)}/resolve`, {
    method: "POST",
    json: { converted, evidence: converted ? "Owner saw delivery shares in Kite" : "Owner saw intraday shares in Kite" },
  });
}
