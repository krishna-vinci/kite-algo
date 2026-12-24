"use client";

import { Fragment, useMemo, useRef, useState } from "react";

import { Body, Panel, SkeletonRows } from "@/features/market/components/panel";
import { SessionList } from "@/features/market/components/session-list";
import { useCalendar, useZerodha, type MarketResult } from "@/features/market/hooks/use-market-queries";
import { useNow } from "@/features/market/hooks/use-now";
import { eventDay, eventFigures, eventPeriod, upcomingEvents } from "@/features/market/lib/events";
import { clock, shortDate } from "@/features/market/lib/format";
import { istDay } from "@/features/market/lib/candles";
import type { CalendarEvent, ZerodhaFeed, ZerodhaItem } from "@/features/market/types";
import { cn } from "@/lib/utils";

function dayHeading(day: string, now: Date): string {
  const today = istDay(now);
  if (day === today) return "Today";
  const tomorrow = istDay(new Date(now.getTime() + 86_400_000));
  if (day === tomorrow) return "Tomorrow";
  return new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", day: "numeric", month: "short" }).format(
    new Date(`${day}T00:00:00+05:30`),
  );
}

function Row({ event }: Readonly<{ event: CalendarEvent }>) {
  const figures = eventFigures(event);
  const high = event.importance === "high";
  return (
    <li className="grid grid-cols-[44px_26px_minmax(0,1fr)] items-baseline gap-1.5 text-[13px]">
      <span className="text-xs text-muted-foreground tabular-nums">
        {event.time_exact ? (
          clock(event.time)
        ) : (
          <span className="relative" title="Time not confirmed">
            <span aria-hidden="true">TBC</span>
            <span className="sr-only">Time not confirmed</span>
          </span>
        )}
      </span>
      <span className="text-[11px] font-semibold text-foreground/80">{event.country ?? ""}</span>
      <span className="relative min-w-0">
        <span className={cn(high && "font-semibold")}>
          {event.name}
          {eventPeriod(event.period) ? <span className="text-muted-foreground"> ({eventPeriod(event.period)})</span> : null}
        </span>
        <span className="sr-only">{high ? ", high impact" : ", medium impact"}</span>
        {figures ? <span className="block text-[11px] text-muted-foreground tabular-nums">{figures}</span> : null}
      </span>
    </li>
  );
}

const sources = {
  india: ["India economy", "High and medium impact · Release times unconfirmed"],
  bulletin: ["Broker bulletins", "Published dates · Open a notice for effective dates"],
  circulars: ["Exchange circulars", "Selected notices · Opens the exchange document"],
  disclosures: ["Incident archive", "Historical broker incidents · Check live status separately"],
} as const;

const dayFormat = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "short", timeZone: "UTC" });

const isHigh = (item: ZerodhaItem) => item.importance?.toLowerCase() === "high";
const smallButton = "rounded-md border px-2 py-1 text-xs font-medium text-foreground hover:bg-secondary disabled:opacity-50 max-lg:py-2";

/** The day against today in India. Only planned events count days ahead; an older notice just keeps its date. */
function relativeDay(day: string, now: Date | null, planned: boolean): string {
  if (!now) return "";
  const days = Math.round((Date.parse(day) - Date.parse(istDay(now))) / 86_400_000);
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  if (days === -1) return "Yesterday";
  return planned && days > 1 ? `${weekday.format(new Date(day))}, in ${days} days` : "";
}

function Notice({ item }: Readonly<{ item: ZerodhaItem }>) {
  const figures = [item.prev && `Prev ${item.prev}`, item.actual && `Actual ${item.actual}`].filter(Boolean);
  const detail = [item.importance, figures.length ? `${figures.join(" · ")} ${item.unit ?? ""}`.trim() : ""].filter(Boolean).join(" · ");
  return (
    <li>
      <a className={cn("block text-[13px] break-words hover:underline max-lg:py-1", isHigh(item) && "font-semibold")} href={item.url} target="_blank" rel="noopener noreferrer">
        {item.title} <span aria-hidden="true">↗</span>
      </a>
      {detail ? <div className="text-xs text-muted-foreground tabular-nums">{detail}</div> : null}
    </li>
  );
}

