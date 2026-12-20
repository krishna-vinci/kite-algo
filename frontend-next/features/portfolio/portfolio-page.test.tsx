import { screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PortfolioPage } from "@/features/portfolio/portfolio-page";
import { fetchPortfolio } from "@/lib/owner/api";
import type { Portfolio } from "@/lib/owner/types";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/owner/api", () => ({ fetchPortfolio: vi.fn() }));
vi.mock("next/navigation", () => ({
  usePathname: () => "/portfolio",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

function portfolio(overrides: Partial<Portfolio> = {}): Portfolio {
  return {
    as_of: "2026-12-20T05:15:00Z",
    stale: false,
    funds: { available: 50000, opening: 50000, collateral: 0, used: 0 },
    holdings: [{
      symbol: "ITC", exchange: "NSE", quantity: 10, unsettled_quantity: 0, average_price: 400, last_price: 410,
      value: 4100, pnl: 100, day_change: 10, day_change_percent: 0.25,
      strategies: [{ strategy_id: "hs_one", name: "Dividend capture", quantity: 6 }],
    }],
    mutual_funds: { available: true, stale: false, as_of: null, holdings: [], sips: [], orders: [] },
    positions: [],
    orders: [],
    ...overrides,
  };
}

describe("Portfolio page", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-20T08:00:00Z"));
    vi.clearAllMocks();
  });
  afterEach(() => vi.useRealTimers());

  it("dates a fresh portfolio", async () => {
    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio());
    renderWithQueryClient(<PortfolioPage />);
    expect(await screen.findByText("From Kite · today, 10:45 am IST")).toBeInTheDocument();
  });

  it("says a previous-day portfolio is saved, with its day, and does not blame Kite", async () => {
    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio({ as_of: "2026-12-19T05:15:00Z", stale: true }));
    renderWithQueryClient(<PortfolioPage />);
    expect(await screen.findByText("Showing saved portfolio · Yesterday, 10:45 am IST")).toBeInTheDocument();
    expect(screen.queryByText(/not answering/)).not.toBeInTheDocument();
  });

  it("uses an explicit date for older data and says so when the time is unknown", async () => {
    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio({ as_of: "2026-12-11T05:15:00Z", stale: true }));
    const view = renderWithQueryClient(<PortfolioPage />);
    expect(await screen.findByText("Showing saved portfolio · Fri 11 Dec, 10:45 am IST")).toBeInTheDocument();
    view.unmount();

    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio({ as_of: "not a time", stale: true }));
    renderWithQueryClient(<PortfolioPage />);
    expect(await screen.findByText("Showing saved portfolio · Time unknown")).toBeInTheDocument();
  });

  it("keeps strategy-owned and manual units of one holding apart", async () => {
    vi.mocked(fetchPortfolio).mockResolvedValue(portfolio());
    renderWithQueryClient(<PortfolioPage />);
    await screen.findByText("From Kite · today, 10:45 am IST");
    const [owner] = screen.getAllByRole("link", { name: "Dividend capture" });
    expect(owner.parentElement).toHaveTextContent("6 Dividend capture");
    expect(screen.getAllByText("4 yours").length).toBeGreaterThan(0);
  });
});
