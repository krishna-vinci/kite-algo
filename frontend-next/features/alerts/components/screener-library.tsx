"use client";

import { useRouter, useSearchParams } from "next/navigation";

import { AlertsPageHeader } from "@/features/alerts/components/alerts-page-header";
import { ClassicScreeners } from "@/features/alerts/components/alerts-list-page";
import { AnalysisLibrary, type LibrarySection } from "@/features/assistant/components/analysis-library";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { AssistantWorkflows } from "@/features/assistant/components/workflows";

/**
 * The one Screeners page. Classic screeners belong to an account and work without
 * the assistant. The other parts need it. Changing views only changes the address.
 */
export function ScreenerLibrary() {
  const router = useRouter();
  const params = useSearchParams();
  const assistant = useAssistant();
  const view = params.get("view");

  const replace = (key: string, value: string | null) => {
    const next = new URLSearchParams(params.toString());
    if (value) next.set(key, value);
    else next.delete(key);
    const query = next.toString();
    router.replace(query ? `/alerts/screeners?${query}` : "/alerts/screeners");
  };

  if (assistant?.phase === "loading") return <p>Checking screeners…</p>;

  if (!assistant?.status?.watches) {
    const asked = view === "rankings" || params.has("draft") || params.has("workflow");
    return (
      <div className="flex min-w-0 flex-col gap-3 pb-8">
        <AlertsPageHeader backHref="/alerts" trail={[{ label: "Alerts", href: "/alerts" }, { label: "Screeners" }]} />
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Screeners</h1>
          <p className="text-[13px] text-muted-foreground">Screeners never place orders.</p>
        </div>
        {asked || assistant?.phase === "offline" ? (
          <p role="status" className="text-[13px] text-muted-foreground">Assistant screeners are unavailable. Classic screeners are below.</p>
        ) : null}
        <ClassicScreeners />
      </div>
    );
  }

  const section: LibrarySection | null = view === "rankings" || view === "classic" ? view : null;
  return (
    <AnalysisLibrary
      draft={params.get("draft")}
      onDraftClose={() => replace("draft", null)}
      section={section}
      onSection={(next) => replace("view", next)}
    >
      {section === "classic" ? <ClassicScreeners /> : null}
      {section === "rankings" ? <AssistantWorkflows section="rankings" /> : null}
    </AnalysisLibrary>
  );
}
