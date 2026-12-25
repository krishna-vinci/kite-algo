"use client";

/** Scan rules as editable sentences, and the grouped list they are picked from. */

import { PlusIcon, SearchIcon, Trash2Icon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { SELECT_CLASS } from "@/features/alerts/components/rule-fields";
import {
  FIELD_LABELS,
  MAX_SPAN,
  OPERATORS,
  PRICE_FIELDS,
  SETTING_LABELS,
  affixes,
  feature,
  makeRule,
  offeredTemplates,
  ruleIssue,
  ruleText,
  statesOf,
  unitOf,
  valueText,
  type ScanRule,
  type Span,
  type Value,
} from "@/features/alerts/lib/scan";
import type { AlertsCapabilities } from "@/features/alerts/types";

const GROUPS = ["Price", "Breakout", "Trend", "Momentum", "Volatility", "Volume", "Candles", "Strength"];
const PERIODS: ReadonlyArray<[number, string]> = [[5, "1 week"], [21, "1 month"], [63, "3 months"], [126, "6 months"], [252, "1 year"]];

function NumberBox({ label, value, onChange, prefix, suffix, className = "w-24", whole = false }: Readonly<{
  label: string; value: number; onChange: (next: number) => void; prefix?: string; suffix?: string; className?: string; whole?: boolean;
}>) {
  return (
    <span className="flex items-center gap-1">
      {prefix ? <span aria-hidden className="text-muted-foreground">{prefix}</span> : null}
      <Input
        type="number" step={whole ? 1 : "any"} inputMode={whole ? "numeric" : "decimal"} aria-label={label} className={`${className} max-sm:h-11`}
        value={Number.isFinite(value) ? value : ""}
        onChange={(event) => onChange(event.target.value === "" ? Number.NaN : Number(event.target.value))}
      />
      {suffix ? <span aria-hidden className="text-muted-foreground">{suffix}</span> : null}
    </span>
  );
}

/** One value: a price, a company result or a calculated one with its settings. */
export function ValuePicker({ label, value, onChange, capabilities, allowNumber = false, unit = "" }: Readonly<{
  label: string; value: Value; onChange: (next: Value) => void; capabilities: AlertsCapabilities; allowNumber?: boolean; unit?: string;
}>) {
  const features = capabilities.features;
  const spec = value.kind === "feature" ? features[value.name] : undefined;
  // The right-hand side is a level to compare with, so yes-or-no shapes are not offered there.
  const names = Object.keys(features).filter((name) =>
    (features[name].listed !== false && !(allowNumber && Object.keys(features[name].states ?? {}).length)) || (value.kind === "feature" && value.name === name));
  const set = (key: string, next: number | string | undefined) => {
    if (value.kind !== "feature") return;
    const params = { ...value.params };
    if (next === undefined) delete params[key];
    else params[key] = next;
    onChange({ ...value, params });
  };
  const candle = value.kind === "feature" ? String(value.params.candles ?? "") : "";

  return (
    <span className="flex flex-wrap items-center gap-2">
      <select
        aria-label={label} className={`${SELECT_CLASS} max-w-full`}
        value={value.kind === "number" ? "number" : value.kind === "field" ? `f:${value.name}` : `x:${value.name}`}
        onChange={({ target }) => {
          const name = target.value.slice(2);
          if (target.value === "number") onChange({ kind: "number", value: Number.NaN });
          else if (target.value.startsWith("f:")) onChange({ kind: "field", name });
          else {
            const outputs = features[name].outputs;
            onChange(feature(name, features, outputs.length > 1 ? { output: outputs[0] } : {}));
          }
        }}
      >
        {allowNumber ? <option value="number">a number</option> : null}
        <optgroup label="Price and volume">
          {PRICE_FIELDS.filter((name) => capabilities.fields.includes(name)).map((name) => <option key={name} value={`f:${name}`}>{FIELD_LABELS[name]}</option>)}
        </optgroup>
        {GROUPS.map((group) => {
          const inside = names.filter((name) => features[name].group === group);
          return inside.length ? (
            <optgroup key={group} label={group}>
              {inside.map((name) => <option key={name} value={`x:${name}`}>{features[name].title ?? name}</option>)}
            </optgroup>
          ) : null;
        })}
        <optgroup label="Company results">
          {capabilities.fundamentals_fields.map((name) => <option key={name} value={`f:${name}`}>{FIELD_LABELS[name] ?? name}</option>)}
        </optgroup>
      </select>

      {value.kind === "number" ? (
        <NumberBox label={`${label}: number`} value={value.value} className="w-32" {...affixes(unit)} onChange={(next) => onChange({ kind: "number", value: next })} />
      ) : null}
      {value.kind === "feature" && (spec?.outputs.length ?? 0) > 1 ? (
        <select aria-label={`${label}: line`} className={SELECT_CLASS} value={String(value.params.output ?? spec?.outputs[0])} onChange={({ target }) => set("output", target.value)}>
          {spec?.outputs.map((name) => <option key={name} value={name}>{spec.output_labels?.[name] ?? name}</option>)}
        </select>
      ) : null}
      {value.kind === "feature" ? Object.entries(spec?.params ?? {}).filter(([key]) => key in value.params && key !== "offset").map(([key, bounds]) => (
        <label key={key} className="flex items-center gap-1 text-xs text-muted-foreground" title={`${bounds.min} to ${bounds.max}`}>
          {key === "period" && candle ? (candle === "week" ? "Weeks" : "Months") : SETTING_LABELS[key] ?? key}
          <Input
            type="number" inputMode="decimal" step={key === "num_std" || key === "multiplier" ? 0.1 : 1} min={bounds.min} max={bounds.max}
            aria-label={`${label}: ${(SETTING_LABELS[key] ?? key).toLowerCase()}`} className="w-20 px-2 text-foreground max-sm:h-11"
            list={key === "period" && !candle && bounds.max >= 252 ? "scan-periods" : undefined}
            value={Number.isFinite(value.params[key]) ? value.params[key] : ""}
            onChange={(event) => set(key, event.target.value === "" ? Number.NaN : Number(event.target.value))}
          />
        </label>
      )) : null}
      {value.kind === "feature" && !spec?.daily_only && !spec?.scan_only ? (
        <select aria-label={`${label}: candle size`} className={SELECT_CLASS} value={candle} onChange={({ target }) => set("candles", target.value || undefined)}>
          <option value="">daily</option>
          <option value="week">weekly</option>
          <option value="month">monthly</option>
        </select>
      ) : null}
    </span>
  );
}

function RuleRow({ rule, onChange, onRemove, capabilities }: Readonly<{
  rule: ScanRule; onChange: (next: ScanRule) => void; onRemove: () => void; capabilities: AlertsCapabilities;
}>) {
  const features = capabilities.features;
  const states = statesOf(rule.left, features);
  const text = ruleText(rule, features);
  const issue = ruleIssue(rule, features);
  const unit = unitOf(rule.left, features);

  const setLeft = (left: Value) => {
    const shape = statesOf(left, features);
    if (shape && !states) onChange({ ...rule, left, op: "gte", right: { kind: "number", value: 1 }, times: null });
    // A number means something else in another unit, so it is asked for again.
    else if (!shape && (states || (rule.right.kind === "number" && unitOf(left, features) !== unit))) {
      onChange({ ...rule, left, op: states ? "gt" : rule.op, right: { kind: "number", value: Number.NaN }, times: null });
    } else onChange({ ...rule, left });
  };
  const setSpan = (next: Partial<Span>) => onChange({ ...rule, span: { ...rule.span, ...next } });

  return (
    <li className="flex items-start gap-2 py-3" aria-label={text}>
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <ValuePicker label="Check" value={rule.left} capabilities={capabilities} onChange={setLeft} />
          {states ? (
            <select
              aria-label="Shape" className={`${SELECT_CLASS} max-w-full`} value={String(rule.right.kind === "number" ? rule.right.value : 1)}
              onChange={({ target }) => {
                const wanted = Number(target.value);
                onChange({ ...rule, op: wanted < 0 ? "lte" : "gte", right: { kind: "number", value: wanted } });
              }}
            >
              {Object.keys(states).sort((a, b) => Number(b) - Number(a)).map((key) => <option key={key} value={key}>{valueText(rule.left, features, states[key])}</option>)}
            </select>
          ) : (
            <>
              <select aria-label="Comparison" className={SELECT_CLASS} value={rule.op} onChange={({ target }) => onChange({ ...rule, op: target.value })}>
                {Object.entries(OPERATORS).map(([op, word]) => <option key={op} value={op}>{word}</option>)}
              </select>
              {rule.times != null ? <NumberBox label="Multiplier" value={rule.times} suffix="×" className="w-20" onChange={(times) => onChange({ ...rule, times })} /> : null}
              <ValuePicker
                label="Compare with" allowNumber value={rule.right} unit={unit} capabilities={capabilities}
                onChange={(right) => onChange({ ...rule, right, times: right.kind === "number" ? null : rule.times })}
              />
            </>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <select aria-label="When" className="h-8 rounded-md border bg-background px-2 max-sm:h-11" value={rule.span.kind} onChange={({ target }) => setSpan({ kind: target.value as Span["kind"] })}>
            <option value="now">at the latest close</option>
            <option value="within">on any of the last days</option>
            <option value="every">on every one of the last days</option>
          </select>
          {rule.span.kind !== "now" ? (
            <NumberBox label="Number of days" whole suffix={`days, up to ${MAX_SPAN}`} value={rule.span.bars} className="w-20 px-2 text-foreground" onChange={(bars) => setSpan({ bars })} />
          ) : null}
          {!states && rule.right.kind !== "number" && rule.times == null ? (
            <Button type="button" size="xs" variant="ghost" onClick={() => onChange({ ...rule, times: 1.05 })}>Multiply by a number</Button>
          ) : null}
          {rule.times != null ? <Button type="button" size="xs" variant="ghost" onClick={() => onChange({ ...rule, times: null })}>Remove multiplier</Button> : null}
        </div>
        {issue ? <p className="text-xs text-warn">{issue}</p> : null}
      </div>
      <Button type="button" variant="ghost" size="icon-sm" className="max-sm:size-11" aria-label={`Remove rule: ${text}`} onClick={onRemove}>
        <Trash2Icon className="size-4" aria-hidden />
      </Button>
    </li>
  );
}

export function RulePicker({ capabilities, onPick, children }: Readonly<{
  capabilities: AlertsCapabilities; onPick: (rule: ScanRule) => void; children: string;
}>) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const words = search.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const found = offeredTemplates(capabilities).filter(({ group, title }) => words.every((word) => `${group} ${title}`.toLowerCase().includes(word)));
  const groups = [...new Set(found.map((item) => item.group))];

  return (
    <Dialog open={open} onOpenChange={(next) => { setOpen(next); setSearch(""); }}>
      <DialogTrigger asChild>
        <Button type="button" size="sm" variant="outline" className="self-start max-sm:h-11"><PlusIcon className="size-4" aria-hidden />{children}</Button>
      </DialogTrigger>
      <DialogContent className="flex max-h-[85dvh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Add a rule</DialogTitle>
          <DialogDescription>Each starts with common settings you can change.</DialogDescription>
        </DialogHeader>
        <label className="relative">
          <SearchIcon className="absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input aria-label="Search rules" placeholder="Search, for example RSI or breakout" className="pl-9 max-sm:h-11" value={search} onChange={(event) => setSearch(event.target.value)} />
        </label>
        <div className="-mr-2 min-h-0 flex-1 overflow-y-auto pr-2">
          {groups.map((group) => (
            <section key={group} aria-label={group} className="pb-4">
              <h3 className="pb-1 text-xs font-medium text-muted-foreground">{group}</h3>
              <ul className="grid sm:grid-cols-2 sm:gap-x-4">
                {found.filter((item) => item.group === group).map(({ title, seed }) => (
                  <li key={title}>
                    <button
                      type="button" className="w-full rounded-md px-2 py-2 text-left text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring max-sm:py-3"
                      onClick={() => { onPick(makeRule(seed, capabilities.features)); setOpen(false); setSearch(""); }}
                    >
                      {title}
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ))}
          {found.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">No rule has that name.</p> : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function RuleList({ label, rules, onChange, capabilities }: Readonly<{
  label: string; rules: ScanRule[]; onChange: (next: ScanRule[]) => void; capabilities: AlertsCapabilities;
}>) {
  if (!rules.length) return null;
  return (
    <ul aria-label={label} className="divide-y border-y">
      {rules.map((rule) => (
        <RuleRow
          key={rule.id} rule={rule} capabilities={capabilities}
          onChange={(next) => onChange(rules.map((item) => (item.id === rule.id ? next : item)))}
          onRemove={() => onChange(rules.filter((item) => item.id !== rule.id))}
        />
      ))}
    </ul>
  );
}

/** Suggested lengths for every "days" box on the page. */
export function PeriodSuggestions() {
  return <datalist id="scan-periods">{PERIODS.map(([days, name]) => <option key={days} value={days}>{name}</option>)}</datalist>;
}
