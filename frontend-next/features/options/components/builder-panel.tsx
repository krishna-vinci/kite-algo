"use client";

import { useId, useMemo } from "react";

import { Panel } from "@/features/market/components/panel";
import { Sized } from "@/features/options/components/sized";
import { PayoffSvg } from "@/features/options/components/payoff-svg";
import { yearsToExpiry, sigmaPoints } from "@/features/options/lib/black-scholes";
import { computePayoffProfile, type PayoffLeg } from "@/features/options/lib/payoff";
import { buildPayoffView, netPremium } from "@/features/options/lib/payoff-view";
import { num, whole } from "@/features/market/lib/format";
import { rupees } from "@/lib/format";
import { cn } from "@/lib/utils";

type BuilderProps = Readonly<{
  legs: PayoffLeg[];
  onChange: (id: string, patch: Partial<PayoffLeg>) => void;
  onRemove: (id: string) => void;
  onClear: () => void;
  spot: number | null;
  atmIv: number | null;
  expiry: string | null;
  now: Date | null;
  /** Wide screens: legs and figures on the left, the payoff chart on the right. */
  split?: boolean;
  className?: string;
}>;

function Figure({ label, value, tone }: Readonly<{ label: string; value: string; tone?: string }>) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className={cn("text-[15px] leading-tight font-semibold tabular-nums", tone)}>{value}</dd>
    </div>
  );
}

/** A disabled-looking slot for the launcher. It sends nothing and says so on hover or focus. */
function LaunchSlot() {
  const tip = useId();
  return (
    <span className="group relative inline-flex">
      <button
        type="button"
        aria-disabled="true"
        aria-describedby={tip}
        onClick={(event) => event.preventDefault()}
        className="h-7 cursor-not-allowed rounded-md border px-3 text-[13px] font-medium text-muted-foreground opacity-60"
      >
        Launch this
      </button>
      <span
        id={tip}
        role="tooltip"
        className="pointer-events-none absolute top-full right-0 z-30 mt-1 hidden rounded-md border bg-popover px-2 py-1 text-xs whitespace-nowrap text-popover-foreground shadow-md group-focus-within:block group-hover:block"
      >
        Coming next
      </span>
    </span>
  );
}

const legName = (leg: PayoffLeg) => `${whole(leg.strike)} ${leg.optionType === "CE" ? "call" : "put"}`;

