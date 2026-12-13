"use client";

import { Fragment, useMemo } from "react";

import { Body, Panel, SkeletonRows } from "@/features/market/components/panel";
import { useCalendar } from "@/features/market/hooks/use-market-queries";
import { useNow } from "@/features/market/hooks/use-now";
import { eventDay, eventFigures, eventPeriod, upcomingEvents } from "@/features/market/lib/events";
import { clock, shortDate } from "@/features/market/lib/format";
import { istDay } from "@/features/market/lib/candles";
import type { CalendarEvent } from "@/features/market/types";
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
        {event.time_exact ? clock(event.time) : shortDate(event.time)}
      </span>
      <span className="text-[11px] font-semibold text-foreground/80">{event.country ?? ""}</span>
      <span className="min-w-0">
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

export function EventsPanel() {
  const calendar = useCalendar();
  const now = useNow(60_000);
  const view = useMemo(() => (calendar.data && now ? upcomingEvents(calendar.data, now) : null), [calendar.data, now]);

  return (
    <Panel
      title="Events"
      result={calendar}
      quietBelowS={3600}
      actions={<span className="text-xs text-muted-foreground">IN · US · high, medium</span>}
    >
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
    </Panel>
  );
}
