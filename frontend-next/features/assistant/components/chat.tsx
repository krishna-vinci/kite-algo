"use client";

import Link from "next/link";
import { History, MessageSquarePlus, Send, Square, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { Follow } from "@/features/assistant/components/follow";
import { NiftyReport } from "@/features/assistant/components/report";
import { WorkflowComposer } from "@/features/assistant/components/workflows";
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

function TurnView({ turn, follow, workflows, onWorkflow }: Readonly<{ turn: Turn; follow: boolean; workflows: boolean; onWorkflow: (text: string) => void }>) {
  const prefill = workflows ? (turn.workflow_request ?? (turn.skill === "nifty" && turn.report ? "NIFTY 50 report every morning" : null)) : null;
  return (
    <li className="flex flex-col gap-2">
      <div className="self-end rounded-lg bg-secondary px-3 py-2 text-[13px]">
        {turn.text}
        <span className="mt-0.5 block text-xs text-dim">
          {turn.scope} · {istTime(turn.created_at)}
        </span>
      </div>
      <p className="text-sm whitespace-pre-wrap">{turn.answer}</p>
      {turn.card ? <Evidence card={turn.card} /> : null}
      {turn.report ? <NiftyReport report={turn.report} /> : null}
      {prefill ? (
        <button type="button" onClick={() => onWorkflow(prefill)} className={cn(button, "h-auto min-h-7 self-start py-1 text-left")}>
          {turn.workflow_request ? "Preview workflow" : "Schedule"}: {prefill}
        </button>
      ) : null}
      {follow && turn.watch ? <Follow watch={turn.watch} /> : null}
      {turn.skill === "news" ? <ResultsPreference scope={turn.scope} /> : null}
    </li>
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
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!autoFocus) return;
    const before = document.activeElement as HTMLElement | null;
    input.current?.focus();
    return () => before?.focus?.();
  }, [autoFocus]);
  useEffect(() => {
    const log = end.current?.parentElement;
    if (log) log.scrollTop = showAll ? 0 : log.scrollHeight;
  }, [a?.turns, a?.outgoing, showAll]);

  if (!a || !a.status) return null;
  const { status, scope, outgoing } = a;
  const visible = showAll ? a.turns : a.turns.filter((t) => t.thread_id === a.threadId);
  const busy = Boolean(outgoing && !outgoing.failure);

  const openFlow = (text: string) => setFlow({ key: Date.now(), text });
  // The brief is a direct source read, so it always asks about NIFTY, whatever scope is selected.
  const direct = (s: { value: Skill; label: string }) =>
    s.value === "nifty" ? a.send("NIFTY 50 brief", s.value, "NIFTY") : a.send(s.label, s.value);
  const flowChip = status.watches ? (
    <button type="button" onClick={() => openFlow("")} className={button}>Workflow</button>
  ) : null;

  function submit(event: Pick<FormEvent, "preventDefault">) {
    event.preventDefault();
    if (!a || !text.trim() || busy) return;
    a.send(text.trim());
    setText("");
    input.current?.focus();
  }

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
          <p role="status" className="text-[13px] text-muted-foreground">Chat is unavailable. You can still check a source directly.</p>
        ) : visible.length === 0 && !outgoing ? (
          <p className="text-[13px] text-muted-foreground">Ask a factual question about {scope}. Answers show the evidence behind them.</p>
        ) : null}
        {a.loadError ? <p role="status" className="text-[13px] text-warn">Earlier history could not be loaded.</p> : null}
        {showAll ? <SavedPreferences /> : null}
        <ul className="flex flex-col gap-4">
          {visible.map((turn) => <TurnView key={turn.message_id} turn={turn} follow={status.watches} workflows={status.watches} onWorkflow={openFlow} />)}
          {outgoing ? (
            <li className="flex flex-col gap-2">
              <div className="self-end rounded-lg bg-secondary px-3 py-2 text-[13px]">{outgoing.text}</div>
              {outgoing.failure ? (
                <p role="alert" className="flex flex-wrap items-center gap-2 text-[13px] text-warn">
                  {outgoing.failure}
                  <button type="button" onClick={a.retry} className={button}>Retry</button>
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
        {flow && status.watches ? <WorkflowComposer key={flow.key} initial={flow.text} onClose={() => setFlow(null)} /> : null}
        <div ref={end} />
      </div>

      {!status.chat ? (
        <div className="flex flex-wrap gap-2 border-t p-3">
          {SKILLS.map((s) => <button key={s.value} type="button" className={button} disabled={busy} onClick={() => direct(s)}>{s.label}</button>)}
          {flowChip}
        </div>
      ) : (
        <form onSubmit={submit} className="flex flex-col gap-2 border-t p-3">
          <div className="flex flex-wrap items-center gap-1.5">
            <label className="sr-only" htmlFor="assistant-scope">Scope</label>
            <select
              id="assistant-scope"
              value={scope}
              onChange={(e) => a.setScope(e.target.value)}
              className="h-7 rounded-md border bg-card px-1.5 text-[13px]"
            >
              {(SCOPES.includes(scope) ? SCOPES : [...SCOPES, scope]).map((s) => <option key={s}>{s}</option>)}
            </select>
            {SKILLS.map((s) => (
              <button key={s.value} type="button" disabled={busy} onClick={() => direct(s)} className={button}>
                {s.label}
              </button>
            ))}
            {flowChip}
          </div>
          <p id="assistant-privacy" className="text-xs text-dim">
            Questions, scope and the previous topic are sent to DeepSeek.{status.jev ? " Only public headlines go to Jev, for classification." : ""}{" "}
            Do not type positions, balances or journal details here: use{" "}
            <Link href="/assistant?tab=tools" className="underline underline-offset-2">Ask Journal</Link>, which stays local.
          </p>
          <div className="flex items-end gap-2">
            <label className="sr-only" htmlFor="assistant-text">Ask about {scope}</label>
            <textarea
              id="assistant-text"
              ref={input}
              value={text}
              rows={2}
              maxLength={800}
              aria-describedby="assistant-privacy"
              placeholder={`Ask about ${scope}…`}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
              }}
              className="min-h-14 flex-1 resize-none rounded-md border bg-card px-2.5 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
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
        </form>
      )}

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
