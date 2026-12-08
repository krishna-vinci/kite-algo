"use client";

import Link from "next/link";

import { ModeChip } from "@/components/shared/mode-chip";
import {
  holdingText,
  runMessage,
  strategyResult,
  strategyStatus,
  type OverviewKind,
} from "@/features/strategies/lib/overview";
import { dayAndTime, gainClass, sentenceCase, signedRupees } from "@/lib/format";
import type { StrategyOverview } from "@/lib/owner/types";
import { cn } from "@/lib/utils";

const TONE: Record<OverviewKind, { dot: string; text: string }> = {
  attention: { dot: "bg-loss", text: "text-loss" },
  waiting: { dot: "bg-warn", text: "text-warn" },
  running: { dot: "bg-gain", text: "text-gain" },
  scheduled: { dot: "bg-gain", text: "text-foreground" },
  idle: { dot: "border border-dim", text: "text-muted-foreground" },
  off: { dot: "border border-border", text: "text-muted-foreground" },
};

export function StatusLabel({ kind, label }: Readonly<{ kind: OverviewKind; label: string }>) {
  return (
    <span className={cn("inline-flex items-center gap-2 font-medium whitespace-nowrap", TONE[kind].text)}>
      <span aria-hidden className={cn("size-2 shrink-0 rounded-full", TONE[kind].dot)} />
      {label}
    </span>
  );
}

const GRID =
  "lg:grid lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1.6fr)_minmax(0,0.9fr)_minmax(0,0.75fr)] lg:items-start lg:gap-6";

export function StrategyRowsHeader() {
  return (
    <div className={cn("hidden border-b px-4 py-2 text-sm text-muted-foreground", GRID)}>
      <span>Strategy</span>
      <span>Doing now</span>
      <span>Holds</span>
      <span className="lg:text-right">Result so far</span>
    </div>
  );
}

/** One strategy on one line (a short stack on a phone). The whole row opens it. */
export function StrategyRow({
  strategy,
  prices,
  now,
}: Readonly<{ strategy: StrategyOverview; prices: ReadonlyMap<string, number>; now: Date }>) {
  const status = strategyStatus(strategy, now);
  const result = strategyResult(strategy, prices);
  const run = strategy.last_run;
  const message = runMessage(run?.last_line);
  const showLast = run && status.kind !== "attention" && status.kind !== "running";

  return (
    <li
      className={cn(
        "relative px-4 py-3.5 transition-colors hover:bg-secondary/50 has-[a:focus-visible]:bg-secondary/50",
        GRID,
      )}
      data-testid={`strategy-${strategy.strategy_id}`}
    >
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <Link
            href={status.kind === "attention" || status.kind === "waiting" ? status.href : `/strategies/${strategy.strategy_id}`}
            className="min-w-0 font-medium break-words after:absolute after:inset-0"
          >
            {strategy.name}
          </Link>
          <ModeChip mode={strategy.mode} />
        </div>
        {strategy.description ? (
          <p className="mt-0.5 hidden truncate text-sm text-muted-foreground lg:block">{strategy.description}</p>
        ) : null}
      </div>

      <div className="mt-2 min-w-0 lg:mt-0">
        <StatusLabel kind={status.kind} label={status.label} />
        <p className="mt-0.5 line-clamp-2 text-sm text-muted-foreground">
          {status.sentence}
          {showLast ? ` Last ran ${dayAndTime(run.started_at, now)}${message ? `: ${message}` : ""}` : ""}
        </p>
      </div>

      <dl className="mt-2 flex gap-6 text-sm lg:contents">
        <div className="min-w-0">
          <dt className="text-muted-foreground lg:sr-only">Holds</dt>
          <dd className={cn(strategy.holding.length === 0 && "text-muted-foreground")}>
            {sentenceCase(holdingText(strategy))}
          </dd>
        </div>
        <div className="min-w-0 lg:text-right">
          <dt className="text-muted-foreground lg:sr-only">Result so far</dt>
          <dd >
            {result ? (
              <span className={cn("font-medium", gainClass(result.value))}>
                {signedRupees(result.value)}
                {result.complete ? null : (
                  <span className="block text-sm font-normal text-muted-foreground">closed trades only</span>
                )}
              </span>
            ) : (
              <span className="text-muted-foreground">{strategy.fills === 0 || !run ? "No trades" : "Not known"}</span>
            )}
          </dd>
        </div>
      </dl>
    </li>
  );
}
