"use client";

/** What is running or paused: the rule, the price, the last check, and the switch. */

import Link from "next/link";
import { EllipsisIcon } from "lucide-react";
import { useState } from "react";

import { StatusBadge } from "@/components/operator/status-badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ChangeFrequencyDialog, DeleteWorkflowDialog } from "@/features/alerts/components/alert-actions";
import { useAlertsLifecycle } from "@/features/alerts/hooks/use-alerts-queries";
import { useInViewport, useMarketQuote, useQuotePresentation } from "@/features/alerts/hooks/use-market-stream";
import { describeAlertState, describeLastChecked } from "@/features/alerts/lib/alert-state";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import { istClock, istDay, summarizeList } from "@/features/alerts/lib/format";
import { FREQUENCY_OPTIONS, formatDuration, formatPercent, formatPrice, frequencyOf, instrumentName } from "@/features/alerts/lib/plain-language";
import { deriveLifecycle } from "@/features/alerts/lib/status";
import { formatAmount } from "@/features/alerts/lib/watch";
import type { AlertsWorkflowSummary } from "@/features/alerts/types";

const PRICE_FIELDS = new Set(["ltp", "close", "open", "high", "low"]);
const UPWARD = new Set(["crosses_above", "gt", "gte"]);
const DOWNWARD = new Set(["crosses_below", "lt", "lte"]);

export function watchedName(workflow: AlertsWorkflowSummary): string {
  if (workflow.kind === "screener") return workflow.name;
  if (workflow.has_universe) return workflow.name;
  const names = workflow.instruments.map(instrumentName);
  return names.length ? summarizeList(names, 2) : workflow.name;
}

export function describeSchedule(schedule: AlertsWorkflowSummary["schedule"]): string {
  if (!schedule) return "";
  const { every, at } = schedule;
  // "15m" as written, "900s" as stored.
  const [, count, unit] = /^(\d+)([smhd])$/.exec(every) ?? [];
  const seconds = Number(count) * { s: 1, m: 60, h: 3600, d: 86400 }[unit as "s"];
  if (!seconds) return `Runs every ${every}`;
  if (seconds % 86400 === 0) {
    const days = seconds / 86400;
    const time = at === "session_close" ? "after the close" : at ? `at ${at} IST` : "";
    return `Runs ${days === 1 ? "daily" : `every ${days} days`} ${time}`.trim();
  }
  return `Runs every ${formatDuration(seconds)}`;
}

/** "₹16.20 (1.0%) to go", or that the level is already behind the price. */
export function describeDistance(
  rule: AlertsWorkflowSummary["rule"],
  price: number | null | undefined,
): string {
  if (!rule || !PRICE_FIELDS.has(rule.field) || price == null || price <= 0) return "";
  const up = UPWARD.has(rule.operator);
  if (!up && !DOWNWARD.has(rule.operator)) return "";
  const gap = up ? rule.value - price : price - rule.value;
  if (gap > 0) return `${formatPrice(gap)} (${((gap / price) * 100).toFixed(1)}%) to go`;
  return rule.operator.startsWith("crosses") ? "Already past. It must cross again" : "At the level now";
}

/** Times a snooze can end: in an hour, before the next morning's open, in a week. */
export function snoozeTimes(now: Date): Array<{ label: string; until: string }> {
  const morning = new Date(`${new Date(now.getTime() + 24 * 3600_000).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" })}T09:00:00+05:30`);
  return [
    { label: "Snooze for 1 hour", until: new Date(now.getTime() + 3600_000).toISOString() },
    { label: "Snooze until tomorrow, 09:00", until: morning.toISOString() },
    { label: "Snooze for 1 week", until: new Date(morning.getTime() + 6 * 24 * 3600_000).toISOString() },
  ];
}

