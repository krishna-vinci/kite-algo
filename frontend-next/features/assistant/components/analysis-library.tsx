"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { AnalysisFields, control, type Analysis } from "@/features/assistant/components/analysis-fields";
import { istTime } from "@/features/assistant/components/evidence";
import { ResultView, scheduleLabel } from "@/features/assistant/components/workflows";
import {
  confirmWorkflow, getWorkflowRun, getWorkflows, previewAnalysis, workflowAction,
  type Workflow, type WorkflowNotice, type WorkflowPreview, type WorkflowResult,
} from "@/features/assistant/lib/api";

export type ScreenerRecipe = Analysis & { title: string; consecutive: number };
type Tab = Analysis["placement"];

const REFRESH_MS = 60_000;
const BLANK: ScreenerRecipe = {
  kind: "analysis", analysis: "movement", sector: null, windows: [15, 60, 120, 300], direction: "all", emas: [8, 16, 50], rsi: 14,
  lookback: 30, formulas: {}, schedule: "manual", minutes: 5, retention: 0, placement: "mine", title: "", consecutive: 1,
};
const TABS: [Tab, string][] = [["mine", "My screeners"], ["draft", "AI drafts"]];
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
const when = (v: string | null) => (v ? istTime(v) : "not scheduled");
const kept = (days: number) => (days ? `Scheduled history kept ${days} days` : "Scheduled history not kept");

const oneOf = (v: unknown, options: string[]) => typeof v === "string" && options.includes(v);
const int = (v: unknown) => Number.isInteger(v);
const ints = (v: unknown) => Array.isArray(v) && v.length <= 5 && v.every(int);

/** Checks the shape only (the server owns the limits) and drops anything that is not a recipe field. */
function toRecipe(raw: unknown): ScreenerRecipe | null {
  if (!raw || typeof raw !== "object") return null;
  const given = raw as Record<string, unknown>;
  const r = Object.fromEntries(Object.entries(BLANK).map(([k, fallback]) => [k, given[k] ?? (k === "title" || k === "consecutive" || k === "sector" ? fallback : undefined)]));
  const f = r.formulas;
  const valid =
    r.kind === "analysis" && oneOf(r.analysis, ["movement", "technicals"]) && oneOf(r.direction, ["all", "gainers", "losers"]) &&
    oneOf(r.schedule, ["manual", "interval", "morning", "close", "weekly"]) && oneOf(r.placement, ["draft", "mine"]) &&
    (r.sector === null || typeof r.sector === "string") && typeof r.title === "string" &&
    ints(r.windows) && ints(r.emas) && [r.rsi, r.lookback, r.minutes, r.retention, r.consecutive].every(int) &&
    !!f && typeof f === "object" && !Array.isArray(f) && Object.values(f).length <= 6 && Object.values(f).every(v => typeof v === "string");
  return valid ? (r as unknown as ScreenerRecipe) : null;
}

/** A chat link is untrusted input. It always starts as an unsaved, manual draft that keeps no history. */
export function parseDraft(text: string): ScreenerRecipe | null {
  if (text.length > 4000) return null;
  try {
    const raw: unknown = JSON.parse(text);
    if (!raw || typeof raw !== "object") return null;
    // An unknown condition must not vanish silently. `request` is only descriptive.
    if (Object.keys(raw).some(k => k !== "request" && !Object.keys(BLANK).includes(k))) return null;
    return toRecipe({ ...raw, schedule: "manual", retention: 0, placement: "draft" });
  } catch {
    return null;
  }
}

/** A result together with the definition that produced it. Held in this page only, never recorded. */
type Snapshot = { recipe: ScreenerRecipe | null; label: string; at: string; result: WorkflowResult };
type Table = NonNullable<NonNullable<WorkflowResult["card"]>["table"]>;

// What a number is computed from. Direction only chooses which stocks are listed.
const basis = (r: ScreenerRecipe) => JSON.stringify([r.analysis, r.sector?.toLowerCase() ?? null,
  r.analysis === "movement" ? r.windows : [r.emas, r.rsi, r.lookback, Object.entries(r.formulas).sort()]]);
