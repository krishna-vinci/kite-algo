"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { Empty, LoadError, LoadingRows, Surface } from "@/components/shared/page";
import { Stat, StatGrid } from "@/components/shared/stat-grid";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { useRunDrawer } from "@/features/ideas/components/run-drawer";
import { outcomeParts, runNet } from "@/features/ideas/lib/run";
import { NetResult } from "@/features/journal/components/net-result";
import { useJournalDay } from "@/features/journal/hooks/use-journal-v3";
import { clock, incidentText, reviewLines } from "@/features/journal/lib/day-model";
import { fromDay, fromJournalTrade } from "@/features/journal/lib/net-result";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { istDate } from "@/features/journal/lib/ranges";
import { gainClass, rupees } from "@/lib/format";
import { percentOf, signedOrDash } from "@/lib/journal/format";
import type { JournalEnvironment, JournalTrade } from "@/lib/journal/v3";

type Group = { key: string; name: string; href: string; trades: JournalTrade[] };

/** One group per strategy. A setup with no strategy keeps its own group. */
function groupByStrategy(trades: JournalTrade[]): Group[] {
  const groups = new Map<string, Group>();
  for (const trade of trades) {
    const key = trade.idea_id ?? trade.strategy_id;
    let group = groups.get(key);
    if (!group) {
      group = {
        key,
        name: trade.idea_name ?? trade.strategy_name,
        href: trade.idea_id ? `/strategies/ideas/${encodeURIComponent(trade.idea_id)}` : `/strategies/${encodeURIComponent(trade.strategy_id)}`,
        trades: [],
      };
      groups.set(key, group);
    }
    group.trades.push(trade);
  }
  for (const group of groups.values()) group.trades.sort((a, b) => (a.opened_at ?? "").localeCompare(b.opened_at ?? ""));
  return [...groups.values()];
}

type Subtotal = { label: string; value: number | null };

/** The sum, or null when any amount is missing. A missing result is never a zero. */
function sumKnown(values: (number | null)[]): number | null {
  let total = 0;
  for (const value of values) {
    if (value == null || !Number.isFinite(value)) return null;
    total += value;
  }
  return total;
}

/** Closed results and open marks stay apart: one is after charges, the other is not. Unverified runs are in neither. */
function subtotals(trades: JournalTrade[]): Subtotal[] {
  const closed = trades.filter((trade) => trade.status === "closed");
  const open = trades.filter((trade) => trade.status === "open");
  const lines: Subtotal[] = [];
  if (closed.length > 0) {
    const net = sumKnown(closed.map((trade) => fromJournalTrade(trade).net));
    const gross = sumKnown(closed.map((trade) => trade.pnl.gross));
    if (net != null) lines.push({ label: "Closed, after charges", value: net });
    else if (gross != null) lines.push({ label: "Closed, before charges", value: gross });
    else lines.push({ label: "Closed, result incomplete", value: null });
  }
  if (open.length > 0) {
    const marks = sumKnown(open.map((trade) => (trade.pnl.freshness === "unavailable" ? null : runNet(trade))));
    const old = open.some((trade) => trade.pnl.freshness === "stale");
    lines.push({ label: marks == null ? "Open, result incomplete" : `Open, before charges${old ? ", old prices" : ""}`, value: marks });
  }
  return lines;
}

function GroupResult({ trades }: Readonly<{ trades: JournalTrade[] }>) {
  const unverified = trades.filter((trade) => trade.status === "unreconciled").length;
  return (
    <div className="flex flex-wrap gap-x-5 gap-y-1 pb-2 text-[13px]">
      {subtotals(trades).map(({ label, value }) => (
        <span key={label}>
          <span className="text-muted-foreground">{label}</span> <Pnl value={value} className="font-medium" />
        </span>
      ))}
      {unverified > 0 ? <span className="text-warn">{unverified} unverified, not counted</span> : null}
    </div>
  );
}

function TradeLine({ trade, onOpen, ask }: Readonly<{ trade: JournalTrade; onOpen: () => void; ask?: ReactNode }>) {
  const outcome = outcomeParts(trade);
  const unverified = trade.status === "unreconciled";
  const chargesMissing = outcome?.net != null && fromJournalTrade(trade).net == null;
  return (
    <li className="flex items-center border-b">
      <button
        type="button"
        onClick={onOpen}
        className="grid min-w-0 flex-1 grid-cols-[56px_minmax(0,1fr)_auto] items-center gap-x-4 px-3 py-2.5 text-left text-[13px] hover:bg-secondary/40 sm:grid-cols-[70px_minmax(0,1.6fr)_minmax(0,1fr)]"
      >
        <span className="text-dim tabular-nums">{clock(trade.opened_at)}</span>
        <span className="break-words">{trade.setup_label ?? trade.strategy_name}</span>
        <span className="text-right sm:text-left">
          {outcome ? (
            <span className={gainClass(outcome.net)}>
              {outcome.reason} {signedOrDash(outcome.net)}
              {chargesMissing ? <span className="block text-xs text-muted-foreground">Charges incomplete</span> : null}
            </span>
          ) : (
            <span className="inline-flex items-center gap-2 max-sm:flex-col max-sm:items-end max-sm:gap-0.5">
              <StateLabel tone={unverified ? "wait" : "ok"}>{unverified ? "Position unverified" : "Open"}</StateLabel>
              <Pnl value={runNet(trade)} />
            </span>
          )}
        </span>
      </button>
      {ask}
    </li>
  );
}

