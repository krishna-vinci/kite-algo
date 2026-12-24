"use client";

import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode, type RefObject } from "react";
import { flushSync } from "react-dom";

import { Button } from "@/components/ui/button";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { AnalysisFields, control, filterConflict, filterLabel, isFilterList, type Analysis } from "@/features/assistant/components/analysis-fields";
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
/** Starting points for a new screener. They stay unnamed, so the name given on saving matches any later edits. */
const EXAMPLES: { name: string; about: string; recipe: Partial<ScreenerRecipe> }[] = [
  {
    name: "15, 60 and 120 minute movement",
    about: "How far each NIFTY 50 stock moved over three recent periods, with its estimated effect on the index in points.",
    recipe: { windows: [15, 60, 120] },
  },
  {
    name: "Technology: EMA, RSI and index points",
    about: "Daily EMA 8, 16 and 50 and RSI 14 for NIFTY 50 technology stocks, with the points each contributed over 30 sessions.",
    recipe: { analysis: "technicals", sector: "Information Technology", emas: [8, 16, 50], rsi: 14, lookback: 30 },
  },
  {
    name: "60-minute gainers against the day",
    about: "Stocks that rose over the last 60 minutes, beside their change for the day, so you can see which are still down.",
    recipe: { windows: [60], direction: "gainers" },
  },
];
const TABS: [Tab, string][] = [["mine", "My screeners"], ["draft", "Drafts"]];
/** Other parts of the Screeners page. They share the one row of tabs. */
export type LibrarySection = "rankings" | "classic";
const SECTIONS: [LibrarySection, string][] = [["rankings", "Rankings"], ["classic", "Classic"]];
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
const when = (v: string | null) => (v ? istTime(v) : "not scheduled");
const kept = (days: number) => (days ? `Scheduled history kept ${days} days` : "Scheduled history not kept");

const oneOf = (v: unknown, options: string[]) => typeof v === "string" && options.includes(v);
const int = (v: unknown) => Number.isInteger(v);
const ints = (v: unknown) => Array.isArray(v) && v.length <= 5 && v.every(int);

const TWO_TIMES = "Minute columns run to the data time of this result. Daily columns (Close, EMA, RSI, Return, Points) use the last completed daily session.";

const filterNames = (r: ScreenerRecipe | null) => (r?.filters ?? []).map(filterLabel).sort();

/** Checks the shape only (the server owns the limits) and drops anything that is not a recipe field. An unknown filter makes it unreadable. */
function toRecipe(raw: unknown): ScreenerRecipe | null {
  if (!raw || typeof raw !== "object") return null;
  const given = raw as Record<string, unknown>;
  const r = Object.fromEntries(Object.entries(BLANK).map(([k, fallback]) => [k, given[k] ?? (k === "title" || k === "consecutive" || k === "sector" ? fallback : undefined)]));
  const f = r.formulas;
  const filters = given.filters ?? [];
  if (!isFilterList(filters)) return null;
  if (filters.length) r.filters = filters;
  const daily = given.include_daily ?? false;
  // Only movement can add daily columns, and never with custom formulas.
  if (typeof daily !== "boolean" || (daily && (r.analysis !== "movement" || Object.keys(f ?? {}).length))) return null;
  if (daily) r.include_daily = true;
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
    if (Object.keys(raw).some(k => !["request", "filters", "include_daily", ...Object.keys(BLANK)].includes(k))) return null;
    return toRecipe({ ...raw, schedule: "manual", retention: 0, placement: "draft" });
  } catch {
    return null;
  }
}

/** A result together with the definition that produced it. Held in this page only, never recorded. */
type Snapshot = { recipe: ScreenerRecipe | null; label: string; at: string; result: WorkflowResult };
type Table = NonNullable<NonNullable<WorkflowResult["card"]>["table"]>;

// What a number is computed from. Direction and filters only choose which stocks are listed.
const basis = (r: ScreenerRecipe) => JSON.stringify([r.analysis, r.sector?.toLowerCase() ?? null,
  r.analysis === "movement" && r.windows, (r.analysis === "technicals" || r.include_daily) && [r.emas, r.rsi, r.lookback, Object.entries(r.formulas).sort()]]);
