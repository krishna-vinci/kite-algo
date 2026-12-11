import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ReactElement } from "react";
import { ApprovalsInboxPage } from "./approvals-inbox-page";

const apiMocks = vi.hoisted(() => ({
  fetchPendingApprovals: vi.fn(),
  approveExecutionRequest: vi.fn(),
  rejectExecutionRequest: vi.fn(),
}));

vi.mock("@/lib/hosted-strategies/api", () => apiMocks);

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

describe("ApprovalsInboxPage", () => {
  it("lists pending approvals and approves the right strategy/request pair", async () => {
    apiMocks.fetchPendingApprovals.mockResolvedValue({
      count: 1,
      items: [
        {
          strategy_id: "strat-1",
          strategy_name: "Mean Reversion",
          request_id: "req-1",
          plan_id: "plan-1",
          environment: "live",
          summary: "Buy 2 lots NIFTY 25000 CE",
          created_at: "2026-09-26T09:00:00Z",
          expires_at: new Date(Date.now() + 5 * 60_000).toISOString(),
        },
      ],
    });
    apiMocks.approveExecutionRequest.mockResolvedValue({});
    const user = userEvent.setup();

    renderWithQueryClient(<ApprovalsInboxPage />);

    expect(await screen.findByText("Mean Reversion")).toBeInTheDocument();
    expect(screen.getByText("Buy 2 lots NIFTY 25000 CE")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Approve with real money" }));

    await waitFor(() => {
      expect(apiMocks.approveExecutionRequest).toHaveBeenCalledWith("strat-1", "req-1");
    });
  });

  it("shows Kite's margin and warns when it is more than the free margin", async () => {
    const base = {
      strategy_name: "Condor",
      plan_id: "plan",
      environment: "live",
      summary: "Iron condor NIFTY",
      created_at: "2026-12-11T06:40:00Z",
      expires_at: null,
    };
    apiMocks.fetchPendingApprovals.mockResolvedValue({
      count: 3,
      items: [
        { ...base, strategy_id: "s1", request_id: "ok", margin: { required_inr: 70036, available_inr: 246155.35, checked_at: "x", source: "kite_basket" } },
        { ...base, strategy_id: "s2", request_id: "short", margin: { required_inr: 70036, available_inr: 50000, checked_at: "x", source: "kite_basket" } },
        { ...base, strategy_id: "s3", request_id: "unknown", margin: { checked_at: "x", source: "unavailable", error: "KITE_MARGIN_UNAVAILABLE" } },
      ],
    });

    renderWithQueryClient(<ApprovalsInboxPage />);

    expect(await screen.findByTestId("margin-ok")).toHaveTextContent("Margin needed ₹70,036, you have ₹2,46,155 free.");
    expect(screen.getByTestId("margin-short")).toHaveTextContent("Not enough margin");
    expect(screen.getByTestId("margin-unknown")).toHaveTextContent("Kite could not tell us the margin");
  });

  it("shows an empty state when nothing is waiting", async () => {
    apiMocks.fetchPendingApprovals.mockResolvedValue({ count: 0, items: [] });

    renderWithQueryClient(<ApprovalsInboxPage />);

    expect(await screen.findByText("Nothing is waiting for you")).toBeInTheDocument();
  });
});
