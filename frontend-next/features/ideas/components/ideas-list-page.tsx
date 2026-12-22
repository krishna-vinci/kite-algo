"use client";

import Link from "next/link";
import { PlusIcon } from "lucide-react";
import { useMemo, useState } from "react";

import { Empty, LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Cell } from "@/features/ideas/components/parts";
import { useIdeas } from "@/features/ideas/hooks/use-ideas";
import { stateTone, stateWord } from "@/features/ideas/lib/model";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { percentOf } from "@/lib/journal/format";
import type { IdeaRow } from "@/lib/strategy-ideas/types";
import { cn } from "@/lib/utils";

type Tab = "active" | "all" | "archived";

const TABS: { value: Tab; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "all", label: "All" },
  { value: "archived", label: "Archived" },
];

const GRID = "@3xl:grid-cols-[minmax(0,1.8fr)_72px_60px_104px_112px_64px_92px]";

function IdeaLine({ idea }: Readonly<{ idea: IdeaRow }>) {
  return (
    <li>
      <Link
        href={`/strategies/ideas/${encodeURIComponent(idea.id)}`}
        className={cn("grid grid-cols-2 items-center gap-x-4 gap-y-1 border-b px-3 py-3 text-[13px] hover:bg-secondary/40 @3xl:gap-y-0", GRID)}
      >
        <span className="col-span-2 flex items-center gap-2 text-sm font-medium @3xl:col-span-1">
          {idea.name}
          {idea.kind === "code" ? <span className="rounded-sm border px-1.5 py-px text-xs font-medium text-muted-foreground">Code</span> : null}
        </span>
        <Cell label="Setups" className="tabular-nums @3xl:text-right">{idea.setup_count}</Cell>
        <Cell label="Open" className="tabular-nums @3xl:text-right">{idea.open_run_count || <span className="text-dim">–</span>}</Cell>
        <Cell label="Today" className="@3xl:text-right"><Pnl value={idea.pnl_today} /></Cell>
        <Cell label="Total" className="@3xl:text-right"><Pnl value={idea.pnl_total} /></Cell>
        <Cell label="Win" className="tabular-nums @3xl:text-right">{percentOf(idea.win_rate, 0)}</Cell>
        <Cell label="State"><StateLabel tone={stateTone(idea.state)}>{stateWord(idea.state)}</StateLabel></Cell>
      </Link>
    </li>
  );
}

/** One row per strategy: setups, open runs, P&L today, total, win rate and a one-word state. */
export function IdeasListPage() {
  const [tab, setTab] = useState<Tab>("active");
  const all = useIdeas("all");
  const approvals = useStrategiesV2();
  const waiting = (approvals.data?.strategies ?? []).filter((row) => row.pending_approval).length;

  const counts = useMemo(() => {
    const items = all.data?.items ?? [];
    const archived = items.filter((item) => item.status === "archived").length;
    return { active: items.length - archived, all: items.length, archived };
  }, [all.data]);
  const rows = useMemo(() => {
    const items = all.data?.items ?? [];
    return tab === "all" ? items : items.filter((item) => (tab === "archived" ? item.status === "archived" : item.status !== "archived"));
  }, [all.data, tab]);

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Strategies"
        actions={
          <>
            {waiting > 0 ? (
              <Button variant="outline" asChild>
                <Link href="/strategies/approvals">
                  {waiting} to approve
                </Link>
              </Button>
            ) : null}
            <Button variant="outline" asChild>
              <Link href="/strategies/new">New code strategy</Link>
            </Button>
            <Button asChild>
              <Link href="/options">
                <PlusIcon className="size-4" aria-hidden />
                Build options
              </Link>
            </Button>
          </>
        }
      />
      <div>
        <div role="tablist" aria-label="Strategy filter" className="flex gap-0.5 border-b">
          {TABS.map((item) => (
            <button
              key={item.value}
              type="button"
              role="tab"
              aria-selected={tab === item.value}
              onClick={() => setTab(item.value)}
              className={cn(
                "-mb-px border-b-2 px-3 py-2 text-[13px] font-medium whitespace-nowrap max-sm:py-3",
                tab === item.value ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              {item.label}
              <span className="ml-1.5 text-[11px] text-dim tabular-nums">{all.data ? counts[item.value] : ""}</span>
            </button>
          ))}
        </div>
        <Surface className="@container mt-3 rounded-none border-x-0 bg-transparent">
          {all.isLoading ? (
            <LoadingRows rows={4} />
          ) : !all.data ? (
            <LoadError what="your strategies" onRetry={() => void all.refetch()} />
          ) : rows.length === 0 ? (
            <Empty title="None" />
          ) : (
            <>
              <div aria-hidden className={cn("hidden gap-x-4 border-b px-3 py-1.5 text-xs text-dim @3xl:grid", GRID)}>
                <span>Strategy</span>
                <span className="text-right">Setups</span>
                <span className="text-right">Open</span>
                <span className="text-right">P&amp;L today</span>
                <span className="text-right">Total</span>
                <span className="text-right">Win</span>
                <span>State</span>
              </div>
              <ul aria-label="Strategies">
                {rows.map((idea) => (
                  <IdeaLine key={idea.id} idea={idea} />
                ))}
              </ul>
            </>
          )}
        </Surface>
      </div>
    </div>
  );
}
