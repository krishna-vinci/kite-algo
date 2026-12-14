import type { MarketQuote } from "@/features/alerts/lib/market-stream";
import type { IndexQuote } from "@/features/market/types";

/**
 * An index tile from the REST baseline and the newest tick. The baseline brings the previous close
 * (and the day's open, high and low); the tick brings the price. Without a tick the baseline is shown as is.
 */
export function liveIndexQuote(rest: IndexQuote | undefined, live: MarketQuote | undefined): IndexQuote | undefined {
  if (!rest || !live || live.last_price == null) return rest;
  const prev = rest.prev_close ?? live.ohlc?.close ?? null;
  const ltp = live.last_price;
  const change = prev ? ltp - prev : (live.change_absolute ?? null);
  return {
    ...rest,
    ltp,
    prev_close: prev,
    change,
    change_pct: change != null && prev ? (change / prev) * 100 : (live.change_percent ?? null),
    high: rest.high != null ? Math.max(rest.high, ltp) : rest.high,
    low: rest.low != null ? Math.min(rest.low, ltp) : rest.low,
  };
}
