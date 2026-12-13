"use client";

import { useEffect, useMemo, useState } from "react";

import { Body, Panel, SkeletonRows, Warnings } from "@/features/market/components/panel";
import { Segmented } from "@/features/market/components/segmented";
import { useLayoutMode } from "@/features/market/hooks/use-layout-mode";
import { useNow } from "@/features/market/hooks/use-now";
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
import { useBoxHeight } from "@/features/options/hooks/use-box-height";
import { useOptionsView } from "@/features/options/hooks/use-options-view";
import { MAX_WINDOW, WINDOWS, atmIvOf, atmStrikeOf, fitWindow, straddleOf, type ColumnSet } from "@/features/options/lib/chain-model";
import type { OptionSide, PayoffLeg } from "@/features/options/lib/payoff";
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

let legCounter = 0;
const nextLegId = () => `leg-${Date.now()}-${(legCounter += 1)}`;

function typing(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

/** The Options page: header figures, the chain, open interest, the smile and a local trade builder. */
export function OptionsChainPage() {
  const { view, update } = useOptionsView();
  const layout = useLayoutMode();
  const phone = layout === "phone";
  const now = useNow(30_000);
  const { underlying } = view;
  const [columnRef, columnHeight] = useBoxHeight<HTMLDivElement>();
  // Without a window in the URL, show as many strikes as fit the screen (at least 10). A phone scrolls the page.
  const strikeWindow = Math.min(MAX_WINDOW, view.windowSet || phone ? view.window : fitWindow(columnHeight));
  // The OI chart keeps its own size unless the owner chose a window.
  const oiWindow = view.windowSet || phone ? strikeWindow : Math.min(strikeWindow, 10);

  const [sellMode, setSellMode] = useState(false);
  const [legState, setLegState] = useState<{ key: string; legs: PayoffLeg[] }>({ key: "", legs: [] });

  const sessionQuery = useOptionSession(underlying);
  const startSession = useStartOptionSession(underlying);
  const hasSession = sessionQuery.data != null;
  const expiriesQuery = useOptionExpiries(underlying, hasSession);
  const expiries = useMemo(() => expiriesQuery.data?.expiries ?? sessionQuery.data?.expiries ?? [], [expiriesQuery.data, sessionQuery.data]);

  // Auto-start a session for the underlying when none exists yet (the same call the page always made).
  useEffect(() => {
    if (sessionQuery.isSuccess && sessionQuery.data == null && !startSession.isPending) startSession.mutate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionQuery.isSuccess, sessionQuery.data, underlying]);

  const expiry = useMemo(() => {
    if (expiries.length === 0) return null;
    if (view.expiry && expiries.includes(view.expiry)) return view.expiry;
    return firstUsefulExpiry(expiries, new Date());
  }, [expiries, view.expiry]);
  const nextExpiry = expiry ? (expiries[expiries.indexOf(expiry) + 1] ?? null) : null;

  const chainQuery = useOptionChain(underlying, expiry, strikeWindow);
  const pcrQuery = useOptionPcr(underlying, expiry);
  const maxPainQuery = useOptionMaxPain(underlying, expiry);
  const chain = chainQuery.data;
  const rows = useMemo(() => chain?.chain ?? [], [chain]);
  const spot = chain?.spot_ltp ?? sessionQuery.data?.spot_ltp ?? null;
  const atm = atmStrikeOf(rows, spot, chain?.atm_strike);
  const atmIv = atmIvOf(rows, atm);
  const straddle = straddleOf(rows, atm);

  const legsKey = `${underlying}:${expiry ?? ""}`;
  const legs = legState.key === legsKey ? legState.legs : [];

  function addLeg({ row, side, sell }: PickEvent) {
    const contract = row[side];
    if (!contract || row.strike == null || contract.ltp == null) return;
    const leg: PayoffLeg = {
      id: nextLegId(),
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
    setLegState((current) => ({ key: legsKey, legs: [...(current.key === legsKey ? current.legs : []), leg] }));
  }
  const changeLeg = (id: string, patch: Partial<PayoffLeg>) =>
    setLegState((current) => ({ key: legsKey, legs: current.legs.map((leg) => (leg.id === id ? { ...leg, ...patch } : leg)) }));
  const removeLeg = (id: string) => setLegState((current) => ({ key: legsKey, legs: current.legs.filter((leg) => leg.id !== id) }));
  const clearLegs = () => setLegState({ key: legsKey, legs: [] });

  // S flips whether a plain click buys or sells.
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key.toLowerCase() !== "s" || event.ctrlKey || event.metaKey || event.altKey || event.repeat || event.defaultPrevented) return;
      if (typing(event.target)) return;
      setSellMode((on) => !on);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const loading = chainQuery.isLoading || sessionQuery.isLoading || expiriesQuery.isLoading || (expiry == null && !sessionQuery.isError);
  const chainResult = { ...asResult(chainQuery, { asOf: chain?.updated_at, stale: chain?.stale, warnings: chain?.warnings }), isLoading: loading };

  const chainPanel = (
    <Panel
      title="Option chain"
      result={chainResult}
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
          <Segmented
            label="A click adds"
            value={sellMode ? "sell" : "buy"}
            onChange={(value) => setSellMode(value === "sell")}
            options={[
              { value: "buy", label: "Buy" },
              { value: "sell", label: "Sell", hint: "S" },
            ]}
          />
        </>
      }
    >
      <Body result={chainResult} skeleton={<SkeletonRows rows={10} />} className="flex min-h-0 flex-1 flex-col">
        {() =>
          rows.length === 0 ? (
            <p className="text-[13px] text-muted-foreground">Prices are on their way. The first prices take a few seconds.</p>
          ) : (
            <ChainTable
              rows={rows}
              spot={spot}
              atm={chain?.atm_strike ?? null}
              set={view.cols}
              phone={phone}
              sellMode={sellMode}
              centerKey={`${underlying}:${expiry}:${strikeWindow}`}
              onPick={addLeg}
            />
          )
        }
      </Body>
      <Warnings warnings={chain?.warnings ?? []} limit={1} />
    </Panel>
  );

  const wide = layout === "wide";
  const oi = <OiPanel underlying={underlying} expiry={expiry} window={oiWindow} spot={spot} chartHeight={280} className="flex-none" />;
  const smile = <SmilePanel underlying={underlying} expiry={expiry} nextExpiry={nextExpiry} chartHeight={wide ? 280 : 190} className="flex-none" />;
  const builder = (
    <BuilderPanel legs={legs} onChange={changeLeg} onRemove={removeLeg} onClear={clearLegs} spot={spot} atmIv={atmIv} expiry={expiry} now={now} split={wide} className="flex-none" />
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

  if (phone) {
    return (
      <div className="flex flex-col divide-y">
        {header}
        {chainPanel}
        {oi}
        {smile}
        {builder}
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
          {wide ? (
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
          {builder}
        </div>
      </div>
    </div>
  );
}
