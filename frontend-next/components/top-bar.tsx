"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ThemeToggle } from "@/components/theme-toggle";
import { LiveBadge } from "@/features/live/live-badge";
import { IndexStrip } from "@/features/market/components/index-strip";
import { MarketStatus } from "@/features/market/components/market-status";
import { usePlatformStatus } from "@/features/platform/hooks/use-platform-queries";
import { killSwitchRunning, useKillSwitchProgress, useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";
import { marketClosed, readinessChecks } from "@/features/platform/lib/readiness";
import { cn } from "@/lib/utils";

const LANES: Record<string, string> = {
  cnc: "delivery",
  mis: "intraday",
  futures: "futures",
  options: "options",
};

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
  return <span className="hidden min-w-16 text-right text-muted-foreground min-[2000px]:inline">{time}</span>;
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
    <div className="flex items-center gap-3 max-sm:flex-col max-sm:gap-0.5">
      {status.data ? (
        <span
          className={cn(
            "rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap",
            lanes.length > 0
              ? "inline border-live-border bg-live-soft text-live"
              : "hidden text-muted-foreground 2xl:inline",
          )}
          title={lanes.length > 0 ? `Real money: ${lanes.map((lane) => LANES[lane] ?? lane).join(", ")}` : undefined}
        >
          {lanes.length > 0 ? (
            <>
              Real money<span className="hidden 2xl:inline">: {lanes.map((lane) => LANES[lane] ?? lane).join(", ")}</span>
            </>
          ) : (
            "Real money is off"
          )}
        </span>
      ) : null}
      <Link
        href="/safety"
        className="flex items-center gap-2 font-medium whitespace-nowrap hover:underline hover:underline-offset-4"
      >
        <span
          aria-hidden
          className={cn(
            "size-2 rounded-full",
            unknown ? "bg-dim" : blocked ? "bg-loss" : problems.length > 0 ? "bg-warn" : readiness.data ? "bg-gain" : "bg-dim",
          )}
        />
        <span className="max-sm:text-xs">
        {unknown
          ? "Status unknown"
          : !readiness.data
            ? "Checking"
            : blocked
              ? "Entries blocked"
              : problems.length > 0
                ? `${problems.length} ${problems.length === 1 ? "problem" : "problems"}`
                : "Ready"}
        </span>
      </Link>
    </div>
  );
}

/** Read-only: whether the kill switch has been used and is still flattening. */
function KillSwitchState() {
  const kill = useKillSwitchProgress(false);
  if (kill.isError || (kill.isLoading && !kill.data)) return null;
  const running = killSwitchRunning(kill.data);
  return (
    <Link
      href="/safety"
      className="hidden items-center gap-1.5 rounded-md border px-2 py-0.5 text-[13px] whitespace-nowrap xl:flex"
    >
      <span aria-hidden className={cn("size-[7px] rounded-full", running ? "bg-loss" : "bg-gain")} />
      {running ? "Kill switch running" : "Kill switch off"}
    </Link>
  );
}

export function TopBar() {
  const readiness = useSafetyReadiness();
  const closed = marketClosed(readiness.data);

  return (
    <header className="sticky top-0 z-30 flex h-12 items-center justify-between gap-2 border-b bg-background px-2 sm:gap-4 sm:px-4 lg:px-5">
      <IndexStrip />
      <div className="flex shrink-0 items-center gap-3 lg:gap-4">
        <LiveBadge holiday={closed} />
        <span className="hidden 2xl:block">
          <MarketStatus holiday={closed} />
        </span>
        <KillSwitchState />
        <TradingState />
        <IstClock />
        <ThemeToggle />
      </div>
    </header>
  );
}
