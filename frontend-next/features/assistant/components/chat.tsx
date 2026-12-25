"use client";

import Link from "next/link";
import { History, MessageSquarePlus, Plus, Send, Square, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode, type RefObject, type SyntheticEvent } from "react";

import { isFilterList } from "@/features/assistant/components/analysis-fields";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { Follow } from "@/features/assistant/components/follow";
import { LOCAL_PLACES, LocalAnswer } from "@/features/assistant/components/local-answer";
import { ModelNotice, ModelPicker } from "@/features/assistant/components/model-picker";
import { NiftyReport } from "@/features/assistant/components/report";
import { canNote, ResearchNote } from "@/features/assistant/components/research-note";
import { PLACES, WorkflowComposer } from "@/features/assistant/components/workflows";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { ResultsPreference, SavedPreferences } from "@/features/assistant/components/preference";
import type { LocalTool, Skill, Turn } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const SKILLS: { value: Skill; label: string }[] = [
  { value: "nifty", label: "NIFTY brief" },
  { value: "breadth", label: "Breadth" },
  { value: "events", label: "Events" },
  { value: "news", label: "News" },
];
/** Sent when the user has not picked an instrument, so it is not shown as a choice they made. */
const DEFAULT_SCOPE = "NIFTY";
const SCOPES = [DEFAULT_SCOPE, "BANKNIFTY"];
export const chipButton = "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-[13px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring";
const button = chipButton;
/** Composer controls, tall enough to tap on a phone. */
const tap = cn(button, "h-auto min-h-11 disabled:opacity-50 lg:min-h-8");

/** Questions the server can answer even without the chat model, kept under More options. */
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
const AGENTS: Record<string, string> = {
  market: "Market", news: "News", options: "Options", screener: "Screener", research: "Research",
  strategy: "Strategy", portfolio: "Portfolio", journal: "Journal", automation: "Automation",
};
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

const BULLET = /^\s*[-*•]\s+/;
/** Bold and headings are the only inline markup. Everything else, links included, stays literal text. */
const inline = (text: string) =>
  text.replace(/^#{1,6}\s+(.+)$/gm, "**$1**").split(/\*\*(.+?)\*\*/g).map((part, i) => (i % 2 ? <strong key={i} className="font-semibold">{part}</strong> : part));

/** An answer as paragraphs and bullet lists. Single line breaks are kept. */
function Answer({ text }: Readonly<{ text: string }>) {
  const blocks: { list: boolean; lines: string[] }[] = [];
  let open = false;
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) {
      open = false;
      continue;
    }
    const list = BULLET.test(line);
    const last = blocks.at(-1);
    if (open && last?.list === list) last.lines.push(line);
    else blocks.push({ list, lines: [line] });
    open = true;
  }
  return (
    <div className="flex max-w-prose flex-col gap-2.5 text-sm leading-relaxed wrap-anywhere">
      {blocks.map(({ list, lines }, i) => list
        ? <ul key={i} className="flex list-disc flex-col gap-1 pl-5">{lines.map((line, j) => <li key={j}>{inline(line.replace(BULLET, ""))}</li>)}</ul>
        : <p key={i} className="whitespace-pre-wrap">{inline(lines.join("\n"))}</p>)}
    </div>
  );
}

/** One short line on who helped. A plain reply from the selected model needs none. */
function provenance(turn: Turn, selected: string | null): string {
  // A private answer states its own source: nothing private was checked for this turn itself.
  const agents = (turn.agents ?? []).filter((slug) => Object.hasOwn(AGENTS, slug) && slug !== turn.local_tool?.agent).map((slug) => AGENTS[slug]);
  const picked = (turn.explained_by === "deepseek" || turn.explained_by === "model");
  return [
    agents.length ? `Checked with ${agents.join(", ")}` : "",
    picked ? `Facts selected by ${turn.model ?? "DeepSeek"}` : turn.explained_by === "local" ? "Local summary" : "",
    !picked && turn.model && (agents.length || turn.model !== selected) ? turn.model : "",
  ].filter(Boolean).join(" · ");
}

type Choice = { origin: string; thread: string; tool: LocalTool };
type TurnViewProps = Readonly<{
  choice: Choice | null;
  onPick: (choice: Choice | null) => void;
  turn: Turn; latest: boolean; model: string | null; follow: boolean; workflows: boolean; onWorkflow: (text: string) => void;
  /** Set on the latest turn when it went unanswered. */
  onAgain?: () => void;
}>;

