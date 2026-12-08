"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useMarketwatchQuotes } from "@/features/trading/hooks/use-marketwatch-quotes";
import { usePlatformStatus } from "@/features/platform/hooks/use-platform-queries";
import { useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";
import { marketClosed, readinessChecks } from "@/features/platform/lib/readiness";
import type { MarketQuote } from "@/features/trading/types";
import { gainClass, signedPercent } from "@/lib/format";
import { cn } from "@/lib/utils";

const LANES: Record<string, string> = {
  cnc: "delivery",
  mis: "intraday",
  futures: "futures",
  options: "options",
};

function Quote({ quote }: Readonly<{ quote: MarketQuote }>) {
  return (
    <span className="whitespace-nowrap">
      <span className="text-muted-foreground">{quote.symbol === "BANKNIFTY" ? "Bank Nifty" : "Nifty"}</span>{" "}
      <span className="font-medium">
        {quote.lastPrice?.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
      </span>{" "}
      <span className={gainClass(quote.changePercent)}>{signedPercent(quote.changePercent)}</span>
    </span>
  );
}

function IstClock() {
  const [time, setTime] = useState("");
  useEffect(() => {
    const tick = () =>
      setTime(
        new Intl.DateTimeFormat("en-IN", {
          timeZone: "Asia/Kolkata",
          hour: "numeric",
          minute: "2-digit",
          hour12: true,
        })
          .format(new Date())
          .toLowerCase(),
      );
    tick();
    const timer = window.setInterval(tick, 5_000);
    return () => window.clearInterval(timer);
  }, []);
  return <span className="hidden min-w-16 text-right text-muted-foreground sm:inline">{time}</span>;
}

/** One answer to "can strategies trade right now?", linked to the reasons. */
function TradingState() {
  const readiness = useSafetyReadiness();
  const status = usePlatformStatus();
  const problems = readinessChecks(readiness.data).filter((check) => check.state === "problem");
  const blocked = readiness.data?.entry_open === false;
  const unknown = readiness.isError || (!readiness.data && !readiness.isLoading);
  const lanes = status.data?.live.enabled ? status.data.live.lanes_open : [];

  return (
    <div className="flex items-center gap-3">
      {status.data ? (
        <span
          className={cn(
            "hidden rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap sm:inline",
            lanes.length > 0 ? "border-live-border bg-live-soft text-live" : "text-muted-foreground",
          )}
        >
          {lanes.length > 0
            ? `Real money: ${lanes.map((lane) => LANES[lane] ?? lane).join(", ")}`
            : "Real money is off"}
        </span>
      ) : null}
      <Link
        href="/dashboard#checks"
        className="flex items-center gap-2 font-medium whitespace-nowrap hover:underline hover:underline-offset-4"
      >
        <span
          aria-hidden
          className={cn(
            "size-2 rounded-full",
            unknown ? "bg-dim" : blocked ? "bg-loss" : problems.length > 0 ? "bg-warn" : readiness.data ? "bg-gain" : "bg-dim",
          )}
        />
        {unknown
          ? "Status not known"
          : !readiness.data
            ? "Checking"
            : blocked
              ? "Buying is blocked"
              : problems.length > 0
                ? `${problems.length} ${problems.length === 1 ? "problem" : "problems"}`
                : "Ready"}
      </Link>
    </div>
  );
}

export function TopBar() {
  const { quotes } = useMarketwatchQuotes();
  const readiness = useSafetyReadiness();
  const closed = marketClosed(readiness.data);

  return (
    <header className="sticky top-0 z-30 flex h-12 items-center justify-between gap-4 border-b bg-background px-4 lg:px-8">
      <div className="flex min-w-0 items-center gap-5 overflow-hidden">
        {quotes
          .filter((quote) => quote.lastPrice != null)
          .map((quote, index) => (
            <span key={quote.symbol} className={index > 0 ? "hidden md:inline" : undefined}>
              <Quote quote={quote} />
            </span>
          ))}
        {closed == null ? null : (
          <span
            className={cn(
              "whitespace-nowrap text-muted-foreground",
              quotes.some((quote) => quote.lastPrice != null) && "hidden md:inline",
            )}
          >
            {closed ? "Market closed" : "Market open"}
          </span>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-4">
        <TradingState />
        <IstClock />
      </div>
    </header>
  );
}
