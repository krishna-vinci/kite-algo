"use client";

import Link from "next/link";
import { History, MessageSquarePlus, Send, Square, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode, type RefObject, type SyntheticEvent } from "react";

import { isFilterList } from "@/features/assistant/components/analysis-fields";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { Follow } from "@/features/assistant/components/follow";
import { NiftyReport } from "@/features/assistant/components/report";
import { canNote, ResearchNote } from "@/features/assistant/components/research-note";
import { PLACES, WorkflowComposer } from "@/features/assistant/components/workflows";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { ResultsPreference, SavedPreferences } from "@/features/assistant/components/preference";
import type { Skill, Turn } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const SKILLS: { value: Skill; label: string }[] = [
  { value: "nifty", label: "NIFTY brief" },
  { value: "breadth", label: "Breadth" },
  { value: "events", label: "Events" },
  { value: "news", label: "News" },
];
const SCOPES = ["NIFTY", "BANKNIFTY"];
export const chipButton = "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-[13px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring";
const button = chipButton;

/** Questions the server can answer even without the chat model, offered in an empty NIFTY chat. */
const EXAMPLES = [
  "How many NIFTY 50 stocks gained in the last hour?",
  "Investigate NIFTY 50 breadth and what drove the last hour",
  "NIFTY 50 price velocity over 15 minutes, 1 hour, 2 hours, 5 hours",
  "NIFTY 50 IT stocks EMA 8, 16, 50 and RSI 14",
  "When is the next NSE session?",
  "Show Zerodha bulletins",
];
const MOST_POINTS = "Which of those contributed the most points?";
const NEW_PERIOD = "Make that 30 minutes";
const SUMMARISE = "Summarise this";
const EXPLAINED = { deepseek: "Facts selected by DeepSeek", local: "Local summary" };
const istDay = (at: number) => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(at);
const isToday = (at: number) => istDay(at) === istDay(Date.now());

/** What the server can answer next from this turn's own stocks, or null when it is not a NIFTY movement or technical result. */
function nextQuestions(turn: Turn | undefined, scope: string) {
  const recipe = turn?.recipe;
  const table = turn?.card?.table;
  if (!turn || turn.analysis_gap || scope !== "NIFTY" || turn.scope !== scope) return null;
  if (recipe?.kind !== "analysis" || !table?.rows?.length) return null;
  const { columns, rows } = table;
  const movement = recipe.analysis === "movement" && recipe.windows?.length > 0 && columns.includes("Stock");
  if (!movement && !(recipe.analysis === "technicals" && columns.includes("Symbol"))) return null;

  /** At least one stock has a known value in every one of these columns. Zero is a value. */
  const has = (...names: string[]) => rows.some((row) => names.every((name) => !/^(unknown)?$/i.test(String(row[columns.indexOf(name)] ?? ""))));
  const hasAny = (pattern: RegExp) => columns.some((name) => pattern.test(name) && has(name));
  const cutoff = Date.parse(turn.card?.as_of ?? "");
  const emas = columns.filter((name) => /^EMA \d+$/.test(name));
  const points = hasAny(/^Points \(\d+\)$/);
  const rsi = hasAny(/^RSI \d+$/);
  // The last item is the saved filter that already answers the question.
  const questions: [string, boolean, string?][] = movement ? [
    // An older result keeps its own cutoff, so "today" would be the wrong day.
    ["Which of those are still down today?", has("Day %") && Number.isFinite(cutoff) && isToday(cutoff), "day_down"],
    ["Which of those reversed up?", has("Motion"), "reversed_up"],
    ["Which of those are rising faster?", has("Motion"), "rising_faster"],
    ["Which of those have rising volatility?", has("Volatility %", "Prior volatility %"), "volatility_up"],
    ["Which of those have RSI above 60?", !!recipe.include_daily && rsi, "rsi_gt_60"],
    ["Which of those have bullish EMA alignment?", !!recipe.include_daily && has("EMA alignment"), "ema_stack"],
    [MOST_POINTS, has("Est. points")],
  ] : [
    ["Which of those are above all their EMAs?", emas.length > 0 && has("Close", ...emas), "above_emas"],
    ["Which of those have bullish EMA alignment?", has("EMA alignment"), "ema_stack"],
    ["Which of those have bearish EMA alignment?", has("EMA alignment")],
    ["Which of those have RSI above 60?", rsi, "rsi_gt_60"],
    ["Which of those have RSI below 40?", rsi, "rsi_lt_40"],
    [MOST_POINTS, points],
    ["Which of those were the biggest drags?", points],
  ];
  const same = Number.isNaN(cutoff) ? [] : questions.filter(([text, known, filter]) => known && text !== turn.text && !(filter && recipe.filters?.includes(filter))).map(([text]) => text);
  // Minutes apply only to intraday movement. Technicals use daily sessions.
  const fresh = movement && !recipe.windows.includes(30) ? [NEW_PERIOD] : [];
  return same.length || fresh.length ? { same, fresh } : null;
}

