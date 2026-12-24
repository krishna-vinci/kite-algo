"use client";

import { useState } from "react";

import { istTime } from "@/features/assistant/components/evidence";
import type { Member, Report } from "@/features/assistant/lib/api";
import { istDate } from "@/features/journal/lib/ranges";
import { pts } from "@/features/market/lib/format";
import { gainClass } from "@/lib/format";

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
type Window = NonNullable<NonNullable<Report["attribution"]>[string]>;
const COMPLETE = "complete";
/** The server ranks complete windows only, so an empty list means "none" there and "not ranked" anywhere else. */
const movers = (a: Window, side: "leaders" | "laggards") => {
  const v = a[side];
  if (v?.length) return v.map((m) => `${m.symbol} ${signedPts(m.points)}`).join(", ");
  return v == null ? UNKNOWN : a.status === COMPLETE ? "None" : "Not ranked, data incomplete";
};
const ABSENT = "not in this report";
/** One window in words. A value the server could not work out is left out, and an unranked window says so once. */
function windowLines(a: Window, w: string): string {
  const move = [
    a.index_move == null ? "" : `Index move ${num(a.index_move, " pts")}`,
    a.residual == null ? "" : `residual ${num(a.residual, " pts")}`,
  ].filter(Boolean).join(" · ");
  const ranked = a.leaders?.length || a.laggards?.length || (a.status === COMPLETE && a.leaders && a.laggards);
  return [
    `Covered ${a.covered_sessions ?? "an unknown number"} of ${sessions(w)}`,
    move,
    ...(ranked ? [`Leaders: ${movers(a, "leaders")}`, `Laggards: ${movers(a, "laggards")}`]
      : [`Leaders and laggards ${a.status === COMPLETE ? ABSENT : "not ranked, data incomplete"}`]),
  ].filter(Boolean).join("\n");
}
type Change = NonNullable<NonNullable<Report["changes"]>[string]>;
const changeLines = (c: Change) => [
  c.added == null && c.removed == null ? "Membership changes unknown" : `Added: ${list(c.added)} · Removed: ${list(c.removed)}`,
  ...(c.newly_qualified == null && c.dropped == null ? ["Checklist could not be compared"]
    : [`Newly qualified: ${list(c.newly_qualified)} · No longer qualified: ${list(c.dropped)}`, `Checklist compared for ${c.compared ?? "an unknown number"} of 50`]),
].join("\n");

type Key = keyof Member;
const NUMS: [Key, string, (v: N) => string][] = [
  ["close", "Close", (v) => num(v, "", 2)], ["net_profit", "Net profit (source units)", profit], ["profit_yoy_pct", "Profit YoY", pct],
  ["ema20", "EMA20", (v) => num(v, "", 2)], ["ema20_5d_ago", "EMA20 5 sessions ago", (v) => num(v, "", 2)], ["ema50", "EMA50", (v) => num(v, "", 2)],
  ["rsi14", "RSI14", (v) => num(v, "", 2)], ["change_pct", "Change", pct], ["relative_20d_pct", "Relative 20 sessions", pct],
  ["above_low_40d_pct", "Above 40-session low", pct], ["above_low_60d_pct", "Above 60-session low", pct],
];
const FLAGS: [Key, string][] = [["profitable", "Profitable"], ["ema20_rising", "EMA20 rising"], ["strong", "Strong"], ["qualified", "Qualified"], ["near_miss", "Near miss"]];
const FILTERS = { all: "All", qualified: "Qualified", near_miss: "Near miss", strong: "Strong", profitable: "Profitable", unknown: "Has unknowns" } as const;
type Filter = keyof typeof FILTERS;

// Fields the server may leave out are only "missing" when it says null; the core fields are missing when absent too.
const DATES: [Key, string][] = [["weight_as_of", "Weight date"], ["earnings_as_of", "Earnings quarter"], ["earnings_observed_at", "Earnings observation"]];
const OPTIONAL: Key[] = ["ema20_5d_ago", "change_pct", ...DATES.map(([k]) => k)];
const FIELDS = new Map<Key, string>([["weight_pct", "Weight"], ...NUMS.map(([k, l]): [Key, string] => [k, l]), ...DATES, ...FLAGS]);
const missing = (m: Member) => [...FIELDS.keys()].filter((k) => (OPTIONAL.includes(k) ? m[k] === null : m[k] == null));

