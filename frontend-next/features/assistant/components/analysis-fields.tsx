"use client";

import { useId, useState, type ChangeEvent, type SyntheticEvent } from "react";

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
};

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

const lines = (formulas: [string, string][]) => formulas.map(([name, expr]) => `${name} = ${expr}`).join("\n");

/** Place inside a <form> and act on submit: the browser then refuses to submit while a field is invalid. */
export function AnalysisFields({ value, onChange }: { value: Analysis; onChange: (v: Analysis) => void }) {
  const set = (patch: Partial<Analysis>) => onChange({ ...value, ...patch });
  const daily = value.analysis === "technicals";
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
          set={analysis => set({ analysis, schedule: "manual", direction: "all", formulas: {} })} />
        <label className={field}>
          NIFTY 50 sector
          <input className={control} value={value.sector ?? ""} placeholder="All sectors"
            onChange={e => set({ sector: e.target.value || null })}
            onBlur={() => {
              const sector = value.sector?.trim() || null;
              if (sector !== value.sector) set({ sector });
            }} />
        </label>
        {daily ? <>
          <Numbers key="emas" label="Daily EMAs" values={value.emas} min={2} max={200} count={5} set={emas => set({ emas })} />
          <Numbers key="rsi" label="RSI period" values={[value.rsi]} min={2} max={100} set={([rsi]) => set({ rsi })} />
        </> : <>
          <Numbers key="windows" label="Time ranges (minutes)" values={value.windows} min={1} max={300} count={5} set={windows => set({ windows })} />
          <Select label="Direction" value={value.direction} options={[["all", "All"], ["gainers", "Gainers"], ["losers", "Losers"]]}
            set={direction => set({ direction })} />
        </>}
        <Select label="Schedule" value={value.schedule}
          options={daily ? [["manual", "Manually"], ["morning", "Every morning"], ["close", "At market close"], ["weekly", "Weekly"]] : [["manual", "Manually"], ["interval", "At an interval"]]}
          set={schedule => set({ schedule, ...(schedule === "interval" && { minutes: Math.min(60, Math.max(5, value.minutes || 5)) }) })} />
        {!daily && value.schedule === "interval" &&
          <Numbers key="minutes" label="Interval (minutes)" values={[value.minutes]} min={5} max={60} set={([minutes]) => set({ minutes })} />}
        <Select label="Keep scheduled history" value={value.retention} options={[[0, "Do not keep"], [7, "7 days"], [30, "30 days"], [90, "90 days"]]}
          set={retention => set({ retention })} />
      </div>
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
