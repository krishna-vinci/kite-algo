"use client";

import { useMemo } from "react";

import { useInstrumentLimit, useLiveQuotes } from "@/features/live/hooks";
import { indexKey, pageBudget, stockKey } from "@/features/live/keys";
import { heaviest, recomputeMovers } from "@/features/market/lib/movers";
import type { MoversData, MoversPeriod } from "@/features/market/types";

/**
 * Today's movers with live prices on top of the REST baseline. The heaviest constituents that fit the
 * server's instrument cap (after the index strip's share) stream; the rest keep their baseline values,
 * which the page refreshes every minute. Only the 1D view is live.
 */
export function useLiveMovers(data: MoversData | undefined, period: MoversPeriod, indexName: string): MoversData | undefined {
  const limit = useInstrumentLimit();
  const enabled = period === "1D" && data != null;
  const symbols = useMemo(() => (data ? heaviest(data.stocks, pageBudget(limit)).map((s) => s.symbol) : []), [data, limit]);
  const keys = useMemo(() => [indexKey(indexName), ...symbols.map(stockKey)], [indexName, symbols]);
  const quotes = useLiveQuotes(keys, enabled);

  return useMemo(() => {
    if (!data || !enabled || quotes.size === 0) return data;
    const prices = new Map<string, number>();
    for (const symbol of symbols) {
      const price = quotes.get(stockKey(symbol))?.last_price;
      if (price != null) prices.set(symbol, price);
    }
    return recomputeMovers(data, prices, quotes.get(indexKey(indexName))?.last_price ?? null);
  }, [data, enabled, quotes, symbols, indexName]);
}
