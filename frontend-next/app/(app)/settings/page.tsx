"use client";

import { AlgoWorkerAccessPanel } from "@/components/settings/algo-worker-access-panel";
import { IndexBaselinesPanel } from "@/components/settings/index-baselines-panel";
import { KiteConnectionPanel } from "@/components/settings/kite-connection-panel";
import { LiveTradingPanel } from "@/components/settings/live-trading-panel";
import { OptionsDataPanel } from "@/components/settings/options-data-panel";
import { WorkspaceContextPanel } from "@/components/settings/workspace-context-panel";
import { PageHeader } from "@/components/shared/page";
import { UrlTabs } from "@/components/shared/url-tabs";

export default function SettingsPage() {
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Settings" />
      <UrlTabs
        label="Settings"
        tabs={[
          { value: "live-trading", label: "Real money", content: <LiveTradingPanel /> },
          { value: "connection", label: "Login", content: <KiteConnectionPanel /> },
          { value: "options-data", label: "Options data", content: <OptionsDataPanel /> },
          { value: "reference-data", label: "Index lists", content: <IndexBaselinesPanel /> },
          { value: "worker-access", label: "Outside programs", content: <AlgoWorkerAccessPanel /> },
          { value: "workspace", label: "Accounts", content: <WorkspaceContextPanel /> },
        ]}
      />
    </div>
  );
}
