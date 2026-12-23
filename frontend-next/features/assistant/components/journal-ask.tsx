"use client";

import Link from "next/link";
import { useRef, useState } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { Evidence } from "@/features/assistant/components/evidence";
import { WorkflowComposer } from "@/features/assistant/components/workflows";
import { askJournal, saveMemory, type JournalAnswer, type JournalAsk, type JournalEvidence, type StrategyResult } from "@/features/assistant/lib/api";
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
      {data.small_sample ? <p className="text-warn">Small sample. Read these as individual outcomes, not a pattern.</p> : null}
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

type Props = Readonly<{ defaultMode: "live" | "paper"; initial?: Partial<JournalAsk> }>;

/** Questions about your own trades, answered locally from the journal. No model is called. */
export function AskJournal({ defaultMode, initial = {} }: Props) {
  const a = useAssistant();
  const [f, setF] = useState({
    mode: initial.mode ?? defaultMode, period: initial.period ?? "day", date: initial.date ?? "", from_date: initial.from_date ?? "",
    strategy: initial.strategy ?? "", as_of: initial.as_of ?? "", question: initial.question ?? "",
  });
  const [tradeId, setTradeId] = useState(initial.trade_id ?? "");
  const [answer, setAnswer] = useState<{ data: JournalAnswer; asked: JournalAsk } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [flow, setFlow] = useState<number | null>(null);
  const seq = useRef(0);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });

  // An example names its own period, so clear any field that would conflict with it.
  function fillExample(question: string, strategy = "") {
    setTradeId("");
    setF({ ...f, period: "day", date: "", from_date: "", as_of: "", strategy, question });
  }

  async function submit(e: { preventDefault(): void }) {
    e.preventDefault();
    if (busy) return;
    if (f.period === "range" && !f.from_date) return setError("Choose the first day of the range.");
    if (f.period === "range" && f.date && f.from_date > f.date) return setError("The range must start on or before its last day.");
    if (f.as_of && !/^([01]\d|2[0-3]):[0-5]\d$/.test(f.as_of)) return setError("Use a time like 10:15.");
    const req: JournalAsk = { mode: f.mode, period: f.period as JournalAsk["period"] };
    if (f.date) req.date = f.date;
    if (f.period === "range") req.from_date = f.from_date;
    if (f.strategy.trim()) req.strategy = f.strategy.trim();
    if (tradeId) req.trade_id = tradeId;
    if (f.as_of) req.as_of = f.as_of;
    if (f.question.trim()) req.question = f.question.trim();
    const id = ++seq.current;
    setAnswer(null);
    setBusy(true);
    setError(null);
    setFlow(null);
    try {
      const data = await askJournal(req);
      if (id === seq.current) setAnswer({ data, asked: req });
    } catch (err) {
      if (id === seq.current) setError(msg(err));
    } finally {
      if (id === seq.current) setBusy(false);
    }
  }

  const status = a?.status;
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
              <input type="radio" name="journal-mode" value={m} checked={f.mode === m} onChange={() => setF({ ...f, mode: m })} />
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
        <button type="submit" disabled={busy} className={cn(btn, "col-span-2 sm:col-span-4 sm:justify-self-start")}>{busy ? "Asking…" : "Ask Journal"}</button>
      </form>
      {error ? <p role="alert" className="text-[13px] text-warn">{error}</p> : null}

      {answer ? (
        <div className="flex flex-col gap-3 border-t pt-3">
          <p className="text-sm whitespace-pre-wrap">{answer.data.summary}</p>
          {answer.data.analysis?.length ? <StrategyResults results={answer.data.analysis} /> : null}
          {answer.data.evidence ? <Support data={answer.data.evidence} /> : null}
          <Evidence card={answer.data.card} />
          <Metrics title="Results" data={answer.data.metrics} />
          <Metrics title="Previous period" data={answer.data.previous} />
          {answer.data.trades?.length ? (
            <section aria-label="Trades">
              <h4 className="mb-1 text-xs font-medium text-dim">Trades behind this answer</h4>
              <ul className="flex flex-col gap-1 text-[13px]">
                {answer.data.trades.map((t) => {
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
        </div>
      ) : null}
    </section>
  );
}
