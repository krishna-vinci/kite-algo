"use client";

import Link from "next/link";

import { useLiveQuote } from "@/features/live/hooks";
import { indexKey } from "@/features/live/keys";
import { Segmented } from "@/features/market/components/segmented";
import { num, share, shortDate, whole } from "@/features/market/lib/format";
import { UNDERLYING_LABELS, daysLeft, timeToExpiry, msToExpiry } from "@/features/options/lib/chain-model";
import { OPTION_UNDERLYINGS, type OptionUnderlying } from "@/lib/options/types";
import { cn } from "@/lib/utils";

function Figure({ label, value, note }: Readonly<{ label: string; value: string; note?: string }>) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className="text-[15px] leading-tight font-semibold whitespace-nowrap tabular-nums">
        {value}
        {note ? <span className="ml-1.5 text-xs font-normal text-muted-foreground">{note}</span> : null}
      </dd>
    </div>
  );
}

const INDEX_NAME: Record<OptionUnderlying, string> = {
  NIFTY: "NIFTY 50",
  BANKNIFTY: "NIFTY BANK",
  FINNIFTY: "NIFTY FIN SERVICE",
  SENSEX: "SENSEX",
};

/** The underlying's price, following the live tick. Only this figure re-renders on a tick. */
function SpotFigure({ underlying, baseline }: Readonly<{ underlying: OptionUnderlying; baseline: number | null }>) {
  const live = useLiveQuote(indexKey(INDEX_NAME[underlying]));
  const value = live?.last_price ?? baseline;
  return <Figure label={underlying === "BANKNIFTY" ? "BANK NIFTY" : underlying} value={value != null ? num(value, 2) : "–"} />;
}

type HeaderProps = Readonly<{
  underlying: OptionUnderlying;
  onUnderlying: (value: OptionUnderlying) => void;
  expiries: string[];
  expiry: string | null;
  onExpiry: (value: string) => void;
  now: Date | null;
  spot: number | null;
  atmIv: number | null;
  straddle: number | null;
  pcr: number | null;
  maxPain: number | null;
}>;

/** Underlying, expiry chips with days left, and the figures to read the board at a glance. */
export function OptionsHeader({ underlying, onUnderlying, expiries, expiry, onExpiry, now, spot, atmIv, straddle, pcr, maxPain }: HeaderProps) {
  const movePct = straddle != null && spot ? (straddle / spot) * 100 : null;
  return (
    <header className="flex flex-col gap-2.5 border-b px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h1 className="sr-only">Options</h1>
        <Segmented
          label="Underlying"
          value={underlying}
          onChange={onUnderlying}
          options={OPTION_UNDERLYINGS.map((u) => ({ value: u, label: UNDERLYING_LABELS[u] }))}
        />
        <div role="group" aria-label="Expiry" className="flex min-w-0 basis-full items-center gap-1 overflow-x-auto py-0.5 [scrollbar-width:none] sm:basis-0 sm:flex-1">
          {expiries.map((day) => {
            const days = now ? daysLeft(day, now) : null;
            const active = day === expiry;
            return (
              <button
                key={day}
                type="button"
                aria-pressed={active}
                onClick={() => onExpiry(day)}
                className={cn(
                  "flex h-7 shrink-0 items-baseline gap-1.5 rounded-md border px-2.5 text-[13px] whitespace-nowrap",
                  active ? "border-foreground/40 bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {shortDate(day)}
                {days != null ? <span className="text-xs text-muted-foreground tabular-nums">{days <= 0 ? "today" : `${days}d`}</span> : null}
              </button>
            );
          })}
        </div>
        <Link href="/options/ready-made" className="h-7 rounded-md border px-2.5 text-[13px] leading-[26px] text-muted-foreground hover:text-foreground">
          Ready-made trades
        </Link>
      </div>
      <dl className="flex flex-wrap gap-x-7 gap-y-1.5">
        <SpotFigure underlying={underlying} baseline={spot} />
        <Figure label="ATM IV" value={atmIv != null ? share(atmIv * 100) : "–"} />
        <Figure
          label="ATM straddle"
          value={straddle != null ? num(straddle, 2) : "–"}
          note={straddle != null ? `±${whole(straddle)} pts${movePct != null ? ` (±${movePct.toFixed(2)}%)` : ""}` : undefined}
        />
        <Figure label="PCR" value={pcr != null ? pcr.toFixed(2) : "–"} />
        <Figure label="Max pain" value={maxPain != null ? whole(maxPain) : "–"} />
        <Figure label="Expires in" value={expiry && now ? timeToExpiry(msToExpiry(expiry, now)) : "–"} />
      </dl>
    </header>
  );
}
