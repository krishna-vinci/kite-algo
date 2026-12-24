"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { SkeletonRows } from "@/features/market/components/panel";
import { istDay } from "@/features/market/lib/candles";
import { dayAndTime, dayName } from "@/lib/format";
import { fetchOperatorCalendar } from "@/lib/hosted-strategies/api";
import type { CalendarSession, CalendarSessions } from "@/lib/hosted-strategies/types";
import { cn } from "@/lib/utils";

const DAY_MS = 86_400_000;
const TIME = /^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/;
const button = "rounded-md border px-2 py-1 text-xs font-medium text-foreground hover:bg-secondary disabled:opacity-50 aria-disabled:opacity-50 max-lg:py-2";

const addDays = (day: string, count: number) => new Date(Date.parse(day) + count * DAY_MS).toISOString().slice(0, 10);
const weekOf = (from: string) => Array.from({ length: 7 }, (_, i) => addDays(from, i));
const rowDate = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });
const fullDate = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" });

/** A verified row whose type and hours agree. Anything else counts as not verified, so its hours are never shown. */
function usable(row: CalendarSession): boolean {
  if (row.verified !== true) return false;
  if (row.session_type === "HOLIDAY") return row.opens_at == null && row.closes_at == null;
  if (row.session_type !== "REGULAR" && row.session_type !== "SPECIAL") return false;
  return TIME.test(row.opens_at ?? "") && TIME.test(row.closes_at ?? "") && (row.opens_at as string) < (row.closes_at as string);
}

/**
 * One entry per day asked for: the verified session, or null when the calendar does not vouch for that day.
 * The whole reply is refused (null) when it is for another market, repeats a day or holds a day not asked for.
 */
export function verifiedDays(data: CalendarSessions, days: string[]): (CalendarSession | null)[] | null {
  if (data.exchange !== "NSE" || data.segment !== "CM" || !Array.isArray(data.sessions)) return null;
  const rows = new Map(data.sessions.map((row) => [row.session_date, row]));
  if (rows.size !== data.sessions.length || [...rows.keys()].some((day) => !days.includes(day))) return null;
  return days.map((day) => {
    const row = rows.get(day);
    return row && usable(row) ? row : null;
  });
}

/** A date alone has no time to show; a full timestamp shows both, in IST. */
function when(value: string | null | undefined, now: Date): string {
  return (value?.length === 10 ? dayName(value, now) : dayAndTime(value, now)) || "time not given";
}

function Session({ day, session }: Readonly<{ day: string; session: CalendarSession | null }>) {
  if (!session) return <span className="text-warn">Not verified, no hours shown</span>;
  if (session.session_type === "HOLIDAY") {
    // The calendar says there is no session. The weekday only chooses the word for it.
    const weekend = [0, 6].includes(new Date(day).getUTCDay());
    return <span className="text-muted-foreground">No session · {weekend ? "Weekend" : <b className="font-semibold text-foreground">Holiday</b>}</span>;
  }
  const special = session.session_type === "SPECIAL";
  const hours = [session.opens_at, session.closes_at].map((time) => (time as string).replace(/:00$/, "")).join("–");
  return (
    <span>
      <span className={cn("tabular-nums", special && "font-semibold")}>{hours}</span>{" "}
      {special ? <b className="rounded-sm border px-1 text-xs font-semibold">Special session</b> : <span className="text-xs text-muted-foreground">Regular</span>}
    </span>
  );
}

/** The API answers only when it covers every day asked for, so one uncovered day fails a whole week. */
const calendarQuery = (from: string, to: string) => ({
  queryKey: ["market", "nse-cash-sessions", from, to],
  queryFn: () => fetchOperatorCalendar({ exchange: "NSE", segment: "CM", from, to }),
  retry: false,
});

type DaysProps = Readonly<{ data: CalendarSessions; days: string[]; sessions: (CalendarSession | null)[]; now: Date; dim?: boolean }>;

