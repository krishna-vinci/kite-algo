"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { fetchPortfolio, fetchPracticeHoldings, fetchShareChanges, fetchStrategiesOverview, fetchStrategyTrades } from "@/lib/owner/api";
import { pollEvery } from "@/lib/owner/market";

export const ownerKeys = {
  portfolio: ["owner", "portfolio"] as const,
  shareChanges: ["owner", "share-changes"] as const,
  strategies: ["owner", "strategies"] as const,
  trades: (strategyId: string) => ["owner", "strategies", strategyId, "trades"] as const,
};

export function usePortfolio(enabled = true) {
  return useQuery({
    enabled,
    queryKey: ownerKeys.portfolio,
    queryFn: ({ signal }) => fetchPortfolio(signal),
    refetchInterval: pollEvery(15_000, 300_000),
    refetchOnWindowFocus: true,
    staleTime: 10_000,
  });
}

export function usePracticeHoldings(strategyId: string, enabled: boolean) {
  return useQuery({
    enabled,
    queryKey: ["owner", "strategies", strategyId, "practice-holdings"],
    queryFn: ({ signal }) => fetchPracticeHoldings(strategyId, signal),
    refetchInterval: pollEvery(30_000, 300_000),
  });
}

export function useShareChanges() {
  return useQuery({
    queryKey: ownerKeys.shareChanges,
    queryFn: ({ signal }) => fetchShareChanges(signal),
    refetchInterval: pollEvery(60_000, 300_000),
  });
}

export function useStrategiesOverview() {
  return useQuery({
    queryKey: ownerKeys.strategies,
    queryFn: ({ signal }) => fetchStrategiesOverview(signal),
    refetchInterval: pollEvery(10_000, 30_000),
    refetchOnWindowFocus: true,
    staleTime: 5_000,
  });
}

export function useStrategyTrades(strategyId: string) {
  return useQuery({
    queryKey: ownerKeys.trades(strategyId),
    queryFn: ({ signal }) => fetchStrategyTrades(strategyId, signal),
    refetchInterval: pollEvery(30_000, 300_000),
  });
}

/** The current minute. Pages that say "today" or "in 5 min" re-render with it. */
export function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}
