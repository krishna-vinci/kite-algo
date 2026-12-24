"use client";

import { useId, useRef, useState, type ChangeEvent, type SyntheticEvent } from "react";

export type Analysis = {
  kind: "analysis";
  analysis: "movement" | "technicals";
  sector: string | null;
  windows: number[];
  direction: "all" | "gainers" | "losers";
  emas: number[];
  rsi: number;
  lookback: number;
  formulas: Record<string, string>;
  schedule: "manual" | "interval" | "morning" | "close" | "weekly";
  minutes: number;
  retention: number;
  placement: "draft" | "mine";
  /** Only stocks that match every one are listed. Absent when there are none. */
  filters?: string[];
  /** Movement only: adds EMA, RSI and lookback columns from the last completed daily session. Absent when off. */
  include_daily?: boolean;
};

export const MAX_FILTERS = 4;
const MOTIONS = ["rising_faster", "falling_faster", "reversed_up", "reversed_down"];
const MOVEMENT_FILTERS = new Map([
  ["day_up", "Up on the day"], ["day_down", "Down on the day"],
  ["rising_faster", "Rising faster"], ["falling_faster", "Falling faster"], ["reversed_up", "Reversed up"], ["reversed_down", "Reversed down"],
  ["volatility_up", "Rising volatility"],
]);
const DAILY_FILTERS = new Map([["above_emas", "Above all EMAs"], ["ema_stack", "Bullish EMA alignment"]]);
const RSI_CHOICES: [string, string][] = [["rsi_gt_60", "RSI above a level"], ["rsi_lt_40", "RSI below a level"]];
/** Side and level of an RSI filter such as rsi_gt_60. Levels are whole numbers from 0 to 100. */
const rsiParts = (filter: string) => filter.match(/^rsi_(gt|lt)_(0|[1-9]\d?|100)$/);

export function filterLabel(filter: string): string {
  const rsi = rsiParts(filter);
  return rsi ? `RSI ${rsi[1] === "gt" ? "above" : "below"} ${rsi[2]}` : MOVEMENT_FILTERS.get(filter) ?? DAILY_FILTERS.get(filter) ?? filter;
}

/** Every filter is one this page knows, so none can be saved or shown without its meaning. */
export const isFilterList = (v: unknown): v is string[] =>
  Array.isArray(v) && v.length <= MAX_FILTERS && new Set(v).size === v.length &&
  v.every(f => typeof f === "string" && (MOVEMENT_FILTERS.has(f) || DAILY_FILTERS.has(f) || !!rsiParts(f)));

/** Why these filters cannot work together or with the other settings, or "" when they can. */
export function filterConflict({ analysis, direction, emas, filters = [], include_daily }: Analysis): string {
  const daily = analysis === "technicals";
  const wrong = filters.find(f => (MOVEMENT_FILTERS.has(f) ? daily : !daily && !include_daily));
  if (wrong) return `${filterLabel(wrong)} works only with ${daily ? "Price movement. Remove it or change the analysis." : "Daily technicals. Remove it or tick Include daily technicals."}`;
  if (new Set(filters).size < filters.length) return "The same filter is listed twice.";
  if (filters.includes("day_up") && filters.includes("day_down")) return "A stock cannot be both up and down on the day.";
  const motions = filters.filter(f => MOTIONS.includes(f));
  if (motions.length > 1) return `A stock has one motion at a time. Keep one of: ${motions.map(filterLabel).join(", ")}.`;
  const against = direction === "gainers" ? ["falling_faster", "reversed_down"] : direction === "losers" ? ["rising_faster", "reversed_up"] : [];
  const clash = filters.find(f => against.includes(f));
  if (clash) return `${filterLabel(clash)} never matches ${direction}. Change one of them.`;
  if (filters.includes("ema_stack") && emas.length < 2) return "Bullish EMA alignment needs at least two daily EMAs.";
  const levels = (side: string) => filters.map(rsiParts).filter(m => m?.[1] === side).map(m => Number(m![2]));
  const above = Math.max(-1, ...levels("gt")), below = Math.min(101, ...levels("lt"));
  if (above >= 100 || below <= 0) return "RSI is never above 100 or below 0.";
  if (above >= below) return `RSI cannot be above ${above} and below ${below} at once.`;
  return "";
}

const field = "block min-w-0 text-[13px] font-medium";
export const control = "mt-1 block w-full min-w-0 rounded-md border bg-background px-2.5 py-1.5 text-base font-normal outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 sm:text-[13px]";
const grid = "grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2";

function Select<T extends string | number>({ label, value, options, set }: { label: string; value: T; options: [T, string][]; set: (v: T) => void }) {
  // A stored value outside the choices is shown as itself, never as the first choice.
  const all: [T, string][] = options.some(([v]) => v === value) ? options : [...options, [value, String(value)]];
  return (
    <label className={field}>
      {label}
      <select className={control} value={value} onChange={e => set(all[e.target.selectedIndex][0])}>
        {all.map(([v, text]) => <option key={v} value={v}>{text}</option>)}
      </select>
    </label>
  );
}

