"use client";

import { useState } from "react";

import { istTime } from "@/features/assistant/components/evidence";
import type { Member, Report } from "@/features/assistant/lib/api";

const UNKNOWN = "Unknown";
type N = number | null | undefined;
const num = (v: N, unit = "", digits = 1) => (v == null || !Number.isFinite(v) ? UNKNOWN : `${v.toFixed(digits)}${unit}`);
const pct = (v: N) => num(v, "%", 2);
const profit = (v: N) => (v == null || !Number.isFinite(v) ? UNKNOWN : v.toLocaleString("en-IN", { maximumFractionDigits: 2 }));
const yn = (v: boolean | null | undefined) => (v == null ? UNKNOWN : v ? "Yes" : "No");
const list = (v: string[] | null | undefined) => (v == null ? UNKNOWN : v.length ? v.join(", ") : "None");
const sessions = (n: string | number) => `${n} session${Number(n) === 1 ? "" : "s"}`;
const day = (d: string | null | undefined) => {
  if (!d) return UNKNOWN;
  const date = new Date(`${d}T00:00:00Z`);
  return Number.isNaN(date.getTime()) ? d : date.toLocaleDateString("en-IN", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" });
};
const movers = (v: { symbol: string; points: number | null }[] | null | undefined) =>
  v == null ? UNKNOWN : v.length ? v.map((m) => `${m.symbol} ${num(m.points, " pts")}`).join(", ") : "None";

type Key = keyof Member;
const NUMS: [Key, string, (v: N) => string][] = [
  ["close", "Close", (v) => num(v, "", 2)], ["net_profit", "Net profit", profit], ["profit_yoy_pct", "Profit YoY", pct],
  ["ema20", "EMA20", (v) => num(v, "", 2)], ["ema20_5d_ago", "EMA20 5 sessions ago", (v) => num(v, "", 2)], ["ema50", "EMA50", (v) => num(v, "", 2)],
  ["rsi14", "RSI14", (v) => num(v, "", 1)], ["change_pct", "Change", pct], ["relative_20d_pct", "Relative 20 sessions", pct],
  ["above_low_40d_pct", "Above 40-session low", pct], ["above_low_60d_pct", "Above 60-session low", pct],
];
const FLAGS: [Key, string][] = [["profitable", "Profitable"], ["ema20_rising", "EMA20 rising"], ["strong", "Strong"], ["qualified", "Qualified"], ["near_miss", "Near miss"]];
const FILTERS = { all: "All", qualified: "Qualified", near_miss: "Near miss", strong: "Strong", profitable: "Profitable", unknown: "Has unknowns" } as const;
type Filter = keyof typeof FILTERS;

// Fields the server may leave out are only "missing" when it says null; the core fields are missing when absent too.
const DATES: [Key, string][] = [["weight_as_of", "Weight date"], ["earnings_as_of", "Earnings quarter"], ["earnings_observed_at", "Earnings observation"]];
const OPTIONAL: Key[] = ["ema20_5d_ago", "change_pct", ...DATES.map(([k]) => k)];
const missing = (m: Member) =>
  [...NUMS.map(([k, l]) => [k, l] as const), ...DATES, ...FLAGS].filter(([k]) => (OPTIONAL.includes(k) ? m[k] === null : m[k] == null)).map(([, l]) => l);
const keep = (m: Member, f: Filter) => (f === "all" ? true : f === "unknown" ? missing(m).length > 0 : m[f] === true);
const badge = (m: Member) => (m.qualified == null ? UNKNOWN : m.qualified ? "Qualified" : m.near_miss ? "Near miss" : "Not qualified");

function MemberRow({ m }: Readonly<{ m: Member }>) {
  const checks = Object.entries(m.checks ?? {});
  const rows: [string, string][] = [
    ...FLAGS.map(([k, l]): [string, string] => [l, yn(m[k] as boolean | null)]),
    ...NUMS.map(([k, l, f]): [string, string] => [l, f(m[k] as N)]),
    ["Weight (estimate) as of", day(m.weight_as_of)],
    ["Earnings quarter ended", day(m.earnings_as_of)],
    ["Earnings observed", m.earnings_observed_at ? istTime(m.earnings_observed_at) : UNKNOWN],
  ];
  return (
    <li>
      <details className="rounded-md border bg-card">
        <summary className="flex cursor-pointer flex-wrap items-baseline gap-x-2 px-2.5 py-1.5">
          <span className="font-medium">{m.symbol}</span>
          <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{m.sector ?? "Sector unknown"} · weight ~{pct(m.weight_pct)}</span>
          <span className="text-xs">{badge(m)}</span>
        </summary>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1 border-t px-2.5 py-2 text-xs">
          {rows.map(([l, v]) => (
            <div key={l} className="flex justify-between gap-2"><dt className="text-muted-foreground">{l}</dt><dd className="text-right tabular-nums">{v}</dd></div>
          ))}
        </dl>
        <div className="border-t px-2.5 py-2 text-xs">
          {m.earnings_source && /^https:\/\/(www\.)?screener\.in\//i.test(m.earnings_source) ? (
            <a className="underline" href={m.earnings_source} target="_blank" rel="noopener noreferrer">Quarterly results on Screener</a>
          ) : null}
          <p className="font-medium">Checklist</p>
          {checks.length ? (
            <ul>{checks.map(([name, ok]) => <li key={name}>{ok == null ? UNKNOWN : ok ? "Pass" : "Fail"} · {name.replace(/_/g, " ")}</li>)}</ul>
          ) : <p className="text-muted-foreground">Checks unknown</p>}
          <p className="mt-1.5 font-medium">Points by window</p>
          <p>{["30", "40", "50"].map((w) => `${sessions(w)}: ${num(m.points?.[w], " pts")}`).join(" · ")}</p>
        </div>
      </details>
    </li>
  );
}

