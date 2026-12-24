"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { ShieldPlusIcon } from "lucide-react";
import { toast } from "sonner";

import { RunHistory } from "@/features/ideas/components/setup-runs";
import { useSetup } from "@/features/ideas/hooks/use-ideas";
import { ModeChip } from "@/components/shared/mode-chip";
import { LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { HostedAuthorizationPanel } from "@/features/strategies/components/hosted-authorization-panel";
import { EditExitsSheet } from "@/features/strategies/components/edit-exits-sheet";
import { ExitNowDialog } from "@/features/strategies/components/exit-now-dialog";
import { HostedExecutionRequestsPanel } from "@/features/strategies/components/hosted-execution-requests-panel";
import { ManualInterventionPanel } from "@/features/strategies/components/manual-intervention-panel";
import {
  CancelPendingWorkControl,
  FlattenControl,
  HostedOptionsPanel,
} from "@/features/strategies/components/hosted-options-panel";
import { HostedSchedulePanel } from "@/features/strategies/components/hosted-schedule-panel";
import { HostedSetupGuide } from "@/features/strategies/components/hosted-setup-guide";
import { RunNow } from "@/features/strategies/components/run-now-dialog";
import { StrategyAssistant } from "@/features/strategies/components/strategy-assistant";
import { OptionsOverview } from "@/features/strategies/components/options-overview";
import { DecisionJournal } from "@/features/strategies/components/decision-journal";
import { StrategyDetailHeader } from "@/features/strategies/components/strategy-detail-header";
import { StrategyOverviewTab, StrategyTrades } from "@/features/strategies/components/strategy-overview-tab";
import { StatusLabel } from "@/features/strategies/components/strategy-row";
import { StrategyReports } from "@/features/strategies/components/strategy-reports";
import { StrategySectionLink, StrategyTabs, type StrategyTab } from "@/features/strategies/components/strategy-tabs";
import { TimelineFeed } from "@/features/strategies/components/timeline-feed";
import { PerformancePanel } from "@/features/journal/components/performance-panel";
import {
  useCreateHostedVersion,
  useHostedJobs,
  useHostedOptions,
  useHostedSchedule,
  useHostedStrategy,
  useHostedVersions,
  useOptionRuns,
  useStopHostedJob,
  useUpdateHostedStrategy,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { useStrategyTimeline } from "@/features/strategies/hooks/use-strategy-timeline";
import { hostedErrorMessage, jobStatusLabel, jobStatusTone } from "@/features/strategies/lib/format";
import { executionModeLabel, hostedScopeOf, hostedTargets, LIVE_MODE, type HostedScope } from "@/features/strategies/lib/modes";
import { ACTIVE_RUN, needsStatus, strategyStatus } from "@/features/strategies/lib/overview";
import { eventTimeLabel } from "@/features/strategies/lib/timeline";
import { dayAndTime, sentenceCase } from "@/lib/format";
import type { HostedJobSummary, HostedStrategy, HostedVersion } from "@/lib/hosted-strategies/types";
import { useNow, useStrategiesOverview } from "@/lib/owner/queries";

function AddVersionForm({ strategyId, latest }: Readonly<{ strategyId: string; latest: HostedVersion | undefined }>) {
  const mutation = useCreateHostedVersion(strategyId);
  const [source, setSource] = useState(latest?.source ?? "");
  const [schema, setSchema] = useState(
    JSON.stringify(latest?.parameters_schema ?? { type: "object", properties: {}, required: [] }, null, 2),
  );
  const before = (latest?.capabilities_snapshot.capabilities ?? { data: true }) as Record<string, boolean>;
  const [capabilities, setCapabilities] = useState({
    data: before.data === true,
    trade: before.trade === true,
    notify: before.notify === true,
  });

  async function submit() {
    if (!source.trim()) {
      toast.error("Paste the strategy code first.");
      return;
    }
    let parametersSchema: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(schema);
      if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("schema");
      parametersSchema = parsed as Record<string, unknown>;
    } catch {
      toast.error("The settings description must be a JSON object.");
      return;
    }
    try {
      const version = await mutation.mutateAsync({ source, parameters_schema: parametersSchema, capabilities });
      toast.success(`Version ${version.version} saved. The schedule still runs its own version until you change it.`);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-1.5">
        <Label htmlFor="ver-source">Python code</Label>
        <Textarea
          id="ver-source"
          rows={18}
          spellCheck={false}
          className="max-h-[60dvh] font-mono text-xs"
          value={source}
          onChange={(event) => setSource(event.target.value)}
          placeholder={'def main(ctx):\n    ctx.progress("started")\n'}
        />
      </div>
      <details>
        <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">
          Settings and permissions
        </summary>
        <div className="mt-3 flex flex-col gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="ver-schema">Settings it accepts (JSON)</Label>
            <Textarea
              id="ver-schema"
              rows={8}
              spellCheck={false}
              className="font-mono text-xs"
              value={schema}
              onChange={(event) => setSchema(event.target.value)}
            />
          </div>
          <fieldset className="flex flex-wrap gap-x-6 gap-y-2">
            <legend className="mb-2 font-medium">It may</legend>
            {(
              [
                ["data", "Read market data"],
                ["trade", "Place trades"],
                ["notify", "Send you alerts"],
              ] as const
            ).map(([key, label]) => (
              <label key={key} className="flex items-center gap-2">
                <Checkbox
                  checked={capabilities[key]}
                  onCheckedChange={(value) => setCapabilities((current) => ({ ...current, [key]: value === true }))}
                />
                {label}
              </label>
            ))}
          </fieldset>
        </div>
      </details>
      <div>
        <Button onClick={submit} disabled={mutation.isPending || (source === latest?.source && mutation.isSuccess)}>
          <ShieldPlusIcon className="size-4" aria-hidden />
          Save as a new version
        </Button>
        <p className="mt-2 text-sm text-muted-foreground">
          Saved versions never change. To use this one, choose it in Schedule or Run now. Trading by itself needs your permission again for a new version.
        </p>
      </div>
    </div>
  );
}

function CodeTab({ strategyId, versions }: Readonly<{ strategyId: string; versions: HostedVersion[] }>) {
  const now = useNow();
  const latest = versions[versions.length - 1];
  return (
    <div id="strategy-code" className="flex scroll-mt-20 flex-col gap-8">
      <Section title={latest ? `Code, version ${latest.version}` : "Code"}>
        <AddVersionForm key={latest?.version_id ?? "first"} strategyId={strategyId} latest={latest} />
      </Section>
      {versions.length > 0 ? (
        <Section title="All versions">
          <ul className="divide-y border-y">
            {[...versions].reverse().map((version) => (
              <li key={version.version_id}>
                <details>
                  <summary className="flex cursor-pointer items-baseline justify-between gap-4 py-2.5 hover:bg-secondary/40">
                    <span className="font-medium">Version {version.version}</span>
                    <span className="text-muted-foreground">
                      {sentenceCase(dayAndTime(version.created_at, now))}
                    </span>
                  </summary>
                  <pre className="mb-3 max-h-96 overflow-auto rounded-md bg-rail p-3 font-mono text-xs">
                    {version.source}
                  </pre>
                  <p className="pb-3 font-mono text-xs break-all text-muted-foreground">
                    Code checksum {version.source_sha256}
                  </p>
                </details>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}
    </div>
  );
}

function RunsList({ strategyId, jobs }: Readonly<{ strategyId: string; jobs: HostedJobSummary[] }>) {
  const now = useNow();
  if (jobs.length === 0) return <p className="text-muted-foreground">It has not run yet.</p>;
  return (
    <Surface>
      <ul className="divide-y">
        {jobs.map((job) => (
          <li key={job.job_id} className="relative flex items-center justify-between gap-4 px-4 py-2.5 hover:bg-secondary/50">
            <Link href={`/strategies/${strategyId}/jobs/${job.job_id}`} className="after:absolute after:inset-0">
              {sentenceCase(dayAndTime(job.created_at, now)) || `Run ${job.attempt}`}
            </Link>
            <span className="flex items-center gap-2">
              {job.execution_mode === LIVE_MODE ? <ModeChip mode={job.execution_mode} /> : null}
              <span className={`rounded-sm border px-1.5 py-px text-xs font-medium ${jobStatusTone(job.status)}`}>
                {jobStatusLabel(job.status)}
              </span>
            </span>
          </li>
        ))}
      </ul>
    </Surface>
  );
}

function StopRun({ strategyId, job }: Readonly<{ strategyId: string; job: HostedJobSummary }>) {
  const [open, setOpen] = useState(false);
  const mutation = useStopHostedJob(strategyId, job.job_id);
  async function stop() {
    try {
      await mutation.mutateAsync({ attempt: job.attempt });
      toast.success("Stop requested for the strategy's worker. Positions and orders stay as they are.");
      setOpen(false);
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }
  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)}>
        Stop this run
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Stop this run?</DialogTitle>
            <DialogDescription>
              This stops only the strategy&apos;s worker, so it stops deciding. It does not close positions and does
              not cancel orders already at Kite. Its schedule stays on. To close positions, use Exit now or Sell
              everything it holds.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Keep running
            </Button>
            <Button onClick={stop} disabled={mutation.isPending}>
              Stop this run
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function OnOff({ strategy }: Readonly<{ strategy: HostedStrategy }>) {
  const mutation = useUpdateHostedStrategy(strategy.strategy_id);
  const on = strategy.status === "active";
  async function toggle() {
    try {
      await mutation.mutateAsync({ status: on ? "disabled" : "active" });
      toast.success(
        on
          ? "Switched off. It will not start again. A run already going continues until it ends."
          : "Switched on. Its schedule works again.",
      );
    } catch (error) {
      toast.error(hostedErrorMessage(error));
    }
  }
  return (
    <Button variant="outline" onClick={toggle} disabled={mutation.isPending}>
      {on ? "Switch off" : "Switch on"}
    </Button>
  );
}

/** The newest event in one line. The full feed is the Timeline. */
function LastEvent({ timeline }: Readonly<{ timeline: ReturnType<typeof useStrategyTimeline> }>) {
  const now = useNow();
  const event = timeline.events[0];
  return (
    <section aria-label="Last event" className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-y py-3">
      <h2 className="text-muted-foreground">Last event</h2>
      {event ? (
        <p className="min-w-0 break-words">
          <time dateTime={event.at} className="mr-2 text-muted-foreground tabular-nums">{eventTimeLabel(event.at, now)}</time>
          <span className={event.tone === "warn" ? "font-medium text-warn" : undefined}>{event.text}</span>
        </p>
      ) : (
        <p>{timeline.isLoading ? "Loading" : timeline.isError ? "Could not be loaded" : "Nothing has happened yet"}</p>
      )}
      <StrategySectionLink section="activity" replace className="underline underline-offset-4 sm:ml-auto">
        Open timeline
      </StrategySectionLink>
    </section>
  );
}

export function HostedStrategyDetailPage({ strategyId }: Readonly<{ strategyId: string }>) {
  const now = useNow();
  const search = useSearchParams();
  const interventionRunId = search.get("intervention")?.trim();
  const strategyQuery = useHostedStrategy(strategyId);
  const versionsQuery = useHostedVersions(strategyId);
  const jobsQuery = useHostedJobs(strategyId);
  const optionsQuery = useHostedOptions();
  const scheduleQuery = useHostedSchedule(strategyId);
  const [picked, setPicked] = useState<HostedScope | null>(null);
  const strategy = strategyQuery.data;
  const jobs = jobsQuery.data?.jobs ?? [];
  const targets = hostedTargets({
    defaultMode: strategy?.default_execution_mode ?? "",
    schedule: scheduleQuery.data,
    scheduleUnknown: scheduleQuery.isError,
    jobs,
  });
  // One book at a time: the one chosen below when it is still possible, else the run going now, the schedule, the default.
  const scope: HostedScope = picked && targets.scopes.includes(picked) ? picked : targets.primary;
  const optionRuns = useOptionRuns(strategy ? strategyId : null, scope);
  const overview = useStrategiesOverview();
  const v2 = useStrategiesV2();
  const timeline = useStrategyTimeline(strategyId);
  const [exiting, setExiting] = useState(false);
  const [editing, setEditing] = useState(false);
  const setup = useSetup(strategyId, search.get("idea")?.trim() || null);

  const versions = versionsQuery.data?.versions ?? [];
  const row = overview.data?.strategies.find((item) => item.strategy_id === strategyId);
  const live = v2.data?.strategies.find((item) => item.strategy_id === strategyId);
  const status = needsStatus(live) ?? (row ? strategyStatus(row, now) : null);
  const activeJob = jobs.find((job) => ACTIVE_RUN.has(job.status));
  // The positions, figures and Exit now come from the strategy's own row, whatever book is picked below.
  const rowMode = live?.mode ?? row?.mode;
  const rowElsewhere = Boolean(rowMode) && hostedScopeOf(rowMode) !== scope;
  const rowBook = rowMode ? executionModeLabel(rowMode) : null;
  const overviewNote = rowElsewhere ? (
    <p role="status" className="text-sm text-muted-foreground" data-testid="overview-book-note">
      Positions and figures are for <span className="font-medium text-foreground">{rowBook}</span>. Performance and strategy reports are for {executionModeLabel(scope)}.
    </p>
  ) : null;
  const realOrders = targets.realOrders || hostedScopeOf(rowMode) === "live";
  const scheduledBook = hostedScopeOf(scheduleQuery.data?.execution_mode);

  if (strategyQuery.isLoading) {
    return (
      <div className="flex flex-col gap-6">
        <Skeleton className="h-8 w-64" />
        <Surface>
          <LoadingRows />
        </Surface>
      </div>
    );
  }
  if (!strategy) {
    return (
      <Surface>
        <LoadError what="this strategy" onRetry={() => void strategyQuery.refetch()} />
      </Surface>
    );
  }

  const usesOptions =
    (optionRuns.data?.runs.length ?? 0) > 0 ||
    optionRuns.data?.coverage === "unknown" ||
    (row?.option_runs_needing_owner ?? 0) > 0;
  const setupOptionRuns = usesOptions || live?.type === "options_trade" ? optionRuns : undefined;
  const runControl = activeJob ? (
    <StopRun strategyId={strategyId} job={activeJob} />
  ) : (
    <RunNow strategy={strategy} versions={versions} jobs={jobs} />
  );

  const position =
    live && live.type === "options_trade" && live.holdings.length > 0 ? (
      <>
        <OptionsOverview row={live} onEdit={() => setEditing(true)} />
        <DecisionJournal strategyId={strategyId} mode={live.mode} revision={live.option_run_id ?? ""} />
      </>
    ) : row ? (
      <StrategyOverviewTab strategy={row} />
    ) : null;
  const overviewTab: StrategyTab = {
    label: "Overview",
    sections: [{
      value: "overview",
      label: "Overview",
      content:
        position ? (
          <div className="flex flex-col gap-6">
            {overviewNote}
            {position}
            <LastEvent timeline={timeline} />
            {/* Without live figures the header already offers these controls. */}
            {live ? (
              <Section title="Stop or close" note={`for ${executionModeLabel(scope)}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <FlattenControl strategyId={strategyId} strategyName={strategy.name} environment={scope} />
                  <CancelPendingWorkControl strategyId={strategyId} environment={scope} />
                  {usesOptions ? (
                    <Button size="sm" variant="ghost" asChild>
                      <StrategySectionLink section="advanced" replace>Option positions and repairs</StrategySectionLink>
                    </Button>
                  ) : null}
                </div>
              </Section>
            ) : null}
          </div>
        ) : overview.isLoading ? (
          <Surface>
            <LoadingRows />
          </Surface>
        ) : (
          <Surface>
            <LoadError what="what it holds" onRetry={() => void overview.refetch()} />
          </Surface>
        ),
    }],
  };
  const timelineTab: StrategyTab = {
    label: "Timeline",
    sections: [{
      value: "activity",
      label: "Timeline",
      content: (
        <div className="flex flex-col gap-8">
          <Section title="What happened" note="in plain words, newest first">
            <TimelineFeed
              events={timeline.events}
              loading={timeline.isLoading}
              error={timeline.isError}
              onRetry={timeline.refetch}
              emptyText="Nothing has happened yet. It shows here after the first request or run."
            />
          </Section>
          <Section title="Runs">
            {jobsQuery.isLoading ? (
              <Surface>
                <LoadingRows rows={2} />
              </Surface>
            ) : jobsQuery.isError ? (
              <Surface>
                <LoadError what="the runs" onRetry={() => void jobsQuery.refetch()} />
              </Surface>
            ) : (
              <RunsList strategyId={strategyId} jobs={jobs} />
            )}
          </Section>
          <Section title="Trades it asked for" action={<CancelPendingWorkControl strategyId={strategyId} environment={scope} />}>
            <HostedExecutionRequestsPanel strategyId={strategyId} />
          </Section>
          {row ? <StrategyTrades strategy={row} /> : null}
          <StrategyReports strategyId={strategyId} mode={scope} />
        </div>
      ),
    }],
  };
  const performanceTab: StrategyTab = {
    label: "Performance",
    sections: [{
      value: "performance",
      label: "Performance",
      content: (
        <div className="flex flex-col gap-8">
          <PerformancePanel key={scope} strategyId={strategyId} mode={scope} />
          <RunHistory strategyId={strategyId} environment={scope} />
        </div>
      ),
    }],
  };
  const manageTab: StrategyTab = {
    label: "Manage",
    sections: [{
      value: "setup",
      label: "Checklist",
      content: <HostedSetupGuide strategy={strategy} versions={versions} jobs={jobs}
        optionRuns={setupOptionRuns} optionRunsScope={scope} />,
    },
    {
      value: "schedule",
      label: "Schedule",
      content: (
        <HostedSchedulePanel strategy={strategy} versions={versions} options={optionsQuery.data} />
      ),
    },
    {
      value: "limits",
      label: "Money",
      content: (
        <HostedAuthorizationPanel
          strategy={strategy} versions={versions} options={optionsQuery.data}
          risk={!v2.isError && live?.mode === strategy.default_execution_mode ? live.risk : undefined}
        />
      ),
    },
    {
      value: "advanced",
      label: "Controls and code",
      content: (
        <div className="flex flex-col gap-8">
          <Section title="Close everything it holds" note="step by step, with progress">
            <div className="flex flex-wrap items-center gap-3">
              <FlattenControl strategyId={strategyId} strategyName={strategy.name} environment={scope} />
              <OnOff strategy={strategy} />
            </div>
          </Section>
          {usesOptions ? (
            <Section title="Options positions">
              <HostedOptionsPanel strategyId={strategyId} environment={scope} interventionRunId={interventionRunId} />
            </Section>
          ) : null}
          {versionsQuery.isLoading ? (
            <Skeleton className="h-64 w-full" />
          ) : (
            <CodeTab strategyId={strategyId} versions={versions} />
          )}
        </div>
      ),
    }],
  };

  return (
    <div className="flex flex-col gap-6">
      <StrategyDetailHeader
        name={strategy.name}
        description={strategy.description}
        mode={rowMode ?? strategy.default_execution_mode}
        row={live}
        loading={v2.isLoading}
        failed={!live && !v2.isLoading}
        onRetry={() => void v2.refetch()}
        onExit={() => setExiting(true)}
        onEdit={() => setEditing(true)}
        runControl={runControl}
        stopControl={activeJob ? <StopRun strategyId={strategyId} job={activeJob} /> : null}
        setup={setup}
        fallbackActions={
          <>
            {runControl}
            <OnOff strategy={strategy} />
            <FlattenControl strategyId={strategyId} strategyName={strategy.name} environment={scope} />
          </>
        }
      />
      {status && (!live || live.tab === "paused" || status.kind === "attention" || status.kind === "waiting") ? (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 break-words">
          <StatusLabel kind={status.kind} label={status.label} />
          <span className="text-muted-foreground">{status.sentence}</span>
          {status.kind === "attention" || status.kind === "waiting" ? (
            <Link href={status.href} className="font-medium underline underline-offset-4">
              See details
            </Link>
          ) : null}
        </p>
      ) : null}
      {targets.mixed || realOrders || rowElsewhere ? (
        <div
          role={targets.mixed || realOrders ? "alert" : undefined}
          className={`space-y-2 rounded-md border px-3 py-2 text-sm ${realOrders ? "border-live/40" : ""}`}
          data-testid="scope-banner"
        >
          {realOrders || scheduleQuery.isError ? (
            <p>
              {realOrders ? <span className="font-medium text-live">Real orders may be sent.</span> : null}
              {scheduleQuery.isError ? " Its schedule could not be read." : ""}
            </p>
          ) : null}
          {targets.mixed || rowElsewhere ? (
            <div className="flex flex-wrap gap-x-8 gap-y-2">
              {rowBook ? (
                <div role="status" data-testid="row-book-note">
                  <div className="text-xs text-muted-foreground">Positions, P&amp;L and Exit now</div>
                  <div className="py-1 font-medium">{rowBook}</div>
                </div>
              ) : null}
              <div data-testid="scope-book">
                <div className="text-xs text-muted-foreground">Options list, history, performance and Flatten</div>
                {targets.mixed ? (
                  <div className="mt-1 flex flex-wrap items-center gap-1" role="group" aria-label="Book for the option list, history, performance and Flatten">
                    {targets.scopes.map((item) => (
                      <Button key={item} size="sm" variant={item === scope ? "default" : "outline"}
                        aria-pressed={item === scope} onClick={() => setPicked(item)}>
                        {executionModeLabel(item)}
                      </Button>
                    ))}
                    {scheduledBook ? <span className="ml-1 text-xs text-muted-foreground">Schedule · {executionModeLabel(scheduledBook)}</span> : null}
                  </div>
                ) : (
                  <div className="py-1 font-medium">{executionModeLabel(scope)}</div>
                )}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
      {interventionRunId ? (
        <ManualInterventionPanel key={interventionRunId} strategyId={strategyId} optionRunId={interventionRunId} deepLink />
      ) : null}
      <StrategyAssistant initiallyOpen={search.get("ask") === "1"} strategyId={strategyId} mode={scope} jobs={jobs} />
      <StrategyTabs tabs={[overviewTab, timelineTab, performanceTab, manageTab]} />
      <ExitNowDialog
        row={exiting && live ? live : null}
        book={rowElsewhere ? (rowBook ?? undefined) : undefined}
        onOpenChange={(open) => !open && setExiting(false)}
      />
      <EditExitsSheet row={editing ? (live ?? null) : null} onOpenChange={(open) => !open && setEditing(false)} />
    </div>
  );
}