/** One Zerodha source with its one filter, applied only to the rows already loaded. */
function FeedView({ feed, result, now }: Readonly<{ feed: ZerodhaFeed; result: MarketResult<ZerodhaItem[]>; now: Date | null }>) {
  // Kept while switching between notices, so one symbol can be looked up in each.
  const [search, setSearch] = useState("");
  const [highOnly, setHighOnly] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const india = feed === "india";
  // The server drops past events when it answers; a panel left open past midnight must too.
  const items = (result.data ?? []).filter((item) => !india || !now || item.day >= istDay(now));
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = items.filter((item) =>
    india ? !highOnly || isHigh(item) : words.every((word) => item.title.toLowerCase().includes(word)),
  );
  const filtered = india ? highOnly : words.length > 0;
  const days = items.map((item) => item.day).sort();
  const range = [...new Set([days[0], days[days.length - 1]])].filter(Boolean).map((day) => dayFormat.format(new Date(day))).join(" to ");

  // The pressed button goes away with the message, so focus moves to the control it reset.
  function clear() {
    if (india) setHighOnly(false);
    else setSearch("");
    (india ? toggle : input).current?.focus();
  }

  return (
    <>
      <p className="shrink-0 text-xs text-muted-foreground">Zerodha · {sources[feed][1]}</p>
      {items.length > 0 || result.stale || (result.data && result.error) ? (
        <div className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
          {items.length === 0 ? null : india ? (
            <button ref={toggle} type="button" aria-pressed={highOnly} onClick={() => setHighOnly(!highOnly)} className={cn(smallButton, highOnly && "bg-muted")}>
              High only
            </button>
          ) : (
            <input
              ref={input}
              type="search"
              aria-label="Search loaded titles"
              placeholder="Symbol or word in title"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="h-7 min-w-0 flex-1 basis-40 rounded-md border bg-background px-2 text-[13px] text-foreground max-lg:h-9 max-lg:text-base"
            />
          )}
          {items.length > 0 ? (
            <span role="status" className="tabular-nums">
              {filtered ? `${shown.length} of ${items.length}` : `${items.length} loaded`}, {range}
            </span>
          ) : null}
          {result.stale || result.error ? (
            <button type="button" onClick={result.refetch} disabled={result.isFetching} className={smallButton}>
              {result.isFetching ? "Refreshing" : "Refresh"}
            </button>
          ) : null}
        </div>
      ) : null}
      <Body result={result} skeleton={<SkeletonRows rows={5} />} className="min-h-0 flex-1 overflow-y-auto">
        {() =>
          items.length === 0 ? (
            <p className="text-sm text-muted-foreground">{india ? "No upcoming events in this feed." : "No items in this feed right now."}</p>
          ) : shown.length === 0 ? (
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] text-muted-foreground">
              <p className="min-w-0 break-words">
                {india ? "None of the loaded events is high impact." : `No loaded title matches "${search.trim()}". Older items are not searched.`}
              </p>
              <button type="button" onClick={clear} className={smallButton}>
                {india ? "Show all" : "Clear search"}
              </button>
            </div>
          ) : (
            <ul className="space-y-1.5">
              {shown.map((item, i) => {
                const label = relativeDay(item.day, now, india);
                return (
                  <Fragment key={i}>
                    {i === 0 || shown[i - 1].day !== item.day ? (
                      <li className="pt-1 text-[11px] font-semibold text-muted-foreground first:pt-0">
                        {label ? `${label} · ` : null}
                        <time dateTime={item.day}>{dayFormat.format(new Date(item.day))}</time>
                      </li>
                    ) : null}
                    <Notice item={item} />
                  </Fragment>
                );
              })}
            </ul>
          )
        }
      </Body>
    </>
  );
}

export function EventsPanel() {
  const [choice, setChoice] = useState<ZerodhaFeed | "nse-cash" | null>(null);
  const sessions = choice === "nse-cash";
  const feed = choice === "nse-cash" ? null : choice;
  const calendar = useCalendar(choice === null);
  const notices = useZerodha(feed);
  const now = useNow(60_000);
  const view = useMemo(() => (calendar.data && now ? upcomingEvents(calendar.data, now) : null), [calendar.data, now]);

  return (
    <Panel
      title="Events"
      result={sessions ? undefined : feed ? notices : calendar}
      quietBelowS={feed ? 0 : 3600}
      actions={
        <select
          aria-label="Event source"
          className="max-w-full rounded-md border bg-background px-2 py-1 text-xs"
          value={choice ?? ""}
          onChange={(e) => setChoice((e.target.value || null) as typeof choice)}
        >
          <option value="">IN + US · High, medium</option>
          <option value="nse-cash">NSE cash sessions</option>
          <optgroup label="Zerodha">
            {Object.entries(sources).map(([key, [label]]) => <option key={key} value={key}>{label}</option>)}
          </optgroup>
        </select>
      }
    >
      {sessions ? (
        now ? <SessionList now={now} /> : <SkeletonRows rows={7} />
      ) : feed ? (
        <FeedView feed={feed} result={notices} now={now} />
      ) : (
        <Body result={calendar} skeleton={<SkeletonRows rows={5} />} className="min-h-0 flex-1 overflow-y-auto">
          {() =>
            !view || !now ? (
              <SkeletonRows rows={5} />
            ) : view.upcoming.length === 0 ? (
              <p className="text-[13px] text-muted-foreground">No high or medium events in the next 7 days.</p>
            ) : (
              <div className="space-y-2">
                {view.today === 0 && view.next ? (
                  <p className="text-[13px] text-muted-foreground">
                    No events today, next: {view.next.name} on {shortDate(eventDay(view.next))}
                  </p>
                ) : null}
                <ul className="space-y-1.5">
                  {view.upcoming.map((event, i) => {
                    const day = eventDay(event) ?? "";
                    const newDay = i === 0 || eventDay(view.upcoming[i - 1]) !== day;
                    return (
                      <Fragment key={event.id ?? `${event.name}-${i}`}>
                        {newDay ? (
                          <li className="pt-1 text-[11px] font-semibold text-muted-foreground first:pt-0">
                            {dayHeading(day, now)}
                          </li>
                        ) : null}
                        <Row event={event} />
                      </Fragment>
                    );
                  })}
                </ul>
              </div>
            )
          }
        </Body>
      )}
    </Panel>
  );
}
