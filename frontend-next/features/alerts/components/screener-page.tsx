"use client";

import { plainWord } from "@/lib/format";
import Link from "next/link";
import { AlertCircleIcon, PlayIcon } from "lucide-react";
import { useRef, useState, type Ref } from "react";
import { flushSync } from "react-dom";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Panel } from "@/components/operator/panel";
import { StatusBadge } from "@/components/operator/status-badge";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { screenerLinks } from "@/features/alerts/lib/screener-links";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import {
  useAlertsCapabilities,
  useAlertsLifecycle,
  useAlertsScreenerAttachments,
  useAlertsScreenerDataStatus,
  useAlertsScreenerMutations,
  useAlertsScreenerRun,
  useAlertsScreenerRuns,
  useAlertsScreenerWarm,
  useAlertsWorkflow,
} from "@/features/alerts/hooks/use-alerts-queries";
import { alertsErrorMessage, isNotFound } from "@/features/alerts/lib/errors";
import { formatTimestamp } from "@/features/alerts/lib/format";
import { describeSchedule } from "@/features/alerts/components/watching-list";
import { deriveLifecycle } from "@/features/alerts/lib/status";
import { readScreenerRun } from "@/features/alerts/lib/run-summary";
import type { AlertsScreenerRun, AlertsScreenerRunMember } from "@/features/alerts/types";
import { newIdempotencyKey } from "@/lib/ids";

function runStatusTone(status: string): "positive" | "warning" | "danger" | "neutral" {
  if (status === "complete") return "positive";
  if (status === "partial") return "warning";
  if (status === "failed") return "danger";
  return "neutral";
}

const KNOWN_STATUS = new Set(["running", "complete", "partial", "failed"]);
const hasMatches = (run: AlertsScreenerRun) => run.status === "complete" || run.status === "partial";

function coverageNumber(run: AlertsScreenerRun, key: string): number | null {
  const value = run.coverage?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** What happened, in words. A run with an unknown state or no counts is never read as "nothing matched". */
function runSummary(run: AlertsScreenerRun): string {
  if (!KNOWN_STATUS.has(run.status)) return `This run is marked “${plainWord(run.status)}”. Its results may not be complete.`;
  if (hasMatches(run) && coverageNumber(run, "evaluated") == null) return "This run did not say how many symbols it checked.";
  return readScreenerRun(run).summary;
}

function emptyText(run: AlertsScreenerRun): string {
  const evaluated = coverageNumber(run, "evaluated");
  if (evaluated === 0) return "No symbols were checked, so this is not a market result.";
  if (run.status === "partial") return "No matches among the symbols that could be checked.";
  return evaluated == null ? "No matches are listed." : "No symbols matched.";
}

/** Newest by creation time. The server's order decides when the times cannot be read. */
function newestFirst(runs: AlertsScreenerRun[]): AlertsScreenerRun[] {
  const time = (run: AlertsScreenerRun) => Date.parse(run.created_at ?? "") || 0;
  return [...runs].sort((a, b) => time(b) - time(a));
}

function plainValue(value: unknown): string {
  if (value === null || value === undefined) return "not available";
  if (typeof value === "number") {
    return value.toLocaleString("en-IN", { maximumFractionDigits: Math.abs(value) < 1 ? 4 : 2 });
  }
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value)) return formatTimestamp(value) ?? value;
  return String(value);
}

/** Computed values, coverage and data times as "name value" pairs. Nested blocks have no short reading. */
function summarizeRecord(record: Record<string, unknown> | null | undefined): string | null {
  const entries = Object.entries(record ?? {}).filter(([, value]) => value === null || typeof value !== "object");
  if (entries.length === 0) return null;
  return entries.map(([key, value]) => `${key.replaceAll("_", " ")} ${plainValue(value)}`).join(" · ");
}

