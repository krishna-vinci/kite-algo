"use client";

import { useQueries } from "@tanstack/react-query";
import { useMemo } from "react";

import { Surface } from "@/components/shared/page";
import { Sparkline } from "@/features/ideas/components/parts";
import { useRunDrawer } from "@/features/ideas/components/run-drawer";
import { curveValues } from "@/features/ideas/lib/model";
import { outcomeParts, runNet } from "@/features/ideas/lib/run";
import { clock } from "@/features/journal/lib/day-model";
import { istDate, rangeFor } from "@/features/journal/lib/ranges";
import { useStrategyPerformance } from "@/features/strategies/hooks/use-strategies-v2";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { fetchJournalDay, type JournalEnvironment, type JournalTrade } from "@/lib/journal/v3";
import { useNow } from "@/lib/owner/queries";

const MAX_DAYS = 8;

/**
 * Temporary adapter. The API has no list of one setup's runs, so the history is read from the setup's equity curve
 * (which trades, on which days) and then from the journal for those days. Replace it when a setup's runs have an endpoint.
 */
export function useSetupRuns(strategyId: string, environment: JournalEnvironment) {
  const now = useNow();
  const today = istDate(now);
  const perf = useStrategyPerformance(strategyId, environment, rangeFor("all", now));
  const curve = perf.data?.metrics.equity_curve;
  const days = useMemo(() => {
    const dates = new Set<string>([today]);
    for (const point of curve?.per_trade ?? []) if (point.at) dates.add(istDate(new Date(point.at)));
    return [...dates].sort().reverse().slice(0, MAX_DAYS);
  }, [curve, today]);
  const results = useQueries({
    queries: days.map((date) => ({
      queryKey: ["journal-v3", "day", environment, date],
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchJournalDay({ environment, date }, signal),
      staleTime: 30_000,
      enabled: perf.isSuccess,
    })),
  });
  const seen = new Set<string>();
  const runs: { date: string; trade: JournalTrade }[] = [];
  results.forEach((result, index) => {
    for (const trade of result.data?.trades ?? []) {
      if (trade.strategy_id !== strategyId || seen.has(trade.id) || trade.status === "cancelled") continue;
      seen.add(trade.id);
      runs.push({ date: days[index], trade });
    }
  });
  runs.sort((a, b) => (b.trade.opened_at ?? "").localeCompare(a.trade.opened_at ?? ""));
  return { runs, curve, isLoading: perf.isLoading || results.some((result) => result.isLoading), isError: perf.isError };
}

const dayLabel = (iso: string | null) =>
  iso ? new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" }).format(new Date(iso)) : "";

/** The setup's runs, newest first. A row opens the Run drawer. */
export function RunHistory({ strategyId, environment }: Readonly<{ strategyId: string; environment: JournalEnvironment }>) {
  const { runs, curve, isLoading, isError } = useSetupRuns(strategyId, environment);
  const { openRun } = useRunDrawer();
  return (
    <section aria-label="Run history" className="flex flex-col gap-2">
      <div className="flex min-h-8 items-center gap-3">
        <h2 className="text-base font-semibold">Run history</h2>
        <span className="flex-1" />
        <Sparkline values={curveValues(curve)} width={110} height={28} label="Equity of this setup" />
      </div>
      <Surface className="rounded-none border-x-0 bg-transparent">
        <div aria-hidden className="hidden grid-cols-[90px_minmax(0,1.2fr)_minmax(0,1fr)_110px] gap-x-4 border-b px-3 py-1.5 text-xs text-dim sm:grid">
          <span>Date</span>
          <span>Time</span>
          <span>Exit</span>
          <span className="text-right">Net</span>
        </div>
        {isLoading ? (
          <p className="px-3 py-4 text-[13px] text-dim">Loading</p>
        ) : isError ? (
          <p role="alert" className="px-3 py-4 text-[13px] text-muted-foreground">Could not load the runs.</p>
        ) : runs.length === 0 ? (
          <p className="px-3 py-4 text-[13px] text-dim">None</p>
        ) : (
          <ul>
            {runs.map(({ date, trade }) => {
              const outcome = outcomeParts(trade);
              return (
                <li key={trade.id}>
                  <button
                    type="button"
                    onClick={() => openRun({ environment, date, tradeId: trade.id })}
                    className="grid w-full grid-cols-[1fr_auto] items-center gap-x-4 gap-y-0.5 border-b px-3 py-2.5 text-left text-[13px] hover:bg-secondary/40 sm:grid-cols-[90px_minmax(0,1.2fr)_minmax(0,1fr)_110px]"
                  >
                    <span>{dayLabel(trade.opened_at)}</span>
                    <span className="order-3 text-dim sm:order-none sm:text-foreground">
                      {clock(trade.opened_at)} to {trade.closed_at ? clock(trade.closed_at) : "now"}
                    </span>
                    <span className="order-4 sm:order-none">{outcome ? outcome.reason : <StateLabel tone="ok">Open</StateLabel>}</span>
                    <span className="text-right">
                      <Pnl value={runNet(trade)} />
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </Surface>
    </section>
  );
}