function TurnView({ turn, follow, workflows, onWorkflow }: Readonly<{ turn: Turn; follow: boolean; workflows: boolean; onWorkflow: (text: string) => void }>) {
  const prefill = workflows ? (turn.workflow_request ?? (turn.skill === "nifty" && turn.report ? "NIFTY 50 report every morning" : null)) : null;
  // Only a name this page knows becomes a link. Nothing from the server is used as an address.
  const place = turn.open && Object.prototype.hasOwnProperty.call(PLACES, turn.open) ? PLACES[turn.open] : null;
  return (
    <li className="flex flex-col gap-2">
      <div className="self-end rounded-lg bg-secondary px-3 py-2 text-[13px]">
        {turn.text}
        <span className="mt-0.5 block text-xs text-dim">
          {turn.scope} · {istTime(turn.created_at)}
        </span>
      </div>
      <p className="text-sm whitespace-pre-wrap">{turn.answer}</p>
      {turn.explained_by && Object.hasOwn(EXPLAINED, turn.explained_by) ? <p className="text-xs text-dim">{EXPLAINED[turn.explained_by]}</p> : null}
      {place ? <Link href={place.href} className={cn(button, "self-start")}>{place.label}</Link> : null}
      {turn.analysis_gap ? (
        <p className="text-[13px] text-muted-foreground">To try again, name NIFTY 50 or one of its sectors, a period such as 15 minutes, and gainers or losers.</p>
      ) : null}
      {turn.strategy_id ? (
        <Link href={`/strategies/${encodeURIComponent(turn.strategy_id)}?ask=1#ask-strategy`} className={cn(button, "self-start")}>
          Ask about this strategy
        </Link>
      ) : null}
      {turn.card ? <Evidence card={turn.card} compact={Boolean(turn.card.table)} /> : null}
      {turn.report ? <NiftyReport report={turn.report} /> : null}
      {canNote(turn) ? <ResearchNote key={turn.message_id} turn={turn} /> : null}
      {/* A filter this page does not know could not be reviewed there, so nothing is offered. */}
      {workflows && turn.recipe?.kind === "analysis" && isFilterList(turn.recipe.filters ?? []) ? (
        <Link href={`/alerts/screeners?draft=${encodeURIComponent(JSON.stringify(turn.recipe))}`} className={cn(button, "self-start")}>
          Save to Screeners
        </Link>
      ) : null}
      {prefill ? (
        <button type="button" onClick={() => onWorkflow(prefill)} className={cn(button, "h-auto min-h-7 self-start py-1 text-left")}>
          {turn.workflow_request ? "Preview schedule" : "Schedule"}: {prefill}
        </button>
      ) : null}
      {follow && turn.watch ? <Follow watch={turn.watch} /> : null}
      {turn.skill === "news" ? <ResultsPreference scope={turn.scope} /> : null}
    </li>
  );
}

type QuestionBoxProps = Readonly<{
  text: string;
  onText: (text: string) => void;
  /** Called after a question is handed to the conversation. */
  onSent?: () => void;
  inputRef?: RefObject<HTMLTextAreaElement | null>;
  /** Extra controls beside the scope. */
  tools?: ReactNode;
  /** Always say which chat this continues, for a page that does not show the chat itself. */
  showFollow?: boolean;
  className?: string;
}>;

