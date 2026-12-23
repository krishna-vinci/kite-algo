"use client";

import { useRouter, useSearchParams } from "next/navigation";

import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { AnalysisLibrary } from "@/features/assistant/components/analysis-library";

export default function ScreenersPage() {
  const router = useRouter();
  const params = useSearchParams();

  const assistant = useAssistant();
  if (assistant?.phase === "loading") return <p>Checking screeners…</p>;
  if (!assistant?.status?.watches) return <p>Assistant screeners are unavailable.</p>;
  return <AnalysisLibrary draft={params.get("draft")} onDraftClose={() => router.replace("/alerts/screeners")} />;
}
