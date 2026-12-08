import type { StrategyOverview } from "@/lib/owner/types";

/** A paper strategy that ran once, holds nothing and has no schedule. */
export function strategyOverview(partial: Partial<StrategyOverview> = {}): StrategyOverview {
  return {
    strategy_id: "s-1",
    name: "Nifty trend",
    description: null,
    enabled: true,
    mode: "paper",
    approval: "autonomous",
    created_at: "2026-12-01T04:00:00+00:00",
    last_run: {
      job_id: "j-1",
      strategy_id: "s-1",
      status: "stopped",
      execution_mode: "paper",
      scheduled: true,
      replacement_blocked: false,
      started_at: "2026-12-08T04:00:00+00:00",
      finished_at: "2026-12-08T04:00:10+00:00",
      last_line: "[nifty-trend] done: holding 0",
    },
    last_request: null,
    awaiting_approval: 0,
    unresolved: 0,
    option_runs_needing_owner: 0,
    schedule: null,
    holding: [],
    fills: 0,
    realized_pnl: 0,
    ...partial,
  };
}

export const DAILY_SCHEDULE: NonNullable<StrategyOverview["schedule"]> = {
  enabled: true,
  paused: false,
  kind: "daily",
  at_time: "09:30",
  next_run_at: "2026-12-09T04:00:00+00:00",
  last_occurrence: null,
};
