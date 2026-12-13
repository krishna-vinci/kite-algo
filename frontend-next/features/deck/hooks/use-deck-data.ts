"use client";

import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { readinessProblems } from "@/features/deck/lib/deck-model";
import { LIVE_RUN_STATUSES, combine, stopAndTarget, type StopTarget } from "@/features/deck/lib/protection";
import { fetchOptionRun, fetchOptionRuns } from "@/lib/hosted-strategies/api";

import { fetchAlertsScopes, fetchAlertsWorkflowEvents, fetchAlertsWorkflows } from "@/features/alerts/api";
import { usePlatformStatus } from "@/features/platform/hooks/use-platform-queries";
import { useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";
import { readinessChecks } from "@/features/platform/lib/readiness";
import { fetchTradingRuntimeStatus } from "@/features/trading/api";
import { fetchPortfolio } from "@/lib/owner/api";
import { pollEvery } from "@/lib/owner/market";
import { ownerKeys, useStrategiesOverview } from "@/lib/owner/queries";

/** The deck only exists for a signed-in owner. */
export function useDeckSession() {
  return useQuery({
    queryKey: ["deck", "session"] as const,
    queryFn: fetchTradingRuntimeStatus,
    staleTime: 60_000,
    refetchInterval: 5 * 60_000,
    retry: false,
  });
}

/** Positions and orders. The price feed has no per-position hook, so this polls every 5 s while the market is open. */
export function useDeckPortfolio() {
  return useQuery({
    queryKey: ownerKeys.portfolio,
    queryFn: ({ signal }) => fetchPortfolio(signal),
    refetchInterval: pollEvery(5_000, 300_000),
    refetchOnWindowFocus: true,
    staleTime: 3_000,
  });
}

/** Strategies, and the failed server checks (the same ones the top bar counts). */
export function useDeckSignals() {
  const strategies = useStrategiesOverview();
  const readiness = useSafetyReadiness();
  const problems = useMemo(() => readinessProblems(readinessChecks(readiness.data)), [readiness.data]);
  const status = usePlatformStatus();
  return { strategies, problems, accountDayPnl: status.data?.risk?.day_pnl_inr ?? null };
}

export type AlertFeedItem = { id: string; workflowId: string; name: string; firedAt: string | null };

const FEED_WORKFLOWS = 6;
const FEED_EVENTS_EACH = 3;
const FEED_LIMIT = 20;

/**
 * There is no single "latest alerts" endpoint, so this reads the newest events of the most recent
 * active alerts (`/api/alerts/workflows/{id}/events`) and merges them, newest first.
 */
export async function fetchAlertFeed(): Promise<AlertFeedItem[]> {
  const { scopes } = await fetchAlertsScopes();
  const scope = (scopes.find((s) => s.has_data) ?? scopes.find((s) => s.is_default) ?? scopes[0])?.scope;
  if (!scope) return [];
  const { workflows } = await fetchAlertsWorkflows({ scope });
  const active = workflows
    .filter((workflow) => !workflow.archived && workflow.active_revision)
    .sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? ""))
    .slice(0, FEED_WORKFLOWS);
  const lists = await Promise.all(
    active.map((workflow) =>
      fetchAlertsWorkflowEvents(workflow.workflow_id, { scope, limit: FEED_EVENTS_EACH })
        .then((response) =>
          response.events.map((event) => ({ id: event.event_id, workflowId: workflow.workflow_id, name: workflow.name, firedAt: event.fired_at })),
        )
        .catch(() => []),
    ),
  );
  return lists
    .flat()
    .sort((a, b) => (b.firedAt ?? "").localeCompare(a.firedAt ?? ""))
    .slice(0, FEED_LIMIT);
}

export function useAlertFeed(enabled: boolean) {
  return useQuery({
    queryKey: ["deck", "alert-feed"] as const,
    queryFn: fetchAlertFeed,
    enabled,
    refetchInterval: 60_000,
  });
}

/**
 * Stop and target for each strategy's open option runs (`/option-runs`, then each run's detail).
 * Only called from the Strategies tab, so nothing is fetched while another tab or the closed deck shows.
 * A strategy whose runs cannot be read simply has no entry.
 */
export function useDeckLimits(strategyIds: string[]): ReadonlyMap<string, StopTarget> {
  const results = useQueries({
    queries: strategyIds.map((id) => ({
      queryKey: ["deck", "limits", id] as const,
      queryFn: async (): Promise<StopTarget> => {
        const list = await fetchOptionRuns(id);
        const open = list.runs.filter((run) => LIVE_RUN_STATUSES.has(run.status));
        return combine((await Promise.all(open.map((run) => fetchOptionRun(id, run.option_run_id)))).map(stopAndTarget));
      },
      refetchInterval: 10_000,
      retry: false,
    })),
  });
  const map = new Map<string, StopTarget>();
  results.forEach((result, i) => {
    if (result.data && (result.data.stop || result.data.target)) map.set(strategyIds[i], result.data);
  });
  return map;
}
