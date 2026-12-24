"use client";

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";

import { fetchIdea, fetchIdeas, launchIdea, matchSetup, patchIdea } from "@/lib/strategy-ideas/api";
import type { IdeaDetail, LaunchBody, SetupMatchBody, SetupRow } from "@/lib/strategy-ideas/types";
import { detailMarks, listMarks, newestMark, type Mark } from "@/features/ideas/lib/pnl";
import { strategyPoll } from "@/lib/owner/market";

export const ideaKeys = {
  all: ["strategy-ideas"] as const,
  list: (status: string, structure?: string) => ["strategy-ideas", "list", status, structure ?? ""] as const,
  detail: (ideaId: string) => ["strategy-ideas", "detail", ideaId] as const,
  match: (ideaId: string, key: string) => ["strategy-ideas", "match", ideaId, key] as const,
};

export function useIdeas(status: "active" | "archived" | "all" = "active", structure?: string, enabled = true) {
  return useQuery({
    queryKey: ideaKeys.list(status, structure),
    queryFn: ({ signal }) => fetchIdeas({ status, structure }, signal),
    refetchInterval: strategyPoll(10_000, 60_000),
    enabled,
  });
}

export function useIdea(ideaId: string) {
  return useQuery({
    queryKey: ideaKeys.detail(ideaId),
    queryFn: ({ signal }) => fetchIdea(ideaId, signal),
    refetchInterval: strategyPoll(10_000, 60_000),
    enabled: Boolean(ideaId),
  });
}

/** P&L snapshots from strategy pages already loaded here. Reads the cache only and never fetches. */
export function useCachedMarks(ideaIds: string[]): Mark[] {
  const details = useQueries({
    queries: ideaIds.map((id) => ({
      queryKey: ideaKeys.detail(id),
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchIdea(id, signal),
      enabled: false,
    })),
  });
  return details.flatMap(({ data }) => (data ? detailMarks(data) : []));
}

export type SetupInfo = { ideaId: string; ideaName: string; kind: string; setup: SetupRow };

/** Linked setups share the strategy page's query. Direct links first need to find their parent. */
export function useSetup(strategyId: string, parent: string | null): SetupInfo | null {
  const { index } = useSetupIndex(!parent);
  const ideaId = parent || index.get(strategyId)?.ideaId || "";
  const detail = useIdea(ideaId);
  // Cache only, so opening a setup never steps back from a newer figure in the list.
  const list = useIdeas("all", undefined, false);
  const setup = detail.data?.setups.find((item) => item.id === strategyId);
  if (detail.isError || !setup || detail.data?.idea.id !== ideaId) return null;
  const { name, kind } = detail.data.idea;
  const own = detailMarks(detail.data).find((mark) => mark.id === strategyId) ?? setup;
  return { ideaId, ideaName: name, kind, setup: { ...setup, ...newestMark(own, listMarks(list.data?.items ?? [])) } };
}

/**
 * Temporary adapter. The strategies overview rows carry no strategy name or setup label, so the dock and the setup page
 * read every strategy's detail once and look a setup up by its id. Replace it when the overview carries `idea_id` and `setup_label`.
 */
export function useSetupIndex(enabled = true) {
  const list = useIdeas("all", undefined, enabled);
  const ids = enabled ? (list.data?.items ?? []).slice(0, 40).map((item) => item.id) : [];
  const details = useQueries({
    queries: ids.map((id) => ({
      queryKey: ideaKeys.detail(id),
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchIdea(id, signal),
      staleTime: 30_000,
      enabled,
    })),
  });
  const data = details.map((query) => query.data);
  const key = data.map((entry) => entry?.idea.updated_at ?? "").join("|");
  const index = useMemo(() => {
    const map = new Map<string, SetupInfo>();
    for (const detail of data as (IdeaDetail | undefined)[]) {
      if (!detail) continue;
      for (const setup of detail.setups) map.set(setup.id, { ideaId: detail.idea.id, ideaName: detail.idea.name, kind: detail.idea.kind, setup });
    }
    return map;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, details.length]);
  return { index, isLoading: list.isLoading || details.some((query) => query.isLoading) };
}

export function usePatchIdea() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ ideaId, body }: { ideaId: string; body: Parameters<typeof patchIdea>[1] }) => patchIdea(ideaId, body),
    onSuccess: () => void client.invalidateQueries({ queryKey: ideaKeys.all }),
  });
}

export function useSetupMatch(ideaId: string | null, body: SetupMatchBody | null, key: string) {
  return useQuery({
    queryKey: ideaKeys.match(ideaId ?? "", key),
    queryFn: ({ signal }) => matchSetup(ideaId as string, body as SetupMatchBody, signal),
    enabled: Boolean(ideaId && body),
    retry: false,
    staleTime: 0,
  });
}

export function useLaunchIdea() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: LaunchBody) => launchIdea(body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ideaKeys.all });
      void client.invalidateQueries({ queryKey: ["strategies-v2"] });
      void client.invalidateQueries({ queryKey: ["strategies"] });
    },
  });
}