const definition = (r: ScreenerRecipe) => [
  ...(r.analysis === "movement"
    ? [`Price movement over ${r.windows.join(", ")} min`, r.direction]
    : ["Daily technicals", `EMA ${r.emas.join(", ")}`, `RSI ${r.rsi}`, `${r.lookback} sessions`, ...Object.entries(r.formulas).sort().map(([n, f]) => `${n} = ${f}`)]),
  r.sector ?? "All NIFTY 50",
].join(" · ");
const symbolAt = (t: Table) => t.columns.findIndex(c => /^(symbol|stock)$/i.test(c));
const column = (t: Table, c: string) => t.rows.map(row => row[t.columns.indexOf(c)]);
const shownValue = (v: string | number | null | undefined) => (v === undefined ? "not listed" : v === null ? "missing" : typeof v === "number" ? +v.toFixed(3) : v);

function Compare({ prior, current }: Readonly<{ prior: Snapshot; current: Snapshot }>) {
  const a = prior.result.card?.table, b = current.result.card?.table;
  const same = prior.recipe && current.recipe && basis(prior.recipe) === basis(current.recipe);
  const columns = a && b && symbolAt(a) >= 0 && symbolAt(b) >= 0 ? b.columns.filter(c => {
    const all = [...column(a, c), ...column(b, c)];
    return a.columns.includes(c) && all.some(v => typeof v === "number") && all.every(v => typeof v !== "string");
  }) : [];
  if (!same || !a || !b || !columns.length)
    return <p className="text-xs text-muted-foreground">Not compared: {same ? "no shared numeric columns by Symbol/Stock" : "analysis, sector, formulas or periods differ"}.</p>;
  const bySymbol = (t: Table) => new Map(t.rows.map(row => [String(row[symbolAt(t)]), row]));
  const before = bySymbol(a), after = bySymbol(b);
  const value = (t: Table, row: Table["rows"][number] | undefined, c: string) => (row ? row[t.columns.indexOf(c)] ?? null : undefined);
  return (
    <div className="max-h-80 min-w-0 overflow-auto">
      <table className="w-full text-left text-xs tabular-nums [&_td]:p-1 [&_th]:p-1">
        <caption className="text-left text-muted-foreground">Comparison · earlier → later</caption>
        <thead><tr><th scope="col">Symbol</th>{columns.map(c => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>
          {[...new Set([...after.keys(), ...before.keys()])].map(symbol => (
            <tr key={symbol} className="border-t">
              <th scope="row">{symbol}</th>
              {columns.map(c => {
                const was = value(a, before.get(symbol), c), now = value(b, after.get(symbol), c);
                const delta = typeof was === "number" && typeof now === "number" ? +(now - was).toFixed(3) : null;
                return <td key={c}>{shownValue(was)} → {shownValue(now)}<span className="block text-muted-foreground">change {delta === null ? "unavailable" : `${delta > 0 ? "+" : ""}${delta}`}</span></td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Shown({ name, snap, recipe, onClose }: Readonly<{ name: string; snap: Snapshot; recipe: ScreenerRecipe; onClose?: () => void }>) {
  const changed = !snap.recipe || definition(snap.recipe) !== definition(recipe);
  return (
    <section aria-label={name} className="flex min-w-0 flex-col gap-2 border-t pt-2">
      <p className="text-xs text-muted-foreground">{name} · {snap.label} {istTime(snap.at)} · data as of {snap.result.card ? istTime(snap.result.card.as_of) : "unavailable"}</p>
      {changed ? <p className="text-xs break-words text-warn">Previous definition: {snap.recipe ? definition(snap.recipe) : "unavailable"}</p> : null}
      <ResultView result={snap.result} />
      {onClose ? <Button size="xs" variant="ghost" onClick={onClose}>Close result</Button> : null}
    </section>
  );
}

type FormProps = Readonly<{
  initial: ScreenerRecipe;
  edit?: { workflow_id: string; version: number };
  paused?: boolean;
  onSaved: (placement: Tab, id?: string, sample?: Snapshot) => void;
  onClose: () => void;
}>;

/** Edit, preview, then confirm. Nothing is saved before Confirm. */
function ScreenerForm({ initial, edit, paused, onSaved, onClose }: FormProps) {
  const [recipe, setRecipe] = useState(initial);
  const [preview, setPreview] = useState<WorkflowPreview | null>(null);
  const [stage, setStage] = useState<"idle" | "previewing" | "saving">("idle");
  const [error, setError] = useState("");
  const seq = useRef(0); // an edit makes older preview replies irrelevant
  const saving = stage === "saving";

  const change = (next: ScreenerRecipe) => {
    seq.current++;
    // Drop a generated title when its parameters change. Keep names the owner entered.
    const automatic = /^NIFTY 50 · (?:.+ · )?(?:(?:gainers|losers|movement) · [\d,m ]+|EMA [\d/]+ · RSI \d+ · \d+ sessions)$/;
    setRecipe(recipe.title === next.title && automatic.test(next.title) ? { ...next, title: "" } : next);
    setPreview(null);
    setStage("idle");
    setError("");
  };

  async function run(e: FormEvent) {
    e.preventDefault();
    if (stage !== "idle") return;
    const id = ++seq.current;
    setStage("previewing");
    setPreview(null);
    setError("");
    try {
      const next = await previewAnalysis({ ...recipe, title: recipe.title.trim() }, edit);
      if (id === seq.current) setPreview(next);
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
    setStage("saving");
    setError("");
    try {
      const row = await confirmWorkflow(preview.preview_id);
      onSaved(recipe.placement, row?.id, { recipe: toRecipe(preview.recipe) ?? recipe, label: "Sample at save", at: new Date().toISOString(), result: preview.sample });
    } catch (err) {
      setPreview(null);
      setStage("idle");
      // A lost reply can follow a successful save, so do not claim that nothing changed.
      setError(`${msg(err)} Check the list before previewing again.`);
    }
  }

  return (
    <div role="group" aria-label={edit ? "Edit screener" : "New screener"} className="flex min-w-0 flex-col gap-3 rounded-md border bg-card p-3 text-[13px]">
      <form onSubmit={run} className="flex min-w-0 flex-col gap-3">
        <fieldset disabled={saving} className="flex min-w-0 flex-col gap-3">
          <label className="block font-medium">
            Name (optional)
            <input className={control} maxLength={200} value={recipe.title} onChange={e => change({ ...recipe, title: e.target.value })} />
          </label>
          <AnalysisFields value={recipe} onChange={v => change({ ...recipe, ...v })} />
        </fieldset>
        <div className="flex gap-2">
          <Button type="submit" size="sm" variant="outline" disabled={stage !== "idle"}>{stage === "previewing" ? "Previewing…" : "Preview"}</Button>
          <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={onClose}>Close</Button>
        </div>
      </form>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      {preview ? (
        <section aria-label="Screener preview" className="flex min-w-0 flex-col gap-2 border-t pt-2">
          <p className="font-medium break-words">{preview.recipe.title}</p>
          <p>{preview.description}</p>
          <p className="text-xs text-muted-foreground">
            {scheduleLabel(preview.recipe)} · next run {when(preview.next_run)} · {kept(recipe.retention)} · preview expires {istTime(preview.expires_at)}
          </p>
          {paused ? <p className="text-xs text-warn">Saving also resumes this paused screener.</p> : null}
          <ResultView result={preview.sample} />
          <div className="flex gap-2">
            <Button type="button" size="sm" disabled={stage !== "idle"} onClick={confirm}>{saving ? "Saving…" : "Confirm and save"}</Button>
            <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={() => setPreview(null)}>Discard</Button>
          </div>
        </section>
      ) : null}
    </div>
  );
}

type CardProps = Readonly<{
  workflow: Workflow; recipe: ScreenerRecipe; results?: Snapshot[];
  onResult: (id: string, snap: Snapshot) => void; onEdit: () => void; onCopy: () => void; onPromote: () => void; onChanged: () => Promise<void>;
}>;

function ScreenerCard({ workflow, recipe, results = [], onResult, onEdit, onCopy, onPromote, onChanged }: CardProps) {
  const { id, version } = workflow;
  const recipeKey = JSON.stringify(recipe); // stable across renders, so the refresh timer is not reset
  const [past, setPast] = useState<Snapshot | null>(null);
  const [auto, setAuto] = useState(false);
  const [running, setRunning] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);

  const refresh = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setRunning(true);
    setError("");
    try {
      const { result } = await workflowAction<{ result: WorkflowResult }>(id, "run", version);
      onResult(id, { recipe: JSON.parse(recipeKey) as ScreenerRecipe, label: "Refreshed", at: new Date().toISOString(), result });
    } catch (e) {
      setAuto(false); // never keep retrying a failing source unattended
      setError(msg(e));
      void onChanged();
    } finally {
      inFlight.current = false;
      setRunning(false);
    }
  }, [id, version, recipeKey, onResult, onChanged]);

  useEffect(() => {
    if (!auto) return;
    const timer = setInterval(() => !document.hidden && void refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [auto, refresh]);

  async function act(run: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setConfirming(false);
    setError("");
    try {
      await run();
    } catch (e) {
      setError(msg(e));
    } finally {
      await onChanged();
      setBusy(false);
    }
  }
  const action = (verb: "pause" | "resume" | "archive" | "promote") => act(async () => {
    await workflowAction(id, verb, version);
    if (verb === "promote") onPromote();
  });
  const view = (n: WorkflowNotice) => act(async () => {
    const run = await getWorkflowRun(n.id);
    setPast({ recipe: toRecipe(run.recipe), label: "Scheduled check", at: run.logical_at, result: run.result });
  });

  const title = recipe.title || "Untitled screener";
  const history = workflow.history ?? [];
  const { last_run: lastRun, last_status: lastStatus } = workflow;
  const summary = lastRun ? history.find(n => Date.parse(n.logical_at) === Date.parse(lastRun))?.summary ?? lastStatus : null;
  const current = results[0];
  const other = past ?? results[1];
  const pair = current && other ? [other, current].sort((x, y) => Date.parse(x.at) - Date.parse(y.at)) : null;
  return (
    <article aria-label={title} className="flex min-w-0 flex-col gap-2 rounded-md border bg-card p-3 text-[13px]">
      <div className="min-w-0">
        <h2 className="font-medium break-words">{title}</h2>
        <p className="text-xs break-words text-muted-foreground">{definition(recipe)}</p>
        <p className="text-xs text-muted-foreground">
          {scheduleLabel(workflow.recipe)}
          {workflow.paused ? " · Paused" : recipe.schedule === "manual" ? "" : ` · next ${when(workflow.next_run)}`}
          {" · "}{kept(recipe.retention)}
        </p>
        {lastRun ? <p className="text-xs break-words">Last scheduled check {istTime(lastRun)} · {summary ?? "no summary"}</p> : null}
      </div>
      <div className="flex flex-wrap gap-1.5">
        <Button size="xs" variant="outline" disabled={running || busy} onClick={() => void refresh()}>{running ? "Refreshing…" : "Refresh now"}</Button>
        <Button size="xs" variant="outline" disabled={busy} onClick={onEdit}>Edit</Button>
        <Button size="xs" variant="outline" disabled={busy} onClick={onCopy}>Save as copy</Button>
        {recipe.placement === "draft" ? <Button size="xs" variant="outline" disabled={busy} onClick={() => action("promote")}>Move to My screeners</Button> : null}
        {workflow.paused || recipe.schedule !== "manual" ? (
          <Button size="xs" variant="outline" disabled={busy} onClick={() => action(workflow.paused ? "resume" : "pause")}>{workflow.paused ? "Resume" : "Pause"}</Button>
        ) : null}
        <Button size="xs" variant="ghost" disabled={busy} onBlur={() => setConfirming(false)} onClick={() => (confirming ? void action("archive") : setConfirming(true))}>
          {confirming ? "Confirm archive" : "Archive"}
        </Button>
      </div>
      <label className="flex items-center gap-2 text-xs text-muted-foreground">
        <input type="checkbox" checked={auto} onChange={e => { setAuto(e.target.checked); if (e.target.checked) void refresh(); }} />
        Refresh every minute while this page is visible
      </label>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      {current ? <Shown name="Current result" snap={current} recipe={recipe} /> : null}
      {other ? <Shown name={past ? "Saved result" : "Prior result"} snap={other} recipe={recipe} onClose={past ? () => setPast(null) : undefined} /> : null}
      {pair ? <Compare prior={pair[0]} current={pair[1]} /> : null}
      {history.length ? (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">History ({history.length})</summary>
          <ul className="mt-1 flex flex-col gap-1">
            {history.map(n => (
              <li key={n.id} className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 basis-40 break-words">{n.summary} <span className="text-dim">{istTime(n.logical_at)}</span></span>
                <Button size="xs" variant="outline" disabled={busy} onClick={() => view(n)}>View</Button>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </article>
  );
}

type Editor = { key: number; initial: ScreenerRecipe; edit?: { workflow_id: string; version: number }; copyOf?: string; fromLink?: boolean };

export function AnalysisLibrary({ draft = null, onDraftClose }: Readonly<{ draft?: string | null; onDraftClose?: () => void }>) {
  const focus = useSearchParams()?.get("workflow") ?? null;
  // A chosen tab holds until the link changes; otherwise the linked card decides.
  const [choice, setChoice] = useState<{ focus: string | null; tab: Tab | null }>({ focus, tab: draft ? "draft" : null });
  if (choice.focus !== focus) setChoice({ focus, tab: null });
  const setTab = (next: Tab) => setChoice({ focus, tab: next });
  const [results, setResults] = useState<Record<string, Snapshot[]>>({});
  const keep = useCallback((id: string, snap: Snapshot) => setResults(all => ({ ...all, [id]: [snap, ...(all[id] ?? [])].slice(0, 2) })), []);
  const reveal = useCallback((el: HTMLLIElement | null) => { el?.scrollIntoView?.({ block: "nearest" }); }, []);
  const [workflows, setWorkflows] = useState<Workflow[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [editor, setEditor] = useState<Editor | null>(() => {
    const initial = draft ? parseDraft(draft) : null;
    return initial ? { key: 0, initial, fromLink: true } : null;
  });
  const [saved, setSaved] = useState<string | null>(null);
  const latest = useRef(0);
  const keys = useRef(0);
  const [opened, setOpened] = useState(draft);
  if (opened !== draft) {
    setOpened(draft);
    const initial = draft ? parseDraft(draft) : null;
    if (initial) setEditor({ key: 0, initial, fromLink: true });
    else if (editor?.fromLink) setEditor(null);
  }
  const badLink = !!draft && !parseDraft(draft);

  const load = useCallback(async () => {
    const id = ++latest.current;
    try {
      const next = await getWorkflows();
      if (id !== latest.current) return;
      setWorkflows(next?.workflows ?? []);
      setLoadError("");
    } catch (e) {
      if (id === latest.current) setLoadError(`Could not load screeners. ${msg(e)}`);
    }
  }, []);

  useEffect(() => {
    const start = setTimeout(() => void load(), 0);
    const timer = setInterval(() => !document.hidden && void load(), REFRESH_MS);
    return () => { clearTimeout(start); clearInterval(timer); };
  }, [load]);

  const open = (next: Omit<Editor, "key">) => {
    setSaved(null);
    setEditor({ ...next, key: ++keys.current });
  };

  const close = () => {
    if (editor?.fromLink) onDraftClose?.();
    setEditor(null);
  };
  const onSaved = (placement: Tab, id?: string, sample?: Snapshot) => {
    close();
    setTab(placement);
    setSaved(id ?? "");
    if (id && sample) keep(id, sample);
    void load();
  };

  const analyses = (workflows ?? []).filter(w => w.recipe.kind === "analysis");
  const rows = analyses.flatMap(workflow => {
    const recipe = toRecipe(workflow.recipe);
    return recipe ? [{ workflow, recipe }] : [];
  });
  const tab = choice.tab ?? rows.find(r => r.workflow.id === focus)?.recipe.placement ?? "mine";
  const shown = rows.filter(r => r.recipe.placement === tab);
  const form = (e: Editor, paused?: boolean) => <ScreenerForm key={e.fromLink ? draft : e.key} initial={e.initial} edit={e.edit} paused={paused} onSaved={onSaved} onClose={close} />;

  return (
    <div className="flex min-w-0 flex-col gap-3 pb-8">
      <AlertsPageHeader backHref="/alerts" trail={[{ label: "Alerts", href: "/alerts" }, { label: "Screeners" }]} />
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Screeners</h1>
          <p className="text-[13px] text-muted-foreground">Read-only research. It never places orders.</p>
        </div>
        <Button size="sm" onClick={() => { setTab("mine"); open({ initial: BLANK }); }}>New screener</Button>
      </div>
      <div role="tablist" aria-label="Screener lists" className="flex gap-2">
        {TABS.map(([value, label]) => (
          <Button key={value} role="tab" aria-selected={tab === value} size="sm" variant={tab === value ? "outline" : "ghost"} onClick={() => setTab(value)}>{label}</Button>
        ))}
      </div>
      {badLink ? <p role="alert" className="text-[13px] text-warn">This draft link could not be read. Nothing was saved.</p> : null}
      {loadError ? <p role="alert" className="text-[13px] text-warn">{loadError}</p> : null}
      {saved !== null ? <p role="status" className="text-[13px] text-muted-foreground">Screener saved.</p> : null}
      {focus && workflows && !rows.some(r => r.workflow.id === focus) ? <p role="alert" className="text-[13px] text-warn">The linked screener is not in this list. It may have been archived.</p> : null}
      {editor && !editor.edit && !editor.copyOf ? form(editor) : null}
      {!workflows && !loadError ? <p className="text-[13px] text-muted-foreground">Loading screeners…</p> : null}
      {workflows && !shown.length ? (
        <p className="text-[13px] text-muted-foreground">
          {tab === "mine" ? "No saved screeners yet. Create one, or move an AI draft here." : "No AI drafts yet. Open a screener link from the assistant to review one."}
        </p>
      ) : null}
      {analyses.length > rows.length ? (
        <p role="alert" className="text-[13px] text-warn">{analyses.length - rows.length} saved screener(s) could not be read by this page.</p>
      ) : null}
      <ul className="grid min-w-0 grid-cols-1 items-start gap-3 lg:grid-cols-2">
        {shown.map(({ workflow, recipe }) => (
          <li key={workflow.id} ref={workflow.id === focus || workflow.id === saved ? reveal : undefined} aria-current={workflow.id === focus ? "true" : undefined}
            className={`flex min-w-0 flex-col gap-2 ${workflow.id === focus ? "rounded-md ring-2 ring-ring" : ""}`}>
            <ScreenerCard workflow={workflow} recipe={recipe} results={results[workflow.id]} onResult={keep} onChanged={load} onPromote={() => setTab("mine")}
              onEdit={() => open({ initial: recipe, edit: { workflow_id: workflow.id, version: workflow.version } })}
              onCopy={() => open({ initial: { ...recipe, title: `${recipe.title} (copy)`.trim().slice(0, 200) }, copyOf: workflow.id })} />
            {editor && (editor.edit?.workflow_id ?? editor.copyOf) === workflow.id ? form(editor, !!editor.edit && workflow.paused) : null}
          </li>
        ))}
      </ul>
      <p className="border-t pt-3 text-xs text-muted-foreground">
        Classic screeners are still in <Link href="/alerts" className="underline underline-offset-2">Alerts</Link>.{" "}
        <Link href="/alerts/screeners/new" className="underline underline-offset-2">New classic screener</Link>
      </p>
    </div>
  );
}
