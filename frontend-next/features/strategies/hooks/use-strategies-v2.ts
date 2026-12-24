"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { hostedKeys } from "@/features/strategies/hooks/keys";
import { hostedScopeOf } from "@/features/strategies/lib/modes";
import {
  approveExecutionRequest,
  rejectExecutionRequest,
  setHostedScheduleEnabled,
  submitFlatten,
  submitOptionExit,
} from "@/lib/hosted-strategies/api";
import { fetchStrategyPerformance, type JournalEnvironment } from "@/lib/journal/v3";
import { pollEvery, strategyPoll } from "@/lib/owner/market";
import { ownerKeys } from "@/lib/owner/queries";
import {
  archiveStrategy,
  bulkStrategies,
  fetchOptionExits,
  fetchStrategiesOverviewV2,
  saveOptionExits,
  unarchiveStrategy,
  type BulkAction,
  type OptionExits,
  type StrategyRowV2,
} from "@/lib/owner/strategies-v2";

export const strategiesV2Keys = {
  overview: ["strategies-v2", "overview"] as const,
  exits: (strategyId: string, runId: string) => ["strategies-v2", "exits", strategyId, runId] as const,
  performance: (strategyId: string, environment: string, from: string, to: string) =>
    ["strategies-v2", "performance", strategyId, environment, from, to] as const,
};

/** One row per strategy, with its state, holdings, P&L and nearest exit. Polls faster while the market is open. */
export function useStrategiesV2({ poll = true }: { poll?: boolean } = {}) {
  return useQuery({
    queryKey: strategiesV2Keys.overview,
    queryFn: ({ signal }) => fetchStrategiesOverviewV2(signal),
    refetchInterval: poll ? strategyPoll(5_000, 30_000) : false,
    refetchOnWindowFocus: true,
    staleTime: 3_000,
  });
}

/** Waiting requests that can no longer be approved, by request id, with the reason. Empty when the overview is not known. */
export function useBlockedApprovals(): Record<string, string> {
  const { data } = useStrategiesV2();
  return Object.assign({}, ...(data?.strategies ?? []).map((row) => row.blocked_approvals ?? {}));
}

/** Every action changes what the list, the dock and the old overview show. */
function useRefreshStrategies() {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: strategiesV2Keys.overview });
    void client.invalidateQueries({ queryKey: ownerKeys.strategies });
    void client.invalidateQueries({ queryKey: ownerKeys.portfolio });
    void client.invalidateQueries({ queryKey: hostedKeys.pendingApprovals() });
  };
}

export function useArchiveActions() {
  const refresh = useRefreshStrategies();
  const archive = useMutation({ mutationFn: (strategyId: string) => archiveStrategy(strategyId), onSettled: refresh });
  const unarchive = useMutation({ mutationFn: (strategyId: string) => unarchiveStrategy(strategyId), onSettled: refresh });
  return { archive, unarchive };
}

export function useBulkAction() {
  const refresh = useRefreshStrategies();
  return useMutation({
    mutationFn: ({ action, ids }: { action: BulkAction; ids: string[] }) => bulkStrategies(action, ids),
    onSettled: refresh,
  });
}

export function usePauseResume() {
  const refresh = useRefreshStrategies();
  return useMutation({
    mutationFn: ({ strategyId, enabled }: { strategyId: string; enabled: boolean }) =>
      setHostedScheduleEnabled(strategyId, enabled),
    onSettled: refresh,
  });
}

export function useDecideApproval() {
  const refresh = useRefreshStrategies();
  return useMutation({
    mutationFn: ({ row, decision }: { row: StrategyRowV2; decision: "approve" | "reject" }) => {
      const requestId = row.pending_approval?.request_id;
      if (!requestId) throw new Error("Nothing is waiting for approval.");
      return decision === "approve"
        ? approveExecutionRequest(row.strategy_id, requestId)
        : rejectExecutionRequest(row.strategy_id, requestId);
    },
    onSettled: refresh,
  });
}

/**
 * The options action uses the assessed run and its evidence digest. Code strategies
 * use the strategy-wide flatten.
 */
export function useExitNow() {
  const refresh = useRefreshStrategies();
  return useMutation({
    mutationFn: async ({ row, digest }: { row: StrategyRowV2; digest?: string }) => {
      if (row.type === "options_trade") {
        if (!row.option_run_id || !digest) throw new Error("The option run could not be checked.");
        return submitOptionExit(row.strategy_id, row.option_run_id, {
          evidence_digest: digest,
          reason: "owner_exit",
        });
      }
      // The row's own book. A test-only or unknown mode has none: fail closed, send nothing.
      const book = hostedScopeOf(row.mode);
      if (!book) throw new Error("This strategy has no practice or real-money book to close.");
      return submitFlatten(row.strategy_id, { reason: "owner_flatten", stop_evaluator: true }, book);
    },
    onSettled: refresh,
  });
}

/** The exit rules and their live distances. `poll` is off while the owner edits, so the form does not move under them. */
export function useOptionExits(strategyId: string | null, runId: string | null, { enabled = true, poll = true } = {}) {
  return useQuery({
    queryKey: strategiesV2Keys.exits(strategyId ?? "", runId ?? ""),
    queryFn: ({ signal }) => fetchOptionExits(strategyId as string, runId as string, signal),
    enabled: Boolean(strategyId && runId) && enabled,
    refetchInterval: poll ? pollEvery(10_000, 60_000) : false,
    staleTime: poll ? 5_000 : 0,
  });
}

export function useSaveOptionExits(strategyId: string, runId: string) {
  const client = useQueryClient();
  const refresh = useRefreshStrategies();
  return useMutation({
    mutationFn: ({ digest, exits }: { digest: string; exits: OptionExits }) =>
      saveOptionExits(strategyId, runId, digest, exits),
    onSuccess: (data) => client.setQueryData(strategiesV2Keys.exits(strategyId, runId), data),
    onSettled: refresh,
  });
}

export function useStrategyPerformance(
  strategyId: string,
  environment: JournalEnvironment,
  range: { from: string; to: string },
) {
  return useQuery({
    queryKey: strategiesV2Keys.performance(strategyId, environment, range.from, range.to),
    queryFn: ({ signal }) => fetchStrategyPerformance(strategyId, { environment, ...range }, signal),
    staleTime: 30_000,
  });
}
