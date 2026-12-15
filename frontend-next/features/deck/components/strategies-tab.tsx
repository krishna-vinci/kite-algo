"use client";

import Link from "next/link";
import { useMemo } from "react";

import { DeckState, TD, TH } from "@/features/deck/components/deck-parts";
import { useDeckLimits, type LimitsView } from "@/features/deck/hooks/use-deck-data";
import { num } from "@/features/market/lib/format";
import type { RuleRow } from "@/features/deck/lib/protection";
import { deckStrategies } from "@/features/deck/lib/deck-model";
import { FlattenControl } from "@/features/strategies/components/hosted-options-panel";
import { LIVE_MODE } from "@/features/strategies/lib/modes";
import { holdingText, runMessage, strategyResult } from "@/features/strategies/lib/overview";
import { dayAndTime, gainClass, rupees, signedRupees } from "@/lib/format";
import { portfolioPrices } from "@/lib/owner/prices";
import { useNow } from "@/lib/owner/queries";
import type { Portfolio, StrategiesOverview } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

function fmt(unit: RuleRow["unit"], value: number | string): string {
  if (unit === "time") return timeText(value);
  if (typeof value === "string") return value;
  if (unit === "inr") return rupees(value);
  if (unit === "index") return num(value, 0);
  if (unit === "pct") return `${num(value, 1)}%`;
  return `${num(value, 1)} pts`;
}