/** The NIFTY brief: a readable summary on top, every member and the evidence behind it below. */
export function NiftyReport({ report }: Readonly<{ report: Report }>) {
  const [filter, setFilter] = useState<Filter>("all");
  const [sector, setSector] = useState("");
  const [query, setQuery] = useState("");
  const members = report.members ?? [];
  const sectors = [...new Set(members.map((m) => m.sector).filter((s): s is string => !!s))].sort();
  const shown = members.filter((m) => keep(m, filter) && (!sector || m.sector === sector) && m.symbol.toLowerCase().includes(query.trim().toLowerCase()));
  const gaps = members.map((m) => ({ symbol: m.symbol, fields: missing(m) })).filter((g) => g.fields.length);
  const h = "mb-1 text-xs font-medium text-dim";
  const field = "h-7 rounded-md border bg-card px-1.5 text-[13px]";

  return (
    <section aria-label="NIFTY brief" className="flex flex-col gap-3 rounded-md border bg-card p-3 text-[13px]">
      <div>
        <h3 className="font-medium">NIFTY 50 · data as of {day(report.as_of)}</h3>
        <p className="text-xs text-muted-foreground">Weights are estimates. Net profit uses the source’s units.</p>
      </div>
      <div>
        <h4 className={h}>Coverage</h4>
        {(["advancing", "profitable", "strong", "qualified"] as const).map((k) => {
          const b = report.breadth?.[k];
          return (
            <p key={k} className="flex flex-wrap justify-between gap-x-3">
              <span className="capitalize">{k}</span>
              <span className="tabular-nums">
                {b?.count ?? UNKNOWN} of {b?.known ?? UNKNOWN} known · weight {pct(b?.weight_pct)} · covered {pct(b?.covered_weight_pct)}
              </span>
            </p>
          );
        })}
      </div>

      <details>
        <summary className="cursor-pointer font-medium">Members ({members.length})</summary>
        <div className="mt-2 flex flex-col gap-2">
          <div className="flex flex-wrap gap-1.5">
            <input aria-label="Filter members by symbol" placeholder="Symbol" value={query} onChange={(e) => setQuery(e.target.value)} className={`${field} w-24`} />
            <select aria-label="Filter members by sector" value={sector} onChange={(e) => setSector(e.target.value)} className={field}>
              <option value="">All sectors</option>
              {sectors.map((s) => <option key={s}>{s}</option>)}
            </select>
            <select aria-label="Filter members by status" value={filter} onChange={(e) => setFilter(e.target.value as Filter)} className={field}>
              {Object.entries(FILTERS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </div>
          <p role="status" className="text-xs text-muted-foreground">Showing {shown.length} of {members.length}</p>
          <ul className="flex flex-col gap-1.5">{shown.map((m) => <MemberRow key={m.symbol} m={m} />)}</ul>
        </div>
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Missing data ({gaps.length})</summary>
        {gaps.length ? (
          <ul className="mt-1 text-xs">{gaps.map((g) => <li key={g.symbol}><b>{g.symbol}</b>: {g.fields.join(", ")}</li>)}</ul>
        ) : <p className="mt-1 text-xs text-muted-foreground">No unknown inputs.</p>}
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Point windows</summary>
        {["30", "40", "50"].map((w) => {
          const a = report.attribution?.[w];
          return (
            <div key={w} className="mt-1.5 text-xs">
              <p className="font-medium">{sessions(w)} · {a ? (a.status ?? UNKNOWN) : UNKNOWN}</p>
              {a ? (
                <p>
                  Covered {a.covered_sessions ?? UNKNOWN} of {sessions(w)}<br />
                  Index move {num(a.index_move, " pts")} · residual {num(a.residual, " pts")}<br />
                  Leaders: {movers(a.leaders)}<br />Laggards: {movers(a.laggards)}
                </p>
              ) : null}
            </div>
          );
        })}
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Changes</summary>
        {["1", "5"].map((w) => {
          const c = report.changes?.[w];
          return (
            <div key={w} className="mt-1.5 text-xs">
              <p className="font-medium">Over {sessions(w)}{c ? "" : ` · ${UNKNOWN}`}</p>
              {c ? <p>Added: {list(c.added)} · Removed: {list(c.removed)}<br />Newly qualified: {list(c.newly_qualified)} · Dropped: {list(c.dropped)}</p> : null}
            </div>
          );
        })}
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Sectors</summary>
        {report.sectors == null ? <p className="mt-1 text-xs">{UNKNOWN}</p> : (
          <ul className="mt-1 text-xs">
            {report.sectors.map((s) => <li key={s.sector}>{s.sector} · {s.count ?? UNKNOWN} stocks · weight ~{pct(s.weight_pct)} · {s.qualified ?? UNKNOWN} qualified</li>)}
          </ul>
        )}
      </details>
    </section>
  );
}
