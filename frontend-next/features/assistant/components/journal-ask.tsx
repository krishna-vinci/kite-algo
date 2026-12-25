"use client";

import Link from "next/link";
import { useRef, useState } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { Evidence } from "@/features/assistant/components/evidence";
import { WorkflowComposer } from "@/features/assistant/components/workflows";
import { askJournal, saveMemory, type JournalAnswer, type JournalAsk, type JournalEvidence, type StrategyResult } from "@/features/assistant/lib/api";
import { istDate } from "@/features/journal/lib/ranges";
import { cn } from "@/lib/utils";

const btn = "inline-flex h-8 items-center rounded-md border px-2.5 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const input = "h-8 rounded-md border bg-background px-2 text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring";
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
const label = "flex flex-col gap-1 text-xs text-muted-foreground";

/** Only the journal and the market chart, as relative links. Anything else is shown as text. */
export const safeLocal = (url?: string | null) => (url && /^\/(?:journal|dashboard)\?[^\s\\]*$/.test(url) ? url : null);

function Metrics({ title, data }: Readonly<{ title: string; data?: Record<string, unknown> | null }>) {
  const rows = Object.entries(data ?? {}).filter(([, v]) => v === null || ["string", "number", "boolean"].includes(typeof v));
  if (!rows.length) return null;
  // With nothing settled, a zero amount is a missing result, not a break-even one.
  if (data?.trades === 0) {
    return (
      <section aria-label={title} className="text-[13px]">
        <h4 className="mb-1 text-xs font-medium text-dim">{title}</h4>
        <p>No settled trades.</p>
      </section>
    );
  }
  return (
    <section aria-label={title}>
      <h4 className="mb-1 text-xs font-medium text-dim">{title}</h4>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-0.5 text-[13px]">
        {rows.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-2">
            <dt className="text-muted-foreground capitalize">{k.replace(/_/g, " ")}</dt>
            <dd className="tabular-nums">{v === null ? "Unknown" : String(v)}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

const rupees = (n: number) => `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;

const orUnknown = (n: number | null) => (n === null ? "Unknown" : rupees(n));
const RESULT_ROWS: [string, (r: StrategyResult) => string][] = [
  ["Settled trades", (r) => String(r.settled)],
  ["Won / lost / flat", (r) => (r.settled ? `${r.wins} / ${r.losses} / ${r.flat}` : "None")],
  ["Win rate", (r) => (r.win_rate === null ? "Unknown" : `${Math.round(r.win_rate * 100)}%`)],
  ["Net after charges", (r) => orUnknown(r.net)],
  ["Net per trade", (r) => orUnknown(r.average)],
  ["Average win", (r) => (r.settled && r.avg_win === null ? "No wins" : orUnknown(r.avg_win))],
  ["Average loss", (r) => (r.settled && r.avg_loss === null ? "No losses" : orUnknown(r.avg_loss))],
  ["Closed-trade drawdown", (r) => orUnknown(r.max_drawdown)],
  ["Worst trade", (r) => orUnknown(r.worst)],
  ["Excluded", (r) => Object.entries(r.excluded).map(([reason, n]) => `${n} ${reason}`).join(", ") || "None"],
];

/** One or two setups side by side. */
function StrategyResults({ results }: Readonly<{ results: StrategyResult[] }>) {
  return (
    <div className="overflow-x-auto rounded-md border">
      <table className="w-full text-[13px] tabular-nums">
        <caption className="sr-only">Strategy results</caption>
        <thead>
          <tr className="border-b text-right">
            <td />
            {results.map((r) => <th key={r.label} scope="col" className="px-3 py-1.5 font-medium">{r.label}</th>)}
          </tr>
        </thead>
        <tbody>
          {RESULT_ROWS.map(([name, value]) => (
            <tr key={name} className="text-right">
              <th scope="row" className="px-3 py-1 text-left font-normal text-muted-foreground">{name}</th>
              {results.map((r) => <td key={r.label} className="px-3 py-1">{value(r)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** How much the answer rests on, and what argues the other way. */
function Support({ data }: Readonly<{ data: JournalEvidence }>) {
  const excluded = Object.entries(data.excluded).map(([reason, n]) => `${n} ${reason}`).join(", ");
  const other = data.comparison;
  return (
    <section aria-label="What this rests on" className="flex flex-col gap-1.5 rounded-md border p-3 text-[13px]">
      <h4 className="text-xs font-medium text-dim">What this rests on</h4>
      <p className="tabular-nums">
        Sample: {data.settled} settled · {data.wins} won · {data.losses} lost · {data.flat} flat. Excluded: {excluded || "none"}.
      </p>
      {data.small_sample && data.settled > 0 ? <p className="text-warn">Small sample. Read these as individual outcomes, not a pattern.</p> : null}
      {other ? (
        <p className="tabular-nums">
          {other.label}: {other.settled} settled, {other.wins} won, net {other.net === null ? "unknown" : rupees(other.net)}, {other.excluded} excluded.
        </p>
      ) : null}
      <div>
        <p className="text-muted-foreground">{data.counter_basis}{data.counterexamples ? ":" : "."}</p>
        {data.counterexamples?.length ? (
          <ul aria-label="Counterexamples" className="flex flex-col gap-1">
            {data.counterexamples.map((t) => {
              const url = safeLocal(t.url);
              return (
                <li key={t.id} className="flex flex-wrap gap-x-3">
                  {url ? <Link href={url} className="underline underline-offset-2">{t.label}</Link> : <span>{t.label}</span>}
                  <span className="text-dim">{t.date}</span>
                  <span className="tabular-nums">{rupees(t.net)}</span>
                </li>
              );
            })}
          </ul>
        ) : data.counterexamples ? (
          <p>None in this sample. That does not show there are none.</p>
        ) : null}
      </div>
    </section>
  );
}

function SaveLesson({ draft, scope, sourceId }: Readonly<{ draft: string; scope?: string; sourceId?: string }>) {
  const [text, setText] = useState<string | null>(null);
  const [stage, setStage] = useState<"idle" | "busy" | "saved">("idle");
  const [error, setError] = useState<string | null>(null);
  if (stage === "saved") {
    return <p role="status" className="text-[13px] text-muted-foreground">Lesson saved. Review or forget it under <Link href="/assistant?tab=memory" className="underline underline-offset-2">Memory</Link>.</p>;
  }
  if (text === null) return <button type="button" onClick={() => setText(draft.slice(0, 500))} className={cn(btn, "self-start")}>Save lesson…</button>;
  async function save() {
    if (!text?.trim() || stage === "busy") return;
    setStage("busy");
    setError(null);
    try {
      await saveMemory({ kind: "lesson", text: text.trim(), scope: scope || undefined, source_id: sourceId || undefined });
      setStage("saved");
    } catch (e) {
      setError(msg(e));
      setStage("idle");
    }
  }
  return (
    <div role="group" aria-label="Save lesson" className="flex flex-col gap-2 rounded-md border p-3 text-[13px]">
      <label htmlFor="lesson-text" className="font-medium">Lesson to remember</label>
      <textarea id="lesson-text" value={text} rows={3} maxLength={500} onChange={(e) => setText(e.target.value)} className="resize-none rounded-md border bg-background px-2 py-1.5" />
      <p className="text-xs text-muted-foreground">
        Edit the text first and leave out account details. If remote memory is configured, only a topic label and opaque IDs sync; the text stays in Kite. Nothing is saved until you press Save lesson.
      </p>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      <div className="flex gap-2">
        <button type="button" onClick={save} disabled={!text.trim() || stage === "busy"} className={btn}>{stage === "busy" ? "Saving…" : "Save lesson"}</button>
        <button type="button" onClick={() => setText(null)} className={btn}>Cancel</button>
      </div>
    </div>
  );
}

/** The choices sent with a question, as chosen. A missing date is named as missing, never guessed. */
function askedText(q: JournalAsk): string {
  const date = q.date ?? "no date chosen";
  return [
    q.mode === "live" ? "Real money" : "Practice",
    q.period === "range" ? `${q.from_date} to ${q.date ?? "no last day chosen"}` : q.period === "week" ? `Week, ${date}` : `Day, ${date}`,
    q.as_of ? `known as of ${q.as_of} IST` : "",
    q.strategy ?? "",
    q.trade_id ? "one trade" : "",
    q.question ? `“${q.question}”` : "",
  ].filter(Boolean).join(" · ");
}

// ---- Previous period: the same question, moved back by its own length in calendar days (IST). ----

const isDay = (day?: string): day is string => /^\d{4}-\d{2}-\d{2}$/.test(day ?? "") && !Number.isNaN(Date.parse(day!));
function shiftDay(day: string, by: number): string {
  const moved = new Date(`${day}T00:00:00Z`);
  moved.setUTCDate(moved.getUTCDate() + by);
  return moved.toISOString().slice(0, 10);
}
const daysIn = (from: string, to: string) => (Date.parse(to) - Date.parse(from)) / 86_400_000 + 1;
const longDay = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short", year: "numeric" });

const spanText = (from: string, to: string) => (from === to ? longDay(to) : `${longDay(from)} to ${longDay(to)} (${daysIn(from, to)} days)`);
const modeText = (mode: JournalAsk["mode"]) => (mode === "live" ? "Real money" : "Practice");

/** The periods the journal reads from a question. They stay put when the form's dates move, so they cannot be compared. */
const OWN_DATES = /\b(?:today|yesterday|(?:this|last) (?:week|month)|\d{1,4} days?)\b/i;

/** Journal weeks are rolling seven-day windows ending on the selected IST date. */
function bounds(q: JournalAsk): [string, string] {
  const date = q.date!;
  if (q.period === "range") return [q.from_date!, date];
  if (q.period === "week") return [shiftDay(date, -6), date];
  return [date, date];
}

function hasOtherDates(q: JournalAsk, data: JournalAnswer): boolean {
  const [from, to] = bounds(q);
  return [...(data.trades ?? []), ...(data.evidence?.counterexamples ?? [])].some((t) => isDay(t.date) && (t.date < from || t.date > to));
}

/** Why an answer cannot stand for the period asked for, or null when it can. */
function periodProblem(q: JournalAsk, data: JournalAnswer): string | null {
  // A cutoff answer is only decisions and market context, which can be the same record in both periods.
  if (!data.evidence && !data.analysis?.length) return "it has no trade results";
  const s = data.period_scope;
  // An older server does not state its window, so only the trades it lists can be checked.
  if (!s) return hasOtherDates(q, data) ? "it includes trades from other dates" : null;
  const [from, to] = bounds(q);
  if (s.mode !== q.mode) return `it is not for ${modeText(q.mode).toLowerCase()}`;
  if (s.from_date !== from || s.to_date !== to) return "it covers other dates";
  if (s.partial) return "its last day is not complete";
  return Math.floor(Date.parse(s.through) / 1000) * 1000 === Date.parse(`${to}T23:59:59+05:30`) ? null : "it stops at an unexpected time";
}

/** `on` is the IST day it was asked, for a server that does not say whether the period was over. */
type Answered = { data: JournalAnswer; asked: JournalAsk; on: string };

/** Why this answer has no like-for-like earlier period, or null when it has one. */
function whyNoPrevious({ asked: q, data, on }: Answered): string | null {
  if (q.question && OWN_DATES.test(q.question)) return "No previous-period comparison: the question sets its own dates. Choose them in the form instead.";
  if (!isDay(q.date) || (q.period === "range" && !isDay(q.from_date))) return "To compare with the previous period, choose the dates and ask again.";
  const problem = periodProblem(q, data) ?? (!data.period_scope && q.date >= on ? "its last day may not be complete" : null);
  return problem ? `No previous-period comparison for this answer: ${problem}.` : null;
}

function previousAsk(q: JournalAsk): JournalAsk {
  const [from, to] = bounds(q);
  const back = daysIn(from, to);
  return { ...q, date: shiftDay(to, -back), ...(q.period === "range" && { from_date: shiftDay(from, -back) }) };
}

/** Mondays to Fridays. Not trading days: holidays and special sessions are not known here. */
function weekdays([from, to]: [string, string]): number {
  const start = Date.parse(from);
  return Array.from({ length: daysIn(from, to) }, (_, i) => new Date(start + i * 86_400_000).getUTCDay() % 6).filter(Boolean).length;
}

/** Said only when equal calendar periods hold different numbers of weekdays, such as Monday against Sunday. */
function weekdayNote(q: JournalAsk): string | null {
  const [asked, before] = [weekdays(bounds(q)), weekdays(bounds(previousAsk(q)))];
  return asked === before ? null
    : `Uneven weekdays: ${asked} in the period you asked about, ${before} in the previous one. Totals are not like for like.`;
}

/** The dates an answer covers, as the server states them. Without that, the dates asked for, and labelled so. */
export function CoveredPeriod({ asked, data }: Readonly<{ asked: JournalAsk; data: JournalAnswer }>) {
  const s = data.period_scope;
  if (s && !(isDay(s.from_date) && isDay(s.to_date) && !Number.isNaN(Date.parse(s.through)))) {
    return <p className="text-[13px] text-warn">The period of this answer could not be read.</p>;
  }
  const mode = s?.mode ?? asked.mode;
  const [from, to] = s ? [s.from_date, s.to_date] : bounds(asked);
  const stop = s?.partial ? new Date(s.through) : null;
  return (
    <div className="text-[13px] tabular-nums">
      <p>
        {s ? "Period covered: " : "Dates asked for: "}
        <span className={mode === "live" ? "font-medium text-live" : "font-medium"}>{modeText(mode)}</span>
        {" · "}{spanText(from, to)}
      </p>
      {stop ? (
        <p className="text-xs text-warn">
          Stops at {stop.toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata" })} IST on {longDay(istDate(stop))}, before that day ended.
        </p>
      ) : null}
    </div>
  );
}

/** Which period an answer is for and how many trades it states. Shown only when two answers are compared. */
function PeriodHeading({ title, asked, data }: Readonly<{ title: string; asked: JournalAsk; data: JournalAnswer }>) {
  const parts: { label: string; settled: number; excluded: Record<string, number> }[] =
    data.evidence ? [{ label: "", settled: data.evidence.settled, excluded: data.evidence.excluded }] : (data.analysis ?? []);
  const coverage = parts.map((p) => {
    const excluded = Object.entries(p.excluded).map(([reason, n]) => `${n} ${reason}`).join(", ");
    return `${p.label ? `${p.label} ` : ""}${p.settled} settled, excluded ${excluded || "none"}`;
  });
  return (
    <header className="border-b pb-2 text-[13px]">
      <h4 className="font-medium">{title}</h4>
      <CoveredPeriod asked={asked} data={data} />
      <p className="text-xs text-muted-foreground tabular-nums">Coverage: {coverage.join(" · ") || "not stated in this answer"}</p>
      {parts.length && parts.every((p) => p.settled === 0) ? <p className="text-xs text-warn">No settled trades in this period, so it has no result to compare.</p> : null}
    </header>
  );
}

/** One answer as the journal gave it. Under a period heading, a period with nothing settled does not repeat what the heading says. */
export function AnswerBody({ data, previousTitle = "Previous period", headed = false }: Readonly<{ data: JournalAnswer; previousTitle?: string; headed?: boolean }>) {
  const empty = headed && data.evidence?.settled === 0;
  const repeats = empty && /^No settled trades · \d+ excluded$/.test(data.summary);
  const support = data.evidence && !(empty && !data.evidence.comparison && !data.evidence.counterexamples?.length) ? data.evidence : null;
  return (
    <>
      {repeats ? null : <p className="text-sm whitespace-pre-wrap">{data.summary}</p>}
      {data.analysis?.length ? <StrategyResults results={data.analysis} /> : null}
      {support ? <Support data={support} /> : null}
      <Evidence card={data.card} />
      {empty && data.metrics?.trades === 0 ? null : <Metrics title="Results" data={data.metrics} />}
      <Metrics title={previousTitle} data={data.previous} />
      {data.trades?.length ? (
        <section aria-label="Trades">
          <h4 className="mb-1 text-xs font-medium text-dim">Trades behind this answer</h4>
          <ul className="flex flex-col gap-1 text-[13px]">
            {data.trades.map((t) => {
              const url = safeLocal(t.url);
              const chart = safeLocal(t.chart_url);
              return (
                <li key={t.id} className="flex flex-wrap gap-x-3">
                  {url ? <Link href={url} className="underline underline-offset-2">{t.label}</Link> : <span>{t.label}</span>}
                  <span className="text-dim">{t.date}</span>
                  {chart ? <Link href={chart} className="underline underline-offset-2">Current 5m chart</Link> : null}
                </li>
              );
            })}
          </ul>
        </section>
      ) : null}
    </>
  );
}

type Props = Readonly<{ defaultMode: "live" | "paper"; initial?: Partial<JournalAsk> }>;

/** Questions about your own trades, answered locally from the journal. No model is called. */
export function AskJournal({ defaultMode, initial = {} }: Props) {
  const a = useAssistant();
  const [f, setF] = useState({
    mode: initial.mode ?? defaultMode, period: initial.period ?? "day", date: initial.date ?? "", from_date: initial.from_date ?? "",
    strategy: initial.strategy ?? "", as_of: initial.as_of ?? "", question: initial.question ?? "",
  });
  const [tradeId, setTradeId] = useState(initial.trade_id ?? "");
  const [answer, setAnswer] = useState<Answered | null>(null);
  // The same question for the period before `answer`. Neither data nor error yet means it is being read.
  const [previous, setPrevious] = useState<{ asked: JournalAsk; data?: JournalAnswer; error?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [flow, setFlow] = useState<number | null>(null);
  const seq = useRef(0);
  /** A comparison belongs to the choices it was made with. Any change drops it, and a reply still on its way. */
  function dropPrevious() {
    if (!previous) return;
    seq.current += 1;
    setPrevious(null);
  }
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => {
    dropPrevious();
    // A selected trade belongs to one mode, day and strategy. Only the question and the known-as-of time keep it.
    if (k !== "question" && k !== "as_of") setTradeId("");
    setF({ ...f, [k]: e.target.value });
  };

  // An example names its own period, so clear any field that would conflict with it.
  function fillExample(question: string, strategy = "") {
    dropPrevious();
    setTradeId("");
    setF({ ...f, period: "day", date: "", from_date: "", as_of: "", strategy, question });
  }

  /** Forget everything but the mode, including an answer still on its way. */
  function startOver() {
    seq.current += 1;
    fillExample("");
    setAnswer(null);
    setPrevious(null);
    setError(null);
    setBusy(false);
    setFlow(null);
  }

  function request(): JournalAsk {
    const req: JournalAsk = { mode: f.mode, period: f.period as JournalAsk["period"] };
    if (f.date) req.date = f.date;
    if (f.period === "range") req.from_date = f.from_date;
    if (f.strategy.trim()) req.strategy = f.strategy.trim();
    if (tradeId) req.trade_id = tradeId;
    if (f.as_of) req.as_of = f.as_of;
    if (f.question.trim()) req.question = f.question.trim();
    return req;
  }

  async function submit(e: { preventDefault(): void }) {
    e.preventDefault();
    if (busy) return;
    if (f.period === "range" && !f.from_date) return setError("Choose the first day of the range.");
    if (f.period === "range" && f.date && f.from_date > f.date) return setError("The range must start on or before its last day.");
    if (f.as_of && !/^([01]\d|2[0-3]):[0-5]\d$/.test(f.as_of)) return setError("Use a time like 10:15.");
    const req = request();
    const id = ++seq.current;
    setAnswer(null);
    setPrevious(null);
    setBusy(true);
    setError(null);
    setFlow(null);
    try {
      const data = await askJournal(req);
      if (id === seq.current) setAnswer({ data, asked: req, on: istDate(new Date()) });
    } catch (err) {
      if (id === seq.current) setError(msg(err));
    } finally {
      if (id === seq.current) setBusy(false);
    }
  }

  /** Reads the earlier period for the answer on screen, not for later edits to the form. A new question drops the reply. */
  async function comparePrevious(asked: JournalAsk) {
    const req = previousAsk(asked);
    const id = ++seq.current;
    setPrevious({ asked: req });
    try {
      const data = await askJournal(req);
      if (!data) throw new Error("No answer came back.");
      if (id === seq.current) setPrevious({ asked: req, data });
    } catch (err) {
      if (id === seq.current) setPrevious({ asked: req, error: msg(err) });
    }
  }

  const status = a?.status;
  const changed = answer !== null && JSON.stringify(request()) !== JSON.stringify(answer.asked);
  const noPrevious = answer ? whyNoPrevious(answer) : null;
  const uneven = answer && !noPrevious ? weekdayNote(answer.asked) : null;
  const comparing = previous !== null && !previous.data && !previous.error;
  const mismatch = !answer || !previous?.data ? null
    : Boolean(answer.data.period_scope) !== Boolean(previous.data.period_scope) ? "only one of the two answers states its period"
    : periodProblem(previous.asked, previous.data);
  const compared = previous?.data && !mismatch ? { asked: previous.asked, data: previous.data } : null;
  return (
    <section aria-label="Ask Journal" className="flex flex-col gap-3 rounded-xl border bg-card/60 p-4">
      <div>
        <h3 className="text-sm font-semibold">Ask Journal</h3>
        <p className="text-xs text-muted-foreground">
          Answers from your own journal, computed on this server. No model is used and nothing here goes to the chat model. Live and paper stay separate.
        </p>
      </div>
      <form onSubmit={submit} className="grid grid-cols-2 items-end gap-2 sm:grid-cols-4">
        <fieldset className="col-span-2 flex items-center gap-3 text-[13px] sm:col-span-4">
          <legend className="mb-1 text-xs text-muted-foreground">Mode (required)</legend>
          {(["live", "paper"] as const).map((m) => (
            <label key={m} className="flex items-center gap-1.5 capitalize">
              <input type="radio" name="journal-mode" value={m} checked={f.mode === m} onChange={set("mode")} />
              {m}
            </label>
          ))}
        </fieldset>
        <label className={label}>
          Period
          <select value={f.period} onChange={set("period")} className={input}>
            <option value="day">Day</option>
            <option value="week">Week</option>
            <option value="range">Range</option>
          </select>
        </label>
        {f.period === "range" ? <label className={label}>From<input type="date" value={f.from_date} onChange={set("from_date")} className={input} /></label> : null}
        <label className={label}>{f.period === "range" ? "To" : "Date"} (IST)<input type="date" value={f.date} onChange={set("date")} className={input} /></label>
        <label className={label}>Known as of (IST)<input type="time" value={f.as_of} onChange={set("as_of")} className={input} /></label>
        <label className={cn(label, "col-span-2")}>Strategy (optional)<input value={f.strategy} maxLength={80} onChange={set("strategy")} className={input} /></label>
        {tradeId ? (
          <p className="col-span-2 flex items-center gap-2 text-[13px]">
            One trade selected
            <button type="button" onClick={() => setTradeId("")} className={cn(btn, "h-7")}>Clear</button>
          </p>
        ) : null}
        <label className={cn(label, "col-span-2 sm:col-span-4")}>
          Question (optional)
          <textarea value={f.question} rows={2} maxLength={300} onChange={set("question")} placeholder="What happened when I took this setup before?" className="resize-none rounded-md border bg-background px-2 py-1.5 text-[13px]" />
        </label>
        <div role="group" aria-label="Example questions" className="col-span-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground sm:col-span-4">
          Analyse or compare:
          <button type="button" onClick={() => fillExample("Compare straddle and strangle this month")} className={cn(btn, "h-7")}>Straddle and strangle</button>
          <button type="button" onClick={() => fillExample('Compare "first setup" and "second setup" for 30 days')} className={cn(btn, "h-7")}>Two setups</button>
          {f.strategy.trim() ? <button type="button" onClick={() => fillExample("How did this setup do in the last 30 days?", f.strategy)} className={cn(btn, "h-7")}>This setup</button> : null}
        </div>
        <div className="col-span-2 flex gap-2 sm:col-span-4">
          <button type="submit" disabled={busy} className={btn}>{busy ? "Asking…" : "Ask Journal"}</button>
          <button type="button" onClick={startOver} className={btn}>Start over</button>
        </div>
      </form>
      {error ? <p role="alert" className="text-[13px] text-warn">{error}</p> : null}

      {answer ? (
        <div className="flex flex-col gap-3 border-t pt-3">
          <p className="text-xs wrap-anywhere text-muted-foreground">
            Asked: {askedText(answer.asked)}
            {changed ? <span className="block text-warn">You have changed the form since. Ask again to update this answer.</span> : null}
          </p>
          <div className={cn("grid gap-6", compared && "lg:grid-cols-2")}>
            <section aria-label="Answer" className="flex min-w-0 flex-col gap-3">
              {compared ? <PeriodHeading title="Period you asked about" asked={answer.asked} data={answer.data} />
                : answer.data.period_scope ? <CoveredPeriod asked={answer.asked} data={answer.data} /> : null}
              <AnswerBody data={answer.data} headed={compared !== null} />
              {answer.asked.trade_id ? null : noPrevious ? (
                <p className="text-xs text-muted-foreground">{noPrevious}</p>
              ) : (
                <div className="flex flex-col items-start gap-1 text-xs text-muted-foreground">
                  <button
                    type="button"
                    disabled={comparing || changed}
                    onClick={() => (compared ? setPrevious(null) : void comparePrevious(answer.asked))}
                    className={cn(btn, "text-foreground")}
                  >
                    {compared ? "Hide previous period" : comparing ? "Reading previous period…" : previous?.error ? "Try previous period again" : "Compare with previous period"}
                  </button>
                  {changed ? <p>Ask again before comparing.</p> : null}
                  {compared ? (
                    <p>Same question and choices, moved back by the same number of calendar days. Market holidays are not checked.</p>
                  ) : (
                    <p>Previous: {spanText(...bounds(previousAsk(answer.asked)))}. Equal calendar days, not trading days. Market holidays are not checked.</p>
                  )}
                  {uneven ? <p className="text-warn">{uneven}</p> : null}
                  {previous?.error ? <p role="alert" className="text-warn">Could not read the previous period: {previous.error}</p> : null}
                  {mismatch ? <p role="alert" className="text-warn">The previous answer is not like for like, so it is not shown: {mismatch}.</p> : null}
                </div>
              )}
              <div className="flex flex-col items-start gap-2">
                {status?.memory ? <SaveLesson draft={answer.data.summary} scope={answer.asked.strategy} sourceId={answer.asked.trade_id} /> : null}
                {status?.watches && answer.data.watch_request ? (
                  flow == null ? (
                    <button type="button" onClick={() => setFlow(Date.now())} className={btn}>Watch this next time</button>
                  ) : (
                    <WorkflowComposer key={flow} initial={answer.data.watch_request} onClose={() => setFlow(null)} />
                  )
                ) : null}
              </div>
            </section>
            {compared ? (
              <section aria-label="Previous period answer" className="flex min-w-0 flex-col gap-3 max-lg:border-t max-lg:pt-4">
                <PeriodHeading title="Previous period" asked={compared.asked} data={compared.data} />
                <AnswerBody data={compared.data} previousTitle="Period before that" headed />
              </section>
            ) : null}
          </div>
          <p role="status" className="sr-only">{comparing ? "Reading the previous period" : compared ? "Previous period shown" : ""}</p>
        </div>
      ) : null}
    </section>
  );
}
