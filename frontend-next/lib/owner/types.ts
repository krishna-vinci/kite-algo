/** Read-only documents behind Home, Portfolio and Strategies (`/api/platform/*`). */

export type StrategyShare = { strategy_id: string; name: string; quantity: number };

export type PortfolioHolding = {
  symbol: string;
  exchange: string;
  quantity: number;
  unsettled_quantity: number;
  average_price: number;
  last_price: number;
  value: number;
  pnl: number;
  day_change: number;
  day_change_percent: number;
  strategies: StrategyShare[];
};

export type PortfolioPosition = {
  symbol: string;
  exchange: string;
  product: string;
  quantity: number;
  average_price: number;
  last_price: number;
  pnl: number;
  /** Kite m2m for the day. Absent from older backends. */
  day_pnl?: number | null;
  bought_today: number;
  sold_today: number;
  strategies: StrategyShare[];
};

export type PortfolioOrder = {
  order_id: string;
  placed_at: string | null;
  symbol: string;
  exchange: string;
  product: string;
  side: "BUY" | "SELL" | string;
  order_type: string;
  quantity: number;
  filled_quantity: number;
  average_price: number;
  price: number;
  trigger_price: number;
  status: string;
  message: string | null;
  strategy: { strategy_id: string; name: string } | null;
};

export type FundHolding = {
  tradingsymbol: string;
  fund: string | null;
  folio: string | null;
  quantity: number;
  average_price: number;
  last_price: number;
  value: number;
  pnl: number;
};

export type FundSip = {
  sip_id: string;
  fund: string | null;
  tradingsymbol: string;
  status: string | null;
  instalment_amount: number | null;
  frequency: string | null;
  next_instalment: string | null;
};

export type FundOrder = {
  order_id: string;
  fund: string | null;
  tradingsymbol: string;
  transaction_type: string | null;
  status: string | null;
  status_message: string | null;
  amount: number | null;
  quantity: number | null;
};

export type MutualFunds = {
  /** False when Kite has not answered. The lists are then unknown, not empty. */
  available: boolean;
  stale: boolean;
  as_of: string | null;
  holdings: FundHolding[];
  sips: FundSip[];
  orders: FundOrder[];
};

export type Portfolio = {
  as_of: string;
  /** True when Kite did not answer and this is the last good copy. */
  stale: boolean;
  funds: { available: number; opening: number; collateral: number; used: number };
  holdings: PortfolioHolding[];
  mutual_funds: MutualFunds;
  positions: PortfolioPosition[];
  orders: PortfolioOrder[];
};

export type StrategyRun = {
  job_id: string;
  strategy_id: string;
  status: string;
  execution_mode: string;
  scheduled: boolean;
  replacement_blocked: boolean;
  started_at: string | null;
  finished_at: string | null;
  last_line: string | null;
};

export type StrategyOverview = {
  holdings_updating?: boolean;
  strategy_id: string;
  name: string;
  description: string | null;
  enabled: boolean;
  mode: string;
  approval: string;
  created_at: string | null;
  last_run: StrategyRun | null;
  last_request: { status: string; refusal_code: string | null; at: string | null; job_id: string | null } | null;
  awaiting_approval: number;
  unresolved: number;
  option_runs_needing_owner: number;
  schedule: {
    enabled: boolean;
    paused: boolean;
    kind: string;
    at_time: string;
    window_end?: string | null;
    interval_minutes?: number | null;
    next_run_at: string | null;
    last_occurrence: { due_at: string | null; status: string; skip_reason: string | null } | null;
  } | null;
  holding: {
    symbol: string;
    exchange: string;
    product: string;
    quantity: number;
    average_price: number | null;
    /** Set when the app could not match this holding to a known instrument. */
    problem?: string | null;
  }[];
  fills: number | null;
  realized_pnl: number | null;
};

export type StrategiesOverview = {
  strategies: StrategyOverview[];
  recent_runs: (StrategyRun & { strategy_name: string })[];
};

export type StrategyTrade = {
  order_id: string;
  at: string | null;
  symbol: string | null;
  exchange: string | null;
  product: string;
  side: "BUY" | "SELL";
  quantity: number;
  price: number;
};

/** A holding that grew without a trade: probably a split or bonus (`/api/platform/corporate-actions`). */
export type ShareChange = {
  id: string;
  strategy_id: string;
  tradingsymbol: string;
  before: { quantity: number; average_price: number };
  after: { quantity: number; average_price: number };
  /** New shares for old shares, such as "10:1". */
  proposed_ratio: string;
};

/** What keeping intraday shares overnight would take (`owner-actions/conversion`). */
export type KeepPreview = {
  quantity_available: number;
  extra_cash_inr: number;
  stop_quantity_remaining: number;
  can_convert: boolean;
  refusal_code: string | null;
};

export type KeepResult = KeepPreview & {
  id: string;
  status: "converted" | "refused" | "unknown" | "sending";
  reason: string | null;
  tradingsymbol: string;
  quantity: number;
};
