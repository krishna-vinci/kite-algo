import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { OptionsChainPage } from "./options-chain-page";

vi.mock("@/lib/options/api", () => ({
  startOptionSessions: vi.fn().mockResolvedValue({ status: "ok", watchlist: ["NIFTY"] }),
  fetchOptionSession: vi.fn().mockResolvedValue({
    underlying: "NIFTY",
    expiries: ["2030-10-01"],
    spot_ltp: 25000,
    updated_at: "2026-09-26T09:15:00Z",
  }),
  fetchOptionExpiries: vi.fn().mockResolvedValue({
    underlying: "NIFTY",
    expiries: ["2030-10-01"],
    spot_ltp: 25000,
    updated_at: "2026-09-26T09:15:00Z",
  }),
  fetchOptionChain: vi.fn().mockResolvedValue({
    underlying: "NIFTY",
    expiry: "2030-10-01",
    spot_ltp: 25000,
    atm_strike: 25000,
    strikes: [24900, 25000, 25100],
    chain: [
      {
        strike: 24900,
        ce: { token: 1, tsym: "NIFTY24900CE", lot_size: 75, ltp: 150, iv: 0.12, oi: 1000, delta: 0.6, gamma: 0.001, theta: -2, vega: 5, rho: null, updated_at: null },
        pe: { token: 2, tsym: "NIFTY24900PE", lot_size: 75, ltp: 60, iv: 0.13, oi: 800, delta: -0.4, gamma: 0.001, theta: -1.5, vega: 4, rho: null, updated_at: null },
      },
      {
        strike: 25000,
        ce: { token: 3, tsym: "NIFTY25000CE", lot_size: 75, ltp: 100, iv: 0.12, oi: 1500, delta: 0.5, gamma: 0.001, theta: -2, vega: 5, rho: null, updated_at: null },
        pe: { token: 4, tsym: "NIFTY25000PE", lot_size: 75, ltp: 95, iv: 0.13, oi: 1400, delta: -0.5, gamma: 0.001, theta: -1.5, vega: 4, rho: null, updated_at: null },
      },
      {
        strike: 25100,
        ce: { token: 5, tsym: "NIFTY25100CE", lot_size: 75, ltp: 60, iv: 0.12, oi: 900, delta: 0.4, gamma: 0.001, theta: -2, vega: 5, rho: null, updated_at: null },
        pe: { token: 6, tsym: "NIFTY25100PE", lot_size: 75, ltp: 140, iv: 0.13, oi: 1100, delta: -0.6, gamma: 0.001, theta: -1.5, vega: 4, rho: null, updated_at: null },
      },
    ],
    updated_at: "2026-09-26T09:15:00Z",
  }),
  fetchOptionPcr: vi.fn().mockResolvedValue({ underlying: "NIFTY", expiry: "2030-10-01", value: 1.1, updated_at: null }),
  fetchOptionMaxPain: vi
    .fn()
    .mockResolvedValue({ underlying: "NIFTY", expiry: "2030-10-01", value: 25000, updated_at: null }),
}));

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <OptionsChainPage />
    </QueryClientProvider>,
  );
}

describe("OptionsChainPage", () => {
  it("shows volatility as a percentage and tries a trade without placing it", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    renderPage();

    expect((await screen.findAllByText("12.0%")).length).toBe(3);
    expect(screen.getByText(/Nothing here places an order/)).toBeInTheDocument();
    expect(screen.getByText("Try an options trade without placing it")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Add bought 25,000 call to the payoff" }));
    expect(await screen.findByText("Max profit")).toBeInTheDocument();
    expect(screen.getByText("Unlimited")).toBeInTheDocument();
    // One lot of 75 bought at 100: the most it can lose is what was paid.
    expect(screen.getByText("₹7,500")).toBeInTheDocument();
  });
});