/** Legs picked from the chain, and what they would do. Local only: nothing here reaches the broker. */
export function BuilderPanel({ legs, onChange, onRemove, onClear, spot, atmIv, expiry, now, split = false, className }: BuilderProps) {
  const profile = useMemo(() => computePayoffProfile(legs), [legs]);
  const years = expiry && now ? yearsToExpiry(expiry, now) : 0;
  const sigma = spot != null && atmIv != null ? sigmaPoints(spot, atmIv, years) : null;
  const view = useMemo(
    () => buildPayoffView(legs, { spot, sigma, years, fallbackVol: atmIv ?? 0.15 }),
    [legs, spot, sigma, years, atmIv],
  );
  const premium = netPremium(legs);
  const g = profile.netGreeks;

  return (
    <Panel
      title="Builder"
      label="Builder and payoff"
      className={className}
      actions={
        <span className="ml-auto flex items-center gap-2">
          {legs.length > 0 ? (
            <button type="button" onClick={onClear} className="h-7 rounded-md px-2 text-[13px] text-muted-foreground hover:bg-secondary hover:text-foreground">
              Clear
            </button>
          ) : null}
          <LaunchSlot />
        </span>
      }
    >
      {legs.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">
          Pick strikes from the chain to try a trade without placing it. Hover a price and press B to buy or S to sell; pressing again adds or removes a lot.
        </p>
      ) : (
        <div className={cn("grid min-h-0 gap-x-5 gap-y-3", split && "grid-cols-2")}>
          <div className="flex min-w-0 flex-col gap-3">
          <ul className="divide-y border-y">
            {legs.map((leg) => (
              <li key={leg.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5 text-[13px]">
                <button
                  type="button"
                  onClick={() => onChange(leg.id, { side: leg.side === "BUY" ? "SELL" : "BUY" })}
                  aria-label={`${legName(leg)}: change to ${leg.side === "BUY" ? "sold" : "bought"}`}
                  className={cn("h-6 w-12 rounded-md border text-xs font-medium", leg.side === "BUY" ? "text-gain" : "text-loss")}
                >
                  {leg.side === "BUY" ? "Buy" : "Sell"}
                </button>
                <span className="min-w-0 flex-1 tabular-nums">
                  {legName(leg)} <span className="text-muted-foreground">at {num(leg.premium, 2)}</span>
                </span>
                <span className="flex items-center gap-1">
                  <button
                    type="button"
                    aria-label={`${legName(leg)}: one lot less`}
                    disabled={leg.lots <= 1}
                    onClick={() => onChange(leg.id, { lots: Math.max(1, leg.lots - 1) })}
                    className="size-6 rounded-md border disabled:opacity-40"
                  >
                    −
                  </button>
                  <span className="min-w-12 text-center tabular-nums">
                    {leg.lots} {leg.lots === 1 ? "lot" : "lots"}
                  </span>
                  <button
                    type="button"
                    aria-label={`${legName(leg)}: one lot more`}
                    onClick={() => onChange(leg.id, { lots: leg.lots + 1 })}
                    className="size-6 rounded-md border"
                  >
                    +
                  </button>
                </span>
                <button type="button" onClick={() => onRemove(leg.id)} aria-label={`Remove ${legName(leg)}`} className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground">
                  Remove
                </button>
              </li>
            ))}
          </ul>

          <dl className="grid grid-cols-3 gap-x-4 gap-y-2 sm:grid-cols-4">
            <Figure label="Max profit" value={profile.maxProfit === null ? "Unlimited" : rupees(profile.maxProfit, 0)} tone="text-gain" />
            <Figure label="Max loss" value={profile.maxLoss === null ? "Unlimited" : rupees(Math.abs(profile.maxLoss), 0)} tone="text-loss" />
            <Figure label={premium >= 0 ? "Net credit" : "Net debit"} value={rupees(Math.abs(premium), 0)} />
            <Figure label="Breakeven" value={profile.breakevens.length ? profile.breakevens.map((b) => whole(b)).join(", ") : "Never"} />
          </dl>
          <dl className="flex flex-wrap gap-x-5 gap-y-0.5 text-xs text-muted-foreground tabular-nums">
            <div className="flex gap-1.5">
              <dt>Delta</dt>
              <dd className="text-foreground">{num(g.delta, 1)}</dd>
            </div>
            <div className="flex gap-1.5">
              <dt>Gamma</dt>
              <dd className="text-foreground">{num(g.gamma, 3)}</dd>
            </div>
            <div className="flex gap-1.5">
              <dt>Theta</dt>
              <dd className="text-foreground">{num(g.theta, 1)}</dd>
            </div>
            <div className="flex gap-1.5">
              <dt>Vega</dt>
              <dd className="text-foreground">{num(g.vega, 1)}</dd>
            </div>
          </dl>

          </div>
          <div className="flex min-w-0 flex-col gap-2">
          {view ? (
            <Sized initial={{ w: 420, h: split ? 300 : 210 }} height={split ? 300 : 210} className="overflow-hidden">
              {({ w, h }) => <PayoffSvg view={view} spot={spot} breakevens={profile.breakevens} width={w} height={h} />}
            </Sized>
          ) : null}
          <p className="text-xs text-muted-foreground">
            Solid: at expiry. Dashed: today (estimated from each leg&apos;s volatility). Shaded: ±1σ and ±2σ from the at-the-money volatility
            {sigma != null ? `, ±${whole(sigma)} pts` : ""}.
          </p>
          </div>
        </div>
      )}
    </Panel>
  );
}
