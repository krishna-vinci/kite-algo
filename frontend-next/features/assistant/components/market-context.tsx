"use client";

import { ChevronRight } from "lucide-react";
import { useId, useRef, useState } from "react";

import { istTime } from "@/features/assistant/components/evidence";
import { getMarketContext, type MarketContextCard, type MarketContextRow } from "@/features/assistant/lib/api";
import { cn } from "@/lib/utils";

const FIRST_ROWS = 3;
const btn = "inline-flex min-h-8 items-center rounded-md border px-2.5 text-[13px] outline-none hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const safeUrl = (url?: string | null) => (url && /^https?:\/\//i.test(url) ? url : null);

const istDay = (date: Date) => (Number.isNaN(date.getTime()) ? null : new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(date));

/** "3 hr 15 min old". Null when the source is ahead of this device's clock, so its age is not known. */
function age(from: number, to: number): string | null {
  const min = Math.floor((to - from) / 60_000);
  if (min < -1) return null;
  if (min < 1) return "under 1 min old";
  if (min < 60) return `${min} min old`;
  if (min < 1440) return `${Math.floor(min / 60)} hr${min % 60 ? ` ${min % 60} min` : ""} old`;
  const days = Math.floor(min / 1440);
  return `${days} ${days === 1 ? "day" : "days"} old`;
}

const clock = (at: number) => new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true }).format(at).toLowerCase();

/** "Published 23 Dec" becomes "Published 23 Dec (yesterday)". A label that does not carry the row's own date stays as it is. */
function withRelativeDay(row: MarketContextRow, today: string | null): string {
  const at = Date.parse(row.day);
  if (!today || Number.isNaN(at)) return row.label;
  const days = Math.round((at - Date.parse(today)) / 86_400_000);
  const relative = days === 0 ? "today" : days === 1 ? "tomorrow" : days === -1 ? "yesterday" : days < 0 ? `${-days} days ago` : `in ${days} days`;
  const month = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", month: "short" }).format(at);
  return row.label.replace(new RegExp(`\\b0?${new Date(at).getUTCDate()} ${month}\\b(?: \\d{4})?`), (date) => `${date} (${relative})`);
}

/** Listed shares whose symbol is also the everyday name of a market or depository in broker notices. */
const VENUES = new Set(["BSE", "NSE", "MCX", "CDSL", "NSDL"]);
const contract = (symbol: string) => /\d{2}.*(?:\d(?:CE|PE)|FUT)$/.test(symbol);
const tooCommon = (symbol: string) => symbol.length < 3 || VENUES.has(symbol);

/** Whole words only, padded so a symbol can be looked up as " SYMBOL ". "M&M" and "BAJAJ-AUTO" stay one word. */
const words = (text: string) => ` ${text.split(/[^\p{L}\p{N}&_-]+/u).map((word) => word.replace(/^[&_-]+|[&_-]+$/g, "")).filter(Boolean).join(" ")} `;

/** The symbol as a whole word, in any case. A three-letter symbol must be in capitals: "ace" is not ACE. */
function names(title: string, symbol: string): boolean {
  if (tooCommon(symbol)) return false;
  const text = words(title);
  return (symbol.length === 3 ? text : text.toUpperCase()).includes(words(symbol));
}

const list = (symbols: string[]) => (symbols.length > 3 ? `${symbols.slice(0, 3).join(", ")} +${symbols.length - 3} more` : symbols.join(", "));

type GroupProps = Readonly<{ title: string; rows: MarketContextRow[]; empty: string; today: string | null; found?: (row: MarketContextRow) => string[] }>;

