"use client";

import { useLiveOk } from "@/features/live/hooks";
import { useNow } from "@/features/market/hooks/use-now";
import { sessionState } from "@/features/market/lib/market-hours";
import { cn } from "@/lib/utils";

/**
 * "Live" with a green dot while ticks arrive; "Delayed" when the market is open but they do not
 * (the pages then poll as before). Nothing while the market is closed: there is nothing to be late.
 */
export function LiveBadge({ holiday }: Readonly<{ holiday: boolean | null }>) {
  const live = useLiveOk();
  const now = useNow(10_000);
  const open = now ? sessionState(now, holiday).open : false;
  if (!live && !open) return null;
  return (
    <span
      className={cn("flex items-center gap-1.5 text-[13px] whitespace-nowrap", live ? "text-foreground" : "text-warn")}
      title={live ? "Prices stream live" : "Live prices are not arriving in time. Showing prices refreshed every few seconds."}
    >
      <span aria-hidden className={cn("size-[7px] rounded-full", live ? "bg-gain" : "bg-warn")} />
      <span className="max-sm:sr-only">{live ? "Live" : "Delayed"}</span>
    </span>
  );
}
