"use client";

import { AdminPasswordPanel } from "@/components/settings/admin-password-panel";
import { AlgoWorkerAccessPanel } from "@/components/settings/algo-worker-access-panel";
import { IndexBaselinesPanel } from "@/components/settings/index-baselines-panel";
import { KiteConnectionPanel } from "@/components/settings/kite-connection-panel";
import { LiveTradingPanel } from "@/components/settings/live-trading-panel";
import { OptionsDataPanel } from "@/components/settings/options-data-panel";
import { WorkspaceContextPanel } from "@/components/settings/workspace-context-panel";
import { PageHeader } from "@/components/shared/page";
import { UrlTabs } from "@/components/shared/url-tabs";
import { Panel } from "@/components/operator/panel";
import { useAssistant } from "@/features/assistant/components/assistant-provider";
import { ModelNotice, ModelPicker } from "@/features/assistant/components/model-picker";

export default function SettingsPage() {
  const assistant = useAssistant();
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Settings" />
      <UrlTabs
        label="Settings"
        tabs={[
          { value: "live-trading", label: "Real money", content: <LiveTradingPanel /> },
          { value: "connection", label: "Login", content: <KiteConnectionPanel /> },
          { value: "password", label: "Password", content: <AdminPasswordPanel /> },
          { value: "options-data", label: "Options data", content: <OptionsDataPanel /> },
          { value: "reference-data", label: "Index lists", content: <IndexBaselinesPanel /> },
          { value: "worker-access", label: "Outside programs", content: <AlgoWorkerAccessPanel /> },
          { value: "workspace", label: "Accounts", content: <WorkspaceContextPanel /> },
          ...(assistant?.status?.enabled ? [{
            value: "models", label: "AI models", content: (
              <Panel title="Chat model">
                <ModelPicker />
                <ModelNotice />
                <p className="mt-2 text-sm text-muted-foreground">
                  Your choice applies to new questions in this browser. You can also switch from chat.
                  If the model is unavailable, you choose whether to retry or switch.
                </p>
                {assistant.status.jev ? (
                  <p className="mt-2 text-sm text-muted-foreground">Jev separately labels public news headlines.</p>
                ) : null}
              </Panel>
            ),
          }] : []),
        ]}
      />
    </div>
  );
}