const dailyParts = (r: ScreenerRecipe) => [`EMA ${r.emas.join(", ")}`, `RSI ${r.rsi}`, `${r.lookback} sessions`];
const definition = (r: ScreenerRecipe) => [
  ...(r.analysis === "movement"
    ? [`Price movement over ${r.windows.join(", ")} min`, r.direction, ...(r.include_daily ? ["plus last completed daily session", ...dailyParts(r)] : [])]
    : ["Daily technicals", ...dailyParts(r), ...Object.entries(r.formulas).sort().map(([n, f]) => `${n} = ${f}`)]),
  r.sector ?? "All NIFTY 50",
  ...filterNames(r),
].join(" · ");
const symbolAt = (t: Table) => t.columns.findIndex(c => /^(symbol|stock)$/i.test(c));
const column = (t: Table, c: string) => t.rows.map(row => row[t.columns.indexOf(c)]);
const shownValue = (v: string | number | null | undefined) => (v === undefined ? "not listed" : v === null ? "missing" : typeof v === "number" ? +v.toFixed(3) : v);

type Row = Table["rows"][number];

/** Rows by symbol, or the reason they cannot be matched: a blank or repeated symbol could pair the wrong values. */
function bySymbol(t: Table, name: string): Map<string, Row> | string {
  const rows = new Map<string, Row>();
  for (const row of t.rows) {
    const cell = row[symbolAt(t)];
    const symbol = typeof cell === "string" ? cell.trim() : "";
    if (!/[\p{L}\p{N}]/u.test(symbol)) return `${name} has a row without a valid symbol`;
    if (rows.has(symbol.toUpperCase())) return `${name} lists ${symbol} more than once`;
    rows.set(symbol.toUpperCase(), row);
  }
  return rows;
}

function signed(delta: number) {
  const rounded = +delta.toFixed(3);
  if (delta && !rounded) return `${delta > 0 ? "+" : "-"}<0.001`; // a small change is still a change
  return `${rounded > 0 ? "+" : ""}${rounded}`;
}

const dataTime = (s: Snapshot) => Date.parse(s.result.card?.as_of ?? "");
const istDay = (time: number) => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(time);
const capital = (text: string) => text[0].toUpperCase() + text.slice(1);

type View = "all" | "changed" | "new" | "gone";
const FIRST_ROWS = 8;

/**
 * One metric at a time, largest change first. Metrics have different units, so they are never ranked together.
 * Unless `ordered`, `a` and `b` are only two results: no arrow, sign or "no longer" may suggest which came first.
 */
