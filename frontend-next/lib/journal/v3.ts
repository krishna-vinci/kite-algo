/**
 * Journal v3: one trade per strategy run, written by the app, plus per-strategy performance and the
 * strategy comparison. Shapes follow documents/plans/api/journal-v3.md.
 *
 * Money is INR. `win_rate` is a fraction from 0 to 1 (0.6 means 60%): format it with `percentOf`.
 * Fields with no evidence are null.
 */

import { apiFetch } from "@/lib/api/client";

/** Real money or practice. */
export type JournalEnvironment = "live" | "paper";

export type TradeStatus = "open" | "closed" | "cancelled" | "unreconciled" | "archived";

export type TradeFreshness = "final" | "marked" | "stale" | "unavailable";

export type TradePnl = {
  gross: number | null;
  charges: number | null;
  net: number | null;
  realized: number | null;
  unrealized: number | null;
  as_of: string | null;
  freshness: TradeFreshness;
  day: {
    gross: number | null;
    charges: number | null;
    net: number | null;
    realized: number | null;
    unrealized: number | null;
  } | null;
};

export type TradeFill = {
  trade_id: string;
  order_id: string;
  side: "BUY" | "SELL" | string;
  quantity: number;
  price: number;
  reference_price: number | null;
  charges: number | null;
  at: string;
};

export type TradeLeg = {
  symbol: string;
  exchange: string;
  product: string;
  open_quantity: number;
  fills: TradeFill[];
};

export type TradeEntry = {
  reason: string | null;
  parameters: Record<string, unknown> | null;
  approval: { actor?: string | null; at?: string | null } | null;
};

export type TradeExit = {
  /** target, stop, trailing, range, time, owner, cap, ... */
  reason: string | null;
  rule: string | null;
  level: number | string | null;
  value: number | string | null;
  unit: string | null;
  triggered_at: string | null;
};

export type TradeIncident = { kind: string; reason: string | null; count?: number | null; at?: string | null };

export type TradeNote = { episode_id: string; text: string };

export type JournalTrade = {
  id: string;
  strategy_id: string;
  strategy_name: string;
  /** options or code. */
  strategy_type: string;
  template_key: string | null;
  option_run_id: string | null;
  position_episode_id: string | null;
  environment: JournalEnvironment | string;
  environment_id: string;
  status: TradeStatus;
  reconciliation_reason: string | null;
  opened_at: string | null;
  closed_at: string | null;
  entry: TradeEntry | null;
  exit: TradeExit | null;
  holding_seconds: number | null;
  pnl: TradePnl;
  max_gain: number | null;
  /** A nonnegative peak-to-trough amount. */
  max_drawdown: number | null;
  index: { symbol: string; entry: number | null; exit: number | null; move: number | null } | null;
  /** Favourable is positive. A higher buy price or lower sell price is negative. */
  slippage: number | null;
  legs: TradeLeg[];
  tags: string[];
  incidents: TradeIncident[];
  notes: TradeNote[];
  /** The strategy (idea) this trade's setup belongs to. Null or absent for an unlinked setup. */
  idea_id?: string | null;
  idea_name?: string | null;
  setup_label?: string | null;
};

export type GroupTotals = { trades: number; wins: number; net: number };

export type DaySummary = {
  trades: number;
  closed: number;
  open: number;
  wins: number;
  /** A fraction. Null with no closed trades. */
  win_rate: number | null;
  expectancy: number | null;
  gross: number | null;
  charges: number | null;
  net: number | null;
  by_strategy: Record<string, GroupTotals>;
  by_exit_reason: Record<string, GroupTotals>;
};

export type DayIncident = {
  kind: string;
  reason: string | null;
  count: number;
  strategy_id: string | null;
  option_run_id: string | null;
  first_at: string | null;
  last_at: string | null;
};

export type DayReview = { status: "preview" | "final" | string; as_of: string | null; text: string };

export type JournalDay = {
  environment: JournalEnvironment | string;
  date: string;
  as_of: string;
  summary: DaySummary;
  trades: JournalTrade[];
  incidents: DayIncident[];
  review: DayReview | null;
};

export type EquityPoint = { trade_id?: string; date?: string; at?: string; net: number; equity: number };

/** The same metrics for one strategy, one template group or the whole account. */
export type PerformanceMetrics = {
  trades: number;
  wins: number;
  win_rate: number | null;
  gross: number | null;
  charges: number | null;
  net: number | null;
  expectancy: number | null;
  avg_win: number | null;
  /** Signed: a loss is negative. */
  avg_loss: number | null;
  profit_factor: number | null;
  max_drawdown: number | null;
  /** Net result divided by the largest closed-trade fall. Null when nothing fell; absent from older servers. */
  recovery_factor?: number | null;
  /** Closed trades left out because their final net result or status was not usable. Absent from older servers. */
  excluded_trades?: number | null;
  avg_holding_seconds: number | null;
  slippage: number | null;
  by_exit_reason: Record<string, GroupTotals>;
  best_trade: { trade_id: string; net: number } | null;
  worst_trade: { trade_id: string; net: number } | null;
  equity_curve: { per_trade: EquityPoint[]; per_day: EquityPoint[] };
};

export type StrategyPerformance = {
  environment: JournalEnvironment | string;
  from: string;
  to: string;
  as_of: string;
  strategy_id: string;
  metrics: PerformanceMetrics;
};

export type AnalyticsGroup = "strategy" | "template" | "idea";

export type AnalyticsRow = {
  key: string;
  name: string;
  strategy_type: string;
  strategy_ids: string[];
  metrics: PerformanceMetrics;
};

export type StrategiesAnalytics = {
  environment: JournalEnvironment | string;
  from: string;
  to: string;
  as_of: string;
  group: AnalyticsGroup | string;
  rows: AnalyticsRow[];
  account_total: PerformanceMetrics;
};

function query(params: Record<string, string | undefined>): string {
  const entries = Object.entries(params).filter((entry): entry is [string, string] => entry[1] !== undefined);
  return entries.length ? `?${new URLSearchParams(entries).toString()}` : "";
}

export function fetchJournalDay(params: { environment: JournalEnvironment; date?: string }, signal?: AbortSignal) {
  return apiFetch<JournalDay>(`/api/journal/v3/day${query(params)}`, { signal });
}

export function fetchStrategyPerformance(
  strategyId: string,
  params: { environment: JournalEnvironment; from?: string; to?: string },
  signal?: AbortSignal,
) {
  return apiFetch<StrategyPerformance>(
    `/api/strategies/${encodeURIComponent(strategyId)}/performance${query(params)}`,
    { signal },
  );
}

export function fetchStrategiesAnalytics(
  params: { environment: JournalEnvironment; from?: string; to?: string; group?: AnalyticsGroup },
  signal?: AbortSignal,
) {
  return apiFetch<StrategiesAnalytics>(`/api/analytics/strategies${query(params)}`, { signal });
}
