"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { alertSeedHref, parseAlertSeed } from "@/features/alerts/lib/authoring";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { istTime } from "@/features/assistant/components/evidence";
import { AnswerBody, CoveredPeriod } from "@/features/assistant/components/journal-ask";
import { PLACES, ResultView, scheduleLabel, WorkflowComposer } from "@/features/assistant/components/workflows";
import {
  askJournal, getStrategyChoices, getWatches, getWorkflows, research,
  type JournalAnswer, type JournalAsk, type LocalTool, type Place, type ResearchResult, type StrategyChoice, type Turn, type WatchRow, type Workflow,
} from "@/features/assistant/lib/api";
import { StrategyAnswerBody } from "@/features/strategies/components/strategy-answer-body";
import type { ChatScope } from "@/features/strategies/components/strategy-chat";
import { call as askStrategy } from "@/features/strategies/lib/strategy-assistant-api";
import { randomId } from "@/lib/ids";

type Agent = LocalTool["agent"];
type Mode = NonNullable<LocalTool["mode"]>;

/** Where each kind is handled in full. Also the list of agents this page knows. */
export const LOCAL_PLACES: Record<Agent, Place> = { strategy: "strategies", journal: "tools", portfolio: "tools", automation: "updates", alert: "alerts" };
const TITLES: Record<Agent, string> = { strategy: "Strategy", journal: "Journal", portfolio: "Portfolio", automation: "Automation", alert: "Alert" };
/** The modes each kind can read. A mode that is missing or not listed is chosen by the user, never replaced. */
const MODES: Record<Agent, Mode[]> = { strategy: ["paper", "live", "dry_run"], journal: ["paper", "live"], portfolio: ["live"], automation: [], alert: [] };
const MODE_TEXT: Record<Mode, string> = { paper: "Practice", live: "Real money", dry_run: "Dry run" };
/** JournalQuery.question limit. */
const JOURNAL_MAX = 500;

const btn = "inline-flex min-h-11 items-center self-start rounded-md border px-2.5 py-1 text-left text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 aria-pressed:bg-secondary lg:min-h-8";
const msg = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

type StrategyAnswer = { answer: string; as_of: string; sources: string[]; engine: "ai" | "local"; preview?: { label: string } | null };
/** One read. A retry keeps its message ID; another strategy or mode gets a new one. */
type Run = { mode?: Mode; strategyId?: string; messageId: string };
const newRun = (mode?: Mode, strategyId?: string): Run => ({ mode, strategyId, messageId: randomId() });

type Result =
  | { agent: "strategy"; data: StrategyAnswer }
  | { agent: "journal"; data: JournalAnswer; asked: JournalAsk }
  | { agent: "portfolio"; data: ResearchResult }
  | { agent: "automation"; watches: WatchRow[] | null; workflows: Workflow[] | null };

async function read(turn: Turn, tool: LocalTool, { mode, strategyId, messageId }: Run, model?: string | null): Promise<Result> {
  if (tool.agent === "strategy" && mode && strategyId) {
    const scope: ChatScope = { mode };
    const body = { ...scope, message_id: messageId, question: turn.text, ...(model ? { model } : {}) };
    return { agent: "strategy", data: await askStrategy<StrategyAnswer>(strategyId, "chat", body) };
  }
  if (tool.agent === "journal" && (mode === "paper" || mode === "live")) {
    if (turn.text.length > JOURNAL_MAX) throw new Error(`Journal questions can have up to ${JOURNAL_MAX} characters. Shorten it and ask again.`);
    const w = tool.journal;
    const asked: JournalAsk = {
      mode, question: turn.text,
      date: w?.date || undefined, period: w?.period || undefined, from_date: w?.from_date || undefined, as_of: w?.as_of || undefined,
    };
    return { agent: "journal", data: await askJournal(asked), asked };
  }
  if (tool.agent === "portfolio" && mode === "live") return { agent: "portfolio", data: await research({ kind: "exposure" }) };
  if (tool.agent === "automation") {
    const [watches, workflows] = await Promise.allSettled([getWatches(), getWorkflows()]);
    if (watches.status === "rejected" && workflows.status === "rejected") throw watches.reason;
    return {
      agent: "automation",
      watches: watches.status === "fulfilled" ? (watches.value?.watches ?? []) : null,
      workflows: workflows.status === "fulfilled" ? (workflows.value?.workflows ?? []) : null,
    };
  }
  throw new Error("Choose what to read first.");
}

