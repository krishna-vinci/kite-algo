"use client";

import { Download, NotebookPen } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import type { Report, Turn } from "@/features/assistant/lib/api";
import {
  changeNote, errorText, listNotes, noteHref, retrySafe, TAG_MAX, tagList, TAGS_MAX, TITLE_MAX, type NoteItem, type NoteQuery, type Send,
} from "@/features/assistant/lib/notebook";
import { istDate } from "@/features/journal/lib/ranges";
import { gainClass } from "@/lib/format";
import { cn } from "@/lib/utils";

const UNKNOWN = "Unknown";
const SHOWN = 5;
const FACTS = 6;
const SNAPSHOT = "Figures reflect the original snapshot.";
const button = "inline-flex min-h-7 items-center gap-1.5 self-start rounded-md border px-2 text-[13px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring";
/** Notebook controls, tall enough to tap on a phone. */
export const tap = cn(button, "min-h-11 disabled:opacity-50 lg:min-h-7");
export const input = "min-h-11 w-full min-w-0 rounded-md border bg-card px-2.5 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-9";
export const ALL_NOTES: NoteQuery = { q: "", day: "" };

type Cell = string | number | boolean | null | undefined;
type Metric = { label: string; unit: string; values: { name: string; value: number }[]; missing: number };
type Note = {
  title: string; when: string; day: string; source: string; basis: string; answer: string;
  facts: { label: string; value: string }[]; warnings: string[];
  table: { columns: string[]; rows: Cell[][] } | null; metrics: Metric[];
};

/** Only a public market answer. Strategy answers are private and never become a note. */
export const canNote = (turn: Turn) =>
  !turn.strategy_id && !turn.analysis_gap &&
  (turn.skill === "nifty" ? Boolean(turn.report) : Boolean(turn.card) && ["analysis", "breadth", "investigation", "notebook"].includes(turn.skill));

const signed = (value: number, unit: string) =>
  `${value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: "exceptZero" })}${unit}`;

