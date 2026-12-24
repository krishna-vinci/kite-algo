import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CHAIN, IV_SMILE, OI_PROFILE } from "@/features/options/components/options-fixtures";
import { OptionsChainPage } from "@/features/options/components/options-chain-page";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

const replace = vi.fn();
let search = "";
let layout = "wide";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
  usePathname: () => "/options",
  useSearchParams: () => new URLSearchParams(search),
}));
vi.mock("@/features/market/hooks/use-layout-mode", () => ({ useLayoutMode: () => layout }));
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

import {
  fetchOptionChain,
  fetchOptionExpiries,
  fetchOptionIvSmile,
  fetchOptionOiProfile,
  fetchOptionSession,
  startOptionSessions,
} from "@/lib/options/api";

const SESSION = { underlying: "NIFTY", expiries: ["2030-10-01", "2030-10-08"], spot_ltp: 25921.8, updated_at: null };

/** Lets a test change the URL and have the page read it, as a navigation would. */
function Harness() {
  const [, navigate] = useState(0);
  return (
    <>
      <button type="button" onClick={() => navigate((n) => n + 1)}>
        Navigate
      </button>
      <OptionsChainPage />
    </>
  );
}

describe("OptionsChainPage", () => {
  beforeEach(() => {
    search = "";
    layout = "wide";
    replace.mockClear();
    vi.mocked(startOptionSessions).mockReset().mockResolvedValue({ status: "ok", watchlist: ["NIFTY"] } as never);
    vi.mocked(fetchOptionSession).mockReset().mockResolvedValue(SESSION as never);
    vi.mocked(fetchOptionExpiries).mockReset().mockResolvedValue(SESSION as never);
    vi.mocked(fetchOptionChain).mockClear();
    vi.mocked(fetchOptionOiProfile).mockClear();
    vi.mocked(fetchOptionIvSmile).mockClear();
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

  it("stops at a failed start, asks nothing without an expiry, and starts again only when told to", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOptionSession).mockResolvedValue(null as never);
    vi.mocked(startOptionSessions).mockRejectedValue(new Error("down"));
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/could not be started/)).toBeInTheDocument();
    expect(startOptionSessions).toHaveBeenCalledTimes(1);
    expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(1);
    for (const read of [fetchOptionChain, fetchOptionOiProfile, fetchOptionIvSmile]) expect(read).not.toHaveBeenCalled();

    vi.mocked(startOptionSessions).mockResolvedValue({ status: "ok", watchlist: ["NIFTY"] } as never);
    vi.mocked(fetchOptionSession).mockResolvedValue(SESSION as never);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("button", { name: /^Buy 25,900 call/ })).toBeInTheDocument();
    expect(startOptionSessions).toHaveBeenCalledTimes(2);
  });

  it("does not wait forever when a start succeeds but no session appears", async () => {
    vi.mocked(fetchOptionSession).mockResolvedValue(null as never);
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/are not ready yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(startOptionSessions).toHaveBeenCalledTimes(1);
  });

  it("retries a failed session read without starting a session", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOptionSession).mockRejectedValue(new Error("down"));
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
    vi.mocked(fetchOptionSession).mockResolvedValue(SESSION as never);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("button", { name: /^Buy 25,900 call/ })).toBeInTheDocument();
    expect(startOptionSessions).not.toHaveBeenCalled();
  });

  it("tells a confirmed empty expiry list from one that failed to load", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOptionSession).mockResolvedValue({ ...SESSION, expiries: [] } as never);
    vi.mocked(fetchOptionExpiries).mockResolvedValue({ ...SESSION, expiries: [] } as never);
    const { unmount } = renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/No expiries are listed/)).toBeInTheDocument();
    expect(fetchOptionChain).not.toHaveBeenCalled();
    vi.mocked(fetchOptionExpiries).mockResolvedValue(SESSION as never);
    await user.click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByRole("button", { name: /^Buy 25,900 call/ })).toBeInTheDocument();
    unmount();

    vi.mocked(fetchOptionExpiries).mockRejectedValue(new Error("down"));
    renderWithQueryClient(<OptionsChainPage />);
    expect(await screen.findByText(/Expiries for .* could not be loaded/)).toBeInTheDocument();
    expect(screen.queryByText(/No expiries are listed/)).not.toBeInTheDocument();
  });

  it("counts the picked legs on a phone and jumps to the draft", async () => {
    layout = "phone";
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const user = userEvent.setup();
    renderWithQueryClient(<OptionsChainPage />);
    const buy = await screen.findByRole("button", { name: /^Buy 25,900 call at 130\.00/ });
    expect(screen.queryByRole("button", { name: "Review draft" })).not.toBeInTheDocument();
    await user.click(buy);
    expect(screen.getByText("1 leg selected")).toHaveAttribute("role", "status");
    await user.click(screen.getByRole("button", { name: /^Sell 26,000 call at 80\.00/ }));
    expect(screen.getByText("2 legs selected")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Review draft" }));
    const draft = screen.getByRole("group", { name: "Draft trade" });
    expect(scroll).toHaveBeenCalled();
    expect(draft).toHaveFocus();
    expect(within(draft).getByRole("button", { name: /25,900 call: change to/ })).toBeInTheDocument();
    expect(within(draft).getByRole("button", { name: /26,000 call: change to/ })).toBeInTheDocument();
  });

  it("keeps the draft when another index fails to start, and never shows the old chain under it", async () => {
    layout = "phone";
    const user = userEvent.setup();
    renderWithQueryClient(<Harness />);
    await user.click(await screen.findByRole("button", { name: /^Buy 25,900 call/ }));
    expect(screen.getByText("1 leg selected")).toBeInTheDocument();

    vi.mocked(fetchOptionSession).mockImplementation((async (name: string) => (name === "NIFTY" ? SESSION : null)) as never);
    vi.mocked(startOptionSessions).mockRejectedValue(new Error("down"));
    search = "underlying=BANKNIFTY";
    await user.click(screen.getByRole("button", { name: "Navigate" }));
    expect(await screen.findByText(/could not be started/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Buy 25,900 call/ })).not.toBeInTheDocument();

    search = "";
    await user.click(screen.getByRole("button", { name: "Navigate" }));
    expect(await screen.findByText("1 leg selected")).toBeInTheDocument();
  });
});
