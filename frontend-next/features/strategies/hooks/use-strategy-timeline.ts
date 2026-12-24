"use client";

import { useMemo } from "react";

import { useExecutionRequests, useHostedJobs } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { buildTimeline } from "@/features/strategies/lib/timeline";
import { useStrategyTrades } from "@/lib/owner/queries";

/** The strategy's events in plain words, from its trade requests, fills and runs. */
export function useStrategyTimeline(strategyId: string) {
  const trades = useStrategyTrades(strategyId);
  const requests = useExecutionRequests(strategyId);
  const jobs = useHostedJobs(strategyId);
  const events = useMemo(
    () => buildTimeline({ trades: trades.data?.trades, requests: requests.data?.requests, jobs: jobs.data?.jobs }),
    [trades.data, requests.data, jobs.data],
  );
  const queries = [trades, requests, jobs];
  return {
    events,
    isLoading: queries.every((query) => query.isLoading),
    // One missing source still leaves a useful feed; only when nothing loaded is it an error.
    isError: queries.every((query) => query.isError),
    refetch: () => queries.forEach((query) => void query.refetch()),
  };
}
