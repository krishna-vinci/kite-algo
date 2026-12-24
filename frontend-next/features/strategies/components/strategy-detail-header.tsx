"use client";

import Link from "next/link";
import { useStrategyLinks } from "@/features/ideas/hooks/use-strategy-links";
import { ChevronLeftIcon } from "lucide-react";
import { toast } from "sonner";

import { ModeChip } from "@/components/shared/mode-chip";
import { PageHeader } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { StrategySectionLink } from "@/features/strategies/components/strategy-tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { Pnl, StateLabel, TypeChip } from "@/features/strategies/components/strategy-parts";
import { useArchiveActions, usePauseResume } from "@/features/strategies/hooks/use-strategies-v2";
import { hostedErrorMessage } from "@/features/strategies/lib/format";
import { authorityLabel, executionModeLabel } from "@/features/strategies/lib/modes";
import { rowActions, stateView } from "@/features/strategies/lib/v2-model";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { SetupInfo } from "@/features/ideas/hooks/use-ideas";
import { lotsText } from "@/features/ideas/lib/model";
import { dayAndTime } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";
import type { ReactNode } from "react";

/**
 * The top of a strategy page: name and chips, one strip with its state and P&L, and the actions that matter:
 * Exit now, Pause or Resume, Edit exits, Run now, Archive. `fallbackActions` show when the live figures cannot be read,
 * so the owner is never left without a way to stop or switch it off.
 */
