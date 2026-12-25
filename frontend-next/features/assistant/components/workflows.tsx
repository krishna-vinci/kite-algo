"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { NiftyReport } from "@/features/assistant/components/report";
import {
  confirmWorkflow, getWorkflowRun, getWorkflows, previewWorkflow, workflowAction,
  type Place, type Recipe, type Workflow, type WorkflowNotice, type WorkflowPreview, type WorkflowResult,
} from "@/features/assistant/lib/api";

const btn = "inline-flex h-7 items-center rounded-md border px-2 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const REFRESH_MS = 60_000;
const EXAMPLES = [
  "NIFTY 50 report every morning",
  "Every Friday after close rank profitable NIFTY bank members with rising EMA20 by distance from 60-session low",
  "Tell me if NIFTY stays green while fewer than 15 stocks advance for two consecutive five-minute checks.",
];
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

export const PLACES: Record<Place, { href: string; label: string }> = {
  tools: { href: "/assistant?tab=tools", label: "Open private tools" },
  strategies: { href: "/strategies", label: "Open Strategies" },
  alerts: { href: "/alerts", label: "Open Alerts" },
  screeners: { href: "/alerts/screeners", label: "Open Screeners" },
  updates: { href: "/alerts#updates", label: "Open reports and rules" },
  rankings: { href: "/alerts/screeners?view=rankings", label: "Open rankings" },
};
/** Where a saved recipe is managed. */
const homeOf = (kind?: string): Place => (kind === "screen" ? "rankings" : kind === "analysis" ? "screeners" : "updates");
const HOME_NAME: Partial<Record<Place, string>> = { rankings: "Rankings", screeners: "Screeners", updates: "Reports and rules" };

export type WorkflowSection = "rankings" | "updates";
const SECTIONS = {
  updates: { title: "Scheduled reports and rules", noun: "report or rule", add: "New report or rule", empty: "No reports or rules yet.", results: "Report and rule results" },
  rankings: { title: "Rankings", noun: "ranking", add: "New ranking", empty: "No rankings yet.", results: "Ranking results" },
} as const;
/** Analysis recipes belong to Screeners, notebook templates to Research, ranked screens to Rankings, everything else to reports and rules. */
const inSection = (kind: string | undefined, section?: WorkflowSection) =>
  kind !== "analysis" && kind !== "notebook" && (!section || (section === "rankings") === (kind === "screen"));

/** The count is of complete matching sessions among the saved closes, not all market history. */
const history = (p: WorkflowPreview) => {
  if (p.historical_matches == null) return "Saved-close history unavailable: how often this would have matched is unknown.";
  const of = p.historical_sessions == null ? "" : ` of ${p.historical_sessions}`;
  return `Would have matched in ${p.historical_matches}${of} complete session${p.historical_sessions === 1 || (p.historical_sessions == null && p.historical_matches === 1) ? "" : "s"} among the saved closes (not all market history).`;
};
const when = (v: string | null) => (v ? istTime(v) : "not scheduled");

export const scheduleLabel = (r: Recipe) =>
  ({
    morning: "Every morning",
    close: "After the close",
    weekly: "Weekly",
    manual: "Manual",
    interval: `Every ${r.minutes ?? "?"} min${r.consecutive && r.consecutive > 1 ? `, ${r.consecutive} consecutive checks` : ""}`,
  })[r.schedule] ?? r.schedule;

export function ResultView({ result }: Readonly<{ result: WorkflowResult }>) {
  const m = result.matched;
  const matched = typeof m === "boolean" ? (m ? "Matched" : "Did not match") : typeof m === "number" ? `${m} matched` : Array.isArray(m) ? `Matched: ${m.join(", ") || "none"}` : null;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm whitespace-pre-wrap">{result.summary}</p>
      {matched ? <p className="text-xs text-muted-foreground">{matched}</p> : null}
      {result.card ? <Evidence card={result.card} /> : null}
      {result.report ? <NiftyReport report={result.report} /> : null}
    </div>
  );
}

type ComposerProps = Readonly<{
  initial?: string;
  edit?: { workflow_id: string; version: number };
  preview?: WorkflowPreview | null;
  onSaved?: () => void;
  onClose?: () => void;
  noun?: "report or rule" | "ranking";
}>;

