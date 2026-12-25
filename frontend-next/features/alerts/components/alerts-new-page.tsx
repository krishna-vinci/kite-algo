"use client";

/** New alert: the same form as editing, optionally filled in by a link. */

import { useSearchParams } from "next/navigation";

import { Skeleton } from "@/components/ui/skeleton";
import { UnifiedAlertEditor } from "@/features/alerts/components/unified-alert-editor";
import { useAlertsScope } from "@/features/alerts/hooks/use-alerts-queries";
import { AlertsMarketStreamProvider } from "@/features/alerts/hooks/use-market-stream";
import { alertSeedFromParam, applyAlertSeed, emptyDraft } from "@/features/alerts/lib/authoring";
import { applyFrequency } from "@/features/alerts/lib/plain-language";

/**
 * A new alert starts on the common case: the live price crossing a level. The
 * side and the level are left empty, so the form asks for them instead of
 * accepting a rule nobody chose.
 */
function newAlertDraft() {
  const base = emptyDraft();
  return {
    ...base,
    clock: "ltp",
    // The calm default for a first alert: tell me once, then stay quiet.
    alert: applyFrequency(base.alert, "once"),
    conditions: [
      {
        left: { kind: "field" as const, name: "ltp" },
        op: "",
        right: { kind: "constant" as const, value: Number.NaN },
      },
    ],
  };
}

export function AlertsNewPage() {
  const { scope, isLoading } = useAlertsScope();
  // A link may fill in one simple rule. It is reviewed and saved here like any other.
  const param = useSearchParams()?.get("draft") ?? null;
  const seed = alertSeedFromParam(param);

  if (isLoading) {
    return <Skeleton className="h-96 w-full rounded-xl" />;
  }

  return (
    <AlertsMarketStreamProvider scope={scope}>
      {param && !seed ? (
        <p role="alert" className="mb-4 text-sm text-warn">
          The suggested alert could not be read. Enter the rule below.
        </p>
      ) : null}
      <UnifiedAlertEditor
        key={param ?? ""}
        scope={scope}
        mode={{ kind: "create" }}
        initialDraft={seed ? applyAlertSeed(newAlertDraft(), seed) : newAlertDraft()}
      />
    </AlertsMarketStreamProvider>
  );
}
