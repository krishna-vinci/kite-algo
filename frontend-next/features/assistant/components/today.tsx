"use client";

import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { ResultView } from "@/features/assistant/components/workflows";
import { getToday, getWorkflowRun, markSeen, type Today, type TodayNotice, type WorkflowRun } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const STALE_MS = 30 * 60_000;
const btn = "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const link = "underline underline-offset-2 hover:text-foreground";
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

function Block({ title, children, tone }: Readonly<{ title: string; children: ReactNode; tone?: "warn" }>) {
  return (
    <section aria-label={title} className="flex flex-col gap-2 rounded-xl border bg-card/60 p-4">
      <h2 className={cn("text-xs font-medium", tone === "warn" ? "text-warn" : "text-dim")}>{title}</h2>
      {children}
    </section>
  );
}

function Notice({ n }: Readonly<{ n: TodayNotice }>) {
  const [run, setRun] = useState<WorkflowRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function open() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      setRun(await getWorkflowRun(n.id));
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <li className="flex flex-col gap-1.5">
      <p className="text-[13px]">
        <span className="mr-1.5 rounded border px-1 text-xs text-muted-foreground">{n.kind === "watch" ? "Watch" : "Workflow"}</span>
        {n.summary} <span className="text-xs text-dim">{istTime(n.logical_at)}</span>
      </p>
      {n.card ? <Evidence card={n.card} /> : null}
      {n.kind === "workflow" && !run ? (
        <button type="button" onClick={open} disabled={busy} className={cn(btn, "self-start")}>{busy ? "Loading…" : "Full result"}</button>
      ) : null}
      {error ? <p role="alert" className="text-[13px] text-warn">{error}</p> : null}
      {run ? <ResultView result={run.result} /> : null}
    </li>
  );
}

/** What changed since the last visit: the latest brief, notices, data gaps and what runs next. */
export function TodayView() {
  const [data, setData] = useState<Today | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const [stale, setStale] = useState(false);
  const seq = useRef(0);
  const seen = useRef<string | null>(null);

  const load = useCallback(async () => {
    const id = ++seq.current;
    setBusy(true);
    try {
      const got = await getToday();
      if (id !== seq.current) return;
      // A partial reply still renders: a missing part is shown as missing, never as zero.
      const next: Today = { ...got, summary: got?.summary || "No summary is available yet.", as_of: got?.as_of ?? "", previous_visit: got?.previous_visit ?? null, changes: got?.changes ?? [], warnings: got?.warnings ?? [], notices: got?.notices ?? [], next_runs: got?.next_runs ?? [] };
      setData(next);
      setStale(Date.now() - Date.parse(next.as_of) > STALE_MS);
      setError(null);
    } catch (e) {
      if (id === seq.current) setError(msg(e));
    } finally {
      if (id === seq.current) setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Only once it has been shown: the next visit compares with this one.
  const asOf = data?.as_of ?? null;
  useEffect(() => {
    if (!asOf || seen.current === asOf) return;
    seen.current = asOf;
    markSeen(asOf).catch(() => undefined);
  }, [asOf]);
  // An overview left open goes stale without any request.
  useEffect(() => {
    if (!asOf) return;
    const timer = setInterval(() => setStale(Date.now() - Date.parse(asOf) > STALE_MS), 60_000);
    return () => clearInterval(timer);
  }, [asOf]);

  if (!data) {
    return error ? (
      <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border p-4 text-[13px]">
        <p>Could not load the overview. {error}</p>
        <button type="button" onClick={() => void load()} disabled={busy} className={btn}>Retry</button>
      </div>
    ) : (
      <p role="status" aria-busy="true" className="text-[13px] text-muted-foreground">Loading today’s overview…</p>
    );
  }

  const quiet = data.changes.length === 0 && data.notices.length === 0;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted-foreground">
        <span>{data.previous_visit ? `Since your last visit, ${istTime(data.previous_visit)}` : "First visit: there is nothing earlier to compare with."}</span>
        <span>{data.as_of ? `Updated ${istTime(data.as_of)}` : "Update time unknown"}</span>
        <button type="button" onClick={() => void load()} disabled={busy} className={cn(btn, "ml-auto")}>
          <RefreshCw className={cn("size-3.5", busy && "animate-spin")} aria-hidden />
          Refresh
        </button>
      </div>
      {error ? <p role="alert" className="text-[13px] text-warn">Could not refresh: {error} Showing the overview you already have.</p> : null}
      {stale && !error ? <p role="status" className="text-[13px] text-warn">This overview is more than 30 minutes old. Refresh for the latest.</p> : null}

      <Block title="Overview">
        <ResultView result={{ summary: data.summary, report: data.report, card: data.card }} />
      </Block>

      <Block title="What changed">
        {data.changes.length ? (
          <ul className="list-disc pl-5 text-[13px]">{data.changes.map((c) => <li key={c}>{c}</li>)}</ul>
        ) : <p className="text-[13px] text-muted-foreground">{quiet ? "Nothing new since your last visit." : "No changes in the data."}</p>}
      </Block>

      <Block title="Watches and workflow results">
        {data.notices.length ? <ul className="flex flex-col gap-3">{data.notices.map((n) => <Notice key={n.id} n={n} />)}</ul> : <p className="text-[13px] text-muted-foreground">No new results.</p>}
        <p className="text-xs text-muted-foreground">Saved results stay in <Link href="/alerts" className={link}>Alerts</Link>.</p>
      </Block>

      <Block title={data.warnings.length ? "Data gaps (partial)" : "Data gaps"} tone={data.warnings.length ? "warn" : undefined}>
        {data.warnings.length ? (
          <ul className="list-disc pl-5 text-[13px]">{data.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
        ) : <p className="text-[13px] text-muted-foreground">No gaps reported.</p>}
      </Block>

      <Block title="Next scheduled">
        {data.next_runs.length ? (
          <ul className="text-[13px]">{data.next_runs.map((r) => <li key={r.id}>{r.title} · {r.next_run ? istTime(r.next_run) : "not scheduled"}</li>)}</ul>
        ) : <p className="text-[13px] text-muted-foreground">Nothing is scheduled.</p>}
        <p className="text-xs text-muted-foreground"><Link href="/assistant?tab=workflows" className={link}>Manage workflows</Link></p>
      </Block>

      <p className="flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-muted-foreground">
        <Link href="/dashboard" className={link}>Open the market chart</Link>
        <Link href="/journal" className={link}>Open the journal</Link>
        <Link href="/assistant?tab=tools" className={link}>Specialist tools: Ask Journal, company, exposure, derivatives</Link>
      </p>
    </div>
  );
}
