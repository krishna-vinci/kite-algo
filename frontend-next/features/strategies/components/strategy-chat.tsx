"use client";

/** Chat about one resolved strategy scope. Every request, reply and error belongs to the scope it was made in. */

import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { Send } from "lucide-react";

import { randomId } from "@/lib/ids";
import { istTime } from "@/features/assistant/components/evidence";
import { call, RequestError } from "@/features/strategies/lib/strategy-assistant-api";

/** Sent as is with every chat request. Unknown ids are left out, never sent as null. */
export type ChatScope = { mode: string; version_id?: string; job_id?: string; evaluation_id?: string; date?: string };

type Turn = {
  id: string;
  question: string;
  answer: string;
  as_of: string;
  sources: string[];
  engine: "ai" | "local";
  suggestions?: string[];
  preview?: { kind: "monitor" | "memory"; label: string; action: string } | null;
};
type History = { turns: Turn[]; monitor: string | null };

type Chat = {
  turns: Turn[];
  outgoing: null | { id: string; question: string; error?: string };
  confirm: null | { id: string; busy?: boolean; message?: string; error?: string };
  /** Undefined until an action here changes it. */
  monitor?: string | null;
};
const EMPTY: Chat = { turns: [], outgoing: null, confirm: null };

const STARTERS = ["What happened in this run?", "Why was there no trade?", "Is anything missing or unusual?"];
const NOTIFY = "Notify me if a run fails";
const STOP = "Stop monitoring";
const REMEMBER = "Remember ";

const chip = "inline-flex min-h-9 items-center rounded-md border px-2.5 py-1 text-left text-[13px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 sm:min-h-8";
const reason = (error: unknown) => (error instanceof RequestError ? error.message : "The assistant could not be reached.");

const CODE_LINE = /^- Line \d+: /;

/** Prose stays in view. Quoted code lines are folded away until asked for. */
function Body({ text }: Readonly<{ text: string }>) {
  const parts: { code: boolean; lines: string[] }[] = [];
  for (const line of text.split("\n")) {
    const code = CODE_LINE.test(line);
    const part = parts.at(-1);
    if (part?.code === code) part.lines.push(line);
    else parts.push({ code, lines: [line] });
  }
  return parts.map(({ code, lines }, index) => code ? (
    <details key={index} className="min-w-0 rounded-md border px-2.5">
      <summary className="min-h-9 cursor-pointer content-center text-[13px] text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring">
        Code lines ({lines.length})
      </summary>
      <p className="pb-2 font-mono text-xs whitespace-pre-wrap wrap-anywhere">{lines.join("\n")}</p>
    </details>
  ) : (
    <p key={index} className="text-sm whitespace-pre-wrap wrap-anywhere">{lines.join("\n")}</p>
  ));
}

function Answer({ turn }: Readonly<{ turn: Turn }>) {
  return (
    <>
      <p className="self-end rounded-lg bg-secondary px-3 py-2 whitespace-pre-wrap wrap-anywhere">{turn.question}</p>
      <Body text={turn.answer} />
      <p className="text-xs wrap-anywhere text-muted-foreground">
        <span className="font-medium">{turn.engine === "ai" ? "AI read the question" : "Local, no AI"}</span>
        {" · as of "}{istTime(turn.as_of)}{" · "}
        {turn.sources.length ? `Evidence: ${turn.sources.join(", ")}` : "No evidence source given"}
      </p>
    </>
  );
}

