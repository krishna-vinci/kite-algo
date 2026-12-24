import type { ReactNode } from "react";

import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

const COLUMNS = {
  five: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-5",
  four: "grid-cols-2 lg:grid-cols-4",
} as const;

/** A row of figures separated by hairlines. Cells are `bg-card`; the grid's own colour shows between them. */
export function StatGrid({
  columns = "four",
  label,
  className,
  children,
}: Readonly<{ columns?: keyof typeof COLUMNS; label: string; className?: string; children: ReactNode }>) {
  return (
    <dl aria-label={label} className={cn("grid gap-px overflow-hidden rounded-lg border bg-border", COLUMNS[columns], className)}>
      {children}
    </dl>
  );
}

export function Stat({
  label,
  children,
  note,
  loading,
  className,
}: Readonly<{ label: string; children: ReactNode; note?: ReactNode; loading?: boolean; className?: string }>) {
  return (
    <div className={cn("min-w-0 bg-card px-4 py-3", className)}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd>
        {loading ? (
          <Skeleton className="mt-1 h-6 w-24" />
        ) : (
          <span className="flex flex-wrap items-center gap-x-2 text-xl font-semibold tracking-tight tabular-nums">{children}</span>
        )}
        {note ? <span className="block text-xs text-dim">{note}</span> : null}
      </dd>
    </div>
  );
}
