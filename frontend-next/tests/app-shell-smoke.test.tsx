import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AppShell } from "@/components/app-shell";
import { fetchTradingReadiness } from "@/lib/platform/api";
import { navigation } from "@/lib/navigation";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/platform/api", () => ({
  fetchPlatformStatus: vi.fn().mockResolvedValue({
    mode: "live",
    broker: { state: "connected", detail: null },
    market_data: { state: "ok", last_tick_age_s: 1 },
    strategy_runner: { state: "ok", last_seen_age_s: 1 },
    live: { enabled: true, lanes_open: ["cnc"] },
  }),
  fetchTradingReadiness: vi.fn().mockResolvedValue({ entry_open: false, checks: {} }),
  fetchKillSwitch: vi.fn().mockResolvedValue(null),
}));
vi.mock("@/features/market/api", () => ({
  fetchIndices: vi.fn().mockResolvedValue({ data: [], as_of: "2026-12-14T04:00:00Z", source: "kite", stale: false, warnings: [] }),
}));
vi.mock("@/lib/hosted-strategies/api", () => ({
  fetchPendingApprovals: vi.fn().mockResolvedValue({ count: 2, items: [] }),
}));

function renderShell(activeHref: string) {
  renderWithQueryClient(
    <AppShell navigation={navigation} activeHref={activeHref}>
      <h1>Page</h1>
    </AppShell>,
  );
  const [desktop, phone] = screen.getAllByRole("navigation", { name: "Primary" });
  return { desktop, phone };
}

describe("AppShell", () => {
  it("names every page in the menu and marks the open one", async () => {
    const { desktop } = renderShell("/strategies/s-1");
    for (const item of navigation) {
      expect(within(desktop).getByRole("link", { name: new RegExp(`^${item.label}`) })).toHaveAttribute("href", item.href);
    }
    expect(within(desktop).getByRole("link", { name: /^Strategies/ })).toHaveAttribute("aria-current", "page");
    expect(within(desktop).getByRole("link", { name: "Market" })).not.toHaveAttribute("aria-current");
    expect((await screen.findAllByLabelText("2 approvals waiting")).length).toBeGreaterThan(0);
  });

  it("marks Screeners, not Alerts, on a screener page", () => {
    const { desktop } = renderShell("/alerts/screeners/s-1");
    expect(within(desktop).getByRole("link", { name: "Screeners" })).toHaveAttribute("aria-current", "page");
    expect(within(desktop).getByRole("link", { name: "Alerts" })).not.toHaveAttribute("aria-current");
  });

  it("keeps Safety two taps away on a phone", async () => {
    const { phone } = renderShell("/dashboard");
    await userEvent.setup().click(within(phone).getByRole("button", { name: "More" }));
    expect(await screen.findByRole("link", { name: "Safety" })).toHaveAttribute("href", "/safety");
  });

  it("keeps the Safety link when entry status is unknown", async () => {
    vi.mocked(fetchTradingReadiness).mockRejectedValueOnce(new Error("offline"));
    renderShell("/dashboard");
    expect((await screen.findByText("Status unknown")).closest("a")).toHaveAttribute("href", "/safety");
    expect(screen.queryByText("Ready")).not.toBeInTheDocument();
  });

  it("says when entries are blocked and what trades with real money", async () => {
    renderShell("/dashboard");
    const state = await screen.findByText("Entries blocked");
    // The words stay visible on a phone when entries are blocked, and link to Safety.
    expect(state).not.toHaveClass("max-sm:sr-only");
    expect(state.closest("a")).toHaveAttribute("href", "/safety");
    expect(state.closest("a")).toHaveAccessibleName(/Real money allowed for delivery, account-wide.*Entries blocked/);
  });
});
