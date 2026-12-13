"use client";

import { useNow } from "@/features/market/hooks/use-now";
import { timeLeft } from "@/features/market/lib/format";
import { sessionState } from "@/features/market/lib/market-hours";

/** "Market open, 03:12 left" or "Market closed". Weekday hours, with the server's holiday check as a veto. */
export function MarketStatus({ holiday }: Readonly<{ holiday: boolean | null }>) {
  const now = useNow(10_000);
  if (!now) return null;
  const session = sessionState(now, holiday);
  return (
    <span className="whitespace-nowrap text-[13px] text-muted-foreground">
      {session.open && session.msToClose != null ? (
        <>
          Market open · <span className="tabular-nums text-foreground">{timeLeft(session.msToClose)}</span> left
        </>
      ) : (
        "Market closed"
      )}
    </span>
  );
}
