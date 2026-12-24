import { istDay } from "@/features/market/lib/candles";
import { num } from "@/features/market/lib/format";
import type { CalendarEvent } from "@/features/market/types";

const MULTIPLIERS: Record<string, string> = {
  none: "",
  unit: "",
  thousand: "K",
  thousands: "K",
  million: "M",
  millions: "M",
  billion: "B",
  billions: "B",
  trillion: "T",
  k: "K",
  m: "M",
  b: "B",
  t: "T",
};

/** "none" and unknown words print nothing; thousand, million, billion print K, M, B. */
export function multiplierSuffix(multiplier: string | null | undefined): string {
  return MULTIPLIERS[String(multiplier ?? "").trim().toLowerCase()] ?? "";
}

/** 16.83%, 215K USD, 4.2B. Null stays a dash, never zero. */
export function eventValue(value: number | string | null | undefined, event: Pick<CalendarEvent, "unit" | "multiplier" | "digits" | "currency">): string {
  if (value == null || value === "") return "–";
  if (typeof value === "string") return value;
  const digits = Math.min(Math.max(event.digits ?? 1, 0), 3);
  const text = num(value, digits);
  const unit = String(event.unit ?? "").trim();
  const suffix = multiplierSuffix(event.multiplier);
  if (unit === "%" || unit.toLowerCase() === "percent") return `${text}${suffix}%`;
  const word = unit.toLowerCase();
  const label = word === "currency" ? (event.currency ?? "") : word === "none" ? "" : unit;
  return `${text}${suffix}${label ? ` ${label}` : ""}`;
}

/** An ISO reference date becomes its month ("Nov"); quarters and plain words stay as they are. */
export function eventPeriod(period: string | null | undefined): string {
  if (!period) return "";
  if (/^\d{4}-\d{2}(-\d{2})?/.test(period)) {
    const date = new Date(`${period.slice(0, 7)}-01T12:00:00Z`);
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", month: "short" }).format(date);
  }
  return period;
}

/** "act 5.2% · fc 5.1% · prev 5.5%" with the figures that exist. */
export function eventFigures(event: CalendarEvent): string {
  const parts: string[] = [];
  if (event.actual != null) parts.push(`act ${eventValue(event.actual, event)}`);
  if (event.forecast != null) parts.push(`fc ${eventValue(event.forecast, event)}`);
  if (event.previous != null) parts.push(`prev ${eventValue(event.previous, event)}`);
  return parts.join(" · ");
}

export function eventDay(event: Pick<CalendarEvent, "time" | "time_exact">): string | null {
  if (!event.time) return null;
  return event.time_exact ? istDay(event.time) : event.time.slice(0, 10);
}

export type EventView = { upcoming: CalendarEvent[]; today: number; next: CalendarEvent | null };

/** Events from today on (IST), in time order, and the next one when today has none. */
export function upcomingEvents(events: CalendarEvent[], now: Date): EventView {
  const today = istDay(now);
  const upcoming = events.filter((e) => {
    const day = eventDay(e);
    return day != null && day >= today;
  });
  const todayCount = upcoming.filter((e) => eventDay(e) === today).length;
  const next = todayCount === 0 ? (upcoming[0] ?? null) : null;
  return { upcoming, today: todayCount, next };
}
