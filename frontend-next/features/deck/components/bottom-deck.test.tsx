import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BottomDeck } from "@/features/deck/components/bottom-deck";
import { fetchPortfolio, fetchStrategiesOverview } from "@/lib/owner/api";
import { fetchOptionRun, fetchOptionRuns, submitFlatten } from "@/lib/hosted-strategies/api";
import { fetchTradingRuntimeStatus } from "@/features/trading/api";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/features/market/api", () => ({ fetchIndices: vi.fn().mockResolvedValue({ data: [{ symbol: "NIFTY 50", ltp: 25900 }] }) }));
vi.mock("@/features/market/hooks/use-layout-mode", () => ({ useLayoutMode: () => "wide" }));
vi.mock("@/features/trading/api", () => ({ fetchTradingRuntimeStatus: vi.fn() }));
vi.mock("@/lib/owner/api", () => ({ fetchPortfolio: vi.fn(), fetchStrategiesOverview: vi.fn() }));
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
  fetchOptionRuns: vi.fn(),
  fetchOptionRun: vi.fn(),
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

const strategyRow = (id: string, name: string, holding: unknown[]) => ({
  strategy_id: id, name, description: null, enabled: true, mode: "live", approval: "auto", created_at: null, last_run: null, last_request: null,
  awaiting_approval: 0, unresolved: 0, option_runs_needing_owner: 0, schedule: null, holding, fills: null, realized_pnl: null,
});

function renderDeck() {
  return renderWithQueryClient(<BottomDeck />);
}

