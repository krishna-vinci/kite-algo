"use client";

import { useRef, useState, type ReactNode } from "react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { WorkflowComposer, ResultView } from "@/features/assistant/components/workflows";
import { research, type ResearchRequest, type ResearchResult } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const btn = "inline-flex h-8 items-center rounded-md border px-2.5 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const input = "h-8 rounded-md border bg-background px-2 text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring";
const INDEXES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"];
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
const SYMBOL = /^[A-Z][A-Z0-9&]{0,14}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

function useTool() {
  const [result, setResult] = useState<ResearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  async function run(req: ResearchRequest) {
    const id = ++seq.current;
    setResult(null);
    setBusy(true);
    setError(null);
    try {
      const r = await research(req);
      if (id === seq.current) setResult(r);
    } catch (e) {
      if (id === seq.current) setError(msg(e));
    } finally {
      if (id === seq.current) setBusy(false);
    }
  }
  return { result, error, busy, run };
}
type Tool = ReturnType<typeof useTool>;

function Card({ title, note, children }: Readonly<{ title: string; note: string; children: ReactNode }>) {
  return (
    <section aria-label={title} className="flex flex-col gap-2 rounded-xl border bg-card/60 p-4">
      <h3 className="text-sm font-semibold">{title}</h3>
      <p className="text-xs text-muted-foreground">{note}</p>
      {children}
    </section>
  );
}

function Outcome({ tool, schedule }: Readonly<{ tool: Tool; schedule?: ReactNode }>) {
  return (
    <>
      {tool.busy ? <p role="status" className="text-[13px] text-muted-foreground">Working…</p> : null}
      {tool.error ? <p role="alert" className="text-[13px] text-warn">{tool.error}</p> : null}
      {tool.result ? (
        <div className="flex flex-col gap-2 border-t pt-2">
          <ResultView result={tool.result} />
          {tool.result.warnings?.length ? <ul className="list-disc pl-5 text-[13px] text-warn">{tool.result.warnings.map((w) => <li key={w}>{w}</li>)}</ul> : null}
          {schedule}
        </div>
      ) : null}
    </>
  );
}

/** Offers the workflow only where the assistant's workflows are enabled. */
function Schedule({ text }: Readonly<{ text: string }>) {
  const watches = useAssistant()?.status?.watches;
  const [key, setKey] = useState<number | null>(null);
  if (!watches) return null;
  return key == null ? (
    <button type="button" onClick={() => setKey(Date.now())} className={cn(btn, "self-start")}>Schedule: {text}</button>
  ) : (
    <WorkflowComposer key={key} initial={text} onClose={() => setKey(null)} />
  );
}

function Company() {
  const tool = useTool();
  const [symbol, setSymbol] = useState("");
  const [asked, setAsked] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  function submit(e: { preventDefault(): void }) {
    e.preventDefault();
    const s = symbol.trim().toUpperCase();
    if (!SYMBOL.test(s) || INDEXES.includes(s)) return setProblem("Enter an ordinary share symbol such as INFY. Indexes are not supported here.");
    setProblem(null);
    setAsked(s);
    void tool.run({ kind: "company", symbol: s });
  }
  return (
    <Card title="Company report" note="Dated results, revisions and a price checklist for one share. Read from stored data; no model.">
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-xs text-muted-foreground">
          Symbol
          <input value={symbol} maxLength={20} onChange={(e) => setSymbol(e.target.value)} placeholder="INFY" aria-invalid={!!problem} className={cn(input, "w-32 uppercase")} />
        </label>
        <button type="submit" disabled={tool.busy || !symbol.trim()} className={btn}>Run report</button>
      </form>
      {problem ? <p role="alert" className="text-[13px] text-warn">{problem}</p> : null}
      <Outcome tool={tool} schedule={tool.result ? <Schedule text={`${asked} company report every morning`} /> : null} />
    </Card>
  );
}

function Exposure() {
  const tool = useTool();
  return (
    <Card title="Portfolio exposure" note="Which events and news touch your holdings. Computed from your holdings on the server; they are never sent to a model.">
      <button type="button" onClick={() => void tool.run({ kind: "exposure" })} disabled={tool.busy} className={cn(btn, "self-start")}>Check exposure</button>
      <Outcome tool={tool} schedule={tool.result ? <Schedule text="Portfolio events every morning" /> : null} />
    </Card>
  );
}

