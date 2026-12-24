"use client";

import { Sparkles } from "lucide-react";

import { useAssistant } from "@/features/assistant/components/assistant-provider";

/** Small contextual action: opens the conversation on this scope. Absent when the assistant is disabled. */
export function AskButton({ scope }: Readonly<{ scope: string }>) {
  const a = useAssistant();
  if (!a?.status) return null;
  return (
    <button
      type="button"
      onClick={() => a.ask(scope)}
      aria-label={`Ask about ${scope}`}
      title={`Ask about ${scope}`}
      className="inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-[13px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
    >
      <Sparkles className="size-3.5" aria-hidden />
      <span className="hidden xl:inline">Ask</span>
    </button>
  );
}