/** Fixed links into Alerts, or null when the fields are not understood. Nothing is read, saved or changed here. */
function alertLinks(tool: LocalTool): { href: string; label: string }[] | null {
  const q = tool.action === "find" ? tool.query?.trim() : "";
  // Every state, because the alert to resume or edit may not be active.
  if (q) return [{ href: `/alerts?${new URLSearchParams({ filter: "all", q })}`, label: `Find “${q}” in Alerts` }];
  if (tool.action !== "draft" || !tool.alert) return null;
  const { op, ...rule } = tool.alert;
  const sides: string[] = op ? [op] : ["crosses_above", "crosses_below"];
  const links = sides.flatMap((side) => {
    const seed = parseAlertSeed({ ...rule, op: side });
    if (!seed) return [];
    const level = seed.metric === "ema" || seed.metric === "sma"
      ? `${seed.metric.toUpperCase()} ${seed.than ?? seed.period}`
      : seed.value?.toLocaleString("en-IN", { maximumFractionDigits: 10 });
    const label = op ? "Review alert" : `Crosses ${side === "crosses_above" ? "above" : "below"} ${level}`;
    return [{ href: alertSeedHref(seed), label }];
  });
  return links.length ? links : null;
}

function watchText(w: WatchRow): string {
  if (w.skill === "strategy") return w.label ?? "Strategy monitoring";
  const detail = w.skill === "breadth" && w.below != null ? ` · fewer than ${w.below} advancing` : w.skill === "news" && w.results_only ? " · published results only" : "";
  return `${w.scope} ${w.skill}${detail}`;
}

function Rows({ title, rows }: Readonly<{ title: string; rows: { id: string; name: string; state: string }[] | null }>) {
  if (!rows) return <p className="text-warn">{title} could not be loaded.</p>;
  return (
    <div>
      <h4 className="text-xs font-medium text-dim">{title} ({rows.length})</h4>
      {rows.length ? (
        <ul aria-label={title} className="max-h-60 divide-y overflow-y-auto">
          {rows.map((row) => (
            <li key={row.id} className="py-1.5 wrap-anywhere">
              {row.name}
              <span className="block text-xs text-muted-foreground">{row.state}</span>
            </li>
          ))}
        </ul>
      ) : <p className="text-muted-foreground">None saved.</p>}
    </div>
  );
}

function ResultBody({ result }: Readonly<{ result: Result }>) {
  if (result.agent === "strategy") {
    const { answer, engine, as_of, sources, preview } = result.data;
    return (
      <>
        {/* Plain text: nothing in the answer becomes markup or a link. */}
        <StrategyAnswerBody text={answer} />
        <p className="text-xs text-muted-foreground wrap-anywhere">
          {engine === "ai" ? "AI read the question" : "Local, no AI"} · as of {istTime(as_of)} · {sources?.length ? `Evidence: ${sources.join(", ")}` : "No evidence source given"}
        </p>
        {preview ? <p className="wrap-anywhere">Suggested change: {preview.label}. Nothing has changed. Review it in the strategy chat.</p> : null}
      </>
    );
  }
  if (result.agent === "journal") {
    return (
      <>
        {result.data.period_scope ? <CoveredPeriod asked={result.asked} data={result.data} /> : null}
        <AnswerBody data={result.data} />
      </>
    );
  }
  if (result.agent === "portfolio") {
    return (
      <>
        <p className="text-xs text-muted-foreground">Covers events and news that touch your live holdings. Practice positions, value and profit are not included.</p>
        <ResultView result={result.data} />
        {result.data.warnings?.length ? <ul className="list-disc pl-5 text-warn">{result.data.warnings.map((w) => <li key={w}>{w}</li>)}</ul> : null}
      </>
    );
  }
  return (
    <>
      <Rows title="Follows" rows={result.watches && result.watches.map((w) => ({ id: w.id, name: watchText(w), state: w.paused ? "Paused" : `${w.status} · next ${istTime(w.next_check)}` }))} />
      <Rows
        title="Schedules"
        rows={result.workflows && result.workflows.map((w) => ({
          id: w.id, name: w.recipe.title,
          state: `${scheduleLabel(w.recipe)} · ${w.paused ? "Paused" : w.next_run ? `next ${istTime(w.next_run)}` : "not scheduled"}`,
        }))}
      />
    </>
  );
}

