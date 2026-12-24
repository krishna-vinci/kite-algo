import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import SettingsPage from "@/app/(app)/settings/page";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

const replaceMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: replaceMock }),
  useSearchParams: () => new URLSearchParams(window.location.search),
  usePathname: () => "/settings",
}));

vi.mock("@/components/workspace/workspace-provider", () => ({
  useOptionalWorkspace: () => ({
    environments: [
      {
        id: "env-live",
        mode: "live",
        account_scope: "kite:LIVE-USER",
        display_name: "Live Primary",
        broker_user_id: "LIVE-USER",
        paper_account_key: null,
        environment_epoch: 1,
        metadata: {},
      },
      {
        id: "env-paper",
        mode: "paper",
        account_scope: "kite:paper-a",
        display_name: "Paper Alpha",
        broker_user_id: null,
        paper_account_key: "kite:paper-a",
        environment_epoch: 2,
        metadata: {},
      },
    ],
    environmentsLoading: false,
    environmentsError: null,
    selectedMode: "paper",
    selectedEnvironmentId: "env-paper",
    selectedEnvironment: {
      id: "env-paper",
      mode: "paper",
      account_scope: "kite:paper-a",
      display_name: "Paper Alpha",
      broker_user_id: null,
      paper_account_key: "kite:paper-a",
      environment_epoch: 2,
      metadata: {},
    },
  }),
}));

describe("Settings", () => {
  function open(search: string) {
    window.history.replaceState({}, "", `/settings${search}`);
    renderWithQueryClient(<SettingsPage />);
  }

  it("opens on real money, where the Safety page links to", () => {
    open("");
    expect(screen.getByRole("tab", { name: "Real money" })).toHaveAttribute("aria-selected", "true");
    open("?tab=live-trading");
    expect(screen.getAllByRole("tabpanel", { name: "Real money" })).toHaveLength(2);
  });

  it("puts the chosen tab in the address", async () => {
    open("");
    await userEvent.setup().click(screen.getByRole("tab", { name: "Login" }));
    expect(replaceMock).toHaveBeenCalledWith("/settings?tab=connection", { scroll: false });
  });

  it("shows the accounts", () => {
    open("?tab=workspace");
    expect(screen.getAllByText(/Paper Alpha/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/Live Primary/i).length).toBeGreaterThanOrEqual(1);
  });
});
