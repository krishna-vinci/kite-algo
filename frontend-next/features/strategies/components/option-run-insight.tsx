"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Pnl } from "@/features/strategies/components/strategy-parts";
import { hostedScopeOf, type HostedScope } from "@/features/strategies/lib/modes";
import { dayAndTime, rupees, signedRupees } from "@/lib/format";
import { fetchOptionRunInsight, type OptionRunChange } from "@/lib/hosted-strategies/option-insight";
import type { OptionRunGreeks } from "@/lib/hosted-strategies/types";
import type { StrategyHolding, StrategyRowV2 } from "@/lib/owner/strategies-v2";

const NO_CHANGE: Record<string, string> = {
  no_recorded_marks: "No P&L has been recorded for this run yet.",
  too_little_history: "There is less than 5 minutes of recorded P&L to compare.",
};

const NO_ESTIMATE: Record<string, string> = {
  fill_times_unknown: "some fill times are not known",
  fills_in_window: "orders filled during this time",
  orders_in_progress: "the position is still changing",
  mark_stale: "the last recorded P&L is over a minute old",
  greeks_unavailable: "current Greeks are not available",
  index_missing: "the underlying's price was not recorded",
  move_too_large: "the underlying moved too far for a fair estimate",
};

/** Net premium of the open legs. Positive entry is a credit. Null when any entry or live price is missing. */
export function openPremium(holdings: StrategyHolding[]): { entry: number; close: number } | null {
  let entry = 0;
  let close = 0;
  for (const leg of holdings) {
    if (leg.average_price == null || leg.live_price == null) return null;
    entry -= leg.quantity * leg.average_price;
    close -= leg.quantity * leg.live_price;
  }
  return holdings.length > 0 ? { entry, close } : null;
}

function premiumText(holdings: StrategyHolding[]): string {
  const premium = openPremium(holdings);
  if (!premium) return "Premium cannot be worked out: an entry or live price is missing.";
  const { entry, close } = premium;
  const kept = entry - close;
  const opened = entry > 0 ? `Open legs took in ${rupees(entry)}` : `Open legs cost ${rupees(-entry)}`;
  const closing = close >= 0 ? `closing them now would cost about ${rupees(close)}` : `closing them now would bring in about ${rupees(-close)}`;
  const share = entry > 0 && close >= 0 && kept >= 0 ? ` (${Math.round((100 * kept) / entry)}% of the credit captured)` : "";
  return `${opened}; ${closing}. That is ${signedRupees(kept)}${share}, at the live prices above.`;
}

/** The latest theta (rupees per calendar day) held constant over the recorded time. Null when any part of that is not known. */
function timeDecay(change: OptionRunChange, greeks: OptionRunGreeks): { amount: number; span: string } | null {
  const days = (Date.parse(change.to_at ?? "") - Date.parse(change.from_at ?? "")) / 86_400_000;
  if (!greeks.available || greeks.theta == null || !Number.isFinite(greeks.theta) || !(days > 0)) return null;
  const minutes = Math.round(days * 1440);
  const hours = Math.floor(minutes / 60);
  return { amount: greeks.theta * days, span: [hours ? `${hours} hr` : "", minutes % 60 || !hours ? `${minutes % 60} min` : ""].filter(Boolean).join(" ") };
}