function groupTrades(trades: JournalTrade[]) {
  return {
    closed: trades.filter((trade) => trade.status === "closed"),
    open: trades.filter((trade) => trade.status === "open" || trade.status === "unreconciled"),
    cancelled: trades.filter((trade) => trade.status === "cancelled"),
  };
}

/** One day of the journal: the numbers, the app's review and one story per trade. Nothing here needs typing. */
export function DayView({ environment, date }: Readonly<{ environment: JournalEnvironment; date: string }>) {
  const isToday = date === istDate(new Date());
  const query = useJournalDay(environment, date, isToday);
  const { openRun } = useRunDrawer();
  // Ask Journal is local-only and appears only where the assistant is enabled.
  const enabled = Boolean(useAssistant()?.status);
  const askLink = (extra: Record<string, string>, text: string, label: string, className: string) =>
    enabled ? (
      <Link href={`/assistant?${new URLSearchParams({ tab: "tools", mode: environment, date, ...extra })}`} aria-label={label} className={className}>
        {text}
      </Link>
    ) : null;
  const askClass = "shrink-0 px-3 py-2.5 text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground";

  if (query.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={4} />
      </Surface>
    );
  }
  if (!query.data) {
    return (
      <Surface>
        <LoadError what="the day" onRetry={() => void query.refetch()} />
      </Surface>
    );
  }

  const { summary, review, incidents, trades } = query.data;
  const { closed, open, cancelled } = groupTrades(trades);
  const preview = review?.status === "preview";
  const result = summary.closed > 0 ? fromDay(environment, query.data) : null;
  const missingCharges = result != null && (result.basis === "unknown" || result.incomplete);

  if (trades.length === 0 && !review?.text) {
    return (
      <Surface>
        <Empty title={`No trades on ${date}`}>Use the date buttons to look at another day.</Empty>
      </Surface>
    );
  }

  return (
    <div className="flex flex-col gap-6 pb-8">
      <p className="text-muted-foreground">Written by the app. One trade for each run.</p>
      <StatGrid label="The day in numbers">
        <Stat
          label={missingCharges ? "Net P&L, charges incomplete" : "Net P&L after charges"}
          note={
            missingCharges
              ? `${signedOrDash(summary.gross)} gross, some charges are missing`
              : `${signedOrDash(summary.gross)} before ${summary.charges == null ? "charges" : `${rupees(summary.charges)} charges`}`
          }
        >
          <Pnl value={summary.net} />
        </Stat>
        <Stat label="Trades" note="a condor is one trade">
          {summary.closed} closed{summary.open > 0 ? ` / ${summary.open} open` : ""}
        </Stat>
        <Stat label="Win rate" note={summary.closed > 0 ? `${summary.wins} of ${summary.closed} closed trades` : "no closed trades"}>
          {percentOf(summary.win_rate)}
        </Stat>
        <Stat label="Expectancy" note="average net result">
          <Pnl value={summary.expectancy} />
          <span className="text-xs font-normal text-dim">/ trade</span>
        </Stat>
      </StatGrid>

      {result ? <NetResult facts={result} title={summary.open > 0 ? "Net result of closed trades" : "How the net result is worked out"} /> : null}

      <section aria-label="Daily review" className="border-b pb-4">
        <h2 className="text-[15px] font-semibold">
          Daily review <span className="text-sm font-normal text-dim">written by the app</span>
        </h2>
        {askLink({}, "Ask Journal about this day", "Ask Journal about this day", "mt-1 inline-block text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground")}
        {preview ? <p className="mt-0.5 text-xs text-dim">A preview. The final review is written after the market closes.</p> : null}
        {review?.text ? (
          <ul className="mt-2 list-disc pl-5 text-[13px] text-muted-foreground">
            {reviewLines(review.text).map((line) => (
              <li key={line} className="my-0.5">
                {line}
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2 text-[13px] text-muted-foreground">The review is written after 15:30.</p>
        )}
        {incidents.length > 0 ? (
          <div className="mt-3">
            <h3 className="text-[13px] font-medium">What the app saw</h3>
            <ul className="mt-1 list-disc pl-5 text-[13px] text-warn">
              {incidents.map((incident) => (
                <li key={`${incident.kind}-${incident.reason}-${incident.first_at}`}>{incidentText(incident)}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </section>

      {groupByStrategy([...closed, ...open]).map((group) => (
        <section key={group.key} aria-label={group.name}>
          <div className="flex items-center gap-3 py-2">
            <h2 className="text-[15px] font-semibold">
              <Link href={group.href} className="hover:underline">
                {group.name}
              </Link>
            </h2>
            <span className="flex-1" />
            {askLink({ strategy: group.key }, "Ask Journal", `Ask Journal about ${group.name}`, "text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground")}
          </div>
          <GroupResult trades={group.trades} />
          <ul className="border-t">
            {group.trades.map((trade) => (
              <TradeLine
                key={trade.id}
                trade={trade}
                onOpen={() => openRun({ environment, date, tradeId: trade.id })}
                ask={askLink({ trade_id: trade.id }, "Ask", `Ask Journal about ${trade.setup_label ?? trade.strategy_name}`, askClass)}
              />
            ))}
          </ul>
        </section>
      ))}
      {cancelled.length > 0 ? (
        <details className="text-sm text-muted-foreground">
          <summary className="w-fit cursor-pointer hover:text-foreground">Cancelled ({cancelled.length}). Nothing was bought.</summary>
          <ul className="mt-1 list-disc pl-5">
            {cancelled.map((trade) => (
              <li key={trade.id}>{trade.strategy_name}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