/** Date with its year, since a downloaded note is read later. A plain day has no time to show. */
export function stamp(value: string | null | undefined): string {
  const date = new Date(value ?? "");
  if (!value || Number.isNaN(date.getTime())) return "";
  const day = { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" } as const;
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return date.toLocaleDateString("en-IN", day);
  return `${date.toLocaleString("en-IN", { ...day, hour: "2-digit", minute: "2-digit", hour12: false })} IST`;
}

/** Empty when no stock has a value, so nothing is drawn from absent data. */
function metric(label: string, unit: string, pairs: [Cell, Cell][]): Metric[] {
  const values = pairs.flatMap(([name, value]) => (typeof value === "number" && Number.isFinite(value) ? [{ name: String(name ?? UNKNOWN), value }] : []));
  return values.length ? [{ label, unit, values, missing: pairs.length - values.length }] : [];
}

const LABELS = new Map([["Est. points", "Estimated points"], ["Day %", "Day change"], ["Above low %", "Above 40-session low"], ["Original move %", "Original move"]]);
/** A plain name for the columns worth comparing. Any other column stays in the table only. */
function metricLabel(column: string): string | null {
  const [, minutes] = /^(\d+)m %$/.exec(column) ?? [];
  if (minutes) return minutes === "60" ? "Last hour change" : `Last ${minutes} min change`;
  const [, kind, sessions] = /^(Return %|Points) \((\d+)\)$/.exec(column) ?? [];
  if (kind) return `${kind === "Points" ? "Estimated points" : "Return"}, ${sessions} sessions`;
  return LABELS.get(column) ?? null;
}

function tableMetrics({ columns, rows }: NonNullable<Note["table"]>): Metric[] {
  const name = columns.findIndex((c) => c === "Stock" || c === "Symbol");
  if (name < 0) return [];
  const found = columns.flatMap((column, i) => {
    const label = columns.indexOf(column) === i ? metricLabel(column) : null;
    return label ? metric(label, column.includes("%") ? "%" : " pts", rows.map((row) => [row[name], row[i]])) : [];
  });
  return [...found.filter((m) => m.unit !== "%"), ...found.filter((m) => m.unit === "%")];
}

const WINDOWS = ["30", "40", "50"];
function reportParts(report: Report): Pick<Note, "facts" | "warnings" | "table" | "metrics"> {
  const members = report.members ?? [];
  const observed = stamp(report.observed_at);
  return {
    facts: [
      ...(["advancing", "profitable", "strong", "qualified"] as const).map((name) => {
        const b = report.breadth?.[name];
        const value = b?.count == null ? UNKNOWN : b.known === 0 ? "Not checked for any stock" : `${b.count} of ${b.known ?? "an unknown number"} checked`;
        return { label: name[0].toUpperCase() + name.slice(1), value };
      }),
      ...WINDOWS.flatMap((w) => {
        const a = report.attribution?.[w];
        return a ? [{
          label: `Index move, ${w} sessions`,
          value: `${a.index_move == null ? UNKNOWN : signed(a.index_move, " pts")}, ${a.covered_sessions ?? "an unknown number"} of ${w} sessions covered`,
        }] : [];
      }),
    ],
    warnings: [
      ...(report.pending_close ? ["Some closing prices were still awaited."] : []),
      ...(members.length < 50 ? [members.length ? `Only ${members.length} of 50 members are listed.` : "Member list unavailable."] : []),
      "Stock points and weights are estimates. The comparison covers the listed members only.",
      observed ? `Earnings are as recorded by ${observed}.` : "Earnings may be from a later date.",
    ],
    table: members.length ? {
      columns: ["Symbol", "Sector", "Close", "Day %", "RSI 14", "Weight %", ...WINDOWS.map((w) => `Points (${w})`), "Strong", "Qualified"],
      rows: members.map((m) => [m.symbol, m.sector, m.close, m.change_pct, m.rsi14, m.weight_pct, ...WINDOWS.map((w) => m.points?.[w]), m.strong, m.qualified]),
    } : null,
    metrics: [
      ...WINDOWS.flatMap((w) => metric(`Estimated points, ${w} sessions`, " pts", members.map((m) => [m.symbol, m.points?.[w]]))),
      ...metric("Day change", "%", members.map((m) => [m.symbol, m.change_pct])),
    ],
  };
}

function noteOf(turn: Turn): Note | null {
  if (!canNote(turn)) return null;
  const report = turn.skill === "nifty" ? turn.report : null;
  const card = turn.card;
  const as_of = report?.as_of ?? card?.as_of;
  const when = stamp(as_of);
  const base = {
    when: when ? `As of ${when}${report ? " close" : ""}` : "Data time unknown",
    day: when ? istDate(new Date(as_of!)) : "",
    answer: turn.answer?.trim() || "No answer text.",
    basis: turn.skill === "investigation" && /^(DeepSeek|AI) interpretation/.test(turn.answer) ? "Check the interpretation against the evidence below."
      : (turn.explained_by === "deepseek" || turn.explained_by === "model") ? `Facts selected by ${turn.model ?? "DeepSeek"}`
      : turn.explained_by === "local" ? "Local summary" : "",
  };
  if (report) return { ...base, title: "NIFTY 50 brief", source: "NIFTY 50 report in this chat", ...reportParts(report) };
  if (!card) return null;
  const facts = (card.rows ?? []).map(({ label, value }) => ({ label, value }));
  const table = card.table ?? null;
  // Breadth lists its movers as rows, a symbol with a signed percent.
  const movers = turn.skill === "breadth" ? facts.filter((f) => /^[A-Z0-9][A-Z0-9&.-]*$/.test(f.label) && /^[+-]\d+\.\d+%$/.test(f.value)) : [];
  const period = facts.find((f) => f.label === "Period")?.value;
  return {
    ...base, title: card.title || "Market note", source: card.source || "Source unknown", facts, table, warnings: card.warnings ?? [],
    metrics: table ? tableMetrics(table) : metric(period ? `Change, ${period}` : "Change", "%", movers.map((f) => [f.label, parseFloat(f.value)])),
  };
}

/** One line of untrusted text as literal Markdown. Web and mail addresses are kept readable but cannot become links. */
export const inline = (value: Cell) =>
  String(value ?? UNKNOWN)
    .replace(/[\u202a-\u202e\u2066-\u2069]/g, "")
    .replace(/\s+/g, " ").trim()
    .replace(/\S+/g, (word) => (/:\/\/|www\.|\S@\S/i.test(word) ? word.replace(/:(?=\/\/)|[.@]/g, "[$&]") : word))
    .replace(/[\\`*_[\]<>~&$#{}]/g, "\\$&")
    .replace(/\|/g, "&#124;")
    .replace(/^([-+])(?=[\s-]|$)/, "\\$1")
    .replace(/^(\d+)([.)])(?=\s|$)/, "$1\\$2");
/** Each line is its own paragraph, so no line can turn the one before it into a heading or table. */
export const prose = (text: string) => text.split(/[\r\n\u2028\u2029]+/).map(inline).filter(Boolean).join("\n\n");
const cell = (value: Cell) => inline(typeof value === "boolean" ? (value ? "Yes" : "No") : value === "" ? UNKNOWN : value);
export const grid = (columns: string[], rows: Cell[][]) =>
  [columns.map(cell), columns.map(() => "---"), ...rows.map((row) => columns.map((_, i) => cell(row[i])))].map((r) => `| ${r.join(" | ")} |`).join("\n");

function markdownOf(note: Note, view: string): string {
  return [
    `# ${inline(note.title)}`,
    inline(note.when),
    `Source ${inline(note.source)}`,
    "## Answer",
    note.basis && `_${inline(note.basis)}_`,
    prose(note.answer),
    ...(view.trim() ? ["## My view", "_Personal opinion, not source data_", prose(view)] : []),
    ...(note.facts.length ? ["## Evidence", grid(["Fact", "Value"], note.facts.map((f) => [f.label, f.value]))] : []),
    ...(note.table?.rows.length ? ["## Stocks", grid(note.table.columns, note.table.rows)] : []),
    "## Coverage and caveats",
    [...note.warnings, SNAPSHOT].map((w) => `- ${inline(w)}`).join("\n"),
  ].filter(Boolean).join("\n\n") + "\n";
}

/** The whole note as Markdown, or an empty string when the turn cannot become one. */
export function noteMarkdown(turn: Turn, view: string): string {
  const note = noteOf(turn);
  return note ? markdownOf(note, view) : "";
}

export function download(title: string, day: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${`${title} ${day}`.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "note"}.md`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** The largest moves each way for one measure at a time. */
function Movers({ metrics }: Readonly<{ metrics: Metric[] }>) {
  const [chosen, setChosen] = useState(0);
  const { label, unit, values, missing } = metrics[chosen] ?? metrics[0];
  const up = values.filter((v) => v.value > 0).sort((a, b) => b.value - a.value);
  const down = values.filter((v) => v.value < 0).sort((a, b) => a.value - b.value);
  const flat = values.length - up.length - down.length;
  const peak = Math.max(...values.map((v) => Math.abs(v.value)));
  return (
    <div className="flex flex-col gap-2">
      {metrics.length > 1 ? (
        <select aria-label="Compare stocks by" value={chosen} onChange={(e) => setChosen(Number(e.target.value))} className="h-7 max-w-full self-start rounded-md border bg-card px-1.5 text-[13px]">
          {metrics.map((m, i) => <option key={m.label} value={i}>{m.label}</option>)}
        </select>
      ) : <p className="font-medium">{label}</p>}
      {([["Up", up], ["Down", down]] as const).map(([side, all]) => (
        <div key={side}>
          <p className="text-xs text-muted-foreground">{side} · {all.length > SHOWN ? `top ${SHOWN} of ${all.length}` : all.length || "none"}</p>
          {all.length ? (
            <ul aria-label={`${side}, ${label}`}>
              {all.slice(0, SHOWN).map(({ name, value }, i) => (
                <li key={i} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-2 py-0.5">
                  <span className="wrap-anywhere">{name}</span>
                  <span aria-hidden className={gainClass(value)}>
                    <span className="block h-2 rounded-sm bg-current" style={{ width: `${Math.max(2, (Math.abs(value) / peak) * 100)}%` }} />
                  </span>
                  <span className={`text-right tabular-nums ${gainClass(value)}`}>{signed(value, unit)}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ))}
      <p className={`text-xs ${missing ? "text-warn" : "text-muted-foreground"}`}>
        Known for {values.length} of {values.length + missing} listed stocks.{flat ? ` ${flat} at zero.` : ""}{missing ? ` ${missing} missing, not counted as zero.` : ""}
      </p>
    </div>
  );
}

const h = "text-xs font-medium text-dim";

/** The answer with its chart, evidence and caveats, all read from the saved turn. */
function Snapshot({ note }: Readonly<{ note: Note }>) {
  const { facts, warnings, metrics, table } = note;
  return (
    <>
      <div>
        <h3 className="font-medium wrap-anywhere">{note.title}</h3>
        <p className="text-xs text-muted-foreground wrap-anywhere">{note.when} · {note.source}</p>
      </div>
      <div>
        <h4 className={h}>Answer</h4>
        <p className="whitespace-pre-line wrap-anywhere">{note.answer}</p>
        {note.basis ? <p className="text-xs text-dim">{note.basis}</p> : null}
      </div>
      {metrics.length ? <div><h4 className={`${h} mb-1`}>Stocks</h4><Movers metrics={metrics} /></div>
        : table?.rows.length ? <p className="text-xs text-warn">No chart. No listed stock has a known move.</p> : null}
      {facts.length ? (
        <div>
          <h4 className={h}>Evidence</h4>
          <dl className="divide-y">
            {facts.slice(0, FACTS).map((f, i) => (
              <div key={i} className="flex flex-wrap justify-between gap-x-3 gap-y-0.5 py-1.5">
                <dt className="min-w-0 text-muted-foreground wrap-anywhere">{f.label}</dt>
                <dd className="min-w-0 wrap-anywhere tabular-nums">{f.value}</dd>
              </div>
            ))}
          </dl>
          {facts.length > FACTS ? <p className="text-xs text-muted-foreground">{FACTS} of {facts.length} facts shown. The download has all of them.</p> : null}
        </div>
      ) : null}
      <div>
        <h4 className={h}>Coverage and caveats</h4>
        <ul className="text-xs wrap-anywhere">
          {warnings.map((w, i) => <li key={i} className="text-warn">{w}</li>)}
          <li className="text-muted-foreground">{SNAPSHOT}</li>
        </ul>
      </div>
    </>
  );
}

/** One answer kept in a notebook note, closed until asked for. */
export function SavedAnswer({ turn }: Readonly<{ turn: Turn }>) {
  const note = useMemo(() => noteOf(turn), [turn]);
  return (
    <details className="border-t first:border-t-0">
      <summary className="cursor-pointer py-2.5 wrap-anywhere">{note ? `${note.title}, ${note.when}` : turn.text || "Saved answer"}</summary>
      <div className="flex min-w-0 flex-col gap-3 pb-3">
        {note ? <Snapshot note={note} /> : <p className="whitespace-pre-line wrap-anywhere">{turn.answer || "No answer text."}</p>}
      </div>
    </details>
  );
}

/** Searches saved notes, 30 at a time. `query` must keep its identity between renders because a new one reloads. */
export function NoteFinder({ query, onQuery, onPick, mark }: Readonly<{
  query: NoteQuery; onQuery: (query: NoteQuery) => void; onPick: (item: NoteItem) => void; mark?: (id: string) => string | null;
}>) {
  const id = useId();
  const [field, setField] = useState(query);
  const [page, setPage] = useState<{ items: NoteItem[]; more: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);

  const load = useCallback(async (offset: number) => {
    const mine = ++seq.current;
    try {
      const next = await listNotes(query, offset);
      if (mine !== seq.current) return;
      setPage((old) => (offset && old
        ? { more: next.more, items: [...old.items, ...next.items.filter((n) => !old.items.some((o) => o.id === n.id))] }
        : next));
      setError(null);
    } catch (e) {
      if (mine === seq.current) setError(`Could not load notes. ${errorText(e)}`);
    } finally {
      if (mine === seq.current) setBusy(false);
    }
  }, [query]);

  useEffect(() => {
    void load(0);
    return () => { seq.current += 1; };
  }, [load]);

  function search(next: NoteQuery) {
    setField(next);
    setPage(null);
    setError(null);
    onQuery({ ...next });
  }
  function again(offset: number) {
    setBusy(true);
    setError(null);
    void load(offset);
  }

  return (
    <div className="flex min-w-0 flex-col gap-2 text-[13px]">
      <form role="search" onSubmit={(e) => { e.preventDefault(); search(field); }} className="flex flex-wrap items-end gap-2">
        <div className="min-w-0 grow basis-52">
          <label htmlFor={`${id}-q`} className={h}>Search notes</label>
          <input id={`${id}-q`} type="search" value={field.q} maxLength={120} placeholder="Text, tag, company or strategy" onChange={(e) => setField({ ...field, q: e.target.value })} className={input} />
        </div>
        <div className="min-w-0">
          <label htmlFor={`${id}-day`} className={h}>Date</label>
          <input id={`${id}-day`} type="date" value={field.day} onChange={(e) => setField({ ...field, day: e.target.value })} className={input} />
        </div>
        <button type="submit" className={cn(tap, "self-end lg:min-h-9")}>Search</button>
        {query.q || query.day ? <button type="button" onClick={() => search(ALL_NOTES)} className={cn(tap, "self-end lg:min-h-9")}>Clear</button> : null}
      </form>
      {error ? (
        <p role="alert" className="text-warn">
          {error} <button type="button" disabled={busy} onClick={() => again(page?.items.length ?? 0)} className="min-h-11 underline underline-offset-2 lg:min-h-7">Try again</button>
        </p>
      ) : null}
      {!page && !error ? <p role="status" className="text-muted-foreground">Loading notes…</p> : null}
      {page && !page.items.length ? <p role="status" className="text-muted-foreground">{query.q || query.day ? "No matching notes." : "No notes yet."}</p> : null}
      {page?.items.length ? (
        <ul aria-label="Notes" className="divide-y rounded-md border">
          {page.items.map((n) => {
            const flag = mark?.(n.id);
            return (
              <li key={n.id}>
                <button type="button" disabled={!!n.period && !mark} onClick={() => onPick(n)} className="flex min-h-11 w-full flex-col justify-center px-3 py-2 text-left outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring">
                  <span className="font-medium wrap-anywhere">{n.title}</span>
                  <span className="text-xs text-muted-foreground wrap-anywhere">{[stamp(n.day) || "Date unknown", ...n.tags, ...(n.period && !mark ? ["Review · read only"] : [])].join(" · ")}</span>
                  {flag ? <span className="text-xs text-warn">{flag}</span> : null}
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
      {page?.more && !error ? <button type="button" disabled={busy} onClick={() => again(page.items.length)} className={tap}>{busy ? "Loading…" : "Show more"}</button> : null}
    </div>
  );
}

type Saved = { id: string; title: string; view: string };

function SaveToResearch({ turn, title, view, send, saved, onSaved }: Readonly<{
  turn: Turn; title: string; view: string; send: Send; saved: Saved | null; onSaved: (saved: Saved) => void;
}>) {
  const [adding, setAdding] = useState(false);
  const [query, setQuery] = useState(ALL_NOTES);
  const [target, setTarget] = useState<NoteItem | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const tags = tagList(turn.scope).filter((t) => t.length <= TAG_MAX).slice(0, TAGS_MAX);
  const { message_id } = turn;

  async function run(work: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (e) {
      setError(`Not saved. ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  }
  const create = () => run(async () => {
    const note = await send("notebook", { title: title.slice(0, TITLE_MAX), day: istDate(new Date()), body: view.trim(), tags, message_id });
    onSaved({ id: note.id, title: note.title, view });
  });
  const add = (item: NoteItem) => run(async () => {
    const text = view.trim();
    const { note, saved: done } = await changeNote(
      send, item, { message_id, ...(text ? { append: text } : {}) },
      (n) => n.snapshots.some((s) => s.message_id === message_id) && n.body.includes(text),
    );
    if (!done) {
      setTarget({ ...item, title: note.title, version: note.version });
      setError("Not added. That note changed elsewhere. Try again to add to its latest version.");
      return;
    }
    onSaved({ id: note.id, title: note.title, view });
    setAdding(false);
    setTarget(null);
  });

  return (
    <div className="flex min-w-0 flex-col gap-2">
      <p className="text-xs text-muted-foreground">
        Saving keeps this answer, its evidence and your view in Research. Clearing or deleting the chat does not remove them. A new note gets today&apos;s date{tags.length ? ` and the tag ${tags.join(", ")}` : ""}.
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={busy || saved?.view === view} onClick={() => void create()} className={tap}>Save to Research</button>
        <button type="button" disabled={busy} aria-expanded={adding} onClick={() => { setAdding(!adding); setTarget(null); setError(null); }} className={tap}>Add to existing note</button>
      </div>
      {adding && !target ? <NoteFinder query={query} onQuery={setQuery} onPick={setTarget} /> : null}
      {adding && target ? (
        <div className="flex flex-col gap-2 rounded-md border p-3">
          <p className="wrap-anywhere">Add this answer{view.trim() ? " and your view" : ""} to <span className="font-medium">{target.title}</span>, {stamp(target.day) || "date unknown"}.</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={busy} onClick={() => void add(target)} className={tap}>Add to this note</button>
            <button type="button" disabled={busy} onClick={() => { setTarget(null); setError(null); }} className={tap}>Choose another</button>
          </div>
        </div>
      ) : null}
      {error ? <p role="alert" className="text-warn wrap-anywhere">{error}</p> : null}
      {saved ? (
        <p role="status" className="wrap-anywhere">
          Saved in {saved.title}. <Link href={noteHref(saved.id)} className="inline-flex min-h-11 items-center underline underline-offset-2 lg:min-h-7">Open in Research</Link>
        </p>
      ) : null}
    </div>
  );
}

