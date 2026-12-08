"use client";

import { useEffect, useMemo, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { Empty, Figure, Figures, LoadError, LoadingRows, PageHeader, Section, Surface } from "@/components/shared/page";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { rupees, signedRupees } from "@/lib/format";
import { inMarketHours } from "@/lib/owner/market";
import { cn } from "@/lib/utils";
import { OPTION_UNDERLYINGS } from "@/lib/options/types";
import type { OptionChainRow, OptionContractView, OptionUnderlying } from "@/lib/options/types";
import {
  useOptionChain,
  useOptionExpiries,
  useOptionMaxPain,
  useOptionPcr,
  useOptionSession,
  useStartOptionSession,
} from "@/features/options/hooks/use-options-queries";
import { computePayoffProfile, totalPayoff, type OptionSide, type PayoffLeg } from "@/features/options/lib/payoff";

function fmtNum(value: number | null | undefined, dp = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "Not known";
  return value.toLocaleString("en-IN", { minimumFractionDigits: dp, maximumFractionDigits: dp });
}

function fmtInt(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "Not known";
  return Math.round(value).toLocaleString("en-IN");
}

/** Kite-style volatility: the server sends 0.138 for 13.8%. A borrowed value is not shown. */
function fmtIv(contract: OptionContractView | null): string {
  if (contract?.iv == null || contract.iv_source === "expiry_fallback") return "";
  return `${(contract.iv * 100).toFixed(1)}%`;
}

/** Price with its two actions. Adding a leg only changes the payoff chart. */
function PriceCell({
  contract,
  name,
  onPick,
}: Readonly<{ contract: OptionContractView | null; name: string; onPick: (side: OptionSide) => void }>) {
  if (contract?.ltp == null) return <TableCell className="text-center text-muted-foreground">No price</TableCell>;
  return (
    <TableCell>
      <div className="flex items-center justify-center gap-2">
        <span className="min-w-16 text-right font-medium">{fmtNum(contract.ltp)}</span>
        <span className="flex gap-1">
          {(["BUY", "SELL"] as const).map((side) => (
            <button
              key={side}
              type="button"
              onClick={() => onPick(side)}
              aria-label={`Add ${side === "BUY" ? "bought" : "sold"} ${name} to the payoff`}
              title={side === "BUY" ? "Add as bought" : "Add as sold"}
              className={cn(
                "size-6 rounded-sm border text-xs font-medium text-muted-foreground transition-colors",
                side === "BUY"
                  ? "hover:border-gain/50 hover:text-gain"
                  : "hover:border-loss/50 hover:text-loss",
              )}
            >
              {side === "BUY" ? "B" : "S"}
            </button>
          ))}
        </span>
      </div>
    </TableCell>
  );
}

/** Open interest as a number with a bar, so the heavy strikes stand out. */
function OiCell({ value, max, side }: Readonly<{ value: number | null | undefined; max: number; side: "ce" | "pe" }>) {
  const width = value && max > 0 ? Math.max(2, (value / max) * 100) : 0;
  return (
    <TableCell className={cn("relative hidden text-muted-foreground sm:table-cell", side === "ce" ? "text-right" : "text-left")}>
      <span
        aria-hidden
        className={cn("absolute inset-y-1.5 bg-secondary", side === "ce" ? "right-0 rounded-l-sm" : "left-0 rounded-r-sm")}
        style={{ width: `${width}%` }}
      />
      <span className="relative">{value ? compactIndian(value) : ""}</span>
    </TableCell>
  );
}

/** 47457865 becomes "4.75 cr", the way traders read it. */
function compactIndian(value: number): string {
  if (value >= 1e7) return `${(value / 1e7).toFixed(2)} cr`;
  if (value >= 1e5) return `${(value / 1e5).toFixed(1)} L`;
  return Math.round(value).toLocaleString("en-IN");
}

/** An expiry that already closed today is not a useful first choice. */
function firstUsefulExpiry(expiries: string[], now: Date): string {
  const ist = new Date(now.getTime() + 330 * 60_000).toISOString();
  const closed = ist.slice(11, 16) >= "15:30";
  return expiries.find((day) => (closed ? day > ist.slice(0, 10) : day >= ist.slice(0, 10))) ?? expiries[0];
}

function expiryLabel(day: string): string {
  return new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(
    new Date(day),
  );
}

let legIdCounter = 0;
function nextLegId(): string {
  legIdCounter += 1;
  return `leg-${Date.now()}-${legIdCounter}`;
}

export function OptionsChainPage() {
  const [underlying, setUnderlying] = useState<OptionUnderlying>("NIFTY");
  const [expiry, setExpiry] = useState<string | null>(null);
  const [legs, setLegs] = useState<PayoffLeg[]>([]);

  const sessionQuery = useOptionSession(underlying);
  const startSession = useStartOptionSession(underlying);
  const hasSession = sessionQuery.data != null;

  const expiriesQuery = useOptionExpiries(underlying, hasSession);
  const expiries = expiriesQuery.data?.expiries ?? sessionQuery.data?.expiries ?? [];

  // Auto-start a session for the underlying when none exists yet.
  useEffect(() => {
    if (sessionQuery.isSuccess && sessionQuery.data == null && !startSession.isPending) {
      startSession.mutate();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionQuery.isSuccess, sessionQuery.data, underlying]);

  // Reset the picked expiry when the underlying changes or the current one drops out.
  useEffect(() => {
    if (expiries.length === 0) return;
    if (!expiry || !expiries.includes(expiry)) {
      setExpiry(firstUsefulExpiry(expiries, new Date()));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [underlying, expiries.join(",")]);

  useEffect(() => {
    setLegs([]);
    setExpiry(null);
  }, [underlying]);

  const chainQuery = useOptionChain(underlying, expiry);
  const pcrQuery = useOptionPcr(underlying, expiry);
  const maxPainQuery = useOptionMaxPain(underlying, expiry);

  const chain = chainQuery.data;
  const atmStrike = chain?.atm_strike ?? null;

  function addLeg(row: OptionChainRow, optionType: "ce" | "pe", side: OptionSide) {
    const contract = row[optionType];
    if (!contract || row.strike === null || contract.ltp === null) return;
    setLegs((current) => [
      ...current,
      {
        id: nextLegId(),
        optionType: optionType === "ce" ? "CE" : "PE",
        side,
        strike: row.strike as number,
        premium: contract.ltp as number,
        lots: 1,
        lotSize: contract.lot_size ?? 1,
        delta: contract.delta,
        gamma: contract.gamma,
        theta: contract.theta,
        vega: contract.vega,
      },
    ]);
  }

  function updateLeg(id: string, patch: Partial<PayoffLeg>) {
    setLegs((current) => current.map((leg) => (leg.id === id ? { ...leg, ...patch } : leg)));
  }

  function removeLeg(id: string) {
    setLegs((current) => current.filter((leg) => leg.id !== id));
  }

  const payoff = useMemo(() => computePayoffProfile(legs), [legs]);
  // The profile runs from zero so its limits are exact. The chart shows only the
  // prices that could matter: around the strikes and today's price.
  const chart = useMemo(() => {
    if (legs.length === 0) return [];
    const marks = [...legs.map((leg) => leg.strike), ...(chain?.spot_ltp ? [chain.spot_ltp] : [])];
    const low = Math.min(...marks);
    const high = Math.max(...marks);
    const room = Math.max((high - low) * 0.6, high * 0.03);
    const right = Math.round(high + room);
    const left = Math.round(Math.max(0, low - room));
    const points = computePayoffProfile(legs, right).points.filter((point) => point.spot > left);
    return [{ spot: left, pnl: totalPayoff(legs, left) }, ...points];
  }, [legs, chain?.spot_ltp]);

  const rows = chain?.chain ?? [];
  const maxOi = Math.max(0, ...rows.flatMap((row) => [row.ce?.oi ?? 0, row.pe?.oi ?? 0]));
  const loading = chainQuery.isLoading || sessionQuery.isLoading || expiriesQuery.isLoading;
  const open = inMarketHours(new Date());

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Options"
        description={open ? "Live prices. Nothing here places an order." : "Market closed. These are the last prices. Nothing here places an order."}
        actions={
          <>
            <Select value={underlying} onValueChange={(value) => setUnderlying(value as OptionUnderlying)}>
              <SelectTrigger className="w-40" aria-label="Underlying">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {OPTION_UNDERLYINGS.map((u) => (
                  <SelectItem key={u} value={u}>
                    {u}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select value={expiry ?? ""} onValueChange={setExpiry} disabled={expiries.length === 0}>
              <SelectTrigger className="w-40" aria-label="Expiry">
                <SelectValue placeholder="Expiry" />
              </SelectTrigger>
              <SelectContent>
                {expiries.map((exp) => (
                  <SelectItem key={exp} value={exp}>
                    {expiryLabel(exp)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </>
        }
      />

      <Figures>
        <Figure label={underlying} loading={loading} value={fmtNum(chain?.spot_ltp)} />
        <Figure label="Nearest strike" loading={loading} value={fmtInt(atmStrike)} />
        <Figure label="Put/call ratio" loading={pcrQuery.isLoading} value={fmtNum(pcrQuery.data?.value, 2)} />
        <Figure
          label="Max pain"
          loading={maxPainQuery.isLoading}
          value={fmtNum(maxPainQuery.data?.value, 0)}
          note="Where option buyers lose most"
        />
      </Figures>

      <div className="grid items-start gap-8 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Section title="Option chain">
          <Surface>
            {loading ? (
              <LoadingRows rows={8} />
            ) : chainQuery.isError ? (
              <LoadError what="the option chain" onRetry={() => void chainQuery.refetch()} />
            ) : rows.length === 0 ? (
              <Empty title="Prices are on their way">The first prices take a few seconds.</Empty>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="hidden text-right sm:table-cell">Open interest</TableHead>
                    <TableHead className="hidden text-right md:table-cell">Volatility</TableHead>
                    <TableHead className="text-center">Calls</TableHead>
                    <TableHead className="text-center">Strike</TableHead>
                    <TableHead className="text-center">Puts</TableHead>
                    <TableHead className="hidden sm:table-cell">Open interest</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {rows.map((row) => {
                    const isAtm =
                      atmStrike !== null && row.strike !== null && Math.abs(row.strike - atmStrike) < 1e-6;
                    return (
                      <TableRow key={row.strike} className={cn(isAtm && "bg-secondary")}>
                        <OiCell value={row.ce?.oi} max={maxOi} side="ce" />
                        <TableCell className="hidden text-right text-muted-foreground md:table-cell">
                          {fmtIv(row.ce) || fmtIv(row.pe)}
                        </TableCell>
                        <PriceCell
                          contract={row.ce}
                          name={`${fmtInt(row.strike)} call`}
                          onPick={(side) => addLeg(row, "ce", side)}
                        />
                        <TableCell className="text-center font-semibold">
                          {fmtInt(row.strike)}
                          {isAtm ? <span className="sr-only"> nearest to the price</span> : null}
                        </TableCell>
                        <PriceCell
                          contract={row.pe}
                          name={`${fmtInt(row.strike)} put`}
                          onPick={(side) => addLeg(row, "pe", side)}
                        />
                        <OiCell value={row.pe?.oi} max={maxOi} side="pe" />
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            )}
          </Surface>
        </Section>

        <Section
          title="Payoff at expiry"
          className="xl:sticky xl:top-16"
          action={
            legs.length > 0 ? (
              <Button size="sm" variant="ghost" onClick={() => setLegs([])}>
                Clear
              </Button>
            ) : undefined
          }
        >
          {legs.length === 0 ? (
            <Surface>
              <Empty title="Try an options trade without placing it">
                Press B to add an option you would buy, or S for one you would sell. The profit and loss at expiry
                shows here.
              </Empty>
            </Surface>
          ) : (
            <div className="flex flex-col gap-5">
              <ul className="divide-y border-y">
                {legs.map((leg) => {
                  const name = `${fmtInt(leg.strike)} ${leg.optionType === "CE" ? "call" : "put"}`;
                  return (
                    <li key={leg.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2">
                      <Button
                        type="button"
                        size="xs"
                        variant="outline"
                        className={leg.side === "BUY" ? "text-gain" : "text-loss"}
                        aria-label={`${name}: change to ${leg.side === "BUY" ? "sold" : "bought"}`}
                        onClick={() => updateLeg(leg.id, { side: leg.side === "BUY" ? "SELL" : "BUY" })}
                      >
                        {leg.side === "BUY" ? "Buy" : "Sell"}
                      </Button>
                      <span className="min-w-0 flex-1">
                        {name} at {fmtNum(leg.premium)}
                      </span>
                      <span className="flex items-center gap-1">
                        <Button
                          type="button"
                          size="icon-xs"
                          variant="outline"
                          aria-label={`${name}: one lot less`}
                          disabled={leg.lots <= 1}
                          onClick={() => updateLeg(leg.id, { lots: Math.max(1, leg.lots - 1) })}
                        >
                          −
                        </Button>
                        <span className="min-w-12 text-center">
                          {leg.lots} {leg.lots === 1 ? "lot" : "lots"}
                        </span>
                        <Button
                          type="button"
                          size="icon-xs"
                          variant="outline"
                          aria-label={`${name}: one lot more`}
                          onClick={() => updateLeg(leg.id, { lots: leg.lots + 1 })}
                        >
                          +
                        </Button>
                      </span>
                      <Button type="button" size="xs" variant="ghost" onClick={() => removeLeg(leg.id)}>
                        Remove
                      </Button>
                    </li>
                  );
                })}
              </ul>

              <dl className="grid grid-cols-2 gap-x-6 gap-y-3">
                <div>
                  <dt className="text-muted-foreground">Max profit</dt>
                  <dd className="font-semibold text-gain">
                    {payoff.maxProfit === null ? "Unlimited" : rupees(payoff.maxProfit, 0)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Max loss</dt>
                  <dd className="font-semibold text-loss">
                    {payoff.maxLoss === null ? "Unlimited" : rupees(Math.abs(payoff.maxLoss), 0)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">No profit, no loss at</dt>
                  <dd className="font-medium">
                    {payoff.breakevens.length ? payoff.breakevens.map((b) => fmtInt(b)).join(", ") : "Never"}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Delta, theta, vega</dt>
                  <dd className="font-medium">
                    {fmtNum(payoff.netGreeks.delta, 1)}, {fmtNum(payoff.netGreeks.theta, 1)},{" "}
                    {fmtNum(payoff.netGreeks.vega, 1)}
                  </dd>
                </div>
              </dl>

              <div className="h-64 w-full text-xs">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={chart} margin={{ left: 0, right: 8, top: 8, bottom: 0 }}>
                    <CartesianGrid vertical={false} stroke="var(--border-soft)" />
                    <XAxis
                      dataKey="spot"
                      type="number"
                      domain={["dataMin", "dataMax"]}
                      tickFormatter={(v: number) => fmtInt(v)}
                      stroke="var(--dim)"
                      tickLine={false}
                    />
                    <YAxis
                      tickFormatter={(v: number) => (Math.abs(v) >= 1e5 ? compactIndian(Math.abs(v)).replace(/^/, v < 0 ? "−" : "") : fmtInt(v))}
                      stroke="var(--dim)"
                      tickLine={false}
                      axisLine={false}
                      width={64}
                    />
                    <Tooltip
                      formatter={(value) => [signedRupees(Math.round(Number(value))), "Result"]}
                      labelFormatter={(label) => `${underlying} at ${fmtInt(Number(label))}`}
                      contentStyle={{
                        background: "var(--popover)",
                        border: "1px solid var(--border)",
                        borderRadius: 6,
                        color: "var(--text)",
                      }}
                      itemStyle={{ color: "var(--text)" }}
                    />
                    <ReferenceLine y={0} stroke="var(--muted)" />
                    {chain?.spot_ltp != null && (
                      <ReferenceLine
                        x={chain.spot_ltp}
                        stroke="var(--blue)"
                        strokeDasharray="4 4"
                        label={{ value: "Now", fill: "var(--blue)", position: "insideTopRight", fontSize: 12 }}
                      />
                    )}
                    <Line type="linear" dataKey="pnl" stroke="var(--text)" dot={false} strokeWidth={2} isAnimationActive={false} />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </div>
          )}
        </Section>
      </div>
    </div>
  );
}
