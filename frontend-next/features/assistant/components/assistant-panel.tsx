"use client";

import Link from "next/link";
import { Maximize2 } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect } from "react";

import { AssistantChat, chipButton } from "@/features/assistant/components/chat";
import { Evidence, istTime } from "@/features/assistant/components/evidence";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { useRunDrawer } from "@/features/ideas/components/run-drawer";
import { cn } from "@/lib/utils";

export { Evidence, istTime };

/** The chart-side conversation. Hidden on the Assistant page, which shows the same thread in full. */
export function AssistantPanel() {
  const a = useAssistant();
  const onPage = usePathname()?.startsWith("/assistant") ?? false;
  const collapsed = useRunDrawer().active; // a run drawer takes the screen; keep the draft, hide the column
  const opened = Boolean(a?.open && a.status && !onPage);
  const close = a?.close;

  useEffect(() => {
    if (!opened || !close) return;
    // On narrow screens, keep navigation (especially Safety) in front of chat.
    const onNavigate = (event: MouseEvent) => {
      if (event.target instanceof Element && event.target.closest("a[href^='/']") &&
          window.matchMedia?.("(width < 1440px)").matches) close();
    };
    document.addEventListener("click", onNavigate, true);
    return () => document.removeEventListener("click", onNavigate, true);
  }, [opened, close]);

  useEffect(() => {
    if (!opened || collapsed) return;
    const main = document.getElementById("main");
    if (!main || !window.matchMedia) return;
    const overlay = window.matchMedia("(width < 1440px)");
    const sync = () => { main.inert = overlay.matches; };
    sync();
    overlay.addEventListener("change", sync);
    return () => {
      overlay.removeEventListener("change", sync);
      main.inert = false;
    };
  }, [opened, collapsed]);

  if (!a || !opened) return null;
  return (
    <aside
      aria-label="Assistant"
      hidden={collapsed}
      onKeyDown={(e) => {
        e.nativeEvent.stopPropagation(); // chart shortcuts stay quiet while the panel has focus
        if (e.key !== "Escape") return;
        e.stopPropagation();
        a.close();
      }}
      className={cn(
        // Below 1440px: a full view under the header and above the deck (phone: and the tab bar), clear of the desktop rail.
        // From 1440px: a sticky dock beside the page.
        "fixed inset-x-0 top-12 bottom-[calc(5.5rem+env(safe-area-inset-bottom))] z-30 flex flex-col bg-background",
        "lg:max-[1440px]:bottom-[var(--deck-h,32px)] lg:max-[1440px]:left-[var(--rail-w,208px)] lg:max-[1440px]:border-l",
        "min-[1440px]:sticky min-[1440px]:inset-x-auto min-[1440px]:bottom-auto min-[1440px]:top-12 min-[1440px]:z-auto min-[1440px]:h-[calc(100dvh-3rem-var(--deck-h,32px))] min-[1440px]:w-[400px] min-[1440px]:shrink-0 min-[1440px]:self-start min-[1440px]:border-l",
        collapsed && "hidden",
      )}
    >
      <AssistantChat
        autoFocus
        onClose={a.close}
        headerExtra={
          <Link href="/assistant?tab=chat" onClick={a.close} aria-label="Open the assistant page" title="Open the assistant page" className={cn(chipButton, "px-1.5")}>
            <Maximize2 className="size-3.5" aria-hidden />
          </Link>
        }
      />
    </aside>
  );
}
