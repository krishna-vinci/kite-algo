import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CHAIN, IV_SMILE, OI_PROFILE } from "@/features/options/components/options-fixtures";
import { OptionsChainPage } from "@/features/options/components/options-chain-page";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

const replace = vi.fn();
let search = "";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
  usePathname: () => "/options",
  useSearchParams: () => new URLSearchParams(search),
}));
vi.mock("@/features/market/hooks/use-layout-mode", () => ({ useLayoutMode: () => "wide" }));
vi.mock("@/lib/options/api", () => ({
  startOptionSessions: vi.fn().mockResolvedValue({ status: "ok", watchlist: ["NIFTY"] }),
  fetchOptionSession: vi.fn().mockResolvedValue({ underlying: "NIFTY", expiries: ["2030-10-01", "2030-10-08"], spot_ltp: 25921.8, updated_at: null }),
  fetchOptionExpiries: vi.fn().mockResolvedValue({ underlying: "NIFTY", expiries: ["2030-10-01", "2030-10-08"], spot_ltp: 25921.8, updated_at: null }),
  fetchOptionChain: vi.fn(),
  fetchOptionPcr: vi.fn().mockResolvedValue({ underlying: "NIFTY", expiry: "2030-10-01", value: 1.17, updated_at: null }),
  fetchOptionMaxPain: vi.fn().mockResolvedValue({ underlying: "NIFTY", expiry: "2030-10-01", value: 25900, updated_at: null }),
  fetchOptionOiProfile: vi.fn(),
  fetchOptionIvSmile: vi.fn(),
  fetchReadyMadeStructures: vi.fn().mockResolvedValue(["iron_condor", "buy_call"]),
  previewReadyMade: vi.fn().mockRejectedValue(new Error("no preview in this test")),
}));

import { fetchOptionChain, fetchOptionIvSmile, fetchOptionOiProfile } from "@/lib/options/api";

describe("OptionsChainPage", () => {
  beforeEach(() => {
    search = "";
    replace.mockClear();
    vi.mocked(fetchOptionChain).mockResolvedValue(CHAIN);
    vi.mocked(fetchOptionOiProfile).mockResolvedValue(OI_PROFILE);
    vi.mocked(fetchOptionIvSmile).mockResolvedValue(IV_SMILE);
  });

  it("shows the header figures: ATM IV, straddle with the expected move, PCR and max pain", async () => {
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText("25,921.80")).toBeInTheDocument();
    expect(await screen.findByText("13.0%")).toBeInTheDocument();
    expect(screen.getByText("240.00")).toBeInTheDocument();
    expect(screen.getByText(/±240 pts \(±0\.93%\)/)).toBeInTheDocument();
    expect(screen.getAllByText("1.17").length).toBeGreaterThan(0);
    expect(screen.getAllByText("25,900").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: /1 Oct/ })).toHaveAttribute("aria-pressed", "true");
  });

  it("asks the chain for the strike window in the URL and writes changes back to it", async () => {
    search = "underlying=NIFTY&window=15&cols=oi";
    const user = userEvent.setup();
    renderWithQueryClient(<OptionsChainPage />);
    await waitFor(() => expect(fetchOptionChain).toHaveBeenCalledWith("NIFTY", "2030-10-01", 15));
    expect(await screen.findByRole("button", { name: "OI", pressed: true })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Greeks" }));
    expect(replace).toHaveBeenLastCalledWith("/options?window=15&cols=greeks", { scroll: false });
    await user.click(screen.getByRole("button", { name: /^8 Oct/ }));
    expect(replace).toHaveBeenLastCalledWith(expect.stringContaining("expiry=2030-10-08"), { scroll: false });
  });

  it("asks for a wider window only when the URL does not set one and the screen allows it", async () => {
    renderWithQueryClient(<OptionsChainPage />);
    // jsdom has no layout, so the default of 10 is used.
    await waitFor(() => expect(fetchOptionChain).toHaveBeenCalledWith("NIFTY", "2030-10-01", 10));
  });

  it("builds a trade from clicks, shows its payoff, and will not launch a custom one", async () => {
    search = "builder=1";
    const user = userEvent.setup();
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/tap or hover over a price/i)).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: /^Buy 25,900 call at 130\.00/ }));
    const builder = screen.getByRole("region", { name: "Builder and payoff" });
    expect(within(builder).getByText("Max profit")).toBeInTheDocument();
    expect(within(builder).getByText("No limit")).toBeInTheDocument();
    // One lot of 75 bought at 130: the most it can lose is what was paid.
    expect(within(builder).getAllByText("₹9,750").length).toBeGreaterThan(0);
    expect(within(builder).getByRole("img", { name: /Profit and loss at expiry and today/ })).toBeInTheDocument();
    // A recognised trade is named; it still needs the plan or intuition tag before it can go.
    expect(within(builder).getAllByText("Buy a call").length).toBeGreaterThan(0);
    expect(within(builder).getByText(/Choose Plan or Intuition/)).toBeInTheDocument();
    // Legs that make no known structure are Custom, and cannot be launched yet.
    await user.click(screen.getByRole("button", { name: /^Sell 26,000 put at 170\.00/ }));
    expect(within(builder).getByText("Custom")).toBeInTheDocument();
    expect(within(builder).getByText(/Custom trades cannot be launched yet/)).toBeInTheDocument();
    expect(within(builder).getByRole("button", { name: "Trade on practice" })).toBeDisabled();
  });

  it("nets B and S on the same contract like a position", async () => {
    search = "builder=1";
    const user = userEvent.setup();
    renderWithQueryClient(<OptionsChainPage />);
    const buy = await screen.findByRole("button", { name: /^Buy 25,900 call at 130\.00/ });
    const sell = screen.getByRole("button", { name: /^Sell 25,900 call at 130\.00/ });
    const builder = () => screen.getByRole("region", { name: "Builder and payoff" });
    await user.click(buy);
    await user.click(buy);
    expect(within(builder()).getByText("2 lots")).toBeInTheDocument();
    await user.click(sell);
    expect(within(builder()).getByText("1 lot")).toBeInTheDocument();
    await user.click(sell);
    expect(within(builder()).queryByText(/^\d+ lots?$/)).not.toBeInTheDocument();
    await user.click(sell);
    expect(within(builder()).getByRole("button", { name: /25,900 call: change to bought/ })).toBeInTheDocument();
    expect(within(builder()).getByText("Net credit")).toBeInTheDocument();
  });

  it("shows a stale chain with its warning and still shows the rows", async () => {
    vi.mocked(fetchOptionChain).mockResolvedValue({ ...CHAIN, stale: true, warnings: ["Kite prices are delayed"], updated_at: "2026-12-14T04:00:00Z" });
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText("Kite prices are delayed")).toBeInTheDocument();
    expect(screen.getAllByText(/Stale/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("25,900").length).toBeGreaterThan(0);
  });

  it("explains an empty chain and offers a retry on an error", async () => {
    vi.mocked(fetchOptionChain).mockResolvedValue({ ...CHAIN, chain: [], strikes: [] });
    const { unmount } = renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/Prices are on their way/)).toBeInTheDocument();
    unmount();
    vi.mocked(fetchOptionChain).mockRejectedValue(new Error("boom"));
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
