"use client";

import { ArrowLeft, Download } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useState, type ReactNode } from "react";

import { NotebookTemplates } from "@/features/assistant/components/notebook-templates";
import { ALL_NOTES, download, grid, inline, input, NoteFinder, noteMarkdown, prose, SavedAnswer, stamp, tap } from "@/features/assistant/components/research-note";
import { askJournal, type JournalAnswer } from "@/features/assistant/lib/api";
import {
  BODY_MAX, changeNote, errorText, getNote, noteHref, parseRange, retrySafe, TAG_MAX, tagList, TAGS_MAX, TITLE_MAX,
  type Note, type NoteChange, type OutcomeInput, type Period, type Prediction,
} from "@/features/assistant/lib/notebook";
import { istDate } from "@/features/journal/lib/ranges";
import { cn } from "@/lib/utils";

const label = "text-xs font-medium text-dim";
const link = "inline-flex min-h-11 items-center underline underline-offset-2 lg:min-h-7";
const PERIODS: Record<Period, string> = { day: "Day", week: "Week", month: "Month", year: "Year" };
const today = () => istDate(new Date());

type Draft = { title: string; body: string; tags: string };
const contentOf = (n: Note): Draft => ({ title: n.title, body: n.body, tags: n.tags.join(", ") });
const same = (a: Draft, b: Draft) =>
  a.title.trim() === b.title.trim() && a.body.trim() === b.body.trim() && tagList(a.tags).join("\n") === tagList(b.tags).join("\n");

/** Unsaved edits stay in this page's memory until saved or discarded, so moving around the app cannot lose them. */
const drafts = new Map<string, { base: Note; draft: Draft }>();
const warn = (e: BeforeUnloadEvent) => e.preventDefault();
function keep(id: string, value: { base: Note; draft: Draft } | null) {
  if (value) drafts.set(id, value);
  else drafts.delete(id);
  if (drafts.size) window.addEventListener("beforeunload", warn);
  else window.removeEventListener("beforeunload", warn);
}

const score = (met: boolean | null) => (met == null ? "Not scored yet" : met ? "Met" : "Not met");

const STALE = "Review out of date. Sources or automatic scores changed.";
const isStale = (note: Note) => Boolean(note.period) && note.review_stale === true;
const RANGE_TITLE = "NIFTY 50 closing range";
const percent = (v: number) => `${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}%`;

/** The locked range check as plain lines, shared by the page and the export. */
function predictionLines(p: Prediction, setAt: string): string[] {
  const before = stamp(p.previous_day);
  return [
    `Close stays within ${percent(p.range_pct)} either way of the previous trading close`,
    `Status ${["pending", "met", "missed"].includes(p.status) ? p.status : "unknown"}`,
    `Set ${stamp(setAt) || "at an unknown time"}, for that day's close`,
    typeof p.move_pct === "number" ? `Move ${percent(p.move_pct)}` : p.status === "pending" ? "Move not known yet" : "Move unknown",
    before ? `Previous trading day ${before}` : "Previous trading day unknown",
    ...(p.reason ? [p.reason] : []),
  ];
}

