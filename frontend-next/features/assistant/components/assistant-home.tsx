"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";

import { useWorkspace } from "@/components/workspace/workspace-provider";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { AskJournal } from "@/features/assistant/components/journal-ask";
import { MemoryTab } from "@/features/assistant/components/memory";
import { ResearchTools } from "@/features/assistant/components/research";
import { ChatTab } from "@/features/assistant/components/threads";
import { TodayView } from "@/features/assistant/components/today";
import { AssistantWorkflows } from "@/features/assistant/components/workflows";
import type { JournalAsk } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const DAY = /^\d{4}-\d{2}-\d{2}$/;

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

/** The Assistant page: what changed, conversations, workflows, specialist tools and memory. */
export function AssistantHome() {
  const a = useAssistant();
  const params = useSearchParams();
  const { selectedMode } = useWorkspace();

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
  const tabs = [
    { id: "today", label: "Today" },
    { id: "chat", label: "Chat" },
    ...(status.watches ? [{ id: "workflows", label: "Workflows" }] : []),
    { id: "tools", label: "Tools" },
    ...(status.memory ? [{ id: "memory", label: "Memory" }] : []),
  ];
  const wanted = params?.get("tab");
  const tab = tabs.find((t) => t.id === wanted)?.id ?? "today";
  const prefill = params ? journalPrefill(params) : {};

  return (
    <div className="flex flex-col gap-4 pb-8">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Assistant</h1>
        <p className="mt-1 text-muted-foreground">What changed, your conversations and schedules, and tools that read only your own data. Nothing here places orders.</p>
      </div>
      <nav aria-label="Assistant sections" className="flex gap-1 overflow-x-auto border-b">
        {tabs.map((t) => (
          <Link
            key={t.id}
            href={`/assistant?tab=${t.id}`}
            replace
            scroll={false}
            aria-current={t.id === tab ? "page" : undefined}
            className={cn(
              "-mb-px min-h-11 shrink-0 border-b-2 px-3 py-2.5 text-[13px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-9 lg:py-2",
              t.id === tab ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t.label}
          </Link>
        ))}
      </nav>

      {tab === "today" ? <TodayView /> : null}
      {tab === "chat" ? <ChatTab /> : null}
      {tab === "workflows" ? (
        <div className="rounded-xl border bg-card/60 p-4 text-[13px]">
          <p className="mb-2 text-muted-foreground">The same workflows appear in Alerts. Preview before saving; pausing here or there changes the same record.</p>
          <AssistantWorkflows />
        </div>
      ) : null}
      {tab === "tools" ? (
        <div className="flex flex-col gap-3">
          <p className="text-[13px] text-muted-foreground">Specialist tools read your own data on this server and never use the chat model. Start with Ask Journal for questions about your trades.</p>
          <AskJournal key={params?.toString() ?? ""} defaultMode={selectedMode === "paper" ? "paper" : "live"} initial={prefill} />
          <ResearchTools />
        </div>
      ) : null}
      {tab === "memory" ? <MemoryTab /> : null}
    </div>
  );
}
