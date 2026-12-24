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

type Dot = { text: string; dot: string };

/** Can new trades start? The words behind the count are on the Safety page. */
function checksState(readiness: ReturnType<typeof useSafetyReadiness>): Dot & { first: boolean } {
  if (readiness.isError || (!readiness.data && !readiness.isLoading)) return { text: "Status unknown", dot: "bg-warn", first: true };
  if (!readiness.data) return { text: "Checking", dot: "bg-dim", first: false };
  if (readiness.data.entry_open === false) return { text: "Entries blocked", dot: "bg-loss", first: true };
  const count = readinessChecks(readiness.data).filter((check) => check.state === "problem").length;
  if (count > 0) return { text: `${count} ${count === 1 ? "problem" : "problems"}`, dot: "bg-warn", first: false };
  return { text: "Ready", dot: "bg-gain", first: false };
}

/** Null only while the first read is under way. A status that cannot be read is said, never dropped. */
function killState(kill: ReturnType<typeof useKillSwitchProgress>): (Dot & { urgent: boolean; off: boolean }) | null {
  const running = killSwitchRunning(kill.data);
  if (kill.isError) return { text: "Kill switch unknown", dot: running ? "bg-loss" : "bg-warn", urgent: running, off: false };
  if (kill.isLoading && !kill.data) return null;
  if (running) return { text: "Kill switch running", dot: "bg-loss", urgent: true, off: false };
  const ended = kill.data?.live_state === "ended_by_owner" || kill.data?.live_state === "day_changed";
  // It stopped before everything was closed. Safety lists what is left.
  if (kill.data && kill.data.status !== "complete" && !ended) {
    return { text: "Check kill switch", dot: "bg-loss", urgent: true, off: false };
  }
  return { text: "Kill switch off", dot: "bg-gain", urgent: false, off: true };
}

/** The account-wide permission, not the mode of the page being viewed. */
function moneyState(status: ReturnType<typeof usePlatformStatus>): { text: string; lanes: string; tone: string } {
  if (status.isError || (!status.data && !status.isLoading)) return { text: "Real money unknown", lanes: "", tone: "border-warn text-warn" };
  if (!status.data) return { text: "Checking real money", lanes: "", tone: "text-muted-foreground" };
  const open = status.data.live.enabled ? status.data.live.lanes_open : [];
  if (open.length === 0) return { text: "Real money off", lanes: "", tone: "text-muted-foreground" };
  return {
    text: "Real money allowed",
    lanes: open.map((lane) => LANES[lane] ?? lane).join(", "),
    tone: "border-live-border bg-live-soft text-live",
  };
}

function DotLabel({ state, className }: Readonly<{ state: Dot; className?: string }>) {
  return (
    <span className={cn("items-center gap-1.5 whitespace-nowrap", className)}>
      <span aria-hidden className={cn("size-2 shrink-0 rounded-full", state.dot)} />
      {state.text}
    </span>
  );
}

/**
 * One link to Safety: the account's real-money permission, the kill switch and the entry checks.
 * Below `lg` there is room for one state, so the most serious one shows; the link's name always says them all.
 */
function SafetyState({ readiness }: Readonly<{ readiness: ReturnType<typeof useSafetyReadiness> }>) {
  const money = moneyState(usePlatformStatus());
  const kill = killState(useKillSwitchProgress(false));
  const checks = checksState(readiness);
  const killFirst = kill != null && !kill.off && (kill.urgent || !checks.first);
  const summary = [
    `${money.text}${money.lanes ? ` for ${money.lanes}` : ""}, account-wide`,
    kill?.text ?? "Checking kill switch",
    checks.text,
  ].join(". ");

  return (
    <Link
      href="/safety"
      aria-label={`${summary}. Open Safety`}
      title={`${summary}. Practice setups stay Practice.`}
      className="flex items-center gap-3 text-[13px] font-medium hover:underline hover:underline-offset-4 max-sm:min-h-11 max-sm:flex-col max-sm:items-end max-sm:justify-center max-sm:gap-0.5 max-sm:text-xs"
    >
      {kill ? <DotLabel state={kill} className={kill.off ? "hidden xl:flex" : "hidden lg:flex"} /> : null}
      <span className={cn("rounded-sm border px-1.5 py-px text-xs whitespace-nowrap max-sm:px-1 max-sm:py-0 max-sm:text-[11px] max-sm:leading-4", money.tone)}>
        {money.text}
        {money.lanes ? <span className="hidden 2xl:inline">: {money.lanes}</span> : null}
      </span>
      {killFirst ? <DotLabel state={kill} className="flex lg:hidden" /> : null}
      <DotLabel state={checks} className={killFirst ? "hidden lg:flex" : "flex"} />
    </Link>
  );
}

export function TopBar() {
  const readiness = useSafetyReadiness();
  const closed = marketClosed(readiness.data);

  return (
    <header className="sticky top-0 z-30 flex h-12 items-center justify-between gap-2 border-b bg-background px-2 sm:gap-4 sm:px-4 lg:px-5">
      <IndexStrip />
      <div className="flex shrink-0 items-center gap-2 sm:gap-3 lg:gap-4">
        <LiveBadge holiday={closed} />
        <span className="hidden 2xl:block">
          <MarketStatus holiday={closed} />
        </span>
        <SafetyState readiness={readiness} />
        <IstClock />
        <ThemeToggle />
      </div>
    </header>
  );
}
