"use client";

import Link from "next/link";

import type { useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";
import { marketClosed, readinessChecks } from "@/features/platform/lib/readiness";
import { useStrategiesV2 } from "@/features/strategies/hooks/use-strategies-v2";
import { LIVE_MODE, PAPER_MODE } from "@/features/strategies/lib/modes";
import { canApprove, isLive, needsYou } from "@/features/strategies/lib/v2-model";
import { clockTime, dayAndTime, gainClass, isSameDay, signedRupees } from "@/lib/format";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { TradingReadiness } from "@/lib/platform/types";
import { cn } from "@/lib/utils";

/** During trading flag delayed marks. Even after close flag marks over a day old. */
const OLD_PRICE_MS = 2 * 60_000;

const setupHref = (row: StrategyRowV2) => `/strategies/${encodeURIComponent(row.strategy_id)}`;

export type Book = {
  strategies: number;
  /** Daily result only when all contributing setups have a result. */
  pnl: number | null;
  /** Strategies that should have a result today and do not. */
  unknown: number;
  holding: StrategyRowV2[];
};

/** One money type only. Real money and Practice are never added together. */
export function bookOf(rows: StrategyRowV2[], mode: string): Book {
  const own = rows.filter((row) => row.tab !== "archived" && row.mode === mode);
  const known = own.flatMap((row) => (row.pnl.today == null ? [] : [row.pnl.today]));
  const missing = own.filter(
    (row) =>
      row.pnl.today == null &&
      (row.holdings.length > 0 || row.state === "entering" || row.state === "exiting" || (row.pnl.total != null && row.tab !== "done")),
  );
  return {
    strategies: own.length,
    pnl: !missing.length && known.length > 0 ? known.reduce((sum, value) => sum + value, 0) : null,
    unknown: missing.length,
    holding: own.filter((row) => row.holdings.length > 0),
  };
}

export type Attention = { key: string; text: string; href: string; tone: "loss" | "warn" };

/** At most one line per kind of problem, each linked to the page where it can be looked at. */
export function attentionItems(rows: StrategyRowV2[], readiness: TradingReadiness | undefined, statusUnknown: boolean): Attention[] {
  const items: Attention[] = [];
  const problems = readinessChecks(readiness).filter((check) => check.state === "problem");
  if (statusUnknown) items.push({ key: "status", text: "App status not known", href: "/safety", tone: "warn" });
  if (problems.length > 0) {
    const more = problems.length > 1 ? ` and ${problems.length - 1} more` : "";
    items.push({
      key: "checks",
      text: `${problems[0].text}${more}`,
      href: problems.length === 1 && problems[0].key === "broker" ? "/settings?tab=connection" : "/safety",
      tone: readiness?.entry_open === false || problems.some((check) => check.blocksBuying) ? "loss" : "warn",
    });
  } else if (readiness?.entry_open === false) {
    items.push({ key: "blocked", text: "Entries blocked", href: "/safety", tone: "loss" });
  }

  const needing = rows.filter(needsYou).sort((a, b) => Number(isLive(b)) - Number(isLive(a)));
  if (needing.length === 1) {
    items.push({ key: "needs", text: `${needing[0].name}: ${needing[0].needs_action?.text ?? "needs you"}`, href: setupHref(needing[0]), tone: "loss" });
  } else if (needing.length > 1) {
    items.push({ key: "needs", text: `${needing.length} strategies need you`, href: "/strategies", tone: "loss" });
  }

  const approvals = rows.filter((row) => row.tab !== "archived" && canApprove(row));
  if (approvals.length > 0) {
    const text = approvals.length === 1 ? `${approvals[0].name}: waiting for approval` : `${approvals.length} approvals waiting`;
    items.push({ key: "approvals", text, href: "/strategies/approvals", tone: "warn" });
  }

  const unclear = rows.filter((row) => row.tab !== "archived" && row.holdings.length > 0 && row.mode !== LIVE_MODE && row.mode !== PAPER_MODE);
  if (unclear.length > 0) {
    items.push({ key: "mode", text: `${unclear.length} holding, not marked real money or Practice`, href: "/strategies", tone: "warn" });
  }
  return items;
}

/** The oldest price time behind the open results, judged against when the app last read them. */
export function priceTime(rows: StrategyRowV2[], readAt: number, marketOpen: boolean): { text: string; old: boolean } | null {
  const holding = rows.filter((row) => row.tab !== "archived" && row.holdings.length > 0);
  if (holding.length === 0) return null;
  const times = holding.map((row) => Date.parse(row.pnl.as_of ?? "")).filter(Number.isFinite);
  if (times.length === 0) return { text: "price time not known", old: false };
  const oldest = Math.min(...times);
  const iso = new Date(oldest).toISOString();
  const read = new Date(readAt);
  const when = isSameDay(iso, read) ? clockTime(iso) : dayAndTime(iso, read);
  return {
    text: `prices from ${when}${times.length < holding.length ? ", some times not known" : ""}`,
    old: readAt - oldest > 86_400_000 || (marketOpen && readAt - oldest > OLD_PRICE_MS),
  };
}

function BookLine({ label, book, prices, real = false }: Readonly<{ label: string; book: Book; prices: ReturnType<typeof priceTime>; real?: boolean }>) {
  const count = book.holding.length;
  return (
    <div role="group" aria-label={label} className="flex min-w-0 flex-wrap items-baseline gap-x-2 max-lg:w-full">
      <span className={cn("shrink-0 max-lg:w-20", real ? "font-medium text-live" : "text-muted-foreground")}>{label}</span>
      {book.strategies === 0 ? (
        <span className="text-muted-foreground">no strategies</span>
      ) : (
        <>
          <span className="shrink-0 max-lg:order-1 max-lg:ml-auto">
            {book.pnl != null ? (
              <span className={cn("font-semibold tabular-nums", gainClass(book.pnl))}>{signedRupees(book.pnl)}</span>
            ) : (
              <span className="text-muted-foreground">{book.unknown > 0 ? "P&L unavailable" : "no result today"}</span>
            )}
          </span>
          {count === 0 ? (
            <span className="text-muted-foreground">no open setups</span>
          ) : (
            <Link
              href={count === 1 ? setupHref(book.holding[0]) : `/strategies?mode=${real ? LIVE_MODE : PAPER_MODE}`}
              title={book.holding.map((row) => row.name).join("\n")}
              className="min-w-0 truncate underline-offset-4 hover:underline max-lg:flex-1 max-lg:basis-0 max-lg:py-1 lg:max-w-36"
            >
              {count === 1 ? `1 open setup · ${book.holding[0].name}` : `${count} open setups`}
            </Link>
          )}
          {prices ? (
            <span className={cn("text-xs tabular-nums max-lg:order-2 max-lg:w-full", prices.old ? "text-warn" : "text-muted-foreground")}>
              {prices.old ? `Old ${prices.text}` : sentence(prices.text)}
            </span>
          ) : null}
        </>
      )}
    </div>
  );
}

/**
 * The opening line of the Market page: what the strategies made today, what they hold and what needs
 * the owner. It reads the queries the deck and top bar already keep fresh, and only links, never acts.
 * The account's own P&L stays in the deck.
 */
export function MarketBriefing({ readiness }: Readonly<{
  readiness: Pick<ReturnType<typeof useSafetyReadiness>, "data" | "isError" | "isPaused" | "isLoading">;
}>) {
  // The signed-in deck already refreshes this query.
  const overview = useStrategiesV2({ poll: false });
  const rows = overview.data?.strategies ?? [];
  const live = bookOf(rows, LIVE_MODE);
  const practice = bookOf(rows, PAPER_MODE);
  const statusUnknown = readiness.isError || readiness.isPaused || (!readiness.data && !readiness.isLoading);
  const attention = attentionItems(rows, readiness.data, statusUnknown);
  const notRefreshed = overview.isError || overview.isPaused;
  const open = marketClosed(readiness.data) === false;
  const realPrices = priceTime(live.holding, overview.dataUpdatedAt, open);
  const practicePrices = priceTime(practice.holding, overview.dataUpdatedAt, open);
  const scheduled = rows.filter((row) => row.tab === "scheduled");

  return (
    <section
      aria-label="Your strategies today"
      className="flex min-h-9 flex-wrap items-baseline gap-x-5 gap-y-1 px-4 py-2 text-[13px] max-lg:flex-col max-lg:items-stretch lg:px-5"
    >
      {overview.data ? (
        <>
          <Link href="/strategies" aria-label="Review strategies" className="text-xs text-muted-foreground underline-offset-4 hover:underline">
            Strategy P&amp;L today, before charges <span aria-hidden>›</span>
          </Link>
          <BookLine label="Real money" book={live} prices={realPrices} real />
          {practice.strategies > 0 ? <BookLine label="Practice" book={practice} prices={practicePrices} /> : null}
          {notRefreshed ? (
            <span className="text-xs text-warn">Could not refresh. Last read {dayAndTime(new Date(overview.dataUpdatedAt).toISOString(), new Date())}</span>
          ) : null}
        </>
      ) : overview.isLoading ? (
        <span className="text-muted-foreground">Reading your strategies</span>
      ) : (
        <span className="flex items-baseline gap-3">
          <span className="text-warn">Your strategies could not be read</span>
          <button type="button" onClick={() => void overview.refetch()} className="font-medium underline underline-offset-4 max-lg:py-1">
            Retry
          </button>
        </span>
      )}

      <div className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1 empty:hidden max-lg:flex-col lg:ml-auto">
        {attention.map((item) => (
          <Link
            key={item.key}
            href={item.href}
            title={item.text}
            className={cn(
              "min-w-0 font-medium underline-offset-4 hover:underline max-lg:py-1 lg:max-w-[26rem] lg:truncate",
              item.tone === "loss" ? "text-loss" : "text-warn",
            )}
          >
            {item.text}
          </Link>
        ))}
        {scheduled.length > 0 ? (
          <Link
            href={scheduled.length === 1 ? setupHref(scheduled[0]) : "/strategies"}
            className="hidden max-w-80 truncate text-muted-foreground underline-offset-4 hover:underline 2xl:block"
          >
            {scheduled.length === 1 && scheduled[0].next_run_text ? `${scheduled[0].name}: ${scheduled[0].next_run_text}` : `${scheduled.length} scheduled`}
          </Link>
        ) : null}
      </div>
    </section>
  );
}

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
