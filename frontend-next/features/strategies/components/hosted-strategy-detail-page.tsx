"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { ShieldPlusIcon } from "lucide-react";
import { toast } from "sonner";

import { RunHistory } from "@/features/ideas/components/setup-runs";
import { useSetupIndex } from "@/features/ideas/hooks/use-ideas";
import { ModeChip } from "@/components/shared/mode-chip";
import { LoadError, LoadingRows, Section, Surface } from "@/components/shared/page";
import { UrlTabs, type UrlTab } from "@/components/shared/url-tabs";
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
import { OptionsOverview } from "@/features/strategies/components/options-overview";
import { StrategyDetailHeader } from "@/features/strategies/components/strategy-detail-header";
import { StrategyOverviewTab } from "@/features/strategies/components/strategy-overview-tab";
import { StatusLabel } from "@/features/strategies/components/strategy-row";
import { TimelineFeed } from "@/features/strategies/components/timeline-feed";
import { PerformancePanel } from "@/features/journal/components/performance-panel";
import {
  useCreateHostedVersion,
  useHostedJobs,
  useHostedOptions,
  useHostedStrategy,
  useHostedVersions,
  useOptionRuns,
  useStopHostedJob,
  useUpdateHostedStrategy,
} from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { useStrategyTimeline } from "@/features/strategies/hooks/use-strategy-timeline";
import { hostedErrorMessage, jobStatusLabel, jobStatusTone } from "@/features/strategies/lib/format";
import { LIVE_MODE } from "@/features/strategies/lib/modes";
import { ACTIVE_RUN, strategyStatus } from "@/features/strategies/lib/overview";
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
    <div className="flex flex-col gap-8">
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
      toast.success("Stop requested. What it holds stays as it is.");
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
              The strategy stops deciding. It does not cancel orders already at Kite and does not sell what it
              holds. Its schedule stays on.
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