const PRICES: Key[] = ["close", "ema20", "ema20_5d_ago", "ema50", "rsi14", "change_pct", "relative_20d_pct", "above_low_40d_pct", "above_low_60d_pct", "ema20_rising"];
const EARNINGS: Key[] = ["net_profit", "profit_yoy_pct", "earnings_as_of", "earnings_observed_at", "profitable"];
const RESULTS: Key[] = ["qualified", "near_miss"];
/** Why a stock has gaps, each cause once. Fields that only follow from a named cause are not listed again. */
function gapsOf(m: Member): string[] {
  const gone = missing(m);
  const has = (k: Key) => gone.includes(k);
  const prices = PRICES.some(has);
  const causes = [...(has("profitable") ? ["Earnings"] : []), ...(prices ? [has("close") ? "Closing price" : "Some price history"] : [])];
  const follows = (k: Key) =>
    (prices && (PRICES.includes(k) || k === "strong")) ||
    (has("profitable") && EARNINGS.includes(k)) ||
    (has("weight_pct") && k === "weight_as_of") ||
    ((prices || has("profitable") || has("strong")) && RESULTS.includes(k));
  return [...causes, ...gone.filter((k) => !follows(k)).map((k) => FIELDS.get(k)!)];
}
const keep = (m: Member, f: Filter) => (f === "all" ? true : f === "unknown" ? missing(m).length > 0 : m[f] === true);
const badge = (m: Member) => (m.qualified == null ? "Not assessed" : m.qualified ? "Qualified" : m.near_miss ? "Near miss" : "Not qualified");

const WINDOWS = ["30", "40", "50"];
const ORDERS = { checklist: "Checklist order", impact: "Points: biggest either way", added: "Points: added", taken: "Points: taken" } as const;
type Order = keyof typeof ORDERS;
const pointsOf = (m: Pick<Member, "points">, w: string) => {
  const v = m.points?.[w];
  return v != null && Number.isFinite(v) ? v : null;
};
const signedPts = (v: N) => (v == null || !Number.isFinite(v) ? UNKNOWN : pts(v));
const strength = (m: Member) => (m.strong == null ? "Strength unknown" : m.strong ? "Strong" : "Not strong");

/** Stocks with known points, biggest first. Unknown points are never ranked as zero. */
function rank<T extends Pick<Member, "points">>(members: T[], w: string, order: Exclude<Order, "checklist">): T[] {
  return members
    .flatMap((m): { m: T; size: number }[] => {
      const v = pointsOf(m, w);
      return v === null || (order === "added" && v <= 0) || (order === "taken" && v >= 0) ? [] : [{ m, size: Math.abs(v) }];
    })
    .sort((a, b) => b.size - a.size)
    .map(({ m }) => m);
}

/** A screen keeps the whole-index aggregates but only the stocks that matched, and always sets `unknown`, even to zero. */
type Screenable = Report & { unknown?: number | null };
/** Whose rows these are: every member, a screen's matches, or a report that lists too few. */
type Scope = "all" | "matched" | "listed";

type Departed = Pick<Member, "symbol" | "points"> & { departed: true };
/** Stocks with points in this window that are not in the full current list. Older reports name them only as leaders or laggards. */
function departedFrom(index: Window | null | undefined, members: Member[], w: string): Departed[] {
  const current = new Set(members.map((m) => m.symbol));
  const all = index?.points
    ? Object.entries(index.points).map(([symbol, points]) => ({ symbol, points }))
    : [...(index?.leaders ?? []), ...(index?.laggards ?? [])];
  return all.flatMap(({ symbol, points }) => (current.has(symbol) || points == null ? [] : [{ symbol, points: { [w]: points }, departed: true as const }]));
}

