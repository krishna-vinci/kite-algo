"use client";

import { CandleChart, type CandleChartProps } from "@/features/market/components/candle-chart";
import { useLiveQuote } from "@/features/live/hooks";
import { mergeTickBar } from "@/features/market/lib/candles";
import type { ChartRange } from "@/features/market/types";

/** The chart with its last candle following the live price. Only this component re-renders on a tick. */
export function LiveCandleChart({ liveKey, range, ...chart }: CandleChartProps & { liveKey: string; range: ChartRange }) {
  const quote = useLiveQuote(liveKey);
  const last = chart.bars.at(-1) ?? null;
  const tick = quote ? mergeTickBar(last, { price: quote.last_price, at: quote.exchange_timestamp ?? quote.received_at }, range) : null;
  return <CandleChart {...chart} tick={tick} />;
}
