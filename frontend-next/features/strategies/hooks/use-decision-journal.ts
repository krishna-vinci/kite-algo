"use client";

import { useQuery } from "@tanstack/react-query";

import { apiFetch } from "@/lib/api/client";

export type DecisionMode = "live" | "paper";

export type DecisionChange = { instrument: string; previous: number | null; target: number };

export type DecisionStep = {
  symbol: string | null;
  side: "BUY" | "SELL" | null;
  requested_quantity: number | null;
  filled_quantity: number | null;
  pending_quantity: number | null;
  status: string;
};

export type Decision = {
  id: string;
  job_id: string | null;
  at: string;
  version: number | null;
  outcome: "hold" | "proposed" | "refused" | "undecided";
  explanation: string;
  strategy_summary?: string | null;
  target_kind: string | null;
  /** Null when units were not recorded, or when the strategy held. */
  changes: DecisionChange[] | null;
  changes_total: number | null;
  execution: {
    status: "filled" | "partial" | "pending" | "failed" | "unknown" | "not_started" | "not_applicable";
    message: string;
    steps: DecisionStep[];
    truncated: boolean;
  };
};

export type TargetRow = {
  instrument: string;
  product: string | null;
  target: number | null;
  held: number | null;
  status: "matched" | "different" | "unknown" | "not_in_target";
};

export type DecisionJournalData = {
  strategy_id: string;
  environment: DecisionMode;
  as_of: string;
  newest_version: number | null;
  decisions: Decision[];
  /** The latest decision only. Null when it recorded no units. */
  comparison: {
    holdings_known: boolean;
    holdings_as_of: string | null;
    total: number;
    matched: number;
    rows: TargetRow[];
  } | null;
};

/** `revision` changes when the page's own overview sees new activity, so this needs no polling of its own. */
export function useDecisionJournal(strategyId: string, mode: DecisionMode | null, revision = "") {
  return useQuery({
    enabled: Boolean(strategyId) && mode !== null,
    queryKey: ["strategy-decisions", strategyId, mode, revision],
    queryFn: ({ signal }) =>
      apiFetch<DecisionJournalData>(
        `/api/strategies/${encodeURIComponent(strategyId)}/decisions?environment=${mode}`,
        { signal },
      ),
    staleTime: 30_000,
  });
}
