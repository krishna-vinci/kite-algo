"use client";

import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { QuestionBox } from "@/features/assistant/components/chat";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { MarketContext } from "@/features/assistant/components/market-context";
import { NiftyReport } from "@/features/assistant/components/report";
import { ResultView } from "@/features/assistant/components/workflows";
import { getToday, getWorkflowRun, markSeen, type Today, type TodayNotice, type WorkflowRun } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const STALE_MS = 30 * 60_000;
const btn = "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const link = "underline underline-offset-2 hover:text-foreground";
const card = "rounded-xl border bg-card/60 p-4";
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

/** `partial`: the reply lacked a part, so an empty list cannot be read as "nothing happened". */
type Overview = Today & { partial: boolean };

/** The server lists recent results whether or not they were already seen. */
function isNew(n: TodayNotice & { observed_at?: string }, since: string | null) {
  return !since || Date.parse(n.observed_at ?? n.logical_at) > Date.parse(since);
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
    <div className="flex min-w-0 flex-col gap-1.5">
      <p className="text-sm">
        <span className="mr-1.5 rounded border px-1 text-xs text-muted-foreground">{n.kind === "watch" ? "Watch" : "Workflow"}</span>
        {n.summary} <span className="text-xs text-dim">{istTime(n.logical_at)}</span>
      </p>
      {n.card ? <Evidence card={n.card} /> : null}
      {n.kind === "workflow" && !run ? (
        <button type="button" onClick={open} disabled={busy} className={cn(btn, "self-start")}>{busy ? "Loading…" : "Full result"}</button>
      ) : null}
      {error ? <p role="alert" className="text-[13px] text-warn">{error}</p> : null}
      {run ? <ResultView result={run.result} /> : null}
    </div>
  );
}

