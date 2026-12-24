"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import {
  fetchCalendar,
  fetchCandles,
  fetchGlobal,
  fetchIndices,
  fetchMovers,
  fetchOptionsSnapshot,
  fetchReturns,
  fetchVolatility,
  fetchZerodha,
} from "@/features/market/api";
import type { ChartRange, MarketEnvelope, MarketSource, MoversPeriod, ZerodhaFeed } from "@/features/market/types";
import { indexKey } from "@/features/live/keys";
import { useLiveOk } from "@/features/live/hooks";
import { rangeRequest } from "@/features/market/lib/candles";
import { pollEvery } from "@/lib/owner/market";

export const marketKeys = {
  indices: (symbols: string[]) => ["market", "indices", symbols.join(",")] as const,
  candles: (symbol: string, range: ChartRange) => ["market", "candles", symbol, range] as const,
  movers: (index: string, period: MoversPeriod) => ["market", "movers", index, period] as const,
  volatility: (symbol: string, mode: string, windows: string) => ["market", "volatility", symbol, mode, windows] as const,
  returns: (symbols: string[]) => ["market", "returns", symbols.join(",")] as const,
  options: (underlying: string) => ["market", "options", underlying] as const,
  global: () => ["market", "global"] as const,
  calendar: () => ["market", "calendar"] as const,
};

/** What every market hook hands to a panel: the value and how fresh it is. */
export type MarketResult<T> = {
  data: T | undefined;
  asOf: string | undefined;
  source: MarketSource | undefined;
  stale: boolean;
  warnings: string[];
  error: Error | null;
  isLoading: boolean;
  isFetching: boolean;
  refetch: () => void;
};

const NO_WARNINGS: string[] = [];

function toResult<T>(query: {
  data: MarketEnvelope<T> | undefined;
  error: Error | null;
  isLoading: boolean;
  isFetching: boolean;
  refetch: () => unknown;
}): MarketResult<T> {
  return {
    data: query.data?.data,
    asOf: query.data?.as_of,
    source: query.data?.source,
    stale: query.data?.stale ?? false,
    warnings: query.data?.warnings ?? NO_WARNINGS,
    error: query.error,
    isLoading: query.isLoading,
    isFetching: query.isFetching,
    refetch: () => void query.refetch(),
  };
}

const MINUTE = 60_000;

/** 5 s while the market is open, a minute otherwise. */
export function useIndices(symbols: string[]) {
  const live = useLiveOk(symbols.map(indexKey));
  return toResult(
    useQuery({
      queryKey: marketKeys.indices(symbols),
      queryFn: ({ signal }) => fetchIndices(symbols, signal),
      // Ticks carry the price while they flow; REST then only refreshes the previous close and the day's range.
      refetchInterval: live ? 30_000 : pollEvery(5_000, MINUTE),
      staleTime: 2_000,
      placeholderData: keepPreviousData,
    }),
  );
}

/** Candles on demand; the last bar refreshes every 5 s on intraday intervals while the market is open. */
export function useCandles(symbol: string, range: ChartRange, minPollMs = 0) {
  const intraday = range !== "1D" && range !== "1M" && range !== "1Y";
  const live = useLiveOk([symbol.includes(":") ? symbol : indexKey(symbol)]);
  return toResult(
    useQuery({
      queryKey: marketKeys.candles(symbol, range),
      queryFn: ({ signal }) => fetchCandles({ symbol, ...rangeRequest(range, new Date()) }, signal),
      // An empty symbol waits (the straddle panel before it knows its contracts).
      enabled: symbol !== "",
      refetchInterval: () => {
        const base = intraday ? (live ? MINUTE : pollEvery(5_000, 5 * MINUTE)) : 5 * MINUTE;
        const ms = typeof base === "number" ? base : base();
        return typeof ms === "number" ? Math.max(minPollMs, ms) : ms;
      },
      staleTime: 2_000,
    }),
  );
}

/** Today's moves poll every 5 s while the market is open; longer periods change slowly, so every minute. */
export function useMovers(index: string, period: MoversPeriod = "1D") {
  const live = useLiveOk([indexKey(index)]);
  return toResult(
    useQuery({
      queryKey: marketKeys.movers(index, period),
      queryFn: ({ signal }) => fetchMovers(index, period, signal),
      // The baseline (weights, previous closes) refreshes every minute while ticks move the tiles in between.
      refetchInterval: period === "1D" && !live ? pollEvery(5_000, MINUTE) : MINUTE,
      placeholderData: keepPreviousData,
      staleTime: 2_000,
    }),
  );
}

export function useVolatility(symbol: string, mode: "hist" | "iv", windows: number[]) {
  const key = windows.join(",");
  return toResult(
    useQuery({
      queryKey: marketKeys.volatility(symbol, mode, key),
      queryFn: ({ signal }) => fetchVolatility({ symbol, mode, windows }, signal),
      refetchInterval: MINUTE,
      placeholderData: keepPreviousData,
    }),
  );
}

export function useReturns(symbols: string[]) {
  return toResult(
    useQuery({
      queryKey: marketKeys.returns(symbols),
      queryFn: ({ signal }) => fetchReturns(symbols, signal),
      refetchInterval: MINUTE,
    }),
  );
}

export function useOptionsSnapshot(underlying: string) {
  return toResult(
    useQuery({
      queryKey: marketKeys.options(underlying),
      queryFn: ({ signal }) => fetchOptionsSnapshot(underlying, signal),
      refetchInterval: pollEvery(10_000, 2 * MINUTE),
      staleTime: 5_000,
    }),
  );
}

export function useGlobalMarkets() {
  return toResult(
    useQuery({
      queryKey: marketKeys.global(),
      queryFn: ({ signal }) => fetchGlobal(signal),
      refetchInterval: 2 * MINUTE,
    }),
  );
}

export function useCalendar(enabled = true) {
  return toResult(
    useQuery({
      queryKey: marketKeys.calendar(),
      enabled,
      queryFn: ({ signal }) => fetchCalendar(signal),
      refetchInterval: 15 * MINUTE,
      staleTime: 5 * MINUTE,
    }),
  );
}

export function useZerodha(feed: ZerodhaFeed | null) {
  return toResult(
    useQuery({
      queryKey: ["market", "zerodha", feed],
      queryFn: ({ signal }) => fetchZerodha(feed!, signal),
      enabled: feed !== null,
      staleTime: 15 * MINUTE,
      retry: false,
    }),
  );
}