function TurnView({ turn, latest, choice, onPick, model, follow, workflows, onWorkflow, onAgain }: TurnViewProps) {
  // The private panel brings its own link and schedule draft, so those are not offered twice.
  const local = turn.local_tool && Object.hasOwn(LOCAL_PLACES, turn.local_tool.agent) ? turn.local_tool : null;
  // Only a server-identified follow-up can reuse a choice. The selection stays in this browser.
  const origin = turn.local_origin || turn.message_id;
  const inherited = latest && local && !local.clarify && choice?.origin === turn.local_origin &&
    choice?.thread === turn.thread_id && choice.tool.agent === local.agent ? choice.tool : null;
  const drafted = local?.agent === "automation" && local.action === "draft" && !local.clarify;
  const prefill = workflows && !drafted ? (turn.workflow_request ?? (turn.skill === "nifty" && turn.report ? "NIFTY 50 report every morning" : null)) : null;
  // Only a name this page knows becomes a link. Nothing from the server is used as an address.
  const place = turn.open && Object.prototype.hasOwnProperty.call(PLACES, turn.open) ? PLACES[turn.open] : null;
  const source = provenance(turn, model);
  return (
    <li className="flex flex-col gap-2">
      <div className="max-w-[85%] self-end rounded-lg bg-secondary px-3 py-2 text-sm wrap-anywhere whitespace-pre-wrap">
        {turn.text}
        <span className="mt-0.5 block text-xs text-dim">
          {turn.skill === "conversation" || local ? "" : `${turn.scope} · `}{istTime(turn.created_at)}
        </span>
      </div>
      <Answer text={turn.answer} />
      {source ? <p className="text-xs text-dim wrap-anywhere">{source}</p> : null}
      {onAgain ? <button type="button" onClick={onAgain} className={cn(button, "self-start")}>Ask again</button> : null}
      {local ? <LocalAnswer
        turn={turn}
        tool={{ ...inherited, ...local }}
        latest={latest}
        onPick={(tool) => { if (latest) onPick(tool ? { origin, thread: turn.thread_id, tool } : null); }}
      /> : null}
      {place && !local ? <Link href={place.href} className={cn(button, "self-start")}>{place.label}</Link> : null}
      {turn.analysis_gap ? (
        <p className="text-[13px] text-muted-foreground">To try again, name NIFTY 50 or one of its sectors, a period such as 15 minutes, and gainers or losers.</p>
      ) : null}
      {turn.strategy_id && local?.agent !== "strategy" ? (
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
  /** More for the options panel, below the scope. `close` folds the panel away. */
  options?: (close: () => void) => ReactNode;
  /** What to offer in view while AI is unavailable. */
  fallback?: ReactNode;
  /** Always say which chat this continues, for a page that does not show the chat itself. */
  showFollow?: boolean;
  className?: string;
}>;

/** The one question box: message, model and a single options panel. Used by the conversation and by Today. */
export function QuestionBox({ text, onText, onSent, inputRef, options, fallback, showFollow = false, className }: QuestionBoxProps) {
  const a = useAssistant();
  const id = useId();
  const [open, setOpen] = useState(false);
  const toggleId = `${id}-toggle`;
  if (!a?.status) return null;
  const { status, scope, outgoing } = a;
  const busy = Boolean(outgoing && !outgoing.failure);
  const blocked = !text.trim() || busy || a.modelGone;
  const last = a.turns.filter((t) => t.thread_id === a.threadId).at(-1);
  const moved = last && last.skill !== "conversation" && last.scope !== scope;
  const windows = last?.scope === scope && last.recipe?.analysis === "movement" ? last.recipe.windows : null;

  const close = () => {
    setOpen(false);
    document.getElementById(toggleId)?.focus();
  };
  function submit(event: Pick<FormEvent, "preventDefault">) {
    event.preventDefault();
    if (!a || blocked) return;
    a.send(text.trim());
    onText("");
    setOpen(false);
    onSent?.();
  }

  return (
    <form
      onSubmit={submit}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open) return;
        e.stopPropagation(); // folds the options, not the whole panel
        close();
      }}
      className={cn("flex flex-col gap-2", className)}
    >
      <ModelNotice>{fallback}</ModelNotice>
      {last && !busy && (moved || showFollow || windows?.length) ? (
        <p className="text-xs text-muted-foreground">
          {moved ? `Now asking about ${scope}. Previous ${last.scope} filters cleared.`
            : windows?.length ? `${scope} · Last ${windows.map((n) => `${n} min`).join(", ")}`
            : `Continues your chat from ${istTime(last.created_at)}.`}{" "}
          <button type="button" onClick={a.newChat} className="underline underline-offset-2 hover:text-foreground">Start fresh</button>
        </p>
      ) : null}
      {open ? (
        <div id={`${id}-options`} role="group" aria-label="Options" className="flex max-h-[45dvh] flex-col gap-3 overflow-y-auto rounded-lg border bg-card p-3 text-[13px]">
          <div className="flex items-center gap-2">
            <label htmlFor={`${id}-scope`} className="text-muted-foreground">Scope</label>
            <select
              id={`${id}-scope`}
              value={scope}
              onChange={(e) => a.setScope(e.target.value)}
              className="h-11 min-w-0 rounded-md border bg-card px-1.5 text-[13px] lg:h-8"
            >
              {(SCOPES.includes(scope) ? SCOPES : [...SCOPES, scope]).map((s) => <option key={s}>{s}</option>)}
            </select>
          </div>
          {options?.(close)}
          <p className="text-xs text-dim">
            The AI model may receive your question, scope, recent public conversation and selected public market figures.{status.jev ? " Only public headlines go to Jev, for classification." : ""}
          </p>
        </div>
      ) : null}
      <div className="flex flex-col rounded-xl border bg-card focus-within:ring-2 focus-within:ring-ring">
        <label className="sr-only" htmlFor={`${id}-text`}>Message</label>
        {/* 16px on a phone, so focusing does not zoom the page. */}
        <textarea
          id={`${id}-text`}
          ref={inputRef}
          value={text}
          rows={1}
          maxLength={800}
          aria-describedby={`${id}-privacy`}
          placeholder="Message the assistant…"
          onChange={(e) => onText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
          }}
          className="field-sizing-content max-h-40 min-h-11 w-full resize-none bg-transparent px-3 pt-2.5 pb-1 text-base outline-none lg:text-sm"
        />
        <div className="flex flex-wrap items-center gap-1.5 p-1.5">
          <button
            id={toggleId}
            type="button"
            aria-label="More options"
            title="More options"
            aria-expanded={open}
            aria-controls={open ? `${id}-options` : undefined}
            onClick={() => setOpen(!open)}
            className={cn(tap, "min-w-11 justify-center border-transparent lg:min-w-8", open && "bg-secondary text-foreground")}
          >
            <Plus className="size-4" aria-hidden />
          </button>
          {scope !== DEFAULT_SCOPE ? (
            <button type="button" aria-label={`About ${scope}, remove`} onClick={() => a.setScope(DEFAULT_SCOPE)} className={tap}>
              About {scope}
              <X className="size-3" aria-hidden />
            </button>
          ) : null}
          <div className="ml-auto flex min-w-0 items-center gap-1.5">
            <ModelPicker />
            <button
              type="submit"
              disabled={blocked}
              className="inline-flex h-11 shrink-0 items-center gap-1.5 rounded-md bg-primary px-3 text-[13px] font-medium text-primary-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 lg:h-8"
            >
              <Send className="size-3.5" aria-hidden />
              Send
            </button>
          </div>
        </div>
      </div>
      <p id={`${id}-privacy`} className="text-xs text-dim">
        The AI model may see what you type. Leave out account details;{" "}
        <Link href="/assistant?tab=tools" className="underline underline-offset-2">Ask Journal</Link> stays on this server.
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
  const [choice, setChoice] = useState<Choice | null>(null);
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
  const examples = scope === "NIFTY" && (!text.trim() || EXAMPLES.includes(text));
  /** Fills the box and folds the list away, so the answer and the draft are both in view. */
  const pick = (question: string, from: HTMLElement) => {
    setText(question);
    from.closest("details")?.removeAttribute("open");
    input.current?.focus();
  };
  // This list scrolls with the conversation. Opening it brings it into view and is not read out as a new message.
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

  const openFlow = (text: string) => setFlow((old) => ({ key: (old?.key ?? 0) + 1, text }));
  // The brief is a direct source read, so it always asks about NIFTY, whatever scope is selected.
  const direct = (s: { value: Skill; label: string }) => {
    setShowAll(false); // a question is answered in the conversation, not in History
    if (s.value === "nifty") a.send("NIFTY 50 brief", s.value, "NIFTY");
    else a.send(s.label, s.value);
  };
  const checks = (close?: () => void) => (
    <>
      {SKILLS.map((s) => <button key={s.value} type="button" disabled={busy} onClick={() => { close?.(); direct(s); }} className={tap}>{s.label}</button>)}
      {status.watches ? <button type="button" onClick={() => { close?.(); openFlow(""); }} className={tap}>New schedule</button> : null}
    </>
  );
  const options = (close: () => void) => (
    <>
      {status.chat || last?.local_tool ? (
        <div className="flex flex-col gap-1.5">
          <p className="text-muted-foreground">Quick checks</p>
          <div className="flex flex-wrap gap-1.5">{checks(close)}</div>
        </div>
      ) : null}
      {examples ? (
        <details>
          <summary className="min-h-11 cursor-pointer py-2 text-muted-foreground hover:text-foreground lg:min-h-0 lg:py-0">Try a question</summary>
          <p className="mt-1.5 text-xs text-muted-foreground">Pick one to edit it. Nothing is sent until you press Send.</p>
          <ul className="divide-y">
            {EXAMPLES.map((question) => (
              <li key={question}>
                <button type="button" onClick={(e) => { close(); pick(question, e.currentTarget); }} className="min-h-11 w-full rounded-sm py-1.5 text-left text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0">
                  {question}
                </button>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      <div className="flex flex-wrap items-center gap-1.5">
        {showAll ? null : (
          <button type="button" onClick={() => { setShowAll(true); close(); }} className={tap}>
            <History className="size-3.5" aria-hidden />
            History
          </button>
        )}
        {a.turns.length ? (
          <button
            type="button"
            onClick={async () => {
              if (!confirmClear) return setConfirmClear(true);
              const cleared = await a.clear();
              setClearFailed(!cleared);
              setConfirmClear(false);
              if (!cleared) return;
              setShowAll(false);
              close();
            }}
            onBlur={() => setConfirmClear(false)}
            className={tap}
          >
            {confirmClear ? "Confirm: delete all history" : "Clear history"}
          </button>
        ) : null}
        {clearFailed ? <span role="alert" className="text-warn">Could not clear history.</span> : null}
      </div>
    </>
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-center gap-1.5 border-b px-3 py-2">
        {/* The page has its own heading; the panel does not. */}
        <h2 className={cn("text-sm font-semibold", !onClose && !showAll && "sr-only")}>{showAll ? "History" : "Assistant"}</h2>
        <div className="ml-auto flex items-center gap-1.5">
          {showAll ? <button type="button" onClick={() => setShowAll(false)} className={button}>Back to chat</button> : null}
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
        </div>
      </header>

      <div role="log" aria-live="polite" aria-label="Conversation" className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-3 py-3">
        {a.loadError ? <p role="status" className="text-[13px] text-warn">Earlier history could not be loaded.</p> : null}
        {showAll ? <SavedPreferences /> : null}
        <ul ref={list} className="flex flex-col gap-5">
          {visible.map((turn) => (
            <TurnView
              key={turn.message_id}
              turn={turn}
              latest={turn === last}
              choice={choice}
              onPick={setChoice}
              model={a.model}
              follow={status.watches}
              workflows={status.watches}
              onWorkflow={openFlow}
              onAgain={turn === last && turn.skill === "unsupported" && !turn.open && !turn.strategy_id && !turn.local_tool && !turn.analysis_gap && !outgoing && !a.modelGone
                ? () => { setShowAll(false); a.send(turn.text, undefined, turn.scope); }
                : undefined}
            />
          ))}
          {outgoing ? (
            <li className="flex flex-col gap-2">
              <div className="max-w-[85%] self-end rounded-lg bg-secondary px-3 py-2 text-sm wrap-anywhere whitespace-pre-wrap">{outgoing.text}</div>
              {outgoing.failure ? (
                <p role="alert" className="flex flex-wrap items-center gap-2 text-[13px] text-warn">
                  {outgoing.failure}
                  <button type="button" disabled={a.modelGone && !outgoing.skill} onClick={() => { setShowAll(false); a.retry(); }} className={cn(button, "disabled:opacity-50")}>Retry</button>
                </p>
              ) : (
                <p role="status" className="flex items-center gap-2 text-[13px] text-muted-foreground">
                  {outgoing.skill ? `Checking ${outgoing.scope}…` : "Thinking…"}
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
        options={options}
        fallback={last?.local_tool ? null : checks()}
      />
    </div>
  );
}
