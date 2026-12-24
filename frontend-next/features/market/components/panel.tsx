"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { Skeleton } from "@/components/ui/skeleton";
import { useNow } from "@/features/market/hooks/use-now";
import type { MarketResult } from "@/features/market/hooks/use-market-queries";
import { ageLabel } from "@/features/market/lib/format";
import { marketErrorText } from "@/features/market/lib/errors";
import { cn } from "@/lib/utils";

const SOURCE_NAMES = { kite: "Kite", yfinance: "Yahoo Finance", biquote: "Calendar feed", zerodha: "Zerodha", derived: "Kite" } as const;

type PanelProps = Readonly<{
  title: string;
  label?: string;
  /** Controls beside the title. */
  actions?: ReactNode;
  /** The result this panel shows; adds the age and source line. */
  result?: MarketResult<unknown>;
  /** Show the age only after this many seconds (live panels stay quiet while fresh). */
  quietBelowS?: number;
  className?: string;
  children: ReactNode;
}>;

/** One section of the page: a title row, a quiet freshness line, content. Separated by hairlines, not cards. */
export function Panel({ title, label, actions, result, quietBelowS = 20, className, children }: PanelProps) {
  return (
    <section aria-label={label ?? title} className={cn("flex min-h-0 min-w-0 flex-1 flex-col gap-2.5 px-4 py-3.5", className)}>
      <header className="flex min-h-7 shrink-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="text-[15px] font-semibold">{title}</h2>
        {actions}
        {result ? <Freshness result={result} quietBelowS={quietBelowS} className="ml-auto" /> : null}
      </header>
      {children}
    </section>
  );
}

/** "42 s old", "as of 15:30", a refresh failure. Silent while the value is fresh. */
export function Freshness({
  result,
  quietBelowS = 20,
  className,
}: Readonly<{ result: MarketResult<unknown>; quietBelowS?: number; className?: string }>) {
  const now = useNow();
  if (result.data === undefined) return null;
  const refreshFailed = result.error != null;
  const age = now ? ageLabel(result.asOf, now, result.stale || refreshFailed ? 0 : quietBelowS) : "";
  const source = result.source ? SOURCE_NAMES[result.source] : "";
  const text = refreshFailed ? `Could not refresh, ${age || "showing the last value"}` : result.stale ? `Stale, ${age || "old value"}` : age;
  if (!text) return null;
  return (
    <span className={cn("text-xs text-muted-foreground", (result.stale || refreshFailed) && "text-warn", className)} title={source ? `Source: ${source}` : undefined}>
      {text}
    </span>
  );
}

/** Notes the backend attached (for example "Market closed: last traded prices"), kept small and quiet. */
export function Warnings({ warnings, limit = 2 }: Readonly<{ warnings: string[]; limit?: number }>) {
  if (warnings.length === 0) return null;
  return (
    <ul className="space-y-0.5 text-xs text-muted-foreground" title={warnings.join("\n")}>
      {warnings.slice(0, limit).map((warning) => (
        <li key={warning}>{warning}</li>
      ))}
    </ul>
  );
}

type BodyProps<T> = Readonly<{
  result: MarketResult<T>;
  skeleton: ReactNode;
  children: (data: T) => ReactNode;
  className?: string;
}>;

/**
 * Loading, source-down and stale handling in one place. A panel that has a value keeps showing it
 * (greyed when stale); one with no value says why, with a retry, and never takes the page down.
 */
export function Body<T>({ result, skeleton, children, className }: BodyProps<T>) {
  if (result.data === undefined) {
    if (result.isLoading) return <div className={className} aria-busy="true">{skeleton}</div>;
    return (
      <div className={cn("flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted-foreground", className)} role="status">
        <span>{marketErrorText(result.error)}</span>
        <button
          type="button"
          onClick={result.refetch}
          className="rounded-md border px-2.5 py-1 font-medium text-foreground hover:bg-secondary"
        >
          Retry
        </button>
      </div>
    );
  }
  const greyed = result.stale || result.error != null;
  return <div className={cn("min-h-0", greyed && "opacity-70", className)}>{children(result.data)}</div>;
}

export function SkeletonRows({ rows = 5, className }: Readonly<{ rows?: number; className?: string }>) {
  return (
    <div className={cn("space-y-2", className)}>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-4" style={{ width: `${88 - ((i * 13) % 40)}%` }} />
      ))}
    </div>
  );
}

export function SettingsLink({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <Link href="/settings" className="text-foreground underline underline-offset-4">
      {children}
    </Link>
  );
}
