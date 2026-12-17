import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ReactElement } from "react";
import { LiveTradingPanel } from "./live-trading-panel";

const apiMocks = vi.hoisted(() => ({
  fetchPlatformLiveSettings: vi.fn(),
  updatePlatformLiveSettings: vi.fn(),
  fetchPlatformStatus: vi.fn(),
}));

vi.mock("@/lib/platform/api", () => apiMocks);

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

function renderWithQueryClient(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const SETTINGS = {
  live_enabled: true,
  lanes: { cnc: true, mis: false, futures: false, options: false },
  lanes_source: "db",
  account_daily_loss_cap_inr: 5000,
  account: { scope: "kite:XJJ***", allowed: true },
  updated_at: "2026-09-20T10:00:00Z",
  updated_by: "owner",
};

describe("LiveTradingPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.fetchPlatformLiveSettings.mockResolvedValue(SETTINGS);
    apiMocks.updatePlatformLiveSettings.mockResolvedValue(SETTINGS);
  });

  it("asks before switching a kind of trade on, and changes nothing when cancelled", async () => {
    const user = userEvent.setup();
    renderWithQueryClient(<LiveTradingPanel />);

    await user.click(await screen.findByRole("switch", { name: "Intraday with real money" }));
    expect(await screen.findByText(/open new intraday trades in your Kite account/)).toBeInTheDocument();
    expect(apiMocks.updatePlatformLiveSettings).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(apiMocks.updatePlatformLiveSettings).not.toHaveBeenCalled();

    await user.click(screen.getByRole("switch", { name: "Intraday with real money" }));
    await user.click(await screen.findByRole("button", { name: "Allow intraday" }));
    await waitFor(() => expect(apiMocks.updatePlatformLiveSettings).toHaveBeenCalledTimes(1));
    expect(apiMocks.updatePlatformLiveSettings.mock.calls[0][0]).toEqual({
      lanes: { cnc: true, mis: true, futures: false, options: false },
      expected_updated_at: SETTINGS.updated_at,
      reason: "Changed in Settings",
    });
  });

  it("switches one off at once and leaves the loss limit alone", async () => {
    const user = userEvent.setup();
    renderWithQueryClient(<LiveTradingPanel />);
    await user.click(await screen.findByRole("switch", { name: "Delivery with real money" }));
    await waitFor(() => expect(apiMocks.updatePlatformLiveSettings).toHaveBeenCalledTimes(1));
    expect(apiMocks.updatePlatformLiveSettings.mock.calls[0][0]).not.toHaveProperty("account_daily_loss_cap_inr");
  });

  it("saves a tighter loss limit at once but asks before a looser one", async () => {
    const user = userEvent.setup();
    renderWithQueryClient(<LiveTradingPanel />);
    const input = await screen.findByLabelText(/loss limit for a day/i);
    expect(input).toHaveValue("5000");

    await user.clear(input);
    await user.type(input, "2000");
    await user.click(screen.getByRole("button", { name: "Save limit" }));
    await waitFor(() =>
      expect(apiMocks.updatePlatformLiveSettings.mock.calls[0][0]).toMatchObject({
        account_daily_loss_cap_inr: 2000,
        lanes: SETTINGS.lanes,
      }),
    );

    apiMocks.updatePlatformLiveSettings.mockClear();
    await user.clear(input);
    await user.click(screen.getByRole("button", { name: "Remove limit" }));
    expect(await screen.findByText(/however much the account loses/)).toBeInTheDocument();
    expect(apiMocks.updatePlatformLiveSettings).not.toHaveBeenCalled();
  });

  it("changes an explicit mode and threshold together after confirmation", async () => {
    apiMocks.fetchPlatformLiveSettings.mockResolvedValue({ ...SETTINGS, account_daily_loss_mode: "disabled",
      account_daily_loss_cap_inr: null });
    const user = userEvent.setup();
    renderWithQueryClient(<LiveTradingPanel />);
    await user.selectOptions(await screen.findByLabelText("Account loss response"), "automatic");
    await user.type(screen.getByLabelText("Loss limit for a day (₹)"), "0");
    expect(apiMocks.updatePlatformLiveSettings).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Save loss policy" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(apiMocks.updatePlatformLiveSettings).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm loss policy" }));
    await waitFor(() => expect(apiMocks.updatePlatformLiveSettings.mock.calls[0]?.[0]).toEqual({
      lanes: SETTINGS.lanes, account_daily_loss_mode: "automatic", account_daily_loss_cap_inr: 0,
      expected_updated_at: SETTINGS.updated_at,
      reason: "Changed in Settings",
    }));
  });

  it("leaves an unreadable policy alone when updating lanes", async () => {
    apiMocks.fetchPlatformLiveSettings.mockResolvedValue({ ...SETTINGS, account_daily_loss_mode: "unknown" });
    const user = userEvent.setup();
    renderWithQueryClient(<LiveTradingPanel />);
    expect(await screen.findByText(/could not read the account loss policy/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Account loss response")).not.toBeInTheDocument();
    await user.click(screen.getByRole("switch", { name: "Delivery with real money" }));
    await waitFor(() => expect(apiMocks.updatePlatformLiveSettings.mock.calls[0]?.[0]).toEqual({
      expected_updated_at: SETTINGS.updated_at,
      lanes: { ...SETTINGS.lanes, cnc: false }, reason: "Changed in Settings",
    }));
  });
});
