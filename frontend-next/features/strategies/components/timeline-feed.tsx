"use client";

import { useState } from "react";

import { LoadError, LoadingRows } from "@/components/shared/page";
import { eventTimeLabel, type TimelineEvent, type TimelineTone } from "@/features/strategies/lib/timeline";
import { useNow } from "@/lib/owner/queries";
import { cn } from "@/lib/utils";

const DOT: Record<TimelineTone, string> = {
  ok: "bg-gain",
  warn: "bg-warn",
  blue: "bg-blue",
  dim: "bg-dim",
};

/** What happened, newest first, in plain words. Order ids are folded away under "ids". */
export function TimelineFeed({
  events,
  loading,
  error,
  onRetry,
  limit,
  emptyText = "Nothing has happened yet.",
}: Readonly<{
  events: TimelineEvent[];
  loading: boolean;
  error: boolean;
  onRetry?: () => void;
  limit?: number;
  emptyText?: string;
}>) {
  const now = useNow();
  const [warningsOnly, setWarningsOnly] = useState(false);
  if (loading) return <LoadingRows rows={3} />;
  if (error) return <LoadError what="the timeline" onRetry={onRetry} />;
  if (events.length === 0) return <p className="py-3 text-muted-foreground">{emptyText}</p>;
  const warnings = events.filter((event) => event.tone === "warn");
  const filtered = warningsOnly && warnings.length > 0 ? warnings : events;
  const shown = limit ? filtered.slice(0, limit) : filtered;
  return (
    <>
    {warnings.length > 0 ? (
      <button
        type="button"
        aria-pressed={warningsOnly}
        onClick={() => setWarningsOnly((value) => !value)}
        className="mb-1 inline-flex items-center gap-2 rounded-md border bg-secondary px-2.5 py-1 text-[13px] text-muted-foreground hover:text-foreground aria-pressed:font-medium aria-pressed:text-foreground max-sm:min-h-9 max-sm:py-1.5"
      >
        <span aria-hidden className="size-2 shrink-0 rounded-full bg-warn" />
        {warningsOnly ? "Show all" : `Warnings only (${warnings.length})`}
      </button>
    ) : null}
    <ul>
      {shown.map((event) => (
        <li
          key={event.key}
          className="relative grid grid-cols-[76px_14px_minmax(0,1fr)] gap-x-2 py-2 before:absolute before:top-0 before:bottom-0 before:left-[83px] before:w-px before:bg-border first:before:top-[18px] last:before:bottom-[calc(100%-18px)]"
        >
          <time
            dateTime={event.at}
            className={cn("pt-0.5 text-xs tabular-nums", event.tone === "warn" ? "text-muted-foreground" : "text-dim")}
          >
            {eventTimeLabel(event.at, now)}
          </time>
          <span aria-hidden className={cn("relative z-[1] mt-1.5 -ml-px size-[9px] rounded-full", DOT[event.tone])} />
          <div className={cn("min-w-0 break-words", event.tone === "warn" && "font-medium")}>
            {event.text}
            {event.ids ? (
              <details className="mt-1 text-xs font-normal text-muted-foreground">
                <summary className="w-fit cursor-pointer text-dim hover:text-foreground max-sm:py-1">ids</summary>
                <pre className="mt-1 max-w-full overflow-x-auto rounded bg-secondary/60 px-2 py-1.5 font-mono whitespace-pre-wrap break-all">{event.ids}</pre>
              </details>
            ) : null}
          </div>
        </li>
      ))}
    </ul>
    </>
  );
}
