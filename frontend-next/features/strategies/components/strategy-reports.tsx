"use client";

import { useQuery } from "@tanstack/react-query";

import { Section, Surface } from "@/components/shared/page";
import { useNow } from "@/lib/owner/queries";
import { apiFetch } from "@/lib/api/client";
import { ResearchExport } from "@/features/strategies/components/research-export";

type Scalar = string | number | boolean | null;

/** What the strategy's own code recorded. Commentary only: it says nothing about verified holdings or executed orders. */
export type StrategyReport = {
  title: string;
  summary: string;
  metrics: Record<string, Scalar>;
  rows: Array<Record<string, Scalar>>;
  series: Record<string, number[]>;
  decision_id: string | null;
  recorded_at: string;
  job_id: string;
  run_id: string;
  version_id: string;
  mode: string;
};

type ExecutionStep = {
  symbol: string;
  side: "BUY" | "SELL";
  requested_quantity: number;
  filled_quantity: number | null;
  pending_quantity: number | null;
  status: "filled" | "pending" | "failed" | "unknown";
  recorded_at: string;
};

type ReportsResponse = { reports: StrategyReport[]; execution?: ExecutionStep[]; execution_truncated?: boolean };

function ExecutionSteps({ steps, truncated }: { steps: ExecutionStep[]; truncated?: boolean }) {
  return (
    <details className="border-t px-4 py-3">
      <summary className="cursor-pointer font-medium">Recorded execution · {steps.length} {steps.length === 1 ? "step" : "steps"}</summary>
      <p className="my-2 text-xs text-muted-foreground">All delivery steps recorded for this run. A request alone does not confirm an order. A dash means unverified or inapplicable.</p>
      <div className="max-h-64 overflow-auto">
        <table className="w-full text-left text-sm tabular-nums whitespace-nowrap">
          <caption className="sr-only">Execution records for this run</caption>
          <thead><tr>{["Share", "Side", "Requested", "Filled", "Pending", "Status", "Recorded"].map((name) =>
            <th key={name} scope="col" className="py-1 pr-4 font-medium">{name}</th>)}</tr></thead>
          <tbody>{steps.map((step, index) => (
            <tr key={index} className="border-t">
              {[step.symbol, step.side, step.requested_quantity, step.filled_quantity, step.pending_quantity,
                step.status, istStamp(step.recorded_at)].map((v, i) => <td key={i} className="py-1.5 pr-4">{show(v)}</td>)}
            </tr>
          ))}</tbody>
        </table>
      </div>
      {truncated ? <p>Showing the first 50 recorded steps.</p> : null}
    </details>
  );
}

const MODES = ["paper", "live", "dry_run"] as const;
const MODE_LABEL: Record<string, string> = { paper: "Practice", live: "Live", dry_run: "Dry run" };
const MAX_METRICS = 8;
const MAX_ROWS = 25;
const MAX_COLUMNS = 8;
const MAX_SERIES = 3;
const MAX_POINTS = 60;
const FEATURED = 3;

const isMode = (mode: unknown): mode is (typeof MODES)[number] => typeof mode === "string" && (MODES as readonly string[]).includes(mode);

/** e.g. "21 Dec 2026, 10:12 IST". An unreadable stamp is shown as unknown, never as now. */
export function istStamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "time unknown";
  const text = date.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return `${text} IST`;
}

const show = (v: unknown): string =>
  v === null || v === undefined ? "—" : typeof v === "boolean" ? (v ? "Yes" : "No") : typeof v === "number" ? (Number.isFinite(v) ? v.toLocaleString("en-IN", { maximumFractionDigits: 4 }) : "—") : String(v);
const label = (key: string) => key.replace(/_/g, " ");
const short = (id: string) => (id.length > 10 ? `${id.slice(0, 8)}…` : id);