type Parsed = { error: string } | { text: string; apply: () => void };

/**
 * Keeps partial typing locally and applies each valid value as it is typed, so Enter never submits an older one.
 * Invalid text stays visible and sets native validity, which stops the surrounding form from submitting.
 */
function Draft({ label, hint, initial, rows, parse }: { label: string; hint: string; initial: string; rows?: number; parse: (text: string) => Parsed }) {
  const id = useId();
  const [draft, setDraft] = useState({ text: initial, base: initial });
  const [touched, setTouched] = useState(false);
  if (draft.base !== initial) setDraft({ text: initial, base: initial });
  const parsed = parse(draft.text);
  const error = "error" in parsed ? parsed.error : "";
  const shown = touched ? error : "";
  const props = {
    id, rows, value: draft.text, className: control,
    ref: (el: HTMLInputElement | HTMLTextAreaElement | null) => { el?.setCustomValidity(error); },
    "aria-invalid": !!shown, "aria-describedby": `${id}-hint`,
    onBlur: () => setTouched(true),
    onInvalid: (e: SyntheticEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      e.currentTarget.closest("details")?.setAttribute("open", "");
      setTouched(true);
    },
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      const text = e.target.value;
      const next = parse(text);
      if ("error" in next) return setDraft({ text, base: initial });
      setDraft({ text, base: next.text });
      next.apply();
    },
  };
  return (
    <div className={field}>
      <label htmlFor={id}>{label}</label>
      {rows ? <textarea {...props} /> : <input {...props} />}
      <p id={`${id}-hint`} aria-live="polite" className={`mt-1 break-words text-xs font-normal ${shown ? "text-warn" : "text-muted-foreground"}`}>
        {shown || hint}
      </p>
    </div>
  );
}

function Numbers({ label, values, min, max, count = 1, set }: { label: string; values: number[]; min: number; max: number; count?: number; set: (v: number[]) => void }) {
  const hint = `${min}–${max}${count > 1 ? `, up to ${count}, comma separated` : ""}`;
  const parse = (text: string): Parsed => {
    const parts = text.split(",").map(s => s.trim());
    const nums = [...new Set(parts.map(Number))];
    if (parts.some(s => !/^\d+$/.test(s)) || nums.some(n => n < min || n > max) || nums.length > count)
      return { error: `Use whole numbers: ${hint}.` };
    return { text: nums.join(", "), apply: () => set(nums) };
  };
  return <Draft label={label} hint={hint} initial={values.join(", ")} parse={parse} />;
}

/** One menu to add, one tag each to remove, and a level field for RSI. A conflict is explained, never fixed by dropping a filter. */
function Filters({ value, set }: { value: Analysis; set: (patch: Partial<Analysis>) => void }) {
  const hint = useId();
  const menu = useRef<HTMLSelectElement>(null);
  const chosen = value.filters ?? [];
  const daily = value.analysis === "technicals";
  const full = chosen.length >= MAX_FILTERS;
  const mixed = !daily && !!value.include_daily;
  const choices = [...(daily ? [] : MOVEMENT_FILTERS), ...(daily || mixed ? [...DAILY_FILTERS, ...RSI_CHOICES] : [])]
    .filter(([f]) => !chosen.some(c => c === f || (rsiParts(f) && rsiParts(c)?.[1] === rsiParts(f)![1])));
  const update = (next: string[]) => set({ filters: next.length ? next : undefined });
  const conflict = filterConflict(value);
  return (
    <div role="group" aria-label="Filters" className="min-w-0 space-y-2">
      <label className={field}>
        Add a filter (optional)
        <select ref={menu} className={control} value="" aria-describedby={hint} onChange={e => e.target.value && update([...chosen, e.target.value])}>
          <option value="">{full ? `${MAX_FILTERS} filters is the most` : "Choose…"}</option>
          {full ? null : choices.map(([f, text]) => <option key={f} value={f}>{text}</option>)}
        </select>
      </label>
      {chosen.length ? (
        <ul className="flex flex-wrap gap-1.5">
          {chosen.map((f, i) => (
            <li key={`${f}-${i}`} className="inline-flex items-center rounded-md border pl-2 text-xs">
              {filterLabel(f)}
              <button type="button" aria-label={`Remove ${filterLabel(f)}`} className="min-h-8 px-2 text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => { update(chosen.filter((_, j) => j !== i)); menu.current?.focus(); }}>×</button>
            </li>
          ))}
        </ul>
      ) : null}
      <div className={grid}>
        {chosen.map((f, i) => {
          const rsi = rsiParts(f);
          return rsi ? (
            <Numbers key={`${rsi[1]}-${i}`} label={`RSI ${rsi[1] === "gt" ? "above" : "below"}`} values={[Number(rsi[2])]} min={0} max={100}
              set={([level]) => update(chosen.map((c, j) => (j === i ? `rsi_${rsi[1]}_${level}` : c)))} />
          ) : null;
        })}
      </div>
      <p id={hint} aria-live="polite" className={`text-xs ${conflict ? "text-warn" : "text-muted-foreground"}`}>
        {conflict || `Lists only stocks that match every filter.${daily ? "" : " Day is against the previous close. Motion and volatility compare the first time range with the one before it."}${mixed ? " EMA and RSI use the last completed daily session." : ""}`}
      </p>
    </div>
  );
}

