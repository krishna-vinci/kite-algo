"use client";

/**
 * The two parts of the alert form that differ for a calculated number: what to
 * follow (options together, or a position), and the rule on it.
 *
 * Nothing is guessed: a strike, a side and a distance are all chosen, and the
 * nearest strike is offered as a button rather than filled in.
 */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatusBadge } from "@/components/operator/status-badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fetchOptionChain, fetchWatchablePositions } from "@/features/alerts/api";
import { InstrumentPicker } from "@/features/alerts/components/instrument-picker";
import { Choices, NumberInput, SELECT_CLASS } from "@/features/alerts/components/rule-fields";
import { useMarketQuote } from "@/features/alerts/hooks/use-market-stream";
import type { AlertDraft, Condition } from "@/features/alerts/lib/authoring";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import {
  expiryLabel, findPosition, formatAmount, newWatchRule, watchRuleKind, watchUnit,
  OPTION_MEASURES, type DistanceUnit, type OptionChain, type OptionMeasure, type WatchablePosition, type WatchLeg, type WatchRuleKind, type WatchSpec,
} from "@/features/alerts/lib/watch";
import { cn } from "@/lib/utils";

const INDICES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX"];
const symbolOf = (key: string) => key.split(":").slice(1).join(":");

/** Open positions, fetched only while a position is being chosen or shown. */
export function useWatchablePositions(scope: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ["alerts", "watchable-positions", scope],
    queryFn: () => fetchWatchablePositions(scope),
    enabled, staleTime: 15_000,
  });
}

// ---------------------------------------------------------------------------
// options together
// ---------------------------------------------------------------------------

type Shape = "straddle" | "strangle" | "custom" | "number";

