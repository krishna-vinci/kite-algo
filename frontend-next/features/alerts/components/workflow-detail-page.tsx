"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircleIcon,
  PlayIcon,
  RotateCcwIcon,
} from "lucide-react";
import { useState } from "react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { OPERATOR_LABELS } from "@/features/alerts/lib/authoring";
import { StatusBadge } from "@/components/operator/status-badge";
import { ReadableDefinition } from "@/features/alerts/components/readable-definition";
import {
  WorkflowDeliveriesPanel,
  WorkflowEventsPanel,
} from "@/features/alerts/components/workflow-activity-panels";
import { deriveLifecycle } from "@/features/alerts/lib/status";
import {
  AlertsMarketStreamProvider,
  useMarketQuote,
  useQuotePresentation,
} from "@/features/alerts/hooks/use-market-stream";
import {
  ChangeFrequencyDialog,
  DeleteWorkflowDialog,
} from "@/features/alerts/components/alert-actions";
import { describeAlertState } from "@/features/alerts/lib/alert-state";
import { frequencyOf } from "@/features/alerts/lib/plain-language";
import { describeTarget, formatAge, formatPrice } from "@/features/alerts/lib/plain-language";
import { WorkflowHealthPanel } from "@/features/alerts/components/workflow-health-panel";
import { TriggeredList } from "@/features/alerts/components/triggered-list";
import { OperatorIssueList } from "@/features/alerts/components/operator-issue-list";
import {
  useAlertsLifecycle,
  useAlertsWorkflow,
  useAlertsWorkflowRevisions,
} from "@/features/alerts/hooks/use-alerts-queries";
import { alertsErrorMessage, isNotFound } from "@/features/alerts/lib/errors";
import { formatTimestamp, istClock } from "@/features/alerts/lib/format";
import { formatAmount } from "@/features/alerts/lib/watch";
import type { AlertsIssue, AlertsWorkflowDetailResponse } from "@/features/alerts/types";

