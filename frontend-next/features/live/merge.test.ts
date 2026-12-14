import { describe, expect, it } from "vitest";

import type { MarketQuote } from "@/features/alerts/lib/market-stream";
import { liveIndexQuote } from "@/features/live/merge";
import type { IndexQuote } from "@/features/market/types";

const rest: IndexQuote = { symbol: "NIFTY 50", ltp: 25800, prev_close: 25700, open: 25710, high: 25850, low: 25690, change: 100, change_pct: 0.389 };
const tick = (price: number | null, over: Partial<MarketQuote> = {}): MarketQuote => ({
  instrument_key: "NSE:NIFTY 50", broker_token: 1, last_price: price, change_absolute: null, change_percent: null, ohlc: null,
  exchange_timestamp: null, received_at: null, server_time: null, age_ms: 1, session_state: "open", freshness: "LIVE", origin: "tick", ...over,
});

describe("index tile from a tick", () => {
  it("takes the price from the tick and the previous close from REST", () => {
    const merged = liveIndexQuote(rest, tick(25900))!;
    expect(merged.ltp).toBe(25900);
    expect(merged.change).toBe(200);
    expect(merged.change_pct).toBeCloseTo(0.778, 3);
    expect(merged.prev_close).toBe(25700);
  });

  it("stretches the day's range when the tick goes beyond it", () => {
    expect(liveIndexQuote(rest, tick(25900))!.high).toBe(25900);
    expect(liveIndexQuote(rest, tick(25600))!.low).toBe(25600);
    expect(liveIndexQuote(rest, tick(25780))!.high).toBe(25850);
  });

  it("falls back to the tick's own previous close, or its own change, when REST has none", () => {
    const bare = { ...rest, prev_close: null, change: null, change_pct: null };
    expect(liveIndexQuote(bare, tick(25900, { ohlc: { close: 25800 } }))!.change).toBe(100);
    expect(liveIndexQuote(bare, tick(25900, { change_absolute: 50, change_percent: 0.2 }))!.change_pct).toBe(0.2);
  });

  it("shows the REST row untouched when there is no tick", () => {
    expect(liveIndexQuote(rest, undefined)).toBe(rest);
    expect(liveIndexQuote(rest, tick(null))).toBe(rest);
    expect(liveIndexQuote(undefined, tick(25900))).toBeUndefined();
  });
});
