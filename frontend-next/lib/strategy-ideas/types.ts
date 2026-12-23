/**
 * Strategy ideas: an owner-named strategy with its setups. A setup keeps its hosted strategy id; a run is one journal trade.
 * Shapes follow documents/plans/api/strategy-ideas.md. Win rates are fractions from 0 to 1. Null means unavailable.
 */

import type { PerformanceMetrics, EquityPoint } from "@/lib/journal/v3";

export type IdeaKind = "options" | "code";
export type IdeaStatus = "active" | "archived";
export type IdeaState = "open" | "waiting" | "paused" | "idle" | "archived";
export type SetupMode = "paper" | "live";

/**
 * One strategy's result in one book. Money is before charges: `pnl_today` is today's change, `pnl_total` is lifetime including open trades.
 * The only source for a strategy's Real or Practice P&L.
 */
export type IdeaBook = {
  mode: SetupMode;
  setup_count: number;
  open_run_count: number;
  pnl_today: number | null;
  pnl_total: number | null;
  pnl_at_start?: number | null;
  as_of: string | null;
  state: IdeaState;
};

export type IdeaRow = {
  id: string;
  name: string;
  kind: IdeaKind;
  structure: string | null;
  notes: string | null;
  status: IdeaStatus;
  created_at: string;
  updated_at: string;
  setup_count: number;
  open_run_count: number;
  /** Real and Practice together. Do not show it; use `books`. */
  pnl_today: number | null;
  /** Real and Practice together. Do not show it; use `books`. */
  pnl_total: number | null;
  win_rate: number | null;
  state: IdeaState;
  /** Absent on an older server. Absent or empty means unclassified or no setup: show no money. */
  books?: IdeaBook[];
};

export type IdeaList = { items: IdeaRow[] };

export type SetupEntry =
  | { kind: "one_off" }
  | { kind: "time"; at: string }
  | { kind: string; at?: string | null; description?: string | null };

export type SetupRow = {
  id: string;
  label: string;
  underlying: string | null;
  entry: SetupEntry | null;
  exits: Record<string, unknown> | null;
  lots: number | null;
  mode: SetupMode | string;
  /** `trades`, `win_rate` and `net` cover closed trades only, after charges. */
  trades: number;
  win_rate: number | null;
  net: number | null;
  /** Today's change, before charges. */
  pnl_today?: number | null;
  /** Lifetime including the open trade, before charges. */
  pnl_total?: number | null;
  as_of?: string | null;
  state: IdeaState | string;
  open_run: { id: string; option_run_id: string | null; opened_at: string | null; net: number | null } | null;
  next_run_at: string | null;
};

export type CompareRow = {
  setup_id: string;
  trades: number;
  wins: number;
  win_rate: number | null;
  net: number | null;
  expectancy: number | null;
  max_drawdown: number | null;
  equity_curve: { per_trade: EquityPoint[]; per_day: EquityPoint[] };
};

export type IdeaDetail = {
  idea: IdeaRow;
  setups: SetupRow[];
  /** All setups together, so it can mix Real and Practice. Use `compare` per setup instead. */
  performance: PerformanceMetrics | null;
  compare: CompareRow[];
};

export type SetupMatchBody = {
  execution_mode: string;
  account_scope: string;
  entry: SetupEntry;
  params: Record<string, unknown>;
};

export type SetupMatch = {
  setup: { id: string; label: string } | null;
  suggested_label: string;
};

export type LaunchBody = SetupMatchBody & {
  idea_id?: string;
  new_idea_name?: string;
  setup_id?: string;
  setup_label?: string;
  allocation_inr: number;
  idempotency_key: string;
};

export type LaunchResult = {
  idea_id: string;
  setup_id: string;
  setup_label: string;
  job_id: string | null;
  next_run_at: string | null;
  idempotent: boolean;
};