export function OptionsPicker({
  scope, watch, onChange,
}: Readonly<{ scope: string | null; watch: WatchSpec | null; onChange: (next: WatchSpec | null) => void }>) {
  // A saved combination opens as its list of contracts, which is what it is.
  const [shape, setShape] = useState<Shape>(
    watch?.kind === "atm" ? watch.shape : watch?.kind === "legs" ? "custom" : watch?.kind === "option" ? "number" : "straddle");
  const [follow, setFollow] = useState(watch?.kind === "atm");
  const [underlying, setUnderlying] = useState(watch?.kind === "atm" ? watch.underlying : "NIFTY");
  const [expiry, setExpiry] = useState(watch?.kind === "atm" ? watch.expiry : "");
  const [call, setCall] = useState<number | null>(null);
  const [put, setPut] = useState<number | null>(null);
  const [width, setWidth] = useState(watch?.kind === "atm" && watch.width ? watch.width : 2);

  const name = underlying.trim().toUpperCase();
  const custom = shape === "custom";
  const chainQuery = useQuery({
    queryKey: ["alerts", "option-chain", scope, name],
    queryFn: () => fetchOptionChain(name, scope),
    enabled: !custom && shape !== "number" && name.length >= 2, staleTime: 10 * 60_000,
  });
  const chain = chainQuery.data;
  const { quote } = useMarketQuote(custom || shape === "number" ? null : chain?.spot ?? null);
  const day = chain?.expiries.find((item) => item.expiry === expiry) ?? chain?.expiries[0];
  const spot = quote?.last_price ?? null;
  const nearest = day && spot !== null
    ? day.strikes.reduce((best, item) => (Math.abs(item.strike - spot) < Math.abs(best.strike - spot) ? item : best), day.strikes[0])
    : null;

  /** What the current choices add up to, or null while something is missing. */
  const publish = (next: Partial<{
    shape: Shape; follow: boolean; name: string; expiry: string; call: number | null; put: number | null;
    width: number; chain: OptionChain | undefined;
  }>) => {
    const now = { shape, follow, name, expiry, call, put, width, chain, ...next };
    if (now.shape === "custom" || now.shape === "number") return;
    if (now.follow) {
      return onChange(now.name.length < 2 ? null : {
        kind: "atm", underlying: now.name, shape: now.shape, width: now.shape === "strangle" ? now.width : 0,
        expiry: now.expiry || "nearest", label: `${now.name} ATM ${now.shape}`,
      });
    }
    const listed = now.chain?.expiries.find((item) => item.expiry === now.expiry) ?? now.chain?.expiries[0];
    const above = listed?.strikes.find((item) => item.strike === now.call);
    const below = now.shape === "straddle" ? above : listed?.strikes.find((item) => item.strike === now.put);
    if (!listed || !above || !below) return onChange(null);
    const strikes = now.shape === "straddle" ? `${above.strike}` : `${below.strike}-${above.strike}`;
    onChange({
      kind: "legs", label: `${now.name} ${strikes} ${now.shape} ${expiryLabel(listed.expiry)}`,
      legs: [{ instrument: above.CE, weight: 1 }, { instrument: below.PE, weight: 1 }],
    });
  };

  const strikeField = (label: string, value: number | null, pick: (next: number | null) => void) => (
    <label className="flex flex-col gap-1 text-sm">
      <span className="text-xs text-muted-foreground">{label}</span>
      <select
        aria-label={label} className={SELECT_CLASS} value={value ?? ""}
        onChange={(event) => pick(event.target.value === "" ? null : Number(event.target.value))}
      >
        <option value="">Choose</option>
        {day?.strikes.map((item) => (
          <option key={item.strike} value={item.strike}>{item.strike.toLocaleString("en-IN")}</option>
        ))}
      </select>
    </label>
  );

  return (
    <div className="flex flex-col gap-4">
      <Choices
        label="Combination" value={shape}
        options={[
          { value: "straddle", label: "Straddle" },
          { value: "strangle", label: "Strangle" },
          { value: "custom", label: "Choose contracts" },
          { value: "number", label: "IV and open interest" },
        ]}
        onChange={(next) => {
          setShape(next as Shape);
          if (next === "custom") onChange(watch?.kind === "legs" ? watch : null);
          else if (next === "number") onChange(null);
          else publish({ shape: next as Shape });
        }}
      />

      {shape === "number" ? <ChainNumberPicker scope={scope} watch={watch} onChange={onChange} /> : custom ? (
        <LegsEditor legs={watch?.kind === "legs" ? watch.legs : []} onChange={onChange} />
      ) : (
        <>
          <Choices
            label="Strike" value={follow ? "follow" : "fixed"}
            options={[{ value: "fixed", label: "Fixed strike" }, { value: "follow", label: "Follow the money" }]}
            onChange={(next) => { setFollow(next === "follow"); publish({ follow: next === "follow" }); }}
          />
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-xs text-muted-foreground">Index or stock</span>
              <Input
                aria-label="Index or stock" list="option-underlyings" className="w-36 uppercase" value={underlying}
                onChange={(event) => {
                  setUnderlying(event.target.value);
                  setExpiry(""); setCall(null); setPut(null);
                  publish({ name: event.target.value.trim().toUpperCase(), expiry: "", call: null, put: null, chain: undefined });
                }}
              />
              <datalist id="option-underlyings">{INDICES.map((item) => <option key={item} value={item} />)}</datalist>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-xs text-muted-foreground">Expiry</span>
              <select
                aria-label="Expiry" className={SELECT_CLASS} value={follow ? expiry || "nearest" : day?.expiry ?? ""}
                onChange={({ target }) => {
                  setExpiry(target.value); setCall(null); setPut(null);
                  publish({ expiry: target.value, call: null, put: null });
                }}
              >
                {follow ? <option value="nearest">Nearest, then the next</option> : null}
                {chain?.expiries.map((item) => (
                  <option key={item.expiry} value={item.expiry}>{expiryLabel(item.expiry)}</option>
                ))}
              </select>
            </label>
            {!follow && shape === "straddle"
              ? strikeField("Strike price", call, (next) => { setCall(next); publish({ call: next }); }) : null}
            {!follow && shape === "strangle" ? (
              <>
                {strikeField("Put strike", put, (next) => { setPut(next); publish({ put: next }); })}
                {strikeField("Call strike", call, (next) => { setCall(next); publish({ call: next }); })}
              </>
            ) : null}
            {follow && shape === "strangle" ? (
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-xs text-muted-foreground">Strikes away, each side</span>
                <select
                  aria-label="Strikes away, each side" className={SELECT_CLASS} value={width}
                  onChange={(event) => { const next = Number(event.target.value); setWidth(next); publish({ width: next }); }}
                >
                  {Array.from({ length: 10 }, (_, index) => <option key={index} value={index + 1}>{index + 1}</option>)}
                </select>
              </label>
            ) : null}
            {!follow && shape === "straddle" && nearest && call !== nearest.strike ? (
              <Button
                type="button" size="sm" variant="outline"
                onClick={() => { setCall(nearest.strike); publish({ call: nearest.strike }); }}
              >
                Use {nearest.strike.toLocaleString("en-IN")}, nearest now
              </Button>
            ) : null}
          </div>
          <p className="text-xs text-muted-foreground">
            {spot !== null ? `${name} is at ${spot.toLocaleString("en-IN")}. ` : ""}
            {follow
              ? "The strike moves with the price. When it changes, the comparison starts again, so the change itself never fires."
              : "The same contracts are followed until they expire. The alert then ends and tells you."}
          </p>
          {chainQuery.isLoading ? <p className="text-xs text-muted-foreground">Loading expiries</p> : null}
          {chainQuery.error ? (
            <p role="alert" className="text-xs text-destructive">{alertsErrorMessage(chainQuery.error, "Expiries could not be loaded.")}</p>
          ) : null}
          {chain && !chain.expiries.length ? (
            <p role="status" className="text-xs text-warn">No option contracts are listed for {name}.</p>
          ) : null}
        </>
      )}
    </div>
  );
}

