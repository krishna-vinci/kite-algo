"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Delivery } from "@/features/assistant/components/delivery";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { AssistantWorkflows } from "@/features/assistant/components/workflows";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { getWatches, pauseWatch, removeWatch, type WatchNotice, type WatchRow } from "@/features/assistant/lib/api";

export const REFRESH_MS = 60_000;
/** How long a linked section stays in view while the page above and inside it loads. */
const SETTLE_MS = 5_000;

function describe(w: WatchRow): string {
  if (w.skill === "strategy") return w.label ?? "Strategy monitoring";
  if (w.skill === "breadth") return `${w.scope} breadth · fewer than ${w.below} advancing`;
  if (w.skill === "news") return `${w.scope} news · ${w.results_only ? "published results only" : "all headlines"}`;
  return `${w.scope} events · timed India events within the hour`;
}

/** Opens the section for a /alerts#updates link and scrolls to it, though it appears only after the status loads. */
function useLinkedSection(shown: boolean) {
  const box = useRef<HTMLDetailsElement>(null);
  const [open, setOpen] = useState(false);
  const [jump, setJump] = useState(0);

  useEffect(() => {
    if (!shown) return;
    const show = () => {
      setOpen(true);
      setJump((n) => n + 1);
    };
    const fromUrl = () => {
      if (window.location.hash === "#updates") show();
    };
    // A link followed on this same page changes the hash without any event.
    const clicked = (e: MouseEvent) => {
      const link = (e.target as Element).closest?.("a[href$='#updates']") as HTMLAnchorElement | null | undefined;
      if (link && link.pathname === window.location.pathname) show();
    };
    fromUrl();
    window.addEventListener("hashchange", fromUrl);
    document.addEventListener("click", clicked);
    return () => {
      window.removeEventListener("hashchange", fromUrl);
      document.removeEventListener("click", clicked);
    };
  }, [shown]);

  useEffect(() => {
    const el = box.current;
    if (!jump || !el) return;
    const go = () => el.scrollIntoView?.({ block: "start" });
    go();
    if (typeof ResizeObserver === "undefined" || !el.parentElement) return;
    const observer = new ResizeObserver(go);
    observer.observe(el.parentElement);
    const inputs = ["wheel", "touchstart", "pointerdown", "keydown"];
    // The user's own scrolling or tapping ends it at once.
    const stop = () => {
      observer.disconnect();
      inputs.forEach((name) => window.removeEventListener(name, stop));
    };
    inputs.forEach((name) => window.addEventListener(name, stop));
    const timer = setTimeout(stop, SETTLE_MS);
    return () => {
      clearTimeout(timer);
      stop();
    };
  }, [jump]);

  return { box, open, setOpen };
}

/**
 * The one place to manage scheduled reports, rules, follows and delivery, linked as /alerts#updates.
 * Absent unless the server enables watches or delivery.
 */
export function AssistantWatches() {
  const status = useAssistant()?.status;
  const enabled = Boolean(status?.watches);
  const delivery = Boolean(status?.delivery);
  const { box, open, setOpen } = useLinkedSection(enabled || delivery);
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

  if (!enabled && !delivery) return null;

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
    <details
      id="updates"
      ref={box}
      open={open}
      className="scroll-mt-16 rounded-xl border border-border/70 bg-card/60"
      onToggle={(e) => {
        setOpen(e.currentTarget.open);
        if (e.currentTarget.open && enabled) void load();
      }}
    >
      <summary className="cursor-pointer px-4 py-2.5 text-sm font-medium">
        {enabled ? "Reports, rules and follows" : "Updates and delivery"}
      </summary>
      <div className="flex flex-col gap-3 border-t px-4 py-3 text-sm">
        {enabled ? (
          <>
            <section aria-label="Follows" className="flex flex-col gap-2">
              <h3 className="text-xs font-medium text-dim">Follows{data ? ` (${watches.length})` : ""}</h3>
              <p className="text-xs text-muted-foreground">
                Checked every minute during the NSE session (breadth) or every 5 minutes (news, events, strategies). Shown in app.
                {delivery ? " Push follows your delivery settings. Strategy notices stay in the app." : ""}
              </p>
              {failed ? <p role="alert" className="text-warn">{failed}</p> : null}
              {data && watches.length === 0 ? <p className="text-muted-foreground">No follows yet. Use Follow on an assistant answer.</p> : null}
              <ul className="flex flex-col divide-y">
                {watches.map((w) => (
                  <li key={w.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
                    <div className="min-w-0 flex-1 basis-48">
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
            </section>
            <AssistantWorkflows section="updates" />
          </>
        ) : null}
        {delivery ? <Delivery /> : null}
        {enabled && data?.notifications.length ? (
          <section aria-label="Follow events" className="flex flex-col gap-2 border-t pt-3">
            <h3 className="text-xs font-medium text-dim">Follow events</h3>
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
      </div>
    </details>
  );
}
