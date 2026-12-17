/**
 * Types for the platform-level live/paper control plane (`/api/platform/*`).
 * See the shared P2-UX API contract for the exact response shapes.
 */

export type PlatformLaneKey = "cnc" | "mis" | "futures" | "options";

export type PlatformLiveLanes = Record<PlatformLaneKey, boolean>;
export type AccountLossMode = "disabled" | "alert_only" | "automatic";

export type PlatformLiveSettings = {
  live_enabled: boolean;
  lanes: PlatformLiveLanes;
  lanes_source: "db" | "env";
  /** Absent on legacy servers. Unknown means the current policy is unreadable. */
  account_daily_loss_mode?: AccountLossMode | "unknown";
  account_daily_loss_cap_inr?: number | null;
  account: { scope: string; allowed: boolean };
  updated_at: string | null;
  updated_by: string | null;
};

export type PlatformLiveSettingsPayload = {
  expected_updated_at?: string | null;
  lanes: PlatformLiveLanes;
  /** Mode-cap changes on current servers supply both fields. */
  account_daily_loss_mode?: AccountLossMode;
  account_daily_loss_cap_inr?: number | null;
  reason: string;
};

export type OptionsSession = {
  underlying: string;
  running: boolean;
  always_on: boolean;
  last_used_age_s: number | null;
  updated_age_s: number | null;
  desired_tokens: number;
  cadence_sec: number;
  reasons?: string[];
};

export type OptionsSettings = {
  always_on: string[];
  available_underlyings: string[];
  cadence_sec: number;
  tick_driven: boolean;
  min_interval_sec: number;
  idle_stop_minutes: number;
  source: "db" | "default";
  updated_at: string | null;
  updated_by: string | null;
  sessions: OptionsSession[];
};

export type OptionsSettingsPayload = {
  always_on: string[];
  cadence_sec: number;
  tick_driven: boolean;
  min_interval_sec: number;
  idle_stop_minutes: number;
  reason: string;
};

export type PlatformComponentState = "ok" | "stale" | "down" | "unknown" | "connected" | "expired" | string;

export type PlatformStatus = {
  mode: "live" | "paper";
  broker: { state: PlatformComponentState; detail: string | null };
  market_data: { state: PlatformComponentState; last_tick_age_s: number | null };
  strategy_runner: { state: PlatformComponentState; last_seen_age_s: number | null };
  live: { enabled: boolean; lanes_open: string[] };
  risk?: { day_pnl_inr: number | null; cap_inr: number | null; cap_reached: boolean };
};
export type ReadinessCheck = {
  status: string;
  age_s: number | null;
  detail: string;
  gates_entries: boolean;
};

export type TradingReadiness = {
  entry_open: boolean;
  checked_at?: string;
  failing?: string[];
  checks?: Record<string, ReadinessCheck>;
};

export type SafetyPosition = {
  symbol: string;
  exchange: string;
  product: string;
  quantity_left: number | null;
};

export type AccountCloseOrder = {
  order_id: string;
  transaction_type: string | null;
  order_type: string | null;
  pending_quantity: number | null;
};

export type AccountClosePreviewRow = {
  tradingsymbol: string;
  exchange: string;
  product: string;
  quantity_at_start: number;
  phase: number;
  state: string;
  code: string;
  orders: AccountCloseOrder[];
};

export type AccountCloseGtt = {
  id: number | string;
  status: string;
  condition?: { tradingsymbol?: string };
};

export type AccountClosePreview = {
  confirm_token: string;
  rows: AccountClosePreviewRow[];
  gtts: AccountCloseGtt[];
  gtt_warning: string;
};

export type AccountCloseAccepted = {
  operation_id: string;
  state: string;
};

export type AccountCloseGttAction = { id: number | string; symbol: string | null; reason: string };

export type AccountCloseStatus = AccountCloseAccepted & {
  complete: boolean;
  rows: (SafetyPosition & {
    quantity_at_start: number;
    state: string;
    reason: string;
    reason_code: string | null;
  })[];
  reason: string | null;
  gtt_warning: string;
  gtts_cancelled?: AccountCloseGttAction[];
  gtts_kept?: AccountCloseGttAction[];
  gtts_failed?: AccountCloseGttAction[];
};

export type KillSwitchJob = {
  strategy_id: string;
  job_id?: string | null;
  outcome?: string;
  state?: string;
};

export type KillSwitchStatus = {
  operation_id: string;
  status: string;
  live_state?: string;
  jobs?: KillSwitchJob[];
  waiting_on_jobs?: KillSwitchJob[];
  lanes_closed?: Record<string, boolean> | null;
  account_close: (Partial<AccountCloseStatus> & {
    error?: string;
    remaining?: {
      positions: SafetyPosition[];
      orders: { symbol: string; order_id: string }[];
      unsettled: boolean;
    };
  }) | null;
  strategies: { execution_environment: string; status: string }[];
};

export type WriteClaim = {
  claim_id: string;
  tradingsymbol: string;
  product: string;
  exchange: string;
  side: "BUY" | "SELL";
  quantity: number;
  age_seconds: number;
  state: string;
  reconcile_reason: string | null;
};

export type WriteClaimResolution = {
  outcome: "never_created" | "accepted_children_only";
  reason: string;
  evidence: string;
};