describe("BottomDeck", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.clearAllMocks();
    vi.mocked(fetchTradingRuntimeStatus).mockResolvedValue({ appAuthenticated: true } as never);
    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio as never);
    vi.mocked(fetchOptionRuns).mockImplementation((async (id: string) => ({
      strategy_id: id, coverage: "full", coverage_reason: "",
      runs: id === "s-condor" ? [{ option_run_id: "r1", status: "entered" }, { option_run_id: "r0", status: "exited" }] : [],
    })) as never);
    vi.mocked(fetchOptionRun).mockResolvedValue({
      run: {}, edges: [], refusals: [], greeks: {},
      frozen: { protection_policy: { naked: false, rules: [
        { key: "stop_loss", metric: "strategy_mtm", role: "hard_stop", operator: "lte", threshold: -3000, action: "exit" },
        { key: "profit_target", metric: "strategy_mtm", role: "profit_target", operator: "gte", threshold: 2000, action: "exit" },
      ] }, max_loss: null, expiry_policy: null },
      pnl: { available: true, reason: null, premium: null, mtm: 940 },
    } as never);
    vi.mocked(fetchStrategiesOverview).mockResolvedValue({
      strategies: [
        strategyRow("s-condor", "Iron condor", [{ symbol: "NIFTY24DEC25000CE", exchange: "NFO", product: "NRML", quantity: -75, average_price: 120 }]),
        { ...strategyRow("s-idle", "Waiting strategy", []), last_run: { job_id: "j1", strategy_id: "s-idle", status: "running", execution_mode: "live", scheduled: true, replacement_blocked: false, started_at: "2026-12-14T04:00:00Z", finished_at: null, last_line: null } },
      ],
      recent_runs: [],
    } as never);
  });

  it("stays hidden until the owner is signed in", async () => {
    vi.mocked(fetchTradingRuntimeStatus).mockResolvedValue({ appAuthenticated: false } as never);
    renderDeck();
    await waitFor(() => expect(fetchTradingRuntimeStatus).toHaveBeenCalled());
    expect(screen.queryByTestId("bottom-deck")).not.toBeInTheDocument();
  });

  it("summarises P&L, positions, working orders and problems on the collapsed line", async () => {
    renderDeck();
    // The account day P&L from /api/platform/status wins over the sum of positions.
    expect(await screen.findByText("−₹820")).toBeInTheDocument();
    const bar = screen.getByRole("button", { name: "Open the deck" });
    expect(bar).toHaveTextContent(/2\s*positions/);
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
    await waitFor(() => expect(screen.getByRole("tab", { name: /Strategies/ })).toHaveTextContent("2"));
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
    const tab = await screen.findByRole("tab", { name: /Positions/ });
    tab.focus();
    await user.keyboard("2");
    expect(screen.getByRole("tab", { name: /Orders/ })).toHaveAttribute("aria-selected", "true");
    await user.keyboard("3");
    expect(screen.getByRole("tab", { name: /Strategies/ })).toHaveAttribute("aria-selected", "true");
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

  it("offers Exit only where the strategy page already has it, and never on a raw position", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await screen.findByRole("tab", { name: /Positions/ });
    const positions = await screen.findByRole("tabpanel");
    expect(await within(positions).findByText("Iron condor")).toBeInTheDocument();
    expect(within(positions).queryByRole("button")).not.toBeInTheDocument();
    expect(within(positions).getByText("Not from a strategy")).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: /Strategies/ }));
    const panel = await screen.findByRole("tabpanel");
    const condor = (await within(panel).findByText("Iron condor")).closest("tr") as HTMLElement;
    expect(within(condor).getByRole("button", { name: "Sell everything it holds" })).toBeInTheDocument();
    const idle = within(panel).getByText("Waiting strategy").closest("tr") as HTMLElement;
    expect(within(idle).queryByRole("button")).not.toBeInTheDocument();
    expect(within(idle).getByRole("link", { name: "Open" })).toHaveAttribute("href", "/strategies/s-idle");

    // Opening the existing confirmation sends nothing.
    await user.click(within(condor).getByRole("button", { name: "Sell everything it holds" }));
    expect(await screen.findByText("Sell everything this strategy holds?")).toBeInTheDocument();
    expect(submitFlatten).not.toHaveBeenCalled();
  });

  it("shows the day P&L per position", async () => {
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    const panel = await screen.findByRole("tabpanel");
    expect(await within(panel).findByText("Day P&L")).toBeInTheDocument();
    expect(within(panel).getByText("+₹600")).toBeInTheDocument();
  });

  it("shows stop and target with the rupees left, from the open runs only, and nothing for a strategy without them", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Strategies/ }));
    const panel = await screen.findByRole("tabpanel");
    const condor = (await within(panel).findByText("Iron condor")).closest("tr") as HTMLElement;
    expect(await within(condor).findByText(/Stop ₹3,000/)).toHaveTextContent("Stop ₹3,000 (₹3,940 away)");
    expect(within(condor).getByText(/Target ₹2,000/)).toHaveTextContent("Target ₹2,000 (₹1,060 away)");
    const idle = within(panel).getByText("Waiting strategy").closest("tr") as HTMLElement;
    expect(within(idle).queryByText(/Stop|Target/)).not.toBeInTheDocument();
    expect(fetchOptionRun).toHaveBeenCalledTimes(1);
    expect(fetchOptionRun).toHaveBeenCalledWith("s-condor", "r1");
  });

  it("shows every kind of exit rule with its distance, and the trailing stop's level", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    const r = (over: Record<string, unknown>) => ({ metric: "strategy_mtm", role: "hard_stop", operator: "lte", threshold: 0, action: "exit", ...over });
    vi.mocked(fetchOptionRun).mockResolvedValue({
      run: { underlying: "NIFTY" }, edges: [], refusals: [], greeks: {},
      frozen: { protection_policy: { rules: [
        r({ key: "neutral-lower-emergency", metric: "index_ltp", threshold: 25650 }),
        r({ key: "neutral-upper-emergency", metric: "index_ltp", operator: "gte", threshold: 26150 }),
        r({ key: "neutral-combined-stop", metric: "combined_premium", operator: "gte", threshold: 120, distance_now: 38 }),
        r({ key: "neutral-mtm-stop", threshold: -3000 }),
        r({ key: "neutral-mtm-target", role: "profit_target", operator: "gte", threshold: 2000 }),
        r({ key: "trail", role: "trailing_stop", activate_at: 1500, trail_by: 800 }),
        r({ key: "time-exit", metric: "clock", role: "time_exit", operator: "gte", threshold: "15:15", unit: "time", distance_now: 195 }),
      ] }, max_loss: null, expiry_policy: null },
      pnl: { available: true, reason: null, premium: 6, mtm: 940, premium_change_pct: -12.5 },
      trailing: { activated: true, best: 1500, stop_now: 700, generation: 2 },
    } as never);
    vi.mocked(fetchOptionRuns).mockImplementation((async (id: string) => ({
      strategy_id: id, coverage: "full", coverage_reason: "",
      runs: id === "s-condor" ? [{ option_run_id: "r1", status: "entered", underlying: "NIFTY" }] : [],
    })) as never);
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Strategies/ }));
    const panel = await screen.findByRole("tabpanel");
    const condor = (await within(panel).findByText("Iron condor")).closest("tr") as HTMLElement;
    expect(await within(condor).findByText(/Index lower 25,650/)).toHaveTextContent("Index lower 25,650 (250 pts away)");
    expect(within(condor).getByText(/Index upper 26,150/)).toHaveTextContent("(250 pts away)");
    expect(within(condor).getByText(/Premium stop 120.0 pts/)).toHaveTextContent("(38 pts away)");
    expect(within(condor).getByText(/Stop ₹3,000/)).toHaveTextContent("Stop ₹3,000 (₹3,940 away)");
    expect(within(condor).getByText(/Target ₹2,000/)).toHaveTextContent("Target ₹2,000 (₹1,060 away)");
    expect(within(condor).getByText(/Trailing: stop ₹700/)).toHaveTextContent("Trailing: stop ₹700 (best ₹1,500)");
    expect(within(condor).getByText(/Time exit 15:15/)).toHaveTextContent("Time exit 15:15 (195 min away)");
    expect(within(condor).getByText("−12.5%")).toHaveClass("text-loss");
  });

  it("shows a percent trailing stop and a negative premium stop in percent", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    const r = (over: Record<string, unknown>) => ({ metric: "premium_change_pct", role: "hard_stop", operator: "lte", threshold: 0, action: "exit", unit: "pct", ...over });
    vi.mocked(fetchOptionRun).mockResolvedValue({
      run: { underlying: "NIFTY" }, edges: [], refusals: [], greeks: {},
      frozen: { protection_policy: { rules: [
        r({ key: "premium_stop", threshold: -40, distance_now: 25 }),
        r({ key: "trailing_stop", role: "trailing_stop", activate_at: 30, trail_by: 15 }),
      ] }, max_loss: null, expiry_policy: null },
      pnl: { available: true, reason: null, premium: 6, mtm: 940 },
      trailing: { activated: true, best: 42, stop_now: 27, generation: 1 },
    } as never);
    vi.mocked(fetchOptionRuns).mockImplementation((async (id: string) => ({
      strategy_id: id, coverage: "full", coverage_reason: "",
      runs: id === "s-condor" ? [{ option_run_id: "r1", status: "entered", underlying: "NIFTY" }] : [],
    })) as never);
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Strategies/ }));
    const panel = await screen.findByRole("tabpanel");
    const condor = (await within(panel).findByText("Iron condor")).closest("tr") as HTMLElement;
    expect(await within(condor).findByText(/Premium stop 40.0%/)).toHaveTextContent("Premium stop 40.0% (25.0% away)");
    expect(within(condor).getByText(/Trailing: stop/)).toHaveTextContent("Trailing: stop 27.0% (best 42.0%)");
  });

  it("says a trailing stop has not started yet", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    vi.mocked(fetchOptionRun).mockResolvedValue({
      run: { underlying: "NIFTY" }, edges: [], refusals: [], greeks: {},
      frozen: { protection_policy: { rules: [{ key: "trailing_stop", metric: "strategy_mtm", role: "trailing_stop", operator: "lte", threshold: 1500, action: "exit", activate_at: 1500, trail_by: 800 }] }, max_loss: null, expiry_policy: null },
      pnl: { available: true, reason: null, premium: null, mtm: 200 },
      trailing: { activated: false, best: null, stop_now: null, generation: 0 },
    } as never);
    vi.mocked(fetchOptionRuns).mockImplementation((async (id: string) => ({
      strategy_id: id, coverage: "full", coverage_reason: "",
      runs: id === "s-condor" ? [{ option_run_id: "r1", status: "entered", underlying: "NIFTY" }] : [],
    })) as never);
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Strategies/ }));
    const panel = await screen.findByRole("tabpanel");
    const condor = (await within(panel).findByText("Iron condor")).closest("tr") as HTMLElement;
    expect(await within(condor).findByText(/Trailing:/)).toHaveTextContent("Trailing: not started, starts at ₹1,500 profit");
  });

  it("shows the latest alerts, newest first", async () => {
    const user = userEvent.setup();
    window.localStorage.setItem("deck.state", JSON.stringify({ open: true, height: 300 }));
    renderDeck();
    await user.click(await screen.findByRole("tab", { name: /Alerts/ }));
    expect(await screen.findByRole("link", { name: "Nifty 25000 cross" })).toHaveAttribute("href", "/alerts/w1");
  });
});