/** A time rule's threshold: "15:15" as given, or minutes after midnight. */
function timeText(value: number | string): string {
  if (typeof value === "string") return value;
  const minutes = Math.round(value);
  return `${String(Math.floor(minutes / 60) % 24).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}

function awayText(row: RuleRow): string {
  if (row.away == null) return "";
  if (row.away < 0) return " (passed)";
  if (row.unit === "time") return ` (${num(row.away, 0)} min away)`;
  return row.unit === "inr" ? ` (${rupees(row.away)} away)` : row.unit === "pct" ? ` (${num(row.away, 1)}% away)` : ` (${num(row.away, 0)} pts away)`;
}

/** One rule: "Stop ₹3,000 (₹1,940 away)", "Index lower 25,650 (250 pts away)", or the trailing stop with where it sits now. */
function RuleLine({ row }: Readonly<{ row: RuleRow }>) {
  if (row.trailing) {
    const t = row.trailing;
    // A percent trailing rule reports its levels in percent; only a legacy rupee rule reports rupees.
    const show = (v: number) => (row.unit === "pct" ? `${num(v, 1)}%` : rupees(v));
    if (t.active === false) {
      return (
        <span className="whitespace-nowrap">
          Trailing: <span className="text-muted-foreground">not started{t.startAt != null ? `, starts at ${show(t.startAt)} ${row.unit === "pct" ? "gain" : "profit"}` : ""}</span>
        </span>
      );
    }
    if (t.stopNow != null) {
      return (
        <span className="whitespace-nowrap">
          Trailing: stop {show(t.stopNow)}
          {t.best != null ? <span className="text-muted-foreground"> (best {show(t.best)})</span> : null}
        </span>
      );
    }
    // The server has not said where the stop is: show the rule as set.
    return (
      <span className="whitespace-nowrap">
        Trailing{t.startAt != null ? ` from ${show(t.startAt)}` : ""}
        {t.trailBy != null ? `, by ${show(t.trailBy)}` : ""}
      </span>
    );
  }
  return (
    <span className="whitespace-nowrap">
      {row.label} {fmt(row.unit, row.threshold)}
      <span className={row.away != null && row.away < 0 ? "text-loss" : "text-muted-foreground"}>{awayText(row)}</span>
    </span>
  );
}

/** Every rule of the strategy's open runs with its distance from now; falls back to stop and target when only those are known. */
function Limits({ limits, className }: Readonly<{ limits: LimitsView | undefined; className?: string }>) {
  if (!limits) return null;
  const rows: RuleRow[] = limits.rows;
  return (
    <span className={cn("flex flex-col text-xs", className)}>
      {limits.premiumChangePct != null ? (
        <span className="whitespace-nowrap">
          Premium{" "}
          <span className={limits.premiumChangePct >= 0 ? "text-gain" : "text-loss"}>
            {limits.premiumChangePct >= 0 ? "+" : "−"}
            {num(Math.abs(limits.premiumChangePct), 1)}%
          </span>
        </span>
      ) : null}
      {rows.map((row) => (
        <RuleLine key={row.key} row={row} />
      ))}
    </span>
  );
}

type Query = { data: StrategiesOverview | undefined; isLoading: boolean; error: unknown; refetch: () => unknown };

/**
 * Running and holding strategies. Exit is the strategy page's own "Sell everything it holds"
 * control (FlattenControl, with its type-the-name confirmation), shown only for a strategy that
 * holds something. Stop and target are not in the overview data, so they are not shown here.
 */
export function StrategiesTab({ query, portfolio, compact = false }: Readonly<{ query: Query; portfolio: Portfolio | undefined; compact?: boolean }>) {
  const now = useNow();
  const rows = useMemo(() => deckStrategies(query.data?.strategies ?? [], now), [query.data, now]);
  const prices = useMemo(() => portfolioPrices(portfolio), [portfolio]);
  const limits = useDeckLimits(useMemo(() => rows.filter(({ strategy, status }) => strategy.holding.length > 0 || status.kind === "running").map(({ strategy }) => strategy.strategy_id), [rows]));
  return (
    <DeckState query={query} empty={() => rows.length === 0} emptyText="No strategies running or holding anything">
      {() =>
        compact ? (
          <ul>
            {rows.map(({ strategy, status }) => {
              const result = strategyResult(strategy, prices);
              const live = strategy.mode === LIVE_MODE;
              const recovery = strategy.last_run?.status === "recovery_required";
              return (
                <li key={strategy.strategy_id} className="border-b px-3 py-2">
                  <div className="flex items-baseline justify-between gap-3">
                    <span className="min-w-0 truncate text-[13px] font-medium">
                      <Link href={`/strategies/${encodeURIComponent(strategy.strategy_id)}`}>{strategy.name}</Link>
                      {live ? (
                        <span className="ml-2 rounded-sm border border-live-border bg-live-soft px-1.5 py-px text-xs font-medium text-live">Real money</span>
                      ) : (
                        <span className="ml-2 text-xs font-normal text-muted-foreground">Paper</span>
                      )}
                    </span>
                    <span className={cn("shrink-0 text-[13px] font-medium tabular-nums", result ? gainClass(result.value) : "text-muted-foreground")}>
                      {result ? `${signedRupees(result.value)}${result.complete ? "" : "*"}` : "–"}
                    </span>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                    <Link href={status.href} className={cn("font-medium", status.kind === "attention" || recovery ? "text-loss" : "text-foreground")}>
                      {status.label}
                    </Link>
                    <span className="text-muted-foreground">{holdingText(strategy)}</span>
                    <Limits limits={limits.get(strategy.strategy_id)} className="basis-full" />
                    <span className="ml-auto">
                      {strategy.holding.length > 0 ? (
                        <FlattenControl strategyId={strategy.strategy_id} strategyName={strategy.name} live={live} />
                      ) : (
                        <Link href={`/strategies/${encodeURIComponent(strategy.strategy_id)}`} className="underline underline-offset-4">
                          Open
                        </Link>
                      )}
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
        <table className="w-full border-separate border-spacing-0">
          <thead>
            <tr>
              <th className={TH}>Strategy</th>
              <th className={TH}>State</th>
              <th className={cn(TH, "text-right")}>P&amp;L</th>
              <th className={TH}>Holds</th>
              <th className={TH}>Exit rules</th>
              <th className={TH}>Last signal</th>
              <th className={TH}>
                <span className="sr-only">Action</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ strategy, status }) => {
              const result = strategyResult(strategy, prices);
              const live = strategy.mode === LIVE_MODE;
              const recovery = strategy.last_run?.status === "recovery_required";
              const signal = runMessage(strategy.last_run?.last_line) ?? status.sentence;
              const when = strategy.last_run?.started_at ?? null;
              return (
                <tr key={strategy.strategy_id} className="border-t">
                  <td className={cn(TD, "font-medium")}>
                    <Link href={`/strategies/${encodeURIComponent(strategy.strategy_id)}`} className="hover:underline hover:underline-offset-4">
                      {strategy.name}
                    </Link>
                    {live ? (
                      <span className="ml-2 rounded-sm border border-live-border bg-live-soft px-1.5 py-px text-xs font-medium text-live">Real money</span>
                    ) : (
                      <span className="ml-2 text-xs text-muted-foreground">Paper</span>
                    )}
                  </td>
                  <td className={cn(TD, status.kind === "attention" || recovery ? "font-medium text-loss" : "text-foreground")}>
                    <Link href={status.href} className="hover:underline hover:underline-offset-4">
                      {status.label}
                    </Link>
                  </td>
                  <td className={cn(TD, "text-right font-medium", result ? gainClass(result.value) : "text-muted-foreground")}>
                    {result ? `${signedRupees(result.value)}${result.complete ? "" : "*"}` : "–"}
                  </td>
                  <td className={TD}>{holdingText(strategy)}</td>
                  <td className={TD}>
                    <Limits limits={limits.get(strategy.strategy_id)} />
                  </td>
                  <td className={cn(TD, "max-w-[15rem] truncate text-muted-foreground")} title={signal}>
                    {signal}
                    {when ? <span className="ml-2 text-xs">{dayAndTime(when, now)}</span> : null}
                  </td>
                  <td className={cn(TD, "text-right")}>
                    {strategy.holding.length > 0 ? (
                      <FlattenControl strategyId={strategy.strategy_id} strategyName={strategy.name} live={live} />
                    ) : (
                      <Link href={`/strategies/${encodeURIComponent(strategy.strategy_id)}`} className="text-[13px] underline underline-offset-4 hover:text-foreground">
                        Open
                      </Link>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        )
      }
    </DeckState>
  );
}
