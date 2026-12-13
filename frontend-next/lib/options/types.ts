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
export type ReadyMadeParams = {
  structure: string;
  underlying: OptionUnderlying;
  expiry: string;
  distance_strikes?: number;
  wing_width?: number;
  lots: number;
  stop_inr?: number;
  target_inr?: number;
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
  rules: { key: string; label: string; threshold: number }[];
  warnings: string[];
  risk_policy: Record<string, unknown>;
};
