"use client";

import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { PageHeader } from "@/components/shared/page";
import { Input } from "@/components/ui/input";
import { useWorkspace } from "@/components/workspace/workspace-provider";
import { ComparisonTable } from "@/features/journal/components/comparison-table";
import { Segmented } from "@/features/journal/components/performance-view";
import { useStrategiesAnalytics } from "@/features/journal/hooks/use-journal-v3";
import { rangeForPeriod } from "@/features/journal/lib/ranges";
import type { AnalyticsGroup, JournalEnvironment } from "@/lib/journal/v3";
import { useNow } from "@/lib/owner/queries";

type StrategyType = "all" | "options" | "code";

export default function JournalAnalyticsPage() {
  const search = useSearchParams();
  const { selectedMode } = useWorkspace();
  const now = useNow();
  const [mode, setMode] = useState<JournalEnvironment | null>(null);
  const [kind, setKind] = useState<StrategyType>("all");
  const [group, setGroup] = useState<AnalyticsGroup>("idea");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");

  const environment = mode ?? ((search?.get("mode") ?? selectedMode) === "paper" ? "paper" : "live");
  const defaults = rangeForPeriod(search?.get("period"), now);
  const from = start || defaults.from;
  const to = end || defaults.to;
  const valid = from <= to;
  const query = useStrategiesAnalytics({ environment, group, from, to }, valid);

  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="Strategy comparison" description="Closed trades after charges" />
      <div className="flex flex-wrap items-end gap-3">
        <Segmented label="Money" value={environment} options={[
          { value: "live", label: "Real money" }, { value: "paper", label: "Practice" },
        ]} onChange={setMode} />
        <Segmented label="Kind" value={kind} options={[
          { value: "all", label: "All kinds" }, { value: "options", label: "Options trade" }, { value: "code", label: "Code" },
        ]} onChange={setKind} />
        <Segmented label="Group by" value={group} options={[
          { value: "idea", label: "Strategies" }, { value: "template", label: "Options templates" }, { value: "strategy", label: "Each setup" },
        ]} onChange={setGroup} />
        <label className="text-xs text-muted-foreground">
          From
          <Input type="date" value={from} max={to} onChange={(event) => setStart(event.target.value)} />
        </label>
        <label className="text-xs text-muted-foreground">
          To
          <Input type="date" value={to} min={from} onChange={(event) => setEnd(event.target.value)} />
        </label>
      </div>
      {valid ? <ComparisonTable query={query} kind={kind} environment={environment} from={from} to={to} /> : (
        <p role="alert" className="text-sm text-loss">Choose an end date on or after the start date.</p>
      )}
    </div>
  );
}