/** One finding since the last visit and one question box. Everything else is a click away. */
export function TodayView() {
  const a = useAssistant();
  const router = useRouter();
  const [question, setQuestion] = useState("");
  const [data, setData] = useState<Overview | null>(null);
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
      const next: Overview = { ...got, partial: !got?.summary || !got.changes || !got.notices || !got.warnings, summary: got?.summary || "No summary is available yet.", as_of: got?.as_of ?? "", previous_visit: got?.previous_visit ?? null, changes: got?.changes ?? [], warnings: got?.warnings ?? [], notices: got?.notices ?? [], next_runs: got?.next_runs ?? [] };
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

  const answering = Boolean(a?.outgoing && !a.outgoing.failure);
  const ask = a?.status?.enabled ? (
    <section aria-label="Ask a question" className={cn(card, "flex flex-col gap-2")}>
      <QuestionBox showFollow text={question} onText={setQuestion} onSent={() => router.push("/assistant?tab=chat")} />
      {answering ? <p className="text-[13px] text-muted-foreground">An answer is in progress. <Link href="/assistant?tab=chat" className={link}>Open Chat</Link></p> : null}
    </section>
  ) : (
    <p className="text-[13px] text-muted-foreground">Chat is unavailable. <Link href="/assistant?tab=chat" className={link}>Check a source directly</Link></p>
  );

  if (!data) {
    return (
      <div className="flex flex-col gap-3">
        {error ? (
          <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border p-4 text-[13px]">
            <p>Could not load the overview. {error}</p>
            <button type="button" onClick={() => void load()} disabled={busy} className={btn}>Retry</button>
          </div>
        ) : (
          <p role="status" aria-busy="true" className="text-[13px] text-muted-foreground">Loading today’s overview…</p>
        )}
        {ask}
      </div>
    );
  }

  const notice = data.notices.find((n) => isNew(n, data.previous_visit));
  // The server appends its most specific change last.
  const change = notice ? undefined : data.changes.at(-1);
  const found = Boolean(notice || change);
  const unknown = data.partial || data.warnings.length > 0;
  const paused = !a?.status?.watches;
  const old = stale || Boolean(error);
  const first = !data.previous_visit;

  const state = old ? "Stale" : found ? (first ? "Latest" : "New") : unknown ? "Unknown" : paused ? "Paused" : first ? "First visit" : "Quiet";
  let headline: string | null = null;
  if (change) headline = change;
  else if (!found) {
    if (unknown) headline = "Some data is missing or out of date, so this is not an all-clear.";
    else if (paused) headline = "Scheduled checks are paused: no new watch or workflow results will arrive.";
    else if (old) headline = "Nothing new as of the last update. Refresh to check again.";
    else if (!first) headline = "Nothing new since your last visit.";
  }

  const otherChanges = change ? data.changes.slice(0, -1) : data.changes;
  const otherNotices = data.notices.filter((n) => n !== notice);
  const others = otherChanges.length + otherNotices.length;
  const [next, ...later] = data.next_runs;

  return (
    <div className="flex flex-col gap-3">
      <section aria-label="Latest finding" className={cn(card, "flex flex-col gap-2")}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className={cn("rounded border px-1.5 py-0.5 font-medium", ["Stale", "Unknown", "Paused"].includes(state) && "text-warn")}>{state}</span>
          <span>{data.previous_visit ? `Since your last visit, ${istTime(data.previous_visit)}` : "First visit: there is nothing earlier to compare with."}</span>
          <span>{data.as_of ? `Updated ${istTime(data.as_of)}` : "Update time unknown"}</span>
          <button type="button" onClick={() => void load()} disabled={busy} className={cn(btn, "ml-auto text-foreground")}>
            <RefreshCw className={cn("size-3.5", busy && "animate-spin")} aria-hidden />
            Refresh
          </button>
        </div>
        {error ? <p role="alert" className="text-[13px] text-warn">Could not refresh: {error} Showing the overview you already have.</p> : null}
        {stale && !error ? <p role="status" className="text-[13px] text-warn">This overview is more than 30 minutes old. Refresh for the latest.</p> : null}

        {notice ? <Notice key={notice.id} n={notice} /> : null}
        {headline ? <p className="text-sm font-medium">{headline}</p> : null}
        {found ? null : <p className="text-sm whitespace-pre-wrap">{data.summary}</p>}

        {data.warnings.length ? (
          <div className="text-[13px] text-warn">
            <h2 className="text-xs font-medium">Data gaps (partial)</h2>
            <ul className="list-disc pl-5">{data.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
          </div>
        ) : null}
      </section>

      {ask}

      {others ? (
        <details className={cn(card, "text-[13px]")}>
          <summary className="cursor-pointer font-medium">More updates ({others})</summary>
          <div className="mt-2 flex flex-col gap-3">
            {otherChanges.length ? <ul className="list-disc pl-5">{otherChanges.map((c) => <li key={c}>{c}</li>)}</ul> : null}
            {otherNotices.length ? <ul className="flex flex-col gap-3">{otherNotices.map((n) => <li key={n.id}><Notice n={n} /></li>)}</ul> : null}
            <p className="text-xs text-muted-foreground">Saved results stay in <Link href="/alerts" className={link}>Alerts</Link>.</p>
          </div>
        </details>
      ) : null}

      {found || data.card || data.report ? (
        <details className={cn(card, "text-[13px]")}>
          <summary className="cursor-pointer font-medium">Market brief</summary>
          <div className="mt-2 flex flex-col gap-2">
            {found ? <p className="text-sm whitespace-pre-wrap">{data.summary}</p> : null}
            {data.card ? <Evidence card={data.card} /> : null}
            {data.report ? <NiftyReport report={data.report} /> : null}
          </div>
        </details>
      ) : null}

      <MarketContext />

      <div className="flex flex-col gap-1 text-[13px] text-muted-foreground">
        <p>
          {next
            ? `Next check: ${next.title} · ${next.next_run ? istTime(next.next_run) : "time unknown"}${later.length ? ` (+${later.length} more)` : ""}`
            : paused ? "Scheduled checks are paused." : "No scheduled workflow is active: none saved, or all paused."}
          {paused ? null : <> · <Link href="/assistant?tab=workflows" className={link}>Manage workflows</Link></>}
        </p>
        <p className="flex flex-wrap gap-x-4 gap-y-1">
          <Link href="/alerts" className={link}>Alerts</Link>
          <Link href="/dashboard" className={link}>Market chart</Link>
          <Link href="/journal" className={link}>Journal</Link>
          <Link href="/assistant?tab=tools" className={link}>Specialist tools</Link>
        </p>
      </div>
    </div>
  );
}
