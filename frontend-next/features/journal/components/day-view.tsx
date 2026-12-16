"use client";

import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { ModeChip } from "@/components/shared/mode-chip";
import { Empty, LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Stat, StatGrid } from "@/components/shared/stat-grid";
import { Textarea } from "@/components/ui/textarea";
import { useJournalDay } from "@/features/journal/hooks/use-journal-v3";
import {
  clock,
  entryText,
  exitText,
  holdingText,
  incidentText,
  indexText,
  rangeText,
  reviewLines,
  slippageText,
  tradeResult,
  whenText,
} from "@/features/journal/lib/day-model";
import { Pnl, TypeChip } from "@/features/strategies/components/strategy-parts";
import { shortSymbol } from "@/features/strategies/lib/timeline";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { istDate } from "@/features/journal/lib/ranges";
import { rupees } from "@/lib/format";
import { patchEpisodeNotes } from "@/lib/journal/api-v2";
import { exitReasonLabel, percentOf, signedOrDash } from "@/lib/journal/format";
import type { JournalEnvironment, JournalTrade } from "@/lib/journal/v3";
import { cn } from "@/lib/utils";

function Story({ rows }: Readonly<{ rows: { label: string; value: React.ReactNode; warn?: boolean }[] }>) {
  return (
    <dl className="mt-2.5 grid grid-cols-1 text-[13px] sm:grid-cols-[150px_minmax(0,1fr)] sm:gap-x-4">
      {rows.map((row) => (
        <div key={row.label} className="contents">
          <dt className="border-t pt-1.5 text-muted-foreground sm:py-1.5">{row.label}</dt>
          <dd className={cn("pb-1.5 tabular-nums sm:border-t sm:py-1.5", row.warn && "text-warn")}>{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function NoteBox({ trade }: Readonly<{ trade: JournalTrade }>) {
  const saved = trade.notes[0]?.text ?? "";
  const episodeId = trade.notes[0]?.episode_id ?? trade.id;
  const [text, setText] = useState(saved);
  const [last, setLast] = useState(saved);

  async function save() {
    if (text === last) return;
    try {
      await patchEpisodeNotes({ environment_id: trade.environment_id, episode_id: episodeId, notes: text });
      setLast(text);
      toast.success("Note saved.");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <Textarea
      rows={1}
      value={text}
      onChange={(event) => setText(event.target.value)}
      onBlur={() => void save()}
      aria-label={`Optional note for ${trade.strategy_name}`}
      placeholder="Add a note (optional)"
      className="mt-2.5 min-h-10 resize-y text-[13px]"
    />
  );
}

function TradeCard({ trade }: Readonly<{ trade: JournalTrade }>) {
  const result = tradeResult(trade);
  const closed = trade.status === "closed";
  const warn = trade.status === "unreconciled";
  const tags = [trade.exit?.reason ? `Exit: ${exitReasonLabel(trade.exit.reason).toLowerCase()}` : null].filter(Boolean) as string[];
  const rows = [
    { label: "Entry", value: entryText(trade) || "Not recorded" },
    { label: closed ? "Exit" : "Exit rules", value: closed ? exitText(trade) : "Still open. The rules on the strategy page decide when it closes." },
    ...(closed ? [{ label: "Max gain / drawdown", value: rangeText(trade) }] : []),
    { label: "Holding time", value: closed ? holdingText(trade) : `${holdingText(trade)} so far` },
    ...(trade.index ? [{ label: `${trade.index.symbol} during trade`, value: indexText(trade) }] : []),
    ...(closed ? [{ label: "Slippage vs plan", value: slippageText(trade) }] : []),
    {
      label: "Incidents",
      value: trade.incidents.length > 0 ? trade.incidents.map(incidentText).join(" ") : <span className="text-dim">None</span>,
      warn: trade.incidents.length > 0,
    },
  ];
  return (
    <article aria-label={trade.strategy_name} className="border-b py-4 last:border-b-0">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
        <div className="min-w-0">
          <Link href={`/strategies/${encodeURIComponent(trade.strategy_id)}`} className="font-medium break-words hover:underline">
            {trade.strategy_name}
          </Link>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            <span className="text-xs text-muted-foreground tabular-nums">{whenText(trade)}</span>
            <TypeChip kind={trade.strategy_type === "options" ? "options_trade" : "code"} />
            <ModeChip mode={trade.environment} />
            {tags.map((tag) => (
              <span key={tag} className="rounded-sm border px-1.5 py-px text-xs font-medium text-muted-foreground">
                {tag}
              </span>
            ))}
            {trade.legs.length > 1 ? <span className="rounded-sm border px-1.5 py-px text-xs font-medium text-muted-foreground">{trade.legs.length} legs, one trade</span> : null}
          </div>
        </div>
        <div className="text-right">
          <div className="text-lg font-semibold">
            <Pnl value={result.value} />
          </div>
          <div className="text-xs text-muted-foreground tabular-nums">{result.note}</div>
        </div>
      </div>
      {warn ? (
        <p role="note" className="mt-2 text-[13px] text-warn">
          Needs a check: {trade.reconciliation_reason ? trade.reconciliation_reason.replace(/_/g, " ") : "the broker position could not be confirmed"}.
        </p>
      ) : null}
      <Story rows={rows} />
      {trade.legs.length > 0 ? (
        <details className="mt-1.5 text-xs text-muted-foreground">
          <summary className="w-fit cursor-pointer text-dim hover:text-foreground">Legs ({trade.legs.length})</summary>
          <ul className="mt-1 rounded bg-secondary/60 px-2 py-1.5 font-mono">
            {trade.legs.flatMap((leg) =>
              leg.fills.map((fill) => (
                <li key={`${leg.symbol}-${fill.trade_id}`}>
                  {fill.side === "SELL" ? "Sold" : "Bought"} {shortSymbol(leg.symbol)} {fill.quantity} at {fill.price.toFixed(2)} ({clock(fill.at)})
                </li>
              )),
            )}
          </ul>
        </details>
      ) : null}
      <NoteBox trade={trade} />
    </article>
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

  if (trades.length === 0 && !review?.text) {
    return (
      <Surface>
        <Empty title={`No trades on ${date}`}>Use the date buttons to look at another day.</Empty>
      </Surface>
    );
  }

  return (
    <div className="flex flex-col gap-6 pb-8">
      <p className="text-muted-foreground">Written by the app. One trade for each strategy run. You do not have to type anything.</p>
      <StatGrid label="The day in numbers">
        <Stat label="Net P&L after charges" note={`${signedOrDash(summary.gross)} before ${summary.charges == null ? "charges" : `${rupees(summary.charges)} charges`}`}>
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

      <section aria-label="Daily review" className="border-b pb-4">
        <h2 className="text-[15px] font-semibold">
          Daily review <span className="text-sm font-normal text-dim">written by the app</span>
        </h2>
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

      {closed.length > 0 ? (
        <Section title="Closed trades" note={closed.length}>
          <div>
            {closed.map((trade) => (
              <TradeCard key={trade.id} trade={trade} />
            ))}
          </div>
        </Section>
      ) : null}
      {open.length > 0 ? (
        <Section title="Still open" note={open.length}>
          <div>
            {open.map((trade) => (
              <TradeCard key={trade.id} trade={trade} />
            ))}
          </div>
        </Section>
      ) : null}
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