function NoteBody({ turn, view, onView, ...keep }: Readonly<{
  turn: Turn; view: string; onView: (view: string) => void; send: Send; saved: Saved | null; onSaved: (saved: Saved) => void;
}>) {
  const id = useId();
  const note = useMemo(() => noteOf(turn), [turn]);
  if (!note) return null;
  return (
    <>
      <Snapshot note={note} />
      <div className="flex flex-col gap-1">
        <label htmlFor={id} className={h}>My view</label>
        <textarea
          id={id}
          value={view}
          rows={3}
          maxLength={4000}
          aria-describedby={`${id}-draft`}
          onChange={(e) => onView(e.target.value)}
          className="w-full resize-y rounded-md border bg-card px-2.5 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <p id={`${id}-draft`} className="text-xs text-muted-foreground">
          {keep.saved?.view === view ? "Saved in Research." : "Unsaved draft. Save or download it before leaving the chat."}
        </p>
      </div>
      <SaveToResearch turn={turn} title={note.title} view={view} {...keep} />
      <button type="button" onClick={() => download(note.title, note.day, markdownOf(note, view))} className={tap}>
        <Download className="size-3.5" aria-hidden />
        Download Markdown
      </button>
    </>
  );
}

/** An opt-in note from one answer. Closed, it does no work and keeps only the user's own words. */
export function ResearchNote({ turn }: Readonly<{ turn: Turn }>) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState("");
  // Kept here so closing the note during a save cannot lose the result or save twice.
  const [send] = useState(retrySafe);
  const [saved, setSaved] = useState<Saved | null>(null);
  return (
    <>
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className={button}>
        <NotebookPen className="size-3.5" aria-hidden />
        {open ? "Close note" : "Make note"}
      </button>
      {open ? (
        <section aria-label="Research note" aria-live="off" className="flex min-w-0 flex-col gap-3 rounded-md border bg-card p-3 text-[13px]">
          <NoteBody turn={turn} view={view} onView={setView} send={send} saved={saved} onSaved={setSaved} />
        </section>
      ) : null}
    </>
  );
}
