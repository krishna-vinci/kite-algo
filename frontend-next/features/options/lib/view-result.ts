import type { UseQueryResult } from "@tanstack/react-query";

import type { MarketResult } from "@/features/market/hooks/use-market-queries";

/** A react-query result in the shape the shared panels (freshness line, loading, retry) expect. */
export function asResult<T>(
  query: Pick<UseQueryResult<T>, "data" | "error" | "isLoading" | "isFetching" | "refetch">,
  meta: { asOf?: string | null; stale?: boolean; warnings?: string[] } = {},
): MarketResult<T> {
  return {
    data: query.data,
    asOf: meta.asOf ?? undefined,
    source: undefined,
    stale: meta.stale ?? false,
    warnings: meta.warnings ?? [],
    error: query.error,
    isLoading: query.isLoading,
    isFetching: query.isFetching,
    refetch: () => void query.refetch(),
  };
}
