"use client";

import Link from "next/link";
import { toast } from "sonner";
import { createContext, useContext, useMemo, useState, type ReactNode } from "react";

import { Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Skeleton } from "@/components/ui/skeleton";
import { ModeTag } from "@/features/ideas/components/parts";
import { legRows, outcomeParts, runNet } from "@/features/ideas/lib/run";
import { NetResult } from "@/features/journal/components/net-result";
import { fromJournalTrade } from "@/features/journal/lib/net-result";
import { useJournalDay } from "@/features/journal/hooks/use-journal-v3";
import { entryText, exitText, incidentText, whenText } from "@/features/journal/lib/day-model";
import { istDate } from "@/features/journal/lib/ranges";
import { ExitNowDialog } from "@/features/strategies/components/exit-now-dialog";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { price } from "@/lib/format";
import { patchEpisodeNotes } from "@/lib/journal/api-v2";
import type { JournalEnvironment, JournalTrade } from "@/lib/journal/v3";

/** Which run to show. `tradeId` is a journal trade; without it the open run of `strategyId` (a setup) is shown. */
export type RunRef = { environment: JournalEnvironment; date?: string; tradeId?: string; strategyId?: string };

const RunDrawerContext = createContext<{ openRun: (ref: RunRef) => void; active: boolean }>({ openRun: () => undefined, active: false });

export const useRunDrawer = () => useContext(RunDrawerContext);

const MINUS = "−";

