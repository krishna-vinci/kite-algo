"use client";

/** Alerts: what is being watched, and what has fired. */

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { PlusIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ScopeSelect } from "@/features/alerts/components/scope-select";
import { TriggeredList } from "@/features/alerts/components/triggered-list";
import { WatchingList } from "@/features/alerts/components/watching-list";
import { useAlertsScope, useAlertsWorkflows } from "@/features/alerts/hooks/use-alerts-queries";
import { AlertsMarketStreamProvider } from "@/features/alerts/hooks/use-market-stream";
import { alertsErrorMessage } from "@/features/alerts/lib/errors";
import { deriveLifecycle, type LifecycleState } from "@/features/alerts/lib/status";
import type { AlertsWorkflowSummary } from "@/features/alerts/types";
import { AssistantWatches } from "@/features/assistant/components/assistant-watches";

const SHOW: Array<{ value: string; label: string; states: LifecycleState[] }> = [
  { value: "running", label: "On and paused", states: ["active", "paused"] },
  { value: "paused", label: "Paused", states: ["paused"] },
  { value: "draft", label: "Drafts", states: ["draft"] },
  { value: "finished", label: "Finished", states: ["triggered", "expired"] },
  { value: "archived", label: "Archived", states: ["archived"] },
  { value: "all", label: "Everything", states: ["active", "paused", "draft", "triggered", "expired", "archived"] },
];

/** Links written for the old filter buttons keep working. */
function showFromUrl(filter: string | null): string {
  if (filter === "expired") return "finished";
  return SHOW.some(({ value }) => value === filter) ? filter! : "running";
}

const matches = (workflow: AlertsWorkflowSummary, needle: string) =>
  [workflow.name, workflow.instrument_summary, workflow.rule_text, ...workflow.instruments]
    .join(" ").toLowerCase().includes(needle);

export function AlertsPage() {
  const { scope } = useAlertsScope();
  return (
    <AlertsMarketStreamProvider scope={scope}>
      <AlertsPageInner />
    </AlertsMarketStreamProvider>
  );
}

function AlertsPageInner() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const { scope, scopes, setScope, isLoading, isError, error, fellBack } = useAlertsScope();
  const [tab, setTab] = useState(
    params?.get("tab") === "triggered" || params?.get("filter") === "triggered" ? "triggered" : "watching",
  );
  const [show, setShow] = useState(showFromUrl(params?.get("filter") ?? null));
  const [search, setSearch] = useState(params?.get("q") ?? "");
  // Old triggers can belong to archived rules, and "Everything" includes them.
  const query = useAlertsWorkflows(scope, true);
  const scopeQuery = scope && params?.get("scope") === scope ? `?scope=${encodeURIComponent(scope)}` : "";

  const openTab = (next: string) => {
    setTab(next);
    const search = new URLSearchParams(params?.toString() ?? "");
    search.delete("filter");
    if (next === "triggered") search.set("tab", next);
    else search.delete("tab");
    const text = search.toString();
    router.replace(text ? `${pathname}?${text}` : pathname, { scroll: false });
  };

  const workflows = query.data?.workflows ?? [];
  const inView = (value: string) => {
    const states = SHOW.find((option) => option.value === value)!.states;
    return workflows.filter((workflow) => states.includes(deriveLifecycle(workflow)));
  };
  const needle = search.trim().toLowerCase();
  const chosen = inView(show);
  const visible = needle ? chosen.filter((workflow) => matches(workflow, needle)) : chosen;
  const elsewhere = needle ? inView("all").filter((workflow) => matches(workflow, needle)).length - visible.length : 0;
  const running = inView("running").filter((workflow) => deriveLifecycle(workflow) === "active").length;
  const problem = isError ? error : query.data ? null : query.error;

  return (
    <div className="flex min-w-0 flex-col gap-6 pb-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Alerts</h1>
          <p className="mt-1 text-sm text-muted-foreground">Alerts send messages. They never place orders.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {scopes.length > 1 ? <ScopeSelect scopes={scopes} value={scope} onChange={setScope} disabled={isLoading} /> : null}
          <Button asChild variant="ghost" size="sm"><Link href="/alerts/operations">Delivery and health</Link></Button>
          <Button asChild size="sm">
            <Link href="/alerts/new"><PlusIcon className="size-4" aria-hidden />New alert</Link>
          </Button>
        </div>
      </div>
      {fellBack ? (
        <p role="status" className="text-sm text-warn">That account is not available. Showing your default account.</p>
      ) : null}

      <Tabs value={tab} onValueChange={openTab} className="gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <TabsList variant="line">
            <TabsTrigger value="watching">Watching{query.data ? ` ${running}` : ""}</TabsTrigger>
            <TabsTrigger value="triggered">Triggered</TabsTrigger>
          </TabsList>
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Input
              type="search" aria-label="Search alerts" placeholder="Search stock or name"
              className="w-52" value={search} onChange={(event) => setSearch(event.target.value)}
            />
            {tab === "watching" ? (
              <select
                aria-label="Show" value={show} onChange={(event) => setShow(event.target.value)}
                className="h-9 rounded-md border bg-background px-2 text-sm"
              >
                {SHOW.map(({ value, label }) => (
                  <option key={value} value={value}>{label}{query.data ? ` (${inView(value).length})` : ""}</option>
                ))}
              </select>
            ) : null}
          </div>
        </div>

        {isLoading || query.isLoading ? <Skeleton className="h-40 w-full rounded-lg" /> : null}
        {problem ? (
          <div role="alert" className="flex flex-col items-start gap-2 py-6">
            <p className="font-medium">Could not load alerts</p>
            <p className="text-sm text-muted-foreground">{alertsErrorMessage(problem, "Unknown error")}</p>
            <Button size="sm" variant="outline" onClick={() => void query.refetch()}>Try again</Button>
          </div>
        ) : null}
        {query.data && query.error ? (
          <p role="status" className="text-sm text-warn">This list could not be refreshed. It may be out of date.</p>
        ) : null}

        {query.data ? (
          <>
            <TabsContent value="watching">
              {visible.length ? (
                <WatchingList workflows={visible} scope={scope} scopeQuery={scopeQuery} />
              ) : (
                <div className="flex flex-col items-center gap-3 border-t py-10 text-center text-sm text-muted-foreground">
                  <p>
                    {needle ? `Nothing here matches “${search.trim()}”.`
                      : show === "running" ? "Nothing is being watched. Create an alert to be told when a price or indicator moves."
                      : "Nothing here."}
                  </p>
                  {!needle && show === "running" ? (
                    <Button asChild size="sm" variant="outline"><Link href="/alerts/new">New alert</Link></Button>
                  ) : null}
                </div>
              )}
              {elsewhere > 0 && show !== "all" ? (
                <Button variant="link" size="sm" className="px-0" onClick={() => setShow("all")}>
                  {elsewhere} more {elsewhere === 1 ? "match" : "matches"} in drafts, finished or archived
                </Button>
              ) : null}
            </TabsContent>
            <TabsContent value="triggered">
              <TriggeredList scope={scope} scopeQuery={scopeQuery} workflows={workflows} search={search} />
            </TabsContent>
          </>
        ) : null}
      </Tabs>
      <AssistantWatches />
    </div>
  );
}
