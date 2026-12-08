export type StrategyFamily =
  | "options_strategy"
  | "indicator_strategy"
  | "investment_strategy"
  | "discretionary_strategy";

export type ExecutionMode = "live" | "paper" | "dry_run";

export type RunStatus = "open" | "closed" | "expired" | "cancelled" | "reviewed";

export type ReviewStatus = "pending" | "in_progress" | "completed" | "skipped";

export type RuleState = "draft" | "active" | "reinforced" | "decaying" | "retired";

export type InsightKind = "pattern" | "rule_suggestion" | "streak" | "anomaly" | "milestone";

export type AnalysisPeriod = "day" | "week" | "month" | "year" | "inception" | "since_inception";

export type JournalEnvironmentMode = "live" | "paper" | "dry_run_preview";

export type JournalEnvironment = {
  id: string;
  mode: JournalEnvironmentMode;
  account_scope: string;
  display_name: string | null;
  broker_user_id: string | null;
  paper_account_key: string | null;
  environment_epoch: number;
  metadata: Record<string, unknown>;
};

export type JournalV2AnalyticsMetrics = {
  gross_pnl: number | string;
  net_pnl: number | string;
  total_charges: number | string;
  realized_pnl: number | string;
  hold_seconds: number;
  closed_episode_count: number;
  win_rate: number | string | null;
  average_win: number | string | null;
  average_loss: number | string | null;
  expectancy: number | string | null;
  profit_factor: number | string | null;
  mae: Record<string, unknown>;
  mfe: Record<string, unknown>;
  r_multiple: Record<string, unknown>;
};

export type CalendarDay = {
  date: string;
  net_pnl: number;
  run_count: number;
  win_count: number;
  loss_count: number;
};

export type DecisionEvent = {
  id: string;
  event_type: string;
  description: string;
  created_at: string;
};
