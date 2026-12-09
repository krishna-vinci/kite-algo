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