export function StrategyDetailHeader({
  name,
  description,
  mode,
  row,
  loading,
  failed,
  onRetry,
  onExit,
  onEdit,
  runControl,
  stopControl,
  fallbackActions,
  setup,
}: Readonly<{
  /** The strategy and setup this page belongs to, when known. It sets the title, the crumbs and the figures. */
  setup?: SetupInfo | null;
  name: string;
  description: string | null | undefined;
  mode: string;
  row: StrategyRowV2 | undefined;
  loading: boolean;
  failed: boolean;
  onRetry: () => void;
  onExit: () => void;
  onEdit: () => void;
  /** Run now, or Stop this run while one is going. Code strategies only. */
  runControl: ReactNode;
  /** Stop for a run still going on a non-code strategy (an options trade with nothing held yet). */
  stopControl?: ReactNode;
  fallbackActions: ReactNode;
}>) {
  const links = useStrategyLinks();
  const now = useNow();
  const pause = usePauseResume();
  const archive = useArchiveActions();
  const actions = row ? rowActions(row) : null;
  const view = row ? stateView(row) : null;
  const authority = authorityLabel(row?.authorization_mode);
  // Keep the two amounts and timestamp together. The overview can lag the single strategy
  // during a refresh, but still owns unavailable results while fills are reconciling.
  const mark = setup?.setup;
  const title = mark?.label ?? name;
  const detail = setup
    ? [lotsText(setup.setup.lots), row?.next_run_text].filter(Boolean).join(" · ")
    : row?.next_run_text || description;
  const pnl = row && mark?.id === row.strategy_id && mark.mode === row.mode &&
    row.pnl.today != null && row.pnl.total != null && mark.pnl_today != null && mark.pnl_total != null &&
    mark.as_of && (!row.pnl.as_of || Date.parse(mark.as_of) >= Date.parse(row.pnl.as_of))
    ? { today: mark.pnl_today, total: mark.pnl_total, as_of: mark.as_of }
    : row?.pnl;

  async function togglePause() {
    if (!row || !actions?.pause) return;
    const enabled = actions.pause === "resume";
    try {
      await pause.mutateAsync({ strategyId: row.strategy_id, enabled });
      toast.success(
        enabled ? `Resumed ${row.name}.` : `Paused ${row.name}. ${row.holdings.length > 0 ? "Its exit rules keep running." : "It will not run until you resume it."}`,
      );
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  async function toggleArchive() {
    if (!row || !actions) return;
    if (row.tab === "archived") {
      try {
        await archive.unarchive.mutateAsync(row.strategy_id);
        toast.success(`Unarchived ${row.name}. Its schedule stays off until you turn it on.`);
      } catch (error) {
        toast.error(hostedErrorMessage(error));
      }
      return;
    }
    if (!actions.archive.enabled) {
      toast.error(actions.archive.reason ?? "Exit first.");
      return;
    }
    try {
      await archive.archive.mutateAsync(row.strategy_id);
      toast.success(`Archived ${row.name}. Find it under Archived on the Strategies page.`);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <div>
        <nav aria-label="Back to strategies" className="mb-2 flex items-center gap-1 text-muted-foreground">
          <Link href={links.list} className="inline-flex shrink-0 items-center gap-1 hover:text-foreground">
            <ChevronLeftIcon className="size-4" aria-hidden />
            Strategies
          </Link>
          {setup ? (
            <>
              <span aria-hidden>/</span>
              <Link href={links.detail(`/strategies/ideas/${encodeURIComponent(setup.ideaId)}`)} className="truncate hover:text-foreground hover:underline">
                {setup.ideaName === title ? "All setups" : setup.ideaName}
              </Link>
            </>
          ) : null}
        </nav>
        <PageHeader
          title={title}
          badge={
            <span className="flex flex-wrap items-center gap-1.5">
              {row ? <TypeChip kind={row.type} /> : null}
              <ModeChip mode={mode} />
              {authority ? (
                <span className="text-[13px] text-muted-foreground" title="The selected mode. Money, under Manage, shows whether a permission is active.">
                  {authority}
                </span>
              ) : null}
            </span>
          }
          description={detail !== title ? detail : undefined}
        />
      </div>

      {loading ? (
        <Skeleton className="h-18 w-full" />
      ) : row && view && pnl ? (
        <dl
          className="grid grid-cols-2 gap-x-6 gap-y-2 border-y py-3 tabular-nums sm:flex sm:flex-wrap sm:gap-x-10"
          aria-label="Result of this setup"
        >
          <div className="max-sm:col-span-2 max-sm:flex max-sm:items-center max-sm:gap-2">
            <dt className="text-xs text-muted-foreground max-sm:sr-only">State</dt>
            <dd className="flex items-center sm:min-h-7">
              <StateLabel tone={view.tone}>{view.label}</StateLabel>
            </dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">P&amp;L today</dt>
            <dd className="text-xl font-semibold">
              <Pnl value={pnl.today} />
            </dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Total P&amp;L</dt>
            <dd className="text-xl font-semibold">
              <Pnl value={pnl.total} />
            </dd>
          </div>
          <div className="text-xs text-muted-foreground max-sm:col-span-2 sm:ml-auto sm:self-end">
            <dt className="sr-only">P&amp;L basis</dt>
            <dd>
              <span className={row.mode === "live" ? "font-medium text-live" : "font-medium"}>{executionModeLabel(row.mode)}</span>
              {" P&L before charges · "}
              {pnl.as_of ? `As of ${dayAndTime(pnl.as_of, now)}` : "Update time not known"}
            </dd>
          </div>
        </dl>
      ) : null}

      {row && actions ? (
        <div className="flex flex-wrap gap-2">
          {actions.exit || actions.exiting ? (
            <Button
              variant="outline"
              className="border-loss text-loss hover:text-loss"
              onClick={onExit}
              disabled={actions.exiting}
              title={`Closes what this strategy holds in its ${executionModeLabel(row.mode)} book`}
            >
              {actions.exiting ? "Exiting" : "Exit now"}
            </Button>
          ) : null}
          {actions.pause ? (
            <Button variant="outline" onClick={() => void togglePause()} disabled={pause.isPending}>
              {actions.pause === "pause" ? "Pause" : "Resume"}
            </Button>
          ) : null}
          {actions.edit === "exits" ? (
            <Button variant="outline" onClick={onEdit}>
              Edit exits
            </Button>
          ) : null}
          {actions.edit === "settings" ? (
            <Button variant="outline" asChild>
              <StrategySectionLink section="schedule">
                Edit setup
              </StrategySectionLink>
            </Button>
          ) : null}
          {row.type === "code" ? runControl : stopControl}
          <Button
            variant="outline"
            aria-disabled={row.tab !== "archived" && !actions.archive.enabled ? true : undefined}
            title={row.tab !== "archived" ? actions.archive.reason : undefined}
            className={row.tab !== "archived" && !actions.archive.enabled ? "opacity-50" : undefined}
            onClick={() => void toggleArchive()}
          >
            {row.tab === "archived" ? "Unarchive" : "Archive"}
          </Button>
        </div>
      ) : failed ? (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-muted-foreground">
            <span className="font-medium text-loss">Could not load its live figures.</span> The controls below still work.
          </p>
          <Button size="sm" variant="outline" onClick={onRetry}>
            Try again
          </Button>
          {fallbackActions}
        </div>
      ) : null}
    </div>
  );
}
