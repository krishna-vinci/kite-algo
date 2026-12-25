"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type ReactNode } from "react";

import { getInitialMode } from "@/components/workspace/workspace-provider";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { AskJournal } from "@/features/assistant/components/journal-ask";
import { MemoryTab } from "@/features/assistant/components/memory";
import { Notebook } from "@/features/assistant/components/notebook";
import { ResearchTools } from "@/features/assistant/components/research";
import { ChatTab } from "@/features/assistant/components/threads";
import { TodayView } from "@/features/assistant/components/today";
import { PLACES } from "@/features/assistant/components/workflows";
import type { JournalAsk } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
/** Always in view. The other sections sit behind More until one is open. */
const MAIN_TABS = ["chat", "today"];
const away = "inline-flex min-h-11 items-center underline underline-offset-2 lg:min-h-7";

/** Reads an Ask Journal prefill from the link a journal day or trade sends. Anything malformed is ignored. */
function journalPrefill(p: URLSearchParams): Partial<JournalAsk> {
  const pick = (k: string, ok: (v: string) => boolean) => {
    const v = p.get(k);
    return v && ok(v) ? v : undefined;
  };
  return {
    mode: pick("mode", (v) => v === "live" || v === "paper") as JournalAsk["mode"] | undefined,
    period: pick("period", (v) => ["day", "week", "range"].includes(v)) as JournalAsk["period"] | undefined,
    date: pick("date", (v) => DAY.test(v)),
    from_date: pick("from_date", (v) => DAY.test(v)),
    trade_id: pick("trade_id", (v) => /^[\w-]{1,64}$/.test(v)),
    strategy: pick("strategy", (v) => v.length <= 80),
  };
}

function Notice({ children, action }: Readonly<{ children: string; action?: ReactNode }>) {
  return (
    <div role="status" className="flex flex-col items-start gap-2 rounded-xl border p-4 text-[13px] text-muted-foreground">
      <p>{children}</p>
      {action}
    </div>
  );
}

/** The Assistant page: the conversation first. Today is one tap away; research, tools and memory sit behind More. */
export function AssistantHome() {
  const a = useAssistant();
  const params = useSearchParams();
  const [more, setMore] = useState(false);

  if (!a || a.phase === "loading") return <p role="status" aria-busy="true" className="text-[13px] text-muted-foreground">Loading the assistant…</p>;
  if (a.phase === "disabled") return <Notice>The assistant is not enabled for this account.</Notice>;
  if (a.phase === "offline" || !a.status) {
    return (
      <Notice action={<button type="button" onClick={() => window.location.reload()} className="rounded-md border px-2.5 py-1 hover:bg-secondary">Try again</button>}>
        The assistant could not be reached. Your market data, alerts and trading controls are not affected.
      </Notice>
    );
  }

  const { status } = a;
  // `href` leaves the page. The old ?tab=workflows address still resolves, to links only.
  const tabs: { id: string; label: string; href?: string }[] = [
    { id: "chat", label: "Chat" },
    { id: "today", label: "Today" },
    { id: "research", label: "Research" },
    ...(status.watches ? [{ id: "screeners", label: "Screeners", href: PLACES.screeners.href }] : []),
    ...(status.watches || status.delivery ? [{ id: "workflows", label: status.watches ? "Reports & rules" : "Updates", href: PLACES.updates.href }] : []),
    { id: "tools", label: "Tools" },
    ...(status.memory ? [{ id: "memory", label: "Memory" }] : []),
  ];
  const wanted = params?.get("tab");
  const tab = tabs.find((t) => t.id === wanted && t.id !== "screeners")?.id ?? "chat";
  const prefill = params ? journalPrefill(params) : {};
  const note = params?.get("note") ?? "";

  return (
    <div className="flex flex-col gap-4 pb-8">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Assistant</h1>
        {tab === "chat" ? null : <p className="mt-1 text-muted-foreground">See what changed and ask about it. Nothing here places orders.</p>}
      </div>
      <nav aria-label="Assistant sections" className="flex gap-1 overflow-x-auto border-b">
        {tabs.filter((t) => more || t.id === tab || MAIN_TABS.includes(t.id)).map((t) => (
          <Link
            key={t.id}
            href={t.href ?? `/assistant?tab=${t.id}`}
            replace={!t.href}
            scroll={Boolean(t.href)}
            onClick={() => setMore(false)}
            aria-current={t.id === tab ? "page" : undefined}
            className={cn(
              "-mb-px min-h-11 shrink-0 border-b-2 px-3 py-2.5 text-[13px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-9 lg:py-2",
              t.id === tab ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t.label}
          </Link>
        ))}
        <button
          type="button"
          aria-expanded={more}
          onClick={() => setMore(!more)}
          className="min-h-11 shrink-0 px-3 text-[13px] text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring lg:min-h-9"
        >
          {more ? "Less" : "More"}
        </button>
      </nav>

      {tab === "today" ? <TodayView /> : null}
      {tab === "chat" ? <ChatTab /> : null}
      {tab === "research" ? <Notebook noteId={/^[\w-]{1,64}$/.test(note) ? note : null} templates={status.watches} memory={Boolean(status.memory)} /> : null}
      {tab === "workflows" ? (
        <div className="flex flex-col items-start gap-1 rounded-xl border bg-card/60 p-4 text-[13px]">
          <p className="text-muted-foreground">{status.watches ? "Manage these in Alerts and Screeners." : "Manage updates in Alerts."}</p>
          <Link className={away} href={PLACES.updates.href}>{status.watches ? "Reports, rules and follows" : "Updates and delivery"}</Link>
          {status.watches ? (
            <>
              <Link className={away} href={PLACES.rankings.href}>Rankings</Link>
              <Link className={away} href={PLACES.screeners.href}>Saved screeners</Link>
            </>
          ) : null}
        </div>
      ) : null}
      {tab === "tools" ? (
        <div className="flex flex-col gap-3">
          <p className="text-[13px] text-muted-foreground">Specialist tools read your own data on this server and never use the chat model. Start with Ask Journal for questions about your trades.</p>
          <AskJournal key={params?.toString() ?? ""} defaultMode={getInitialMode()} initial={prefill} />
          <ResearchTools />
        </div>
      ) : null}
      {tab === "memory" ? <MemoryTab /> : null}
    </div>
  );
}