/** The recorded change in up to three estimated parts that add up to it. Only for an estimate the server vouches for. */
function Split({ estimate, decay, vega }: Readonly<{ estimate: NonNullable<OptionRunChange["estimate"]>; decay: { amount: number; span: string }; vega: number | null }>) {
  const parts: [string, number][] = [
    ["Underlying's move, estimated", estimate.underlying],
    [`Time decay over ${decay.span}, estimated`, decay.amount],
    ["Not explained", estimate.remainder - decay.amount],
  ];
  return (
    <>
      <dl className="divide-y border-y">
        {parts.map(([name, value]) => (
          <div key={name} className="flex justify-between gap-3 py-1">
            <dt className="text-muted-foreground">{name}</dt>
            <dd className="shrink-0 tabular-nums">{rate(value)}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted-foreground">
        Time decay assumes the latest theta stayed constant. It is not theta actually earned. The part not explained can be volatility, spreads, changing Greeks and estimate error together.
        {vega != null && Number.isFinite(vega) ? ` For scale, volatility up 1 point would be about ${rate(vega)} at the latest vega. How far volatility moved was not recorded, so its share is not known.` : ""}
      </p>
    </>
  );
}

function ChangeText({ change, greeks, now }: Readonly<{ change: OptionRunChange; greeks: OptionRunGreeks; now: Date }>) {
  if (!change.available) return <p>{NO_CHANGE[change.reason] ?? "The recorded P&L could not be read."}</p>;
  const { index_change: move } = change;
  const estimate = change.stale ? null : change.estimate;
  const decay = estimate ? timeDecay(change, greeks) : null;
  return (
    <>
      <p>
        <Pnl value={change.mtm_change} className="font-medium" /> from {dayAndTime(change.from_at, now)} to {dayAndTime(change.to_at, now)}
        {move == null ? "." : `, while the underlying moved ${move > 0 ? "+" : move < 0 ? "−" : ""}${Math.abs(move).toLocaleString("en-IN")} points.`}
      </p>
      {change.stale ? <p className="text-xs font-medium text-warn">Not current · this is the last recorded P&amp;L</p> : null}
      {estimate && decay ? <Split estimate={estimate} decay={decay} vega={greeks.vega} /> : (
        <p className="text-muted-foreground">
          {estimate
            ? `The underlying's move explains about ${signedRupees(estimate.underlying)}. The other ${signedRupees(estimate.remainder)} is time decay, volatility, spreads and estimate error together. The records cannot split them.`
            : `The cause cannot be estimated: ${NO_ESTIMATE[change.estimate_reason || (change.stale ? "mark_stale" : "")] ?? "the records are incomplete"}.`}
        </p>
      )}
    </>
  );
}

/** A non-zero rate never reads as zero. */
function rate(value: number | null): string {
  return value != null && value !== 0 && Math.abs(value) < 0.01 ? "Under ₹0.01" : signedRupees(value);
}

function Exposure({ greeks }: Readonly<{ greeks: OptionRunGreeks }>) {
  if (!greeks.available) {
    return <p>{greeks.reason === "option_greeks_stale" ? "The latest Greeks are too old to use." : "Current Greeks are not available for every open leg."}</p>;
  }
  const items: [string, number | null][] = [
    ["Underlying up 1 point (delta)", greeks.delta],
    ["Delta change per point (gamma)", greeks.gamma],
    ["One day passing (theta)", greeks.theta],
    ["Volatility up 1 point (vega)", greeks.vega],
  ];
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
        {items.map(([name, value]) => (
          <div key={name} className="min-w-0">
            <dt className="text-xs text-dim">{name}</dt>
            <dd className="mt-0.5 tabular-nums">{rate(value)}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted-foreground">
        Each assumes nothing else changes. Theta is a rate, not money earned. A small delta is not low risk: it shifts as the price moves.
      </p>
    </>
  );
}

function InsightBody({ row, runId, scope }: Readonly<{ row: StrategyRowV2; runId: string; scope: HostedScope }>) {
  const query = useQuery({
    queryKey: ["strategies-v2", "option-insight", row.strategy_id, runId, scope],
    queryFn: ({ signal }) => fetchOptionRunInsight(row.strategy_id, runId, scope, signal),
    refetchOnWindowFocus: false,
    gcTime: 0,
  });
  const data = query.data?.environment === scope && query.data.option_run_id === runId ? query.data : undefined;
  const readAt = data ? new Date(data.read_at) : null;
  const { realized, unrealized, as_of: asOf } = row.pnl;

  return (
    <div className="mt-3 flex flex-col gap-4 text-[13px]">
      <section aria-label="Premium" className="flex flex-col gap-1">
        <p>{premiumText(row.holdings)}</p>
        <p className="text-muted-foreground">
          Whole strategy, before charges: open <Pnl value={unrealized} /> · booked <Pnl value={realized} />
          {asOf ? <> · <time dateTime={asOf}>{dayAndTime(asOf, readAt ?? new Date(asOf))}</time></> : " · time not known"}
        </p>
      </section>
      {query.isLoading ? <p role="status" className="text-muted-foreground">Reading recent P&amp;L and Greeks…</p>
        : query.isError || !data || !readAt ? <p role="alert">Recent P&amp;L and Greeks could not be read.</p> : (
          <>
            <section aria-label="Recent change" className="flex flex-col gap-1">
              <h3 className="font-medium">Recent change</h3>
              <ChangeText change={data.change} greeks={data.greeks} now={readAt} />
            </section>
            <section aria-label="Exposure" className="flex flex-col gap-2">
              <h3 className="font-medium">Exposure when read</h3>
              <Exposure greeks={data.greeks} />
            </section>
          </>
        )}
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        {readAt && !query.isError ? <span>Read {dayAndTime(data?.read_at, readAt)}. It does not update by itself.</span> : null}
        <Button size="sm" variant="ghost" disabled={query.isFetching} onClick={() => void query.refetch()}>Refresh</Button>
      </div>
    </div>
  );
}

/** Closed by default, and it reads nothing until opened. Hidden unless every open leg belongs to one run in a known book. */
export function OptionRunInsight({ row }: Readonly<{ row: StrategyRowV2 }>) {
  const [open, setOpen] = useState(false);
  const runId = row.option_run_id;
  const scope = hostedScopeOf(row.mode);
  if (!runId || !scope || row.holdings.length === 0 || row.holdings.some((leg) => leg.run_id !== runId)) return null;
  return (
    <details className="border-b px-4 py-3" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-[15px] font-semibold">What changed, and exposure now</summary>
      {open ? <InsightBody key={`${runId}:${scope}`} row={row} runId={runId} scope={scope} /> : null}
    </details>
  );
}
