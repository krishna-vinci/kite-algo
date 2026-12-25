"use client";

/**
 * "Tell me when": one rule as a price level, a percentage move, today's change or an indicator.
 *
 * The side of a crossing is never guessed: a rule without one keeps an empty
 * operator, and the editor asks for it before anything can be saved. A rule that
 * does not fit these shapes is edited in the full condition editor.
 */

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { alertIndicators, indicatorOperand, type AlertDraft, type Condition, type Operand } from "@/features/alerts/lib/authoring";
import {
  TARGET_SHORTCUTS, candleWords, describeTarget, formatPrice, isTodaysChange, offsetPrice,
  timeframeOptions,
} from "@/features/alerts/lib/plain-language";
import type { AlertsCapabilities } from "@/features/alerts/types";
import { cn } from "@/lib/utils";

export const SELECT_CLASS = "h-9 min-w-0 rounded-md border bg-background px-2 text-sm max-sm:h-11";

export type RuleKind = "price" | "day" | "move" | "indicator";

const PRICE_FIELDS = new Set(["ltp", "close"]);
const isPrice = (operand: Operand) => operand.kind === "field" && PRICE_FIELDS.has(operand.name);

/** The simple shape a condition fits, or null when it needs the full editor. */
export function ruleKind(condition: Condition | undefined): RuleKind | null {
  if (!condition || condition.hysteresis) return null;
  const { left, op, right } = condition;
  if (op === "rises_pct" || op === "falls_pct") {
    return left.kind === "field" && left.name === "close" && right.kind === "constant" ? "move" : null;
  }
  if (isTodaysChange({ left, right })) {
    // "Up" is a positive limit and "down" a negative one; other mixes need the full editor.
    if (op === "") return "day";
    const value = (right as { value: number }).value;
    return (op === "crosses_above" && !(value < 0)) || (op === "crosses_below" && !(value > 0)) ? "day" : null;
  }
  if (op !== "" && !(op in LEVEL_WORDS)) return null;
  if (isPrice(left) && right.kind === "constant") return "price";
  const simple = (side: Operand) => side.kind === "indicator" || isPrice(side);
  if ((left.kind === "indicator" || right.kind === "indicator") && simple(left) && (right.kind === "constant" || simple(right))) {
    return "indicator";
  }
  return null;
}

const LEVEL_WORDS: Record<string, string> = {
  crosses_above: "Crosses above",
  crosses_below: "Crosses below",
  gt: "Is above",
  gte: "Is at or above",
  lt: "Is below",
  lte: "Is at or below",
};
const DAY_WORDS: Record<string, string> = { crosses_above: "Up by", crosses_below: "Down by" };
const MOVE_WORDS: Record<string, string> = { rises_pct: "Rises by", falls_pct: "Falls by" };

/** The stored limit: a fall is a negative change. */
const signedChange = (op: string, percent: number) =>
  op === "crosses_below" ? -Math.abs(percent) : Math.abs(percent);

