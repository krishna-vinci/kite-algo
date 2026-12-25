"use client";

/** What fired: the recorded values, the time in India, and what happened to the message. */

import Link from "next/link";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useAlertsLifecycle, useAlertsTriggers } from "@/features/alerts/hooks/use-alerts-queries";
import { deriveLifecycle } from "@/features/alerts/lib/status";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import { istClock, istDay } from "@/features/alerts/lib/format";
import { formatPercent, formatPrice, instrumentName } from "@/features/alerts/lib/plain-language";
import type { AlertsTrigger, AlertsTriggerMember, AlertsWorkflowSummary } from "@/features/alerts/types";

const symbolOf = (key: string | null) => (key ? instrumentName(key) : "");

const ACTIONS: Record<string, string> = { entry: "Entered", exit: "Left", rank_change: "Rank changed" };

/** The outcome of each message. "Sent" means the provider accepted it, not that it was read. */
export function describeDeliveries(
  deliveries: AlertsTrigger["deliveries"],
  destinations: string[] | null,
): string[] {
  if (deliveries.length === 0) {
    return [destinations?.length ? "No message was sent." : "Shown in the app only."];
  }
  return deliveries.map(({ channel, provider, total, sent, failed, pending, error, held_until }) => {
    const name = channel ?? provider ?? "a deleted destination";
    const count = total > 1 ? ` (${sent} of ${total})` : "";
    if (failed > 0) return `Could not send to ${name}${count}${error ? `: ${error}` : ""}.`;
    if (pending > 0 && held_until) return `Will be sent to ${name}${count} ${istDay(held_until)}, ${istClock(held_until)} IST, as you chose.`;
    if (pending > 0) return `Waiting to send to ${name}${count}.`;
    return `Sent to ${name}${count}.`;
  });
}

function Members({ members, total }: Readonly<{ members: AlertsTriggerMember[]; total: number }>) {
  const [open, setOpen] = useState(false);
  const shown = open ? members : members.slice(0, 5);
  const groups = [...new Set(shown.map((member) => member.action))];
  return (
    <div className="flex flex-col gap-1 text-sm">
      {groups.map((action) => (
        <p key={action ?? "none"} className="wrap-anywhere">
          {action ? <span className="text-muted-foreground">{ACTIONS[action] ?? action}: </span> : null}
          {shown.filter((member) => member.action === action).map((member, index) => (
            <span key={member.instrument_key ?? index} className="tabular-nums">
              {index > 0 ? ", " : ""}
              {symbolOf(member.instrument_key)}
              {member.close !== null ? ` ${formatPrice(member.close)}` : ""}
              {member.change_pct !== null ? ` (${formatPercent(member.change_pct)})` : ""}
            </span>
          ))}
        </p>
      ))}
      {total > shown.length ? (
        members.length > shown.length ? (
          <button type="button" className="self-start text-xs underline underline-offset-2" onClick={() => setOpen(true)}>
            Show {members.length - shown.length} more
          </button>
        ) : (
          <p className="text-xs text-muted-foreground">{total - shown.length} more are listed in the screener.</p>
        )
      ) : null}
    </div>
  );
}

function WatchAgain({ workflowId, scope }: Readonly<{ workflowId: string; scope: string | null }>) {
  const { watchAgain } = useAlertsLifecycle(workflowId, scope);
  return (
    <>
      <Button size="sm" variant="outline" disabled={watchAgain.isPending} onClick={() => watchAgain.mutate()}>
        {watchAgain.isPending ? "Starting" : "Watch again"}
      </Button>
      {watchAgain.error ? (
        <p role="alert" className="w-full text-xs text-destructive">
          {alertsErrorMessage(watchAgain.error, "It could not be started.")}
        </p>
      ) : null}
    </>
  );
}

