"use client";

import { Plus, X } from "lucide-react";
import { Popover } from "radix-ui";
import { useState } from "react";

import { Skeleton } from "@/components/ui/skeleton";
import { useLiveQuote } from "@/features/live/hooks";
import { indexKey } from "@/features/live/keys";
import { liveIndexQuote } from "@/features/live/merge";
import { flashClass, useFlash } from "@/features/market/hooks/use-flash";
import { useIndices } from "@/features/market/hooks/use-market-queries";
import { usePinnedIndices } from "@/features/market/hooks/use-pinned-indices";
import { arrowPercent, moveClass, price, signed } from "@/features/market/lib/format";
import { ALLOWED_INDICES, STRIP_DEFAULTS, indexLabel } from "@/features/market/lib/indices";
import type { IndexQuote } from "@/features/market/types";
import { cn } from "@/lib/utils";

function Tile({ quote: baseline, stale, onRemove, className }: Readonly<{ quote: IndexQuote; stale: boolean; onRemove?: () => void; className?: string }>) {
  // The tick carries the price; the REST row supplies the previous close.
  const quote = liveIndexQuote(baseline, useLiveQuote(indexKey(baseline.symbol))) ?? baseline;
  const flash = useFlash(quote.ltp);
  const label = indexLabel(quote.symbol);
  const spoken = `${label} ${price(quote.ltp)}, ${quote.change == null ? "change not known" : `${quote.change >= 0 ? "up" : "down"} ${Math.abs(quote.change).toFixed(2)} points, ${Math.abs(quote.change_pct ?? 0).toFixed(2)} percent`}`;
  return (
    <div role="group" aria-label={spoken} className={cn("flex shrink-0 items-baseline gap-1.5 whitespace-nowrap max-[400px]:gap-1 max-[400px]:[&>span]:text-xs min-[1600px]:gap-2", stale && "opacity-60", className)}>
      <span className="text-[13px] font-semibold">{label}</span>
      <span className={cn("rounded-sm px-0.5 text-[15px] tabular-nums transition-colors", flashClass(flash))}>{price(quote.ltp)}</span>
      <span className={cn("text-[13px] tabular-nums", moveClass(quote.change))}>
        <span className="hidden min-[1600px]:inline">{signed(quote.change)} </span>
        {arrowPercent(quote.change_pct)}
      </span>
      {onRemove ? (
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Remove ${label} from the strip`}
          className="-ml-1 flex size-5 items-center justify-center self-center rounded-sm text-dim hover:bg-secondary hover:text-foreground"
        >
          <X className="size-3" aria-hidden />
        </button>
      ) : null}
    </div>
  );
}

function AddIndex({ shown, onAdd, full }: Readonly<{ shown: string[]; onAdd: (name: string) => void; full: boolean }>) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const options = ALLOWED_INDICES.filter(
    (name) => !shown.includes(name) && `${name} ${indexLabel(name)}`.toLowerCase().includes(text.trim().toLowerCase()),
  );
  return (
    <Popover.Root
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setText("");
      }}
    >
      <Popover.Trigger asChild>
        <button
          type="button"
          aria-label="Add index to the strip"
          className="flex h-[26px] shrink-0 items-center gap-1 rounded-md border border-dashed max-sm:hidden px-2.5 text-[13px] text-muted-foreground hover:bg-secondary hover:text-foreground"
        >
          <Plus className="size-3.5" aria-hidden />
          Index
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="start" sideOffset={6} className="z-50 w-60 rounded-md border bg-popover p-2 text-popover-foreground shadow-md">
          <label htmlFor="strip-index-search" className="sr-only">
            Search indices
          </label>
          <input
            id="strip-index-search"
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="Search indices"
            className="mb-1.5 h-8 w-full rounded-md border bg-transparent px-2 text-[13px]"
          />
          {full ? (
            <p className="px-1 py-2 text-xs text-muted-foreground">The strip is full. Remove one first.</p>
          ) : options.length === 0 ? (
            <p className="px-1 py-2 text-xs text-muted-foreground">No other index matches.</p>
          ) : (
            <ul>
              {options.map((name) => (
                <li key={name}>
                  <button
                    type="button"
                    onClick={() => {
                      onAdd(name);
                      setOpen(false);
                    }}
                    className="flex w-full items-center justify-between rounded-sm px-2 py-1.5 text-left text-[13px] hover:bg-secondary"
                  >
                    {indexLabel(name)}
                    <span className="text-xs text-dim">session only</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

const MAX_TILES = 8;

/** NIFTY 50, BANK NIFTY and INDIA VIX on every page, plus any index pinned for this session. */
export function IndexStrip() {
  const { extras, add, remove } = usePinnedIndices();
  const names = [...STRIP_DEFAULTS, ...extras];
  const indices = useIndices(names);
  const byName = new Map((indices.data ?? []).map((quote) => [quote.symbol, quote]));
  const stale = indices.stale || indices.error != null;

  return (
    <div className="flex min-w-0 items-center gap-3" role="group" aria-label="Index prices">
      <div className="flex min-w-0 items-center gap-3 overflow-x-auto min-[1600px]:gap-5 py-1 [scrollbar-width:none]">
      {indices.data === undefined ? (
        indices.isLoading ? (
          STRIP_DEFAULTS.map((name) => <Skeleton key={name} className="h-5 w-32 shrink-0" />)
        ) : (
          <span className="flex items-center gap-2 text-[13px] whitespace-nowrap text-muted-foreground">
            Index prices are not available.
            <button type="button" onClick={indices.refetch} className="rounded-md border px-2 py-0.5 font-medium text-foreground hover:bg-secondary">
              Retry
            </button>
          </span>
        )
      ) : (
        names.map((name, i) => {
          const quote = byName.get(name);
          return quote ? (
            <Tile key={name} quote={quote} stale={stale} className={i > 0 ? "max-sm:hidden" : undefined} onRemove={extras.includes(name) ? () => remove(name) : undefined} />
          ) : null;
        })
      )}
      </div>
      <AddIndex shown={names} onAdd={add} full={names.length >= MAX_TILES} />
    </div>
  );
}