function MatchTable({ matches }: Readonly<{ matches: AlertsScreenerRunMember[] }>) {
  return (
    <Table aria-label="Matches">
      <TableHeader>
        <TableRow>
          <TableHead className="w-14">Rank</TableHead>
          <TableHead>Symbol</TableHead>
          <TableHead className="text-right">Score</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {matches.map((member) => (
          <TableRow key={member.instrument_key}>
            <TableCell className="align-top tabular-nums">{member.rank ?? "–"}</TableCell>
            {/* The values sit under the symbol, so a phone never scrolls sideways to read them. */}
            <TableCell className="break-words whitespace-normal">
              <span className="font-medium">{member.instrument_key}</span>
              <span className="block text-xs text-muted-foreground tabular-nums">{summarizeRecord(member.values)}</span>
            </TableCell>
            <TableCell className="text-right align-top tabular-nums">
              {member.score === null ? "–" : member.score.toFixed(4)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function RunMembers({ run: row, scope }: Readonly<{ run: AlertsScreenerRun; scope: string | null }>) {
  const runQuery = useAlertsScreenerRun(row.run_id, scope);
  if (runQuery.isLoading) return <Skeleton className="h-32 w-full rounded-md" />;
  const retry = (
    <Button size="xs" variant="outline" disabled={runQuery.isFetching} onClick={() => void runQuery.refetch()}>
      Try again
    </Button>
  );
  if (!runQuery.data) {
    // A failed read is not an empty result.
    return (
      <Alert variant="destructive">
        <AlertCircleIcon />
        <AlertTitle>Could not load the matches</AlertTitle>
        <AlertDescription>
          {alertsErrorMessage(runQuery.error, "The run detail request failed.")}
          {retry}
        </AlertDescription>
      </Alert>
    );
  }

  const { members, member_count: total, run } = runQuery.data;
  const usable = hasMatches(run);
  const matches = usable
    ? members.filter((member) => member.passed).sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || 0)
    : [];
  const others = usable ? members.filter((member) => !member.passed) : members;
  const qualifying = coverageNumber(run, "qualifying");
  const unlisted = usable && qualifying != null && qualifying > matches.length;
  const coverage = summarizeRecord(run.coverage);

  return (
    <div className="flex flex-col gap-3">
      {runQuery.error ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-warn">
          Could not refresh these matches. They may be old.
          {retry}
        </div>
      ) : null}
      {matches.length > 0 ? (
        <div className="border-y">
          <MatchTable matches={matches} />
        </div>
      ) : usable && !unlisted ? (
        <p className="border-y py-4 text-sm">{emptyText(run)}</p>
      ) : null}
      {unlisted ? (
        <p className="text-sm text-warn">
          The run found {qualifying} matches, but only {matches.length} {matches.length === 1 ? "is" : "are"} listed here.
        </p>
      ) : null}
      {others.length > 0 || coverage || total > members.length ? (
        <details className="text-sm">
          <summary className="w-fit cursor-pointer py-1 text-muted-foreground hover:text-foreground">
            {usable ? "Not matched" : "Symbols in this run"} ({others.length}) and coverage
          </summary>
          {coverage ? <p className="mt-1 text-xs break-words text-muted-foreground">Coverage: {coverage}</p> : null}
          {total > members.length ? (
            <p className="mt-1 text-xs text-muted-foreground">
              Showing {members.length} of {total} symbols in this run.
            </p>
          ) : null}
          <ul className="mt-2 divide-y border-y">
            {others.map((member) => (
              <li key={member.instrument_key} className="flex flex-wrap justify-between gap-x-4 gap-y-0.5 py-2">
                <span className="min-w-0 break-words">{member.instrument_key}</span>
                {/* Carried through so the owner sees why, not just that it is missing. */}
                <span className="min-w-0 text-xs break-words text-muted-foreground">
                  {member.exclusion_reason
                    ? /^\w+$/.test(member.exclusion_reason) ? plainWord(member.exclusion_reason) : member.exclusion_reason
                    : member.passed ? "Passed" : "No reason given"}
                </span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function resultTitle(run: AlertsScreenerRun, latest: boolean): string {
  if (!latest) return hasMatches(run) ? "Matches from an earlier run" : "Earlier run";
  if (hasMatches(run)) return "Latest matches";
  if (run.status === "running") return "Scan in progress";
  return run.status === "failed" ? "Latest run failed" : "Latest run";
}

/** One run's result. Its state comes from the run list, so a problem shows even when the matches cannot be read. */
function RunResult({
  run,
  latest,
  lastComplete,
  scope,
  headingRef,
  onShow,
}: Readonly<{
  run: AlertsScreenerRun;
  latest: AlertsScreenerRun;
  /** An older complete run, offered when the one shown is the latest and has no complete result. */
  lastComplete: AlertsScreenerRun | undefined;
  scope: string | null;
  headingRef: Ref<HTMLHeadingElement>;
  onShow: (run: AlertsScreenerRun) => void;
}>) {
  const isLatest = run.run_id === latest.run_id;
  const running = run.status === "running";
  const summary = runSummary(run);
  const finished = formatTimestamp(run.completed_at);
  const created = formatTimestamp(run.created_at);
  const asOf = formatTimestamp(run.as_of);
  const freshness = summarizeRecord(run.data_freshness);
  const time = finished && !running ? `Finished ${finished}` : created ? `Started ${created}` : "Time not reported";

  return (
    <section aria-labelledby="screener-result" className="flex flex-col gap-3">
      {!isLatest ? (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-y py-2 text-sm">
          <p>
            <span className="font-medium text-warn">You are looking at an earlier run.</span>{" "}
            <span className="text-muted-foreground">
              Latest: {formatTimestamp(latest.created_at) ?? "time not reported"}, {plainWord(latest.status).toLowerCase()}.
            </span>
          </p>
          <Button size="sm" variant="outline" onClick={() => onShow(latest)}>
            Back to latest
          </Button>
        </div>
      ) : null}
      <div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h2 id="screener-result" ref={headingRef} tabIndex={-1} className="scroll-mt-20 text-base font-semibold outline-none">
            {resultTitle(run, isLatest)}
          </h2>
          <StatusBadge tone={runStatusTone(run.status)}>{plainWord(run.status)}</StatusBadge>
        </div>
        <p className="mt-1 text-xs break-words text-muted-foreground">
          {time} · {asOf ? `Data as of ${asOf}` : freshness || running ? null : "Data time not reported"}
          {freshness ? `${asOf ? " · " : ""}Data freshness: ${freshness}` : null}
          {running && !asOf && !freshness ? "Data time follows when it finishes" : null}
        </p>
        <p
          role="status"
          className={`mt-2 text-sm ${run.status === "failed" ? "text-loss" : run.status === "partial" ? "text-warn" : "text-muted-foreground"}`}
        >
          {summary}
          {/* A partial run is NOT a complete membership replacement. */}
          {run.status === "partial" ? " A universe built from this screener keeps its last complete list." : null}
          {run.failure_reason && !summary.includes(run.failure_reason) ? ` Reason: ${run.failure_reason}` : null}
        </p>
        {isLatest && lastComplete ? (
          <Button size="sm" variant="outline" className="mt-2" onClick={() => onShow(lastComplete)}>
            See last complete run{formatTimestamp(lastComplete.created_at) ? `, ${formatTimestamp(lastComplete.created_at)}` : ""}
          </Button>
        ) : null}
      </div>
      {/* The run list already refreshes while a scan is going, so its detail is read once, after it ends. */}
      {running ? null : <RunMembers key={run.run_id} run={run} scope={scope} />}
    </section>
  );
}

function RunHistory({
  runs,
  latestId,
  shownId,
  onShow,
}: Readonly<{ runs: AlertsScreenerRun[]; latestId: string; shownId: string; onShow: (run: AlertsScreenerRun) => void }>) {
  return (
    <ul aria-label="Run history" className="divide-y border-y">
      {runs.map((run) => {
        const created = formatTimestamp(run.created_at) ?? "Time not reported";
        const finished = formatTimestamp(run.completed_at);
        const shown = run.run_id === shownId;
        return (
          <li key={run.run_id} className="flex items-start justify-between gap-4 py-3">
            <div className="min-w-0 text-sm">
              <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className="font-medium">{created}</span>
                <StatusBadge tone={runStatusTone(run.status)}>{plainWord(run.status)}</StatusBadge>
                {run.run_id === latestId ? <span className="text-xs text-muted-foreground">Latest</span> : null}
              </p>
              <p className="mt-1 text-xs break-words text-muted-foreground">{runSummary(run)}</p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {run.status === "running" ? "Still running" : finished ? `Finished ${finished}` : "Finish time not reported"}
                {run.triggered_by ? ` · Started by ${plainWord(run.triggered_by).toLowerCase()}` : ""}
              </p>
            </div>
            <Button
              size="sm"
              variant="outline"
              className="shrink-0"
              aria-pressed={shown}
              aria-label={`${shown ? "Showing" : "Show"} run from ${created}`}
              onClick={() => onShow(run)}
            >
              {shown ? "Showing" : "Show"}
            </Button>
          </li>
        );
      })}
    </ul>
  );
}

function AttachmentBaselines({
  workflowId,
  scope,
}: Readonly<{ workflowId: string; scope: string | null }>) {
  const attachmentsQuery = useAlertsScreenerAttachments(workflowId, scope);

  if (attachmentsQuery.isLoading) return <Skeleton className="h-32 w-full rounded-xl" />;
  if (attachmentsQuery.error || !attachmentsQuery.data) {
    return (
      <Alert variant="destructive">
        <AlertCircleIcon />
        <AlertTitle>Alerts could not be loaded</AlertTitle>
        <AlertDescription>
          {alertsErrorMessage(attachmentsQuery.error, "No data.")}
        </AlertDescription>
      </Alert>
    );
  }

  const { attachments, note, revision } = attachmentsQuery.data;

  if (attachments.length === 0) {
    return <p className="text-sm text-muted-foreground">Nothing is sent when this list changes. Use Change rules to add that.</p>;
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-xs text-muted-foreground">
        Revision r{revision}. {note}
      </p>
      {attachments.map((attachment) => (
        <Panel key={attachment.attachment_id} tone="subtle">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-sm">{attachment.attachment_id}</span>
            <Badge variant="outline">{attachment.trigger ?? "—"}</Badge>
            <span className="text-xs text-muted-foreground">
              channels: {attachment.channels.join(", ") || "none"}
            </span>
          </div>

          <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
            {attachment.hysteresis.entry_rank !== null ? (
              <li>entry rank ≤ {attachment.hysteresis.entry_rank}</li>
            ) : null}
            {attachment.hysteresis.exit_rank !== null ? (
              <li>exit rank &gt; {attachment.hysteresis.exit_rank}</li>
            ) : null}
            {attachment.hysteresis.exit_after !== null ? (
              <li>exit after {attachment.hysteresis.exit_after} absent runs</li>
            ) : null}
            {attachment.hysteresis.top_n !== null ? <li>top {attachment.hysteresis.top_n}</li> : null}
            {attachment.hysteresis.rank_delta !== null ? (
              <li>rank delta {attachment.hysteresis.rank_delta}</li>
            ) : null}
            <li>initial match: {attachment.hysteresis.initial_match ? "yes" : "silent baseline"}</li>
          </ul>

          {attachment.members.length === 0 ? (
            <p className="mt-3 text-sm text-muted-foreground">
              No earlier results yet. It starts from the next complete run.
            </p>
          ) : (
            <Table className="mt-3">
              <TableHeader>
                <TableRow>
                  <TableHead>Instrument</TableHead>
                  <TableHead>Present</TableHead>
                  <TableHead>Last rank</TableHead>
                  <TableHead>Consecutive absent</TableHead>
                  <TableHead>Baseline from run</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {attachment.members.map((member) => (
                  <TableRow key={member.instrument_key}>
                    <TableCell className="font-mono text-sm">{member.instrument_key}</TableCell>
                    <TableCell>
                      <Badge variant={member.present ? "secondary" : "outline"}>
                        {member.present ? "in" : "out"}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-sm">{member.last_rank ?? "—"}</TableCell>
                    <TableCell className="text-sm">{member.consecutive_absent}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {member.last_complete_run_id ? member.last_complete_run_id.slice(0, 8) : "—"}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </Panel>
      ))}
    </div>
  );
}

/** Whether the symbols have the history a scan needs: "no candles yet" must not be mistaken for "no matches". */
function CandleData({
  dataStatus,
  warm,
  notice,
  onNotice,
}: Readonly<{
  dataStatus: ReturnType<typeof useAlertsScreenerDataStatus>;
  warm: ReturnType<typeof useAlertsScreenerWarm>;
  notice: string | null;
  onNotice: (text: string) => void;
}>) {
  const data = dataStatus.data;
  const failed = dataStatus.error ? (
    <p role="alert" className="text-sm text-warn">
      Could not check the candle data. {alertsErrorMessage(dataStatus.error, "The request failed.")}
    </p>
  ) : null;
  if (!data?.warming_supported) return failed;
  const missing = data.members_needing_candles ?? 0;

  return (
    <section aria-label="Candle data" className="border-y py-3">
      {failed}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="text-sm font-medium">Candle data</span>
        <StatusBadge tone={data.status === "complete" ? "positive" : data.status === "warming" ? "warning" : "neutral"}>
          {data.status === "complete" ? "ready" : data.status === "warming" ? "incomplete" : "unavailable"}
        </StatusBadge>
        {/* Zero members is NOT "ready": the universe has not been resolved
            (or resolved to nothing), and a scan over it cannot rank. */}
        <span className="text-xs text-muted-foreground">
          {!data.member_count
            ? "The stock list has no stocks loaded yet"
            : missing > 0
              ? `${missing} of ${data.member_count} stocks need more history (${data.required_bars} completed daily candles)`
              : `All ${data.member_count} stocks have the history this scan needs`}
        </span>
        {data.status === "unavailable" ? (
          <Button asChild size="xs" variant="outline">
            <Link href="/alerts/universes">Open stock lists</Link>
          </Button>
        ) : null}
        {missing > 0 ? (
          <Button
            size="xs"
            variant="outline"
            disabled={warm.isPending}
            onClick={() =>
              warm.mutate(undefined, {
                onSuccess: (result) =>
                  onNotice(
                    `Fetched ${result.warmed} symbol(s); ${result.fresh} already had history` +
                      (result.unavailable ? `, ${result.unavailable} unavailable` : "") +
                      (result.skipped ? `, ${result.skipped} left for a follow-up call` : "") +
                      ` (${result.duration_s.toFixed(1)}s).`,
                  ),
              })
            }
          >
            {warm.isPending ? "Fetching…" : "Fetch candle history"}
          </Button>
        ) : null}
      </div>
      {warm.error ? (
        <p role="alert" className="mt-2 text-xs text-loss">{alertsErrorMessage(warm.error, "Candle fetching failed")}</p>
      ) : null}
      {notice ? <p role="status" className="mt-2 text-xs text-muted-foreground">{notice}</p> : null}
    </section>
  );
}

/** A saved screener: the latest matches first, then candle data, earlier runs and what its alerts remember. */
export function ScreenerPage({
  workflowId,
  scope,
}: Readonly<{ workflowId: string; scope: string | null }>) {
  const { classic, scopeQuery } = screenerLinks(scope);
  const workflowQuery = useAlertsWorkflow(workflowId, scope);
  const runsQuery = useAlertsScreenerRuns(workflowId, scope);
  const { trigger } = useAlertsScreenerMutations(workflowId, scope);
  const { pause, resume } = useAlertsLifecycle(workflowId, scope);
  const dataStatus = useAlertsScreenerDataStatus(workflowId, scope);
  const warm = useAlertsScreenerWarm(workflowId, scope);
  // One key per run intent: a double click or a retry reuses it (the server
  // returns the original run); the key is replaced only after a run is accepted,
  // so the NEXT deliberate run is a new intent.
  const [runKey, setRunKey] = useState(() => newIdempotencyKey("screener-run"));
  // Kept here because the candle section moves below the matches once its data is ready.
  const [candleNotice, setCandleNotice] = useState<string | null>(null);
  // The earlier run being looked at. Null follows the latest run as new ones arrive.
  const [earlier, setEarlier] = useState<AlertsScreenerRun | null>(null);
  const [tab, setTab] = useState<"runs" | "baselines">("runs");
  const resultHeading = useRef<HTMLHeadingElement>(null);

  const startRun = () => {
    if (trigger.isPending) return;
    trigger.mutate(runKey, {
      onSuccess: (result) => {
        // A retried request must reuse the key; the next deliberate run is a new
        // intent, so the key is replaced only once this one is settled.
        setRunKey(newIdempotencyKey("screener-run"));
        if (result?.status !== "already_finalized") {
          setEarlier(null);
          void dataStatus.refetch();
        }
      },
    });
  };

  if (workflowQuery.isLoading) return <Skeleton className="h-96 w-full rounded-xl" />;

  if (workflowQuery.error || !workflowQuery.data) {
    const notFound = !workflowQuery.error || isNotFound(workflowQuery.error);
    return (
      <Alert variant="destructive">
        <AlertCircleIcon />
        <AlertTitle>{notFound ? "Screener not found" : "Could not load this screener"}</AlertTitle>
        <AlertDescription>
          {notFound
            ? "This screener was not found for this account."
            : alertsErrorMessage(workflowQuery.error, "The request failed.")}
        </AlertDescription>
      </Alert>
    );
  }

  const workflow = workflowQuery.data;
  const lifecycle = deriveLifecycle(workflow);
  const toggle = lifecycle === "paused" ? resume : pause;
  const runs = newestFirst(runsQuery.data?.runs ?? []);
  const latest = runs[0];
  // The list holds recent runs only, so a run being looked at stays open even after it drops off.
  const shown = earlier ? (runs.find((run) => run.run_id === earlier.run_id) ?? earlier) : latest;
  const lastComplete = latest && latest.status !== "complete" ? runs.find((run) => run.status === "complete") : undefined;

  function show(run: AlertsScreenerRun) {
    // Render first, so the heading that takes focus already names the chosen run.
    flushSync(() => setEarlier(run.run_id === latest?.run_id ? null : run));
    resultHeading.current?.focus();
  }

  const retryRuns = (
    <Button size="xs" variant="outline" disabled={runsQuery.isFetching} onClick={() => void runsQuery.refetch()}>
      Try again
    </Button>
  );
  const candles = <CandleData dataStatus={dataStatus} warm={warm} notice={candleNotice} onNotice={setCandleNotice} />;
  // Missing candles limit the next scan, so they show before a list that can be long.
  const candlesFirst = Boolean(dataStatus.error) || (dataStatus.data != null && dataStatus.data.status !== "complete");

  return (
    <div className="flex flex-col gap-5 pb-8">
      <div>
        <AlertsPageHeader
          backHref={classic}
          trail={[
            { label: "Screeners", href: classic },
            { label: workflow.name },
          ]}
        />
        <div className="mt-3 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h1 className="text-xl font-semibold tracking-tight break-words">{workflow.name}</h1>
            {workflow.rule_text ? <p className="mt-0.5 text-sm break-words">{workflow.rule_text}</p> : null}
            <p className="mt-0.5 text-xs text-muted-foreground">
              {[workflow.instrument_summary ?? "No stock list", lifecycle === "paused" ? "Paused" : describeSchedule(workflow.schedule)]
                .filter(Boolean).join(" · ")}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={trigger.isPending} onClick={startRun}>
              <PlayIcon className="size-4" aria-hidden />
              {trigger.isPending ? "Starting…" : "Run now"}
            </Button>
            {lifecycle === "active" || lifecycle === "paused" ? (
              <Button size="sm" variant="outline" disabled={toggle.isPending} onClick={() => toggle.mutate()}>
                {lifecycle === "active" ? "Pause" : "Resume"}
              </Button>
            ) : null}
            <Button asChild size="sm" variant="outline">
              <Link href={`/alerts/screeners/${workflowId}/edit${scopeQuery}`}>Change rules</Link>
            </Button>
            <Button asChild size="sm" variant="outline">
              <Link href={`/alerts/${workflowId}${scopeQuery}`}>Details and history</Link>
            </Button>
          </div>
        </div>
        {toggle.error ? (
          <p role="alert" className="mt-2 text-sm text-loss">{alertsErrorMessage(toggle.error, "The change was refused.")}</p>
        ) : null}
        {trigger.error ? (
          <p role="alert" className="mt-2 text-sm text-loss">{alertsErrorMessage(trigger.error, "Manual run failed")}</p>
        ) : null}
        {/* A repeated idempotency key returns the existing run instead of
            executing a second scan; say so rather than looking like nothing
            happened. */}
        {trigger.data?.status === "already_finalized" ? (
          <p role="status" className="mt-2 text-sm text-warn">
            This run already exists for that request; no second scan was started.
          </p>
        ) : null}
        {trigger.data?.status && trigger.data.status !== "already_finalized" ? (
          <p role="status" className="mt-2 text-xs text-muted-foreground">
            Run {trigger.data.run_id ? trigger.data.run_id.slice(0, 8) : ""} accepted (
            {plainWord(trigger.data.status)}).
          </p>
        ) : null}
      </div>

      {candlesFirst ? candles : null}

      {runsQuery.isLoading ? (
        <Skeleton className="h-40 w-full rounded-md" />
      ) : !runsQuery.data ? (
        // A failed run fetch is not "no runs". Show the failure.
        <Alert variant="destructive">
          <AlertCircleIcon />
          <AlertTitle>Could not load runs</AlertTitle>
          <AlertDescription>
            {alertsErrorMessage(runsQuery.error, "The run history request failed.")}
            {retryRuns}
          </AlertDescription>
        </Alert>
      ) : (
        <>
          {runsQuery.error ? (
            <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-warn">
              Could not check for newer runs. This may not be the latest result.
              {retryRuns}
            </div>
          ) : null}
          {latest && shown ? (
            <RunResult
              run={shown}
              latest={latest}
              lastComplete={lastComplete}
              scope={scope}
              headingRef={resultHeading}
              onShow={show}
            />
          ) : (
            <p className="border-y py-4 text-sm">This screener has not run yet. Use Run now to look for matches.</p>
          )}
        </>
      )}

      {candlesFirst ? null : candles}

      <div role="tablist" aria-label="Screener sections" className="flex flex-wrap gap-2">
        {([
          ["runs", "Run history"],
          ["baselines", "Alerts from this scan"],
        ] as const).map(([value, label]) => (
          <button
            key={value}
            role="tab"
            type="button"
            aria-selected={tab === value}
            onClick={() => setTab(value)}
            className={
              tab === value
                ? "rounded-full border border-primary/60 bg-primary/10 px-3 py-1 text-xs text-primary"
                : "rounded-full border border-border/60 px-3 py-1 text-xs text-muted-foreground hover:text-foreground"
            }
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "runs" ? (
        <div className="flex flex-col gap-3">
          {latest && shown ? (
            <RunHistory runs={runs} latestId={latest.run_id} shownId={shown.run_id} onShow={show} />
          ) : runsQuery.data ? (
            <p className="text-sm text-muted-foreground">No runs recorded yet.</p>
          ) : null}
          <p className="text-xs text-muted-foreground">
            A partial run does not replace the last complete result. Stocks with equal scores are listed by name.
          </p>
        </div>
      ) : (
        <AttachmentBaselines workflowId={workflowId} scope={scope} />
      )}
    </div>
  );
}
