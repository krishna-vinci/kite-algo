import { cn } from "@/lib/utils";

/**
 * Real money or practice. Orange is used for real money and nothing else in the
 * app, so the two cannot be confused at a glance.
 */
export function ModeChip({ mode, className }: Readonly<{ mode: string; className?: string }>) {
  const live = mode === "live";
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap",
        live ? "border-live-border bg-live-soft text-live" : "border-border text-muted-foreground",
        className,
      )}
    >
      {live ? "Real money" : mode === "dry_run" ? "Test only" : "Practice"}
    </span>
  );
}
