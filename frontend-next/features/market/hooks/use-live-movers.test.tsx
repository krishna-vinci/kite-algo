import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLiveQuotes } from "@/features/live/hooks";
import { useLiveMovers } from "@/features/market/hooks/use-live-movers";
import type { MoversData, MoversPeriod } from "@/features/market/types";

vi.mock("@/features/live/hooks", () => ({ useInstrumentLimit: () => 25, useLiveQuotes: vi.fn() }));

// Ticks for both indices and one shared stock, handed over even when the hook asks for none.
const QUOTES = new Map([
  ["NSE:NIFTY 50", { last_price: 25200 }],
  ["NSE:NIFTY BANK", { last_price: 53400 }],
  ["NSE:HDFCBANK", { last_price: 1030 }],
]);

const movers = (over: Partial<MoversData> = {}): MoversData => ({
  index: "NIFTY 50", index_ltp: 25100, index_prev_close: 25000, index_change_points: 100, residual_points: 75, period: "1D",
  stocks: [{ symbol: "HDFCBANK", sector: "Banks", weight_pct: 10, ltp: 1010, prev_close: 1000, change_pct: 1, points: 25 }],
  sectors: [], breadth: { advancers: 1, decliners: 0, unchanged: 0 }, ...over,
});

type Props = { data: MoversData | undefined; period: MoversPeriod; indexName: string };
const run = (initialProps: Props) => renderHook(({ data, period, indexName }: Props) => useLiveMovers(data, period, indexName), { initialProps });
const lastEnabled = () => vi.mocked(useLiveQuotes).mock.lastCall?.[1];

describe("useLiveMovers", () => {
  beforeEach(() => {
    vi.mocked(useLiveQuotes).mockReset().mockReturnValue(QUOTES as never);
  });

  it.each([["1D" as const], [undefined]])("applies ticks to today's own data (period sent as %s)", (period) => {
    const { result } = run({ data: movers({ period }), period: "1D", indexName: "NIFTY 50" });
    expect(lastEnabled()).toBe(true);
    expect(result.current?.stocks[0].points).toBeCloseTo(75);
    expect(result.current?.index_change_points).toBe(200);
    expect(result.current?.residual_points).toBeCloseTo(125);
  });

  it("leaves the previous index untouched until the new one loads, then goes live", () => {
    const nifty = movers();
    const { result, rerender } = run({ data: nifty, period: "1D", indexName: "NIFTY BANK" });
    expect(lastEnabled()).toBe(false);
    expect(result.current).toBe(nifty); // not 53,400 minus NIFTY's close

    rerender({ data: movers({ index: "NIFTY BANK", index_prev_close: 53000 }), period: "1D", indexName: "NIFTY BANK" });
    expect(lastEnabled()).toBe(true);
    expect(result.current?.index_change_points).toBe(400);
  });

  it("leaves a longer period untouched while today loads", () => {
    const week = movers({ period: "1W" });
    const { result } = run({ data: week, period: "1D", indexName: "NIFTY 50" });
    expect(lastEnabled()).toBe(false);
    expect(result.current).toBe(week);
  });

  it("stays off for longer periods and before any data", () => {
    const week = movers({ period: "1W" });
    expect(run({ data: week, period: "1W", indexName: "NIFTY 50" }).result.current).toBe(week);
    expect(lastEnabled()).toBe(false);
    expect(run({ data: undefined, period: "1D", indexName: "NIFTY 50" }).result.current).toBeUndefined();
    expect(lastEnabled()).toBe(false);
  });
});