/** `scope` is null until the records for this choice are read. Typing still works then. */
export function StrategyChat({ strategyId, scope }: Readonly<{ strategyId: string; scope: ChatScope | null }>) {
  const id = useId();
  const input = useRef<HTMLTextAreaElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const locks = useRef(new Set<string>()); // Set at once, so a second press in the same moment sends nothing.
  const [text, setText] = useState("");
  const [chats, setChats] = useState<Record<string, Chat>>({});

  const key = scope ? new URLSearchParams(scope as Record<string, string>).toString() : "";
  const history = useQuery({
    queryKey: ["strategy-chat", strategyId, key],
    queryFn: ({ signal }) => call<History>(strategyId, `chat?${key}`, undefined, signal),
    enabled: scope !== null,
    retry: false,
    staleTime: Infinity,
    gcTime: 0, // private messages are not kept once out of view
  });
  const chat = chats[key] ?? EMPTY;
  const { outgoing, confirm } = chat;
  const saved = history.data?.turns ?? [];
  // Merged by id, so history that loads after a reply neither hides nor repeats it.
  const turns = [...saved, ...chat.turns.filter((turn) => !saved.some((old) => old.id === turn.id))];
  const last = turns.at(-1);
  const monitor = chat.monitor === undefined ? history.data?.monitor : chat.monitor;
  const busy = Boolean((outgoing && !outgoing.error) || confirm?.busy);

  useEffect(() => {
    // The newest question at the top, so a long answer is read from its start.
    const log = list.current?.parentElement;
    const latest = list.current?.lastElementChild as HTMLElement | null | undefined;
    if (log && latest) log.scrollTop = latest.offsetTop - log.offsetTop;
  }, [turns.length, outgoing]);

  const patch = (change: (chat: Chat) => Partial<Chat>) =>
    setChats((all) => {
      const before = all[key] ?? EMPTY;
      return { ...all, [key]: { ...before, ...change(before) } };
    });

  async function send(question: string, message_id: string = randomId()) {
    if (!scope || locks.current.has(key)) return false;
    locks.current.add(key);
    patch(() => ({ outgoing: { id: message_id, question }, confirm: null }));
    try {
      const turn = await call<Turn>(strategyId, "chat", { ...scope, message_id, question });
      patch((c) => ({ turns: [...c.turns.filter((old) => old.id !== turn.id), turn], outgoing: null }));
    } catch (error) {
      patch(() => ({ outgoing: { id: message_id, question, error: reason(error) } }));
    } finally {
      locks.current.delete(key);
    }
    return true;
  }

  async function accept(turn: Turn) {
    if (!scope || locks.current.has(key)) return;
    locks.current.add(key);
    patch(() => ({ confirm: { id: turn.id, busy: true } }));
    try {
      const result = await call<{ message: string; monitor: string | null }>(strategyId, "chat/confirm", { ...scope, message_id: turn.id });
      patch(() => ({ confirm: { id: turn.id, message: result.message }, monitor: result.monitor }));
    } catch (error) {
      patch(() => ({ confirm: { id: turn.id, error: reason(error) } }));
    } finally {
      locks.current.delete(key);
    }
  }

  function submit(event: Pick<FormEvent, "preventDefault">) {
    event.preventDefault();
    const question = text.trim();
    if (!question || !scope || busy || locks.current.has(key)) return;
    setText("");
    void send(question);
    input.current?.focus();
  }

  const followups = last?.suggestions?.length ? last.suggestions : last ? [] : STARTERS;
  // Offered only once the saved state is known, so neither is a guess.
  const toggle = monitor ? [STOP] : monitor === null ? [NOTIFY] : [];
  const ideas = [...new Set([...followups, ...toggle])];

  return (
    <section aria-label="Strategy chat" className="flex min-w-0 flex-col rounded-lg border bg-card">
      {monitor ? <p className="border-b px-3 py-2 text-xs wrap-anywhere"><span className="font-medium">Monitoring:</span> {monitor}</p> : null}
      <div role="log" aria-live="polite" aria-label="Conversation" tabIndex={0} className="flex max-h-[55dvh] flex-col gap-3 overflow-y-auto p-3 outline-none focus-visible:ring-2 focus-visible:ring-ring">
        {history.isFetching ? <p role="status" className="text-muted-foreground">Loading earlier messages…</p> : null}
        {history.isError && !history.isFetching ? (
          <p className="flex flex-wrap items-center gap-2 text-warn">
            Earlier messages could not be loaded.
            <button type="button" className={chip} onClick={() => void history.refetch()}>Load again</button>
          </p>
        ) : null}
        {!turns.length && !outgoing ? <p className="text-sm">What would you like to know about this strategy?</p> : null}
        <ul ref={list} className="flex flex-col gap-5">
          {turns.map((turn) => (
            <li key={turn.id} className="flex flex-col gap-2">
              <Answer turn={turn} />
              {/* Only the newest answer can be acted on. An older offer may no longer fit. */}
              {turn === last && !outgoing && turn.preview && !(confirm?.id === turn.id && confirm.message) ? (
                <div role="group" aria-label="Confirm change" className="flex flex-wrap items-center gap-2 rounded-md border p-2">
                  <p className="min-w-0 flex-1 basis-48 wrap-anywhere">
                    {turn.preview.label}
                    <span className="block text-xs text-muted-foreground">Nothing changes until you confirm.</span>
                  </p>
                  <button type="button" className={chip} disabled={confirm?.busy} aria-label={`Confirm: ${turn.preview.label}`} onClick={() => void accept(turn)}>
                    {confirm?.busy ? "Confirming…" : "Confirm"}
                  </button>
                </div>
              ) : null}
              {turn === last && confirm?.id === turn.id && confirm.message ? <p role="status">{confirm.message}</p> : null}
              {turn === last && confirm?.id === turn.id && confirm.error ? <p role="alert" className="text-warn">{confirm.error}</p> : null}
            </li>
          ))}
          {outgoing ? (
            <li className="flex flex-col gap-2">
              <p className="self-end rounded-lg bg-secondary px-3 py-2 whitespace-pre-wrap wrap-anywhere">{outgoing.question}</p>
              {outgoing.error ? (
                <p role="alert" className="flex flex-wrap items-center gap-2 text-warn">
                  {outgoing.error}
                  {/* The same id, so a question that did arrive is not asked twice. */}
                  <button type="button" className={chip} onClick={() => void send(outgoing.question, outgoing.id)}>Retry</button>
                </p>
              ) : (
                <p role="status" className="text-muted-foreground">Checking the records…</p>
              )}
            </li>
          ) : null}
        </ul>
      </div>
      <form onSubmit={submit} className="flex flex-col gap-2 border-t p-3">
        <div role="group" aria-label="Suggested questions" className="flex flex-wrap gap-1.5">
          {ideas.map((idea) => (
            <button key={idea} type="button" className={chip} disabled={!scope || busy} onClick={() => void send(idea)}>{idea}</button>
          ))}
          {!text ? (
            <button type="button" className={chip} onClick={() => { setText(REMEMBER); input.current?.focus(); }}>Remember …</button>
          ) : null}
        </div>
        <div className="flex items-end gap-2">
          <label className="sr-only" htmlFor={`${id}-text`}>Ask about this strategy’s records</label>
          <textarea
            id={`${id}-text`}
            ref={input}
            value={text}
            rows={2}
            maxLength={800}
            aria-describedby={`${id}-privacy`}
            placeholder="Ask about this strategy…"
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) submit(event);
            }}
            // 16px on phones, so the browser does not zoom in on focus.
            className="min-h-14 min-w-0 flex-1 resize-none rounded-md border bg-background px-2.5 py-1.5 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring sm:text-sm"
          />
          <button
            type="submit"
            disabled={!text.trim() || !scope || busy}
            className="inline-flex h-10 items-center gap-1.5 rounded-md bg-primary px-3 text-[13px] font-medium text-primary-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 sm:h-9"
          >
            <Send className="size-3.5" aria-hidden />
            Send
          </button>
        </div>
        <p id={`${id}-privacy`} className="text-xs text-muted-foreground">
          {scope ? "" : "You can send once the records above are read. "}
          AI sees masked questions only. Records stay local. Chat cannot trade.
        </p>
      </form>
    </section>
  );
}
