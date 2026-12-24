"use client";

import { Body, Panel, SkeletonRows } from "@/features/market/components/panel";
import { useGlobalMarkets } from "@/features/market/hooks/use-market-queries";
import { useFlash, flashClass } from "@/features/market/hooks/use-flash";
import { moveClass, num, percent, signed } from "@/features/market/lib/format";
import type { GlobalQuote } from "@/features/market/types";
import { cn } from "@/lib/utils";

/** The US 10-year is a yield: its move reads in basis points, not percent. */
function changeText(quote: GlobalQuote): string {
  if (quote.symbol === "^TNX") return quote.change == null ? "–" : `${signed(quote.change * 100, 1)} bp`;
  return percent(quote.change_pct);
}

function Row({ quote }: Readonly<{ quote: GlobalQuote }>) {
  const move = quote.symbol === "^TNX" ? quote.change : quote.change_pct;
  const flash = useFlash(quote.last);
  return (
    <li className="flex items-baseline justify-between gap-3">
      <span className="min-w-0 truncate text-[13px] text-foreground/90">{quote.name}</span>
      <span className="flex shrink-0 items-baseline gap-3">
        <span className={cn("hidden rounded-sm text-xs text-muted-foreground tabular-nums min-[420px]:inline", flashClass(flash))}>{num(quote.last)}</span>
        <span className={cn("w-[84px] text-right text-[13px] tabular-nums", moveClass(move))}>{changeText(quote)}</span>
      </span>
    </li>
  );
}

export function GlobalPanel() {
  const global = useGlobalMarkets();
  return (
    <Panel title="Global" result={global} quietBelowS={0}>
      <Body result={global} skeleton={<SkeletonRows rows={8} />}>
        {(rows) =>
          rows.length === 0 ? (
            <p className="text-[13px] text-muted-foreground">No global quotes right now.</p>
          ) : (
            <ul className="space-y-1">
              {rows.map((quote) => (
                <Row key={quote.symbol} quote={quote} />
              ))}
            </ul>
          )
        }
      </Body>
    </Panel>
  );
}