/** The one question box: scope, message and what leaves this server. Used by the conversation and by Today. */
export function QuestionBox({ text, onText, onSent, inputRef, tools, showFollow = false, className }: QuestionBoxProps) {
  const a = useAssistant();
  const id = useId();
  if (!a?.status) return null;
  const { status, scope, outgoing } = a;
  const busy = Boolean(outgoing && !outgoing.failure);
  const last = a.turns.filter((t) => t.thread_id === a.threadId).at(-1);
  const moved = last && last.scope !== scope;
  const windows = !moved && last?.recipe?.analysis === "movement" ? last.recipe.windows : null;

  function submit(event: Pick<FormEvent, "preventDefault">) {
    event.preventDefault();
    if (!a || !text.trim() || busy) return;
    a.send(text.trim());
    onText("");
    onSent?.();
  }

  return (
    <form onSubmit={submit} className={cn("flex flex-col gap-2", className)}>
      {last && !busy && (moved || showFollow || windows?.length) ? (
        <p className="text-xs text-muted-foreground">
          {moved ? `Now asking about ${scope}. Previous ${last.scope} filters cleared.`
            : windows?.length ? `${scope} · Last ${windows.map((n) => `${n} min`).join(", ")}`
            : `Follows your ${last.scope} question from ${istTime(last.created_at)}.`}{" "}
          <button type="button" onClick={a.newChat} className="underline underline-offset-2 hover:text-foreground">Start fresh</button>
        </p>
      ) : null}
      <div className="flex flex-wrap items-start gap-1.5">
        <label className="sr-only" htmlFor={`${id}-scope`}>Scope</label>
        <select
          id={`${id}-scope`}
          value={scope}
          onChange={(e) => a.setScope(e.target.value)}
          className="h-7 rounded-md border bg-card px-1.5 text-[13px]"
        >
          {(SCOPES.includes(scope) ? SCOPES : [...SCOPES, scope]).map((s) => <option key={s}>{s}</option>)}
        </select>
        {tools}
      </div>
      <div className="flex items-end gap-2">
        <label className="sr-only" htmlFor={`${id}-text`}>Ask about {scope}</label>
        <textarea
          id={`${id}-text`}
          ref={inputRef}
          value={text}
          rows={2}
          maxLength={800}
          aria-describedby={`${id}-privacy`}
          placeholder={`Ask about ${scope}…`}
          onChange={(e) => onText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
          }}
          className="min-h-14 min-w-0 flex-1 resize-none rounded-md border bg-card px-2.5 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
        <button
          type="submit"
          disabled={!text.trim() || busy}
          className="inline-flex h-9 items-center gap-1.5 rounded-md bg-primary px-3 text-[13px] font-medium text-primary-foreground disabled:opacity-50"
        >
          <Send className="size-3.5" aria-hidden />
          Send
        </button>
      </div>
      <p id={`${id}-privacy`} className="text-xs text-dim">
        DeepSeek may receive your question, scope, previous topic and selected public market figures.{status.jev ? " Only public headlines go to Jev, for classification." : ""}{" "}
        Do not type positions, balances or journal details here: use{" "}
        <Link href="/assistant?tab=tools" className="underline underline-offset-2">Ask Journal</Link>, which stays local.
      </p>
    </form>
  );
}

type ChatProps = Readonly<{
  /** Shows a Close button (the docked or overlay panel). */
  onClose?: () => void;
  /** Extra header controls, before Close. */
  headerExtra?: ReactNode;
  /** Focus the message box on mount and give focus back on unmount (the panel, not the page). */
  autoFocus?: boolean;
}>;