function Derivatives() {
  const tool = useTool();
  const [f, setF] = useState({ expiry: "", strike: "", stop: "", invalidation: "" });
  const [levels, setLevels] = useState<{ stop?: number; invalidation?: number }>({});
  const [problem, setProblem] = useState<string | null>(null);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const num = (s: string) => (s.trim() === "" ? undefined : Number(s));
  const bad = (n: number | undefined) => n !== undefined && !(Number.isFinite(n) && n > 0);

  function start(e: { preventDefault(): void }) {
    e.preventDefault();
    const [strike, stop, invalidation] = [num(f.strike), num(f.stop), num(f.invalidation)];
    if (Boolean(f.expiry) !== (strike !== undefined)) return setProblem("Enter both expiry and strike, or leave both empty.");
    if (f.expiry && !DAY.test(f.expiry)) return setProblem("Use a date like 2026-12-31.");
    if ([strike, stop, invalidation].some(bad)) return setProblem("Strike and levels must be positive numbers.");
    setProblem(null);
    setLevels({ stop, invalidation });
    const req: Extract<ResearchRequest, { kind: "derivatives" }> = { kind: "derivatives" };
    if (f.expiry) req.expiry = f.expiry;
    if (strike !== undefined) req.strike = strike;
    if (stop !== undefined) req.stop = stop;
    if (invalidation !== undefined) req.invalidation = invalidation;
    void tool.run(req);
  }
  const r = tool.result;
  const fixed = r && r.expiry && r.strike != null ? { expiry: r.expiry, strike: r.strike } : null;
  const hasLevels = levels.stop !== undefined || levels.invalidation !== undefined;
  const lv = { ...(levels.stop !== undefined && { stop: levels.stop }), ...(levels.invalidation !== undefined && { invalidation: levels.invalidation }) };

  return (
    <Card title="NIFTY straddle" note="Compares one exact expiry and strike with similar past sessions. Leave expiry and strike empty to start at the money.">
      <form onSubmit={start} className="grid grid-cols-2 items-end gap-2 sm:grid-cols-4">
        {([["expiry", "Expiry", "date"], ["strike", "Strike", "number"], ["stop", "Your stop (optional)", "number"], ["invalidation", "Invalidation (optional)", "number"]] as const).map(([k, label, type]) => (
          <label key={k} className="flex flex-col gap-1 text-xs text-muted-foreground">
            {label}
            <input type={type} step={type === "number" ? "any" : undefined} value={f[k]} onChange={set(k)} inputMode={type === "number" ? "decimal" : undefined} className={input} />
          </label>
        ))}
        <button type="submit" disabled={tool.busy} className={cn(btn, "col-span-2 sm:col-span-4 sm:justify-self-start")}>Start snapshot</button>
      </form>
      <p className="text-xs text-dim">Your levels are used only for this comparison. They are never sent to the chat model or saved in a workflow.</p>
      {problem ? <p role="alert" className="text-[13px] text-warn">{problem}</p> : null}
      <Outcome
        tool={tool}
        schedule={
          r ? (
            <>
              <p className="text-[13px]">
                {fixed ? `Fixed pair: expiry ${fixed.expiry}, strike ${fixed.strike}.` : "No exact pair was returned, so it cannot be refreshed or scheduled."}
              </p>
              {fixed ? (
                <div className="flex flex-wrap gap-2">
                  <button type="button" disabled={tool.busy} onClick={() => void tool.run({ kind: "derivatives", ...fixed, ...lv })} className={btn}>Refresh same contracts</button>
                  <button type="button" disabled={tool.busy} onClick={() => void tool.run({ kind: "derivatives", ...lv })} className={btn}>Use new ATM</button>
                </div>
              ) : null}
              {fixed && !hasLevels ? <Schedule text={`NIFTY straddle ${fixed.expiry} ${fixed.strike} after close`} /> : null}
              {fixed && hasLevels ? <p className="text-xs text-muted-foreground">A workflow cannot include your own levels. Clear them and start again to schedule this pair.</p> : null}
            </>
          ) : null
        }
      />
    </Card>
  );
}

/** Company, exposure and derivatives: each a bounded local read with its own workflow entry. */
export function ResearchTools() {
  return (
    <div className="flex flex-col gap-3">
      <Company />
      <Exposure />
      <Derivatives />
    </div>
  );
}
