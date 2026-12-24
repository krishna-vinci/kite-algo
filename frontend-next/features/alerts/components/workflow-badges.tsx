import { Badge } from "@/components/ui/badge";
import { StatusBadge } from "@/components/operator/status-badge";
import {
  LIFECYCLE_TONE,
  deriveFreshness,
  deriveLifecycle,
} from "@/features/alerts/lib/status";
import type { AlertsFreshness, AlertsWorkflowSummary } from "@/features/alerts/types";

export function LifecycleBadge({ workflow }: Readonly<{ workflow: AlertsWorkflowSummary }>) {
  const lifecycle = deriveLifecycle(workflow);
  return <StatusBadge tone={LIFECYCLE_TONE[lifecycle]}>{lifecycle}</StatusBadge>;
}

/**
 * Freshness is rendered as its own badge next to lifecycle, never merged with
 * it: "active" and "receiving fresh data" are different questions, and an
 * active-but-silent alert must be visibly distinguishable from a working one.
 */
export function FreshnessBadge({ freshness }: Readonly<{ freshness: AlertsFreshness }>) {
  const view = deriveFreshness(freshness);
  return <StatusBadge tone={view.tone}>{view.label}</StatusBadge>;
}

export function KindBadge({ kind }: Readonly<{ kind: AlertsWorkflowSummary["kind"] }>) {
  return (
    <Badge variant={kind === "screener" ? "secondary" : "outline"}>
      {kind === "screener" ? "screener" : "alert"}
    </Badge>
  );
}
