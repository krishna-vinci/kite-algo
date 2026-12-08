import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

/** The top of every page: one title, at most one sentence, the main actions. */
export function PageHeader({
  title,
  description,
  badge,
  actions,
}: Readonly<{ title: ReactNode; description?: ReactNode; badge?: ReactNode; actions?: ReactNode }>) {
  return (
    <header className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
      <div className="min-w-0 max-w-2xl">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h1 className="text-xl font-semibold tracking-tight text-balance break-words">{title}</h1>
          {badge}
        </div>
        {description ? <p className="mt-1 text-muted-foreground">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function Section({
  title,
  note,
  action,
  className,
  children,
}: Readonly<{ title: string; note?: ReactNode; action?: ReactNode; className?: string; children: ReactNode }>) {
  return (
    <section aria-label={title} className={cn("min-w-0", className)}>
      <div className="mb-2 flex min-h-8 flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <h2 className="text-base font-semibold">
          {title}
          {note ? <span className="ml-2 text-sm font-normal text-muted-foreground">{note}</span> : null}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}

/** The one container used for lists and tables. Never nested. */
export function Surface({ className, children }: Readonly<{ className?: string; children: ReactNode }>) {
  return <div className={cn("overflow-hidden rounded-lg border bg-card", className)}>{children}</div>;
}

export function Empty({
  title,
  children,
  action,
}: Readonly<{ title: string; children?: ReactNode; action?: ReactNode }>) {
  return (
    <div className="px-4 py-8 text-center">
      <p className="font-medium">{title}</p>
      {children ? <p className="mx-auto mt-1 max-w-md text-muted-foreground">{children}</p> : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function LoadError({
  what,
  onRetry,
}: Readonly<{ what: string; onRetry?: () => void }>) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-3 px-4 py-4">
      <p>
        <span className="font-medium text-loss">Could not load {what}.</span>{" "}
        <span className="text-muted-foreground">Nothing was changed.</span>
      </p>
      {onRetry ? (
        <Button size="sm" variant="outline" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  );
}

export function LoadingRows({ rows = 3, className }: Readonly<{ rows?: number; className?: string }>) {
  return (
    <div aria-busy="true" aria-label="Loading" className="divide-y">
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className={cn("px-4 py-3.5", className)}>
          <Skeleton className="h-4 w-2/5" />
          <Skeleton className="mt-2 h-3.5 w-3/5" />
        </div>
      ))}
    </div>
  );
}

/** A short row of figures, separated by space and rules rather than boxes. */
export function Figures({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-4 border-y py-4 lg:grid-cols-4 lg:divide-x lg:[&>*:not(:first-child)]:pl-6">
      {children}
    </dl>
  );
}

export function Figure({
  label,
  value,
  note,
  tone,
  loading,
}: Readonly<{ label: string; value: ReactNode; note?: ReactNode; tone?: string; loading?: boolean }>) {
  return (
    <div className="min-w-0">
      <dt className="text-muted-foreground">{label}</dt>
      <dd>
        {loading ? (
          <Skeleton className="mt-1 h-7 w-24" />
        ) : (
          <span className={cn("block text-lg font-semibold tracking-tight", tone)}>{value}</span>
        )}
        {note ? <span className="block truncate text-sm text-muted-foreground">{note}</span> : null}
      </dd>
    </div>
  );
}
