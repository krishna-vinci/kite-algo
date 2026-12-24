/** Shapes of `GET /api/market/*`, copied from backend/market (envelope.py and one module per endpoint). */

export type MarketSource = "kite" | "yfinance" | "biquote" | "zerodha" | "derived";

export type MarketEnvelope<T> = {
  data: T;
  /** ISO time the data was produced (UTC, "Z"). */
  as_of: string;
  source: MarketSource;
  stale: boolean;
  warnings: string[];
};

/** The two indices the page switches between. */
export type IndexKey = "NIFTY" | "BANKNIFTY";

export type IndexQuote = {
  symbol: string;
  ltp: number | null;
  prev_close: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  change: number | null;
  change_pct: number | null;
};

export type CandleInterval = "1m" | "5m" | "15m" | "1h" | "1D";

/** What the chart's range buttons offer: the intraday intervals, 1D, and daily candles for 1M and 1Y. */
export type ChartRange = CandleInterval | "1M" | "1Y";

export type MoversPeriod = "1D" | "1W" | "1M" | "1Y";

/** One bar. `t` is an ISO time with the IST offset. */
export type Candle = {
  t: string;
  o: number | null;
  h: number | null;
  l: number | null;
  c: number | null;
  v: number | null;
};

export type MoverStock = {
  symbol: string;
  sector: string;
  weight_pct: number | null;
  ltp: number | null;
  prev_close: number | null;
  change_pct: number | null;
  points: number | null;
};

export type MoverSector = { sector: string; weight_pct: number; points: number };

export type MoversData = {
  weight_basis?: string;
  index: string;
  index_ltp: number;
  index_prev_close: number;
  stocks: MoverStock[];
  sectors: MoverSector[];
  breadth: { advancers: number; decliners: number; unchanged: number };
  index_change_points: number;
  residual_points: number;
  /** Present from the period-aware backend; absent means 1D. */
  period?: MoversPeriod;
  /** ISO date the period starts from. */
  period_start?: string | null;
};

export type SigmaLevel = { lower: number; upper: number; lower_points: number; upper_points: number };
export type SigmaLevels = { "1sd": SigmaLevel; "2sd": SigmaLevel; "3sd": SigmaLevel };

export type SigmaWindow = {
  window: number;
  fixed: { method: string; sigma: number; levels: SigmaLevels };
  recent: { method: string; sigma: number | null; levels: SigmaLevels | null };
};

export type VolatilityData = {
  symbol: string;
  mode: "hist" | "iv";
  lookback_years: number;
  price: number;
  daily_std: number;
  today_return: number;
  today_z_score: number | null;
  sessions: number;
  windows: SigmaWindow[];
  histogram: { bin_centers: number[]; density: number[]; bin_width: number; unit: "percent" };
  normal_fit: { mean: number; std: number; pdf: number[] };
  fluctuation: {
    days: number;
    within_1pct_share: number;
    within_2pct_share: number;
    beyond_3sigma_share: number;
    beyond_3sigma_normal_share: number;
  };
  implied?: {
    expiry: string;
    days_to_expiry: number;
    atm_iv: number;
    iv_source: string;
    sigma_expiry: number;
    levels: SigmaLevels;
  };
};

/** Keyed by symbol, then by period ("1D", "1W", ..., "custom"). Percent values. */
export type ReturnsData = Record<string, Record<string, number | null>>;

export type OiEntry = { strike: number; type: "CE" | "PE"; oi: number; oi_change: number | null };

export type OptionsSnapshotData = {
  underlying: string;
  expiry: string;
  days_to_expiry: number;
  spot: number | null;
  atm_strike: number | null;
  straddle: number | null;
  expected_move_pct: number | null;
  pcr: number | null;
  max_pain: number | null;
  oi_buildup: OiEntry[];
  oi_change_basis: string;
};

export type GlobalQuote = {
  symbol: string;
  name: string;
  last: number | null;
  change: number | null;
  change_pct: number | null;
  as_of: string | null;
};

export type CalendarEvent = {
  id: string | number | null;
  /** A full ISO time when `time_exact`, otherwise a date (YYYY-MM-DD). */
  time: string | null;
  time_exact: boolean;
  period: string | null;
  country: string | null;
  currency: string | null;
  name: string | null;
  importance: "high" | "medium" | "low" | "none" | null;
  unit: string | null;
  multiplier: string | null;
  digits: number | null;
  actual: number | string | null;
  forecast: number | string | null;
  previous: number | string | null;
  revised_previous: number | string | null;
};

export type ZerodhaFeed = "india" | "bulletin" | "circulars" | "disclosures";
export type ZerodhaItem = {
  title: string;
  day: string;
  url: string;
  importance?: string;
  prev?: string;
  actual?: string;
  unit?: string;
};