function LegsTable({ trade, open }: Readonly<{ trade: JournalTrade; open: boolean }>) {
  const rows = legRows(trade);
  if (rows.length === 0) return <p className="text-[13px] text-dim">No fills yet.</p>;
  return (
    <table className="w-full text-[13px]">
      <thead>
        <tr className="border-b text-xs text-dim">
          <th className="py-1.5 text-left font-normal">Leg</th>
          <th className="py-1.5 text-right font-normal">Qty</th>
          <th className="py-1.5 text-right font-normal">Entry</th>
          <th className="py-1.5 text-right font-normal">{open ? "Live" : "Exit"}</th>
          <th className="py-1.5 text-right font-normal">P&amp;L</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.symbol} className="border-b last:border-b-0">
            <td className="py-1.5">
              {row.side} {row.symbol.replace(/^[A-Z]+\d{2}[A-Z0-9]{3}(\d{5})(CE|PE)$/, "$1 $2")}
            </td>
            <td className="py-1.5 text-right tabular-nums">
              {row.side === "Sold" ? MINUS : "+"}
              {row.quantity}
            </td>
            <td className="py-1.5 text-right tabular-nums">{row.entry == null ? "–" : price(row.entry)}</td>
            <td className="py-1.5 text-right tabular-nums">{row.exit == null ? "–" : price(row.exit)}</td>
            <td className="py-1.5 text-right">
              <Pnl value={row.pnl} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Story({ trade }: Readonly<{ trade: JournalTrade }>) {
  const open = trade.status === "open" || trade.status === "unreconciled";
  const rows: { label: string; value: ReactNode }[] = [
    { label: "Entry", value: entryText(trade) || "Not recorded" },
    { label: "Exit", value: open ? "Not yet" : exitText(trade) },
    {
      label: "Incidents",
      value:
        trade.incidents.length > 0 ? <span className="text-warn">{trade.incidents.map(incidentText).join(" ")}</span> : <span className="text-dim">None</span>,
    },
  ];
  return (
    <dl className="grid grid-cols-[88px_minmax(0,1fr)] gap-x-3 text-[13px]">
      {rows.map((row) => (
        <div key={row.label} className="contents">
          <dt className="border-t py-1.5 text-dim">{row.label}</dt>
          <dd className="border-t py-1.5">{row.value}</dd>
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
      aria-label="Optional note"
      placeholder="Add a note (optional)"
      className="min-h-10 resize-y text-[13px]"
    />
  );
}

function RunBody({ trade, onExit }: Readonly<{ trade: JournalTrade; onExit: (strategyId: string) => void }>) {
  const open = trade.status === "open" || trade.status === "unreconciled";
  const outcome = outcomeParts(trade);
  const facts = fromJournalTrade(trade);
  const row = useStrategiesV2().data?.strategies.find((item) => item.strategy_id === trade.strategy_id);
  return (
    <>
      <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4">
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-2xl font-semibold">
            <Pnl value={open ? runNet(trade) : facts.net} />
          </span>
          {open ? <StateLabel tone="ok">Open</StateLabel> : <span className="text-muted-foreground">{outcome?.reason ?? "Closed"}</span>}
          <ModeTag mode={String(trade.environment)} />
        </div>
        <p className="-mt-3 text-[13px] text-dim">
          {trade.opened_at ? `${new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" }).format(new Date(trade.opened_at))} · ` : ""}
          {whenText(trade)}
        </p>
        <section aria-label="Legs">
          <h3 className="mb-1 text-xs font-medium text-dim">Legs</h3>
          <LegsTable trade={trade} open={open} />
        </section>
        <NetResult facts={facts} />
        <section aria-label="Story">
          <h3 className="mb-1 text-xs font-medium text-dim">Story</h3>
          <Story trade={trade} />
        </section>
        <NoteBox trade={trade} />
        <details className="text-xs text-muted-foreground">
          <summary className="w-fit cursor-pointer hover:text-foreground">Raw codes</summary>
          <pre className="mt-1 overflow-x-auto rounded bg-secondary/60 p-2 font-mono">
            {[
              `trade_id=${trade.id}`,
              `setup_id=${trade.strategy_id}`,
              trade.option_run_id ? `run_id=${trade.option_run_id}` : null,
              `exit_reason=${trade.exit?.reason ?? "null"}`,
              `mode=${trade.environment}`,
              `status=${trade.status}`,
            ]
              .filter(Boolean)
              .join("\n")}
          </pre>
        </details>
      </div>
      <SheetFooter className="flex-row justify-end gap-2 border-t">
        <Button variant="outline" asChild>
          <Link href={`/strategies/${encodeURIComponent(trade.strategy_id)}${trade.idea_id ? `?idea=${encodeURIComponent(trade.idea_id)}` : ""}`}>Open setup</Link>
        </Button>
        {open && row ? (
          <Button variant="outline" className="border-loss text-loss hover:text-loss" onClick={() => onExit(trade.strategy_id)}>
            Exit now
          </Button>
        ) : null}
      </SheetFooter>
    </>
  );
}

function Drawer({ run, onClose }: Readonly<{ run: RunRef; onClose: () => void }>) {
  const date = run.date ?? istDate(new Date());
  const day = useJournalDay(run.environment, date, false);
  const rows = useStrategiesV2();
  const [exiting, setExiting] = useState<string | null>(null);
  const trades = day.data?.trades ?? [];
  const trade = run.tradeId
    ? trades.find((item) => item.id === run.tradeId)
    : trades.find((item) => item.strategy_id === run.strategyId && (item.status === "open" || item.status === "unreconciled"));
  const title = trade ? `${trade.idea_name ?? trade.strategy_name}${trade.setup_label ? ` · ${trade.setup_label}` : ""}` : "Run";

  return (
    <>
      <Sheet open onOpenChange={(open) => !open && onClose()}>
        <SheetContent className="w-full gap-3 sm:max-w-md">
          <SheetHeader className="pr-10">
            <SheetTitle className="leading-snug break-words">{title}</SheetTitle>
            <SheetDescription className="sr-only">One run, from entry to exit.</SheetDescription>
          </SheetHeader>
          {day.isLoading ? (
            <div className="flex flex-col gap-3 px-4">
              <Skeleton className="h-8 w-32" />
              <Skeleton className="h-24 w-full" />
            </div>
          ) : trade ? (
            <RunBody trade={trade} onExit={setExiting} />
          ) : (
            <p role="alert" className="px-4 text-[13px] text-muted-foreground">
              This run is not in the journal yet{trade === undefined && day.isError ? " (could not load it)" : ""}.
            </p>
          )}
        </SheetContent>
      </Sheet>
      <ExitNowDialog row={rows.data?.strategies.find((item) => item.strategy_id === exiting) ?? null} onOpenChange={(open) => !open && setExiting(null)} />
    </>
  );
}

/** The one Run drawer, opened from the setup page, the journal and the dock. */
export function RunDrawerProvider({ children }: Readonly<{ children: ReactNode }>) {
  const [run, setRun] = useState<RunRef | null>(null);
  const value = useMemo(() => ({ openRun: setRun, active: run !== null }), [run]);
  return (
    <RunDrawerContext.Provider value={value}>
      {children}
      {run ? <Drawer key={`${run.tradeId ?? run.strategyId}`} run={run} onClose={() => setRun(null)} /> : null}
    </RunDrawerContext.Provider>
  );
}
