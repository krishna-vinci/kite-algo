"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { AlertCircleIcon } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import { AdvancedDefinitionEditor } from "@/features/alerts/components/advanced-definition-editor";
import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { AlertsScopeGate } from "@/features/alerts/components/alerts-scope-gate";
import { ScanForm } from "@/features/alerts/components/scan-form";
import { useAlertsWorkflow } from "@/features/alerts/hooks/use-alerts-queries";
import { alertsErrorMessage, isNotFound } from "@/features/alerts/lib/errors";
import { documentToScan } from "@/features/alerts/lib/scan";

/** Changes a saved scan in the form, or as text when the form cannot show all of it. */
export default function EditScreenerPage() {
  const params = useParams<{ workflowId: string }>();
  const workflowId = typeof params?.workflowId === "string" ? params.workflowId : "";

  if (!workflowId) return <Skeleton className="h-96 w-full rounded-xl" />;

  return (
    <AlertsScopeGate>
      {(scope) => <EditScreenerContent workflowId={workflowId} scope={scope} />}
    </AlertsScopeGate>
  );
}

function EditScreenerContent({
  workflowId,
  scope,
}: Readonly<{ workflowId: string; scope: string | null }>) {
  const searchParams = useSearchParams();
  const workflowQuery = useAlertsWorkflow(workflowId, scope);
  const forceAdvanced = searchParams?.get("advanced") === "1";

  if (workflowQuery.isLoading) return <Skeleton className="h-96 w-full rounded-xl" />;

  const workflow = workflowQuery.data;
  if (!workflow) {
    const notFound = !workflowQuery.error || isNotFound(workflowQuery.error);
    return (
      <Alert variant="destructive">
        <AlertCircleIcon />
        <AlertTitle>{notFound ? "Screener not found" : "Could not load this screener"}</AlertTitle>
        <AlertDescription>
          {notFound
            ? "This screener was not found for this account."
            : alertsErrorMessage(workflowQuery.error, "The request failed.")}
        </AlertDescription>
      </Alert>
    );
  }

  const conversion = documentToScan(workflow.document);
  const expectedRevision =
    workflow.latest_revision?.revision ?? workflow.active_revision?.revision ?? 1;

  if (!conversion.ok || forceAdvanced) {
    return (
      <div className="flex flex-col gap-3">
        <AlertsPageHeader
          backHref={`/alerts/screeners/${workflowId}`}
          trail={[
            { label: "Alerts", href: "/alerts" },
            { label: "Screeners", href: "/alerts/screeners" },
            { label: workflow.name, href: `/alerts/screeners/${workflowId}` },
            { label: "Edit" },
          ]}
        />
        <AdvancedDefinitionEditor
          workflowId={workflowId}
          scope={scope}
          name={workflow.name}
          expectedRevision={expectedRevision}
          initialYaml={workflow.yaml ?? null}
          initialDocument={workflow.document}
          reason={conversion.ok ? undefined : conversion.reason}
        />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <ScanForm scope={scope} initial={conversion.draft} editing={{ workflowId, revision: expectedRevision, name: workflow.name }} />
      <Link href={`/alerts/screeners/${workflowId}/edit?advanced=1`} className="w-fit text-xs text-muted-foreground underline">
        Edit as text instead
      </Link>
    </div>
  );
}
