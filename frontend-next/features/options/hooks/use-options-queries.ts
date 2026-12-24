"use client";

import { useMemo } from "react";

import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";

import type { ReadyMadeParams } from "@/lib/options/types";
import { pollEvery } from "@/lib/owner/market";
import { optionsKeys } from "@/features/options/hooks/keys";
import {
  fetchOptionChain,
  fetchOptionExpiries,
  fetchOptionIvSmile,
  fetchOptionOiProfile,
  fetchOptionMaxPain,
  fetchOptionPcr,
  fetchReadyMadeStructures,
  previewReadyMade,
  fetchOptionSession,
  startOptionSessions,
} from "@/lib/options/api";

const CHAIN_POLL_MS = pollEvery(5_000, 60_000);
/** Put/call ratio and max pain move slowly next to the chain itself. */
const SUMMARY_POLL_MS = pollEvery(15_000, 60_000);

/** `null` data means no active session yet — the page starts one. */
export function useOptionSession(underlying: string) {
  return useQuery({
    queryKey: optionsKeys.session(underlying),
    queryFn: () => fetchOptionSession(underlying),
    enabled: Boolean(underlying),
  });
}

export function useOptionExpiries(underlying: string, enabled: boolean) {
  return useQuery({
    queryKey: optionsKeys.expiries(underlying),
    queryFn: () => fetchOptionExpiries(underlying),
    enabled: enabled && Boolean(underlying),
  });
}

export function useStartOptionSession(underlying: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => startOptionSessions({ items: [{ underlying }] }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: optionsKeys.session(underlying) });
      void queryClient.invalidateQueries({ queryKey: optionsKeys.expiries(underlying) });
    },
  });
}

export function useOptionChain(underlying: string, expiry: string | null, window?: number) {
  return useQuery({
    queryKey: optionsKeys.chain(underlying, expiry ?? "", window),
    queryFn: () => fetchOptionChain(underlying, expiry as string, window),
    enabled: Boolean(underlying) && Boolean(expiry),
    refetchInterval: CHAIN_POLL_MS,
    placeholderData: keepPreviousData,
  });
}

/** Open interest per strike with the walls and max pain. Moves slower than prices. */
export function useOptionOiProfile(underlying: string, expiry: string | null, window?: number) {
  return useQuery({
    queryKey: optionsKeys.oiProfile(underlying, expiry ?? "", window),
    queryFn: ({ signal }) => fetchOptionOiProfile(underlying, expiry as string, window, signal),
    enabled: Boolean(underlying) && Boolean(expiry),
    refetchInterval: SUMMARY_POLL_MS,
    placeholderData: keepPreviousData,
    retry: false,
  });
}

export function useOptionIvSmile(underlying: string, expiries: string[]) {
  return useQuery({
    queryKey: optionsKeys.ivSmile(underlying, expiries.join(",")),
    queryFn: ({ signal }) => fetchOptionIvSmile(underlying, expiries, signal),
    enabled: Boolean(underlying) && expiries.length > 0,
    refetchInterval: SUMMARY_POLL_MS,
    placeholderData: keepPreviousData,
    retry: false,
  });
}

export function useOptionPcr(underlying: string, expiry: string | null) {
  return useQuery({
    queryKey: optionsKeys.pcr(underlying, expiry ?? ""),
    queryFn: () => fetchOptionPcr(underlying, expiry as string),
    enabled: Boolean(underlying) && Boolean(expiry),
    refetchInterval: SUMMARY_POLL_MS,
  });
}

export function useOptionMaxPain(underlying: string, expiry: string | null) {
  return useQuery({
    queryKey: optionsKeys.maxPain(underlying, expiry ?? ""),
    queryFn: () => fetchOptionMaxPain(underlying, expiry as string),
    enabled: Boolean(underlying) && Boolean(expiry),
    refetchInterval: SUMMARY_POLL_MS,
  });
}

/** The structures the server lists. Rarely changes. */
export function useReadyMadeStructures() {
  return useQuery({
    queryKey: ["options", "structures"] as const,
    queryFn: ({ signal }) => fetchReadyMadeStructures(signal),
    staleTime: 10 * 60_000,
    retry: false,
  });
}

/**
 * The server's read of the trade on screen: family, default exits, the rules with their distance from now, margin and the
 * profit chance. `params` null means nothing to ask yet. It is a POST but changes nothing.
 */
export function useBuilderPreview(params: ReadyMadeParams | null) {
  return useQuery({
    queryKey: ["options", "builder-preview", params] as const,
    queryFn: ({ signal }) => previewReadyMade(params as ReadyMadeParams, signal),
    enabled: params !== null,
    refetchInterval: pollEvery(10_000, 60_000),
    placeholderData: keepPreviousData,
    staleTime: 4_000,
    retry: false,
  });
}

/** The chain of every expiry the legs use, for pricing each leg from its own expiry. */
export function useLegChains(underlying: string, expiries: string[]) {
  const results = useQueries({
    queries: expiries.map((expiry) => ({
      queryKey: optionsKeys.chain(underlying, expiry, 40),
      queryFn: () => fetchOptionChain(underlying, expiry, 40),
      refetchInterval: CHAIN_POLL_MS,
      placeholderData: keepPreviousData,
    })),
  });
  // A new Map on every render would make everything that depends on it recompute; rebuild it only when a chain changes.
  const version = `${expiries.join(",")}#${results.map((r) => r.dataUpdatedAt).join(",")}`;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  return useMemo(() => new Map(expiries.map((expiry, i) => [expiry, results[i]?.data] as const)), [version]);
}
