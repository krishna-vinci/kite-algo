"use client";

/** The stocks a scan listed: columns for its rules, what is new, why each matched, and its chart. */

import { ArrowDownIcon, ArrowUpIcon, ChevronDownIcon, DownloadIcon, ListPlusIcon } from "lucide-react";
import Link from "next/link";
import { Fragment, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { useAlertsUniverseMutations } from "@/features/alerts/hooks/use-alerts-queries";
import { alertSeedHref } from "@/features/alerts/lib/authoring";
import { momentText, readingText, resultRows, resultsCsv, type ResultRow } from "@/features/alerts/lib/scan-results";
import type { AlertsScreenerRunMember } from "@/features/alerts/types";
import { CandleChart } from "@/features/market/components/candle-chart";
import { useCandles } from "@/features/market/hooks/use-market-queries";
import { useThemeName } from "@/features/market/hooks/use-theme-name";
import { toChartBars } from "@/features/market/lib/candles";
import { cn } from "@/lib/utils";

const day = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
export const shortDay = (iso: string) => day.format(new Date(`${iso.slice(0, 10)}T12:00:00+05:30`));
const CANDLE_WORDS: Record<string, string> = { "60minute": "1-hour candles", "15minute": "15-minute candles", "5minute": "5-minute candles" };
const NO_LINES: never[] = [];
const ignore = () => {};

function StockChart({ symbol }: Readonly<{ symbol: string }>) {
  const theme = useThemeName();
  const candles = useCandles(symbol, "1D");
  const bars = toChartBars(candles.data ?? []);
  if (candles.isLoading) return <Skeleton className="h-64 w-full rounded-md" />;
  if (!bars.length) return <p className="py-6 text-sm text-muted-foreground">The chart could not be loaded.</p>;
  return (
    <div className="flex h-64">
      <CandleChart bars={bars} lines={NO_LINES} theme={theme} intraday={false} fitKey={symbol} visibleBars={120} label={`${symbol} daily candles`} onHover={ignore} />
    </div>
  );
}

function Why({ row }: Readonly<{ row: ResultRow }>) {
  return (
    <div className="grid gap-4 py-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
      <div className="flex min-w-0 flex-col gap-3">
        <div>
          <h3 className="text-sm font-medium">Why it is listed</h3>
          {row.checks.length ? (
            <ul className="mt-1 flex flex-col gap-1.5 text-sm">
              {row.checks.map((check, index) => (
                <li key={index}>
                  <span className="block first-letter:uppercase">{check.unwanted ? "Not: " : ""}{check.rule}</span>
                  <span className="block text-xs text-muted-foreground tabular-nums">
                    {[
                      check.met === !check.unwanted ? null : check.met === null ? "could not be checked" : "not met",
                      readingText(check) ? `was ${readingText(check)}` : null,
                      check.limit != null ? `against ${check.limit.toLocaleString("en-IN", { maximumFractionDigits: 2 })}` : null,
                      check.on ? `on ${momentText(check.on)}` : null,
                      check.candles && row.key.startsWith("NSE:") ? CANDLE_WORDS[check.candles] ?? null : null,
                    ].filter(Boolean).join(", ")}
                  </span>
                </li>
              ))}
            </ul>
          ) : <p className="mt-1 text-sm text-muted-foreground">This run did not record the reasons.</p>}
        </div>
        <p className="text-xs text-muted-foreground">
          {row.change === "continuing" && row.listedSince ? `On this list since ${shortDay(row.listedSince)}. ` : null}
          <Link className="underline" href={alertSeedHref({ instrument: row.key })}>Set an alert on {row.symbol}</Link>
        </p>
      </div>
      <StockChart symbol={row.key} />
    </div>
  );
}

/** Keeps the stocks shown as a list that any scan or alert can use. */
function SaveAsList({ keys, name, scope }: Readonly<{ keys: string[]; name: string; scope: string | null }>) {
  const { create, resolve } = useAlertsUniverseMutations(scope);
  const [title, setTitle] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const failed = create.error ?? resolve.error;
  if (saved) return <p role="status" className="text-xs text-muted-foreground">Saved as “{saved}” in <Link className="underline" href="/alerts/universes">stock lists</Link>.</p>;
  if (title === null) {
    return (
      <Button type="button" size="xs" variant="ghost" className="max-sm:h-10" disabled={!keys.length} onClick={() => setTitle(`${name}, ${day.format(new Date())}`)}>
        <ListPlusIcon className="size-3.5" aria-hidden />Save as a list
      </Button>
    );
  }
  const save = async () => {
    const made = title.trim();
    try {
      await create.mutateAsync({ name: made, kind: "explicit", source_config: { members: keys } });
      await resolve.mutateAsync(made);
      setSaved(made);
    } catch { /* shown below */ }
  };
  return (
    <form className="flex flex-wrap items-center gap-1" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <Input aria-label="List name" className="h-8 w-56 max-sm:h-10" maxLength={255} value={title} onChange={(event) => setTitle(event.target.value)} />
      <Button type="submit" size="xs" className="max-sm:h-10" disabled={!title.trim() || create.isPending || resolve.isPending}>Save {keys.length}</Button>
      <Button type="button" size="xs" variant="ghost" className="max-sm:h-10" onClick={() => setTitle(null)}>Cancel</Button>
      {failed ? <p role="alert" className="w-full text-xs text-loss">{failed instanceof Error ? failed.message : "The list was not saved."}</p> : null}
    </form>
  );
}

const DEFAULT_COLUMNS = 6;
const columnsKey = (name: string) => `scan-columns:${name}`;
function savedColumns(name: string): string[] | null {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(columnsKey(name)) ?? "null");
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : null;
  } catch { return null; }
}