/** A tiny line of one series on its own scale. Points are in recorded order: the x axis is a count, not a clock. */
function Spark({ name, values }: Readonly<{ name: string; values: number[] }>) {
  const step = Math.max(1, Math.ceil(values.length / MAX_POINTS));
  const pts = values.filter((_, i) => i % step === 0 || i === values.length - 1);
  const [min, max] = [Math.min(...values), Math.max(...values)];
  const span = max - min || 1;
  const x = (i: number) => (pts.length === 1 ? 60 : (i / (pts.length - 1)) * 120);
  const y = (v: number) => (max === min ? 18 : 34 - ((v - min) / span) * 32);
  const summary = `${values.length} values, from ${show(values[0])} to ${show(values.at(-1))}, lowest ${show(min)}, highest ${show(max)}`;
  return (
    <figure className="min-w-0">
      <svg viewBox="0 0 120 36" role="img" aria-label={`${label(name)}: ${summary}`} className="h-10 w-full text-primary" preserveAspectRatio="none">
        <title>{`${label(name)}: ${summary}`}</title>
        {pts.length === 1 ? (
          <circle cx={x(0)} cy={y(pts[0])} r="2" fill="currentColor" />
        ) : (
          <polyline points={pts.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ")} fill="none" stroke="currentColor" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        )}
      </svg>
      <figcaption className="mt-0.5 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">{label(name)}</span> · {values.length} values · {show(min)} to {show(max)}
      </figcaption>
    </figure>
  );
}

function Report({ report, now }: Readonly<{ report: StrategyReport; now: Date }>) {
  const metrics = Object.entries(report.metrics ?? {});
  const rows = Array.isArray(report.rows) ? report.rows.filter((r) => r && typeof r === "object") : [];
  const columns = [...new Set(rows.slice(0, MAX_ROWS).flatMap((r) => Object.keys(r)))].slice(0, MAX_COLUMNS);
  const series = Object.entries(report.series ?? {})
    .map(([name, v]) => [name, Array.isArray(v) ? v.filter((n) => typeof n === "number" && Number.isFinite(n)) : []] as const)
    .filter(([, v]) => v.length > 0)
    .slice(0, MAX_SERIES);
  const metric = ([k, v]: [string, Scalar]) => (
    <div key={k} className="min-w-0">
      <dt className="text-xs text-muted-foreground capitalize">{label(k)}</dt>
      <dd className="font-medium tabular-nums break-words">{show(v)}</dd>
    </div>
  );

  return (
    <article className="flex flex-col gap-3 px-4 py-3.5">
      <header>
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h3 className="font-medium break-words">{report.title}</h3>
          <span className="rounded-sm border px-1.5 py-px text-xs text-muted-foreground">Strategy commentary</span>
        </div>
        <p className="text-xs text-muted-foreground">
          <time dateTime={report.recorded_at}>Recorded {istStamp(report.recorded_at)}</time> · {MODE_LABEL[report.mode] ?? report.mode}
          {now.getTime() - Date.parse(report.recorded_at) > 86_400_000 ? " · Over a day old" : null}
        </p>
      </header>
      {report.summary ? <p className="break-words whitespace-pre-wrap">{report.summary}</p> : null}

      {metrics.length ? (
        <>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-4">{metrics.slice(0, MAX_METRICS).map(metric)}</dl>
          {metrics.length > MAX_METRICS ? (
            <details className="text-sm">
              <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">{metrics.length - MAX_METRICS} more figures</summary>
              <dl className="mt-2 grid max-h-48 grid-cols-2 gap-x-6 gap-y-3 overflow-auto sm:grid-cols-4">{metrics.slice(MAX_METRICS).map(metric)}</dl>
            </details>
          ) : null}
        </>
      ) : null}

      {series.length ? (
        <div className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
          {series.map(([name, values]) => <Spark key={name} name={name} values={values} />)}
          <p className="col-span-full text-xs text-muted-foreground">Each line uses its own scale. Points follow the recorded sequence.</p>
        </div>
      ) : null}

      {columns.length ? (
        <div>
          <div className="max-h-64 overflow-auto rounded-md border">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">{report.title}: rows recorded by the strategy</caption>
              <thead className="sticky top-0 bg-card text-xs text-muted-foreground">
                <tr>{columns.map((c) => <th key={c} scope="col" className="px-3 py-1.5 font-medium capitalize whitespace-nowrap">{label(c)}</th>)}</tr>
              </thead>
              <tbody>
                {rows.slice(0, MAX_ROWS).map((r, i) => (
                  <tr key={i} className="border-t">
                    {columns.map((c) => <td key={c} className="px-3 py-1.5 tabular-nums whitespace-nowrap">{show(r[c])}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {rows.length > MAX_ROWS ? <p className="mt-1 text-xs text-muted-foreground">Showing the first {MAX_ROWS} of {rows.length} rows.</p> : null}
        </div>
      ) : null}

      {report.decision_id ? <ResearchExport report={report} /> : null}

      <footer className="text-xs break-all text-muted-foreground">
        Run {short(report.run_id)} · job {short(report.job_id)} · version {short(report.version_id)}
        {report.decision_id ? ` · decision ${short(report.decision_id)}` : ""}
      </footer>
    </article>
  );
}

/** The strategy's own reports for one book. Renders nothing while loading, on error, or when there are none. */
export function StrategyReports({ strategyId, mode, jobId }: Readonly<{ strategyId: string; mode: string | null | undefined; jobId?: string | null }>) {
  const now = useNow();
  const known = isMode(mode);
  const query = useQuery({
    queryKey: ["strategy-reports", strategyId, mode ?? null, jobId ?? null],
    queryFn: () => {
      const qs = new URLSearchParams({ mode: mode as string });
      if (jobId) qs.set("job_id", jobId);
      return apiFetch<ReportsResponse>(`/api/platform/strategies/${encodeURIComponent(strategyId)}/reports?${qs}`);
    },
    enabled: Boolean(strategyId) && known,
    staleTime: 30_000,
    refetchInterval: 30_000,
    retry: false,
  });
  const raw = query.data?.reports;
  const reports = (Array.isArray(raw) ? raw : [])
    .filter((r) => r && typeof r.title === "string")
    .sort((a, b) => (Date.parse(b.recorded_at) || 0) - (Date.parse(a.recorded_at) || 0));
  if (!known || query.isError || reports.length === 0) return null;

  const key = (r: StrategyReport, i: number) => `${r.run_id}-${r.decision_id ?? i}-${r.recorded_at}`;
  return (
    <Section title="Strategy reports" note="written by the strategy">
      <p className="mb-2 text-sm text-muted-foreground">
        These notes describe the decision at the time shown. Check holdings and trades for actual results.
      </p>
      <Surface>
        <div className="divide-y">
          {reports.slice(0, FEATURED).map((r, i) => <Report key={key(r, i)} report={r} now={now} />)}
        </div>
        {reports.length > FEATURED ? (
          <details className="border-t">
            <summary className="cursor-pointer px-4 py-2.5 text-muted-foreground hover:text-foreground">Earlier reports ({reports.length - FEATURED})</summary>
            <div className="divide-y border-t">
              {reports.slice(FEATURED).map((r, i) => <Report key={key(r, i + FEATURED)} report={r} now={now} />)}
            </div>
          </details>
        ) : null}
        {query.data?.execution?.length ? (
          <ExecutionSteps steps={query.data.execution} truncated={query.data.execution_truncated} />
        ) : null}
      </Surface>
    </Section>
  );
}
