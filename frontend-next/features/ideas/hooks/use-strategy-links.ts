"use client";

import { useSearchParams } from "next/navigation";

/** Preserve the list filter for navigation only. It never selects the execution book. */
export function useStrategyLinks() {
  const search = useSearchParams();
  const mode = search.get("fromMode") ?? search.get("mode");
  const filter = mode === "live" || mode === "paper" ? mode : null;
  return {
    list: filter ? `/strategies?mode=${filter}` : "/strategies",
    detail: (path: string) => filter ? `${path}${path.includes("?") ? "&" : "?"}fromMode=${filter}` : path,
  };
}
