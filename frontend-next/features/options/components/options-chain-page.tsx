"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { Body, Panel, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { Segmented } from "@/features/market/components/segmented";
import { useLayoutMode } from "@/features/market/hooks/use-layout-mode";
import { useNow } from "@/features/market/hooks/use-now";
import { marketErrorText } from "@/features/market/lib/errors";
import { BuilderPanel } from "@/features/options/components/builder-panel";
import { ChainTable, type PickEvent } from "@/features/options/components/chain-table";
import { OiPanel } from "@/features/options/components/oi-panel";
import { OptionsHeader } from "@/features/options/components/options-header";
import { SmilePanel } from "@/features/options/components/smile-panel";
import {
  useOptionChain,
  useOptionExpiries,
  useOptionMaxPain,
  useOptionPcr,
  useOptionSession,
  useStartOptionSession,
} from "@/features/options/hooks/use-options-queries";
import { useInstrumentLimit } from "@/features/live/hooks";
import { pageBudget } from "@/features/live/keys";
import { useBoxHeight } from "@/features/options/hooks/use-box-height";
import { useOptionsView } from "@/features/options/hooks/use-options-view";
import { MAX_WINDOW, UNDERLYING_LABELS, WINDOWS, atmIvOf, atmStrikeOf, fitWindow, straddleOf, type ColumnSet } from "@/features/options/lib/chain-model";
import type { OptionSide, PayoffLeg } from "@/features/options/lib/payoff";
import { strikesOf } from "@/features/options/lib/builder-legs";
import { applyPick } from "@/features/options/lib/legs";
import { asResult } from "@/features/options/lib/view-result";
import type { OptionUnderlying } from "@/lib/options/types";

const SETS: { value: ColumnSet; label: string }[] = [
  { value: "basic", label: "Basic" },
  { value: "greeks", label: "Greeks" },
  { value: "oi", label: "OI" },
];

/** An expiry that already closed today is not a useful first choice. */
export function firstUsefulExpiry(expiries: string[], now: Date): string {
  const ist = new Date(now.getTime() + 330 * 60_000).toISOString();
  const closed = ist.slice(11, 16) >= "15:30";
  return expiries.find((day) => (closed ? day > ist.slice(0, 10) : day >= ist.slice(0, 10))) ?? expiries[0];
}

/** Why there is no expiry to show yet: still loading, or a reason with at most one thing to press. */
type Setup = "loading" | { text: string; action?: string; onAction?: () => void };

/** The reason only: the notice already says what could not be loaded. */
const reason = (error: unknown) => marketErrorText(error).replace("Could not load this. ", "");

function Notice({ text, action, onAction }: Readonly<Exclude<Setup, "loading">>) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] text-muted-foreground">
      <p role="status">{text}</p>
      {action ? (
        <button type="button" onClick={onAction} className="rounded-md border px-2.5 py-1 font-medium text-foreground hover:bg-secondary max-lg:py-2">
          {action}
        </button>
      ) : null}
    </div>
  );
}

let legCounter = 0;
const nextLegId = () => `leg-${Date.now()}-${(legCounter += 1)}`;

