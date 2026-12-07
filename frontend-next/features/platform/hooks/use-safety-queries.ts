"use client";

import { skipToken, useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";

import {
  fetchAccountClose,
  fetchActiveAccountClose,
  fetchKillSwitch,
  fetchTradingReadiness,
  fetchWriteClaims,
} from "@/lib/platform/api";
import type { AccountCloseAccepted, KillSwitchStatus } from "@/lib/platform/types";

const POLL_MS = 2_000;

export const safetyKeys = {
  readiness: ["platform", "readiness"] as const,
  activeClose: ["platform", "account-close", "active"] as const,
  close: (operationId: string | undefined) => ["platform", "account-close", "operation", operationId] as const,
  killSwitch: ["platform", "kill-switch"] as const,
  writeClaims: ["platform", "write-claims"] as const,
};

export function accountCloseRunning(state: string | undefined) {
  return state === "open" || state === "working";
}

export function killSwitchRunning(operation: KillSwitchStatus | null | undefined) {
  if (!operation || operation.status === "complete") return false;
  if (operation.live_state === "ended_by_owner" || operation.live_state === "day_changed") return false;
  const liveActive = !operation.live_state || operation.live_state === "active";
  return operation.status === "in_progress" ||
    (liveActive && accountCloseRunning(operation.account_close?.state)) ||
    operation.strategies.some((row) => row.execution_environment === "paper" && row.status === "in_progress");
}

export function useSafetyReadiness() {
  return useQuery({
    queryKey: safetyKeys.readiness,
    queryFn: ({ signal }) => fetchTradingReadiness(signal),
    refetchInterval: 15_000,
    refetchOnMount: "always",
  });
}

export function useAccountCloseProgress(accepted: AccountCloseAccepted | undefined) {
  const active = useQuery({
    queryKey: safetyKeys.activeClose,
    queryFn: ({ signal }) => fetchActiveAccountClose(signal),
    enabled: !accepted,
    refetchOnMount: "always",
  });
  const operationId = accepted?.operation_id ?? active.data?.operation_id;
  const progress = useQuery({
    queryKey: safetyKeys.close(operationId),
    queryFn: operationId ? ({ signal }) => fetchAccountClose(operationId, signal) : skipToken,
    refetchOnMount: "always",
    refetchInterval: (query) => accountCloseRunning(query.state.data?.state ?? accepted?.state ?? active.data?.state)
      ? POLL_MS : false,
  });

  const discovered = active.data?.operation_id === operationId ? active.data : undefined;
  return { active, progress, status: progress.data ?? discovered };
}

export function useKillSwitchProgress(startPending: boolean) {
  return useQuery({
    queryKey: safetyKeys.killSwitch,
    queryFn: ({ signal }) => fetchKillSwitch(signal),
    refetchOnMount: "always",
    refetchInterval: (query) => startPending || killSwitchRunning(query.state.data) ? POLL_MS : false,
  });
}

export function useWriteClaims() {
  return useQuery({
    queryKey: safetyKeys.writeClaims,
    queryFn: ({ signal }) => fetchWriteClaims(signal),
    refetchOnMount: "always",
  });
}

export type SafetyPost = {
  pending: boolean;
  run: (action: () => Promise<void>) => Promise<void>;
};

export function useSafetyPost(): SafetyPost {
  const locked = useRef(false);
  const [pending, setPending] = useState(false);

  async function run(action: () => Promise<void>) {
    // A second click can arrive before React has disabled the submit buttons.
    if (locked.current) return;
    locked.current = true;
    setPending(true);
    try {
      await action();
    } finally {
      locked.current = false;
      setPending(false);
    }
  }

  return { pending, run };
}
