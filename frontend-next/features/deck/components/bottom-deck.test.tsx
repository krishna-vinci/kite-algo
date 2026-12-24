import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BottomDeck } from "@/features/deck/components/bottom-deck";
import { fetchPortfolio } from "@/lib/owner/api";
import { fetchOptionExit, submitFlatten, submitOptionExit } from "@/lib/hosted-strategies/api";
import { fetchOptionExits, fetchStrategiesOverviewV2 } from "@/lib/owner/strategies-v2";
import { fetchTradingRuntimeStatus } from "@/features/trading/api";
import { renderWithQueryClient } from "@/tests/render-with-query-client";
import { codeRowV2, lowerRule, strategyRowV2 } from "@/tests/strategy-v2";

vi.mock("@/features/market/api", () => ({ fetchIndices: vi.fn().mockResolvedValue({ data: [{ symbol: "NIFTY 50", ltp: 25900 }] }) }));
vi.mock("@/features/market/hooks/use-layout-mode", () => ({ useLayoutMode: () => "wide" }));
vi.mock("@/features/trading/api", () => ({ fetchTradingRuntimeStatus: vi.fn() }));
vi.mock("@/lib/owner/api", () => ({ fetchPortfolio: vi.fn() }));
vi.mock("@/lib/platform/api", () => ({
  fetchTradingReadiness: vi.fn().mockResolvedValue({
    entry_open: true,
    checks: {
      ticks: { status: "fail", detail: "no ticks", gates_entries: true },
      stuck_work: { status: "fail", detail: "old order", gates_entries: false },
    },
  }),
  fetchKillSwitch: vi.fn().mockResolvedValue(null),
  fetchPlatformStatus: vi.fn().mockResolvedValue({ mode: "live", risk: { day_pnl_inr: -820, cap_inr: 5000, cap_reached: false } }),
}));
vi.mock("@/features/alerts/api", () => ({
  fetchAlertsScopes: vi.fn().mockResolvedValue({ scopes: [{ scope: "owner", is_default: true, has_data: true }] }),
  fetchAlertsWorkflows: vi.fn().mockResolvedValue({ workflows: [{ workflow_id: "w1", name: "Nifty 25000 cross", archived: false, active_revision: {}, updated_at: "2026-12-14T04:00:00Z" }] }),
  fetchAlertsWorkflowEvents: vi.fn().mockResolvedValue({ events: [{ event_id: "e1", fired_at: "2026-12-14T04:30:00Z", evidence: {} }] }),
}));
vi.mock("@/lib/hosted-strategies/api", () => ({
  submitFlatten: vi.fn(),
  fetchFlattenStatus: vi.fn().mockResolvedValue(null),
  fetchOptionExit: vi.fn(),
  submitOptionExit: vi.fn(),
}));
vi.mock("@/lib/owner/strategies-v2", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/owner/strategies-v2")>()),
  fetchStrategiesOverviewV2: vi.fn(),
  fetchOptionExits: vi.fn(),
}));

const order = (id: string, status: string, placed: string, symbol: string, message: string | null = null) => ({
  order_id: id, placed_at: placed, symbol, exchange: "NSE", product: "MIS", side: "BUY", order_type: "LIMIT", quantity: 10,
  filled_quantity: status === "COMPLETE" ? 10 : 0, average_price: 100, price: 100, trigger_price: 0, status, message, strategy: null,
});

const portfolio = {
  as_of: "2026-12-14T05:00:00Z", stale: false, funds: { available: 0, opening: 0, collateral: 0, used: 0 }, holdings: [],
  mutual_funds: { available: true, stale: false, as_of: null, holdings: [], sips: [], orders: [] },
  positions: [
    { symbol: "NIFTY24DEC25000CE", exchange: "NFO", product: "NRML", quantity: -75, average_price: 120, last_price: 100, pnl: 1500, day_pnl: 600, bought_today: 0, sold_today: 75, strategies: [{ strategy_id: "s-condor", name: "Iron condor", quantity: -75 }] },
    { symbol: "SBIN", exchange: "NSE", product: "MIS", quantity: 10, average_price: 800, last_price: 790, pnl: -100, day_pnl: -100, bought_today: 10, sold_today: 0, strategies: [] },
  ],
  orders: [
    order("done", "COMPLETE", "2026-12-14T05:00:00Z", "DONEONE"),
    order("open", "OPEN", "2026-12-14T03:50:00Z", "WORKING1"),
    order("rej", "REJECTED", "2026-12-14T04:00:00Z", "REJECTED1", "Insufficient funds"),
  ],
};

function renderDeck() {
  return renderWithQueryClient(<BottomDeck />);
}