/** The whole note as literal Markdown, including every saved answer that may be exported. */
export function notebookMarkdown(note: Note): string {
  const answers = note.snapshots.map((turn) => noteMarkdown(turn, "").trim().replace(/^#/gm, "###") || "One saved answer cannot be exported.");
  return [
    `# ${inline(note.title)}`,
    stamp(note.day) || "Date unknown",
    isStale(note) && `_${STALE}_`,
    note.tags.length && `Tags ${note.tags.map(inline).join(", ")}`,
    note.template && `Template ${inline(note.template.title)}, version ${note.template.version}`,
    prose(note.body),
    ...(note.prediction ? [`## ${RANGE_TITLE}`, predictionLines(note.prediction, note.created_at).map((l) => `- ${inline(l)}`).join("\n")] : []),
    ...(note.links.length ? ["## Sources", note.links.map((l) => `- ${inline(l.title)}, version ${l.version}${l.stale ? ", changed since" : ""}`).join("\n")] : []),
    ...(note.outcomes.length ? ["## Journal outcomes", "_Scored by me_", grid(
      ["Trade", "Mode", "Strategy", "Setup version", "Measure", "Score", "Comment", "Recorded"],
      note.outcomes.map((o) => [o.trade_id, o.mode, o.strategy, o.setup_version, o.definition, score(o.met), o.comment || "None", stamp(o.created_at)]),
    )] : []),
    ...(answers.length ? ["## Saved answers", ...answers] : []),
  ].filter(Boolean).join("\n\n") + "\n";
}

function Section({ title, open, children }: Readonly<{ title: string; open?: boolean; children: ReactNode }>) {
  return (
    <details open={open} className="rounded-md border px-3">
      <summary className="cursor-pointer py-3 font-medium lg:py-2">{title}</summary>
      <div className="flex min-w-0 flex-col gap-2 pb-3">{children}</div>
    </details>
  );
}

/** The user names the measure and the score. Nothing here is worked out from the trade. */
function OutcomeForm({ disabled, onSave }: Readonly<{ disabled: boolean; onSave: (outcome: OutcomeInput) => Promise<boolean> }>) {
  const id = useId();
  const empty = { mode: "paper" as OutcomeInput["mode"], trade_id: "", definition: "", met: "", comment: "" };
  const [form, setForm] = useState(empty);
  const [day, setDay] = useState(today);
  const [trades, setTrades] = useState<JournalAnswer["trades"] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trade_id = form.trade_id.trim();
  const definition = form.definition.trim();

  async function find() {
    setBusy(true);
    setError(null);
    try {
      setTrades((await askJournal({ mode: form.mode, period: "day", date: day })).trades ?? []);
    } catch (e) {
      setTrades(null);
      setError(`Could not find trades. ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  }
  async function submit() {
    if (busy || disabled || !trade_id || !definition) return;
    const met = form.met === "" ? null : form.met === "yes";
    if (await onSave({ mode: form.mode, trade_id, definition, met, comment: form.comment.trim() })) {
      setForm({ ...empty, mode: form.mode });
      setTrades(null);
    }
  }

  return (
    <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="flex flex-col gap-2">
      <p className="text-xs text-muted-foreground">Name something you can measure and score it yourself. Kite does not check the score.</p>
      <div className="flex flex-wrap items-end gap-2">
        <div>
          <label htmlFor={`${id}-mode`} className={label}>Journal</label>
          <select id={`${id}-mode`} value={form.mode} disabled={busy} onChange={(e) => { setForm({ ...form, mode: e.target.value as OutcomeInput["mode"], trade_id: "" }); setTrades(null); }} className={input}>
            <option value="paper">Paper</option>
            <option value="live">Live</option>
          </select>
        </div>
        <div>
          <label htmlFor={`${id}-day`} className={label}>Trade date</label>
          <input id={`${id}-day`} type="date" value={day} disabled={busy} onChange={(e) => { setDay(e.target.value); setTrades(null); }} className={input} />
        </div>
        <button type="button" disabled={busy || !day} onClick={() => void find()} className={cn(tap, "self-end lg:min-h-9")}>{busy ? "Finding…" : "Find trades"}</button>
      </div>
      {error ? <p role="alert" className="text-warn wrap-anywhere">{error}</p> : null}
      {trades && !trades.length ? <p role="status" className="text-muted-foreground">No trades found for that date.</p> : null}
      {trades?.length ? (
        <div>
          <label htmlFor={`${id}-pick`} className={label}>Trade</label>
          <select id={`${id}-pick`} value={trades.some((t) => t.id === form.trade_id) ? form.trade_id : ""} onChange={(e) => setForm({ ...form, trade_id: e.target.value })} className={input}>
            <option value="">Choose a trade</option>
            {trades.map((t) => <option key={t.id} value={t.id}>{t.label}, {t.date}</option>)}
          </select>
        </div>
      ) : null}
      <div>
        <label htmlFor={`${id}-trade`} className={label}>Trade ID</label>
        <input id={`${id}-trade`} value={form.trade_id} maxLength={64} required onChange={(e) => setForm({ ...form, trade_id: e.target.value })} className={input} />
      </div>
      <div>
        <p className="text-xs text-muted-foreground">To score a closed trade, include a number in your rule. A later score for the same trade updates the review.</p>
        <label htmlFor={`${id}-definition`} className={label}>What you measured</label>
        <input id={`${id}-definition`} value={form.definition} maxLength={240} required placeholder="Closed above entry within 5 sessions" onChange={(e) => setForm({ ...form, definition: e.target.value })} className={input} />
      </div>
      <div>
        <label htmlFor={`${id}-met`} className={label}>Your score</label>
        <select id={`${id}-met`} value={form.met} onChange={(e) => setForm({ ...form, met: e.target.value })} className={input}>
          <option value="">Not scored yet</option>
          <option value="yes">Met</option>
          <option value="no">Not met</option>
        </select>
      </div>
      <div>
        <label htmlFor={`${id}-comment`} className={label}>Comment (optional)</label>
        <textarea id={`${id}-comment`} value={form.comment} rows={2} maxLength={1000} onChange={(e) => setForm({ ...form, comment: e.target.value })} className={input} />
      </div>
      <button type="submit" disabled={busy || disabled || !trade_id || !definition} className={tap}>Link outcome</button>
    </form>
  );
}

function NoteView({ id, memory, onOpen }: Readonly<{ id: string; memory: boolean; onOpen: (id: string) => void }>) {
  const field = useId();
  const [send] = useState(retrySafe);
  const [attempt, setAttempt] = useState(0);
  const [note, setNote] = useState<Note | null>(null);
  const [draft, setDraft] = useState<Draft>({ title: "", body: "", tags: "" });
  /** The newer version when ours cannot be saved over it without asking. */
  const [latest, setLatest] = useState<Note | null>(null);
  const [busy, setBusy] = useState(false);
  const [discard, setDiscard] = useState(false);
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);

  const settle = useCallback((next: Note) => {
    keep(next.id, null);
    setNote(next);
    setDraft(contentOf(next));
    setLatest(null);
    setDiscard(false);
  }, []);

  useEffect(() => {
    let live = true;
    getNote(id).then((next) => {
      if (!live) return;
      const kept = drafts.get(id);
      if (!kept || same(kept.draft, contentOf(next))) return settle(next);
      const moved = next.version !== kept.base.version;
      setNote(moved ? kept.base : next);
      setLatest(moved ? next : null);
      setDraft(kept.draft);
    }).catch((e: unknown) => {
      if (live) setMessage({ text: `Could not load this note. ${errorText(e)}`, bad: true });
    });
    return () => { live = false; };
  }, [id, attempt, settle]);

  const back = (
    <Link href="/assistant?tab=research" className="inline-flex min-h-11 items-center gap-1.5 self-start text-muted-foreground hover:text-foreground lg:min-h-7">
      <ArrowLeft className="size-3.5" aria-hidden />
      All notes
    </Link>
  );
  if (!note) {
    return (
      <div className="flex flex-col items-start gap-2 text-[13px]">
        {back}
        {message ? (
          <>
            <p role="alert" className="text-warn wrap-anywhere">{message.text}</p>
            <button type="button" onClick={() => { setMessage(null); setAttempt(attempt + 1); }} className={tap}>Try again</button>
          </>
        ) : <p role="status" className="text-muted-foreground">Loading note…</p>}
      </div>
    );
  }

  const current = note;
  const dirty = !same(draft, contentOf(current));
  const tags = tagList(draft.tags);
  const badTags = tags.length > TAGS_MAX || tags.some((t) => t.length > TAG_MAX);
  const blocked = busy || Boolean(latest);
  const review = current.period;
  // The newer version has the latest result even while its text is waiting for a choice.
  const prediction = (latest ?? current).prediction;

  function edit(patch: Partial<Draft>) {
    const next = { ...draft, ...patch };
    setDraft(next);
    setMessage(null);
    setDiscard(false);
    keep(id, same(next, contentOf(current)) ? null : { base: current, draft: next });
  }

  /** Applies one change. Edits on screen survive unless they were the thing saved. */
  async function change(body: NoteChange, landed: (n: Note) => boolean, done: string, saving = false): Promise<boolean> {
    if (blocked) return false;
    setBusy(true);
    setMessage(null);
    try {
      const { note: next, saved } = await changeNote(send, current, body, landed);
      if (!dirty || (saving && saved)) settle(next);
      else if (same(contentOf(next), contentOf(current))) {
        setNote(next);
        keep(id, { base: next, draft });
      } else {
        setLatest(next);
        if (!saved) return false;
      }
      setMessage(saved ? { text: done } : { text: "Not saved. This note changed elsewhere. Check it and try again.", bad: true });
      return saved;
    } catch (e) {
      setMessage({ text: `Not saved. ${errorText(e)}`, bad: true });
      return false;
    } finally {
      setBusy(false);
    }
  }
  const save = () => change(
    { title: draft.title.trim(), body: draft.body, tags }, (n) => same(contentOf(n), draft), "Saved.", true,
  );
  const addOutcome = (outcome: OutcomeInput) => change(
    { outcome },
    (n) => n.outcomes.length > current.outcomes.length && n.outcomes.some((o) => (Object.keys(outcome) as (keyof OutcomeInput)[]).every((k) => o[k] === outcome[k])),
    "Outcome linked.",
  );
  async function refresh() {
    setBusy(true);
    setMessage(null);
    try {
      const next = await send("notebook/review", { day: current.day, period: review });
      if (next.id === id) {
        settle(next);
        setMessage({ text: "Review updated." });
      } else onOpen(next.id);
    } catch (e) {
      setMessage({ text: `Not updated. ${errorText(e)}`, bad: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <article aria-label="Note" className="flex min-w-0 flex-col gap-3 text-[13px]">
      {back}
      {prediction ? (
        <section aria-label={RANGE_TITLE} className="rounded-md border p-3 wrap-anywhere">
          <h3 className="font-medium">{RANGE_TITLE}</h3>
          {predictionLines(prediction, current.created_at).map((line, i) => <p key={i}>{line}</p>)}
        </section>
      ) : null}
      <form onSubmit={(e) => { e.preventDefault(); if (dirty && draft.title.trim() && !badTags) void save(); }} className="flex min-w-0 flex-col gap-3">
        <div>
          <label htmlFor={`${field}-title`} className={label}>Title</label>
          <input id={`${field}-title`} value={draft.title} maxLength={TITLE_MAX} readOnly={busy || !!review} onChange={(e) => edit({ title: e.target.value })} className={cn(input, "font-medium")} />
          <p className="mt-1 text-xs text-muted-foreground wrap-anywhere">
            {[stamp(current.day) || "Date unknown", review && `${PERIODS[review]} review`, current.template && `From ${current.template.title}, version ${current.template.version}`].filter(Boolean).join(" · ")}
          </p>
          {isStale(current) ? <p role="status" className="text-xs text-warn">{STALE} Choose Update review below.</p> : null}
        </div>
        <div>
          <label htmlFor={`${field}-body`} className={label}>Note</label>
          <textarea id={`${field}-body`} value={draft.body} maxLength={BODY_MAX} readOnly={busy || !!review} onChange={(e) => edit({ body: e.target.value })} className={cn(input, "field-sizing-content max-h-[60vh] min-h-48 resize-y lg:min-h-48")} />
        </div>
        <div>
          <label htmlFor={`${field}-tags`} className={label}>Tags, separated by commas</label>
          <input id={`${field}-tags`} value={draft.tags} readOnly={busy || !!review} aria-invalid={badTags} onChange={(e) => edit({ tags: e.target.value })} className={input} />
          {badTags ? <p role="alert" className="text-xs text-warn">Use up to {TAGS_MAX} tags of {TAG_MAX} characters each.</p> : null}
        </div>
        {latest ? (
          <div role="alert" className="flex flex-col gap-2 rounded-md border p-3">
            <p className="text-warn">This note changed elsewhere. Your edits are still here and not saved.</p>
            <details>
              <summary className="cursor-pointer py-1.5">See the newer version</summary>
              <p className="font-medium wrap-anywhere">{latest.title}</p>
              <p className="max-h-60 overflow-y-auto whitespace-pre-wrap wrap-anywhere">{latest.body || "Empty"}</p>
              <p className="text-xs text-muted-foreground wrap-anywhere">{latest.tags.join(", ") || "No tags"}</p>
            </details>
            <p className="text-xs text-muted-foreground">If you keep your edits, your next save replaces the newer text.</p>
            <div className="flex flex-wrap gap-2">
              <button type="button" onClick={() => { keep(id, { base: latest, draft }); setNote(latest); setLatest(null); setMessage(null); }} className={tap}>Keep my edits</button>
              <button type="button" onClick={() => { settle(latest); setMessage(null); }} className={tap}>Use newer version</button>
            </div>
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
          {!review && <button type="submit" disabled={blocked || !dirty || !draft.title.trim() || badTags} className={tap}>{busy ? "Working…" : "Save"}</button>}
          {dirty && !latest ? (
            <button type="button" disabled={busy} onBlur={() => setDiscard(false)} onClick={() => { if (discard) { settle(current); setMessage(null); } else setDiscard(true); }} className={tap}>
              {discard ? "Confirm discard" : "Discard edits"}
            </button>
          ) : null}
          <button type="button" onClick={() => download(draft.title, current.day, notebookMarkdown({ ...current, title: draft.title, body: draft.body, tags, prediction }))} className={tap}>
            <Download className="size-3.5" aria-hidden />
            Export Markdown
          </button>
          <span className={cn("text-xs", dirty ? "text-warn" : "text-muted-foreground")}>{dirty ? "Unsaved edits" : `Updated ${stamp(current.updated_at) || "at an unknown time"}`}</span>
        </div>
      </form>
      {message ? <p role={message.bad ? "alert" : "status"} className={cn("wrap-anywhere", message.bad && "text-warn")}>{message.text}</p> : null}

      {review || current.links.length ? (
        <Section title={`Sources (${current.links.length})`} open>
          {current.links.length ? (
            <ul className="divide-y">
              {current.links.map((l) => (
                <li key={l.id} className="flex flex-wrap items-center justify-between gap-x-3">
                  <Link href={noteHref(l.id)} className={cn(link, "min-w-0 wrap-anywhere")}>{l.title}</Link>
                  <span className={cn("text-xs", l.stale ? "text-warn" : "text-muted-foreground")}>{l.stale ? `Changed since version ${l.version}` : `Version ${l.version}`}</span>
                </li>
              ))}
            </ul>
          ) : <p className="text-muted-foreground">No source notes in this period.</p>}
          {review ? <button type="button" disabled={blocked || dirty} onClick={() => void refresh()} className={tap}>Update review</button> : null}
          {review && dirty ? <p className="text-xs text-muted-foreground">Save or discard your edits before updating.</p> : null}
        </Section>
      ) : null}
      {current.snapshots.length ? (
        <Section title={`Saved answers (${current.snapshots.length})`}>
          <div>{current.snapshots.map((turn) => <SavedAnswer key={turn.message_id} turn={turn} />)}</div>
        </Section>
      ) : null}
      {!review && <Section title={`Journal outcomes (${current.outcomes.length})`}>
        {current.outcomes.length ? (
          <ul className="divide-y">
            {current.outcomes.map((o, i) => (
              <li key={i} className="py-2 wrap-anywhere">
                <p>{o.definition}</p>
                <p>{o.met == null ? "You have not scored this yet." : `You scored this as ${score(o.met).toLowerCase()}.`}</p>
                {o.comment ? <p className="whitespace-pre-line text-muted-foreground">{o.comment}</p> : null}
                <p className="text-xs text-muted-foreground">
                  {[o.mode === "live" ? "Live" : "Paper", o.strategy || "Strategy unknown", o.setup_version ? `Setup ${o.setup_version}` : "Setup version unknown", stamp(o.created_at)].filter(Boolean).join(" · ")}
                </p>
                <Link href={`/assistant?${new URLSearchParams({ tab: "tools", mode: o.mode, trade_id: o.trade_id })}`} className={link}>Open trade in Ask Journal</Link>
              </li>
            ))}
          </ul>
        ) : null}
        <OutcomeForm disabled={blocked} onSave={addOutcome} />
      </Section>}
      {memory ? <p className="text-muted-foreground">Learned something worth keeping? <Link href="/assistant?tab=memory" className={link}>Add an approved lesson in Memory</Link></p> : null}
    </article>
  );
}

type Panel = "note" | "review" | "templates";

function Create({ templates, onOpen }: Readonly<{ templates: boolean; onOpen: (id: string) => void }>) {
  const id = useId();
  const [send] = useState(retrySafe);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [title, setTitle] = useState("");
  const [day, setDay] = useState(today);
  const [period, setPeriod] = useState<Period>("week");
  const [range, setRange] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const panels: [Panel, string][] = [["note", "New note"], ["review", "New review"], ...(templates ? [["templates", "Templates"] as [Panel, string]] : [])];

  async function create() {
    if (busy || !day) return;
    const range_pct = panel === "note" ? parseRange(range) : undefined;
    if (range_pct === null) return setError("Not created. Use a range from 0.01 to 20 with up to two decimals.");
    if (range_pct !== undefined && day !== today()) return setError("Not created. A closing range check needs today's date. Change the date or clear the range.");
    setBusy(true);
    setError(null);
    try {
      const note = panel === "review"
        ? await send("notebook/review", { day, period })
        : await send("notebook", { title: title.trim() || "Untitled note", day, body: "", tags: [], ...(range_pct === undefined ? {} : { range_pct }) });
      if (panel === "note") setRange("");
      onOpen(note.id);
    } catch (e) {
      setError(`Not created. ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-w-0 flex-col gap-2 text-[13px]">
      <div className="flex flex-wrap gap-2">
        {panels.map(([key, text]) => (
          <button key={key} type="button" disabled={busy} aria-expanded={panel === key} onClick={() => { setPanel(panel === key ? null : key); setError(null); }} className={cn(tap, panel === key && "bg-secondary text-foreground")}>{text}</button>
        ))}
      </div>
      {panel === "note" || panel === "review" ? (
        <form onSubmit={(e) => { e.preventDefault(); void create(); }} className="flex flex-wrap items-end gap-2 rounded-md border p-3">
          {panel === "note" ? (
            <div className="min-w-0 grow basis-52">
              <label htmlFor={`${id}-title`} className={label}>Title (optional)</label>
              <input id={`${id}-title`} value={title} maxLength={TITLE_MAX} onChange={(e) => setTitle(e.target.value)} className={input} />
            </div>
          ) : (
            <div>
              <label htmlFor={`${id}-period`} className={label}>Period</label>
              <select id={`${id}-period`} value={period} onChange={(e) => setPeriod(e.target.value as Period)} className={input}>
                {(Object.keys(PERIODS) as Period[]).map((p) => <option key={p} value={p}>{PERIODS[p]}</option>)}
              </select>
            </div>
          )}
          <div>
            <label htmlFor={`${id}-day`} className={label}>{panel === "note" ? "Note date" : "Any date in the period"}</label>
            <input id={`${id}-day`} type="date" value={day} required onChange={(e) => setDay(e.target.value)} className={input} />
          </div>
          <button type="submit" disabled={busy || !day} className={cn(tap, "self-end lg:min-h-9")}>{busy ? "Creating…" : panel === "note" ? "Create note" : "Create review"}</button>
          {panel === "note" ? (
            <details className="w-full">
              <summary className="cursor-pointer py-3 lg:py-1.5">Check a NIFTY 50 closing range</summary>
              <label htmlFor={`${id}-range`} className={label}>Range in percent, either way (optional)</label>
              <input id={`${id}-range`} inputMode="decimal" value={range} maxLength={8} aria-describedby={`${id}-range-help`} onChange={(e) => { setRange(e.target.value); setError(null); }} className={input} />
              <p id={`${id}-range-help`} className="mt-1 text-xs text-muted-foreground">Predicts that today&apos;s close stays this near the previous trading close. Add it before the close. It cannot be changed later.</p>
            </details>
          ) : null}
          {panel === "review" ? <p className="w-full text-xs text-muted-foreground">Uses your notes from that period. Running it again updates the same review if they changed.</p> : null}
          {error ? <p role="alert" className="w-full text-warn wrap-anywhere">{error}</p> : null}
        </form>
      ) : null}
      {panel === "templates" && templates ? <NotebookTemplates onOpen={onOpen} /> : null}
    </div>
  );
}

const unsaved = (id: string) => (drafts.has(id) ? "Unsaved edits" : null);

/** Private research notes. The open note is in the address, so the phone's back button returns to the list. */
export function Notebook({ noteId, templates, memory }: Readonly<{ noteId: string | null; templates: boolean; memory: boolean }>) {
  const router = useRouter();
  const [query, setQuery] = useState(ALL_NOTES);
  const open = useCallback((id: string) => router.push(noteHref(id)), [router]);

  if (noteId) return <NoteView key={noteId} id={noteId} memory={memory} onOpen={open} />;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Create templates={templates} onOpen={open} />
      <NoteFinder query={query} onQuery={setQuery} onPick={(n) => open(n.id)} mark={unsaved} />
    </div>
  );
}