/** One number of the NIFTY chain recorded every five minutes. */
function ChainNumberPicker({
  scope, watch, onChange,
}: Readonly<{ scope: string | null; watch: WatchSpec | null; onChange: (next: WatchSpec | null) => void }>) {
  const saved = watch?.kind === "option" ? watch : null;
  const [measure, setMeasure] = useState<OptionMeasure | "">(saved?.measure ?? "");
  const [contract, setContract] = useState(saved?.instrument ?? "");
  const single = measure !== "" && OPTION_MEASURES[measure].contract;
  const chainQuery = useQuery({
    queryKey: ["alerts", "option-chain", scope, "NIFTY"], queryFn: () => fetchOptionChain("NIFTY", scope),
    enabled: single, staleTime: 10 * 60_000,
  });
  const { quote } = useMarketQuote(single ? chainQuery.data?.spot ?? null : null);
  const nearest = chainQuery.data?.expiries[0];
  const spot = quote?.last_price ?? null;
  // Only strikes next to the price are recorded, so the closest come first.
  const strikes = [...(nearest?.strikes ?? [])]
    .sort((a, b) => (spot === null ? a.strike - b.strike : Math.abs(a.strike - spot) - Math.abs(b.strike - spot)))
    .slice(0, spot === null ? undefined : 11).sort((a, b) => a.strike - b.strike);
  const contracts = strikes.flatMap((item) => (["CE", "PE"] as const).map((side) => ({
    key: item[side], label: `${item.strike.toLocaleString("en-IN")} ${side === "CE" ? "call" : "put"}`,
  })));

  const publish = (next: OptionMeasure | "", key: string) => {
    if (next === "") return onChange(null);
    if (!OPTION_MEASURES[next].contract) return onChange({ kind: "option", measure: next, label: "NIFTY options" });
    const chosen = contracts.find((item) => item.key === key);
    onChange(!key ? null : {
      kind: "option", measure: next, instrument: key,
      label: chosen && nearest ? `NIFTY ${chosen.label} ${expiryLabel(nearest.expiry)}` : saved?.label ?? symbolOf(key),
    });
  };

  return (
    <>
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs text-muted-foreground">NIFTY option number</span>
          <select
            aria-label="NIFTY option number" className={SELECT_CLASS} value={measure}
            onChange={({ target }) => { const next = target.value as OptionMeasure | ""; setMeasure(next); publish(next, contract); }}
          >
            <option value="">Choose</option>
            {([["Whole chain", false], ["One contract", true]] as const).map(([title, one]) => (
              <optgroup key={title} label={title}>
                {Object.entries(OPTION_MEASURES).filter(([, item]) => item.contract === one)
                  .map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
              </optgroup>
            ))}
          </select>
        </label>
        {single ? (
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs text-muted-foreground">Contract{nearest ? `, expiry ${expiryLabel(nearest.expiry)}` : ""}</span>
            <select
              aria-label="Contract" className={SELECT_CLASS} value={contract}
              onChange={({ target }) => { setContract(target.value); publish(measure, target.value); }}
            >
              <option value="">Choose</option>
              {contract && !contracts.some((item) => item.key === contract) ? <option value={contract}>{saved?.label ?? symbolOf(contract)}</option> : null}
              {contracts.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
            </select>
          </label>
        ) : null}
      </div>
      <p className="text-xs text-muted-foreground">
        Recorded every 5 minutes for the nearest NIFTY expiry, 5 strikes each side of the price, so it can fire up to about 5 minutes late.
        {measure === "iv_rank" ? " IV rank starts working after 60 recorded trading days." : ""}
        {single ? " Nothing is checked while the contract is more than 5 strikes away. The alert ends at expiry." : ""}
      </p>
      {single && chainQuery.isLoading ? <p className="text-xs text-muted-foreground">Loading contracts</p> : null}
      {single && chainQuery.error ? (
        <p role="alert" className="text-xs text-destructive">{alertsErrorMessage(chainQuery.error, "Contracts could not be loaded.")}</p>
      ) : null}
    </>
  );
}

function LegsEditor({ legs, onChange }: Readonly<{ legs: WatchLeg[]; onChange: (next: WatchSpec | null) => void }>) {
  const [list, setList] = useState(legs);
  const update = (next: WatchLeg[]) => {
    setList(next);
    const text = next.map((leg, index) =>
      `${leg.weight < 0 ? "-" : index ? "+" : ""}${Math.abs(leg.weight) > 1 ? `${Math.abs(leg.weight)}x` : ""}${symbolOf(leg.instrument)}`,
    ).join(" ");
    // One contract is an ordinary price alert, not a combination.
    onChange(next.length < 2 ? null : {
      kind: "legs", legs: next, label: text.length > 48 ? `${symbolOf(next[0].instrument)} and ${next.length - 1} more` : text,
    });
  };
  const setLeg = (index: number, weight: number) =>
    update(list.map((leg, at) => (at === index ? { ...leg, weight } : leg)));

  return (
    <div className="flex flex-col gap-3">
      <InstrumentPicker
        selected={list.map((leg) => leg.instrument)} acceptedExchanges={["NSE", "BSE", "NFO", "BFO"]}
        onChange={(keys) => update(keys.slice(0, 8).map((key) =>
          list.find((leg) => leg.instrument === key) ?? { instrument: key, weight: 1 }))}
      />
      {list.length ? (
        <ul className="flex flex-col gap-2" aria-label="Contracts together">
          {list.map((leg, index) => (
            <li key={leg.instrument} className="flex flex-wrap items-center gap-2 text-sm">
              <Choices
                label={`Side of ${symbolOf(leg.instrument)}`} value={leg.weight < 0 ? "minus" : "plus"}
                options={[{ value: "plus", label: "Add" }, { value: "minus", label: "Subtract" }]}
                onChange={(side) => setLeg(index, Math.abs(leg.weight) * (side === "minus" ? -1 : 1))}
              />
              <Input
                type="number" min={1} max={50} inputMode="numeric" className="w-16"
                aria-label={`Quantity of ${symbolOf(leg.instrument)}`} value={Math.abs(leg.weight)}
                onChange={(event) => {
                  const size = Math.min(50, Math.max(1, Math.round(Number(event.target.value) || 1)));
                  setLeg(index, leg.weight < 0 ? -size : size);
                }}
              />
              <span className="font-mono text-xs wrap-anywhere">{symbolOf(leg.instrument)}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-xs text-muted-foreground">
        Choose 2 to 8 contracts. Their prices are added or subtracted into one number. Nothing is checked while any of
        them has no fresh price.
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// my position
// ---------------------------------------------------------------------------

export function PositionPicker({
  scope, watch, onChange,
}: Readonly<{ scope: string | null; watch: WatchSpec | null; onChange: (next: WatchSpec) => void }>) {
  const query = useWatchablePositions(scope, true);
  const positions = query.data?.positions ?? [];
  const chosen = findPosition(watch, positions);

  if (query.isLoading) return <p className="text-sm text-muted-foreground">Loading your open positions</p>;
  if (query.error) {
    return <p role="alert" className="text-sm text-destructive">{alertsErrorMessage(query.error, "Your positions could not be loaded.")}</p>;
  }
  return (
    <div className="flex flex-col gap-2">
      {watch && !chosen ? (
        <p role="status" className="text-sm text-warn">{watch.label ?? "The saved position"} is not open now.</p>
      ) : null}
      {positions.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing is open now. An alert can follow a position only while you hold it.</p>
      ) : (
        <div role="radiogroup" aria-label="Open positions" className="max-h-72 divide-y divide-border/50 overflow-auto rounded-lg border">
          {positions.map((item) => (
            <label
              key={JSON.stringify(item.watch)}
              className={cn("flex cursor-pointer items-start gap-3 px-3 py-2.5 text-sm hover:bg-muted", item === chosen && "bg-muted")}
            >
              <input
                type="radio" name="position" className="mt-1" checked={item === chosen}
                onChange={() => onChange({ ...item.watch, label: item.label.slice(0, 48), measure: "pnl" } as WatchSpec)}
              />
              <span className="flex min-w-0 flex-col gap-0.5">
                <span className="flex flex-wrap items-center gap-2 font-medium">
                  {item.label}
                  <StatusBadge tone={item.book === "live" ? "positive" : "neutral"}>{item.book === "live" ? "Live" : "Paper"}</StatusBadge>
                </span>
                <span className="text-xs text-muted-foreground wrap-anywhere">{describePosition(item)}</span>
              </span>
            </label>
          ))}
        </div>
      )}
      <p className="text-xs text-muted-foreground">The alert follows partial exits and added quantity, and ends when the position is closed.</p>
    </div>
  );
}

function describePosition(item: WatchablePosition): string {
  const parts = item.legs?.length ? [`${item.legs.length} contracts`] : [];
  if (item.quantity) {
    const side = item.quantity > 0 ? "Bought" : "Sold";
    parts.push(`${side} ${Math.abs(item.quantity)}${item.average ? ` at ${formatAmount(item.average, "rupees")}` : ""}`);
  }
  if (item.pnl != null) parts.push(`P&L ${formatAmount(item.pnl, "rupees")}`);
  if (item.stop != null) parts.push(`stop ${formatAmount(item.stop, "rupees")}`);
  if (item.target != null) parts.push(`target ${formatAmount(item.target, "rupees")}`);
  return parts.join(" · ");
}

// ---------------------------------------------------------------------------
// the rule
// ---------------------------------------------------------------------------

const UNITS: Array<{ value: DistanceUnit; label: string }> = [
  { value: "points", label: "points" }, { value: "percent", label: "% of the price" }, { value: "rupees", label: "₹ in total" },
];

export function WatchRuleFields({
  draft, onChange, positions,
}: Readonly<{ draft: AlertDraft; onChange: (next: AlertDraft) => void; positions: readonly WatchablePosition[] }>) {
  const watch = draft.watch;
  const first = draft.conditions[0];
  if (!watch || !first) {
    return (
      <p className="text-sm text-muted-foreground">
        {draft.targeting === "position" ? "Choose a position first." : "Choose the options first."}
      </p>
    );
  }
  const kind = watchRuleKind(watch, first) ?? "level";
  const position = findPosition(watch, positions);
  const onPosition = watch.kind === "position" || watch.kind === "run";
  const near = kind === "near";
  // Which exit the distance is measured from is part of what is chosen here.
  const chosen = near && onPosition ? `${watch.measure}:${watch.kind === "run" ? watch.rule ?? "" : ""}` : kind;

  const setRule = (next: Partial<Condition>) => onChange({ ...draft, conditions: [{ ...first, ...next }] });
  const setValue = (value: number) => setRule({ right: { kind: "constant", value } });
  const setSpec = (next: Partial<WatchSpec>, condition?: Condition) =>
    onChange({ ...draft, watch: { ...watch, ...next } as WatchSpec, ...(condition ? { conditions: [condition] } : {}) });

  const options: Array<{ value: string; label: string }> = watch.kind === "option" ? [] : [
    { value: "level", label: onPosition ? "Profit or loss" : "Premium" },
    ...(watch.kind === "legs" ? [{ value: "day", label: "% today" }] : []),
    ...(watch.kind === "position"
      ? [{ value: "stop:", label: "Near the stop" }, { value: "target:", label: "Near the target" }] : []),
    ...(watch.kind === "run"
      ? (position?.rules ?? []).map((rule) => ({ value: `rule:${rule.key}`, label: `Near ${rule.label}` })) : []),
    { value: "fall", label: onPosition ? "Profit given back" : "Falls from its high" },
    ...(onPosition ? [] : [{ value: "rise", label: "Rises from its low" }]),
  ];
  // A saved rule whose exit is no longer listed still shows what it is.
  if (watch.kind !== "option" && !options.some((option) => option.value === chosen)) options.push({ value: chosen, label: "Near the saved exit" });

  const switchTo = (next: string) => {
    if (next === chosen) return;
    const [measure, key] = next.split(":");
    if (key === undefined) {
      const base = (onPosition ? { ...watch, measure: "pnl", rule: undefined, unit: undefined, level: undefined } : watch) as WatchSpec;
      return onChange({ ...draft, watch: base, conditions: [newWatchRule(next as WatchRuleKind)] });
    }
    const exit = position?.rules.find((rule) => rule.key === key);
    setSpec(
      (watch.kind === "run" ? { measure, rule: key, unit: exit?.unit } : { measure, unit: "points", level: undefined }) as Partial<WatchSpec>,
      newWatchRule("near"),
    );
  };

  const value = first.right.kind === "constant" ? first.right.value : Number.NaN;
  const unit = watchUnit(watch);
  const percent = first.left.kind === "field" && first.left.name.endsWith("_pct");
  const exit = watch.kind === "run" ? position?.rules.find((rule) => rule.key === watch.rule) : undefined;
  const known = watch.kind === "position" && watch.measure !== "pnl" ? position?.[watch.measure] : null;
  const amount = (label: string, shown: DistanceUnit | "ratio") => (
    <NumberInput
      label={label} value={value} onChange={setValue}
      prefix={shown === "rupees" ? "₹" : undefined}
      suffix={shown === "percent" ? "%" : shown === "points" ? "points" : undefined}
    />
  );

  return (
    <div className="flex flex-col gap-4">
      {options.length ? <Choices label="Kind of rule" value={chosen} options={options} onChange={switchTo} /> : null}

      {kind === "level" || kind === "day" ? (
        <div className="flex flex-wrap items-center gap-3">
          <Choices
            label="Direction" value={first.op}
            options={kind === "day"
              ? [{ value: "crosses_above", label: "Up by" }, { value: "crosses_below", label: "Down by" }]
              : [{ value: "crosses_above", label: "Goes above" }, { value: "crosses_below", label: "Goes below" }]}
            onChange={(op) => setRule({
              op, ...(kind === "day" ? { right: { kind: "constant" as const, value: Math.abs(value) * (op === "crosses_below" ? -1 : 1) } } : {}),
            })}
          />
          {kind === "day" ? (
            <NumberInput
              label="Percent" suffix="%" value={Math.abs(value)}
              onChange={(next) => setValue(Math.abs(next) * (first.op === "crosses_below" ? -1 : 1))}
            />
          ) : amount("Level", unit)}
        </div>
      ) : null}

      {kind === "fall" || kind === "rise" ? (
        <div className="flex flex-wrap items-center gap-3">
          {amount("Move", percent ? "percent" : unit)}
          {onPosition ? null : (
            <Choices
              label="Measured in" value={percent ? "percent" : "points"}
              options={[{ value: "points", label: "points" }, { value: "percent", label: "%" }]}
              onChange={(next) => onChange({ ...draft, conditions: [newWatchRule(kind, next === "percent")] })}
            />
          )}
        </div>
      ) : null}

      {near && watch.kind === "position" && watch.measure !== "pnl" ? (
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs text-muted-foreground">{watch.measure === "stop" ? "Stop price" : "Target price"}</span>
            <Input
              type="number" step="any" inputMode="decimal" className="w-32"
              aria-label={watch.measure === "stop" ? "Stop price" : "Target price"}
              placeholder={known != null ? String(known) : ""} value={watch.level ?? ""}
              onChange={(event) => setSpec({ level: event.target.value === "" ? undefined : Number(event.target.value) } as Partial<WatchSpec>)}
            />
          </label>
          <span className="pb-2 text-sm">Tell me within</span>
          <NumberInput label="Distance" value={value} onChange={setValue} />
          <select
            aria-label="Distance unit" className={SELECT_CLASS} value={unit}
            onChange={(event) => setSpec({ unit: event.target.value as DistanceUnit } as Partial<WatchSpec>)}
          >
            {UNITS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </select>
        </div>
      ) : null}
      {near && watch.kind === "run" ? (
        <div className="flex flex-wrap items-center gap-3 text-sm">Tell me within {amount("Distance", unit)}</div>
      ) : null}

      <p className="text-xs text-muted-foreground">
        {near && watch.kind === "position"
          ? known != null && watch.level === undefined
            ? `Your strategy’s ${watch.measure} is at ${formatAmount(known, "rupees")}. The alert follows it if it moves. `
            : `This position has no ${watch.measure} the app knows of, so type one. It does not place an order. ` : ""}
        {near && exit ? `Set at ${formatAmount(exit.level, exit.unit)}, ${exit.distance == null ? "not measured yet" : `${formatAmount(exit.distance, exit.unit)} away now`}. The alert follows it if it moves. ` : ""}
        {near && exit?.distance != null && exit.distance < value ? "It is already closer than that, so the alert waits until it moves away and comes back. " : ""}
        {kind === "level" && onPosition ? "For a loss, use a minus sign, such as -1500. " : ""}
        {kind === "day" ? "Compares the combined premium with the same contracts at the previous close." : ""}
        {kind === "fall" || kind === "rise"
          ? `The ${kind === "fall" ? "high" : "low"} is counted from when the alert is switched on.` : ""}
        {kind === "level" && !onPosition && watch.kind !== "option" ? "Premium is per share. Multiply it by the lot size for rupees." : ""}
      </p>
    </div>
  );
}