/** The Options page: header figures, the chain, open interest, the smile and a local trade builder. */
export function OptionsChainPage() {
  const { view, update } = useOptionsView();
  const layout = useLayoutMode();
  const phone = layout === "phone";
  const now = useNow(30_000);
  const { underlying } = view;
  const limit = useInstrumentLimit();
  const [columnRef, columnHeight] = useBoxHeight<HTMLDivElement>();
  // Without a window in the URL, show as many strikes as fit the screen (at least 10). A phone scrolls the page.
  const strikeWindow = Math.min(MAX_WINDOW, view.windowSet || phone ? view.window : fitWindow(columnHeight));
  // The OI chart keeps its own size unless the owner chose a window.
  const oiWindow = view.windowSet || phone ? strikeWindow : Math.min(strikeWindow, 10);

  const draftRef = useRef<HTMLDivElement>(null);
  const [legState, setLegState] = useState<{ key: string; legs: PayoffLeg[] }>({ key: "", legs: [] });

  const sessionQuery = useOptionSession(underlying);
  const startSession = useStartOptionSession(underlying);
  const hasSession = sessionQuery.data != null;
  const expiriesQuery = useOptionExpiries(underlying, hasSession);
  const expiries = useMemo(() => expiriesQuery.data?.expiries ?? sessionQuery.data?.expiries ?? [], [expiriesQuery.data, sessionQuery.data]);

  // Start a session once when the underlying has none. A failure waits for the owner to retry.
  // The reset stops one underlying's result from being read as another's.
  const needsStart = sessionQuery.isSuccess && sessionQuery.data == null;
  const { mutate: start, reset: resetStart } = startSession;
  useEffect(() => {
    if (!needsStart) return;
    start();
    return () => resetStart();
  }, [needsStart, underlying, start, resetStart]);

  const expiry = useMemo(() => {
    if (expiries.length === 0) return null;
    if (view.expiry && expiries.includes(view.expiry)) return view.expiry;
    return firstUsefulExpiry(expiries, new Date());
  }, [expiries, view.expiry]);
  const nextExpiry = expiry ? (expiries[expiries.indexOf(expiry) + 1] ?? null) : null;

  const chainQuery = useOptionChain(underlying, expiry, strikeWindow);
  const pcrQuery = useOptionPcr(underlying, expiry);
  const maxPainQuery = useOptionMaxPain(underlying, expiry);
  // The query keeps the last chain while a new one loads. Never show or pick from another underlying or expiry.
  const kept = chainQuery.data;
  const chain = chainQuery.isPlaceholderData && (kept?.underlying !== underlying || kept?.expiry !== expiry) ? undefined : kept;
  const rows = useMemo(() => chain?.chain ?? [], [chain]);
  const pageStrikes = useMemo(() => strikesOf(chain), [chain]);
  const spot = chain?.spot_ltp ?? sessionQuery.data?.spot_ltp ?? null;
  const atm = atmStrikeOf(rows, spot, chain?.atm_strike);
  const atmIv = atmIvOf(rows, atm);
  const straddle = straddleOf(rows, atm);

  // Legs belong to the underlying; each carries its own expiry.
  const legsKey = underlying;
  const legs = legState.key === legsKey ? legState.legs : [];

  function addLeg({ row, side, sell }: PickEvent) {
    const contract = row[side];
    if (!contract || row.strike == null || contract.ltp == null) return;
    const pick: PayoffLeg = {
      id: nextLegId(),
      expiry: expiry ?? undefined,
      optionType: side === "ce" ? "CE" : "PE",
      side: (sell ? "SELL" : "BUY") as OptionSide,
      strike: row.strike,
      premium: contract.ltp,
      lots: 1,
      lotSize: contract.lot_size ?? 1,
      delta: contract.delta,
      gamma: contract.gamma,
      theta: contract.theta,
      vega: contract.vega,
      iv: contract.iv != null && contract.iv_source !== "expiry_fallback" ? contract.iv : null,
    };
    setLegState((current) => ({ key: legsKey, legs: applyPick(current.key === legsKey ? current.legs : [], pick) }));
  }
  const setLegs = (next: PayoffLeg[]) => setLegState({ key: legsKey, legs: next });

  function setupState(): Setup {
    const name = UNDERLYING_LABELS[underlying as OptionUnderlying];
    if (sessionQuery.isPaused || startSession.isPaused || expiriesQuery.isPaused) {
      return { text: "No connection. This continues when you are back online." };
    }
    if (sessionQuery.isFetching || startSession.isPending || expiriesQuery.isFetching) return "loading";
    if (sessionQuery.data === undefined || (sessionQuery.isError && !hasSession)) {
      return { text: `Options for ${name} could not be loaded. ${reason(sessionQuery.error)}`, action: "Retry", onAction: () => void sessionQuery.refetch() };
    }
    if (!hasSession) {
      if (startSession.isError) {
        return { text: `Option prices could not be started for ${name}. ${reason(startSession.error)}`, action: "Retry", onAction: () => start() };
      }
      if (startSession.isSuccess) {
        return { text: `Option prices for ${name} are not ready yet.`, action: "Try again", onAction: () => start() };
      }
      return "loading";
    }
    if (expiriesQuery.isError) {
      return { text: `Expiries for ${name} could not be loaded. ${reason(expiriesQuery.error)}`, action: "Retry", onAction: () => void expiriesQuery.refetch() };
    }
    if (expiriesQuery.data === undefined) return "loading";
    return { text: `No expiries are listed for ${name} right now.`, action: "Check again", onAction: () => void expiriesQuery.refetch() };
  }
  const setup = expiry == null ? setupState() : null;

  const chainResult = {
    ...asResult(chainQuery, { asOf: chain?.updated_at, stale: chain?.stale, warnings: chain?.warnings }),
    data: chain,
    isLoading: chainQuery.isLoading || (chainQuery.isPlaceholderData && chainQuery.isFetching),
  };

  const chainPanel = (
    <Panel
      title="Option chain"
      result={setup ? undefined : chainResult}
      quietBelowS={30}
      className="min-h-[300px]"
      actions={
        <>
          <Segmented label="Column set" value={view.cols} onChange={(cols) => update({ cols })} options={SETS} className={phone ? "hidden" : undefined} />
          <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
            Strikes
            <select
              aria-label="Strikes shown around the price"
              value={strikeWindow}
              onChange={(event) => update({ window: Number(event.target.value), windowSet: true })}
              className="h-7 rounded-md border bg-background px-1.5 text-[13px] text-foreground"
            >
              {[...new Set([...WINDOWS, strikeWindow])].sort((a, b) => a - b).map((n) => (
                <option key={n} value={n}>
                  ±{n}
                </option>
              ))}
            </select>
          </label>
        </>
      }
    >
      {setup === "loading" ? (
        <div aria-busy="true">
          <SkeletonRows rows={10} />
        </div>
      ) : setup ? (
        <Notice {...setup} />
      ) : (
      <Body result={chainResult} skeleton={<SkeletonRows rows={10} />} className="flex min-h-0 flex-1 flex-col">
        {() =>
          rows.length === 0 ? (
            <Notice
              text="No strikes for this expiry yet. Prices are on their way if it was just opened."
              action="Check again"
              onAction={() => void chainQuery.refetch()}
            />
          ) : (
            <ChainTable
              rows={rows}
              spot={spot}
              atm={chain?.atm_strike ?? null}
              set={view.cols}
              phone={phone}
              centerKey={`${underlying}:${expiry}:${strikeWindow}`}
              underlying={underlying}
              liveContracts={Math.floor(pageBudget(limit) / 2)}
              onPick={addLeg}
            />
          )
        }
      </Body>
      )}
      <Warnings warnings={chain?.warnings ?? []} limit={1} />
    </Panel>
  );

  const wide = layout === "wide";
  // Without an expiry these have nothing to ask for, and their own Retry would send an empty one.
  const oi = expiry ? (
    <OiPanel key={`oi-${underlying}`} underlying={underlying} expiry={expiry} window={oiWindow} spot={spot} chartHeight={280} className="flex-none" />
  ) : null;
  const smile = expiry ? (
    <SmilePanel key={`smile-${underlying}`} underlying={underlying} expiry={expiry} nextExpiry={nextExpiry} chartHeight={wide ? 280 : 190} className="flex-none" />
  ) : null;
  const builder = (
    <BuilderPanel
      legs={legs}
      setLegs={setLegs}
      underlying={underlying as OptionUnderlying}
      pageExpiry={expiry}
      expiries={expiries}
      pageStrikes={pageStrikes}
      lotSize={rows.find((row) => row.ce?.lot_size)?.ce?.lot_size ?? null}
      spot={spot}
      atmIv={atmIv}
      now={now}
      split={wide}
      className="flex-none"
    />
  );

  const header = (
    <OptionsHeader
      underlying={underlying as OptionUnderlying}
      onUnderlying={(value) => update({ underlying: value, expiry: null })}
      expiries={expiries}
      expiry={expiry}
      onExpiry={(day) => update({ expiry: day })}
      now={now}
      spot={spot}
      atmIv={atmIv}
      straddle={straddle}
      pcr={pcrQuery.data?.value ?? null}
      maxPain={maxPainQuery.data?.value ?? null}
    />
  );

  function reviewDraft() {
    draftRef.current?.scrollIntoView({ block: "start" });
    draftRef.current?.focus({ preventScroll: true });
  }

  if (phone) {
    const picked = legs.length > 0;
    return (
      <div className="flex flex-col divide-y">
        {header}
        {chainPanel}
        {oi}
        {smile}
        {/* Sits above the deck and tab bar while the chain is on screen, then rests just above the builder. */}
        <div
          className={
            picked
              ? "sticky bottom-[calc(5.5rem+1px+env(safe-area-inset-bottom))] z-20 flex items-center justify-between gap-3 border-t bg-background px-4 py-1.5"
              : "sr-only"
          }
        >
          <span role="status" className="text-[13px] font-medium tabular-nums">
            {picked ? `${legs.length} ${legs.length === 1 ? "leg" : "legs"} selected` : ""}
          </span>
          {picked ? (
            <button type="button" onClick={reviewDraft} className="h-10 rounded-md border px-3 text-[13px] font-medium hover:bg-secondary">
              Review draft
            </button>
          ) : null}
        </div>
        <div ref={draftRef} role="group" aria-label="Draft trade" tabIndex={-1} className="scroll-mt-12 outline-none">
          {builder}
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-[calc(100dvh-3rem-var(--deck-h,32px))] flex-col">
      {header}
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <div ref={columnRef} className="flex min-h-0 flex-col border-r">
          {chainPanel}
        </div>
        <div className="flex min-h-0 flex-col divide-y overflow-y-auto">
          <div className="flex shrink-0 items-center gap-2 px-4 py-2">
            <Segmented
              label="Right-hand panel"
              value={view.builder ? "builder" : "market"}
              onChange={(value) => update({ builder: value === "builder" })}
              options={[
                { value: "market", label: "Open interest and IV" },
                { value: "builder", label: legs.length > 0 ? `Builder (${legs.length})` : "Builder" },
              ]}
            />
          </div>
          {view.builder ? (
            builder
          ) : !expiry ? (
            <p className="px-4 py-3.5 text-[13px] text-muted-foreground">Open interest and IV show here once an expiry has loaded.</p>
          ) : wide ? (
            <div className="grid shrink-0 grid-cols-2 divide-x">
              {oi}
              {smile}
            </div>
          ) : (
            <>
              {oi}
              {smile}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