function Entry({
  entry, workflow, latest, own, scope, scopeQuery,
}: Readonly<{
  entry: AlertsTrigger;
  workflow: AlertsWorkflowSummary | undefined;
  /** Only the newest entry of a rule offers to restart it. */
  latest: boolean;
  /** Shown on the rule's own page, which already has its state and actions. */
  own: boolean;
  scope: string | null;
  scopeQuery: string;
}>) {
  const lifecycle = workflow ? deriveLifecycle(workflow) : null;
  const scan = entry.kind === "screener";
  const title = scan
    ? `${entry.workflow_name}: ${entry.member_count} ${entry.member_count === 1 ? "stock" : "stocks"} changed`
    : entry.kind === "alert" && entry.instrument_key
      ? symbolOf(entry.instrument_key)
      : entry.workflow_name;
  const state =
    lifecycle === "active" ? "Still watching"
    : lifecycle === "paused" ? "Now paused"
    : lifecycle === "triggered" ? "Finished"
    : lifecycle === "expired" ? "Ended"
    : null;
  return (
    <li className="flex flex-col gap-2 py-4 sm:flex-row sm:items-start sm:gap-6">
      <time dateTime={entry.fired_at} className="shrink-0 text-sm text-muted-foreground tabular-nums sm:w-20">
        {istClock(entry.fired_at, true)}
      </time>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="font-medium wrap-anywhere">{title}</p>
        {entry.reasons.map((reason) => <p key={reason} className="text-sm">{reason}</p>)}
        {entry.others.map((other) => <p key={other} className="text-xs text-muted-foreground">{other}</p>)}
        {entry.members.length ? <Members members={entry.members} total={entry.member_count} /> : null}
        {!entry.reasons.length && !entry.members.length ? (
          <p className="text-sm text-muted-foreground">
            The values were saved in an older form. Open the alert to see the raw record.
          </p>
        ) : null}
        <p className="text-xs text-muted-foreground">
          {[
            entry.kind === "alert" && entry.workflow_name !== title ? entry.workflow_name : null,
            entry.basis,
          ].filter(Boolean).join(" · ")}
        </p>
        {describeDeliveries(entry.deliveries, workflow?.channels ?? null).map((line) => (
          <p key={line} className={line.startsWith("Could not") ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
            {line}
          </p>
        ))}
      </div>
      {own ? null : (
        <div className="flex shrink-0 flex-wrap items-center gap-2 sm:justify-end">
          {state ? <span className="text-xs text-muted-foreground">{state}</span> : null}
          {latest && lifecycle === "triggered" ? <WatchAgain workflowId={entry.workflow_id} scope={scope} /> : null}
          <Button asChild size="sm" variant="ghost">
            <Link href={`${scan ? "/alerts/screeners" : "/alerts"}/${entry.workflow_id}${scopeQuery}`}>Open</Link>
          </Button>
        </div>
      )}
    </li>
  );
}

export function TriggeredList({
  scope, scopeQuery, workflows, search = "", workflowId,
}: Readonly<{
  scope: string | null;
  scopeQuery: string;
  workflows: AlertsWorkflowSummary[];
  search?: string;
  /** Only this rule's history, as on its own page. */
  workflowId?: string;
}>) {
  const query = useAlertsTriggers(scope, workflowId);
  if (query.isLoading) return <Skeleton className="h-40 w-full rounded-lg" />;
  if (query.error && !query.data) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2 py-6">
        <p className="font-medium">Could not load what fired</p>
        <p className="text-sm text-muted-foreground">{alertsErrorMessage(query.error, "Unknown error")}</p>
        <Button size="sm" variant="outline" onClick={() => void query.refetch()}>Try again</Button>
      </div>
    );
  }
  // A new trigger between pages can repeat an entry.
  const seen = new Map<string, AlertsTrigger>();
  for (const entry of (query.data?.pages ?? []).flatMap((page) => page.triggers)) seen.set(entry.id, entry);
  const all = [...seen.values()];
  const byId = new Map(workflows.map((workflow) => [workflow.workflow_id, workflow]));
  const newest = new Map<string, string>();
  for (const entry of all) if (!newest.has(entry.workflow_id)) newest.set(entry.workflow_id, entry.id);
  const needle = search.trim().toLowerCase();
  const entries = needle
    ? all.filter((entry) =>
        [entry.workflow_name, entry.instrument_key, ...entry.members.map((member) => member.instrument_key)]
          .join(" ").toLowerCase().includes(needle))
    : all;
  const days = [...new Set(entries.map((entry) => istDay(entry.fired_at)))];
  const today = istDay(new Date().toISOString());

  return (
    <div className="flex flex-col gap-6">
      {query.error ? (
        <p role="status" className="text-sm text-warn">This list could not be refreshed. It may be out of date.</p>
      ) : null}
      {entries.length === 0 ? (
        <p className="py-10 text-center text-sm text-muted-foreground">
          {needle ? `Nothing loaded here matches “${search.trim()}”.` : workflowId ? "It has not fired yet." : "Nothing has fired yet. When an alert fires, you will see why here."}
        </p>
      ) : null}
      {days.map((day) => (
        <section key={day} aria-label={day}>
          <h2 className="border-b pb-2 text-sm font-medium">
            {day === today ? "Today" : day} <span className="font-normal text-muted-foreground">IST</span>
          </h2>
          <ul className="divide-y">
            {entries.filter((entry) => istDay(entry.fired_at) === day).map((entry) => (
              <Entry
                key={entry.id}
                entry={entry}
                workflow={byId.get(entry.workflow_id)}
                own={Boolean(workflowId)}
                latest={newest.get(entry.workflow_id) === entry.id}
                scope={scope}
                scopeQuery={scopeQuery}
              />
            ))}
          </ul>
        </section>
      ))}
      {query.hasNextPage ? (
        <Button
          variant="outline" className="self-center"
          disabled={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          {query.isFetchingNextPage ? "Loading" : "Show older"}
        </Button>
      ) : null}
    </div>
  );
}
