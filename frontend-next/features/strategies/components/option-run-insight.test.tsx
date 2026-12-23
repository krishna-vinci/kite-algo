import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OptionRunInsight, openPremium } from "@/features/strategies/components/option-run-insight";
import { fetchOptionRunInsight, type OptionRunChange, type OptionRunInsight as Insight } from "@/lib/hosted-strategies/option-insight";
import type { StrategyHolding, StrategyRowV2 } from "@/lib/owner/strategies-v2";

vi.mock("@/lib/hosted-strategies/option-insight", () => ({ fetchOptionRunInsight: vi.fn() }));

const leg = (over: Partial<StrategyHolding> = {}): StrategyHolding => ({
  symbol: "NIFTY24500CE", exchange: "NFO", product: "NRML", quantity: -65, average_price: 100, live_price: 80, pnl: 1300, run_id: "r1", ...over,
});

const row = (over: Partial<StrategyRowV2> = {}) => ({
  strategy_id: "s1", mode: "paper", option_run_id: "r1", holdings: [leg()],
  pnl: { today: null, total: null, realized: null, unrealized: 1300, as_of: "2026-12-21T05:00:00Z" },
  ...over,
}) as StrategyRowV2;

const change = (over: Partial<OptionRunChange> = {}): OptionRunChange => ({
  available: true, reason: "", from_at: "2026-12-21T04:00:00Z", to_at: "2026-12-21T05:00:00Z", stale: false,
  mtm_from: 100, mtm_to: 950, mtm_change: 850, index_change: -20, estimate: { underlying: 300, remainder: 550 }, estimate_reason: "", ...over,
});

const insight = (over: Partial<Insight> = {}): Insight => ({
  option_run_id: "r1", environment: "paper", read_at: "2026-12-21T05:00:10Z", change: change(),
  greeks: { available: true, reason: "", delta: -12, gamma: -0.004, theta: 900, vega: -450 }, ...over,
});

function show(value: StrategyRowV2) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const { container } = render(<QueryClientProvider client={client}><OptionRunInsight row={value} /></QueryClientProvider>);
  return container.querySelector("details");
}

function open(value = row()) {
  const details = show(value)!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
}

beforeEach(() => { vi.mocked(fetchOptionRunInsight).mockReset().mockResolvedValue(insight()); });
afterEach(cleanup);

describe("option run insight", () => {
  it("nets premium across legs and refuses a missing price", () => {
    const hedge = leg({ quantity: 65, average_price: 20, live_price: 10 });
    expect(openPremium([leg(), hedge])).toEqual({ entry: 5200, close: 4550 });
    expect(openPremium([leg(), leg({ live_price: null })])).toBeNull();
    expect(openPremium([])).toBeNull();
  });

  it("reads nothing until opened, then uses the row's own book", async () => {
    show(row());
    expect(fetchOptionRunInsight).not.toHaveBeenCalled();
    cleanup();

    open();
    expect(await screen.findByText(/explains about \+₹300\. The other \+₹550 is time decay, volatility, spreads and estimate error together/)).toBeTruthy();
    expect(fetchOptionRunInsight).toHaveBeenCalledWith("s1", "r1", "paper", expect.any(AbortSignal));
    expect(screen.getByText(/took in ₹6,500.*20% of the credit captured/)).toBeTruthy();
    expect(screen.getByText(/underlying moved −20 points/)).toBeTruthy();
    expect(screen.getByText("+₹900")).toBeTruthy();
    expect(screen.getByText("Under ₹0.01")).toBeTruthy();
    expect(screen.getByText(/not money earned/)).toBeTruthy();
  });

  it("names what is missing instead of showing a zero", async () => {
    vi.mocked(fetchOptionRunInsight).mockResolvedValue(insight({
      greeks: { available: false, reason: "option_greeks_missing", delta: null, gamma: null, theta: null, vega: null },
      change: change({ stale: true, index_change: null, estimate: null, estimate_reason: "fills_in_window" }),
    }));
    open(row({ holdings: [leg({ live_price: null })] }));
    expect(await screen.findByText("The cause cannot be estimated: orders filled during this time.")).toBeTruthy();
    expect(screen.getByText(/Not current/)).toBeTruthy();
    expect(screen.getByText("Current Greeks are not available for every open leg.")).toBeTruthy();
    expect(screen.getByText(/Premium cannot be worked out/)).toBeTruthy();
    expect(screen.queryByText(/₹0/)).toBeNull();
  });

  it("rejects an answer for another book and reports a failed read", async () => {
    vi.mocked(fetchOptionRunInsight).mockResolvedValue(insight({ environment: "live" }));
    open();
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.queryByText("+₹900")).toBeNull();
    cleanup();

    vi.mocked(fetchOptionRunInsight).mockRejectedValue(new Error("down"));
    open();
    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("is hidden for mixed runs and for a mode without a book", () => {
    expect(show(row({ holdings: [leg(), leg({ run_id: "r2" })] }))).toBeNull();
    cleanup();
    expect(show(row({ mode: "dry_run" }))).toBeNull();
  });
});
