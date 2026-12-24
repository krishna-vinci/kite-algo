"use client";

import Link from "next/link";
import { useMutation } from "@tanstack/react-query";
import { useSyncExternalStore, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { StrategySectionLink } from "@/features/strategies/components/strategy-tabs";
import { OptionBackupStatus } from "@/features/strategies/components/option-backup-status";
import { RunNow } from "@/features/strategies/components/run-now-dialog";
import { useOptionExits } from "@/features/strategies/hooks/use-strategies-v2";
import { useAuthorization, useHostedJob, useHostedSchedule, type useOptionRuns } from "@/features/strategies/hooks/use-hosted-strategies-queries";
import { jobStatusLabel, scheduleCadenceLabel } from "@/features/strategies/lib/format";
import { environmentLabel, executionModeLabel } from "@/features/strategies/lib/modes";
import { age, dayAndTime, plainWord } from "@/lib/format";
import { checkSourceReadiness } from "@/lib/hosted-strategies/api";
import type { HostedJobSummary, HostedStrategy, HostedVersion } from "@/lib/hosted-strategies/types";
import { useNow } from "@/lib/owner/queries";

function subscribeToConnection(listener: () => void) {
  window.addEventListener("online", listener);
  window.addEventListener("offline", listener);
  return () => {
    window.removeEventListener("online", listener);
    window.removeEventListener("offline", listener);
  };
}

const BACKUP_INVENTORY_FRESH_SECONDS = 60;

function Step({ title, action, children }: Readonly<{ title: string; action?: ReactNode; children: ReactNode }>) {
  return (
    <li className="grid gap-2 px-3 py-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:px-4">
      <div className="min-w-0 space-y-1 break-words">
        <h3 className="font-medium">{title}</h3>
        <div className="space-y-1 text-sm text-muted-foreground tabular-nums">{children}</div>
      </div>
      {action ? <div className="flex flex-wrap items-start gap-2">{action}</div> : null}
    </li>
  );
}

export function HostedSetupGuide({ strategy, versions, jobs, optionRuns, optionRunsScope }: Readonly<{
  strategy: HostedStrategy;
  versions: HostedVersion[];
  jobs: HostedJobSummary[];
  /** The book `optionRuns` was read for. Omitted: the strategy default. */
  optionRunsScope?: string;
  optionRuns?: Pick<ReturnType<typeof useOptionRuns>, "data" | "dataUpdatedAt" | "isError" | "isPaused" | "isPending" | "isFetching" | "refetch">;
}>) {
  const id = strategy.strategy_id;
  const now = useNow();
  const online = useSyncExternalStore(subscribeToConnection, () => navigator.onLine, () => true);
  const scheduleQuery = useHostedSchedule(id);
  const authorization = useAuthorization(id);
  const schedule = scheduleQuery.isError ? null : scheduleQuery.data;
  const latest = versions.at(-1);
  const version = schedule ? versions.find((item) => item.version_id === schedule.version_id) : latest;
  const environment = schedule?.execution_mode ?? strategy.default_execution_mode;
  const practice = jobs.find((job) => job.execution_mode === "paper");
  const practiceQuery = useHostedJob(id, practice?.job_id ?? null);
  const grant = authorization.isError ? null : authorization.data?.active_grant;
  const grantMatches = grant?.version_id === version?.version_id && grant?.source_sha256 === version?.source_sha256 &&
    grant?.execution_environment === environment && grant?.account_id === (schedule?.account_scope ?? strategy.default_account_scope);
  const readiness = useMutation({
    mutationFn: async (reviewed: HostedVersion) => ({
      versionId: reviewed.version_id, digest: reviewed.source_sha256, result: await checkSourceReadiness(reviewed.source),
    }),
  });
  const checks = readiness.data?.versionId === version?.version_id && readiness.data?.digest === version?.source_sha256
    ? readiness.data?.result : undefined;
  const findings = checks?.checks.filter((item) => item.status !== "ok") ?? [];
  const capabilities = version?.capabilities_snapshot.capabilities;
  const permissions = capabilities && typeof capabilities === "object" ? [
    "data" in capabilities && capabilities.data === true ? "market data" : null,
    "trade" in capabilities && capabilities.trade === true ? "trading" : null,
    "notify" in capabilities && capabilities.notify === true ? "notifications" : null,
  ].filter(Boolean).join(", ") : null;
  const configuredTrigger = schedule?.params_snapshot.trigger;
  const trigger = configuredTrigger && typeof configuredTrigger === "object" && "kind" in configuredTrigger &&
    typeof configuredTrigger.kind === "string" ? plainWord(configuredTrigger.kind) : null;
  const switchedOff = strategy.status !== "active" || schedule?.enabled === false;
  const paused = !switchedOff && schedule?.manually_paused === true;
  const scheduled = Boolean(schedule?.enabled && !paused && !switchedOff);
  const scheduleState = switchedOff ? "Switched off" : paused ? "Paused" : "On";
  const live = environment === "live";
  const exitRun = optionRuns?.data?.runs.find((run) => run.status !== "exited" && run.status !== "settled");
  const exits = useOptionExits(id, exitRun?.option_run_id ?? null, { poll: false });
  const practiceMatches = version && practiceQuery.data?.version_id === version.version_id;
  const backupAge = optionRuns?.dataUpdatedAt ? Math.max(0, (now.getTime() - optionRuns.dataUpdatedAt) / 1000) : null;
  const backupPaused = !online || optionRuns?.isPaused;
  const backupData = !backupPaused && !optionRuns?.isError && backupAge !== null && backupAge <= BACKUP_INVENTORY_FRESH_SECONDS
    ? optionRuns?.data : undefined;
  const runsWithBackupStatus = backupData?.runs.filter((run) =>
    (run.status !== "exited" && run.status !== "settled") ||
    (run.backup_protection && run.backup_protection.state !== "server_only"),
  ) ?? [];

  return (
    <section aria-labelledby="setup-guide-title" className="space-y-3">
      <h2 id="setup-guide-title" className="text-lg font-semibold">Setup checklist</h2>
      <ol className="divide-y rounded-lg border">
        <Step title="Code and permissions" action={<>
          <Button variant="outline" size="sm" asChild><StrategySectionLink section="advanced">Review code</StrategySectionLink></Button>
          {version ? <Button variant="outline" size="sm" disabled={readiness.isPending}
            onClick={() => readiness.mutate(version)}>Check saved code</Button> : null}
        </>}>
          <p>{version ? `Version ${version.version}${schedule ? " is pinned to the schedule." : " is the newest saved version."}`
            : schedule ? "The scheduled version could not be verified." : "Add a Python version to begin."}</p>
          {permissions ? <p>Declared permissions · {permissions}.</p> : null}
          {checks ? (
            <>
              <p role="status">{checks.status === "blocked" ? "The runner check found a blocker."
                : findings.length ? "The runner could only check some requirements." : "The saved source passed the runner’s static checks."}</p>
              {findings.length ? <ul className="list-disc pl-4">{findings.map((item) =>
                <li key={item.id}>{item.detail}</li>)}</ul> : null}
            </>
          ) : readiness.isError ? <p role="status">The source check could not be read. Try again.</p> : null}
          {version && latest && latest.version_id !== version.version_id ? (
            <details>
              <summary className="cursor-pointer">Compare with version {latest.version}</summary>
              <div className="grid gap-2 pt-2 md:grid-cols-2">
                {[version, latest].map((item) => <div key={item.version_id}>
                  <p>Version {item.version}</p>
                  <pre className="max-h-64 overflow-auto rounded border p-2 text-xs">{item.source}</pre>
                </div>)}
              </div>
            </details>
          ) : null}
        </Step>
        <Step title="Trigger and market inputs" action={
          <Button variant="outline" size="sm" asChild><StrategySectionLink section="schedule">Review schedule</StrategySectionLink></Button>
        }>
          {scheduleQuery.isError ? <p>Schedule evidence is unavailable.</p> : scheduleQuery.isPending ? <p>Reading the schedule…</p>
            : schedule ? <>
              <p>{scheduleCadenceLabel(schedule)} · {environmentLabel(schedule.execution_mode)} · {scheduleState}</p>
              {switchedOff ? <p>Switched off: it will not start until you switch it on.</p>
                : paused ? <p>Paused: it resumes when you resume the schedule.</p> : null}
              <p>{live ? "Each run can send real orders to Kite." : "Runs here send no real orders."}</p>
              <p>{schedule.next_occurrence_at && scheduled ? `Next scheduled run ${dayAndTime(schedule.next_occurrence_at, now)}.`
                : "No upcoming run shown."}</p>
              {schedule.schedule_kind === "market_session" ?
                <p>{trigger ? `Configured trigger ${trigger}.` : "The running code selects its trigger."} Review feed and indicator readiness in practice.</p> : null}
            </> : <p>Use Schedule to set a time or market session and review the exchange calendar.</p>}
        </Step>
        <Step title="Practice and execution evidence" action={practice ? (
          <Button variant="outline" size="sm" asChild><Link href={`/strategies/${encodeURIComponent(id)}/jobs/${encodeURIComponent(practice.job_id)}`}>Open practice run</Link></Button>
        ) : undefined}>
          {practice ? <p>Latest practice run · {jobStatusLabel(practice.status)}. {practiceMatches
            ? "This run uses the reviewed version." : "Check the recorded version before comparing results."}</p>
            : <p>{live ? "No practice run is recorded. Real-money runs are under Performance."
              : "No paper run is recorded for this setup."}</p>}
          {strategy.default_execution_mode === "paper" && strategy.default_job_kind === "finite" ? (
            <RunNow strategy={strategy} versions={versions} jobs={jobs} paperPractice />
          ) : strategy.default_execution_mode === "paper" ?
            <p>Use a paper market-session schedule to exercise streaming triggers.</p>
            : <p>Use a paper setup with the same version of the source for practice.</p>}
          {practice ? <p>Open the run for logs, fills and execution diagnostics.</p> : null}
          <p>Practice runs send no real orders. A replay re-runs the same code, so its results are not a promise of live fills.</p>
          <details>
            <summary className="w-fit cursor-pointer text-foreground">If a run made no trades</summary>
            <ol className="list-decimal space-y-0.5 pt-1 pl-5">
              <li>Open the run and read its logs for errors.</li>
              <li>Check that the trigger fired.</li>
              <li>Check that market data arrived.</li>
              <li>Check whether a limit or permission blocked an order.</li>
            </ol>
          </details>
        </Step>
        <Step title="Money and permission" action={
          <Button variant="outline" size="sm" asChild><StrategySectionLink section="limits">Review permission</StrategySectionLink></Button>
        }>
          {authorization.isError || authorization.isPending ? <p>{authorization.isError ? "Authorization evidence is unavailable." : "Reading authorization…"}</p>
            : authorization.data?.authorization_mode === "approval_based" ? <p>Trades require approval under the current setup mode.</p>
              : grant && grantMatches && authorization.data?.grant_usable ? <p>
                Standing permission covers version {grant.version_number} in {environmentLabel(grant.execution_environment)}{grant.expires_at
                  ? ` until ${dayAndTime(grant.expires_at, now)}` : ""}.
              </p> : <p>Review the allocation, exits and grant for the scheduled version before enabling autonomous trading.</p>}
        </Step>
        {exitRun ? (
          <Step title="Approved exit rules">
            {exits.isError ? <p>Exit rules could not be read.</p> : exits.isPending ? <p>Reading exit rules…</p>
              : exits.data.rules.length === 0 ? <p>No exit rules are set on the open options run.</p>
                : <ul className="list-disc pl-4">{exits.data.rules.map((rule) =>
                  <li key={rule.rule}>{rule.label}{rule.level !== null ? ` · ${rule.level}` : ""}</li>)}</ul>}
          </Step>
        ) : null}
        {optionRuns ? (
          <Step title="Backup protection" action={<>
            <Button variant="outline" size="sm" disabled={backupPaused || optionRuns.isFetching}
              onClick={() => void optionRuns.refetch()}>Refresh coverage</Button>
            {runsWithBackupStatus.length ? (
              <Button variant="outline" size="sm" asChild><StrategySectionLink section="advanced">Review option positions</StrategySectionLink></Button>
            ) : null}
          </>}>
            <p>{optionRunsScope ? "Showing" : "Default mode"} · {executionModeLabel(optionRunsScope ?? strategy.default_execution_mode)}{backupAge !== null ? ` · Inventory read ${age(backupAge)} ago` : ""}</p>
            {backupPaused ? <p>Coverage refresh paused. Reconnect to check current coverage.</p>
              : optionRuns.isPending ? <p>Reading backup inventory…</p>
              : optionRuns.isError ? <p>Backup inventory could not be fully checked.</p>
              : !backupData ? <p>Backup inventory is out of date. Refresh to check current coverage.</p>
              : backupData.coverage_reason === "option_backup_inventory_truncated" ? <p>Some runs with possible backup protection are missing from this list.</p>
              : backupData.coverage === "unknown" ? <p>Backup inventory could not be fully checked.</p> : null}
            {runsWithBackupStatus.length ? <ul className="space-y-1">
              {runsWithBackupStatus.map((run) => <li key={run.option_run_id}>
                {run.underlying} · {run.expiry} · <OptionBackupStatus protection={run.backup_protection} />
              </li>)}
            </ul> : backupData && backupData.coverage !== "unknown" ? <p>No option run with open or unresolved backup status was listed in this mode.</p> : null}
          </Step>
        ) : null}
      </ol>
    </section>
  );
}
