import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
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

const blocked = vi.hoisted(() => ({ value: {} as Record<string, string> }));
vi.mock("@/features/strategies/hooks/use-strategies-v2", () => ({ useBlockedApprovals: () => blocked.value }));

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

vi.mock("@/lib/owner/queries", () => ({
  ownerKeys: { strategies: ["strategies"] },
  useNow: () => new Date("2026-12-12T07:00:00Z"),
}));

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
    const checked = "2026-12-12T05:15:00Z";
    const older = "2026-12-11T05:15:00Z";
    apiMocks.fetchPendingApprovals.mockResolvedValue({
      count: 6,
      items: [
        { ...base, strategy_id: "s1", request_id: "ok", margin: { required_inr: 70036, available_inr: 246155.35, checked_at: checked, source: "kite_basket" } },
        { ...base, strategy_id: "s2", request_id: "short", margin: { required_inr: 70036, available_inr: 50000, checked_at: older, source: "kite_basket" } },
        { ...base, strategy_id: "s3", request_id: "unknown", margin: { checked_at: checked, source: "unavailable", error: "KITE_MARGIN_UNAVAILABLE" } },
        { ...base, strategy_id: "s4", request_id: "nofree", margin: { required_inr: 70036, checked_at: checked, source: "kite_basket" } },
        { ...base, strategy_id: "s5", request_id: "norequired", margin: { available_inr: 50000, checked_at: checked, source: "kite_basket" } },
        { ...base, strategy_id: "s6", request_id: "badtime", margin: { required_inr: 70036, available_inr: 50000, checked_at: "x", source: "kite_basket" } },
      ],
    });

    renderWithQueryClient(<ApprovalsInboxPage />);

    expect(await screen.findByTestId("margin-ok")).toHaveTextContent(
      "Checked today, 10:45 am IST · Needed ₹70,036 · Free ₹2,46,155.",
    );
    expect(screen.getByTestId("margin-short")).toHaveTextContent(
      "Checked yesterday, 10:45 am IST · Needed ₹70,036 · Free ₹50,000 · Short ₹20,036 at that check.",
    );
    expect(screen.getByTestId("margin-short")).not.toHaveTextContent("Kite will reject");
    expect(screen.getByTestId("margin-unknown")).toHaveTextContent("Kite could not tell us the margin");
    expect(screen.getByTestId("margin-nofree")).toHaveTextContent(
      "Checked today, 10:45 am IST · Needed ₹70,036 · Free unknown.",
    );
    expect(screen.getByTestId("margin-nofree")).not.toHaveTextContent("Short");
    expect(screen.getByTestId("margin-norequired")).toHaveTextContent("Check it in Kite before you approve.");
    expect(screen.getByTestId("margin-norequired")).not.toHaveTextContent("Short");
    expect(screen.getByTestId("margin-badtime")).toHaveTextContent("Check time not known · Needed ₹70,036 · Free ₹50,000 · Short ₹20,036 at that check.");
  });

  it("keeps a compact reference per row, expands it on collisions and approves the chosen request", async () => {
    const base = {
      strategy_name: "Condor",
      plan_id: "plan",
      summary: "Iron condor NIFTY",
      created_at: "2026-12-11T06:40:00Z",
      expires_at: null,
    };
    apiMocks.fetchPendingApprovals.mockResolvedValue({
      count: 3,
      items: [
        { ...base, strategy_id: "s1", request_id: "a1b2c3d4-1111-live", environment: "live" },
        { ...base, strategy_id: "s2", request_id: "a1b2c3d4-2222-live", environment: "live" },
        { ...base, strategy_id: "s3", request_id: "zz99", environment: "paper" },
      ],
    });
    apiMocks.approveExecutionRequest.mockClear();
    apiMocks.approveExecutionRequest.mockResolvedValue({});
    const user = userEvent.setup();

    renderWithQueryClient(<ApprovalsInboxPage />);

    const rows = await screen.findAllByRole("listitem");
    expect(rows).toHaveLength(3);
    // 8 characters collide, so references grow until each visible row differs.
    expect(within(rows[0]).getByText("Ref a1b2c3d4-1…")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Ref a1b2c3d4-2…")).toBeInTheDocument();
    expect(within(rows[2]).getByText("Ref zz99")).toBeInTheDocument();
    await user.click(within(rows[1]).getByText("Ref a1b2c3d4-2…"));
    expect(within(rows[1]).getByText("a1b2c3d4-2222-live")).toBeVisible();
    expect(within(rows[2]).getByRole("button", { name: "Approve practice" })).toBeInTheDocument();

    await user.click(within(rows[1]).getByRole("button", { name: "Approve with real money" }));

    await waitFor(() => expect(apiMocks.approveExecutionRequest).toHaveBeenCalledTimes(1));
    expect(apiMocks.approveExecutionRequest).toHaveBeenCalledWith("s2", "a1b2c3d4-2222-live");
  });

  it("offers only Reject, with the reason, when the run behind a request is gone", async () => {
    apiMocks.fetchPendingApprovals.mockResolvedValue({ count: 1, items: [{
      strategy_id: "s1", strategy_name: "Condor", request_id: "dead", plan_id: "plan", environment: "paper",
      summary: "Iron condor NIFTY", created_at: "2026-12-11T06:40:00Z", expires_at: null,
    }] });
    blocked.value = { dead: "The run that asked for this trade has stopped." };
    try {
      renderWithQueryClient(<ApprovalsInboxPage />);
      expect(await screen.findByText("The run that asked for this trade has stopped.")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
    } finally {
      blocked.value = {};
    }
  });

  it("shows an empty state when nothing is waiting", async () => {
    apiMocks.fetchPendingApprovals.mockResolvedValue({ count: 0, items: [] });

    renderWithQueryClient(<ApprovalsInboxPage />);

    expect(await screen.findByText("Nothing is waiting for you")).toBeInTheDocument();
  });
});