/** Which stocks added or took index points, and whether they are strong now. Only a full member list can stand for the whole index. */
function Drivers({ report, members, scope, horizon, onHorizon }: Readonly<{ report: Report; members: Member[]; scope: Scope; horizon: string; onHorizon: (w: string) => void }>) {
  const title = scope === "all" ? "What moved the index" : `Points from ${scope} stocks`;
  const index = report.attribution?.[horizon];
  const known = members.filter((m) => pointsOf(m, horizon) !== null).length;
  const covered = index?.covered_sessions;
  const partial = scope === "listed" || known < members.length || covered == null || covered < Number(horizon) || index?.status !== COMPLETE;
  const departed = scope === "all" ? departedFrom(index, members, horizon) : [];
  const strong = members.filter((m) => m.strong === true);
  const added = rank(strong, horizon, "added").length;
  const taken = rank(strong, horizon, "taken").length;
  const unknown = strong.filter((m) => pointsOf(m, horizon) === null).length;
  const flat = strong.length - added - taken - unknown;
  const none = !known && !departed.length;
  return (
    <section aria-label={title}>
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-medium text-dim">{title}, estimated</h4>
        <select aria-label="Points window" value={horizon} onChange={(e) => onHorizon(e.target.value)} className="h-7 rounded-md border bg-card px-1.5 text-[13px]">
          {WINDOWS.map((w) => <option key={w} value={w}>{sessions(w)}</option>)}
        </select>
      </div>
      {none && index?.index_move == null ? null : (
        <p className="flex justify-between gap-3 font-medium"><span>Whole NIFTY 50</span><span className="tabular-nums">{signedPts(index?.index_move)}</span></p>
      )}
      {none ? <p className="text-xs text-warn">Points unavailable for {sessions(horizon)}.</p> : <>
      {([["added", "Added most"], ["taken", "Took most"]] as const).map(([order, title]) => {
        const top = rank<Member | Departed>([...members, ...departed], horizon, order).slice(0, 3);
        const among = partial ? " among known points" : "";
        return (
          <div key={order} className="mt-1.5">
            <p className="text-xs text-muted-foreground">{title}{top.length ? among : `: none${among}`}</p>
            {top.length ? (
              <ul aria-label={title}>
                {top.map((m) => (
                  <li key={m.symbol} className="flex items-baseline gap-2">
                    <span className="min-w-0 flex-1 truncate">{m.symbol}</span>
                    <span className="text-xs text-muted-foreground">{"departed" in m ? "Not a member now" : strength(m)}</span>
                    <span className={`w-20 text-right tabular-nums ${gainClass(pointsOf(m, horizon))}`}>{signedPts(pointsOf(m, horizon))}</span>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        );
      })}
      {strong.length ? (
        <p className="mt-1.5">
          Of {strong.length} {scope === "all" ? "" : `${scope} `}{strong.length === 1 ? "stock" : "stocks"} strong now: {added} added points, {taken} took points{flat ? `, ${flat} at zero` : ""}{unknown ? `, ${unknown} unknown` : ""}.
        </p>
      ) : null}
      <p className={`mt-1.5 text-xs ${partial ? "text-warn" : "text-muted-foreground"}`}>
        Points known for {known} of {members.length} {scope === "all" ? "members" : `${scope} stocks`}, over {covered ?? "an unknown number"} of {sessions(horizon)}.
        {index?.status && index.status !== COMPLETE ? ` Status: ${index.status}.` : ""}
        {departed.length ? ` Also counts ${departed.length} no longer in the index. Each stock counts only while it was a member.` : ""}
        {partial || scope !== "all" ? " Not the full index move." : ""}
      </p>
      </>}
    </section>
  );
}

/** `ranked` replaces the checklist badge with the member's points for one window and its place in the report. */
function MemberRow({ m, ranked }: Readonly<{ m: Member; ranked?: { horizon: string; place: number | undefined } }>) {
  const points = ranked ? pointsOf(m, ranked.horizon) : null;
  const checks = Object.entries(m.checks ?? {});
  const unchecked = checks.filter(([, ok]) => ok == null).map(([name]) => name.replace(/_/g, " "));
  const gaps = gapsOf(m);
  const noPoints = WINDOWS.filter((w) => pointsOf(m, w) === null);
  const dates: [string, string | null | undefined][] = [
    ["Weight (estimate) as of", m.weight_as_of && day(m.weight_as_of)],
    ["Earnings quarter ended", m.earnings_as_of && day(m.earnings_as_of)],
    ["Earnings observed", m.earnings_observed_at && istTime(m.earnings_observed_at)],
  ];
  // Only what is known. The gaps are named once, below.
  const rows: [string, string][] = [
    ...FLAGS.filter(([k]) => m[k] != null).map(([k, l]): [string, string] => [l, yn(m[k] as boolean)]),
    ...NUMS.filter(([k]) => m[k] != null).map(([k, l, f]): [string, string] => [l, f(m[k] as N)]),
    ...dates.flatMap(([l, v]): [string, string][] => (v ? [[l, v]] : [])),
  ];
  return (
    <li>
      <details className="rounded-md border bg-card">
        <summary className="flex cursor-pointer flex-wrap items-baseline gap-x-2 px-2.5 py-1.5">
          {ranked?.place ? <span className="text-xs text-dim tabular-nums">#{ranked.place}</span> : null}
          <span className="font-medium">{m.symbol}</span>
          <span className={`text-xs text-muted-foreground ${ranked ? "order-last basis-full" : "min-w-0 flex-1 truncate"}`}>{m.sector ?? "Sector unknown"}{m.weight_pct == null ? "" : ` · weight ~${pct(m.weight_pct)}`}</span>
          <span className={ranked ? "ml-auto text-xs" : "text-xs"}>{ranked ? strength(m) : badge(m)}</span>
          {ranked ? <span className={`tabular-nums ${gainClass(points)}`}>{points === null ? "Points unknown" : signedPts(points)}</span> : null}
        </summary>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1 border-t px-2.5 py-2 text-xs">
          {rows.map(([l, v]) => (
            <div key={l} className="flex justify-between gap-2"><dt className="text-muted-foreground">{l}</dt><dd className="text-right tabular-nums">{v}</dd></div>
          ))}
        </dl>
        {gaps.length ? <p className="border-t px-2.5 py-2 text-xs text-muted-foreground">Not available: {gaps.join(", ")}.</p> : null}
        <div className="border-t px-2.5 py-2 text-xs">
          {m.earnings_source && /^https:\/\/(www\.)?screener\.in\//i.test(m.earnings_source) ? (
            <a className="underline" href={m.earnings_source} target="_blank" rel="noopener noreferrer">Quarterly results on Screener</a>
          ) : null}
          <p className="font-medium">Checklist</p>
          {checks.length ? (
            <ul>
              {checks.filter(([, ok]) => ok != null).map(([name, ok]) => <li key={name}>{ok ? "Pass" : "Fail"} · {name.replace(/_/g, " ")}</li>)}
              {unchecked.length ? <li>Not checked: {unchecked.join(", ")}</li> : null}
            </ul>
          ) : <p className="text-muted-foreground">Checks unknown</p>}
          <p className="mt-1.5 font-medium">Points by window</p>
          <p>
            {[
              ...WINDOWS.filter((w) => !noPoints.includes(w)).map((w) => `${sessions(w)}: ${num(m.points?.[w], " pts")}`),
              ...(noPoints.length ? [`Not available for ${noPoints.join(", ")} sessions`] : []),
            ].join(" · ")}
          </p>
        </div>
      </details>
    </li>
  );
}

const BREADTH = ["advancing", "profitable", "strong", "qualified"] as const;

/** How many of the 50 pass each test, and how much of the index was checked. Gaps are said once, not on every row. */
function Breadth({ breadth }: Readonly<{ breadth: Report["breadth"] }>) {
  const given = BREADTH.flatMap((name) => {
    const b = breadth?.[name];
    return b?.count == null ? [] : [{ name, count: b.count, known: b.known ?? null, weight: b.weight_pct, covered: b.covered_weight_pct }];
  });
  if (!given.length) return <p className="text-muted-foreground">This report has no breadth data.</p>;
  // A count without its total is still shown. Only a total of zero means nothing was checked.
  const checked = given.filter((b) => b.known !== 0);
  const untotalled = given.filter((b) => b.known === null);
  const absent = BREADTH.filter((name) => !given.some((b) => b.name === name));
  const unweighted = checked.filter((b) => b.weight == null);
  const notes = [
    checked.length < given.length ? `Could not be checked for any stock: ${given.filter((b) => b.known === 0).map((b) => b.name).join(", ")}.` : "",
    untotalled.length ? `Number of stocks checked is unknown: ${untotalled.map((b) => b.name).join(", ")}.` : "",
    unweighted.length ? `Index weights unavailable${unweighted.length < checked.length ? ` for ${unweighted.map((b) => b.name).join(", ")}` : ""}.` : "",
    absent.length ? `Not in this report: ${absent.join(", ")}.` : "",
  ].filter(Boolean);
  return (
    <>
      {checked.map(({ name, count, known, weight, covered }) => (
        <p key={name} className="flex flex-wrap justify-between gap-x-3">
          <span className="capitalize">{name}</span>
          <span className="tabular-nums">
            {known === null ? `${count} ${count === 1 ? "stock" : "stocks"}` : `${count} of ${known}${known < 50 ? " checked" : ""}`}
            {weight == null ? "" : (known ?? 0) < 50 && covered != null ? ` · ${pct(weight)} of ${pct(covered)} weight checked` : ` · ${pct(weight)} weight`}
          </span>
        </p>
      ))}
      {notes.map((note) => <p key={note} className="text-xs text-muted-foreground">{note}</p>)}
    </>
  );
}

/** Said only when earnings may be newer than the prices. On the day of the close there is nothing to tell apart. */
function earningsNote({ as_of, observed_at, breadth }: Report): string {
  if (breadth?.profitable?.known === 0) return "";
  const at = new Date(observed_at ?? "");
  if (!observed_at || Number.isNaN(at.getTime())) return "Earnings may be from a later date.";
  return istDate(at) === as_of ? "" : `Earnings recorded by ${istTime(observed_at)}.`;
}

/** The NIFTY brief: a readable summary on top, every member and the evidence behind it below. */
export function NiftyReport({ report }: Readonly<{ report: Screenable }>) {
  const [filter, setFilter] = useState<Filter>("all");
  const [sector, setSector] = useState("");
  const [query, setQuery] = useState("");
  const [order, setOrder] = useState<Order>("checklist");
  const members = report.members ?? [];
  const unchecked = report.unknown;
  const scope: Scope = unchecked != null ? "matched" : members.length >= 50 ? "all" : "listed";
  // Until one is chosen, the first window that has any points.
  const [chosen, setHorizon] = useState<string | null>(null);
  const horizon = chosen ?? WINDOWS.find((w) => members.some((m) => pointsOf(m, w) !== null)) ?? WINDOWS[0];
  const ranking = order === "checklist" ? null : rank(members, horizon, order);
  const places = new Map<string, number>(ranking?.map((m, i) => [m.symbol, i + 1] as const));
  const unranked = members.filter((m) => pointsOf(m, horizon) === null);
  const ordered = !ranking ? members : order === "impact" ? [...ranking, ...unranked] : ranking;
  const sectors = [...new Set(members.map((m) => m.sector).filter((s): s is string => !!s))].sort();
  const shown = ordered.filter((m) => keep(m, filter) && (!sector || m.sector === sector) && m.symbol.toLowerCase().includes(query.trim().toLowerCase()));
  const incomplete = members.filter((m) => missing(m).length).length;
  const gaps = new Map<string, string[]>();
  for (const m of members) for (const cause of gapsOf(m)) gaps.set(cause, [...(gaps.get(cause) ?? []), m.symbol]);
  const weighted = members.some((m) => m.weight_pct != null) || BREADTH.some((k) => report.breadth?.[k]?.weight_pct != null);
  const basis = [weighted ? "Weights are estimates." : "", earningsNote(report)].filter(Boolean).join(" ");
  const h = "mb-1 text-xs font-medium text-dim";
  const field = "h-7 rounded-md border bg-card px-1.5 text-[13px]";

  return (
    <section aria-label="NIFTY brief" className="flex flex-col gap-3 rounded-md border bg-card p-3 text-[13px]">
      <div>
        <h3 className="font-medium">NIFTY 50 · {day(report.as_of)} close</h3>
        {basis ? <p className="text-xs text-muted-foreground">{basis}</p> : null}
        {report.pending_close ? <p className="text-warn">Some closing prices were still awaited.</p> : null}
        {scope === "matched" ? (
          <p className={unchecked ? "text-warn" : undefined}>
            {!report.members ? "Matching stocks unknown" : `${members.length || "No"} ${members.length === 1 ? "stock" : "stocks"} matched this screen`}{unchecked ? `; ${unchecked} could not be checked` : ""}.
          </p>
        ) : scope === "listed" && members.length ? <p className="text-warn">Only {members.length} of 50 members listed.</p>
          : scope === "listed" ? <p className="text-warn">Member list unavailable.</p> : null}
      </div>
      <div>
        <h4 className={h}>Whole NIFTY 50 coverage</h4>
        <Breadth breadth={report.breadth} />
      </div>

      {members.length ? <Drivers report={report} members={members} scope={scope} horizon={horizon} onHorizon={setHorizon} /> : null}

      <details>
        <summary className="cursor-pointer font-medium">{scope === "matched" ? "Matched stocks" : "Members"} ({members.length})</summary>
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
            <select aria-label="Order members" value={order} onChange={(e) => setOrder(e.target.value as Order)} className={field}>
              {Object.entries(ORDERS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </div>
          <p role="status" className="text-xs text-muted-foreground">Showing {shown.length} of {members.length}</p>
          {ranking ? (
            <p className="text-xs text-muted-foreground">
              Estimated points over {sessions(horizon)}, ranked among {scope === "all" ? "current members" : `${scope} stocks, not the whole index`}. Each counts only while it was a member.
              {unranked.length ? ` ${unranked.length} with unknown points ${order === "impact" ? "last" : "left out"}.` : ""}
            </p>
          ) : null}
          <ul aria-label="Members" className="flex flex-col gap-1.5">{shown.map((m) => <MemberRow key={m.symbol} m={m} ranked={ranking ? { horizon, place: places.get(m.symbol) } : undefined} />)}</ul>
        </div>
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Missing data ({incomplete})</summary>
        {gaps.size ? (
          <ul className="mt-1 text-xs">
            {[...gaps].map(([cause, symbols]) => (
              <li key={cause}><b>{cause}</b> ({symbols.length}): {symbols.length > 1 && symbols.length === members.length ? "every stock listed" : symbols.join(", ")}</li>
            ))}
          </ul>
        ) : <p className="mt-1 text-xs text-muted-foreground">No unknown inputs.</p>}
      </details>

      {scope === "all" ? null : <h4 className="text-xs font-medium text-dim">Whole NIFTY 50, not only {scope} stocks</h4>}
      <details>
        <summary className="cursor-pointer font-medium">Point windows</summary>
        {!report.attribution ? <p className="mt-1 text-xs">Not in this report.</p> : WINDOWS.map((w) => {
          const a = report.attribution?.[w];
          return (
            <div key={w} className="mt-1.5 text-xs">
              <p className="font-medium">{sessions(w)} · {a ? (a.status ?? "status unknown") : ABSENT}</p>
              {a ? <p className="whitespace-pre-line">{windowLines(a, w)}</p> : null}
            </div>
          );
        })}
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Changes</summary>
        {!report.changes ? <p className="mt-1 text-xs">Not in this report.</p> : <>
          {["1", "5"].map((w) => {
            const c = report.changes?.[w];
            return (
              <div key={w} className="mt-1.5 text-xs">
                <p className="font-medium">Over {sessions(w)}{c ? "" : ` · ${ABSENT}`}</p>
                {c ? <p className="whitespace-pre-line">{changeLines(c)}</p> : null}
              </div>
            );
          })}
          <p className="mt-1.5 text-xs text-muted-foreground">Compared with prices and earnings known at each earlier close.</p>
        </>}
      </details>

      <details>
        <summary className="cursor-pointer font-medium">Sectors</summary>
        {report.sectors == null ? <p className="mt-1 text-xs">Not in this report.</p> : (
          <ul className="mt-1 text-xs">
            {report.sectors.map((s) => <li key={s.sector}>{s.sector} · {s.count ?? UNKNOWN} stocks{s.weight_pct == null ? "" : ` · weight ~${pct(s.weight_pct)}`} · {s.qualified ?? UNKNOWN} qualified, {s.known ?? "unknown number"} checked</li>)}
          </ul>
        )}
      </details>
    </section>
  );
}
