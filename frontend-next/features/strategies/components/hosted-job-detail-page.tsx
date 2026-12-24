"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ChevronLeftIcon, OctagonIcon, ScrollTextIcon, ShieldAlertIcon, WrenchIcon } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { ModeChip } from "@/components/shared/mode-chip";
import { LoadError, LoadingRows, PageHeader, Surface } from "@/components/shared/page";
import { ExecutionDiagnosticsCard } from "@/features/strategies/components/execution-diagnostics-card";
import {
  useHostedJob,
  useHostedJobLogPages,
  useHostedJobNotifications,
  useHostedReconciliation,
  useHostedStrategy,
  useReconcileHostedJob,
  useStopHostedJob,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import {
  blockOutcomeLabel,
  hostedErrorMessage,
  jobStatusLabel,
  jobStatusTone,
  stopStateLabel,
} from "@/features/strategies/lib/format";
import { refusalSentence } from "@/features/strategies/lib/request-text";
import { dayAndTime, plainWord, sentenceCase } from "@/lib/format";
import { useNow } from "@/lib/owner/queries";
import type { JobLogEntry } from "@/lib/hosted-strategies/types";

function StopCard({ strategyId, jobId, attempt }: Readonly<{
  strategyId: string;
  jobId: string;
  attempt: number;
}>) {
  const stopMutation = useStopHostedJob(strategyId, jobId);

  async function stop() {
    try {
      await stopMutation.mutateAsync({ attempt });
      toast.success("Stop requested. What it holds and its open orders stay as they are.");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <div className="flex items-center gap-3">
      <Button variant="outline" onClick={stop} disabled={stopMutation.isPending}>
        <OctagonIcon className="size-4" aria-hidden />
        Stop this run
      </Button>
      <p className="text-xs text-muted-foreground">
        This does not cancel orders and does not sell what it holds.
      </p>
    </div>
  );
}

function LogsCard({ strategyId, jobId, running }: Readonly<{ strategyId: string; jobId: string; running: boolean }>) {
  // Each page is its own query, so "Load more" appends instead of replacing the
  // output the operator has already read.
  const [offsets, setOffsets] = useState<number[]>([0]);
  const results = useHostedJobLogPages(strategyId, jobId, offsets, running);
  // One last read when the run ends, so the final lines are not missed.
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) results.forEach((result) => void result.refetch());
    wasRunning.current = running;
  });
  const logs = results[0]?.data;
  const logsQuery = {
    isLoading: results.some((result) => result.isLoading),
    isError: results.some((result) => result.isError),
    error: results.find((result) => result.isError)?.error,
  };
  const collected = new Map<number, JobLogEntry>();
  for (const result of results) {
    for (const entry of result.data?.entries ?? []) collected.set(entry.seq, entry);
  }
  const page = [...collected.values()].sort((a, b) => a.seq - b.seq);
  const lastSeq = page.length > 0 ? page[page.length - 1].seq : 0;
  const lastPage = results[results.length - 1]?.data;
  const hasMore = (lastPage?.entries.length ?? 0) >= 200;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <ScrollTextIcon className="size-4" aria-hidden />
          Log
        </CardTitle>
        <CardDescription>
          What the strategy wrote while it ran.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {logsQuery.isLoading ? (
          <Skeleton className="h-24 w-full rounded-lg" />
        ) : logsQuery.isError ? (
          <Alert variant="destructive">
            <AlertTitle>Could not load the log</AlertTitle>
            <AlertDescription>{hostedErrorMessage(logsQuery.error)}</AlertDescription>
          </Alert>
        ) : !logs || !logs.available ? (
          <Alert>
            <AlertTitle>No log was saved</AlertTitle>
            <AlertDescription>{logs?.notice ?? "There is no log for this run."}</AlertDescription>
          </Alert>
        ) : (
          <>
            {logs.truncated ? (
              <Alert variant="destructive">
                <AlertTitle>The log is incomplete</AlertTitle>
                <AlertDescription>
                  The log was too long, so part of it was dropped.
                </AlertDescription>
              </Alert>
            ) : null}
            <pre className="max-h-96 overflow-auto rounded-lg border bg-muted/30 p-3 font-mono text-xs">
              {page.map((entry) => entry.content).join("")}
            </pre>
            {hasMore ? (
              <Button
                size="sm"
                variant="outline"
                className="self-start"
                onClick={() => setOffsets((current) => [...current, lastPage?.next_seq ?? lastSeq])}
              >
                Load more
              </Button>
            ) : null}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function NotificationsCard({ strategyId, jobId }: Readonly<{ strategyId: string; jobId: string }>) {
  const query = useHostedJobNotifications(strategyId, jobId);
  const events = query.data?.events ?? [];
  if (query.data && events.length === 0) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Alerts</CardTitle>
        <CardDescription>
          Alerts this run sent you.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {query.isLoading ? (
          <Skeleton className="h-20 w-full rounded-lg" />
        ) : events.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            This run sent no alerts.
          </p>
        ) : (
          events.map((event) => (
            <div key={event.event_id} className="flex flex-col gap-2">
              <div className="flex items-center justify-between">
                <p className="text-sm font-medium">{event.subject ?? "Run notification"}</p>
                <span className="text-xs text-muted-foreground">{event.fired_at ?? ""}</span>
              </div>
              <p className="text-sm text-muted-foreground">{event.text}</p>
              {event.deliveries.map((delivery) => (
                <div key={delivery.delivery_id} className="rounded-lg border px-3 py-2">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium">{delivery.channel_name ?? delivery.channel_id}</span>
                    <Badge variant={delivery.status === "delivered" ? "default" : "secondary"}>
                      {plainWord(delivery.status)}
                    </Badge>
                  </div>
                  {delivery.last_error ? (
                    <p className="mt-1 text-xs text-destructive">{delivery.last_error}</p>
                  ) : null}
                  <ul className="mt-1 flex flex-col gap-0.5 text-xs text-muted-foreground">
                    {delivery.attempt_history.map((attempt) => (
                      <li key={`${delivery.delivery_id}-${attempt.attempt_no}`}>
                        Try {attempt.attempt_no}: {plainWord(attempt.outcome)}
                        {attempt.detail ? ` — ${attempt.detail}` : ""}
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
              <Separator />
            </div>
          ))
        )}
      </CardContent>
    </Card>
  );
}

function ReconciliationCard({ strategyId, jobId, attempt }: Readonly<{
  strategyId: string;
  jobId: string;
  attempt: number;
}>) {
  const query = useHostedReconciliation(strategyId, jobId);
  const reconcileMutation = useReconcileHostedJob(strategyId, jobId);
  const now = useNow();
  const inspection = query.data;
  const assessment = inspection?.assessment;

  async function reconcile() {
    try {
      await reconcileMutation.mutateAsync({ attempt });
      toast.success("Checked. The strategy can run again.");
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <WrenchIcon className="size-4" aria-hidden />
          Check this run
        </CardTitle>
        <CardDescription>
          This run did not end cleanly, so the strategy is stopped. The app checks its orders and what it
          holds before it lets it run again.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {query.isLoading ? (
          <Skeleton className="h-20 w-full rounded-lg" />
        ) : query.isError ? (
          <Alert variant="destructive">
            <AlertTitle>Could not check this run</AlertTitle>
            <AlertDescription>{hostedErrorMessage(query.error)}</AlertDescription>
          </Alert>
        ) : assessment ? (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <Badge variant={assessment.allowed ? "default" : "secondary"}>
                {assessment.allowed ? "Safe to allow" : "Not safe yet"}
              </Badge>
            </div>
            {assessment.blocking_reasons.length > 0 ? (
              <Alert variant="destructive">
                <AlertTitle className="flex items-center gap-2">
                  <ShieldAlertIcon className="size-4" aria-hidden />
                  Why it is still stopped
                </AlertTitle>
                <AlertDescription>
                  <ul className="list-disc pl-4">
                    {assessment.blocking_reasons.map((reason) => (
                      <li key={reason}>{refusalSentence(reason)}</li>
                    ))}
                  </ul>
                </AlertDescription>
              </Alert>
            ) : null}
            <details>
              <summary className="cursor-pointer text-sm text-muted-foreground">Technical details</summary>
              <pre className="mt-2 max-h-72 overflow-auto rounded-lg border bg-muted/30 p-3 font-mono text-xs">
                {JSON.stringify({ case: assessment.case, reason: assessment.reason_code, ...inspection.evidence }, null, 2)}
              </pre>
            </details>
            <Separator />
            <div className="flex items-center gap-3">
              <Button
                onClick={reconcile}
                disabled={!assessment.allowed || reconcileMutation.isPending}
              >
                Check it and allow it to run again
              </Button>
              <p className="text-xs text-muted-foreground">
                {assessment.allowed
                  ? "Nothing is bought or sold."
                  : "Available once the check above passes."}
              </p>
            </div>
            {inspection.history.length > 0 ? (
              <div>
                <p className="mb-1 text-sm font-medium">History</p>
                <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
                  {inspection.history.map((entry) => (
                    <li key={entry.id}>
                      {sentenceCase(dayAndTime(entry.created_at, now))}: {blockOutcomeLabel(entry.outcome)}
                    </li>
                  ))}
                </ul>
                {inspection.history.some((entry) => entry.outcome === "continuation") ? (
                  <p className="mt-2 text-xs text-muted-foreground">
                    This run finished cleanly, so the next one is allowed. It keeps what it bought.
                  </p>
                ) : null}
              </div>
            ) : null}
          </>
        ) : null}
      </CardContent>
    </Card>
  );
}

export function HostedJobDetailPage({ strategyId, jobId }: Readonly<{ strategyId: string; jobId: string }>) {
  const now = useNow();
  const jobQuery = useHostedJob(strategyId, jobId);
  const strategy = useHostedStrategy(strategyId).data;

  if (jobQuery.isLoading) {
    return (
      <Surface>
        <LoadingRows />
      </Surface>
    );
  }
  if (!jobQuery.data) {
    return (
      <Surface>
        <LoadError what="this run" onRetry={() => void jobQuery.refetch()} />
      </Surface>
    );
  }

  const job = jobQuery.data;
  const launched = job.handoff_at !== null;
  // A queued run can be stopped too: that prevents it from starting.
  const stoppable = ["queued", "starting", "running"].includes(job.status);

  return (
    <div className="flex flex-col gap-6">
      <div>
        <Link
          href={`/strategies/${strategyId}?tab=activity`}
          className="mb-2 inline-flex items-center gap-1 text-muted-foreground hover:text-foreground"
        >
          <ChevronLeftIcon className="size-4" aria-hidden />
          {strategy?.name ?? "Strategy"}
        </Link>
        <PageHeader
          title={job.created_at ? `Run of ${dayAndTime(job.created_at, now)}` : `Run ${job.attempt}`}
          badge={
            <>
              <ModeChip mode={job.execution_mode} />
              <span className={`rounded-sm border px-1.5 py-px text-xs font-medium ${jobStatusTone(job.status)}`}>
                {jobStatusLabel(job.status)}
              </span>
            </>
          }
        />
        {stoppable ? (
          <div className="mt-4">
            <StopCard strategyId={strategyId} jobId={jobId} attempt={job.attempt} />
          </div>
        ) : null}
        {job.stop.requested ? (
          <p className="mt-3 text-muted-foreground" data-testid="stop-state">
            {stopStateLabel(job.stop.state, launched)}
          </p>
        ) : null}
      </div>

      {job.replacement_blocked && !stoppable ? (
        <ReconciliationCard strategyId={strategyId} jobId={jobId} attempt={job.attempt} />
      ) : null}
      {job.run_id ? <ExecutionDiagnosticsCard strategyId={strategyId} jobId={jobId} running={stoppable} /> : null}
      <LogsCard strategyId={strategyId} jobId={jobId} running={stoppable} />
      <NotificationsCard strategyId={strategyId} jobId={jobId} />

      <details>
        <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">Technical details</summary>
        <dl className="mt-3 grid gap-x-6 gap-y-2 sm:grid-cols-2 [&_dd]:font-mono [&_dd]:text-xs [&_dd]:break-all [&_dt]:text-muted-foreground">
          <div>
            <dt>Job</dt>
            <dd>{job.job_id}</dd>
          </div>
          <div>
            <dt>Run</dt>
            <dd>{job.run_id ?? "Not started"}</dd>
          </div>
          <div>
            <dt>Account</dt>
            <dd>{job.account_scope}</dd>
          </div>
          <div>
            <dt>Process ended</dt>
            <dd>{launched ? (job.process_cleanup_state ?? "not confirmed") : "never started"}</dd>
          </div>
          <div>
            <dt>Needed clearing</dt>
            <dd>{job.recovery_required_at ?? "no"}</dd>
          </div>
          <div>
            <dt>Cleared</dt>
            <dd>{job.reconciled_at ?? "no"}</dd>
          </div>
        </dl>
      </details>
    </div>
  );
}
