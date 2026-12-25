"use client";

/** Try a scan before saving it: today's list, and what earlier matches did next. */

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { fetchScanPastResults, previewScan } from "@/features/alerts/api";
import { ScanResults, shortDay } from "@/features/alerts/components/scan-results";
import { SELECT_CLASS } from "@/features/alerts/components/rule-fields";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import { notCheckedText } from "@/features/alerts/lib/run-summary";
import { pricesText } from "@/features/alerts/lib/scan-results";
import { isOptionScan, usesCompanyDates, usesCompanyResults, type ScanDraft } from "@/features/alerts/lib/scan";
import type { ScanPastResults, ScanPreview } from "@/features/alerts/types";
import { cn } from "@/lib/utils";

const percent = (value: number | null | undefined, sign = true) =>
  value == null ? "–" : `${sign && value > 0 ? "+" : ""}${value.toFixed(sign ? 2 : 0)}%`;
const tone = (value: number | null | undefined) => (value == null || value === 0 ? "" : value > 0 ? "text-gain" : "text-loss");

function Today({ result, name, scope }: Readonly<{ result: ScanPreview; name: string; scope: string | null }>) {
  const checked = Number(result.coverage.evaluated ?? 0);
  const total = Number(result.coverage.expected ?? 0);
  const prices = pricesText(result.data_freshness);
  const thing = result.data_freshness.option_expiry ? "contracts" : "stocks";
  const missing = notCheckedText(result.not_checked);
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <p role="status" className="text-sm">
        {result.members.length ? `${result.members.length} of ${checked} checked ${thing} match` : checked ? `None of the ${checked} checked ${thing} match` : "Nothing could be checked"}
        {prices ? `, on ${prices}.` : "."}
        {missing ? <span className="text-muted-foreground"> {total - checked} not checked: {missing}.</span> : null}
      </p>
      {result.members.length ? <ScanResults members={result.members} name={name} scope={scope} /> : null}
    </div>
  );
}