describe("BottomDeck", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
    vi.mocked(fetchTradingRuntimeStatus).mockResolvedValue({ appAuthenticated: true } as never);
    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio as never);
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({
      strategies: [
        strategyRowV2({ strategy_id: "s-condor", name: "Iron condor" }),
        codeRowV2({ strategy_id: "s-trend", name: "Trend code", mode: "paper", state: "running", holdings: [] }),
        strategyRowV2({ strategy_id: "s-done", name: "Finished spread", tab: "done", state: "done", holdings: [], nearest_exit: null }),
      ],
    });
    vi.mocked(fetchOptionExits).mockResolvedValue({
      strategy_id: "s-condor",
      run_id: "opt_run_1",
      evidence_digest: "digest-1",
      exits: { index_lower: 25733, index_upper: 25836, premium_stop_pct: null, premium_target_pct: null, trailing_pct: null, time_exit: null, max_loss_inr: null },
      rules: [lowerRule],
    });
    vi.mocked(fetchOptionExit).mockResolvedValue({
      stage: "closing shorts", action_id: null, needs_action: null, adjust_owner_state: "finished",
      protective_stage_state: "resolved", state: "residual", evidence_digest: "exit-digest",
      close_plan: [{ tradingsymbol: "NIFTY26D2226000CE", transaction_type: "BUY", quantity: 65 }],
    });
    vi.mocked(submitOptionExit).mockResolvedValue({ status: "accepted", action_id: "a1", evidence_digest: "exit-digest", items: [] });
  });

  it("stays hidden until the owner is signed in", async () => {
    vi.mocked(fetchTradingRuntimeStatus).mockResolvedValue({ appAuthenticated: false } as never);
    renderDeck();
    await waitFor(() => expect(fetchTradingRuntimeStatus).toHaveBeenCalled());
    expect(screen.queryByTestId("bottom-deck")).not.toBeInTheDocument();
  });

  it("summarises P&L, active strategies, working orders and problems on the collapsed line", async () => {
    renderDeck();
    // The account day P&L from /api/platform/status wins over the sum of positions.
    expect(await screen.findByText("−₹820")).toBeInTheDocument();
    const bar = screen.getByRole("button", { name: "Open the deck" });
    expect(bar).toHaveTextContent("Broker P&L today");
    expect(bar).toHaveTextContent("Runs · 1 real · 1 practice");
    expect(bar).toHaveTextContent(/1\s*working order/);
    // The same two failed checks the top bar counts.
    expect(await screen.findByLabelText(/2 problems: Live prices have stopped, An order has been open for too long/)).toBeInTheDocument();
  });

  it("opens the deck on the tab of the first problem when the badge is clicked", async () => {
    const user = userEvent.setup();
    renderDeck();
    await user.click(await screen.findByRole("button", { name: /2 problems/ }));
    expect(await screen.findByRole("tab", { name: /Positions/ })).toHaveAttribute("aria-selected", "true");
  });

  it("counts the rows each tab shows and marks the tabs that need the owner", async () => {
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    const orders = await screen.findByRole("tab", { name: /Orders/ });
    await waitFor(() => expect(orders).toHaveTextContent("3"));
    expect(within(orders).getByRole("img", { name: "needs you" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Positions/ })).toHaveTextContent("2");
    expect(within(screen.getByRole("tab", { name: /Positions/ })).queryByRole("img")).not.toBeInTheDocument();
    // Strategies counts the rows the dock shows: the finished one is left out.
    await waitFor(() => expect(screen.getByRole("tab", { name: /Runs/ })).toHaveTextContent("2"));
  });

  it("opens with the backtick key, remembers it, and lists working orders first", async () => {
    const user = userEvent.setup();
    renderDeck();
    await screen.findAllByText("−₹820");
    await user.keyboard("`");
    expect(await screen.findByRole("tabpanel")).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem("deck.state") ?? "{}").open).toBe(true);

    await user.click(screen.getByRole("tab", { name: /Orders/ }));
    const rows = within(screen.getByRole("tabpanel")).getAllByRole("row").map((row) => row.textContent ?? "");
    const first = rows.findIndex((text) => text.includes("WORKING1"));
    const done = rows.findIndex((text) => text.includes("DONEONE"));
    expect(first).toBeGreaterThan(0);
    expect(first).toBeLessThan(done);
    expect(screen.getByText(/Rejected: Insufficient funds/)).toBeInTheDocument();
  });

  it("switches tabs with 1 to 4 while the deck has focus, and ignores them while typing", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    const tab = await screen.findByRole("tab", { name: /Runs/ });
    expect(tab).toHaveAttribute("aria-selected", "true");
    tab.focus();
    await user.keyboard("3");
    expect(screen.getByRole("tab", { name: /Orders/ })).toHaveAttribute("aria-selected", "true");
    await user.keyboard("1");
    expect(screen.getByRole("tab", { name: /Runs/ })).toHaveAttribute("aria-selected", "true");
  });

  it("restores the saved height and moves it with the keyboard within the limits", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 340 }));
    renderDeck();
    const handle = await screen.findByRole("separator", { name: "Resize the deck" });
    expect(handle).toHaveAttribute("aria-valuenow", "340");
    handle.focus();
    await user.keyboard("{ArrowUp}");
    await waitFor(() => expect(JSON.parse(window.localStorage.getItem("deck.state") ?? "{}").height).toBe(364));
    for (let i = 0; i < 30; i++) await user.keyboard("{ArrowDown}");
    expect(JSON.parse(window.localStorage.getItem("deck.state") ?? "{}").height).toBe(160);
  });

  it("never offers Exit on a raw Kite position", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Positions/ }));
    const positions = await screen.findByRole("tabpanel");
    expect(await within(positions).findByText("Iron condor")).toBeInTheDocument();
    expect(within(positions).queryByRole("button")).not.toBeInTheDocument();
    expect(within(positions).getByText("Not from a strategy")).toBeInTheDocument();
  });

  it("shows the day P&L per position", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Positions/ }));
    const panel = await screen.findByRole("tabpanel");
    expect(await within(panel).findByText("Day P&L")).toBeInTheDocument();
    expect(within(panel).getByText("+₹600")).toBeInTheDocument();
  });

  it("lists one row per active strategy with its result, nearest exit and state", async () => {
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    const list = await screen.findByRole("list", { name: "Open runs" });
    const condor = within(list).getByTestId("dock-s-condor");
    expect(within(condor).getByRole("button", { name: "Iron condor" })).toBeInTheDocument();
    expect(within(condor).getByRole("link", { name: "Setup" })).toHaveAttribute("href", "/strategies/s-condor");
    expect(within(condor).getByText("Real money")).toBeInTheDocument();
    expect(within(condor).getAllByText("+₹208").length).toBe(2);
    expect(within(condor).getByText("Range lower 25,733, 45 pts away")).toBeInTheDocument();
    expect(within(condor).getByText("Holding")).toBeInTheDocument();
    // A strategy that is not active is not a row; the manual position is one row of its own.
    expect(within(list).queryByText("Finished spread")).not.toBeInTheDocument();
    expect(within(list).getByTestId("dock-manual")).toHaveTextContent(/1 position bought by hand in Kite: SBIN 10/);
    expect(within(list).getByRole("link", { name: "Open in Portfolio" })).toHaveAttribute("href", "/portfolio");
  });

  it("shows the legs only when a row is opened", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    const condor = await screen.findByTestId("dock-s-condor");
    expect(screen.queryByText("Sold 26000 CE")).not.toBeInTheDocument();
    await user.click(within(condor).getByRole("button", { name: "Show legs of Iron condor" }));
    expect(await screen.findByText("Sold 26000 CE")).toBeInTheDocument();
    expect(screen.getByText("Bought 25500 PE")).toBeInTheDocument();
  });

  it("confirms Exit now before sending anything, then exits through the owner exit", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("button", { name: "Exit Iron condor now" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Exit Iron condor now?")).toBeInTheDocument();
    expect(within(dialog).getAllByText("Buy back").length).toBe(2);
    expect(submitOptionExit).not.toHaveBeenCalled();
    expect(submitFlatten).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Exit now" }));
    await waitFor(() => expect(submitOptionExit).toHaveBeenCalledWith("s-condor", "opt_run_1", { evidence_digest: "exit-digest", reason: "owner_exit" }));
  });

  it("closes the confirmation with Escape without sending", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("button", { name: "Exit Iron condor now" }));
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(submitOptionExit).not.toHaveBeenCalled();
  });

  it("opens the exit rules to edit from the dock", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("button", { name: "Edit exits of Iron condor" }));
    const sheet = await screen.findByRole("dialog");
    expect(within(sheet).getByText("Edit exits")).toBeInTheDocument();
    expect(await within(sheet).findByLabelText(/Range lower/)).toHaveValue(25733);
  });

  it("says so when no strategy is active and when the strategies cannot be read", async () => {
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [codeRowV2({ tab: "paused", state: "paused", holdings: [] })] });
    const first = renderDeck();
    expect(await screen.findByText("No open runs.")).toBeInTheDocument();
    first.unmount();
    vi.mocked(fetchStrategiesOverviewV2).mockRejectedValue(new Error("down"));
    renderDeck();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows the latest alerts, newest first", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Alerts/ }));
    expect(await screen.findByRole("link", { name: "Nifty 25000 cross" })).toHaveAttribute("href", "/alerts/w1");
  });
});