/** One row of choices, for two to four short options. */
export function Choices({
  label, options, value, onChange,
}: Readonly<{
  label: string;
  options: ReadonlyArray<{ value: string; label: string }>;
  value: string;
  onChange: (next: string) => void;
}>) {
  return (
    <div role="radiogroup" aria-label={label} className="flex w-fit max-w-full flex-wrap gap-1 rounded-lg bg-muted p-1">
      {options.map((option) => (
        <label
          key={option.value}
          className={cn(
            "cursor-pointer rounded-md px-3 py-1.5 text-sm has-focus-visible:ring-2 has-focus-visible:ring-ring max-sm:py-2.5",
            value === option.value ? "bg-background font-medium shadow-sm" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <input
            type="radio" className="sr-only" name={label}
            checked={value === option.value} onChange={() => onChange(option.value)}
          />
          {option.label}
        </label>
      ))}
    </div>
  );
}

export function NumberInput({
  label, value, onChange, prefix, suffix,
}: Readonly<{ label: string; value: number; onChange: (next: number) => void; prefix?: string; suffix?: string }>) {
  return (
    <span className="flex items-center gap-1.5">
      {prefix ? <span aria-hidden className="text-muted-foreground">{prefix}</span> : null}
      <Input
        type="number" step="any" inputMode="decimal" aria-label={label} className="w-32"
        value={Number.isFinite(value) ? value : ""}
        onChange={(event) => onChange(event.target.value === "" ? Number.NaN : Number(event.target.value))}
      />
      {suffix ? <span aria-hidden className="text-muted-foreground">{suffix}</span> : null}
    </span>
  );
}

/** One side of an indicator rule: the price, an indicator with its period, or a number. */
function Side({
  label, value, onChange, capabilities, allowNumber = false,
}: Readonly<{
  label: string;
  value: Operand;
  onChange: (next: Operand) => void;
  capabilities: AlertsCapabilities;
  allowNumber?: boolean;
}>) {
  const bounds = value.kind === "indicator" ? capabilities.features[value.name]?.params?.period : undefined;
  return (
    <span className="flex flex-wrap items-center gap-2">
      <select
        aria-label={label} className={SELECT_CLASS}
        value={value.kind === "constant" ? "number" : value.kind === "field" ? "price" : `i:${value.name}`}
        onChange={({ target }) => {
          if (target.value === "number") onChange({ kind: "constant", value: Number.NaN });
          else if (target.value === "price") onChange({ kind: "field", name: "close" });
          else onChange(indicatorOperand(target.value.slice(2), capabilities.features));
        }}
      >
        {allowNumber ? <option value="number">a number</option> : null}
        <option value="price">Price</option>
        {alertIndicators(capabilities.features, value.kind === "indicator" ? value.name : undefined).map(({ name, title }) => (
          <option key={name} value={`i:${name}`}>{title}</option>
        ))}
      </select>
      {value.kind === "constant" ? (
        <NumberInput label={`${label} number`} value={value.value} onChange={(next) => onChange({ kind: "constant", value: next })} />
      ) : null}
      {value.kind === "indicator" && bounds ? (
        <Input
          type="number" inputMode="numeric" aria-label={`${label} period`} title={`Period, ${bounds.min} to ${bounds.max}`}
          className="w-20" min={bounds.min} max={bounds.max}
          value={Number.isFinite(value.period) ? value.period : ""}
          onChange={(event) =>
            onChange({ ...value, period: event.target.value === "" ? Number.NaN : Number(event.target.value) })
          }
        />
      ) : null}
    </span>
  );
}

export function RuleFields({
  draft, onChange, capabilities, price,
}: Readonly<{
  draft: AlertDraft;
  onChange: (next: AlertDraft) => void;
  capabilities: AlertsCapabilities;
  /** The live price, when exactly one instrument is chosen. */
  price: number | null;
}>) {
  const first = draft.conditions[0];
  // A percentage move without a direction yet looks like a price rule.
  const [moving, setMoving] = useState(false);
  const known = ruleKind(first);
  const kind = known === "price" && first?.op === "" && moving ? "move" : known;
  if (!first || !kind) return null;

  const patch = (next: Partial<Condition>, extra: Partial<AlertDraft> = {}) =>
    onChange({ ...draft, ...extra, conditions: [{ ...first, ...next }, ...draft.conditions.slice(1)] });

  const switchTo = (next: string) => {
    if (next === kind) return;
    setMoving(next === "move");
    // The direction survives where it means the same thing; a number never does.
    const op = first.op.startsWith("crosses") && next !== "move" ? first.op : "";
    const right: Operand = { kind: "constant", value: Number.NaN };
    if (next === "price") patch({ left: { kind: "field", name: "ltp" }, op, right }, { clock: "ltp" });
    if (next === "day") patch({ left: { kind: "field", name: "change_pct" }, op, right }, { clock: "ltp" });
    if (next === "move") patch({ left: { kind: "field", name: "close" }, op, right }, { clock: "candle_close" });
    if (next === "indicator") {
      const name = "rsi" in capabilities.features ? "rsi" : Object.keys(capabilities.features).sort()[0];
      patch({ left: indicatorOperand(name, capabilities.features), op, right }, { clock: "candle_close" });
    }
  };

  const constant = first.right.kind === "constant" ? first.right.value : Number.NaN;
  const words = kind === "move" ? MOVE_WORDS : kind === "day" ? DAY_WORDS : LEVEL_WORDS;
  // Crossings are offered. A stored "is above" rule still shows what it is.
  const offered = Object.keys(words).filter(
    (op) => kind === "move" || kind === "day" || op.startsWith("crosses") || op === first.op,
  );
  const direction = (
    <Choices
      label="Direction" value={first.op}
      onChange={(op) =>
        patch(kind === "day" ? { op, right: { kind: "constant", value: signedChange(op, constant) } } : { op })
      }
      options={offered.map((op) => ({ value: op, label: words[op] }))}
    />
  );
  const timeframe = (
    <label className="flex flex-wrap items-center gap-2 text-sm">
      <span className="text-muted-foreground">Candle</span>
      <select
        aria-label="Candle" className={SELECT_CLASS} value={draft.timeframe}
        onChange={(event) => onChange({ ...draft, timeframe: event.target.value })}
      >
        {timeframeOptions(capabilities.timeframes ?? []).map((option) => (
          <option key={option.value} value={option.value}>{option.label}</option>
        ))}
      </select>
    </label>
  );
  const target = kind === "price" ? describeTarget(constant, price, first.op) : null;

  return (
    <div className="flex flex-col gap-4">
      <Choices
        label="Kind of rule" value={kind} onChange={switchTo}
        options={[
          { value: "price", label: "Price" },
          { value: "day", label: "% today" },
          { value: "move", label: "% in one candle" },
          { value: "indicator", label: "Indicator" },
        ]}
      />

      {kind === "price" ? (
        <>
          <div className="flex flex-wrap items-center gap-3">
            {direction}
            <NumberInput
              label="Price level" prefix="₹" value={constant}
              onChange={(value) => patch({ right: { kind: "constant", value } })}
            />
          </div>
          {price !== null ? (
            <div className="flex flex-wrap items-center gap-1">
              {TARGET_SHORTCUTS.map((shortcut) => (
                <Button
                  key={shortcut.label} type="button" size="xs" variant="outline"
                  onClick={() => patch({ right: { kind: "constant", value: offsetPrice(price, shortcut.percent ?? 0) } })}
                >
                  {shortcut.label}
                </Button>
              ))}
            </div>
          ) : null}
          <p className="text-xs text-muted-foreground">
            {target ? `${target.sentence} ` : ""}
            {first.op.startsWith("crosses") ? "Reaching the level counts." : ""}
            {draft.clock === "candle_close" ? ` Checked when each ${candleWords(draft.timeframe)} candle closes.` : ""}
          </p>
          {draft.clock === "candle_close" ? timeframe : null}
        </>
      ) : null}

      {kind === "day" ? (
        <>
          <div className="flex flex-wrap items-center gap-3">
            {direction}
            <NumberInput
              label="Percent" suffix="%" value={Math.abs(constant)}
              onChange={(value) => patch({ right: { kind: "constant", value: signedChange(first.op, value) } })}
            />
          </div>
          <p className="text-xs text-muted-foreground">
            Compares the live price with the previous day’s close, as your broker shows it.
          </p>
        </>
      ) : null}

      {kind === "move" ? (
        <>
          <div className="flex flex-wrap items-center gap-3">
            {direction}
            <NumberInput
              label="Percent" suffix="%" value={constant}
              onChange={(value) => patch({ right: { kind: "constant", value } })}
            />
            {timeframe}
          </div>
          <p className="text-xs text-muted-foreground">
            {draft.clock === "candle_close"
              ? `Compares each ${candleWords(draft.timeframe)} close with the close of the candle before it.`
              : "Compares the live price with the first price seen after the alert starts."}
            {price !== null && Number.isFinite(constant) && constant > 0
              ? ` From ${formatPrice(price)}, that is a move of ${formatPrice((price * constant) / 100)}.` : ""}
          </p>
        </>
      ) : null}

      {kind === "indicator" ? (
        <>
          <Side label="Watch" value={first.left} capabilities={capabilities} onChange={(left) => patch({ left })} />
          {direction}
          <Side
            label="Compare with" allowNumber value={first.right} capabilities={capabilities}
            onChange={(right) => patch({ right })}
          />
          {timeframe}
          <p className="text-xs text-muted-foreground">
            {draft.clock === "candle_close"
              ? `Checked when each ${candleWords(draft.timeframe)} candle closes.`
              : "Checked on the live price."}
            {first.op.startsWith("crosses") && first.right.kind !== "constant"
              ? " Both lines are compared at this candle and the one before. Touching does not count." : ""}
          </p>
        </>
      ) : null}
    </div>
  );
}