function Days({ data, days, sessions, now, dim = false }: DaysProps) {
  const today = istDay(now);
  return (
    <>
      <ul aria-label="NSE cash sessions" className={cn("divide-y text-[13px]", dim && "opacity-70")}>
        {days.map((day, i) => (
          <li key={day} className="flex flex-wrap items-baseline justify-between gap-x-3 py-1">
            <span className="tabular-nums">
              <time dateTime={day}>{rowDate.format(new Date(day))}</time>
              {day === today ? <span className="ml-1.5 text-xs font-semibold">Today</span> : null}
            </span>
            <Session day={day} session={sessions[i]} />
          </li>
        ))}
      </ul>
      {/* The import and this read only: neither says when the calendar was last compared with NSE. */}
      <p className="text-xs text-muted-foreground">
        Calendar imported {when(data.source_as_of, now)} · Read {when(data.retrieved_at, now)}
      </p>
    </>
  );
}

/** One day of a week that could not be read, asked for only by its button. */
function OneDay({ day, now }: Readonly<{ day: string; now: Date }>) {
  const query = useQuery({ ...calendarQuery(day, day), enabled: false });
  const { data } = query;
  const sessions = data ? verifiedDays(data, [day]) : null;
  const name = fullDate.format(new Date(day));
  const problem = query.isError
    ? `${name} could not be read${sessions ? ". This is the earlier copy." : ", so no hours are shown."}`
    : data && !sessions
      ? `The reply did not match NSE cash sessions for ${name}, so no hours are shown.`
      : null;
  return (
    <>
      <button type="button" onClick={() => void query.refetch()} disabled={query.isFetching} className={button}>
        {query.isFetching ? `Reading ${name}` : `Show ${name} only`}
      </button>
      {problem ? <p role="status" className="text-[13px] text-warn">{problem}</p> : null}
      {data && sessions ? <Days data={data} days={[day]} sessions={sessions} now={now} dim={problem != null} /> : null}
    </>
  );
}

/** Mounted once per week shown, so a week that failed is asked for again only by its own button. */
function Week({ from, now }: Readonly<{ from: string; now: Date }>) {
  const days = weekOf(from);
  const query = useQuery({
    ...calendarQuery(from, days[6]),
    staleTime: 15 * 60_000,
    retryOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const { data } = query;
  if (!data && query.isLoading) {
    return (
      <div aria-busy="true">
        <SkeletonRows rows={7} />
      </div>
    );
  }

  const sessions = data ? verifiedDays(data, days) : null;
  const retrieved = Date.parse(data?.retrieved_at ?? "");
  const old = Number.isNaN(retrieved) || istDay(new Date(retrieved)) !== istDay(now);
  const problem = !data
    ? "The calendar for these days could not be loaded, so no hours are shown. It may not cover all seven days."
    : !sessions
      ? "The reply did not match NSE cash sessions for these days, so no hours are shown."
      : query.isError
        ? "Could not refresh. This is the earlier copy."
        : old
          ? "This copy was not read today."
          : null;
  return (
    <div className="space-y-2">
      {problem ? (
        <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] text-warn">
          <span>{problem}</span>
          <button type="button" onClick={() => void query.refetch()} disabled={query.isFetching} className={button}>
            {query.isFetching ? "Reading" : sessions ? "Refresh" : "Retry"}
          </button>
        </div>
      ) : null}
      {data ? null : <OneDay day={from} now={now} />}
      {data && sessions ? <Days data={data} days={days} sessions={sessions} now={now} dim={problem != null} /> : null}
    </div>
  );
}

/** Scheduled NSE cash hours from the verified calendar, a week at a time from today in India. */
export function SessionList({ now }: Readonly<{ now: Date }>) {
  const today = istDay(now);
  // Fixed when opened: midnight moves the Today label, never the week or a request.
  const [from, setFrom] = useState(today);
  return (
    <div className="min-h-0 flex-1 space-y-2 overflow-y-auto">
      <p className="text-xs text-muted-foreground">Scheduled hours in IST, not live status. Cash market only: not F&amp;O, settlement or other exchanges.</p>
      <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
        <button type="button" aria-label="Previous week" onClick={() => setFrom(addDays(from, -7))} className={button}>
          Previous
        </button>
        <button type="button" aria-disabled={from === today} onClick={() => setFrom(today)} className={button}>
          Today
        </button>
        <button type="button" aria-label="Next week" onClick={() => setFrom(addDays(from, 7))} className={button}>
          Next
        </button>
        <span aria-live="polite" className="tabular-nums">
          {fullDate.format(new Date(from))} to {fullDate.format(new Date(addDays(from, 6)))}
        </span>
      </div>
      <Week key={from} from={from} now={now} />
    </div>
  );
}