export function HostedStrategyDetailPage({ strategyId }: Readonly<{ strategyId: string }>) {
  const now = useNow();
  const interventionRunId = useSearchParams().get("intervention")?.trim();
  const strategyQuery = useHostedStrategy(strategyId);
  const versionsQuery = useHostedVersions(strategyId);
  const jobsQuery = useHostedJobs(strategyId);
  const optionsQuery = useHostedOptions();
  const optionRuns = useOptionRuns(strategyId);
  const overview = useStrategiesOverview();
  const v2 = useStrategiesV2();
  const timeline = useStrategyTimeline(strategyId);
  const [exiting, setExiting] = useState(false);
  const [editing, setEditing] = useState(false);
  const setups = useSetupIndex();
  const setup = setups.index.get(strategyId) ?? null;

  const strategy = strategyQuery.data;
  const versions = versionsQuery.data?.versions ?? [];
  const jobs = jobsQuery.data?.jobs ?? [];
  const row = overview.data?.strategies.find((item) => item.strategy_id === strategyId);
  const live = v2.data?.strategies.find((item) => item.strategy_id === strategyId);
  const status = row ? strategyStatus(row, now) : null;
  const activeJob = jobs.find((job) => ACTIVE_RUN.has(job.status));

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

  const isLive = strategy.default_execution_mode === LIVE_MODE;
  const usesOptions =
    (optionRuns.data?.runs.length ?? 0) > 0 ||
    optionRuns.data?.coverage === "unknown" ||
    (row?.option_runs_needing_owner ?? 0) > 0;
  const setupOptionRuns = usesOptions || live?.type === "options_trade"
    ? (optionRuns.isError ? null : optionRuns.data ?? null)
    : undefined;
  const runControl = activeJob ? (
    <StopRun strategyId={strategyId} job={activeJob} />
  ) : (
    <RunNow strategy={strategy} versions={versions} jobs={jobs} />
  );

  const history = (
    <RunHistory strategyId={strategyId} environment={strategy.default_execution_mode === LIVE_MODE ? "live" : "paper"} />
  );
  const tabs: UrlTab[] = [
    {
      value: "overview",
      label: "Overview",
      content:
        live && live.type === "options_trade" && live.holdings.length > 0 ? (
          <div className="flex flex-col gap-6">
            <OptionsOverview row={live} onEdit={() => setEditing(true)} />
            {history}
          </div>
        ) : row ? (
          <div className="flex flex-col gap-8">
            <StrategyOverviewTab strategy={row} />
            <Section title="Latest" action={<Link href="?tab=activity" replace scroll={false} className="text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline">All events</Link>}>
              <TimelineFeed events={timeline.events} loading={timeline.isLoading} error={timeline.isError} onRetry={timeline.refetch} limit={3} />
            </Section>
            {history}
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
    },
    {
      value: "setup",
      label: "Setup",
      content: <HostedSetupGuide strategy={strategy} versions={versions} jobs={jobs}
        optionRuns={setupOptionRuns} />,
    },
    {
      value: "performance",
      label: "Performance",
      content: <PerformancePanel strategyId={strategyId} mode={strategy.default_execution_mode} />,
    },
    {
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
          <Section title="Trades it asked for" action={<CancelPendingWorkControl strategyId={strategyId} />}>
            <HostedExecutionRequestsPanel strategyId={strategyId} />
          </Section>
        </div>
      ),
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
        <HostedAuthorizationPanel strategy={strategy} versions={versions} options={optionsQuery.data} />
      ),
    },
    {
      value: "advanced",
      label: "Advanced",
      content: (
        <div className="flex flex-col gap-8">
          <Section title="Close everything it holds" note="step by step, with progress">
            <div className="flex flex-wrap items-center gap-3">
              <FlattenControl strategyId={strategyId} strategyName={strategy.name} live={isLive} />
              <OnOff strategy={strategy} />
            </div>
          </Section>
          {usesOptions ? (
            <Section title="Options positions">
              <HostedOptionsPanel strategyId={strategyId} live={isLive} interventionRunId={interventionRunId} />
            </Section>
          ) : null}
          {versionsQuery.isLoading ? (
            <Skeleton className="h-64 w-full" />
          ) : (
            <CodeTab strategyId={strategyId} versions={versions} />
          )}
        </div>
      ),
    },
  ];

  return (
    <div className="flex flex-col gap-6">
      <StrategyDetailHeader
        name={strategy.name}
        description={strategy.description}
        mode={strategy.default_execution_mode}
        row={live}
        loading={v2.isLoading}
        failed={!live && !v2.isLoading}
        onRetry={() => void v2.refetch()}
        onExit={() => setExiting(true)}
        onEdit={() => setEditing(true)}
        runControl={runControl}
        setup={setup}
        fallbackActions={
          <>
            {runControl}
            <OnOff strategy={strategy} />
            <FlattenControl strategyId={strategyId} strategyName={strategy.name} live={isLive} />
          </>
        }
      />
      {status && (!live || status.kind === "attention" || status.kind === "waiting") ? (
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <StatusLabel kind={status.kind} label={status.label} />
          <span className="text-muted-foreground">{status.sentence}</span>
          {status.kind === "attention" || status.kind === "waiting" ? (
            <Link href={status.href} className="font-medium underline underline-offset-4">
              See details
            </Link>
          ) : null}
        </p>
      ) : null}
      {interventionRunId ? (
        <ManualInterventionPanel key={interventionRunId} strategyId={strategyId} optionRunId={interventionRunId} deepLink />
      ) : null}
      <UrlTabs tabs={tabs} label="Strategy" />
      <ExitNowDialog row={exiting ? (live ?? null) : null} onOpenChange={(open) => !open && setExiting(false)} />
      <EditExitsSheet row={editing ? (live ?? null) : null} onOpenChange={(open) => !open && setEditing(false)} />
    </div>
  );
}
