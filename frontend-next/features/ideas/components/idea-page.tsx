"use client";

import Link from "next/link";
import { ChevronLeftIcon, PlusIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { Stat, StatGrid } from "@/components/shared/stat-grid";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Cell, ModeTag, Sparkline } from "@/features/ideas/components/parts";
import { useIdea, usePatchIdea } from "@/features/ideas/hooks/use-ideas";
import { bestIndex, curveValues, entryText, exitsText, nextText, stateTone, stateWord } from "@/features/ideas/lib/model";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { duration, moneyOrDash, percentOf } from "@/lib/journal/format";
import type { CompareRow, IdeaDetail, SetupRow } from "@/lib/strategy-ideas/types";
import { cn } from "@/lib/utils";

const GRID = "@3xl:grid-cols-[minmax(0,1.7fr)_84px_minmax(0,1fr)_minmax(0,1fr)_72px_52px_52px_84px_minmax(0,1.1fr)]";

function SetupLine({ setup, ideaId }: Readonly<{ setup: SetupRow; ideaId: string }>) {
  const next = nextText(setup);
  return (
    <li>
      <Link
        href={`/strategies/${encodeURIComponent(setup.id)}?idea=${encodeURIComponent(ideaId)}`}
        className={cn("grid grid-cols-2 items-center gap-x-4 gap-y-1 border-b px-3 py-3 text-[13px] hover:bg-secondary/40 @3xl:gap-y-0", GRID)}
      >
        <span className="col-span-2 text-sm font-medium break-words @3xl:col-span-1">{setup.label}</span>
        <Cell label="Underlying">{setup.underlying ?? "–"}</Cell>
        <Cell label="Entry">{entryText(setup.entry)}</Cell>
        <Cell label="Exits">{exitsText(setup.exits)}</Cell>
        <Cell label="Mode"><ModeTag mode={setup.mode} /></Cell>
        <Cell label="Trades" className="tabular-nums @3xl:text-right">{setup.trades}</Cell>
        <Cell label="Win" className="tabular-nums @3xl:text-right">{percentOf(setup.win_rate, 0)}</Cell>
        <Cell label="Net" className="@3xl:text-right"><Pnl value={setup.net} /></Cell>
        <Cell label="Open run / Next">
          {next.kind === "open" ? (
            <span className="inline-flex items-center gap-2">
              <StateLabel tone="ok">Open</StateLabel>
              <Pnl value={setup.open_run?.net} />
            </span>
          ) : (
            <span className="text-dim">{next.text}</span>
          )}
        </Cell>
      </Link>
    </li>
  );
}

