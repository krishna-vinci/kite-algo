"use client";

import { useLiveOk } from "@/features/live/hooks";
import { indexKey } from "@/features/live/keys";
import { useNow } from "@/features/market/hooks/use-now";
import { usePinnedIndices } from "@/features/market/hooks/use-pinned-indices";
import { STRIP_DEFAULTS } from "@/features/market/lib/indices";
import { sessionState } from "@/features/market/lib/market-hours";
import { cn } from "@/lib/utils";

/**
 * "Live" with a green dot while ticks arrive; "Delayed" when the market is open but they do not
 * (the pages then poll as before). Nothing while the market is closed: there is nothing to be late.
 */
export function LiveBadge({ holiday }: Readonly<{ holiday: boolean | null }>) {
  const { extras } = usePinnedIndices();
  const live = useLiveOk([...STRIP_DEFAULTS, ...extras].map(indexKey));
  const now = useNow(10_000);
  const open = now ? sessionState(now, holiday).open : false;
  if (!live && !open) return null;
  return (
    <span
      className={cn("flex items-center gap-1.5 text-[13px] whitespace-nowrap", live ? "text-foreground" : "text-warn")}
      title={live ? "Index prices stream live" : "Some index prices are delayed. Checking for updates every few seconds."}
    >
      <span aria-hidden className={cn("size-[7px] rounded-full", live ? "bg-gain" : "bg-warn")} />
      <span className="max-sm:sr-only">{live ? "Live" : "Delayed"}</span>
    </span>
  );
}