function Changes({ a, b, before, after, columns, notes, ordered, names, title }: Readonly<{
  a: Table; b: Table; before: Map<string, Row>; after: Map<string, Row>; columns: string[]; notes: string[];
  ordered: boolean; names: string[]; title: string;
}>) {
  const [picked, setPicked] = useState("");
  const [view, setView] = useState<View>("all");
  const [all, setAll] = useState(false);
  const metric = columns.includes(picked) ? picked : columns[0];
  const value = (t: Table, row: Row | undefined) => (row ? row[t.columns.indexOf(metric)] ?? null : undefined);

  const items = [...new Set([...after.keys(), ...before.keys()])].map(key => {
    const old = before.get(key), next = after.get(key);
    const was = value(a, old), now = value(b, next);
    return {
      key, was, now,
      symbol: String(next ? next[symbolAt(b)] : old?.[symbolAt(a)]).trim(),
      seen: !old ? "new" : !next ? "gone" : "both",
      delta: typeof was === "number" && typeof now === "number" ? now - was : null,
    };
  }).sort((x, y) =>
    Number(x.delta === null) - Number(y.delta === null) || Math.abs(y.delta ?? 0) - Math.abs(x.delta ?? 0) || x.symbol.localeCompare(y.symbol));
  const matches = (v: View) => items.filter(i => v === "all" || (v === "changed" ? !!i.delta : i.seen === v));
  const count = { all: items.length, changed: matches("changed").length, new: matches("new").length, gone: matches("gone").length };
  const both = count.all - count.new - count.gone;
  const known = items.filter(i => i.delta !== null).length;
  const found = matches(view);
  const rows = all ? found : found.slice(0, FIRST_ROWS);
  const fresh = ordered ? "now visible" : `only in ${names[1]}`;
  const lost = ordered ? "no longer visible" : `only in ${names[0]}`;
  const change = ordered ? "change" : "difference";

  return (
    <section aria-label="What changed" className="flex min-w-0 flex-col gap-2 border-t pt-2 text-xs">
      <p className="font-medium tabular-nums">{count.new} {fresh} · {count.gone} {lost} · {both} in both</p>
      <p className="text-muted-foreground">
        Differences may reflect data coverage or the screener&apos;s filter. Not listed does not mean zero, and it is not a trade signal.
      </p>
      {notes.map(note => <p key={note} className="text-warn">{note}</p>)}
      <div className="grid grid-cols-2 gap-2">
        <label className="min-w-0">
          Metric
          <select className={control} value={metric} onChange={e => setPicked(e.target.value)}>
            {columns.map(c => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        <label className="min-w-0">
          Show
          <select className={control} value={view} onChange={e => setView(e.target.value as View)}>
            <option value="all">All symbols ({count.all})</option>
            <option value="changed">{capital(change)}s only ({count.changed})</option>
            <option value="new">{capital(fresh)} ({count.new})</option>
            <option value="gone">{capital(lost)} ({count.gone})</option>
          </select>
        </label>
      </div>
      <p role="status" className="break-words text-muted-foreground tabular-nums">
        {metric}: {count.changed} {ordered ? "changed" : "different"}, {known - count.changed} {ordered ? "unchanged" : "the same"}, {both - known} in both but missing a value.
      </p>
      {rows.length ? (
        <table className="w-full text-left tabular-nums [&_td]:p-1 [&_th]:p-1">
          <caption className="text-left text-muted-foreground">Comparison · {title} · {view === "new" || view === "gone" ? "by symbol" : `largest ${change} first`}</caption>
          <thead><tr><th scope="col">Symbol</th><th scope="col" className="wrap-anywhere">{metric}</th><th scope="col" className="text-right">{capital(change)}</th></tr></thead>
          <tbody>
            {rows.map(({ key, symbol, was, now, delta }) => (
              <tr key={key} className="border-t">
                <th scope="row" className="wrap-anywhere">{symbol}</th>
                <td>{shownValue(was)} {ordered ? "→" : "/"} {shownValue(now)}</td>
                <td className={`text-right ${delta ? "font-medium" : "text-muted-foreground"}`}>{delta === null ? "unavailable" : ordered ? signed(delta) : signed(Math.abs(delta)).replace("+", "")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p>{view !== "changed" ? "No symbols in this view." : known ? `No numeric ${change} in ${metric} where both values are known.` : `No symbol has ${metric} in both results.`}</p>
      )}
      {found.length > FIRST_ROWS ? (
        <Button size="xs" variant="outline" className="self-start" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${found.length}`}
        </Button>
      ) : null}
    </section>
  );
}

/** Earlier and later follow the data's own time, never when a result was requested or saved. */
function Compare({ first, second }: Readonly<{ first: Snapshot; second: Snapshot }>) {
  const gap = dataTime(first) - dataTime(second); // NaN when either time is unknown
  const ordered = !!gap;
  const [prior, current] = gap > 0 ? [second, first] : [first, second];
  const names = ordered ? ["the earlier result", "the later result"] : ["result A", "result B"];
  const a = prior.result.card?.table, b = current.result.card?.table;
  const readable = prior.recipe && current.recipe;
  const same = prior.recipe && current.recipe && basis(prior.recipe) === basis(current.recipe);
  const columns = a && b && symbolAt(a) >= 0 && symbolAt(b) >= 0 ? b.columns.filter(c => {
    const all = [...column(a, c), ...column(b, c)];
    // A repeated column name does not say which value is meant.
    return [a, b].every(t => t.columns.filter(name => name === c).length === 1) && all.some(v => typeof v === "number") && all.every(v => typeof v !== "string");
  }) : [];
  if (!same || !a || !b || !columns.length)
    return <p className="text-xs text-muted-foreground">Not compared: {same ? "no shared numeric columns by Symbol/Stock" : readable ? "analysis, sector, formulas or periods differ" : "the definition of a result is unavailable"}.</p>;
  const before = bySymbol(a, names[0]), after = bySymbol(b, names[1]);
  if (typeof before === "string" || typeof after === "string")
    return <p className="text-xs text-warn">Not compared: {typeof before === "string" ? before : String(after)}.</p>;
  const was = prior.result.card, now = current.result.card;
  const notes = [
    prior.recipe?.direction !== current.recipe?.direction && `The direction filters differ (${prior.recipe?.direction} and ${current.recipe?.direction}), so the lists differ by design.`,
    filterNames(prior.recipe).join() !== filterNames(current.recipe).join() &&
      `The result filters differ (${filterNames(prior.recipe).join(", ") || "none"} / ${filterNames(current.recipe).join(", ") || "none"}), so the lists differ by design.`,
    !ordered && (gap === 0 ? "Both results use data from the same time, so this is not a change over time." : "The data time of a result is unknown, so which came first is not known."),
    ordered && prior.recipe?.analysis === "movement" && istDay(dataTime(prior)) !== istDay(dataTime(current)) &&
      "These results are from different days, so Day % and the minute periods start from different prices.",
    current.recipe?.include_daily && "Daily columns change only when a new daily session completes, not between minute checks.",
    (was?.warnings.length || now?.warnings.length) && "At least one result has data warnings, listed with that result above.",
  ].filter((note): note is string => typeof note === "string");
  const title = ordered && was && now ? `${istTime(was.as_of)} → ${istTime(now.as_of)}` : `${names[0]} / ${names[1]}`;
  return <Changes a={a} b={b} before={before} after={after} columns={columns} notes={notes} ordered={ordered} names={names} title={title} />;
}

function Shown({ name, snap, recipe, onClose }: Readonly<{ name: string; snap: Snapshot; recipe: ScreenerRecipe; onClose?: () => void }>) {
  const changed = !snap.recipe || definition(snap.recipe) !== definition(recipe);
  return (
    <section aria-label={name} className="flex min-w-0 flex-col gap-2 border-t pt-2">
      <p className="text-xs text-muted-foreground">{name} · {snap.label} {istTime(snap.at)} · data as of {snap.result.card ? istTime(snap.result.card.as_of) : "unavailable"}</p>
      {changed ? <p className="text-xs break-words text-warn">Different definition: {snap.recipe ? definition(snap.recipe) : "unavailable"}</p> : null}
      {snap.recipe?.include_daily ? <p className="text-xs text-muted-foreground">{TWO_TIMES}</p> : null}
      <ResultView result={snap.result} />
      {onClose ? <Button size="xs" variant="ghost" onClick={onClose}>Close result</Button> : null}
    </section>
  );
}

type FormProps = Readonly<{
  initial: ScreenerRecipe;
  edit?: { workflow_id: string; version: number };
  paused?: boolean;
  /** Offer the examples: only for a new, blank screener. */
  examples?: boolean;
  /** Lets the page bring the user back to the form. */
  box: RefObject<HTMLDivElement | null>;
  onSaved: (placement: Tab, id?: string, sample?: Snapshot) => void;
  onClose: () => void;
}>;

/** Edit, preview, then confirm. Nothing is saved before Confirm. */
function ScreenerForm({ initial, edit, paused, examples, box, onSaved, onClose }: FormProps) {
  const [recipe, setRecipe] = useState(initial);
  const [example, setExample] = useState(-1); // -1 is the blank screener
  const [touched, setTouched] = useState(false); // any typing, valid or not, locks the examples
  const hint = useId();
  const [preview, setPreview] = useState<WorkflowPreview | null>(null);
  const [stage, setStage] = useState<"idle" | "previewing" | "saving">("idle");
  const [error, setError] = useState("");
  const seq = useRef(0); // an edit makes older preview replies irrelevant
  const saving = stage === "saving";

  const change = (next: ScreenerRecipe) => {
    seq.current++;
    // Drop a generated title, or a copy of one, when what it describes changes. Keep names the owner entered.
    const automatic = /^NIFTY 50 · (?:.+ · )?(?:(?:gainers|losers|movement) · [\d,m ]+|EMA [\d/]+ · RSI \d+ · \d+ sessions)(?: · daily EMA [\d/]+ · RSI \d+)?(?: · (?:up versus previous close|down versus previous close|rising faster|falling faster|reversed up|reversed down|more volatile|above all EMAs|bullish EMA alignment|RSI (?:above|below) \d+)){0,4}(?: \(copy\))*$/;
    const renamed = recipe.title !== next.title;
    setRecipe(!renamed && definition(recipe) !== definition(next) && automatic.test(next.title) ? { ...next, title: "" } : next);
    setPreview(null);
    setStage("idle");
    setError("");
  };

  async function run(e: FormEvent) {
    e.preventDefault();
    if (stage !== "idle") return;
    const id = ++seq.current;
    // Keep what was sent: trimming on blur would otherwise count as an edit and drop the preview.
    const asked = { ...recipe, title: recipe.title.trim(), sector: recipe.sector?.trim() || null };
    setRecipe(asked);
    setStage("previewing");
    setPreview(null);
    setError("");
    try {
      const next = await previewAnalysis(asked, edit);
      const sent = next?.recipe as { filters?: unknown; include_daily?: unknown } | undefined;
      const got = sent?.filters ?? [];
      if (!isFilterList(got) || [...got].sort().join() !== [...(asked.filters ?? [])].sort().join())
        throw new Error("The preview did not keep your filters, so it cannot be saved. Nothing was saved.");
      if ((sent?.include_daily ?? false) !== (asked.include_daily ?? false))
        throw new Error("The preview did not keep your daily technicals choice, so it cannot be saved. Nothing was saved.");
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
      onSaved(recipe.placement, row?.id, { recipe: toRecipe(preview.recipe) ?? recipe, label: "Preview sample saved", at: new Date().toISOString(), result: preview.sample });
    } catch (err) {
      setPreview(null);
      setStage("idle");
      // A lost reply can follow a successful save, so do not claim that nothing changed.
      setError(`${msg(err)} Check the list before previewing again.`);
    }
  }

  return (
    <div ref={box} tabIndex={-1} role="group" aria-label={edit ? "Edit screener" : "New screener"} className="flex min-w-0 flex-col gap-3 rounded-md border bg-card p-3 text-[13px]">
      <form onSubmit={run} className="flex min-w-0 flex-col gap-3">
        {examples ? (
          <div>
            <label className="block font-medium">
              Start from an example (optional)
              <select className={control} value={example} disabled={touched || saving} aria-describedby={hint}
                onChange={e => {
                  const next = Number(e.target.value);
                  setExample(next);
                  change(EXAMPLES[next] ? { ...BLANK, placement: "draft", ...EXAMPLES[next].recipe } : initial);
                }}>
                <option value={-1}>Blank screener</option>
                {EXAMPLES.map(({ name }, i) => <option key={name} value={i}>{name}</option>)}
              </select>
            </label>
            <p id={hint} className="mt-1 text-xs text-muted-foreground">
              {EXAMPLES[example] ? `${EXAMPLES[example].about} Change anything below, then Preview. If you confirm, it is saved under Drafts. ` : ""}
              {touched ? "Examples are off now, so your edits are kept." : ""}
            </p>
          </div>
        ) : null}
        <fieldset disabled={saving} onChange={() => setTouched(true)} className="flex min-w-0 flex-col gap-3">
          <label className="block font-medium">
            Name (optional)
            <input className={control} maxLength={200} value={recipe.title} onChange={e => change({ ...recipe, title: e.target.value })} />
          </label>
          <AnalysisFields value={recipe} onChange={v => change({ ...recipe, ...v })} />
        </fieldset>
        <div className="flex gap-2">
          <Button type="submit" size="sm" variant="outline" disabled={stage !== "idle" || !!filterConflict(recipe)}>{stage === "previewing" ? "Previewing…" : "Preview"}</Button>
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
          {recipe.include_daily ? <p className="text-xs text-muted-foreground">{TWO_TIMES}</p> : null}
          <ResultView result={preview.sample} />
          {preview.sample.matched === null || !preview.sample.card ? (
            <p className="text-xs text-warn">No verified sample. Check the reason above. You can still save, but later checks may also return nothing.</p>
          ) : null}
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
  /** A form is open somewhere, so another may not replace it. */
  locked: boolean;
  /** That form belongs to this card. */
  hasForm: boolean;
  onResult: (id: string, snap: Snapshot) => void; onEdit: () => void; onCopy: () => void; onPromote: () => void; onChanged: () => Promise<void>;
}>;

function ScreenerCard({ workflow, recipe, results = [], locked, hasForm, onResult, onEdit, onCopy, onPromote, onChanged }: CardProps) {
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
  const held = busy || hasForm; // these change the version, which the open form could then no longer save
  const history = workflow.history ?? [];
  const { last_run: lastRun, last_status: status } = workflow;
  const summary = lastRun ? history.find(n => Date.parse(n.logical_at) === Date.parse(lastRun))?.summary : undefined;
  // The status can be newer than the last completed check, or come before any, so it is never shown as that check's result.
  const checks = [
    lastRun && `Last scheduled check ${istTime(lastRun)}`, summary,
    recipe.schedule !== "manual" && !workflow.paused && status && status !== summary && `Status: ${status}`,
  ].filter(Boolean).join(" · ");
  const current = results[0];
  const other = past ?? results[1];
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
        {checks ? <p className="text-xs break-words">{checks}</p> : null}
      </div>
      <div className="flex flex-wrap gap-1.5">
        <Button size="xs" variant="outline" disabled={running || busy} onClick={() => void refresh()}>{running ? "Refreshing…" : "Refresh now"}</Button>
        <Button size="xs" variant="outline" disabled={busy || locked} onClick={onEdit}>Edit</Button>
        <Button size="xs" variant="outline" disabled={busy || locked} onClick={onCopy}>Save as copy</Button>
        {recipe.placement === "draft" ? <Button size="xs" variant="outline" disabled={held} onClick={() => action("promote")}>Move to My screeners</Button> : null}
        {workflow.paused || recipe.schedule !== "manual" ? (
          <Button size="xs" variant="outline" disabled={held} onClick={() => action(workflow.paused ? "resume" : "pause")}>{workflow.paused ? "Resume" : "Pause"}</Button>
        ) : null}
        <Button size="xs" variant="ghost" disabled={held} onBlur={() => setConfirming(false)} onClick={() => (confirming ? void action("archive") : setConfirming(true))}>
          {confirming ? "Confirm archive" : "Archive"}
        </Button>
      </div>
      <label className="flex items-center gap-2 text-xs text-muted-foreground">
        <input type="checkbox" checked={auto} onChange={e => { setAuto(e.target.checked); if (e.target.checked) void refresh(); }} />
        Refresh every minute while this page is visible
      </label>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      {/* Neutral names: the one that arrived last may hold older data. Each line gives its source and data time. */}
      {current ? <Shown name={other ? "Result A" : "Result"} snap={current} recipe={recipe} /> : null}
      {other ? <Shown name={current ? "Result B" : "Result"} snap={other} recipe={recipe} onClose={past ? () => setPast(null) : undefined} /> : null}
      {current && other ? <Compare first={current} second={other} /> : null}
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

type Editor = { key: number; initial: ScreenerRecipe; edit?: { workflow_id: string; version: number }; copyOf?: string; link?: string };

type LibraryProps = Readonly<{
  draft?: string | null;
  onDraftClose?: () => void;
  /** While set, `children` replaces the screener lists. An open form stays mounted, hidden. */
  section?: LibrarySection | null;
  onSection?: (section: LibrarySection | null) => void;
  children?: ReactNode;
}>;

export function AnalysisLibrary({ draft = null, onDraftClose, section = null, onSection, children }: LibraryProps) {
  const focus = useSearchParams()?.get("workflow") ?? null;
  // A chosen tab holds until the link changes; otherwise the linked card decides.
  const [choice, setChoice] = useState<{ focus: string | null; tab: Tab | null }>({ focus, tab: draft ? "draft" : null });
  if (choice.focus !== focus) setChoice({ focus, tab: null });
  const setTab = (next: Tab) => setChoice({ focus, tab: next });
  const [results, setResults] = useState<Record<string, Snapshot[]>>({});
  const keep = useCallback((id: string, snap: Snapshot) => setResults(all => ({ ...all, [id]: [snap, ...(all[id] ?? [])].slice(0, 2) })), []);
  const reveal = useCallback((el: HTMLElement | null) => { el?.scrollIntoView?.({ block: "nearest" }); }, []);
  const [workflows, setWorkflows] = useState<Workflow[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [editor, setEditor] = useState<Editor | null>(() => {
    const initial = draft ? parseDraft(draft) : null;
    return draft && initial ? { key: 0, initial, link: draft } : null;
  });
  const linkNow = useRef(draft); // the address when a slow save answers
  useEffect(() => { linkNow.current = draft; }, [draft]);
  const [saved, setSaved] = useState<string | null>(null);
  const latest = useRef(0);
  const keys = useRef(0);
  const [opened, setOpened] = useState(draft);
  // A link never replaces an open form. It waits in the address and opens once that form is saved or closed.
  if (opened !== draft && !editor) {
    setOpened(draft);
    const initial = draft ? parseDraft(draft) : null;
    if (draft && initial) setEditor({ key: 0, initial, link: draft });
  }
  const badLink = !!draft && !parseDraft(draft);
  const waiting = editor && draft && opened !== draft ? parseDraft(draft) : null;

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
    if (section) return;
    const start = setTimeout(() => void load(), 0);
    const timer = setInterval(() => !document.hidden && void load(), REFRESH_MS);
    return () => { clearTimeout(start); clearInterval(timer); };
  }, [load, section]);

  const box = useRef<HTMLDivElement>(null);
  /** Applies the change, then moves focus to the form, which also scrolls to it. */
  const showForm = (update: () => void) => {
    flushSync(update);
    box.current?.focus();
  };
  const open = (next: Omit<Editor, "key">) => showForm(() => {
    setSaved(null);
    setEditor({ ...next, key: ++keys.current });
  });

  /** Clears only this form's own link from the address. A waiting one then opens and takes focus. */
  const close = (e: Editor) => {
    if (e.link && e.link === linkNow.current) onDraftClose?.();
    showForm(() => setEditor(null));
  };
  const onSaved = (e: Editor, placement: Tab, id?: string, sample?: Snapshot) => {
    close(e);
    setTab(placement);
    // Do not scroll to the saved card when another draft has just opened.
    setSaved(box.current ? "" : id ?? "");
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
  // A card being edited or copied keeps its place in the other tab, hidden, so its form keeps what was typed.
  const formAt = editor?.edit?.workflow_id ?? editor?.copyOf;
  const formRow = rows.find(r => r.workflow.id === formAt);
  const listed = rows.filter(r => shown.includes(r) || r === formRow);
  const form = (e: Editor, paused?: boolean) => <ScreenerForm key={e.link ?? e.key} initial={e.initial} edit={e.edit} paused={paused} examples={!e.edit && !e.copyOf && !e.link} box={box} onSaved={(...saved) => onSaved(e, ...saved)} onClose={() => close(e)} />;

  return (
    <div className="flex min-w-0 flex-col gap-3 pb-8">
      <AlertsPageHeader backHref="/alerts" trail={[{ label: "Alerts", href: "/alerts" }, { label: "Screeners" }]} />
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Screeners</h1>
          <p className="text-[13px] text-muted-foreground">Screeners never place orders.</p>
        </div>
        {section ? null : <Button size="sm" disabled={!!editor} onClick={() => { setTab("mine"); open({ initial: BLANK }); }}>New screener</Button>}
      </div>
      <div role="tablist" aria-label="Screener lists" className="flex flex-wrap gap-1">
        {TABS.map(([value, label]) => {
          const on = !section && tab === value;
          return <Button key={value} role="tab" aria-selected={on} size="sm" variant={on ? "outline" : "ghost"} onClick={() => { setTab(value); if (section) onSection?.(null); }}>{label}</Button>;
        })}
        {onSection ? SECTIONS.map(([value, label]) => (
          <Button key={value} role="tab" aria-selected={section === value} size="sm" variant={section === value ? "outline" : "ghost"} onClick={() => onSection(value)}>{label}</Button>
        )) : null}
      </div>
      {section ? children : null}
      <div hidden={!!section} className={section ? "hidden" : "flex min-w-0 flex-col gap-3"}>
      {editor ? (
        <p role="status" ref={waiting ? reveal : undefined} className={`text-[13px] break-words ${waiting ? "font-medium" : "text-muted-foreground"}`}>
          Finish or close {editor.initial.title ? `“${editor.initial.title}”` : "the open form"}{" "}
          {waiting ? `to open the new draft${waiting.title ? ` “${waiting.title}”` : ""}` : `before opening another${formRow ? " or changing its card" : ""}`}.{" "}
          <button type="button" className="underline underline-offset-2" onClick={() => showForm(() => { if (formRow) setTab(formRow.recipe.placement); })}>Go to form</button>
        </p>
      ) : null}
      {badLink ? <p role="alert" className="text-[13px] text-warn">This draft link could not be read. Nothing was saved.</p> : null}
      {loadError ? <p role="alert" className="text-[13px] text-warn">{loadError}</p> : null}
      {saved !== null ? <p role="status" className="text-[13px] text-muted-foreground">Screener saved.</p> : null}
      {focus && workflows && !rows.some(r => r.workflow.id === focus) ? <p role="alert" className="text-[13px] text-warn">The linked screener is not in this list. It may have been archived.</p> : null}
      {/* Also here when its card has gone, so an open form can always be closed. */}
      {editor && !formRow ? form(editor) : null}
      {!workflows && !loadError ? <p className="text-[13px] text-muted-foreground">Loading screeners…</p> : null}
      {workflows && !shown.length ? (
        <p className="text-[13px] text-muted-foreground">
          {tab === "mine" ? "No saved screeners yet. Start with New screener." : "No drafts yet. Open a screener link from the assistant."}
        </p>
      ) : null}
      {analyses.length > rows.length ? (
        <p role="alert" className="text-[13px] text-warn">{analyses.length - rows.length} saved screener(s) could not be read by this page.</p>
      ) : null}
      <ul className="grid min-w-0 grid-cols-1 items-start gap-3 lg:grid-cols-2">
        {listed.map(({ workflow, recipe }) => (
          <li key={workflow.id} hidden={recipe.placement !== tab} ref={workflow.id === focus || workflow.id === saved ? reveal : undefined} aria-current={workflow.id === focus ? "true" : undefined}
            className={`${recipe.placement === tab ? "flex" : "hidden"} min-w-0 flex-col gap-2 ${workflow.id === focus ? "rounded-md ring-2 ring-ring" : ""}`}>
            {recipe.placement === tab && !section ? (
              <ScreenerCard workflow={workflow} recipe={recipe} results={results[workflow.id]} locked={!!editor} hasForm={workflow.id === formAt} onResult={keep} onChanged={load} onPromote={() => setTab("mine")}
                onEdit={() => open({ initial: recipe, edit: { workflow_id: workflow.id, version: workflow.version } })}
                onCopy={() => open({ initial: { ...recipe, title: `${recipe.title} (copy)`.trim().slice(0, 200) }, copyOf: workflow.id })} />
            ) : null}
            {editor && formAt === workflow.id ? form(editor, !!editor.edit && workflow.paused) : null}
          </li>
        ))}
      </ul>
      </div>
    </div>
  );
}