/** The conversation: log, composer and history. Shared by the chart panel and the Assistant page, on the same thread. */
export function AssistantChat({ onClose, headerExtra, autoFocus = false }: ChatProps) {
  const a = useAssistant();
  const [text, setText] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [flow, setFlow] = useState<{ key: number; text: string } | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [clearFailed, setClearFailed] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const list = useRef<HTMLUListElement>(null);

  useEffect(() => {
    if (!autoFocus) return;
    const before = document.activeElement as HTMLElement | null;
    input.current?.focus();
    return () => before?.focus?.();
  }, [autoFocus]);
  useEffect(() => {
    // The newest question at the top, so a long answer is read from its start. A short one still ends at the bottom.
    const log = list.current?.parentElement;
    const latest = list.current?.lastElementChild as HTMLElement | null | undefined;
    if (log) log.scrollTop = showAll || !latest ? 0 : latest.offsetTop - log.offsetTop;
  }, [a?.turns, a?.outgoing, showAll]);

  if (!a || !a.status) return null;
  const { status, scope, outgoing } = a;
  const visible = showAll ? a.turns : a.turns.filter((t) => t.thread_id === a.threadId);
  const busy = Boolean(outgoing && !outgoing.failure);

  const last = a.turns.filter((t) => t.thread_id === a.threadId).at(-1);
  const next = showAll || outgoing ? null : nextQuestions(last, scope);
  // Offered only while the box is empty or holds one of these, so a pick never replaces the user's own words.
  const free = !text.trim() || [SUMMARISE, ...(next?.same ?? []), ...(next?.fresh ?? [])].includes(text);
  const explore = next && free ? next : null;
  // A market card that is not already a summary.
  const summarise = free && !showAll && !outgoing && last?.card && last.scope === scope &&
    (last.skill === "breadth" || last.skill === "analysis") && !last.analysis_gap && !last.explained_by && last.text !== SUMMARISE;
  const examples = scope === "NIFTY" && !last && !outgoing && !showAll && !flow && (!text.trim() || EXAMPLES.includes(text));
  /** Fills the box and folds the list away, so the answer and the draft are both in view. */
  const pick = (question: string, from: HTMLElement) => {
    setText(question);
    from.closest("details")?.removeAttribute("open");
    input.current?.focus();
  };
  // These lists scroll with the conversation. Opening one brings it into view and is not read out as a new message.
  const chooser = {
    "aria-live": "off" as const,
    onToggle: (e: SyntheticEvent<HTMLDetailsElement>) => { if (e.currentTarget.open) e.currentTarget.scrollIntoView?.({ block: "nearest" }); },
  };
  const ideas = (questions: string[]) => (
    <div className="flex flex-wrap gap-1.5">
      {questions.map((question) => (
        <button key={question} type="button" onClick={(e) => pick(question, e.currentTarget)} className={cn(button, "h-auto min-h-7 py-1 text-left")}>
          {question}
        </button>
      ))}
    </div>
  );

  const openFlow = (text: string) => setFlow({ key: Date.now(), text });
  // The brief is a direct source read, so it always asks about NIFTY, whatever scope is selected.
  const direct = (s: { value: Skill; label: string }) => {
    setShowAll(false); // a question is answered in the conversation, not in History
    if (s.value === "nifty") a.send("NIFTY 50 brief", s.value, "NIFTY");
    else a.send(s.label, s.value);
  };
  const flowChip = status.watches ? (
    <button type="button" onClick={() => openFlow("")} className={button}>New schedule</button>
  ) : null;
  const checks = (
    <>
      {SKILLS.map((s) => <button key={s.value} type="button" disabled={busy} onClick={() => direct(s)} className={button}>{s.label}</button>)}
      {flowChip}
    </>
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-center gap-1.5 border-b px-3 py-2">
        <h2 className="mr-auto text-sm font-semibold">Assistant</h2>
        <button type="button" onClick={() => setShowAll(!showAll)} aria-pressed={showAll} className={cn(button, showAll && "bg-secondary text-foreground")}>
          <History className="size-3.5" aria-hidden />
          History
        </button>
        <button type="button" onClick={() => { a.newChat(); setText(""); setShowAll(false); }} className={button}>
          <MessageSquarePlus className="size-3.5" aria-hidden />
          New chat
        </button>
        {headerExtra}
        {onClose ? (
          <button type="button" onClick={onClose} aria-label="Close assistant" className={cn(button, "px-1.5")}>
            <X className="size-3.5" aria-hidden />
          </button>
        ) : null}
      </header>

      <div role="log" aria-live="polite" aria-label="Conversation" className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-3 py-3">
        {!status.chat ? (
          <p role="status" className="text-[13px] text-muted-foreground">AI is unavailable. Screeners and quick checks still work. Chat retries automatically on a new question.</p>
        ) : visible.length === 0 && !outgoing ? (
          <p className="text-[13px] text-muted-foreground">Ask a factual question about {scope}. Answers show the evidence behind them.</p>
        ) : null}
        {a.loadError ? <p role="status" className="text-[13px] text-warn">Earlier history could not be loaded.</p> : null}
        {showAll ? <SavedPreferences /> : null}
        {examples ? (
          <details {...chooser}>
            <summary className={cn(button, "cursor-pointer")}>Try a question</summary>
            <div className="mt-1.5 text-xs text-muted-foreground">
              <p>Pick one to edit it below. Nothing is sent until you press Send.</p>
              <ul className="divide-y">
                {EXAMPLES.map((question) => (
                  <li key={question}>
                    <button type="button" onClick={(e) => pick(question, e.currentTarget)} className="w-full rounded-sm py-1.5 text-left text-[13px] outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
                      {question}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </details>
        ) : null}
        <ul ref={list} className="flex flex-col gap-4">
          {visible.map((turn) => <TurnView key={turn.message_id} turn={turn} follow={status.watches} workflows={status.watches} onWorkflow={openFlow} />)}
          {outgoing ? (
            <li className="flex flex-col gap-2">
              <div className="self-end rounded-lg bg-secondary px-3 py-2 text-[13px]">{outgoing.text}</div>
              {outgoing.failure ? (
                <p role="alert" className="flex flex-wrap items-center gap-2 text-[13px] text-warn">
                  {outgoing.failure}
                  <button type="button" onClick={() => { setShowAll(false); a.retry(); }} className={button}>Retry</button>
                </p>
              ) : (
                <p role="status" className="flex items-center gap-2 text-[13px] text-muted-foreground">
                  Checking {outgoing.scope}…
                  <button type="button" onClick={a.cancel} className={button}>
                    <Square className="size-3" aria-hidden />
                    Cancel
                  </button>
                </p>
              )}
            </li>
          ) : null}
        </ul>
        {summarise ? (
          <button type="button" aria-live="off" onClick={(e) => pick(SUMMARISE, e.currentTarget)} className={cn(button, "self-start")}>
            {SUMMARISE}
          </button>
        ) : null}
        {explore && last ? (
          <details key={last.message_id} {...chooser}>
            <summary className={cn(button, "cursor-pointer")}>Explore this result</summary>
            <div className="mt-1.5 flex flex-col gap-1.5 text-xs text-muted-foreground">
              <p>Pick one to edit it below. Nothing is sent until you press Send.</p>
              {explore.same.length ? <><p>Same stocks, same data as of {istTime(last.card?.as_of ?? "")}</p>{ideas(explore.same)}</> : null}
              {explore.fresh.length ? <><p>Fresh calculation, with a new cutoff time</p>{ideas(explore.fresh)}</> : null}
            </div>
          </details>
        ) : null}
        {flow && status.watches ? <WorkflowComposer key={flow.key} initial={flow.text} onClose={() => setFlow(null)} /> : null}
      </div>

      <QuestionBox
        text={text}
        onText={setText}
        onSent={() => { setShowAll(false); input.current?.focus(); }}
        inputRef={input}
        className="border-t p-3"
        // Without the model these are the main controls, so they stay in view beside the scope.
        tools={!status.chat ? checks : (
          <details className="min-w-0">
            <summary className={cn(button, "cursor-pointer")}>Quick checks</summary>
            <div className="flex flex-wrap gap-1.5 pt-1.5">{checks}</div>
          </details>
        )}
      />

      {a.turns.length ? (
        <footer className="flex items-center gap-2 border-t px-3 py-1.5 text-xs text-dim">
          {clearFailed ? <span role="alert" className="text-warn">Could not clear history.</span> : null}
          <button
            type="button"
            onClick={async () => {
              if (!confirmClear) return setConfirmClear(true);
              setClearFailed(!(await a.clear()));
              setConfirmClear(false);
            }}
            onBlur={() => setConfirmClear(false)}
            className="ml-auto underline underline-offset-2 hover:text-foreground"
          >
            {confirmClear ? "Confirm: delete all history" : "Clear history"}
          </button>
        </footer>
      ) : null}
    </div>
  );
}