export function ScanResults({ members, name, scope, compared = false }: Readonly<{
  members: AlertsScreenerRunMember[]; name: string; scope: string | null; /** An earlier day exists, so "new" means something. */ compared?: boolean;
}>) {
  const { rows, columns: every } = resultRows(members);
  const [chosen, setChosen] = useState<string[] | null>(() => savedColumns(name));
  const columns = chosen ? every.filter((column) => chosen.includes(column)) : every.slice(0, DEFAULT_COLUMNS);
  const choose = (column: string, on: boolean) => {
    const next = on ? [...columns, column] : columns.filter((item) => item !== column);
    setChosen(next);
    try { window.localStorage.setItem(columnsKey(name), JSON.stringify(next)); } catch { /* this visit only */ }
  };
  const [sort, setSort] = useState<{ column: string; up: boolean } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [only, setOnly] = useState<"all" | "new">("all");
  const fresh = rows.filter((row) => row.change === "new").length;

  const valueOf = (row: ResultRow, column: string) =>
    column === "symbol" ? row.symbol : column === "close" ? row.close : column === "change" ? row.dayChange : column === "days" ? row.daysListed : row.numbers[column] ?? null;
  const shown = [...(only === "new" ? rows.filter((row) => row.change === "new") : rows)].sort((a, b) => {
    if (!sort) return 0;
    const [x, y] = [valueOf(a, sort.column), valueOf(b, sort.column)];
    if (x == null || y == null) return x == null && y == null ? 0 : x == null ? 1 : -1;
    const order = typeof x === "string" ? x.localeCompare(String(y)) : x - Number(y);
    return sort.up ? order : -order;
  });

  const save = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([resultsCsv(shown, columns)], { type: "text/csv" }));
    link.download = `${name.replace(/[^\w-]+/g, "-").replace(/^-|-$/g, "") || "scan"}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  };
  const head = (column: string, label: string, className?: string) => {
    const active = sort?.column === column;
    const Icon = sort?.up ? ArrowUpIcon : ArrowDownIcon;
    return (
      <th key={column} scope="col" aria-sort={active ? (sort.up ? "ascending" : "descending") : "none"} className={cn("px-2 py-2 font-medium", className)}>
        <button type="button" className="inline-flex items-center gap-1 hover:text-foreground" onClick={() => setSort({ column, up: active ? !sort.up : column === "symbol" })}>
          {label}{active ? <Icon className="size-3" aria-hidden /> : null}
        </button>
      </th>
    );
  };

  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        {compared ? (
          <div className="flex gap-1" role="group" aria-label="Show">
            {(["all", "new"] as const).map((value) => (
              <Button key={value} type="button" size="xs" variant={only === value ? "secondary" : "ghost"} className="max-sm:h-10" aria-pressed={only === value} onClick={() => setOnly(value)}>
                {value === "all" ? `All ${rows.length}` : `New ${fresh}`}
              </Button>
            ))}
          </div>
        ) : <span className="text-xs text-muted-foreground">{rows.length} {rows.length === 1 ? "stock" : "stocks"}</span>}
        <div className="flex flex-wrap items-center gap-1">
          <SaveAsList keys={shown.map((row) => row.key)} name={name} scope={scope} />
          <Button type="button" size="xs" variant="ghost" className="max-sm:h-10" onClick={save}><DownloadIcon className="size-3.5" aria-hidden />Download CSV</Button>
        </div>
      </div>
      {every.length > 1 ? (
        <details className="hidden text-xs md:block">
          <summary className="cursor-pointer text-muted-foreground">Columns ({columns.length} of {every.length})</summary>
          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-2">
            {every.map((column) => (
              <label key={column} className="flex items-center gap-1.5">
                <input type="checkbox" checked={columns.includes(column)} onChange={(event) => choose(column, event.target.checked)} />{column}
              </label>
            ))}
          </div>
        </details>
      ) : null}
      <div className="overflow-x-auto border-y">
        <table aria-label="Matches" className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr className="border-b">
              {head("symbol", "Stock", "pl-0")}
              {head("close", "Close", "text-right")}
              {head("change", "Day", "text-right")}
              {columns.map((column) => head(column, column, "hidden max-w-40 text-right md:table-cell"))}
              {compared ? head("days", "Listed since", "hidden text-right sm:table-cell") : null}
              <th className="w-9"><span className="sr-only">Details</span></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((row) => (
              <Fragment key={row.key}>
                <tr className="border-b last:border-0">
                  <td className="py-2 pr-2">
                    <span className="font-medium wrap-anywhere">{row.symbol}</span>
                    {compared && row.change === "new" ? <span className="ml-2 rounded bg-primary/10 px-1.5 py-0.5 text-xs text-primary">New</span> : null}
                  </td>
                  <td className="px-2 text-right tabular-nums">{row.close == null ? "–" : row.close.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</td>
                  <td className={cn("px-2 text-right tabular-nums", row.dayChange != null && (row.dayChange > 0 ? "text-gain" : row.dayChange < 0 ? "text-loss" : ""))}>
                    {row.dayChange == null ? "–" : `${row.dayChange > 0 ? "+" : ""}${row.dayChange.toFixed(2)}%`}
                  </td>
                  {columns.map((column) => <td key={column} className="hidden px-2 text-right tabular-nums md:table-cell">{row.shown[column] ?? "–"}</td>)}
                  {compared ? <td className="hidden px-2 text-right text-muted-foreground tabular-nums sm:table-cell">{row.listedSince ? shortDay(row.listedSince) : "–"}</td> : null}
                  <td className="text-right">
                    <Button
                      type="button" size="icon-sm" variant="ghost" className="max-sm:size-11" aria-expanded={open === row.key}
                      aria-label={`Why ${row.symbol} is listed`} onClick={() => setOpen(open === row.key ? null : row.key)}
                    >
                      <ChevronDownIcon className={cn("size-4 transition-transform", open === row.key && "rotate-180")} aria-hidden />
                    </Button>
                  </td>
                </tr>
                {open === row.key ? <tr className="border-b"><td colSpan={5 + columns.length}><Why row={row} /></td></tr> : null}
              </Fragment>
            ))}
          </tbody>
        </table>
        {shown.length === 0 ? <p className="py-6 text-center text-sm text-muted-foreground">Nothing new since the earlier run.</p> : null}
      </div>
    </div>
  );
}