/** Describe a schedule in plain words, read the exact preview, and only then confirm. Nothing saves before Confirm. */
export function WorkflowComposer({ initial = "", edit, preview: first = null, onSaved, onClose, noun = "report or rule" }: ComposerProps) {
  const examples = noun === "ranking" ? [EXAMPLES[1]] : EXAMPLES;
  const [text, setText] = useState(initial);
  const [preview, setPreview] = useState<WorkflowPreview | null>(first);
  const [stage, setStage] = useState<"idle" | "busy" | "saved">("idle");
  const [saved, setSaved] = useState<Workflow | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0); // an edit or a newer request makes older replies irrelevant
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => field.current?.focus(), []);

  async function run(e: { preventDefault(): void }) {
    e.preventDefault();
    if (!text.trim() || stage !== "idle") return;
    const id = ++seq.current;
    setStage("busy");
    setError(null);
    setPreview(null);
    try {
      const p = await previewWorkflow(text.trim(), edit);
      if (id === seq.current) setPreview(p);
    } catch (err) {
      if (id === seq.current) setError(msg(err));
    } finally {
      if (id === seq.current) setStage("idle");
    }
  }

  async function confirm() {
    if (!preview || stage !== "idle") return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      setPreview(null);
      setError("This preview expired. Preview again before confirming.");
      return;
    }
    const id = ++seq.current;
    setStage("busy");
    setError(null);
    try {
      const row = await confirmWorkflow(preview.preview_id);
      if (id !== seq.current) return;
      setSaved(row);
      setStage("saved");
      onSaved?.();
    } catch (err) {
      if (id !== seq.current) return;
      setPreview(null); // a stale or used preview cannot be confirmed again
      setError(`${msg(err)} Nothing was saved. Preview again.`);
      setStage("idle");
    }
  }

  if (stage === "saved") {
    const home = homeOf(saved?.recipe.kind ?? preview?.recipe.kind);
    return (
      <div role="status" className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
        <span>Saved “{saved?.recipe.title ?? preview?.recipe.title}”. Next run {when(saved?.next_run ?? preview?.next_run ?? null)}. Manage it in <Link href={PLACES[home].href} className="underline underline-offset-2">{HOME_NAME[home]}</Link>.</span>
        {onClose ? <button type="button" onClick={onClose} className={btn}>Close</button> : null}
      </div>
    );
  }
  return (
    <div
      aria-label="Schedule"
      role="group"
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !onClose) return;
        e.stopPropagation(); // closes the composer, not the whole panel
        onClose();
      }}
      className="flex flex-col gap-2 rounded-md border bg-card p-3 text-[13px]"
    >
      <form onSubmit={run} className="flex flex-col gap-2">
        <label htmlFor="workflow-text" className="font-medium">Describe a {noun}</label>
        <textarea
          id="workflow-text"
          ref={field}
          value={text}
          rows={3}
          maxLength={800}
          placeholder={noun === "ranking" ? EXAMPLES[1] : "e.g. NIFTY 50 report every morning"}
          onChange={(e) => {
            seq.current++;
            setText(e.target.value);
            setPreview(null);
            setStage((s) => (s === "busy" ? "idle" : s));
          }}
          className="resize-none rounded-md border bg-background px-2.5 py-1.5 outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">Examples</summary>
          <ul className="mt-1 flex flex-col gap-1">
            {examples.map((x) => (
              <li key={x}>
                <button type="button" onClick={() => { seq.current++; setText(x); setPreview(null); field.current?.focus(); }} className="text-left underline underline-offset-2">{x}</button>
              </li>
            ))}
          </ul>
        </details>
        <div className="flex gap-2">
          <button type="submit" disabled={!text.trim() || stage !== "idle"} className={btn}>{stage === "busy" && !preview ? "Previewing…" : "Preview"}</button>
          {onClose ? <button type="button" onClick={onClose} className={btn}>Close</button> : null}
        </div>
      </form>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      {preview ? (
        <section aria-label="Schedule preview" className="flex flex-col gap-2 border-t pt-2">
          <p className="font-medium">{preview.recipe.title}</p>
          <p>{preview.description}</p>
          <p className="text-xs text-muted-foreground">
            {scheduleLabel(preview.recipe)} · next run {when(preview.next_run)} · preview expires {istTime(preview.expires_at)}
          </p>
          <p className="text-xs text-muted-foreground">
            {history(preview)}
          </p>
          <p className="text-xs font-medium text-dim">Sample result</p>
          <ResultView result={preview.sample} />
          <div className="flex gap-2">
            <button type="button" onClick={confirm} disabled={stage !== "idle"} className={`${btn} border-transparent bg-primary font-medium text-primary-foreground hover:bg-primary`}>
              {stage === "busy" ? "Saving…" : "Confirm and save"}
            </button>
            <button type="button" onClick={() => setPreview(null)} className={btn}>Discard</button>
          </div>
        </section>
      ) : null}
    </div>
  );
}

type Composer = { key: number; initial: string; edit?: { workflow_id: string; version: number }; preview?: WorkflowPreview };
type Viewing = { title: string; at?: string; result: WorkflowResult };