/**
 * A private answer shown under its question. It lives only in this component: it is never saved with the chat or sent to it.
 * It reads by itself once, for an answer that just arrived. After a reload or a resumed thread it waits for a press.
 */
export function LocalAnswer({ turn, tool, latest, onPick }: Readonly<{
  turn: Turn; tool: LocalTool; latest: boolean; onPick: (choice: LocalTool | null) => void;
}>) {
  const a = useAssistant();
  const { agent } = tool;
  const strategyId = tool.strategy_id || turn.strategy_id || undefined;
  const given = MODES[agent].find((mode) => mode === tool.mode);
  const complete = agent === "automation" || Boolean(given && (agent !== "strategy" || strategyId));
  const pickStrategy = agent === "strategy" && !strategyId;
  const draft = agent === "automation" && tool.action === "draft";
  const off = agent === "automation" && !a?.status?.watches;

  const [auto] = useState(() => latest && !tool.clarify && a?.freshLocal === turn.message_id);
  const [started, setStarted] = useState(auto);
  const [run, setRun] = useState<Run | null>(() => (auto && complete ? newRun(given, strategyId) : null));
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [choices, setChoices] = useState<StrategyChoice[] | null>(null);
  const [choiceError, setChoiceError] = useState<string | null>(null);
  const [picked, setPicked] = useState("");
  const seq = useRef(0); // the newest read wins
  const sent = useRef(false);

  function load(next: Run) {
    const id = ++seq.current;
    return read(turn, tool, next, a?.model).then(
      (value) => { if (id === seq.current) setResult(value); },
      (e) => { if (id === seq.current) setError(msg(e)); },
    );
  }
  function loadChoices() {
    return getStrategyChoices().then(setChoices, (e) => setChoiceError(msg(e)));
  }
  useEffect(() => {
    if (!auto || sent.current) return;
    sent.current = true;
    a?.takeLocal(); // a later mount of the same answer must not read again
    if (off || draft) return;
    if (run) void load(run);
    else if (pickStrategy) void loadChoices();
  });

  function go(next: Run) {
    if (next.mode) onPick({ agent, mode: next.mode, ...(next.strategyId ? { strategy_id: next.strategyId } : {}) });
    setRun(next);
    setResult(null);
    setError(null);
    void load(next);
  }
  function start() {
    setStarted(true);
    if (complete) go(newRun(given, strategyId));
    else if (pickStrategy) void loadChoices();
  }

  const target = run?.strategyId ?? strategyId;
  const place = PLACES[turn.open && Object.hasOwn(PLACES, turn.open) ? turn.open : LOCAL_PLACES[agent]];
  const link = (
    <Link
      href={target ? `/strategies/${encodeURIComponent(target)}?ask=1#ask-strategy` : place.href}
      className="inline-flex min-h-11 items-center self-start text-[13px] text-muted-foreground underline underline-offset-2 hover:text-foreground lg:min-h-7"
    >
      {target ? "Ask about this strategy" : place.label}
    </Link>
  );

  if (agent === "alert") {
    const links = alertLinks(tool);
    return links ? (
      <div className="flex flex-wrap gap-1.5">
        {links.map(({ href, label }) => <Link key={href} href={href} className={btn}>{label}</Link>)}
      </div>
    ) : link;
  }
  if (tool.clarify) return link; // the reply above asks for the missing part
  if (off) return <p className="text-[13px] text-muted-foreground">Schedules and follows are turned off on this server.</p>;
  if (draft) {
    if (turn.watch && !turn.workflow_request) return null; // Follow, on the same answer, already covers it
    const request = turn.workflow_request ?? turn.text;
    return started
      ? <WorkflowComposer initial={request} onClose={() => setStarted(false)} />
      : <button type="button" onClick={() => setStarted(true)} className={btn}>Preview schedule: {request}</button>;
  }
  if (!started) {
    if (!latest) return link;
    return (
      <div className="flex flex-wrap items-center gap-x-3">
        <button type="button" onClick={start} className={btn}>Show private answer</button>
        {link}
      </div>
    );
  }

  const busy = Boolean(run && !result && !error);
  const name = choices?.find((c) => c.id === target)?.name;
  return (
    <section aria-label="Private answer" className="flex min-w-0 flex-col gap-2.5 rounded-lg border bg-card p-3 text-[13px]">
      <p className="text-xs text-muted-foreground wrap-anywhere">
        {["Private", TITLES[agent], name].filter(Boolean).join(" · ")}
        {run?.mode ? <> · <span className={run.mode === "live" ? "font-medium text-live" : "font-medium"}>{MODE_TEXT[run.mode]}</span></> : null}
        {" · not added to this chat"}
      </p>
      {complete ? null : (
        <div role="group" aria-label="Choose what to read" className="flex flex-col gap-2">
          <p>
            {agent === "portfolio" ? "Only live holdings can be checked. Practice positions are not covered."
              : pickStrategy ? "Which strategy, and in which mode?" : "Which mode?"}
          </p>
          {pickStrategy && choices?.length ? (
            <select
              aria-label="Strategy"
              value={picked}
              disabled={busy}
              onChange={(e) => {
                // The answer on screen belongs to the strategy it was asked for.
                onPick(null);
                setPicked(e.target.value);
                setRun(null);
                setResult(null);
                setError(null);
              }}
              className="h-11 max-w-full self-start rounded-md border bg-card px-1.5 lg:h-8"
            >
              <option value="" disabled>Choose a strategy</option>
              {choices.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          ) : null}
          {pickStrategy && !choices && !choiceError ? <p role="status" className="text-muted-foreground">Loading strategies…</p> : null}
          {pickStrategy && choices?.length === 0 ? <p className="text-muted-foreground">No strategies were found.</p> : null}
          {choiceError ? (
            <p role="alert" className="flex flex-wrap items-center gap-2 text-warn">
              {choiceError}
              <button type="button" onClick={() => { setChoiceError(null); void loadChoices(); }} className={btn}>Try again</button>
            </p>
          ) : null}
          {pickStrategy && !choices?.length ? null : (
            <div className="flex flex-wrap gap-1.5">
              {(given ? [given] : MODES[agent]).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  aria-pressed={run?.mode === mode}
                  disabled={busy || (pickStrategy && !picked)}
                  onClick={() => go(newRun(mode, agent === "strategy" ? (strategyId ?? picked) : undefined))}
                  className={btn}
                >
                  {agent === "portfolio" ? "Check live holdings" : MODE_TEXT[mode]}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      {busy ? <p role="status" className="text-muted-foreground">Reading your records…</p> : null}
      {error && run ? (
        <p role="alert" className="flex flex-wrap items-center gap-2 text-warn">
          {error}
          {/* The same message ID, so a question that did arrive is not asked twice. */}
          <button type="button" onClick={() => go(run)} className={btn}>Try again</button>
        </p>
      ) : null}
      {result ? <ResultBody result={result} /> : null}
      {link}
    </section>
  );
}
