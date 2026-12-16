"use client";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { barTone, levelText, liveValueText, ruleFill, ruleTag } from "@/features/strategies/lib/rules";
import type { ExitRuleView } from "@/lib/owner/strategies-v2";
import { cn } from "@/lib/utils";

const FILL = {
  red: "bg-loss",
  warn: "bg-warn",
  good: "bg-gain",
  blue: "bg-blue",
} as const;

function Rule({ rule }: Readonly<{ rule: ExitRuleView }>) {
  const tone = barTone(rule);
  const fill = Math.max(ruleFill(rule), 2);
  const tag = ruleTag(rule);
  return (
    <li className="border-b py-2.5 last:border-b-0">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="font-medium">
          {rule.label}
          {tag ? <span className="ml-2 rounded-[3px] bg-secondary px-1.5 text-[11px] font-medium text-muted-foreground">{tag}</span> : null}
        </span>
        <span className="text-[13px] font-semibold tabular-nums">{rule.distance_text ?? "No live value"}</span>
      </div>
      <div className="mt-0.5 flex flex-wrap justify-between gap-x-3 text-[13px] text-muted-foreground tabular-nums">
        <span>{levelText(rule)}</span>
        <span>{liveValueText(rule)}</span>
      </div>
      <div
        role="img"
        aria-label={`${rule.label}: ${rule.distance_text ?? "no live value"}`}
        className="mt-1.5 h-1.5 overflow-hidden rounded-[3px] bg-secondary"
      >
        <i className={cn("block h-full rounded-[3px] motion-safe:transition-[width] motion-safe:duration-300", FILL[tone])} style={{ width: `${fill.toFixed(0)}%` }} />
      </div>
    </li>
  );
}

/** Every exit rule with its level, the live value and the distance. The trade closes when the first one fires. */
export function ExitRulesCard({
  rules,
  loading,
  error,
  onEdit,
  onRetry,
}: Readonly<{
  rules: ExitRuleView[] | undefined;
  loading: boolean;
  error: boolean;
  onEdit?: () => void;
  onRetry?: () => void;
}>) {
  return (
    <section aria-label="Exit rules" className="min-w-0 px-4 py-3.5">
      <header className="mb-1 flex min-h-8 flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="text-[15px] font-semibold">Exit rules</h2>
        <span className="text-[13px] text-dim">It closes when the first one fires</span>
        <span className="flex-1" />
        {onEdit ? (
          <Button size="sm" variant="outline" onClick={onEdit}>
            Edit exits
          </Button>
        ) : null}
      </header>
      {loading ? (
        <div aria-busy="true" aria-label="Loading" className="space-y-3 py-2">
          {[0, 1, 2].map((index) => (
            <Skeleton key={index} className="h-10" />
          ))}
        </div>
      ) : error || !rules ? (
        <div role="alert" className="py-3">
          <p>
            <span className="font-medium text-loss">Could not load the exit rules.</span>{" "}
            <span className="text-muted-foreground">Nothing was changed.</span>
          </p>
          {onRetry ? (
            <Button size="sm" variant="outline" className="mt-2" onClick={onRetry}>
              Try again
            </Button>
          ) : null}
        </div>
      ) : rules.length === 0 ? (
        <p className="py-3 text-muted-foreground">No exit rules are set for this trade. Edit exits to add some.</p>
      ) : (
        <>
          <ul>
            {rules.map((rule) => (
              <Rule key={rule.rule} rule={rule} />
            ))}
          </ul>
          <p className="mt-2 text-xs text-dim">Bars fill as a rule gets closer to firing.</p>
        </>
      )}
    </section>
  );
}