const lines = (formulas: [string, string][]) => formulas.map(([name, expr]) => `${name} = ${expr}`).join("\n");

/** Place inside a <form> and act on submit: the browser then refuses to submit while a field is invalid. */
export function AnalysisFields({ value, onChange }: { value: Analysis; onChange: (v: Analysis) => void }) {
  const set = (patch: Partial<Analysis>) => onChange({ ...value, ...patch });
  const dailyHint = useId();
  const daily = value.analysis === "technicals";
  const mixed = !daily && !!value.include_daily;
  const parseFormulas = (text: string): Parsed => {
    const rows = text.split("\n").map(s => s.trim()).filter(Boolean);
    const pairs = rows.map(line => line.match(/^([A-Za-z_]\w*)\s*=\s*(\S.*)$/));
    if (rows.length > 6) return { error: "Use no more than 6 formulas." };
    if (pairs.some(p => !p)) return { error: "Write each line as name = expression." };
    const entries = pairs.map(p => [p![1], p![2]] as [string, string]);
    if (new Set(entries.map(([name]) => name)).size < entries.length) return { error: "Formula names must be unique." };
    return { text: lines(entries), apply: () => set({ formulas: Object.fromEntries(entries) }) };
  };

  return (
    <div className="min-w-0 space-y-3">
      <div className={grid}>
        <Select label="Analysis" value={value.analysis} options={[["movement", "Price movement"], ["technicals", "Daily technicals"]]}
          // Daily technicals already include these columns. Filters stay, and any that no longer fits is explained.
          set={analysis => set({ analysis, schedule: "manual", direction: "all", formulas: {}, include_daily: undefined })} />
        <label className={field}>
          NIFTY 50 sector
          <input className={control} value={value.sector ?? ""} placeholder="All sectors"
            onChange={e => set({ sector: e.target.value || null })}
            onBlur={() => {
              const sector = value.sector?.trim() || null;
              if (sector !== value.sector) set({ sector });
            }} />
        </label>
        {daily ? null : <>
          <Numbers key="windows" label="Time ranges (minutes)" values={value.windows} min={1} max={300} count={5} set={windows => set({ windows })} />
          <Select label="Direction" value={value.direction} options={[["all", "All"], ["gainers", "Gainers"], ["losers", "Losers"]]}
            set={direction => set({ direction })} />
          <div className="min-w-0 sm:col-span-2">
            <label className="flex min-h-8 items-center gap-2 text-[13px] font-medium">
              <input type="checkbox" checked={mixed} aria-describedby={mixed ? dailyHint : undefined} onChange={e => set({ include_daily: e.target.checked || undefined })} />
              Include daily technicals
            </label>
            {mixed ? <p id={dailyHint} className="text-xs text-muted-foreground">From the last completed daily session, not the minute data.</p> : null}
          </div>
        </>}
        {daily || mixed ? <>
          <Numbers key="emas" label="Daily EMAs" values={value.emas} min={2} max={200} count={5} set={emas => set({ emas })} />
          <Numbers key="rsi" label="RSI period" values={[value.rsi]} min={2} max={100} set={([rsi]) => set({ rsi })} />
        </> : null}
        {mixed ? <Numbers key="lookback" label="Daily lookback (sessions)" values={[value.lookback]} min={1} max={50} set={([lookback]) => set({ lookback })} /> : null}
        <Select label="Schedule" value={value.schedule}
          options={daily ? [["manual", "Manually"], ["morning", "Every morning"], ["close", "At market close"], ["weekly", "Weekly"]] : [["manual", "Manually"], ["interval", "At an interval"]]}
          set={schedule => set({ schedule, ...(schedule === "interval" && { minutes: Math.min(60, Math.max(5, value.minutes || 5)) }) })} />
        {!daily && value.schedule === "interval" &&
          <Numbers key="minutes" label="Interval (minutes)" values={[value.minutes]} min={5} max={60} set={([minutes]) => set({ minutes })} />}
        <Select label="Keep scheduled history" value={value.retention} options={[[0, "Do not keep"], [7, "7 days"], [30, "30 days"], [90, "90 days"]]}
          set={retention => set({ retention })} />
      </div>
      <Filters value={value} set={set} />
      {daily && (
        <details className="min-w-0 rounded-md border p-3">
          <summary className="cursor-pointer text-[13px] font-medium">Advanced settings</summary>
          <div className={`${grid} mt-3`}>
            <Numbers label="Lookback" values={[value.lookback]} min={1} max={50} set={([lookback]) => set({ lookback })} />
            <div className="min-w-0 sm:col-span-2">
              <Draft label="Formulas (optional)" hint="Up to 6, one per line, e.g. spread = ema8 - ema50" initial={lines(Object.entries(value.formulas))} rows={4} parse={parseFormulas} />
            </div>
          </div>
        </details>
      )}
    </div>
  );
}
