import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HostedStrategiesListPage } from "./hosted-strategies-list-page";
import { strategyOverview } from "@/tests/strategy-overview";

vi.mock("@/lib/owner/api", () => ({
  fetchPortfolio: vi.fn(),
  fetchStrategiesOverview: vi.fn(),
  fetchStrategyTrades: vi.fn(),
}));

import { fetchPortfolio, fetchStrategiesOverview } from "@/lib/owner/api";

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <HostedStrategiesListPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(fetchPortfolio).mockRejectedValue(new Error("Kite is away"));
});

describe("Strategies page", () => {
  it("groups by what the owner must do and labels real money and paper", async () => {
    vi.mocked(fetchStrategiesOverview).mockResolvedValue({
      recent_runs: [],
      strategies: [
        strategyOverview({ strategy_id: "a", name: "Live trend", mode: "live", awaiting_approval: 1 }),
        strategyOverview({ strategy_id: "b", name: "Paper trend" }),
        strategyOverview({ strategy_id: "c", name: "Old test", enabled: false }),
      ],
    });
    renderPage();

    const needs = await screen.findByRole("region", { name: "Needs you" });
    expect(within(needs).getByText("Live trend")).toBeInTheDocument();
    expect(within(needs).getByText("Real money")).toBeInTheDocument();
    expect(within(needs).getByText(/waiting for your approval/)).toBeInTheDocument();
    expect(within(screen.getByTestId("strategy-b")).getByText("Practice")).toBeInTheDocument();

    // Switched-off strategies are folded away, not lost.
    expect(screen.queryByText("Old test")).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Show" }));
    expect(screen.getByText("Old test")).toBeInTheDocument();
  });

  it("offers a retry when the list cannot be loaded, instead of an empty page", async () => {
    vi.mocked(fetchStrategiesOverview).mockRejectedValue(new Error("down"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not load your strategies/i);
    expect(screen.queryByText("No strategies yet")).not.toBeInTheDocument();
  });

  it("points a new owner to a paper example", async () => {
    vi.mocked(fetchStrategiesOverview).mockResolvedValue({ strategies: [], recent_runs: [] });
    renderPage();
    expect(await screen.findByText("No strategies yet")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /new strategy/i })[0]).toHaveAttribute("href", "/strategies/new");
  });
});
