"use client";

import { ChevronUp } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";

import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { AlertsTab } from "@/features/deck/components/alerts-tab";
import { OrdersTab } from "@/features/deck/components/orders-tab";
import { PositionsTab } from "@/features/deck/components/positions-tab";
import { StrategiesTab } from "@/features/deck/components/strategies-tab";
import { useAlertFeed, useDeckPortfolio, useDeckSession, useDeckSignals } from "@/features/deck/hooks/use-deck-data";
import { useDeckState } from "@/features/deck/hooks/use-deck-state";
import { DECK_TABS, summarize, tabForKey, tabInfo, type DeckProblem, type DeckSummary, type DeckTab, type TabInfo } from "@/features/deck/lib/deck-model";
import { COLLAPSED_PX, clampHeight } from "@/features/deck/lib/deck-state";
import { useLayoutMode } from "@/features/market/hooks/use-layout-mode";
import { gainClass, signedRupees } from "@/lib/format";
import { cn } from "@/lib/utils";

function typing(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

/** The same count as the top bar. Click it to open the deck where the first problem shows. */
function ProblemBadge({ problems, onOpen }: Readonly<{ problems: DeckProblem[]; onOpen: (tab: DeckTab) => void }>) {
  if (problems.length === 0) return null;
  const label = `${problems.length} ${problems.length === 1 ? "problem" : "problems"}`;
  return (
    <button
      type="button"
      onClick={() => onOpen(problems[0].tab)}
      title={problems.map((p) => p.text).join("\n")}
      aria-label={`${label}: ${problems.map((p) => p.text).join(", ")}. Open the deck`}
      className="mr-2 shrink-0 rounded-full bg-loss px-2 py-px text-xs font-semibold text-primary-foreground"
    >
      {label}
    </button>
  );
}

function SummaryLine({ summary, stale }: Readonly<{ summary: DeckSummary; stale: boolean }>) {
  const n = (value: number | null) => (value == null ? "–" : String(value));
  return (
    <span className="flex min-w-0 items-center gap-3 text-[13px] whitespace-nowrap sm:gap-4">
      <span>
        <span className="text-muted-foreground">
          <span className="max-sm:hidden">P&amp;L today </span>
          <span className="sm:hidden">P&amp;L </span>
        </span>
        <span className={cn("font-semibold tabular-nums", summary.totalPnl == null ? "text-muted-foreground" : gainClass(summary.totalPnl))}>
          {summary.totalPnl == null ? "–" : signedRupees(summary.totalPnl)}
        </span>
      </span>
      <span className="tabular-nums text-muted-foreground">
        {n(summary.activeStrategies)} <span className="max-sm:hidden">{summary.activeStrategies === 1 ? "active strategy" : "active strategies"}</span>
        <span className="sm:hidden">active</span>
      </span>
      <span className="tabular-nums text-muted-foreground">
        {n(summary.workingOrders)} <span className="max-sm:hidden">{summary.workingOrders === 1 ? "working order" : "working orders"}</span>
        <span className="sm:hidden">open</span>
      </span>
      {summary.needsAction ? (
        <span className="font-medium text-loss tabular-nums">
          {summary.needsAction} <span className="max-sm:hidden">{summary.needsAction === 1 ? "needs you" : "need you"}</span>
          <span className="sm:hidden">!</span>
        </span>
      ) : null}
      {stale ? <span className="text-xs text-warn max-sm:hidden">Prices may be old</span> : null}
    </span>
  );
}

function Tabs({ tab, onTab, info }: Readonly<{ tab: DeckTab; onTab: (tab: DeckTab) => void; info: Record<DeckTab, TabInfo> }>) {
  return (
    <div role="tablist" aria-label="Deck" className="flex flex-wrap items-center gap-0.5">
      {DECK_TABS.map((item) => (
        <button
          key={item.value}
          type="button"
          role="tab"
          id={`deck-tab-${item.value}`}
          aria-selected={tab === item.value}
          aria-controls="deck-panel"
          aria-keyshortcuts={item.key}
          onClick={() => onTab(item.value)}
          className={cn(
            "inline-flex h-6 items-center gap-1.5 rounded-[5px] px-2.5 text-[13px] whitespace-nowrap",
            tab === item.value ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {item.label}
          {info[item.value].count != null ? <span className="text-[11px] text-muted-foreground tabular-nums">{info[item.value].count}</span> : null}
          {info[item.value].attention ? (
            <span role="img" aria-label="needs you" className="size-1.5 rounded-full bg-loss" />
          ) : null}
        </button>
      ))}
    </div>
  );
}

function DeckBody() {
  const phone = useLayoutMode() === "phone";
  const [state, setState] = useDeckState();
  const [tab, setTab] = useState<DeckTab>("strategies");
  const [drag, setDrag] = useState<number | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const open = state.open;

  const portfolio = useDeckPortfolio();
  const signals = useDeckSignals();
  const alerts = useAlertFeed(open && tab === "alerts");
  const summary = summarize({ portfolio: portfolio.data, problems: signals.problems, accountDayPnl: signals.accountDayPnl, strategies: signals.strategies.data?.strategies });
  const info = tabInfo({ portfolio: portfolio.data, strategies: signals.strategies.data?.strategies, alerts: alerts.data });

  const viewport = typeof window === "undefined" ? 900 : window.innerHeight;
  const height = clampHeight(drag ?? state.height, viewport);
  const occupied = phone ? 0 : open ? height : COLLAPSED_PX;

  // Pages that fill the screen subtract the deck's height, so nothing sits under it.
  useEffect(() => {
    document.documentElement.style.setProperty("--deck-h", `${occupied}px`);
    return () => {
      document.documentElement.style.removeProperty("--deck-h");
    };
  }, [occupied]);

  // Backtick toggles from anywhere, unless the owner is typing.
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "`" || event.ctrlKey || event.metaKey || event.altKey || event.repeat || event.defaultPrevented) return;
      if (typing(event.target)) return;
      event.preventDefault();
      setState({ open: !open });
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, setState]);

  // 1 to 4 switch tabs, only while focus is inside the deck (the Market page uses 1 and 2 too).
  function onDeckKeyDown(event: ReactKeyboardEvent) {
    if (event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return;
    if (!root.current?.contains(event.target as Node)) return;
    const next = tabForKey(event.key);
    if (next) {
      event.preventDefault();
      setTab(next);
    }
  }

  function startDrag(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    const startY = event.clientY;
    const startHeight = height;
    let latest = startHeight;
    const move = (e: PointerEvent) => {
      latest = clampHeight(startHeight + (startY - e.clientY), window.innerHeight);
      setDrag(latest);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      setDrag(null);
      setState({ height: latest });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }

  function onHandleKey(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    setState({ height: clampHeight(height + (event.key === "ArrowUp" ? 24 : -24), window.innerHeight) });
  }

  function openOn(next: DeckTab) {
    setTab(next);
    setState({ open: true });
  }

  const bar = (
    <>
      <button
        type="button"
        onClick={() => setState({ open: !open })}
        aria-expanded={open}
        aria-controls="deck-panel"
        aria-label={open ? "Collapse the deck" : "Open the deck"}
        className="flex h-8 min-w-0 items-center gap-3 pl-4 text-left hover:bg-secondary/40 lg:pl-5"
      >
        <ChevronUp className={cn("size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")} aria-hidden />
        <SummaryLine summary={summary} stale={portfolio.data?.stale === true || portfolio.error != null} />
      </button>
      <span className="w-3 shrink-0" />
      <ProblemBadge problems={summary.problems} onOpen={openOn} />
      <button
        type="button"
        tabIndex={-1}
        aria-hidden
        onClick={() => setState({ open: !open })}
        className="h-8 min-w-0 flex-1 text-right hover:bg-secondary/40"
      >
        <kbd className="mr-2 hidden rounded-sm border px-1 font-mono text-[11px] text-dim lg:inline">{"`"}</kbd>
      </button>
    </>
  );

  const content = (
    <div id="deck-panel" role="tabpanel" aria-labelledby={`deck-tab-${tab}`} tabIndex={-1} className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto lg:overflow-x-auto">
      {tab === "positions" ? <PositionsTab query={portfolio} compact={phone} /> : null}
      {tab === "orders" ? <OrdersTab query={portfolio} compact={phone} /> : null}
      {tab === "strategies" ? <StrategiesTab query={signals.strategies} portfolio={portfolio.data} compact={phone} /> : null}
      {tab === "alerts" ? <AlertsTab query={alerts} /> : null}
    </div>
  );

  if (phone) {
    return (
      <div ref={root} onKeyDown={onDeckKeyDown}>
        <div className="fixed inset-x-0 bottom-[calc(3.5rem+env(safe-area-inset-bottom))] z-30 flex border-t bg-background">{bar}</div>
        <Sheet open={open} onOpenChange={(next) => setState({ open: next })}>
          <SheetContent side="bottom" className="h-[75dvh] gap-0 rounded-t-xl">
            <SheetTitle className="sr-only">Positions, orders, strategies and alerts</SheetTitle>
            <SheetDescription className="sr-only">Live account summary</SheetDescription>
            <div className="flex items-center gap-2 border-b px-3 py-2 pr-12">
              <Tabs tab={tab} onTab={setTab} info={info} />
            </div>
            {content}
          </SheetContent>
        </Sheet>
      </div>
    );
  }

  return (
    <div
      ref={root}
      onKeyDown={onDeckKeyDown}
      data-testid="bottom-deck"
      className="sticky bottom-0 z-20 flex flex-col border-t bg-background"
      style={{ height: open ? height : COLLAPSED_PX }}
    >
      {open ? (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label="Resize the deck"
          aria-valuemin={160}
          aria-valuenow={height}
          tabIndex={0}
          onPointerDown={startDrag}
          onKeyDown={onHandleKey}
          className="absolute inset-x-0 -top-1 z-10 h-2 cursor-row-resize touch-none hover:bg-border focus-visible:bg-border"
        />
      ) : null}
      <div className="flex h-8 shrink-0 items-center pr-4 lg:pr-5">
        {bar}
        {open ? <Tabs tab={tab} onTab={setTab} info={info} /> : null}
      </div>
      {open ? <div className="flex min-h-0 flex-1 flex-col border-t">{content}</div> : null}
    </div>
  );
}

/** The deck exists on every signed-in page and nowhere else. */
export function BottomDeck() {
  const session = useDeckSession();
  if (session.data?.appAuthenticated !== true) return null;
  return <DeckBody />;
}
