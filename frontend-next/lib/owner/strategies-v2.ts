/**
 * Strategies v2: the control-room list, archive and bulk actions, and the editable exit rules of an
 * open options trade. Shapes follow documents/plans/api/strategies-v2.md. Amounts are gross INR.
 */

import { apiFetch } from "@/lib/api/client";

export type StrategyKind = "options_trade" | "code";

export type StrategyTab = "active" | "scheduled" | "paused" | "done" | "archived";

export type StrategyState =
  | "holding"
  | "entering"
  | "exiting"
  | "waiting_approval"
  | "running"
  | "scheduled"
  | "paused"
  | "done"
  | "error";

export type NeedsActionCode =
  | "APPROVAL_WAITING"
  | "APPROVAL_STALE"
  | "EXIT_STUCK"
  | "ORDER_OUTCOME_UNKNOWN"
  | "POSITION_UNACCOUNTED"
  | "FAILED_WITH_OPEN_POSITION";

export type NeedsAction = { code: NeedsActionCode | string; text: string };

export type PendingApproval = { request_id: string; summary: string; max_loss_inr: number | null };

export type RuleUnit = "index" | "points" | "pct" | "inr" | "time";

/** One exit rule with its live distance. A positive distance is room left, zero is at the level, negative is crossed. */
export type ExitRuleView = {
  rule: string;
  label: string;
  /** A number, or IST "HH:MM" for a time rule. */
  level: number | string | null;
  live_value: number | string | null;
  distance: number | null;
  distance_text: string | null;
  unit: RuleUnit | string;
  operator: string | null;
  activation: number | null;
  giveback: number | null;
  best: number | null;
  armed: boolean | null;
};

export type StrategyHolding = {
  symbol: string;
  exchange: string;
  product: string;
  /** Signed: negative is short. */
  quantity: number;
  average_price: number | null;
  live_price: number | null;
  pnl: number | null;
  /** Null for a code strategy's holding. */
  run_id: string | null;
  /** Option contract details. Null or absent on older runs and on code holdings. */
  strike?: number | null;
  option_type?: "CE" | "PE" | null;
  expiry?: string | null;
  lot_size?: number | null;
};

export type StrategyPnl = {
  today: number | null;
  total: number | null;
  realized: number | null;
  unrealized: number | null;
  as_of: string | null;
};

export type SetupRisk = {
  pending_inr: number;
  available_margin_inr: number | null;
  margin_as_of: string | null;
  covered: number;
  total: number;
  concentration: {
    underlying: string;
    exchange: string;
    product: string;
    unit: string;
    long_qty: number;
    short_qty: number;
  }[];
};

/**
 * The last recorded protection check of a single-run position and any manual-intervention incident.
 * A record of what happened, not a statement that anything is being monitored now.
 * `intervention` is waiting, claimed, takeover, resolved or another state; null when no incident was recorded.
 */
export type ProtectionCheck = {
  checked_at: string | null;
  incomplete: boolean;
  intervention: string | null;
  deadline: string | null;
};

export type StrategyRowV2 = {
  risk?: SetupRisk;
  /** Absent: the server does not report it (or the row is not a single run). Null: nothing recorded. */
  protection_check?: ProtectionCheck | null;
  strategy_id: string;
  name: string;
  type: StrategyKind;
  /** Groups builder templates for performance views. Null for code. */
  template_key: string | null;
  /** live, paper or dry_run. */
  mode: string;
  tab: StrategyTab;
  state: StrategyState;
  state_text: string;
  needs_action: NeedsAction | null;
  /** Empty when flat. */
  holds_text: string;
  holdings: StrategyHolding[];
  pnl: StrategyPnl;
  nearest_exit: ExitRuleView | null;
  /** The ledger shows something the broker does not: a note for the journal, never an error. */
  incident?: { code: string; text: string } | null;
  next_run_text: string | null;
  outcome_text: string | null;
  last_event_text: string | null;
  /** The untranslated error, kept for the "details" fold. */
  raw_error: string | null;
  pending_approval: PendingApproval | null;
  /** Waiting requests the server would refuse to approve now, by request id, with the reason. */
  blocked_approvals?: Record<string, string>;
  /** approval_based or autonomous: the selected mode, never proof of an active permission. */
  authorization_mode?: string | null;
  /** Null when the strategy has no schedule. */
  schedule_enabled: boolean | null;
  archived_at: string | null;
  option_run_id: string | null;
  has_active_job: boolean;
};

export type StrategiesOverviewV2 = { strategies: StrategyRowV2[] };

export type ArchiveResult = { strategy_id: string; archived_at: string | null; schedule_enabled: boolean | null };

export type BulkAction = "archive" | "pause" | "resume";

export type BulkRowResult = {
  strategy_id: string;
  ok: boolean;
  status: number;
  code: string | null;
  message: string | null;
  archived_at: string | null;
  schedule_enabled: boolean | null;
};

export type BulkResult = { results: BulkRowResult[] };

/** The fields the builder lets the owner edit. Null switches the rule off. */
export type OptionExits = {
  index_lower: number | null;
  index_upper: number | null;
  premium_stop_pct: number | null;
  premium_target_pct: number | null;
  trailing_pct: { activate_pct: number; giveback_pct: number } | null;
  /** IST "HH:MM". */
  time_exit: string | null;
  max_loss_inr: number | null;
};

export type OptionExitsResponse = {
  strategy_id: string;
  run_id: string;
  evidence_digest: string;
  exits: OptionExits;
  rules: ExitRuleView[];
};

const BASE = "/api/strategies";

export function fetchStrategiesOverviewV2(signal?: AbortSignal) {
  return apiFetch<StrategiesOverviewV2>(`${BASE}/overview`, { signal });
}

export function archiveStrategy(strategyId: string) {
  return apiFetch<ArchiveResult>(`${BASE}/${encodeURIComponent(strategyId)}/archive`, { method: "POST" });
}

export function unarchiveStrategy(strategyId: string) {
  return apiFetch<ArchiveResult>(`${BASE}/${encodeURIComponent(strategyId)}/unarchive`, { method: "POST" });
}

export function bulkStrategies(action: BulkAction, strategyIds: string[]) {
  return apiFetch<BulkResult>(`${BASE}/bulk`, { method: "POST", json: { action, strategy_ids: strategyIds } });
}

const exitsPath = (strategyId: string, runId: string) =>
  `${BASE}/${encodeURIComponent(strategyId)}/option-runs/${encodeURIComponent(runId)}/exits`;

export function fetchOptionExits(strategyId: string, runId: string, signal?: AbortSignal) {
  return apiFetch<OptionExitsResponse>(exitsPath(strategyId, runId), { signal });
}

export function saveOptionExits(strategyId: string, runId: string, evidenceDigest: string, exits: OptionExits) {
  return apiFetch<OptionExitsResponse>(exitsPath(strategyId, runId), {
    method: "PUT",
    json: { evidence_digest: evidenceDigest, exits },
  });
}