function Row({
  workflow, scope, scopeQuery,
}: Readonly<{ workflow: AlertsWorkflowSummary; scope: string | null; scopeQuery: string }>) {
  const screener = workflow.kind === "screener";
  const href = `${screener ? "/alerts/screeners" : "/alerts"}/${workflow.workflow_id}${scopeQuery}`;
  const { ref, inViewport } = useInViewport<HTMLLIElement>();
  const watch = workflow.watch ?? null;
  const single = !screener && !watch && !workflow.has_universe && workflow.instruments.length === 1;
  const { quote, status } = useMarketQuote(single && inViewport ? workflow.instruments[0] : null);
  const presentation = useQuotePresentation(quote, status);
  const lifecycle = deriveLifecycle(workflow);
  const problem = workflow.warnings.find((warning) => warning.severity === "error");
  const distance = describeDistance(workflow.rule, presentation.price);
  const view = describeAlertState({
    lifecycle, screener, quote, onRequest: screener && !workflow.schedule,
    hasErrorWarning: Boolean(problem),
    hasWarning: workflow.warnings.length > 0,
    lastEvaluatedAt: workflow.freshness.last_evaluated_at ?? null,
    alreadyBeyond: distance.startsWith("Already past"),
    calculatedAgeS: watch ? workflow.freshness.evaluation_age_s ?? null : undefined,
  });
  const { pause, resume, watchAgain, setFrequency, remove } = useAlertsLifecycle(workflow.workflow_id, scope);
  const busy = pause.isPending || resume.isPending || watchAgain.isPending;
  const failure = pause.error ?? resume.error ?? watchAgain.error;
  const [dialog, setDialog] = useState<"none" | "frequency" | "delete">("none");
  const frequency = frequencyOf({ trigger: workflow.alerts[0]?.trigger ?? "once" });
  const name = watchedName(workflow);
  const lastRun = workflow.last_run;

  const checked = screener
    ? lastRun?.at
      ? `${lastRun.status === "failed" ? "Last run failed" : "Last run"} ${istDay(lastRun.at)}, ${istClock(lastRun.at)} IST`
      : "Not run yet"
    : describeLastChecked(workflow.freshness.evaluation_age_s, workflow.freshness.last_evaluated_at ?? null);

  return (
    <li ref={ref} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-4 gap-y-2 py-4 md:grid-cols-[minmax(0,1fr)_12rem_9rem] md:gap-x-6">
      <div className="flex min-w-0 flex-col gap-1">
        <p className="flex flex-wrap items-center gap-2">
          <Link href={href} className="font-medium wrap-anywhere underline-offset-2 hover:underline">{name}</Link>
          <span title={view.hint}><StatusBadge tone={view.tone}>{view.label}</StatusBadge></span>
        </p>
        {workflow.rule_text ? <p className="text-sm wrap-anywhere">{workflow.rule_text}</p> : null}
        <p className="text-xs text-muted-foreground wrap-anywhere">
          {[
            workflow.name !== name ? workflow.name : null,
            screener
              ? describeSchedule(workflow.schedule) || "Runs only when you ask"
              : FREQUENCY_OPTIONS.find((option) => option.value === frequency)?.label,
            workflow.channels.length ? `Sends to ${summarizeList(workflow.channels, 2)}` : screener ? null : "Shown in the app only",
          ].filter(Boolean).join(" · ")}
        </p>
        {lifecycle === "paused" && workflow.snoozed_until ? (
          <p className="text-xs">Goes on by itself {istDay(workflow.snoozed_until)}, {istClock(workflow.snoozed_until)} IST</p>
        ) : null}
        <p className="text-xs text-muted-foreground first-letter:uppercase">
          {checked}
          {workflow.last_fired_at ? ` · fired ${istDay(workflow.last_fired_at)}, ${istClock(workflow.last_fired_at)} IST` : ""}
        </p>
        {problem ? <p className="text-xs text-destructive">{problem.message}</p> : null}
        {screener && lastRun?.status === "failed" && lastRun.failure_reason ? (
          <p className="text-xs text-destructive wrap-anywhere">{lastRun.failure_reason}</p>
        ) : null}
        {failure ? (
          <p role="alert" className="text-xs text-destructive">{alertsErrorMessage(failure, "The change was refused.")}</p>
        ) : null}
      </div>
      {/* On a phone the price sits under the rule, so the switch stays in reach. */}
      <div className="col-start-1 row-start-2 text-sm md:col-start-2 md:row-start-1 md:text-right">
        {single ? (
          <>
            <p className="tabular-nums">
              {formatPrice(presentation.price)}{" "}
              <span className="text-xs text-muted-foreground">
                {presentation.price == null ? "no price yet" : presentation.fresh ? "live" : presentation.label}
              </span>
            </p>
            {workflow.rule?.field === "change_pct" && quote?.change_percent != null ? (
              <p className="text-xs text-muted-foreground tabular-nums">{formatPercent(quote.change_percent)} today</p>
            ) : null}
            {distance ? <p className="text-xs text-muted-foreground tabular-nums">{distance}</p> : null}
          </>
        ) : watch ? (
          <p className="tabular-nums">
            {formatAmount(watch.value, watch.unit)}{" "}
            <span className="text-xs text-muted-foreground">{watch.value == null ? "no value yet" : watch.quantity}</span>
          </p>
        ) : (
          <p className="text-xs text-muted-foreground">
            {screener || workflow.has_universe ? "A list of stocks" : `${workflow.instruments.length} instruments`}
          </p>
        )}
      </div>
      <div className="col-start-2 row-start-1 flex items-center justify-end gap-1 md:col-start-3">
        {lifecycle === "active" ? (
          <Button size="sm" variant="outline" disabled={busy} aria-label={`Pause ${name}`} onClick={() => pause.mutate(undefined)}>Pause</Button>
        ) : lifecycle === "paused" ? (
          <Button size="sm" disabled={busy} aria-label={`Resume ${name}`} onClick={() => resume.mutate()}>Resume</Button>
        ) : lifecycle === "triggered" ? (
          <Button size="sm" variant="outline" disabled={busy} aria-label={`Watch ${name} again`} onClick={() => watchAgain.mutate()}>Watch again</Button>
        ) : null}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="icon-sm" variant="ghost" aria-label={`More for ${name}`}><EllipsisIcon className="size-4" /></Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent className="min-w-44">
            <DropdownMenuItem asChild><Link href={href}>Open</Link></DropdownMenuItem>
            <DropdownMenuItem asChild>
              <Link href={`${screener ? "/alerts/screeners" : "/alerts"}/${workflow.workflow_id}/edit${scopeQuery}`}>Edit</Link>
            </DropdownMenuItem>
            {screener ? null : <DropdownMenuItem onSelect={() => setDialog("frequency")}>How often</DropdownMenuItem>}
            {!screener && lifecycle === "active" ? snoozeTimes(new Date()).map(({ label, until }) => (
              <DropdownMenuItem key={label} onSelect={() => pause.mutate(until)}>{label}</DropdownMenuItem>
            )) : null}
            <DropdownMenuItem className="text-destructive" onSelect={() => setDialog("delete")}>Delete</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {dialog === "frequency" ? (
        <ChangeFrequencyDialog
          name={name}
          current={frequency}
          currentReminderSeconds={workflow.alerts[0]?.reminder_interval_s ?? 900}
          pending={setFrequency.isPending}
          result={setFrequency.data ?? null}
          error={setFrequency.error}
          onSubmit={(choice, seconds) =>
            setFrequency.mutate({ frequency: choice, reminder_interval_s: choice === "reminder" ? seconds : null })
          }
          onClose={() => { setFrequency.reset(); setDialog("none"); }}
        />
      ) : null}
      {dialog === "delete" ? (
        <DeleteWorkflowDialog
          name={name}
          active={lifecycle === "active"}
          pending={remove.isPending}
          result={remove.data ?? null}
          error={remove.error}
          onSubmit={() => remove.mutate(true)}
          onClose={() => { remove.reset(); setDialog("none"); }}
        />
      ) : null}
    </li>
  );
}

export function WatchingList({
  workflows, scope, scopeQuery,
}: Readonly<{ workflows: AlertsWorkflowSummary[]; scope: string | null; scopeQuery: string }>) {
  return (
    <ul className="divide-y border-t">
      {workflows.map((workflow) => (
        <Row key={workflow.workflow_id} workflow={workflow} scope={scope} scopeQuery={scopeQuery} />
      ))}
    </ul>
  );
}
