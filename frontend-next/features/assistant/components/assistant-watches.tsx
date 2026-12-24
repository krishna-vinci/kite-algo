"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { AssistantWorkflows } from "@/features/assistant/components/workflows";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { getWatches, pauseWatch, removeWatch, type WatchNotice, type WatchRow } from "@/features/assistant/lib/api";

export const REFRESH_MS = 60_000;

function describe(w: WatchRow): string {
  if (w.skill === "strategy") return w.label ?? "Strategy monitoring";
  if (w.skill === "breadth") return `${w.scope} breadth · fewer than ${w.below} advancing`;
  if (w.skill === "news") return `${w.scope} news · ${w.results_only ? "published results only" : "all headlines"}`;
  return `${w.scope} events · timed India events within the hour`;
}

/** Follows saved from the assistant, and what they found. Absent unless the server enables watches. */
export function AssistantWatches() {
  const enabled = Boolean(useAssistant()?.status?.watches);
  const [data, setData] = useState<{ watches: WatchRow[]; notifications: WatchNotice[] } | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const id = ++latest.current;
    try {
      const next = await getWatches();
      if (id === latest.current) {
        setData({ watches: next?.watches ?? [], notifications: next?.notifications ?? [] });
        setFailed(null);
      }
    } catch {
      if (id === latest.current) setFailed("Could not load follows.");
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    void load();
    // Checks run server-side every minute or five; keep the list and events current while Alerts is open.
    const timer = setInterval(() => {
      if (!document.hidden) void load();
    }, REFRESH_MS);
    return () => clearInterval(timer);
  }, [enabled, load]);

  if (!enabled) return null;

  async function act(id: string, run: () => Promise<unknown>) {
    if (busy) return;
    setBusy(id);
    try {
      await run();
      setConfirm(null);
      await load();
    } catch {
      setFailed("The change was refused. Nothing was changed.");
    } finally {
      setBusy(null);
    }
  }

  const watches = data?.watches ?? [];
  return (
    <details className="rounded-xl border border-border/70 bg-card/60" onToggle={(e) => e.currentTarget.open && void load()}>
      <summary className="cursor-pointer px-4 py-2.5 text-sm font-medium">
        Assistant follows and workflows{data ? ` (${watches.length})` : ""}
      </summary>
      <div className="flex flex-col gap-3 border-t px-4 py-3 text-sm">
        <p className="text-xs text-muted-foreground">
          Checked every minute during the NSE session (breadth) or every 5 minutes (news, events, strategies). Shown in app. Push follows your Updates settings, except strategy notices, which stay in the app.
        </p>
        {failed ? <p role="alert" className="text-warn">{failed}</p> : null}
        {data && watches.length === 0 ? <p className="text-muted-foreground">No follows yet. Use Follow on an assistant answer.</p> : null}
        <ul className="flex flex-col divide-y">
          {watches.map((w) => (
            <li key={w.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
              <div className="min-w-0 flex-1">
                <p className="font-medium">{describe(w)}</p>
                <p className="text-xs text-muted-foreground">
                  {w.paused ? "Paused" : w.status} · last check {w.last_check ? istTime(w.last_check) : "not yet"}
                  {w.paused ? "" : ` · next ${istTime(w.next_check)}`}
                </p>
              </div>
              <Button size="xs" variant="outline" disabled={busy === w.id} onClick={() => act(w.id, () => pauseWatch(w.id, !w.paused))}>
                {w.paused ? "Resume" : "Pause"}
              </Button>
              <Button
                size="xs"
                variant="ghost"
                disabled={busy === w.id}
                onBlur={() => setConfirm(null)}
                onClick={() => (confirm === w.id ? act(w.id, () => removeWatch(w.id)) : setConfirm(w.id))}
              >
                {confirm === w.id ? "Confirm remove" : "Remove"}
              </Button>
            </li>
          ))}
        </ul>
        {data?.notifications.length ? (
          <section aria-label="Follow events" className="flex flex-col gap-2">
            <h3 className="text-xs font-medium text-dim">Events</h3>
            {data.notifications.map((n) => (
              <div key={n.id} className="flex flex-col gap-1.5">
                <p>
                  {n.summary} <span className="text-xs text-dim">{istTime(n.created_at)}</span>
                </p>
                <Evidence card={n.card} />
              </div>
            ))}
          </section>
        ) : null}
        <AssistantWorkflows />
      </div>
    </details>
  );
}
