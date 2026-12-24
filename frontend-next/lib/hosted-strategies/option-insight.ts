/** One option run's recent P&L change and current exposure. Read on demand, never polled. */

import { apiFetch } from "@/lib/api/client";
import type { OptionRunGreeks } from "@/lib/hosted-strategies/types";

export type OptionRunChange = {
  available: boolean;
  reason: string;
  from_at: string | null;
  to_at: string | null;
  /** The last recorded mark is too old to describe the position now. */
  stale: boolean;
  mtm_from: number | null;
  mtm_to: number | null;
  mtm_change: number | null;
  index_change: number | null;
  /** Approximate rupees. `remainder` is everything the underlying's move does not explain. */
  estimate: { underlying: number; remainder: number } | null;
  estimate_reason: string;
};

export type OptionRunInsight = {
  option_run_id: string;
  environment: "live" | "paper";
  read_at: string;
  greeks: OptionRunGreeks;
  change: OptionRunChange;
};

export function fetchOptionRunInsight(
  strategyId: string,
  optionRunId: string,
  environment: "live" | "paper",
  signal?: AbortSignal,
) {
  return apiFetch<OptionRunInsight>(
    `/api/strategies/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(optionRunId)}/insight?environment=${environment}`,
    { signal },
  );
}
