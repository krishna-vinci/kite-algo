/**
 * Types for the market-data option-chain endpoints (`/api/options/*`,
 * `backend/options/api/market_router.py` → `OptionsMarketService`).
 */

export type OptionUnderlying = "NIFTY" | "BANKNIFTY" | "FINNIFTY" | "SENSEX";

export const OPTION_UNDERLYINGS: OptionUnderlying[] = ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"];

export type OptionContractView = {
  token: number | string | null;
  tsym: string | null;
  lot_size: number | null;
  ltp: number | null;
  iv: number | null;
  /** "expiry_fallback" when the strike had no value of its own. */
  iv_source?: string | null;
  oi: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  rho: number | null;
  updated_at: string | null;
  /** Added by the chain with day statistics; all optional until every backend serves them. */
  oi_change?: number | null;
  volume?: number | null;
  prev_close?: number | null;
  change?: number | null;
  change_pct?: number | null;
  bid?: number | null;
  ask?: number | null;
  bid_qty?: number | null;
  ask_qty?: number | null;
};

export type OptionChainRow = {
  strike: number | null;
  ce: OptionContractView | null;
  pe: OptionContractView | null;
};

export type OptionSession = {
  underlying: string;
  expiries: string[];
  spot_ltp: number | null;
  updated_at: string | null;
  resource_error?: unknown;
};

export type OptionExpiries = {
  underlying: string;
  expiries: string[];
  spot_ltp: number | null;
  updated_at: string | null;
};

export type OptionChain = {
  underlying: string;
  expiry: string;
  spot_ltp: number | null;
  atm_strike: number | null;
  strikes: number[];
  chain: OptionChainRow[];
  updated_at: string | null;
  resource_error?: unknown;
  window?: number | null;
  stale?: boolean;
  warnings?: string[];
  /** "since_first_seen_today": OI change counts from the first sample the app saw today. */
  oi_change_basis?: string | null;
};

/** `GET .../analytics/oi-profile`: open interest per strike and the levels read from it. */
export type OiProfileStrike = {
  strike: number;
  ce_oi: number | null;
  pe_oi: number | null;
  ce_oi_change?: number | null;
  pe_oi_change?: number | null;
};

/** A wall is a strike, or a strike with its open interest. */
export type OiWall = number | { strike: number; oi?: number | null } | null;

export type OiProfile = {
  underlying?: string;
  expiry?: string;
  atm_strike?: number | null;
  window?: number | null;
  strikes: OiProfileStrike[];
  spot?: number | null;
  max_pain?: number | null;
  call_wall?: OiWall;
  put_wall?: OiWall;
  pcr_oi?: number | null;
  pcr_oi_change?: number | null;
  stale?: boolean;
  warnings?: string[];
};

/** `GET .../analytics/iv-smile`: implied volatility by strike, one block per expiry. */
export type IvSmilePoint = { strike: number; ce_iv?: number | null; pe_iv?: number | null };
export type IvSmile = {
  expiry: string;
  atm_strike: number | null;
  atm_iv: number | null;
  available?: boolean;
  strikes: IvSmilePoint[];
};
/** The whole response: IVs are decimals (0.14 is 14%). */
export type IvSmileResponse = {
  underlying?: string;
  iv_unit?: string;
  stale?: boolean;
  warnings?: string[];
  expiries: IvSmile[];
};

export type OptionAnalyticValue = {
  underlying: string;
  expiry: string;
  value: number | null;
  updated_at: string | null;
};

export type StartOptionSessionsPayload = {
  replace?: boolean;
  items: Array<{ underlying: string; window?: number; cadence_sec?: number }>;
};

export type StartOptionSessionsResponse = {
  status: string;
  watchlist: string[];
};

/** `POST /api/options/ready-made/preview` (`backend/options/strategy/ready_made.py`). */
/** One leg the builder sends instead of letting the server pick strikes. */
export type ReadyMadeLeg = {
  option_type: "CE" | "PE";
  strike: number;
  side: "BUY" | "SELL";
  lots: number;
  /** YYYY-MM-DD. */
  expiry: string;
};

/**
 * The exit rules the owner can set. A strategy exits as a whole: every percent is of the entry net premium of all legs.
 * Index levels are index prices. Every key is optional on the way in; `null` means "off".
 */
export type ExitRules = {
  index_lower?: number | null;
  index_upper?: number | null;
  premium_stop_pct?: number | null;
  premium_target_pct?: number | null;
  /** Once the gain reaches `activate_pct`, close when it gives back `giveback_pct` from its best. */
  trailing_pct?: { activate_pct: number; giveback_pct: number } | null;
  /** "HH:MM" exchange time, or null to hold overnight. */
  time_exit?: string | null;
  /** Hard cap on loss in rupees; null is off. */
  max_loss_inr?: number | null;
};

export type TradeTag = "plan" | "intuition";

export type ReadyMadeParams = {
  structure: string;
  underlying: OptionUnderlying;
  expiry: string;
  distance_strikes?: number;
  wing_width?: number;
  lots: number;
  stop_inr?: number;
  target_inr?: number;
  legs?: ReadyMadeLeg[];
  exits?: ExitRules;
  tag?: TradeTag;
};

/** `neutral_short_premium` is the older name for `neutral`. */
export type StrategyFamily = "directional" | "neutral" | "neutral_short_premium" | "long_vol";

/** One rule the server compiled, with where the market is against it right now. */
export type PreviewRule = {
  key: string;
  label: string;
  threshold: number;
  metric?: string;
  role?: string;
  operator?: string;
  /** "index", "pct", "time" or "inr". */
  unit?: string;
  /** What the rule is worth in rupees when it fires, from the entry premium. Null when it cannot be worked out. */
  inr_at_trigger?: number | null;
  /** How far the live value is from the rule, in the rule's own unit. Null when it cannot be read. */
  distance_now?: number | null;
};

export type ReadyMadePreview = {
  expiry: string;
  spot: number;
  updated_at: string;
  legs: {
    symbol: string;
    strike: number;
    option_type: "CE" | "PE";
    side: "BUY" | "SELL";
    quantity: number;
    price: number;
  }[];
  net_premium: { type: "credit" | "debit" | "even"; amount_inr: number };
  net_greeks: { delta: number; gamma: number; theta: number; vega: number };
  /** Null when there is no limit. */
  max_loss_inr: number | null;
  max_profit_inr: number | null;
  breakevens: number[];
  rules: PreviewRule[];
  warnings: string[];
  risk_policy: Record<string, unknown>;
  family?: StrategyFamily;
  /** "bullish", "bearish", "neutral", or "long_volatility". */
  bias?: string | null;
  /** What the server would use for each exit when the owner sets none. */
  defaults?: ExitRules;
  margin?: { required_inr: number; available_inr: number | null; source: string } | null;
  /** Probability of profit at expiry, 0 to 1 (or a percent: see `popPercent`). */
  pop?: number | null;
};
