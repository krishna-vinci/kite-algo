"use client";

/** Saved scans over a stock list: what each looks for, when it last ran, and its switch. */

import Link from "next/link";
import { PlusIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ScopeSelect } from "@/features/alerts/components/scope-select";
import { WatchingList } from "@/features/alerts/components/watching-list";
import { useAlertsScope, useAlertsWorkflows } from "@/features/alerts/hooks/use-alerts-queries";
import { AlertsMarketStreamProvider } from "@/features/alerts/hooks/use-market-stream";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import { screenerLinks } from "@/features/alerts/lib/screener-links";

export function MarketScans() {
  const { scope, scopes, setScope, isLoading, isError, error } = useAlertsScope();
  const [archived, setArchived] = useState(false);
  const query = useAlertsWorkflows(scope, archived);
  const { scopeQuery } = screenerLinks(scope);
  const scans = (query.data?.workflows ?? []).filter((workflow) => workflow.kind === "screener");
  const problem = isError ? error : query.data ? null : query.error;

  return (
    <section aria-label="Market scans" className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">Check a stock list against your rules and keep the ranked result.</p>
        <div className="flex flex-wrap items-center gap-2">
          {scopes.length > 1 ? <ScopeSelect scopes={scopes} value={scope} onChange={setScope} disabled={isLoading} /> : null}
          <Button asChild size="sm" variant="ghost"><Link href="/alerts/universes">Stock lists</Link></Button>
          <Button asChild size="sm">
            <Link href={`/alerts/screeners/new${scopeQuery}`}><PlusIcon className="size-4" aria-hidden />New scan</Link>
          </Button>
        </div>
      </div>
      {isLoading || query.isLoading ? <Skeleton className="h-32 w-full rounded-lg" /> : null}
      {problem ? (
        <div role="alert" className="flex flex-col items-start gap-2 py-4">
          <p className="font-medium">Could not load market scans</p>
          <p className="text-sm text-muted-foreground">{alertsErrorMessage(problem, "Unknown error")}</p>
          <Button size="sm" variant="outline" onClick={() => void query.refetch()}>Try again</Button>
        </div>
      ) : null}
      {query.data ? (
        <>
          {query.error ? <p role="status" className="text-sm text-warn">This list could not be refreshed. It may be out of date.</p> : null}
          {scans.length ? (
            <AlertsMarketStreamProvider scope={scope}>
              <WatchingList workflows={scans} scope={scope} scopeQuery={scopeQuery} />
            </AlertsMarketStreamProvider>
          ) : (
            <p className="border-t py-8 text-center text-sm text-muted-foreground">No market scans yet.</p>
          )}
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input type="checkbox" checked={archived} onChange={(event) => setArchived(event.target.checked)} />
            Show archived scans
          </label>
        </>
      ) : null}
    </section>
  );
}
