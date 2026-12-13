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
} from "@/features/market/api";
import type { CandleInterval, MarketEnvelope, MarketSource } from "@/features/market/types";
import { pollEvery } from "@/lib/owner/market";

export const marketKeys = {
  indices: (symbols: string[]) => ["market", "indices", symbols.join(",")] as const,
  candles: (symbol: string, interval: CandleInterval) => ["market", "candles", symbol, interval] as const,
  movers: (index: string) => ["market", "movers", index] as const,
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
  return toResult(
    useQuery({
      queryKey: marketKeys.indices(symbols),
      queryFn: ({ signal }) => fetchIndices(symbols, signal),
      refetchInterval: pollEvery(5_000, MINUTE),
      staleTime: 2_000,
      placeholderData: keepPreviousData,
    }),
  );
}

/** Candles on demand; the last bar refreshes every 5 s on intraday intervals while the market is open. */
export function useCandles(symbol: string, interval: CandleInterval) {
  const intraday = interval !== "1D";
  return toResult(
    useQuery({
      queryKey: marketKeys.candles(symbol, interval),
      queryFn: ({ signal }) => fetchCandles({ symbol, interval }, signal),
      refetchInterval: intraday ? pollEvery(5_000, 5 * MINUTE) : 5 * MINUTE,
      staleTime: 2_000,
    }),
  );
}

export function useMovers(index: string) {
  return toResult(
    useQuery({
      queryKey: marketKeys.movers(index),
      queryFn: ({ signal }) => fetchMovers(index, signal),
      refetchInterval: pollEvery(5_000, MINUTE),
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

export function useCalendar() {
  return toResult(
    useQuery({
      queryKey: marketKeys.calendar(),
      queryFn: ({ signal }) => fetchCalendar(signal),
      refetchInterval: 15 * MINUTE,
      staleTime: 5 * MINUTE,
    }),
  );
}
