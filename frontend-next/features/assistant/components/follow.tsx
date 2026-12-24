"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { saveWatch, type Watch } from "@/features/assistant/lib/api";

const btn = "inline-flex h-7 items-center rounded-md border px-2 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const SKILLS = ["breadth", "news", "events"];
/** NIFTY 50 has 50 stocks; BANKNIFTY has 14. */
const maxFor = (scope: string) => (scope === "BANKNIFTY" ? 14 : 50);
const validBelow = (n: number, max: number) => Number.isInteger(n) && n >= 1 && n <= max;

/** "Follow" on an answer: preview the exact condition, then an explicit Save posts it. Nothing is saved before that. */
export function Follow({ watch }: Readonly<{ watch: Watch }>) {
  const [stage, setStage] = useState<"idle" | "preview" | "saving" | "saved">("idle");
  const max = maxFor(watch.scope);
  const [below, setBelow] = useState(String(validBelow(Number(watch.below), max) ? watch.below : 12));
  const [resultsOnly, setResultsOnly] = useState(watch.results_only);
  const [error, setError] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const first = useRef<HTMLInputElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const previewing = stage === "preview" || stage === "saving";
  useEffect(() => {
    if (stage === "preview") (first.current ?? form.current)?.focus();
  }, [stage]);

  if (!SKILLS.includes(watch.skill)) return null;
  const breadth = watch.skill === "breadth";
  const valid = !breadth || validBelow(Number(below), max);

  function cancel() {
    setStage("idle");
    setError(null);
    queueMicrotask(() => opener.current?.focus());
  }

  async function save() {
    if (!valid || stage === "saving") return;
    setStage("saving");
    setError(null);
    try {
      await saveWatch({
        skill: watch.skill,
        scope: watch.scope,
        below: breadth ? Number(below) : (watch.below ?? null),
        results_only: watch.skill === "news" ? resultsOnly : watch.results_only,
      });
      setStage("saved");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save");
      setStage("preview");
    }
  }

  if (stage === "saved") {
    return (
      <p role="status" className="text-[13px] text-muted-foreground">
        Following {watch.scope}. Manage it in <Link href="/alerts" className="underline underline-offset-2">Alerts</Link>.
      </p>
    );
  }
  if (!previewing) {
    return (
      <button ref={opener} type="button" onClick={() => setStage("preview")} className={`${btn} self-start text-muted-foreground`}>
        Follow…
      </button>
    );
  }
  return (
    <form
      ref={form}
      tabIndex={-1}
      aria-label={`Follow ${watch.scope}`}
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation(); // closes this preview, not the whole panel
        cancel();
      }}
      className="flex flex-col gap-2 rounded-md border bg-card p-3 text-[13px]"
    >
      <p className="font-medium">Follow {watch.scope} {watch.skill}</p>
      {breadth ? (
        <label className="flex flex-wrap items-center gap-2">
          Notify me when fewer than
          <input
            ref={first}
            type="number"
            min={1}
            max={max}
            step={1}
            value={below}
            aria-invalid={!valid}
            onChange={(e) => setBelow(e.target.value)}
            className="h-7 w-16 rounded-md border bg-background px-1.5 tabular-nums"
          />
          of {max} stocks are advancing (1–{max}).
        </label>
      ) : watch.skill === "news" ? (
        <label className="flex items-center gap-2">
          <input ref={first} type="checkbox" checked={resultsOnly} onChange={(e) => setResultsOnly(e.target.checked)} />
          Likely published results only (headline filter)
        </label>
      ) : (
        <p>Notify me about upcoming timed India events in the next hour.</p>
      )}
      <p className="text-xs text-dim">
        Checked {breadth ? "every minute during the NSE session" : "every 5 minutes"}. Notifications appear in Alerts only.{breadth ? " Once per session on a complete, fresh sample." : ""}
      </p>
      {error ? <p role="alert" className="text-warn">{error}</p> : null}
      <div className="flex gap-2">
        <button type="submit" disabled={!valid || stage === "saving"} className={`${btn} border-transparent bg-primary font-medium text-primary-foreground hover:bg-primary`}>
          {stage === "saving" ? "Saving…" : "Save follow"}
        </button>
        <button type="button" onClick={cancel} className={btn}>Cancel</button>
      </div>
    </form>
  );
}