function Compare({ detail }: Readonly<{ detail: IdeaDetail }>) {
  const rows = detail.setups.map((setup) => ({ setup, compare: detail.compare.find((item) => item.setup_id === setup.id) }));
  const metric = (pick: (row: CompareRow) => number | null, higher = true) => {
    const best = bestIndex(rows.map((row) => (row.compare ? pick(row.compare) : null)), higher);
    return (index: number) => (best === index ? "font-semibold text-foreground" : "");
  };
  const lines: { label: string; pick: (row: CompareRow) => number | null; show: (row: CompareRow, setup: SetupRow) => React.ReactNode; higher?: boolean }[] = [
    { label: "Mode", pick: () => null, show: (_, setup) => <ModeTag mode={setup.mode} /> },
    { label: "Trades", pick: (r) => r.trades, show: (r) => r.trades },
    { label: "Win rate", pick: (r) => r.win_rate, show: (r) => percentOf(r.win_rate, 0) },
    { label: "Expectancy", pick: (r) => r.expectancy, show: (r) => <Pnl value={r.expectancy} /> },
    { label: "Max drawdown", pick: (r) => (r.max_drawdown == null ? null : -r.max_drawdown), show: (r) => moneyOrDash(r.max_drawdown) },
    { label: "Net", pick: (r) => r.net, show: (r) => <Pnl value={r.net} /> },
  ];
  return (
    <Surface className="overflow-x-auto">
      <table className="w-full text-[13px]">
        <thead>
          <tr className="border-b text-xs text-dim">
            <th className="px-3 py-2 text-left font-normal" />
            {rows.map(({ setup }) => (
              <th key={setup.id} scope="col" className="px-3 py-2 text-left font-medium whitespace-nowrap text-foreground">
                {setup.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr className="border-b">
            <td className="px-3 py-2 text-dim">Equity</td>
            {rows.map(({ setup, compare }) => (
              <td key={setup.id} className="px-3 py-2">
                <Sparkline values={curveValues(compare?.equity_curve)} label={`Equity of ${setup.label}`} />
              </td>
            ))}
          </tr>
          {lines.map((line) => {
            const mark = metric(line.pick, line.higher ?? true);
            return (
              <tr key={line.label} className="border-b last:border-b-0">
                <td className="px-3 py-2 text-dim">{line.label}</td>
                {rows.map(({ setup, compare }, index) => (
                  <td key={setup.id} className={cn("px-3 py-2 tabular-nums", mark(index))}>
                    {compare ? line.show(compare, setup) : <span className="text-dim">–</span>}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </Surface>
  );
}

function Rename({ ideaId, name }: Readonly<{ ideaId: string; name: string }>) {
  const patch = usePatchIdea();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(name);

  async function save() {
    const next = text.trim();
    if (!next || next === name) {
      setEditing(false);
      return;
    }
    try {
      await patch.mutateAsync({ ideaId, body: { name: next } });
      setEditing(false);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  if (!editing) {
    return (
      <Button variant="outline" onClick={() => { setText(name); setEditing(true); }}>
        Rename
      </Button>
    );
  }
  return (
    <form
      className="flex items-center gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <Input aria-label="Strategy name" value={text} onChange={(event) => setText(event.target.value)} className="h-8 w-52" autoFocus />
      <Button type="submit" size="sm" disabled={patch.isPending}>Save</Button>
      <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
    </form>
  );
}

/** One strategy: one performance strip for all its setups, the setups as rows, and a side-by-side comparison. */
export function IdeaPage({ ideaId }: Readonly<{ ideaId: string }>) {
  const query = useIdea(ideaId);
  const [view, setView] = useState<"setups" | "compare">("setups");
  const patch = usePatchIdea();

  if (query.isLoading) {
    return (
      <Surface>
        <LoadingRows rows={4} />
      </Surface>
    );
  }
  const detail = query.data;
  if (!detail) {
    return (
      <Surface>
        <LoadError what="this strategy" onRetry={() => void query.refetch()} />
      </Surface>
    );
  }
  const { idea, performance: perf } = detail;
  const archived = idea.status === "archived";

  return (
    <div className="flex flex-col gap-5">
      <div>
        <Link href="/strategies" className="mb-2 inline-flex items-center gap-1 text-muted-foreground hover:text-foreground">
          <ChevronLeftIcon className="size-4" aria-hidden />
          Strategies
        </Link>
        <PageHeader
          title={idea.name}
          badge={
            <span className="flex flex-wrap items-center gap-2">
              <span className={cn("rounded-sm border px-1.5 py-px text-xs font-medium", idea.kind === "options" ? "border-blue-border bg-blue-soft text-blue" : "text-muted-foreground")}>
                {idea.kind === "options" ? "Options" : "Code"}
              </span>
              <StateLabel tone={stateTone(idea.state)}>{stateWord(idea.state)}</StateLabel>
            </span>
          }
          actions={
            <>
              <Rename key={idea.name} ideaId={idea.id} name={idea.name} />
              <Button
                variant="outline"
                disabled={patch.isPending}
                onClick={() =>
                  void patch
                    .mutateAsync({ ideaId: idea.id, body: { status: archived ? "active" : "archived" } })
                    .catch((error) => toast.error(hostedErrorMessage(error)))
                }
              >
                {archived ? "Restore" : "Archive"}
              </Button>
              {!archived && idea.kind === "code" && detail.setups.length === 1 ? (
                <Button asChild>
                  <Link href={`/strategies/${encodeURIComponent(detail.setups[0].id)}?idea=${encodeURIComponent(ideaId)}&tab=advanced#strategy-code`}>
                    Edit code
                  </Link>
                </Button>
              ) : null}
              {!archived && idea.kind === "options" ? (
                <Button asChild>
                  <Link href="/options">
                    <PlusIcon className="size-4" aria-hidden />
                    New run
                  </Link>
                </Button>
              ) : null}
            </>
          }
        />
      </div>

      <StatGrid label="Performance" columns="five">
        <Stat label="Trades">{perf.trades}</Stat>
        <Stat label="Win rate">{percentOf(perf.win_rate, 0)}</Stat>
        <Stat label="Expectancy" note="average net per trade">
          <Pnl value={perf.expectancy} />
        </Stat>
        <Stat label="Max drawdown" note="all setups together">
          <span className="text-loss">{perf.max_drawdown ? `−${moneyOrDash(perf.max_drawdown)}` : moneyOrDash(perf.max_drawdown)}</span>
        </Stat>
        <Stat label="Net" note={perf.avg_holding_seconds ? `holds ${duration(perf.avg_holding_seconds)}` : undefined}>
          <Pnl value={perf.net} />
        </Stat>
      </StatGrid>

      <div className="flex flex-col gap-3">
        <div role="group" aria-label="View" className="flex w-fit rounded-md border p-0.5 text-[13px]">
          {(
            [
              ["setups", `Setups ${detail.setups.length}`],
              ["compare", "Compare setups"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={view === value}
              onClick={() => setView(value)}
              className={cn("rounded px-3 py-1 font-medium", view === value ? "bg-secondary text-foreground" : "text-muted-foreground hover:text-foreground")}
            >
              {label}
            </button>
          ))}
        </div>
        {view === "setups" ? (
          <Surface className="@container rounded-none border-x-0 bg-transparent">
            <div aria-hidden className={cn("hidden gap-x-4 border-b px-3 py-1.5 text-xs text-dim @3xl:grid", GRID)}>
              <span>Setup</span>
              <span>Underlying</span>
              <span>Entry</span>
              <span>Exits</span>
              <span>Mode</span>
              <span className="text-right">Trades</span>
              <span className="text-right">Win</span>
              <span className="text-right">Net</span>
              <span>Open run / Next</span>
            </div>
            <ul aria-label="Setups">
              {detail.setups.map((setup) => (
                <SetupLine key={setup.id} setup={setup} ideaId={idea.id} />
              ))}
            </ul>
          </Surface>
        ) : (
          <Compare detail={detail} />
        )}
      </div>
    </div>
  );
}
