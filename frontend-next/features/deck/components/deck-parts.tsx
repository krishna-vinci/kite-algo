"use client";

import type { ReactNode } from "react";

import { Skeleton } from "@/components/ui/skeleton";
import { ApiClientError } from "@/lib/api/client";
import { cn } from "@/lib/utils";

export function errorText(error: unknown): string {
  if (error instanceof ApiClientError && error.status === 401) return "You are signed out. Sign in again.";
  return "Could not load this. Check the connection.";
}

type StateProps<T> = Readonly<{
  query: { data: T | undefined; isLoading: boolean; error: unknown; refetch: () => unknown };
  empty: (data: T) => boolean;
  emptyText: string;
  children: (data: T) => ReactNode;
}>;

/** Skeleton rows while loading, a plain line when there is nothing, an error with retry otherwise. */
export function DeckState<T>({ query, empty, emptyText, children }: StateProps<T>) {
  if (query.data === undefined) {
    if (query.isLoading) {
      return (
        <div className="space-y-2 p-3" aria-busy="true" aria-label="Loading">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-4" style={{ width: `${90 - i * 18}%` }} />
          ))}
        </div>
      );
    }
    return (
      <div role="status" className="flex flex-wrap items-center gap-3 p-3 text-[13px] text-muted-foreground">
        <span>{errorText(query.error)}</span>
        <button
          type="button"
          onClick={() => void query.refetch()}
          className="rounded-md border px-2.5 py-1 font-medium text-foreground hover:bg-secondary"
        >
          Retry
        </button>
      </div>
    );
  }
  if (empty(query.data)) return <p className="p-3 text-[13px] text-muted-foreground">{emptyText}</p>;
  return (
    <div className={cn(query.error != null && "opacity-70")}>
      {query.error != null ? <p className="px-3 pt-2 text-xs text-warn">Could not refresh. Showing the last values.</p> : null}
      {children(query.data)}
    </div>
  );
}

export const TH = "sticky top-0 z-10 bg-background px-3 py-1.5 text-left text-xs font-normal text-muted-foreground whitespace-nowrap";
export const TD = "px-3 py-1 text-[13px] whitespace-nowrap tabular-nums";
