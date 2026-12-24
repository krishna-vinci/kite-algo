"use client";

import { useMemo, useSyncExternalStore } from "react";

/** The current time, refreshed every `tickMs`. Null on the server so the first render matches. */
export function useNow(tickMs = 10_000): Date | null {
  const bucket = useSyncExternalStore(
    (notify) => {
      const timer = window.setInterval(notify, tickMs);
      return () => window.clearInterval(timer);
    },
    () => Math.floor(Date.now() / tickMs) * tickMs,
    () => 0,
  );
  return useMemo(() => (bucket === 0 ? null : new Date(bucket)), [bucket]);
}
