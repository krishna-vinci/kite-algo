import type { OptionChainRow, OptionContractView } from "@/lib/options/types";

export type ColumnSet = "basic" | "greeks" | "oi";
export type ColumnKey = "oi" | "oi_change" | "volume" | "iv" | "ltp" | "delta" | "gamma" | "theta" | "vega";
export type Side = "ce" | "pe";

export const COLUMN_SETS: ColumnSet[] = ["basic", "greeks", "oi"];

/** Columns for the calls side, outermost first, ending with the price next to the strike. Puts mirror it. */
export const CALL_COLUMNS: Record<ColumnSet, ColumnKey[]> = {
  basic: ["oi", "oi_change", "volume", "iv", "delta", "ltp"],
  greeks: ["iv", "delta", "gamma", "theta", "vega", "ltp"],
  oi: ["oi", "oi_change", "volume", "ltp"],
};

/** On a phone: price, open interest, its change and volatility only. */
export const PHONE_CALL_COLUMNS: ColumnKey[] = ["iv", "oi_change", "oi", "ltp"];

export function columnsFor(set: ColumnSet, side: Side, phone: boolean): ColumnKey[] {
  const calls = phone ? PHONE_CALL_COLUMNS : CALL_COLUMNS[set];
  return side === "ce" ? calls : [...calls].reverse();
}

export function parseColumnSet(value: string | null | undefined): ColumnSet {
  return COLUMN_SETS.find((set) => set === value) ?? "basic";
}

export const WINDOWS = [5, 10, 15, 20, 30, 40] as const;
export const DEFAULT_WINDOW = 10;
export const MAX_WINDOW = 40;

/** Height of one chain row, and what sits above the rows (panel title row and the two header lines). */
export const CHAIN_ROW_PX = 25.5;
export const CHAIN_OVERHEAD_PX = 130;

/**
 * The largest strike window (strikes either side of the nearest one) whose rows fit in a chain panel of
 * `panelHeight` px without scrolling. Never below the default of 10, never above the server's 40.
 */
export function fitWindow(panelHeight: number | null | undefined): number {
  if (!panelHeight || !Number.isFinite(panelHeight)) return DEFAULT_WINDOW;
  const rows = Math.floor((panelHeight - CHAIN_OVERHEAD_PX) / CHAIN_ROW_PX);
  return Math.min(MAX_WINDOW, Math.max(DEFAULT_WINDOW, Math.floor((rows - 1) / 2)));
}

export function parseWindow(value: string | null | undefined): number {
  const n = Number(value);
  if (!Number.isFinite(n) || n < 1) return DEFAULT_WINDOW;
  return Math.min(Math.round(n), MAX_WINDOW);
}

export const UNDERLYING_LABELS: Record<string, string> = {
  NIFTY: "NIFTY",
  BANKNIFTY: "BANK NIFTY",
  FINNIFTY: "FINNIFTY",
  SENSEX: "SENSEX",
};

export function parseUnderlying(value: string | null | undefined): keyof typeof UNDERLYING_LABELS {
  const text = String(value ?? "").toUpperCase().replace(/[\s_-]/g, "");
  if (text === "BANKNIFTY" || text === "NIFTYBANK") return "BANKNIFTY";
  return text === "FINNIFTY" || text === "SENSEX" ? text : "NIFTY";
}

/** The strike nearest to the price, from the rows when the server did not name one. */
export function atmStrikeOf(rows: OptionChainRow[], spot: number | null, named: number | null | undefined): number | null {
  if (named != null) return named;
  if (spot == null) return null;
  let best: number | null = null;
  for (const row of rows) {
    if (row.strike == null) continue;
    if (best == null || Math.abs(row.strike - spot) < Math.abs(best - spot)) best = row.strike;
  }
  return best;
}

/**
 * Index of the row the spot line is drawn after: the last strike at or below the price.
 * Null when the price is outside the shown strikes (no line), or unknown.
 */
export function spotLineAfter(strikes: (number | null)[], spot: number | null): number | null {
  if (spot == null) return null;
  let found: number | null = null;
  for (let i = 0; i < strikes.length - 1; i++) {
    const here = strikes[i];
    const next = strikes[i + 1];
    if (here != null && next != null && here <= spot && spot < next) found = i;
  }
  return found;
}

/** A call is in the money below the price, a put above it. */
export function inTheMoney(side: Side, strike: number | null, spot: number | null): boolean {
  if (strike == null || spot == null) return false;
  return side === "ce" ? strike < spot : strike > spot;
}

/** The biggest open interest on either side, for scaling the in-cell bars. */
export function maxOpenInterest(rows: OptionChainRow[]): number {
  return Math.max(0, ...rows.flatMap((row) => [row.ce?.oi ?? 0, row.pe?.oi ?? 0]));
}

export function contractOf(row: OptionChainRow, side: Side): OptionContractView | null {
  return row[side];
}

/** ATM straddle: call and put last prices at the nearest strike. Null unless both exist. */
export function straddleOf(rows: OptionChainRow[], atm: number | null): number | null {
  const row = rows.find((r) => r.strike != null && atm != null && Math.abs(r.strike - atm) < 1e-6);
  const ce = row?.ce?.ltp;
  const pe = row?.pe?.ltp;
  return ce != null && pe != null ? ce + pe : null;
}

/** ATM implied volatility as a decimal: the mean of the call and the put at the nearest strike. */
export function atmIvOf(rows: OptionChainRow[], atm: number | null): number | null {
  const row = rows.find((r) => r.strike != null && atm != null && Math.abs(r.strike - atm) < 1e-6);
  const own = (c: OptionContractView | null | undefined) => (c?.iv != null && c.iv_source !== "expiry_fallback" ? c.iv : null);
  const values = [own(row?.ce), own(row?.pe)].filter((v): v is number => v != null);
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
}

/** Calendar days from today (IST) to an expiry date. */
export function daysLeft(expiry: string, now: Date): number {
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(now);
  return Math.round((Date.parse(`${expiry}T00:00:00Z`) - Date.parse(`${today}T00:00:00Z`)) / 86_400_000);
}

/** Milliseconds until 15:30 IST on the expiry day (never negative). */
export function msToExpiry(expiry: string, now: Date): number {
  return Math.max(0, Date.parse(`${expiry}T15:30:00+05:30`) - now.getTime());
}

/** "2d 3h", "5h 12m", "42m", "Expired". */
export function timeToExpiry(ms: number): string {
  if (ms <= 0) return "Expired";
  const minutes = Math.floor(ms / 60_000);
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  return hours > 0 ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
}
