"use client";

import { useQuery } from "@tanstack/react-query";

import { fetchJournalDay, fetchStrategiesAnalytics, type AnalyticsGroup, type JournalEnvironment } from "@/lib/journal/v3";
import { pollEvery } from "@/lib/owner/market";

export const journalV3Keys = {
  day: (environment: string, date: string) => ["journal-v3", "day", environment, date] as const,
  analytics: (environment: string, from: string, to: string, group: string) =>
    ["journal-v3", "analytics", environment, from, to, group] as const,
};

/** One day of trades, written by the app. Today refreshes while the market is open; past days do not. */
export function useJournalDay(environment: JournalEnvironment, date: string, isToday: boolean) {
  return useQuery({
    queryKey: journalV3Keys.day(environment, date),
    queryFn: ({ signal }) => fetchJournalDay({ environment, date }, signal),
    refetchInterval: isToday ? pollEvery(15_000, 120_000) : false,
    staleTime: isToday ? 5_000 : 60_000,
  });
}

export function useStrategiesAnalytics(params: { environment: JournalEnvironment; from: string; to: string; group: AnalyticsGroup }, enabled = true) {
  return useQuery({
    queryKey: journalV3Keys.analytics(params.environment, params.from, params.to, params.group),
    queryFn: ({ signal }) => fetchStrategiesAnalytics(params, signal),
    enabled,
    staleTime: 30_000,
  });
}