function RevisionPicker({
  workflowId,
  scope,
  activeRevision,
}: Readonly<{ workflowId: string; scope: string | null; activeRevision: number | null }>) {
  const revisionsQuery = useAlertsWorkflowRevisions(workflowId, scope);
  const { activate } = useAlertsLifecycle(workflowId, scope);

  const revisions = revisionsQuery.data?.revisions ?? [];
  const candidates = revisions.filter((revision) => revision.revision !== activeRevision);

  // Activation is silent by design when the condition is already true, so the
  // response's own note is surfaced rather than a generic success toast.
  const [note, setNote] = useState<string | null>(null);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          disabled={activate.isPending}
          onClick={() =>
            activate.mutate(null, {
              onSuccess: (result) => setNote(result.note ?? "Activated."),
            })
          }
        >
          <PlayIcon className="size-4" aria-hidden />
          Activate latest
        </Button>
        {activate.error ? (
          <span className="text-xs text-destructive">
            {alertsErrorMessage(activate.error, "Activation failed")}
          </span>
        ) : null}
      </div>

      {candidates.length > 0 ? (
        <details className="rounded-lg border border-border/60 p-3">
          {/* These are revisions other than the active one — a newer draft as
              well as an older revision — so the wording says "another", not
              "earlier". Activating one makes it the revision in force. */}
          <summary className="cursor-pointer text-xs text-muted-foreground">
            Switch to another revision ({candidates.length})
          </summary>
          <ul className="mt-2 flex flex-col gap-1">
            {candidates.map((revision) => (
              <li key={revision.revision_id ?? revision.revision} className="flex items-center gap-3 text-sm">
                <span className="font-mono">r{revision.revision}</span>
                <StatusBadge tone={revision.status === "active" ? "positive" : "neutral"}>
                  {revision.status}
                </StatusBadge>
                <span className="text-xs text-muted-foreground">
                  {formatTimestamp(revision.created_at) ?? "—"}
                </span>
                <span className="font-mono text-xs text-muted-foreground">
                  {(revision.canonical_hash ?? "").slice(0, 12)}
                </span>
                <Button
                  variant="outline"
                  size="xs"
                  disabled={activate.isPending}
                  onClick={() =>
                    activate.mutate(revision.revision, {
                      onSuccess: (result) =>
                        setNote(
                          `Switched to r${revision.revision}. ${
                            result.subscriptions_created != null
                              ? `${result.subscriptions_created} subscription(s) materialized. `
                              : ""
                          }${result.note ?? ""}`,
                        ),
                    })
                  }
                >
                  <RotateCcwIcon className="size-3" aria-hidden />
                  Activate
                </Button>
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {note ? (
        <Alert>
          <AlertTitle>Activation</AlertTitle>
          <AlertDescription>{note}</AlertDescription>
        </Alert>
      ) : null}
    </div>
  );
}


/**
 * The answer to "what is happening right now", above the fold.
 *
 * Current price, the level being watched, the distance between them and the
 * effective state — from the same vocabulary the list uses, so a state never
 * means one thing on one page and another thing on the next.
 */
function AlertLiveHeader({
  workflow,
  lifecycle,
}: {
  workflow: AlertsWorkflowDetailResponse;
  lifecycle: string;
}) {
  const rule = workflow.rule ?? null;
  const watch = workflow.watch ?? null;
  const single = !watch && !workflow.has_universe && workflow.instruments.length === 1;
  const instrumentKey = single ? workflow.instruments[0] : null;
  const { quote, status } = useMarketQuote(instrumentKey);
  const presentation = useQuotePresentation(quote, status);
  const target = rule && rule.field !== "change_pct"
    ? describeTarget(rule.value, presentation.price, rule.operator)
    : null;
  const view = describeAlertState({
    lifecycle,
    hasErrorWarning: (workflow.warnings ?? []).some(
      (warning: AlertsIssue) => warning.severity === "error",
    ),
    hasWarning: (workflow.warnings ?? []).length > 0,
    lastEvaluatedAt: workflow.freshness.last_evaluated_at ?? null,
    quote,
    alreadyBeyond: Boolean(target?.alreadyBeyond),
    calculatedAgeS: watch ? workflow.freshness.evaluation_age_s ?? null : undefined,
  });

  if (watch) {
    return (
      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border/60 bg-card/40 px-3 py-2">
        <span className="text-lg font-semibold tabular-nums">{formatAmount(watch.value, watch.unit)}</span>
        <span className="text-xs text-muted-foreground first-letter:uppercase">
          {watch.quantity}{watch.value_at ? `, as of ${istClock(watch.value_at)} IST` : ""}
        </span>
        <StatusBadge tone={view.tone}>{view.label}</StatusBadge>
        <span className="text-xs text-muted-foreground">{view.hint}</span>
      </div>
    );
  }

  if (!single) {
    return (
      <div className="rounded-lg border border-border/60 bg-card/40 px-3 py-2 text-sm text-muted-foreground">
        {workflow.has_universe
          ? "This alert watches a list, so no single price represents it. Each item is checked on its own."
          : `${workflow.instruments.length} instruments are watched together; per-instrument prices are listed below.`}
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border/60 bg-card/40 px-3 py-2">
      <span className="text-lg font-semibold tabular-nums">{formatPrice(presentation.price)}</span>
      <StatusBadge tone={presentation.tone}>{presentation.label}</StatusBadge>
      <span className="text-xs text-muted-foreground">{formatAge(quote?.age_ms)}</span>
      {rule ? (
        <span className="text-xs text-muted-foreground">
          watching {workflow.instrument_summary ?? instrumentKey}{" "}
          {rule.field === "change_pct" ? "change today " : ""}
          {OPERATOR_LABELS[rule.operator] ?? rule.operator}{" "}
          {rule.field === "change_pct" ? `${rule.value}%` : formatPrice(rule.value)}
        </span>
      ) : null}
      {target ? <span className="text-xs text-muted-foreground">{target.sentence}</span> : null}
      <StatusBadge tone={view.tone}>{view.label}</StatusBadge>
      <span className="text-xs text-muted-foreground">{view.hint}</span>
    </div>
  );
}

export function WorkflowDetailPage({
  workflowId,
  scope,
}: Readonly<{ workflowId: string; scope: string | null }>) {
  const router = useRouter();
  const workflowQuery = useAlertsWorkflow(workflowId, scope);
  const { pause, resume, watchAgain, activate, archive, setFrequency, remove } = useAlertsLifecycle(workflowId, scope);
  const [actionError, setActionError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"none" | "frequency" | "delete">("none");
  const [deletedName, setDeletedName] = useState<string | null>(null);

  if (workflowQuery.isLoading) return <Skeleton className="h-96 w-full rounded-xl" />;

  if (workflowQuery.error || !workflowQuery.data) {
    // A 404 means "not here" (which also covers a foreign owner id, by design).
    // Anything else — 403 scope, 503 dependency, network — is a different
    // problem and must not be presented as "this alert does not exist".
    const notFound = !workflowQuery.error || isNotFound(workflowQuery.error);
    return (
      <Alert variant="destructive">
        <AlertCircleIcon />
        <AlertTitle>{notFound ? "Alert not found" : "Could not load this alert"}</AlertTitle>
        <AlertDescription>
          {notFound
            ? "This alert was not found for this account."
            : alertsErrorMessage(workflowQuery.error, "The request failed.")}
        </AlertDescription>
      </Alert>
    );
  }

  const workflow = workflowQuery.data;
  const activeRevision = workflow.active_revision?.revision ?? null;
  // The effective lifecycle (pause acts on subscriptions, not the revision), so
  // the action offered matches the state the operator sees.
  const lifecycle = deriveLifecycle(workflow);
  const isActive = lifecycle === "active";
  const archived = Boolean(workflow.archived);
  const issues: AlertsIssue[] = workflow.warnings ?? [];

  const editHref =
    workflow.kind === "screener"
      ? `/alerts/screeners/${workflowId}/edit`
      : `/alerts/${workflowId}/edit`;

  const run = (mutation: { mutate: (arg?: never, opts?: { onError?: (e: unknown) => void }) => void }) =>
    mutation.mutate(undefined, {
      onError: (error) => setActionError(alertsErrorMessage(error, "Action failed")),
    });

  return (
    <AlertsMarketStreamProvider scope={scope}>
    <div className="flex flex-col gap-6 pb-8">
      <div>
        <AlertsPageHeader
          backHref="/alerts"
          trail={[{ label: "Alerts", href: "/alerts" }, { label: workflow.name }]}
        />

        <div className="mt-2 flex flex-wrap items-start justify-between gap-4">
          <div className="flex min-w-0 flex-col gap-2">
            <h1 className="text-xl font-semibold tracking-tight wrap-anywhere">{workflow.name}</h1>
            <p className="text-sm wrap-anywhere">
              {workflow.instrument_summary ? `${workflow.instrument_summary}: ` : ""}
              {workflow.rule_text ?? "Open the technical details to see the rule."}
            </p>
            {workflow.kind === "screener" ? null : <AlertLiveHeader workflow={workflow} lifecycle={lifecycle} />}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isActive ? (
              <Button variant="outline" size="sm" disabled={pause.isPending} onClick={() => run(pause as never)}>
                Pause
              </Button>
            ) : lifecycle === "paused" ? (
              <Button size="sm" disabled={resume.isPending} onClick={() => run(resume as never)}>Resume</Button>
            ) : lifecycle === "triggered" ? (
              <Button size="sm" disabled={watchAgain.isPending} onClick={() => run(watchAgain as never)}>
                Watch again
              </Button>
            ) : lifecycle === "draft" || archived ? (
              <Button size="sm" disabled={activate.isPending} onClick={() => run(activate as never)}>Switch on</Button>
            ) : null}
            {!archived ? (
              <Button asChild variant="outline" size="sm"><Link href={editHref}>Edit</Link></Button>
            ) : null}
            {workflow.kind === "screener" ? null : (
              <Button variant="outline" size="sm" onClick={() => setDialog("frequency")}>How often</Button>
            )}
            {!archived ? (
              <Button variant="ghost" size="sm" disabled={archive.isPending} onClick={() => run(archive as never)}>
                Archive
              </Button>
            ) : null}
            <Button variant="ghost" size="sm" onClick={() => setDialog("delete")}>Delete</Button>
          </div>
        </div>
      </div>

      {issues.length > 0 ? <OperatorIssueList issues={issues} /> : null}

      {actionError ? (
        <Alert variant="destructive">
          <AlertCircleIcon />
          <AlertTitle>Action failed</AlertTitle>
          <AlertDescription>{actionError}</AlertDescription>
        </Alert>
      ) : null}

      <section aria-labelledby="fired-title" className="flex flex-col gap-3">
        <h2 id="fired-title" className="text-base font-semibold">When it fired</h2>
        <TriggeredList scope={scope} scopeQuery="" workflows={[workflow]} workflowId={workflowId} />
      </section>

      <details className="border-t pt-4">
        <summary className="cursor-pointer text-sm font-medium">Technical details</summary>
        <div className="mt-4 flex flex-col gap-6">
          <p className="font-mono text-xs text-muted-foreground">{workflow.workflow_id}</p>
          <RevisionPicker workflowId={workflowId} scope={scope} activeRevision={activeRevision} />

          <Tabs defaultValue="definition">
            <TabsList variant="line" className="max-w-full justify-start overflow-x-auto">
              <TabsTrigger value="definition">Definition</TabsTrigger>
              <TabsTrigger value="yaml">YAML</TabsTrigger>
              <TabsTrigger value="health">Health</TabsTrigger>
              <TabsTrigger value="events">Events</TabsTrigger>
              <TabsTrigger value="deliveries">Deliveries</TabsTrigger>
            </TabsList>

            <TabsContent value="definition" className="pt-4">
              <ReadableDefinition document={workflow.document} />
            </TabsContent>

            <TabsContent value="yaml" className="pt-4">
              {workflow.yaml ? (
                <div className="flex flex-col gap-2">
                  <p className="text-xs text-muted-foreground">
                    This YAML reads back to the same alert{" "}
                    <span className="font-mono">
                      {(workflow.revision_in_force?.canonical_hash ?? "").slice(0, 16)}
                    </span>
                    . The form editor, the canvas and this text are views of one definition.
                  </p>
                  <pre className="max-h-[36rem] overflow-auto rounded-lg border border-border/60 bg-background/60 p-4 text-xs">
                    {workflow.yaml}
                  </pre>
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">
                  {workflow.yaml_error
                    ? `The stored definition could not be rendered as YAML: ${workflow.yaml_error}`
                    : "No YAML available for this revision."}
                </p>
              )}
            </TabsContent>

            <TabsContent value="health" className="pt-4">
              <WorkflowHealthPanel workflowId={workflowId} scope={scope} />
            </TabsContent>

            <TabsContent value="events" className="pt-4">
              <WorkflowEventsPanel workflowId={workflowId} scope={scope} />
            </TabsContent>

            <TabsContent value="deliveries" className="pt-4">
              <WorkflowDeliveriesPanel workflowId={workflowId} scope={scope} />
            </TabsContent>
          </Tabs>
        </div>
      </details>

      {dialog === "frequency" ? (
        <ChangeFrequencyDialog
          name={workflow.name}
          current={frequencyOf({
            trigger: (workflow.alerts ?? [])[0]?.trigger ?? "once",
          })}
          currentReminderSeconds={(workflow.alerts ?? [])[0]?.reminder_interval_s ?? 900}
          pending={setFrequency.isPending}
          result={setFrequency.data ?? null}
          error={setFrequency.error}
          onSubmit={(frequency, reminderSeconds) =>
            setFrequency.mutate({
              frequency,
              reminder_interval_s: frequency === "reminder" ? reminderSeconds : null,
            })
          }
          onClose={() => {
            setFrequency.reset();
            setDialog("none");
          }}
        />
      ) : null}

      {dialog === "delete" ? (
        <DeleteWorkflowDialog
          name={workflow.name}
          active={isActive}
          pending={remove.isPending}
          result={remove.data ?? null}
          error={remove.error}
          onSubmit={() =>
            remove.mutate(true, {
              onSuccess: (result) => {
                // The page it points at no longer exists: say so and go back to
                // the list rather than leaving a dead link.
                setDeletedName(result.name);
                router.push("/alerts");
              },
            })
          }
          onClose={() => {
            remove.reset();
            setDialog("none");
          }}
        />
      ) : null}

      {deletedName ? (
        <Alert role="status">
          <AlertTitle>Deleted</AlertTitle>
          <AlertDescription>“{deletedName}” and its revisions were removed.</AlertDescription>
        </Alert>
      ) : null}
    </div>
    </AlertsMarketStreamProvider>
  );
}