/** Saved schedules and their recent results. `section` splits rankings from reports and rules. */
export function AssistantWorkflows({ section }: Readonly<{ section?: WorkflowSection }> = {}) {
  const copy = SECTIONS[section ?? "updates"];
  const [data, setData] = useState<{ workflows: Workflow[]; notices: WorkflowNotice[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [composer, setComposer] = useState<Composer | null>(null);
  const [viewing, setViewing] = useState<Viewing | null>(null);
  const latest = useRef(0);
  const keys = useRef(0);

  const load = useCallback(async () => {
    const id = ++latest.current;
    try {
      const next = await getWorkflows();
      if (id !== latest.current) return;
      setData({ workflows: next?.workflows ?? [], notices: next?.notices ?? [] });
      setError((e) => (e?.startsWith("Could not load") ? null : e));
    } catch (e) {
      if (id === latest.current) setError(`Could not load ${section === "rankings" ? "rankings" : "reports and rules"}. ${msg(e)}`);
    }
  }, [section]);

  useEffect(() => {
    void load();
    const timer = setInterval(() => !document.hidden && void load(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  const open = (c: Omit<Composer, "key">) => setComposer({ ...c, key: ++keys.current });

  async function act(key: string, run: () => Promise<void>) {
    if (busy) return;
    setBusy(key);
    setError(null);
    try {
      await run();
      setConfirm(null);
      await load();
    } catch (e) {
      setConfirm(null);
      setError(`${msg(e)} The list was refreshed.`);
      void load();
    } finally {
      setBusy(null);
    }
  }

  const row = (w: Workflow, action: "pause" | "resume" | "archive") => act(w.id, async () => void (await workflowAction(w.id, action, w.version)));
  const workflows = data?.workflows.filter((w) => inSection(w.recipe.kind, section)) ?? [];
  const kinds = new Map(data?.workflows.map((w) => [w.id, w.recipe.kind] as const));
  // A result whose schedule is no longer listed stays with reports and rules, so it is not lost.
  const notices = data?.notices.filter((n) => kinds.get(n.workflow_id) !== "notebook" &&
    (!section || (kinds.has(n.workflow_id) ? inSection(kinds.get(n.workflow_id), section) : section === "updates"))) ?? [];

  return (
    <section aria-label={copy.title} className="flex flex-col gap-2 border-t pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-medium text-dim">{copy.title}</h3>
        <Button size="xs" variant="outline" onClick={() => open({ initial: "" })}>{copy.add}</Button>
      </div>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      {data && workflows.length === 0 ? <p className="text-muted-foreground">{copy.empty}</p> : null}
      <ul className="flex flex-col divide-y">
        {workflows.map((w) => (
          <li key={w.id} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 py-2">
            <div className="min-w-0 flex-1 basis-48">
              <p className="font-medium">{w.recipe.title}</p>
              <p className="text-xs text-muted-foreground">
                {scheduleLabel(w.recipe)} · {w.paused ? "Paused" : `next ${when(w.next_run)}`} · last run {w.last_run ? istTime(w.last_run) : "never"}{w.last_status ? ` (${w.last_status})` : ""}
              </p>
            </div>
            <div className="flex flex-wrap gap-1.5">
              <Button size="xs" variant="outline" disabled={!!busy} onClick={() => act(w.id, async () => {
                const r = await workflowAction<{ result: WorkflowResult }>(w.id, "run", w.version);
                setViewing({ title: w.recipe.title, result: r.result });
              })}>Run now</Button>
              <Button size="xs" variant="outline" disabled={!!busy} onClick={() => open({ initial: w.recipe.request ?? w.recipe.title, edit: { workflow_id: w.id, version: w.version } })}>Edit</Button>
              <Button size="xs" variant="outline" disabled={!!busy} onClick={() => act(w.id, async () => {
                const p = await workflowAction<WorkflowPreview>(w.id, "clone", w.version);
                open({ initial: p.recipe.request ?? p.recipe.title, preview: p });
              })}>Clone</Button>
              <Button size="xs" variant="outline" disabled={!!busy} onClick={() => row(w, w.paused ? "resume" : "pause")}>{w.paused ? "Resume" : "Pause"}</Button>
              <Button size="xs" variant="ghost" disabled={!!busy} onBlur={() => setConfirm(null)} onClick={() => (confirm === w.id ? row(w, "archive") : setConfirm(w.id))}>
                {confirm === w.id ? "Confirm archive" : "Archive"}
              </Button>
            </div>
          </li>
        ))}
      </ul>
      {notices.length ? (
        <ul aria-label={copy.results} className="flex flex-col gap-1">
          {notices.map((n) => (
            <li key={n.id} className="flex flex-wrap items-center gap-2">
              <span className="min-w-0 flex-1 basis-48">{n.summary} <span className="text-xs text-dim">{istTime(n.logical_at)}</span></span>
              <Button size="xs" variant="outline" disabled={!!busy} onClick={() => act(n.id, async () => {
                const r = await getWorkflowRun(n.id);
                setViewing({ title: r.recipe.title, at: r.logical_at, result: r.result });
              })}>View</Button>
            </li>
          ))}
        </ul>
      ) : null}
      {viewing ? (
        <div className="flex flex-col gap-2 rounded-md border p-3">
          <p className="flex items-center justify-between gap-2 font-medium">
            <span>{viewing.title}{viewing.at ? ` · ${istTime(viewing.at)}` : ""}</span>
            <Button size="xs" variant="ghost" onClick={() => setViewing(null)}>Close result</Button>
          </p>
          <ResultView result={viewing.result} />
        </div>
      ) : null}
      {composer ? <WorkflowComposer key={composer.key} noun={copy.noun} initial={composer.initial} edit={composer.edit} preview={composer.preview} onSaved={() => void load()} onClose={() => setComposer(null)} /> : null}
    </section>
  );
}
