"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { fetchPortfolio, fetchStrategiesOverview, fetchStrategyTrades } from "@/lib/owner/api";
import { inMarketHours } from "@/lib/owner/market";

export const ownerKeys = {
  portfolio: ["owner", "portfolio"] as const,
  strategies: ["owner", "strategies"] as const,
  trades: (strategyId: string) => ["owner", "strategies", strategyId, "trades"] as const,
};

/** Quick while the market is open, slow when nothing can change. Hidden tabs do not poll. */
function pollEvery(openMs: number, closedMs: number) {
  return () => (inMarketHours(new Date()) ? openMs : closedMs);
}

export function usePortfolio() {
  return useQuery({
    queryKey: ownerKeys.portfolio,
    queryFn: ({ signal }) => fetchPortfolio(signal),
    refetchInterval: pollEvery(15_000, 300_000),
    refetchOnWindowFocus: true,
    staleTime: 10_000,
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