function Past({ result }: Readonly<{ result: ScanPastResults }>) {
  if (!result.sessions || !result.from || !result.to) return <p className="text-sm">There is not enough history to test these rules.</p>;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <p role="status" className="text-sm">
        {result.matches.toLocaleString("en-IN")} {result.matches === 1 ? "match" : "matches"} over {result.sessions} trading days, {shortDay(result.from)} to {shortDay(result.to)}.
        {" "}About {result.average_list_size.toFixed(result.average_list_size < 10 ? 1 : 0)} stocks on the list each day.
      </p>
      {result.matches ? (
        <>
          <div className="overflow-x-auto border-y">
            <table aria-label="What followed" className="w-full text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr className="border-b text-right">
                  <th scope="col" className="py-2 pr-2 text-left font-medium">After</th>
                  <th scope="col" className="px-2 font-medium">Average</th>
                  <th scope="col" className="hidden px-2 font-medium sm:table-cell">Middle</th>
                  <th scope="col" className="px-2 font-medium">NIFTY 50</th>
                  <th scope="col" className="hidden px-2 font-medium sm:table-cell">Rose</th>
                  <th scope="col" className="px-2 font-medium">Beat NIFTY</th>
                  <th scope="col" className="hidden px-2 font-medium sm:table-cell">Matches</th>
                </tr>
              </thead>
              <tbody>
                {result.after.map((row) => (
                  <tr key={row.sessions} className="border-b text-right tabular-nums last:border-0">
                    <th scope="row" className="py-2 pr-2 text-left font-normal">{row.sessions} {row.sessions === 1 ? "day" : "days"}</th>
                    <td className={cn("px-2 font-medium", tone(row.average_pct))}>{percent(row.average_pct)}</td>
                    <td className={cn("hidden px-2 sm:table-cell", tone(row.median_pct))}>{percent(row.median_pct)}</td>
                    <td className="px-2">{percent(row.nifty_average_pct)}</td>
                    <td className="hidden px-2 sm:table-cell">{percent(row.rose_pct, false)}</td>
                    <td className="px-2">{percent(row.beat_nifty_pct, false)}</td>
                    <td className="hidden px-2 text-muted-foreground sm:table-cell">{row.matches.toLocaleString("en-IN")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-muted-foreground">
            Close to close, before costs. A stock counts once when it joins the list. This uses today’s stock list, so companies
            that were dropped from it are missing and the past looks better than it was. Past results do not predict the next ones.
          </p>
          <details>
            <summary className="w-fit cursor-pointer text-sm text-muted-foreground hover:text-foreground max-sm:py-2">Latest matches</summary>
            <ul className="mt-2 divide-y border-y text-sm">
              {result.latest.map((row) => (
                <li key={`${row.instrument_key}-${row.date}`} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 py-2">
                  <span><span className="font-medium">{row.instrument_key.split(":").pop()}</span> <span className="text-muted-foreground">{shortDay(row.date)}</span></span>
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {Object.keys(row.after).length
                      ? Object.entries(row.after).map(([ahead, found]) => `${ahead}d ${percent(found.return_pct)}`).join(" · ")
                      : "too recent to measure"}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        </>
      ) : null}
    </div>
  );
}

export function ScanTrial({ document, ready, name, scope, draft }: Readonly<{
  document: Record<string, unknown>; ready: boolean; name: string; scope: string | null; draft: ScanDraft;
}>) {
  const [sessions, setSessions] = useState(60);
  // A result belongs to the rules it was made with; changing them marks it old.
  const today = useMutation({ mutationFn: async (asked: Record<string, unknown>) => ({ asked: now, result: await previewScan(asked, scope) }) });
  const past = useMutation({ mutationFn: async (asked: Record<string, unknown>) => ({ asked: now, result: await fetchScanPastResults(asked, sessions, scope) }) });
  const { stages, universe, instruments, screener } = document as Record<string, unknown> & { screener: Record<string, unknown> };
  const now = JSON.stringify([stages, universe, instruments, screener.rank, screener.top_n, screener.live]);
  const company = [...draft.must, ...draft.some, ...draft.none].some(usesCompanyResults)
    || (draft.rank.by.kind === "field" && draft.rank.by.name.startsWith("fundamentals."));
  const untestable = isOptionScan(draft) ? "Option scans cannot be tested on the past yet: the record is only days old."
    : draft.inside.rules.length ? "Rules within the day cannot be tested on the past: those candles are not stored."
      : [...draft.must, ...draft.some, ...draft.none].some(usesCompanyDates) || (draft.rank.by.kind === "field" && draft.rank.by.name.startsWith("event."))
        ? "Company dates cannot be tested on the past: only dates still to come are known."
      : company ? "Rules on company results cannot be tested on the past: only the latest results are stored." : null;
  const old = <p role="status" className="text-sm text-warn">The scan has changed since this result. Try it again.</p>;

  return (
    <section aria-label="Try it" className="flex min-w-0 flex-col gap-3 border-t pt-5">
      <div>
        <h2 className="text-base font-semibold">Try it</h2>
        <p className="text-sm text-muted-foreground">Nothing is saved or sent.</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" variant="secondary" className="max-sm:h-11" disabled={!ready || today.isPending} onClick={() => today.mutate(document)}>
          {today.isPending ? "Checking…" : "See today’s matches"}
        </Button>
        <Button type="button" variant="outline" className="max-sm:h-11" disabled={!ready || Boolean(untestable) || past.isPending} onClick={() => past.mutate(document)}>
          {past.isPending ? "Testing…" : "Test on the past"}
        </Button>
        <select aria-label="How far back" className={SELECT_CLASS} value={sessions} disabled={Boolean(untestable)} onChange={({ target }) => setSessions(Number(target.value))}>
          <option value={60}>3 months</option>
          <option value={125}>6 months</option>
          <option value={250}>1 year</option>
        </select>
      </div>
      {untestable ? <p className="text-xs text-muted-foreground">{untestable}</p> : null}
      {today.error ? <p role="alert" className="text-sm text-loss">{alertsErrorMessage(today.error, "The scan could not be tried.")}</p> : null}
      {today.isPending ? <Skeleton className="h-32 w-full rounded-md" /> : null}
      {today.data && !today.isPending ? <>{today.data.asked !== now ? old : null}<Today result={today.data.result} name={name} scope={scope} /></> : null}
      {past.error ? <p role="alert" className="text-sm text-loss">{alertsErrorMessage(past.error, "The past could not be tested.")}</p> : null}
      {past.isPending ? <Skeleton className="h-32 w-full rounded-md" /> : null}
      {past.data && !past.isPending && !untestable ? (
        <div className="flex min-w-0 flex-col gap-2">
          <h3 className="text-sm font-medium">What followed</h3>
          {past.data.asked !== now ? old : null}
          <Past result={past.data.result} />
        </div>
      ) : null}
    </section>
  );
}
