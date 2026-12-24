"use client";

import Link from "next/link";
import { ChevronRightIcon } from "lucide-react";
import { useMemo, useState } from "react";

import { ModeChip } from "@/components/shared/mode-chip";
import { Button } from "@/components/ui/button";
import { useRunDrawer } from "@/features/ideas/components/run-drawer";
import { useSetupIndex, type SetupInfo } from "@/features/ideas/hooks/use-ideas";
import { DeckState } from "@/features/deck/components/deck-parts";
import { EditExitsSheet } from "@/features/strategies/components/edit-exits-sheet";
import { ExitNowDialog } from "@/features/strategies/components/exit-now-dialog";
import { PositionTable } from "@/features/strategies/components/options-overview";
import { Pnl, StateLabel } from "@/features/strategies/components/strategy-parts";
import { dockRows, nearestExitText, rowActions, stateView } from "@/features/strategies/lib/v2-model";
import { units } from "@/lib/format";
import type { StrategiesOverviewV2, StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { Portfolio, PortfolioPosition } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

type Query = { data: StrategiesOverviewV2 | undefined; isLoading: boolean; error: unknown; refetch: () => unknown };

// A wide dock is one grid; a narrow one (a phone, or a small laptop window) stacks each row. It follows the dock's own width.
const GRID =
  "grid grid-cols-[28px_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 @4xl:grid-cols-[28px_minmax(0,1.4fr)_86px_86px_minmax(0,1.1fr)_minmax(0,0.8fr)_220px]";
const AT_WIDE = "@4xl:col-auto @4xl:row-auto";

function manualPositions(portfolio: Portfolio | undefined): PortfolioPosition[] {
  return (portfolio?.positions ?? []).filter((position) => position.quantity !== 0 && position.strategies.length === 0);
}

function sum(values: (number | null | undefined)[]): number | null {
  const known = values.filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  return known.length === 0 ? null : known.reduce((total, value) => total + value, 0);
}

function Label({ children }: Readonly<{ children: string }>) {
  return <span className="text-xs text-dim @4xl:hidden">{children}</span>;
}

function DockRow({
  row,
  expanded,
  onToggle,
  onExit,
  onEdit,
  info,
}: Readonly<{ row: StrategyRowV2; expanded: boolean; onToggle: () => void; onExit: () => void; onEdit: () => void; info: SetupInfo | undefined }>) {
  const { openRun } = useRunDrawer();
  const title = info ? `${info.ideaName} · ${info.setup.label}` : row.name;
  const view = stateView(row);
  const actions = rowActions(row);
  const href = `/strategies/${encodeURIComponent(row.strategy_id)}`;
  const exit = nearestExitText(row.nearest_exit);
  return (
    <>
      <li className={cn("border-b px-4 py-2 lg:px-5", GRID)} data-testid={`dock-${row.strategy_id}`}>
        <div className="col-start-1 row-start-1 @4xl:col-auto @4xl:row-auto">
          <button
            type="button"
            aria-expanded={expanded}
            aria-label={`Show legs of ${title}`}
            onClick={onToggle}
            className="inline-flex size-6 items-center justify-center rounded text-muted-foreground hover:bg-secondary hover:text-foreground"
          >
            <ChevronRightIcon className={cn("size-3.5 transition-transform", expanded && "rotate-90")} aria-hidden />
          </button>
        </div>
        <div className="col-start-2 row-start-1 min-w-0 @4xl:col-auto @4xl:row-auto">
          <button
            type="button"
            onClick={() => openRun({ environment: row.mode === "live" ? "live" : "paper", strategyId: row.strategy_id })}
            className="text-left text-[13px] font-medium break-words hover:underline"
          >
            {title}
          </button>{" "}
          <span className="inline-flex items-center gap-1.5 align-middle">
            <ModeChip mode={row.mode} />
          </span>
        </div>
        <div className={cn("col-start-3 row-start-1 text-right text-[13px] tabular-nums", AT_WIDE)}>
          <Pnl value={row.pnl.today} />
          <Label> today</Label>
        </div>
        <div className={cn("col-start-3 row-start-2 text-right text-[13px] tabular-nums", AT_WIDE)}>
          <Pnl value={row.pnl.total} />
          <Label> total</Label>
        </div>
        <div className={cn("col-span-2 col-start-2 row-start-3 min-w-0 text-[13px] text-muted-foreground empty:hidden", AT_WIDE)}>{exit}</div>
        <div className={cn("col-start-2 row-start-2 text-[13px]", AT_WIDE)}>
          <StateLabel tone={view.tone}>{view.label}</StateLabel>
        </div>
        <div className={cn("col-span-2 col-start-2 row-start-4 mt-1 flex flex-wrap gap-1.5 @4xl:mt-0 @4xl:justify-end", AT_WIDE)}>
          {actions.edit === "exits" ? (
            <Button size="sm" variant="outline" onClick={onEdit} aria-label={`Edit exits of ${title}`}>
              Edit
            </Button>
          ) : actions.edit === "settings" ? (
            <Button size="sm" variant="outline" asChild>
              <Link href={`${href}?tab=schedule`} aria-label={`Edit setup of ${title}`}>
                Edit
              </Link>
            </Button>
          ) : null}
          {actions.exit || actions.exiting ? (
            <Button
              size="sm"
              variant="outline"
              className="border-loss text-loss hover:text-loss"
              onClick={onExit}
              disabled={actions.exiting}
              aria-label={`Exit ${title} now`}
            >
              Exit now
            </Button>
          ) : null}
          <Button size="sm" variant="outline" asChild>
            <Link href={info ? `${href}?idea=${encodeURIComponent(info.ideaId)}` : href}>Setup</Link>
          </Button>
        </div>
      </li>
      {expanded ? (
        <li className="border-b bg-secondary/30 px-4 py-2 pl-14 lg:px-5 lg:pl-14">
          {row.holdings.length > 0 ? (
            <div className="max-w-[560px]">
              <PositionTable row={row} />
            </div>
          ) : (
            <p className="py-1 text-[13px] text-muted-foreground">It holds nothing right now.</p>
          )}
        </li>
      ) : null}
    </>
  );
}

function ManualRow({ positions }: Readonly<{ positions: PortfolioPosition[] }>) {
  const names = positions.slice(0, 3).map((position) => `${position.symbol} ${units(position.quantity)}`);
  return (
    <li className={cn("border-b px-4 py-2 lg:px-5", GRID)} data-testid="dock-manual">
      <span className="col-start-1 row-start-1 @4xl:col-auto @4xl:row-auto" />
      <div className="col-start-2 row-start-1 min-w-0 @4xl:col-auto @4xl:row-auto">
        <span className="text-[13px] font-medium">Not from a strategy</span>
        <p className="text-xs text-muted-foreground">
          {positions.length} {positions.length === 1 ? "position" : "positions"} bought by hand in Kite: {names.join(", ")}
          {positions.length > 3 ? ` and ${positions.length - 3} more` : ""}. No exit rules from this app.
        </p>
      </div>
      <div className={cn("col-start-3 row-start-1 text-right text-[13px] tabular-nums", AT_WIDE)}>
        <Pnl value={sum(positions.map((position) => position.day_pnl))} />
        <Label> today</Label>
      </div>
      <div className={cn("col-start-3 row-start-2 text-right text-[13px] tabular-nums", AT_WIDE)}>
        <Pnl value={sum(positions.map((position) => position.pnl))} />
        <Label> total</Label>
      </div>
      <div className={cn("hidden @4xl:block", AT_WIDE)}>–</div>
      <div className={cn("col-start-2 row-start-2 text-[13px] text-dim", AT_WIDE)}>Manual</div>
      <div className={cn("col-span-2 col-start-2 row-start-3 mt-1 flex @4xl:mt-0 @4xl:justify-end", AT_WIDE)}>
        <Button size="sm" variant="outline" asChild>
          <Link href="/portfolio">Open in Portfolio</Link>
        </Button>
      </div>
    </li>
  );
}

/**
 * One row per active strategy: result, nearest exit, state, and the buttons that matter (Edit, Exit now, Open).
 * Legs show only when a row is opened. Positions bought by hand in Kite sit in one "Not from a strategy" row.
 */
export function StrategiesTab({ query, portfolio }: Readonly<{ query: Query; portfolio: Portfolio | undefined; compact?: boolean }>) {
  const rows = useMemo(() => dockRows(query.data?.strategies ?? []), [query.data]);
  const manual = useMemo(() => manualPositions(portfolio), [portfolio]);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const [exiting, setExiting] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const { index } = useSetupIndex();
  const all = query.data?.strategies ?? [];

  function toggle(id: string) {
    const next = new Set(open);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setOpen(next);
  }

  return (
    <div className="@container">
      <DeckState query={query} empty={() => false} emptyText="">
        {() => (
          <>
            <div aria-hidden className={cn(GRID, "hidden border-b px-4 py-1.5 text-xs text-dim lg:px-5 @4xl:grid")}>
              <span />
              <span>Run</span>
              <span className="text-right">P&amp;L today</span>
              <span className="text-right">Total</span>
              <span>Nearest exit</span>
              <span>State</span>
              <span />
            </div>
            {rows.length === 0 ? <p className="border-b p-3 text-[13px] text-muted-foreground">No open runs.</p> : null}
            <ul aria-label="Open runs">
              {rows.map((row) => (
                <DockRow
                  key={row.strategy_id}
                  row={row}
                  expanded={open.has(row.strategy_id)}
                  onToggle={() => toggle(row.strategy_id)}
                  onExit={() => setExiting(row.strategy_id)}
                  onEdit={() => setEditing(row.strategy_id)}
                  info={index.get(row.strategy_id)}
                />
              ))}
              {manual.length > 0 ? <ManualRow positions={manual} /> : null}
            </ul>
          </>
        )}
      </DeckState>
      <ExitNowDialog row={all.find((row) => row.strategy_id === exiting) ?? null} onOpenChange={(next) => !next && setExiting(null)} />
      <EditExitsSheet row={all.find((row) => row.strategy_id === editing) ?? null} onOpenChange={(next) => !next && setEditing(null)} />
    </div>
  );
}
