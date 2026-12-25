import { cn } from "@/lib/utils";
import type { ReactNode } from "react";

type StatusTone = "positive" | "warning" | "danger" | "neutral";

type StatusBadgeProps = Readonly<{
  tone?: StatusTone;
  children: ReactNode;
}>;

const toneClasses: Record<StatusTone, string> = {
  positive: "border-gain/30 bg-gain/10 text-gain",
  warning: "border-warn/30 bg-warn-soft text-warn",
  danger: "border-loss/30 bg-loss/10 text-loss",
  neutral: "border-border/70 bg-background/60 text-muted-foreground",
};

export function StatusBadge({ tone = "neutral", children }: StatusBadgeProps) {
  return (
    <span className={cn("inline-flex items-center rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap first-letter:uppercase", toneClasses[tone])}>
      {children}
    </span>
  );
}
