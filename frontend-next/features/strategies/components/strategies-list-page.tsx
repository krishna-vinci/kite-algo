"use client";

import Link from "next/link";
import { MoreHorizontalIcon, PlusIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { Empty, LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { ModeChip } from "@/components/shared/mode-chip";
import { Stat, StatGrid } from "@/components/shared/stat-grid";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { ApprovalReference, referenceLength } from "@/features/strategies/components/approval-reference";
import { EditExitsSheet } from "@/features/strategies/components/edit-exits-sheet";
import { ExitNowDialog } from "@/features/strategies/components/exit-now-dialog";
import { Pnl, StateLabel, TypeChip } from "@/features/strategies/components/strategy-parts";
import {
  useArchiveActions,
  useBulkAction,
  useDecideApproval,
  usePauseResume,
  useStrategiesV2,
} from "@/features/strategies/hooks/use-strategies-v2";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import {
  TABS,
  filterRows,
  nearestExitText,
  rowActions,
  sortRows,
  outcomeShort,
  rowDetail,
  stateView,
  stripFigures,
  tabCounts,
  type KindFilter,
  type ModeFilter,
} from "@/features/strategies/lib/v2-model";
import { rupees } from "@/lib/format";
import { usePortfolio } from "@/lib/owner/queries";
import type { StrategyRowV2, StrategyTab } from "@/lib/owner/strategies-v2";
import { cn } from "@/lib/utils";

const MODE_OPTIONS: { value: ModeFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "live", label: "Real money" },
  { value: "practice", label: "Practice" },
];

const KIND_OPTIONS: { value: KindFilter; label: string }[] = [
  { value: "all", label: "All kinds" },
  { value: "options_trade", label: "Options trade" },
  { value: "code", label: "Code" },
];

// One grid on a wide list, a short stack when the list itself is narrow (it follows the list, not the window).
const ROW_GRID =
  "grid grid-cols-[24px_minmax(0,1fr)_auto] gap-x-3 gap-y-2 @4xl:grid-cols-[24px_minmax(0,1.5fr)_minmax(0,1.15fr)_92px_minmax(0,0.9fr)_278px]";
const AT_WIDE = "@4xl:col-auto @4xl:row-auto";

function Segment<T extends string>({
  label,
  value,
  options,
  onChange,
}: Readonly<{ label: string; value: T; options: { value: T; label: string }[]; onChange: (value: T) => void }>) {
  return (
    <div role="group" aria-label={label} className="inline-flex items-center gap-0.5 rounded-md bg-secondary p-0.5">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "h-7 rounded-[5px] px-2.5 text-[13px] whitespace-nowrap max-sm:h-8",
            value === option.value ? "bg-card font-medium text-foreground ring-1 ring-border" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

function Strip({
  rows,
  mode,
  loading,
  onReview,
}: Readonly<{ rows: StrategyRowV2[]; mode: ModeFilter; loading: boolean; onReview: () => void }>) {
  const portfolio = usePortfolio();
  const figures = useMemo(() => stripFigures(rows, mode), [rows, mode]);
  const funds = portfolio.data?.funds;
  const scope = figures.scope === "live" ? "Real-money strategies only" : "Practice strategies only";
  const cell = "px-3 py-2 sm:px-4 sm:py-3";
  if (loading) {
    return (
      <StatGrid columns="five" label="Summary">
        {["P&L today", "Account funds in use", "Open strategies", "Approvals waiting", "Needs action"].map((label, index) => (
          <Stat key={label} label={label} loading className={cn(cell, index === 4 && "col-span-2 lg:col-span-1")}>
            {null}
          </Stat>
        ))}
      </StatGrid>
    );
  }
  return (
    <StatGrid columns="five" label="Summary">
      <Stat className={cell} label="P&L today" note={`${scope}${figures.unknown > 0 ? `, ${figures.unknown} not known` : ""}`}>
        <Pnl value={figures.pnlToday} />
      </Stat>
      <Stat
        className={cell}
        label="Account funds in use"
        note={funds ? `${rupees(funds.available)} free` : portfolio.isError ? "Not known right now" : "Loading"}
      >
        {funds ? rupees(funds.used) : <span className="text-dim">–</span>}
      </Stat>
      <Stat className={cell} label="Open strategies" note={figures.scope === "live" ? "Real money" : "Practice"}>
        {figures.holding}
      </Stat>
      <Stat className={cell} label="Approvals waiting" note={figures.approvals > 0 ? "Waiting for your yes or no" : "Nothing to approve"}>
        {figures.approvals}
        {figures.approvals > 0 ? (
          <Button size="xs" variant="outline" onClick={onReview}>
            Review
          </Button>
        ) : null}
      </Stat>
      <Stat
        label="Needs action"
        className={cn(cell, "col-span-2 lg:col-span-1 max-sm:flex max-sm:items-center max-sm:gap-2 max-sm:[&>dd]:flex max-sm:[&>dd]:items-center max-sm:[&>dd]:gap-2")}
        note={
          figures.needsAction > 0 ? (
            "Open the red rows"
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <span aria-hidden className={cn("size-1.5 rounded-full", figures.approvals > 0 ? "bg-warn" : "bg-gain")} />
              {figures.approvals > 0 ? "No issues besides approvals" : "Nothing needs you"}
            </span>
          )
        }
      >
        <span className={cn(figures.needsAction > 0 && "text-loss")}>{figures.needsAction}</span>
      </Stat>
    </StatGrid>
  );
}

type RowHandlers = {
  onDecide: (row: StrategyRowV2, decision: "approve" | "reject") => void;
  onExit: (row: StrategyRowV2) => void;
  onEdit: (row: StrategyRowV2) => void;
  onPause: (row: StrategyRowV2, enabled: boolean) => void;
  onArchive: (row: StrategyRowV2) => void;
  onUnarchive: (row: StrategyRowV2) => void;
  busy: string | null;
};

function RowActions({ row, handlers }: Readonly<{ row: StrategyRowV2; handlers: RowHandlers }>) {
  const actions = rowActions(row);
  const requestRef = row.pending_approval ? `request-${row.pending_approval.request_id}` : undefined;
  const approvalLabel = row.mode === "live" ? "Approve with real money" : "Approve practice";
  const busy = handlers.busy === row.strategy_id;
  const href = `/strategies/${encodeURIComponent(row.strategy_id)}`;
  return (
    <div className="flex flex-wrap items-center gap-1.5 @4xl:flex-nowrap @4xl:justify-end">
      {actions.approve ? (
        <Button
          size="sm"
          disabled={busy}
          onClick={() => handlers.onDecide(row, "approve")}
          aria-describedby={requestRef}
          aria-label={`${approvalLabel}: ${row.name}`}
          className={cn("h-auto min-h-8 whitespace-normal text-left", row.mode === "live" && "bg-live text-primary-foreground hover:bg-live/90")}
        >
          {approvalLabel}
        </Button>
      ) : null}
      {actions.reject ? (
        <Button size="sm" variant="outline" disabled={busy} onClick={() => handlers.onDecide(row, "reject")} aria-describedby={requestRef} aria-label={`Reject ${row.name}`}>
          Reject
        </Button>
      ) : null}
      {actions.exit ? (
        <Button size="sm" variant="outline" className="border-loss text-loss hover:text-loss" onClick={() => handlers.onExit(row)} aria-label={`Exit ${row.name} now`}>
          Exit now
        </Button>
      ) : null}
      {actions.pause ? (
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => handlers.onPause(row, actions.pause === "resume")}
          aria-label={`${actions.pause === "pause" ? "Pause" : "Resume"} ${row.name}`}
        >
          {actions.pause === "pause" ? "Pause" : "Resume"}
        </Button>
      ) : null}
      {actions.edit === "exits" ? (
        <Button size="sm" variant="outline" onClick={() => handlers.onEdit(row)} aria-label={`Edit exits of ${row.name}`}>
          Edit
        </Button>
      ) : null}
      {actions.edit === "settings" ? (
        <Button size="sm" variant="outline" asChild>
          <Link href={`${href}?tab=schedule`} aria-label={`Edit settings of ${row.name}`}>
            Edit
          </Link>
        </Button>
      ) : null}
      {actions.unarchive ? (
        <Button size="sm" variant="outline" disabled={busy} onClick={() => handlers.onUnarchive(row)}>
          Unarchive
        </Button>
      ) : null}
      {actions.journal ? (
        <Button size="sm" variant="outline" asChild>
          <Link href="/journal">Journal entry</Link>
        </Button>
      ) : null}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="sm" variant="ghost" aria-label={`More actions for ${row.name}`}>
            <MoreHorizontalIcon className="size-4" aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem asChild>
            <Link href={href}>Open</Link>
          </DropdownMenuItem>
          {row.tab !== "archived" ? (
            <DropdownMenuItem
              disabled={!actions.archive.enabled}
              onSelect={() => handlers.onArchive(row)}
              title={actions.archive.reason}
            >
              Archive
              {!actions.archive.enabled ? <span className="text-xs text-dim">{actions.archive.reason}</span> : null}
            </DropdownMenuItem>
          ) : null}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

function ListRow({
  row,
  refLength,
  selected,
  onSelect,
  handlers,
}: Readonly<{ row: StrategyRowV2; refLength: number; selected: boolean; onSelect: (checked: boolean) => void; handlers: RowHandlers }>) {
  const view = stateView(row);
  const done = row.tab === "done";
  // Only something held has an exit ahead of it.
  const exit = done || row.tab === "archived" || row.holdings.length === 0 ? "" : nearestExitText(row.nearest_exit);
  const outcome = done ? outcomeShort(row) : "";
  const approval = row.pending_approval;
  return (
    <li
      className={cn(
        "border-b border-l-2 border-l-transparent px-2 py-3 last:border-b-0 hover:bg-secondary/40",
        ROW_GRID,
        view.tone === "red" && "border-l-loss",
        view.tone === "wait" && "border-l-warn",
        selected && "bg-secondary/40",
      )}
      data-testid={`strategy-${row.strategy_id}`}
    >
      <div className="col-start-1 row-start-1 pt-0.5 @4xl:col-auto @4xl:row-auto">
        <input
          type="checkbox"
          checked={selected}
          onChange={(event) => onSelect(event.target.checked)}
          aria-label={`Select ${row.name}`}
          className="size-4 accent-[var(--text)]"
        />
      </div>

      <div className="col-start-2 row-start-1 min-w-0 @4xl:col-auto @4xl:row-auto">
        <Link href={`/strategies/${encodeURIComponent(row.strategy_id)}`} className="font-medium break-words hover:underline">
          {row.name}
        </Link>
        <div className="mt-1 flex flex-wrap items-center gap-1.5">
          <TypeChip kind={row.type} />
          <ModeChip mode={row.mode} />
        </div>
      </div>

      <div
        className={cn("col-span-2 col-start-2 row-start-2 flex min-w-0 flex-wrap items-center gap-x-2", AT_WIDE)}
        title={rowDetail(row)}
        data-testid={`state-${row.strategy_id}`}
      >
        <StateLabel tone={view.tone}>{view.label}</StateLabel>
        {outcome ? <span className="text-[13px] text-muted-foreground">{outcome}</span> : null}
        {approval ? <ApprovalReference id={approval.request_id} length={refLength} /> : null}
        {approval?.max_loss_inr != null ? (
          <span className="text-xs text-muted-foreground">Max loss {rupees(approval.max_loss_inr)}</span>
        ) : null}
      </div>

      <div className="col-start-3 row-start-1 text-right @4xl:col-auto @4xl:row-auto">
        {row.pnl.today == null && row.pnl.total == null ? (
          <span className="text-dim">–</span>
        ) : (
          <>
            <div className="text-xs text-dim @4xl:hidden">Today</div>
            <div>
              <Pnl value={row.pnl.today} />
            </div>
            <div className="text-xs text-muted-foreground tabular-nums">
              total <Pnl value={row.pnl.total} className="text-xs" />
            </div>
          </>
        )}
      </div>

      <div
        className={cn(
          "col-span-2 col-start-2 row-start-3 min-w-0 text-[13px] break-words text-muted-foreground",
          !exit && "hidden @4xl:block",
          AT_WIDE,
        )}
      >
        {exit ? (
          <>
            <span className="text-dim @4xl:hidden">Nearest exit · </span>
            {exit}
          </>
        ) : (
          <span className="text-dim">–</span>
        )}
      </div>

      <div className={cn("col-span-2 col-start-2 row-start-4", AT_WIDE)}>
        <RowActions row={row} handlers={handlers} />
      </div>
    </li>
  );
}

export function StrategiesListPage() {
  const overview = useStrategiesV2();
  const archive = useArchiveActions();
  const bulk = useBulkAction();
  const pause = usePauseResume();
  const decide = useDecideApproval();

  const [tab, setTab] = useState<StrategyTab>("active");
  const [mode, setMode] = useState<ModeFilter>("all");
  const [kind, setKind] = useState<KindFilter>("all");
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState<string | null>(null);
  const [exiting, setExiting] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);

  const rows = useMemo(() => overview.data?.strategies ?? [], [overview.data]);
  const shown = useMemo(() => filterRows(rows, mode, kind), [rows, mode, kind]);
  const counts = useMemo(() => tabCounts(shown), [shown]);
  const inTab = useMemo(() => sortRows(shown.filter((row) => row.tab === tab)), [shown, tab]);
  const refLength = referenceLength(inTab.flatMap((row) => row.pending_approval ? [row.pending_approval.request_id] : []));
  const tabInfo = TABS.find((item) => item.value === tab) ?? TABS[0];
  const exitRow = rows.find((row) => row.strategy_id === exiting) ?? null;
  const editRow = rows.find((row) => row.strategy_id === editing) ?? null;
  const selectedIds = [...selected].filter((id) => inTab.some((row) => row.strategy_id === id));

  async function guard(id: string, work: () => Promise<void>) {
    setBusy(id);
    try {
      await work();
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    } finally {
      setBusy(null);
    }
  }

  const handlers: RowHandlers = {
    busy,
    onExit: (row) => setExiting(row.strategy_id),
    onEdit: (row) => setEditing(row.strategy_id),
    onDecide: (row, decision) =>
      void guard(row.strategy_id, async () => {
        await decide.mutateAsync({ row, decision });
        toast.success(decision === "approve" ? `Approved ${row.name}. Check strategy activity for updates.` : "Rejected. Nothing was sent.");
      }),
    onPause: (row, enabled) =>
      void guard(row.strategy_id, async () => {
        await pause.mutateAsync({ strategyId: row.strategy_id, enabled });
        toast.success(
          enabled
            ? `Resumed ${row.name}.`
            : `Paused ${row.name}. ${row.holdings.length > 0 ? "Its exit rules keep running." : "It will not run until you resume it."}`,
        );
      }),
    onArchive: (row) =>
      void guard(row.strategy_id, async () => {
        await archive.archive.mutateAsync(row.strategy_id);
        toast.success(`Archived ${row.name}. Find it under Archived.`);
      }),
    onUnarchive: (row) =>
      void guard(row.strategy_id, async () => {
        await archive.unarchive.mutateAsync(row.strategy_id);
        toast.success(`Unarchived ${row.name}. Its schedule stays off until you turn it on.`);
      }),
  };

  function toggle(id: string, checked: boolean) {
    const next = new Set(selected);
    if (checked) next.add(id);
    else next.delete(id);
    setSelected(next);
  }

  async function runBulk(action: "archive" | "pause" | "resume") {
    try {
      const { results } = await bulk.mutateAsync({ action, ids: selectedIds });
      const done = results.filter((result) => result.ok).length;
      const failed = results.filter((result) => !result.ok);
      const verb = action === "archive" ? "Archived" : action === "pause" ? "Paused" : "Resumed";
      const skipped = failed.length > 0 ? ` Skipped ${failed.length}: ${failed[0].message ?? "not allowed right now"}` : "";
      (failed.length > 0 && done === 0 ? toast.error : toast.success)(`${verb} ${done}.${skipped}`);
      setSelected(new Set());
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  function goToApproval() {
    setTab("active");
    setMode("all");
    setKind("all");
    window.setTimeout(() => {
      const first = document.querySelector<HTMLButtonElement>('[aria-label^="Approve "]');
      first?.scrollIntoView({ block: "center" });
      first?.focus();
    }, 0);
  }

  return (
    <div className="flex flex-col gap-3 sm:gap-5">
      <PageHeader
        title="Strategies"
        actions={
          <Button asChild size="sm">
            <Link href="/strategies/new">
              <PlusIcon className="size-4" aria-hidden />
              New strategy
            </Link>
          </Button>
        }
      />

      {overview.isLoading || overview.data ? (
        <Strip rows={rows} mode={mode} loading={overview.isLoading} onReview={goToApproval} />
      ) : null}

      <div>
        <div role="tablist" aria-label="Strategy state" className="flex gap-0.5 overflow-x-auto border-b [scrollbar-width:none]">
          {TABS.map((item) => (
            <button
              key={item.value}
              type="button"
              role="tab"
              id={`strategy-tab-${item.value}`}
              aria-selected={tab === item.value}
              aria-controls="strategy-list"
              onClick={() => setTab(item.value)}
              className={cn(
                "-mb-px border-b-2 px-3 py-2 text-[13px] font-medium whitespace-nowrap max-sm:py-3",
                tab === item.value ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              {item.label}
              <span className="ml-1.5 text-[11px] text-dim tabular-nums">{overview.data ? counts[item.value] : ""}</span>
            </button>
          ))}
        </div>

        <div className="my-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 sm:my-3">
          <Segment label="Money" value={mode} options={MODE_OPTIONS} onChange={setMode} />
          <Segment label="Kind" value={kind} options={KIND_OPTIONS} onChange={setKind} />
          <span className="hidden flex-1 sm:block" />
          <span className="basis-full text-xs text-dim sm:basis-auto">Results are before brokerage, taxes and other charges.</span>
        </div>

        {selectedIds.length > 0 ? (
          <div role="region" aria-label="Bulk actions" className="mb-2 flex flex-wrap items-center gap-2 rounded-md border bg-secondary/50 px-3 py-1.5 text-[13px]">
            <b>{selectedIds.length} selected</b>
            <Button size="sm" variant="outline" onClick={() => void runBulk("archive")} disabled={bulk.isPending}>
              Archive
            </Button>
            {tab === "paused" ? (
              <Button size="sm" variant="outline" onClick={() => void runBulk("resume")} disabled={bulk.isPending}>
                Resume
              </Button>
            ) : (
              <Button size="sm" variant="outline" onClick={() => void runBulk("pause")} disabled={bulk.isPending}>
                Pause
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
              Clear
            </Button>
          </div>
        ) : null}

        <Surface className="@container rounded-none border-x-0 border-b-0 bg-transparent">
          <div id="strategy-list" role="tabpanel" aria-labelledby={`strategy-tab-${tab}`}>
            {overview.isLoading ? (
              <LoadingRows rows={4} />
            ) : !overview.data ? (
              <LoadError what="your strategies" onRetry={() => void overview.refetch()} />
            ) : rows.length === 0 ? (
              <Empty
                title="No strategies yet"
                action={
                  <Button asChild>
                    <Link href="/strategies/new">New strategy</Link>
                  </Button>
                }
              >
                Start with a ready-made example in practice mode. It uses real prices and no money.
              </Empty>
            ) : inTab.length === 0 ? (
              <Empty title={tabInfo.empty}>Try changing the filters above.</Empty>
            ) : (
              <>
                <div aria-hidden className={cn(ROW_GRID, "hidden border-b px-2 py-1.5 text-xs text-dim @4xl:grid")}>
                  <span />
                  <span>Strategy</span>
                  <span>State</span>
                  <span className="text-right">P&amp;L today</span>
                  <span>Nearest exit</span>
                  <span />
                </div>
                <ul>
                  {inTab.map((row) => (
                    <ListRow
                      key={row.strategy_id}
                      refLength={refLength}
                      row={row}
                      selected={selected.has(row.strategy_id)}
                      onSelect={(checked) => toggle(row.strategy_id, checked)}
                      handlers={handlers}
                    />
                  ))}
                </ul>
              </>
            )}
            {overview.data && overview.isError ? (
              <p className="px-2 py-2 text-xs text-warn">Could not refresh. Showing the last values.</p>
            ) : null}
          </div>
        </Surface>
      </div>

      <ExitNowDialog row={exitRow} onOpenChange={(open) => !open && setExiting(null)} />
      <EditExitsSheet row={editRow} onOpenChange={(open) => !open && setEditing(null)} />
    </div>
  );
}