function Group({ title, rows, empty, today, found }: GroupProps) {
  const [all, setAll] = useState(false);
  return (
    <section aria-label={title} className={cn(!rows.length && "flex flex-wrap items-baseline gap-x-2")}>
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {rows.length ? (
        <ul className="divide-y">
          {(all ? rows : rows.slice(0, FIRST_ROWS)).map((row, i) => {
            const url = safeUrl(row.url);
            return (
              <li key={`${row.day}-${i}`} className="py-1.5">
                <span className="block text-xs text-muted-foreground tabular-nums">
                  {withRelativeDay(row, today)}
                  {found ? <span className="font-medium text-foreground"> · names {list(found(row))}</span> : null}
                </span>
                {url ? (
                  <a href={url} target="_blank" rel="noopener noreferrer" className="wrap-anywhere underline underline-offset-2">{row.value}</a>
                ) : (
                  <span className="wrap-anywhere">{row.value}</span>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-xs">{empty}</p>
      )}
      {rows.length > FIRST_ROWS ? (
        <button type="button" aria-expanded={all} onClick={() => setAll(!all)} className={btn}>
          {all ? "Show fewer" : `Show all ${rows.length}`}
        </button>
      ) : null}
    </section>
  );
}

/** How the server starts a warning about each list. */
const WARNS = { event: "India calendar", bulletin: "Broker bulletins" } as const;

/** What the warnings mean for one list. One that names neither source could be about either, so it counts for both. */
function gapIn(warnings: string[], kind: keyof typeof WARNS): "missing" | "stale" | null {
  const other = WARNS[kind === "event" ? "bulletin" : "event"];
  const own = warnings.filter((warning) => !warning.startsWith(other));
  if (!own.length) return null;
  return own.every((warning) => warning.startsWith(`${WARNS[kind]} stale`)) ? "stale" : "missing";
}

const noneText = (gap: ReturnType<typeof gapIn>) =>
  gap === "missing" ? "None shown; some information is missing." : gap === "stale" ? "None in this out-of-date copy." : "None listed.";

function Rows({ card, symbols, today }: Readonly<{ card: MarketContextCard; symbols?: string[]; today: string | null }>) {
  const wanted = [...new Set((symbols ?? []).map((s) => s.trim().toUpperCase()).filter(Boolean))];
  const usable = wanted.filter((s) => !tooCommon(s) && !contract(s));
  const contracts = wanted.filter(contract);
  const skipped = wanted.filter(tooCommon);
  const found = (row: MarketContextRow) => usable.filter((symbol) => names(row.value, symbol));
  const notices = card.rows.filter((row) => row.kind === "bulletin");
  const matched = notices.filter((row) => found(row).length > 0);
  const rest = notices.filter((row) => !matched.includes(row));
  const gap = gapIn(card.warnings, "bulletin");
  const missing = gap === "missing";
  // With gaps and no notices at all, nothing was checked: that is not the same as no match.
  const noMatch = missing && !notices.length ? "Could not check; no notices to read." : `No title names ${list(usable)}${missing ? ", but some information is missing" : gap === "stale" ? " in this out-of-date copy" : ""}.`;
  const notes = [
    symbols && !wanted.length ? "There are no symbols to match." : "",
    contracts.length ? "Option and futures codes are excluded from matching." : "",
    skipped.length ? `Not matched, too short or too common: ${list(skipped)}.` : "",
  ].filter(Boolean);
  return (
    <>
      {usable.length ? <Group title="Symbol matches" rows={matched} empty={noMatch} today={today} found={found} /> : null}
      {notes.length ? <p className="text-xs text-muted-foreground">{notes.join(" ")}</p> : null}
      <Group title="India events" rows={card.rows.filter((row) => row.kind === "event")} empty={noneText(gapIn(card.warnings, "event"))} today={today} />
      <Group title={usable.length ? "Other notices" : "Broker notices"} rows={rest} empty={matched.length && !missing ? "No others listed." : noneText(gap)} today={today} />
    </>
  );
}

/**
 * Public events and broker notices, read only when first opened and again only on Refresh.
 * `symbols` are matched against titles here in the browser and are never sent.
 */
export function MarketContext({ symbols }: Readonly<{ symbols?: string[] }>) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [card, setCard] = useState<MarketContextCard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [seenAt, setSeenAt] = useState<number | null>(null); // when last opened, refreshed or tried: ages and days are told from here
  const [readAt, setReadAt] = useState<number | null>(null); // when the copy on screen arrived
  const reading = useRef(false);

  async function load() {
    if (reading.current) return;
    reading.current = true;
    setBusy(true);
    setError(null);
    try {
      const next = await getMarketContext();
      // Without both lists, an empty section could pass for "nothing is happening".
      if (!Array.isArray(next?.rows) || !Array.isArray(next.warnings)) throw new Error("The reply was incomplete.");
      const now = Date.now();
      setCard(next);
      setReadAt(now);
      setSeenAt(now);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
      setSeenAt(Date.now());
    } finally {
      reading.current = false;
      setBusy(false);
    }
  }

  function toggle() {
    setOpen(!open);
    if (open) return;
    setSeenAt(Date.now());
    if (!card && !error) void load();
  }

  const today = seenAt == null ? null : istDay(new Date(seenAt));
  const sourceDay = card?.as_of ? istDay(new Date(card.as_of)) : null;
  // Without a source time, a copy read on an earlier day is still an old copy.
  const copyDay = sourceDay ?? (readAt == null ? null : istDay(new Date(readAt)));
  const otherDay = copyDay != null && today != null && copyDay !== today;
  const sourceAge = sourceDay && card?.as_of && seenAt != null ? age(Date.parse(card.as_of), seenAt) : null;
  const freshness = !sourceDay || !card?.as_of || seenAt == null
    ? "update time unknown"
    : `as of ${istTime(card.as_of)} · ${sourceAge ? `${sourceAge} at ${clock(seenAt)}` : "age unknown, clocks differ"}`;
  return (
    <section aria-label="India events and broker notices" className="rounded-md border bg-card text-[13px]">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={toggle}
        className="flex min-h-10 w-full items-center gap-1.5 rounded-md px-3 py-2 text-left font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ChevronRight className={cn("size-4 shrink-0 text-dim", open && "rotate-90")} aria-hidden />
        India events and broker notices
      </button>
      <div id={id} hidden={!open} className="border-t px-3 py-2">
        {open ? (
          <div className="flex flex-col gap-3">
            <p className="text-xs text-muted-foreground">
              High and medium impact events over two days, notices over 7. Notices show the publish date, not when a change takes effect.
              {symbols ? " This is not what was known at an earlier decision." : " Separate from saved results."}
            </p>
            {busy && !card ? <p role="status">Loading events and notices…</p> : null}
            {error ? (
              <div role="alert" className="flex flex-wrap items-center gap-2 text-warn">
                <span>{card ? "Could not refresh, so this is the earlier copy." : "Could not load events and notices."} {error}</span>
                <button type="button" disabled={busy} onClick={() => void load()} className={btn}>Try again</button>
              </div>
            ) : null}
            {card ? (
              <>
                <p className="flex items-center gap-x-3 text-xs text-muted-foreground">
                  <span className={cn("min-w-0 wrap-anywhere", (otherDay || !sourceAge) && "text-warn")}>{`${card.source || "Source not given"} · ${freshness}`}</span>
                  <button type="button" disabled={busy} onClick={() => void load()} aria-label="Refresh events and notices" className={cn(btn, "ml-auto shrink-0 text-foreground")}>
                    {busy ? "Refreshing…" : "Refresh"}
                  </button>
                </p>
                {otherDay ? (
                  <p role="status" className="text-warn">
                    {readAt === seenAt ? "Even the latest copy is from another day." : "This copy is from another day. Refresh to check for a newer one."}
                  </p>
                ) : null}
                {card.warnings.length ? (
                  <ul aria-label="Missing or out of date" className="list-disc pl-5 text-warn">
                    {card.warnings.map((warning) => <li key={warning}>{warning}</li>)}
                  </ul>
                ) : null}
                <Rows card={card} symbols={symbols} today={today} />
              </>
            ) : null}
          </div>
        ) : null}
      </div>
    </section>
  );
}
