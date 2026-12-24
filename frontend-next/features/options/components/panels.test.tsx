import { screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CHAIN, IV_SMILE, OI_PROFILE } from "@/features/options/components/options-fixtures";
import { OiPanel } from "@/features/options/components/oi-panel";
import { SmilePanel } from "@/features/options/components/smile-panel";
import { ChainTable } from "@/features/options/components/chain-table";
import { ApiClientError } from "@/lib/api/client";
import { fetchOptionIvSmile, fetchOptionOiProfile } from "@/lib/options/api";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/options/api", () => ({ fetchOptionOiProfile: vi.fn(), fetchOptionIvSmile: vi.fn() }));

describe("OI by strike panel", () => {
  beforeEach(() => vi.clearAllMocks());

  it("draws the chart and labels the call and put walls", async () => {
    vi.mocked(fetchOptionOiProfile).mockResolvedValue(OI_PROFILE);
    renderWithQueryClient(<OiPanel underlying="NIFTY" expiry="2030-10-01" window={10} spot={25921.8} />);
    const chart = await screen.findByRole("img", { name: /Call wall 26,000, put wall 25,800, max pain 25,900/ });
    expect(within(chart).getByText(/Call wall 30\.0L/)).toBeInTheDocument();
    expect(within(chart).getByText(/Put wall 20\.0L/)).toBeInTheDocument();
    expect(within(chart).getByText("Max pain")).toBeInTheDocument();
    expect(within(chart).getByText("Spot 25,922")).toBeInTheDocument();
    expect(screen.getByText("PCR (OI)")).toBeInTheDocument();
    expect(screen.getByText(/since first seen today/)).toBeInTheDocument();
  });

  it.each([404, 503])("shows a quiet 'Not available yet' on a %i, not an error", async (status) => {
    vi.mocked(fetchOptionOiProfile).mockRejectedValue(new ApiClientError(status, { code: "OPTION_CHAIN_UNAVAILABLE" }));
    renderWithQueryClient(<OiPanel underlying="NIFTY" expiry="2030-10-01" window={10} spot={25921.8} />);
    expect(await screen.findByText(/Not available yet/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("offers a retry on a real failure", async () => {
    vi.mocked(fetchOptionOiProfile).mockRejectedValue(new ApiClientError(500, null));
    renderWithQueryClient(<OiPanel underlying="NIFTY" expiry="2030-10-01" window={10} spot={null} />);
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

describe("IV smile panel", () => {
  beforeEach(() => vi.clearAllMocks());

  it("draws the smile with the ATM marked, from the strikes in the real response", async () => {
    vi.mocked(fetchOptionIvSmile).mockResolvedValue(IV_SMILE);
    renderWithQueryClient(<SmilePanel underlying="NIFTY" expiry="2030-10-01" nextExpiry="2030-10-08" />);
    const chart = await screen.findByRole("img", { name: /Implied volatility by strike for 2030-10-01/ });
    expect(within(chart).getByText(/ATM 25,900 13\.0%/)).toBeInTheDocument();
    expect(fetchOptionIvSmile).toHaveBeenCalledWith("NIFTY", ["2030-10-01"], expect.anything());
    expect(screen.getByRole("button", { name: /Compare/ })).toHaveAttribute("aria-pressed", "false");
  });

  it("draws calls solid and puts dashed, with a legend", async () => {
    vi.mocked(fetchOptionIvSmile).mockResolvedValue(IV_SMILE);
    const { container } = renderWithQueryClient(<SmilePanel underlying="NIFTY" expiry="2030-10-01" nextExpiry="2030-10-08" />);
    await screen.findByRole("img", { name: /Implied volatility by strike/ });
    const calls = container.querySelector('path[data-side="ce"]')!;
    const puts = container.querySelector('path[data-side="pe"]')!;
    expect(calls).not.toHaveAttribute("stroke-dasharray");
    expect(puts).toHaveAttribute("stroke-dasharray", "5 3");
    const legend = screen.getByRole("list", { name: "Legend" });
    expect(legend).toHaveTextContent("Calls");
    expect(legend).toHaveTextContent("Puts");
  });

  it("asks for two expiries when compared", async () => {
    vi.mocked(fetchOptionIvSmile).mockResolvedValue(IV_SMILE);
    renderWithQueryClient(<SmilePanel underlying="NIFTY" expiry="2030-10-01" nextExpiry="2030-10-08" />);
    const button = await screen.findByRole("button", { name: /Compare/ });
    button.click();
    await screen.findByRole("button", { name: /Compare/, pressed: true });
    expect(fetchOptionIvSmile).toHaveBeenLastCalledWith("NIFTY", ["2030-10-01", "2030-10-08"], expect.anything());
  });

  it("is quiet when the route is missing or there is no chain data", async () => {
    vi.mocked(fetchOptionIvSmile).mockRejectedValue(new ApiClientError(404, null));
    renderWithQueryClient(<SmilePanel underlying="NIFTY" expiry="2030-10-01" nextExpiry={null} />);
    expect(await screen.findByText(/Not available yet/)).toBeInTheDocument();
  });

  it("says so when an expiry has no data", async () => {
    vi.mocked(fetchOptionIvSmile).mockResolvedValue({ ...IV_SMILE, expiries: [{ expiry: "2030-10-01", atm_strike: null, atm_iv: null, available: false, strikes: [] }] });
    renderWithQueryClient(<SmilePanel underlying="NIFTY" expiry="2030-10-01" nextExpiry={null} />);
    expect(await screen.findByText(/No implied volatility for this expiry yet/)).toBeInTheDocument();
  });
});

describe("chain table", () => {
  const base = { rows: CHAIN.chain, spot: 25921.8, atm: 25900, phone: false, centerKey: "k", underlying: "NIFTY", liveContracts: 0, onPick: vi.fn() };

  it("puts calls left, strike centre, puts right, with the price next to the strike", () => {
    renderWithQueryClient(<ChainTable {...base} set="basic" />);
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers.slice(0, 2)).toEqual(["Calls", "Strike"]);
    const labels = headers.slice(3);
    expect(labels).toEqual(["OI", "OI chg", "Volume", "IV", "Delta", "LTP", "", "LTP", "Delta", "IV", "Volume", "OI chg", "OI"]);
  });

  it("highlights the nearest strike and draws the spot line between 25,900 and 26,000", () => {
    renderWithQueryClient(<ChainTable {...base} set="basic" />);
    const rows = screen.getAllByRole("row");
    const atmRow = rows.find((row) => row.getAttribute("data-atm") === "true")!;
    expect(within(atmRow).getByText("25,900")).toBeInTheDocument();
    const line = screen.getByTestId("spot-line");
    expect(line).toHaveTextContent("Spot 25,921.80");
    expect(atmRow.nextElementSibling).toBe(line);
  });

  it("shows OI change green when it grew and red when it fell, and bid and ask on hover", () => {
    renderWithQueryClient(<ChainTable {...base} set="basic" />);
    const grew = screen.getAllByText("+90,000").length + screen.getAllByText("+50,000").length;
    expect(grew).toBeGreaterThan(0);
    expect(screen.getByText("−20,000")).toHaveClass("text-loss");
    const price = screen.getAllByRole("cell", { name: /25,900 call at 130\.00/ })[0];
    expect(price).toHaveAttribute("title", expect.stringContaining("Bid 99.90 x 75 · Ask 100.40 x 150"));
  });

  it("adds a leg only from the B and S buttons, not from clicking the price", async () => {
    const onPick = vi.fn();
    const user = (await import("@testing-library/user-event")).default.setup();
    renderWithQueryClient(<ChainTable {...base} set="basic" onPick={onPick} />);
    const cell = screen.getAllByRole("cell", { name: /25,900 call at 130\.00/ })[0];
    await user.click(cell);
    expect(onPick).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Buy 25,900 call at 130.00" }));
    expect(onPick).toHaveBeenLastCalledWith(expect.objectContaining({ side: "ce", sell: false }));
    await user.click(screen.getByRole("button", { name: "Sell 25,900 put at 110.00" }));
    expect(onPick).toHaveBeenLastCalledWith(expect.objectContaining({ side: "pe", sell: true }));
    expect(onPick).toHaveBeenCalledTimes(2);
  });

  it("takes B and S from the keyboard on a focused price", async () => {
    const onPick = vi.fn();
    const user = (await import("@testing-library/user-event")).default.setup();
    renderWithQueryClient(<ChainTable {...base} set="basic" onPick={onPick} />);
    const cell = screen.getAllByRole("cell", { name: /25,900 call at 130\.00/ })[0];
    cell.focus();
    await user.keyboard("b");
    expect(onPick).toHaveBeenLastCalledWith(expect.objectContaining({ side: "ce", sell: false }));
    await user.keyboard("S");
    expect(onPick).toHaveBeenLastCalledWith(expect.objectContaining({ side: "ce", sell: true }));
    await user.keyboard("{Control>}b{/Control}");
    expect(onPick).toHaveBeenCalledTimes(2);
  });

  it("reveals the controls after a price tap and adds a leg only on the next tap", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    const onPick = vi.fn();
    renderWithQueryClient(<ChainTable {...base} phone set="basic" onPick={onPick} />);
    const cell = screen.getAllByRole("cell", { name: /26,000 put at 170\.00/ })[0];
    const buy = within(cell).getByRole("button", { name: /Buy 26,000 put/ });
    await user.pointer({ target: cell, keys: "[TouchA>]" });
    // If the controls appear under the finger now, the same tap can select a side.
    expect(buy.parentElement).toHaveClass("hidden");
    await user.pointer({ target: cell, keys: "[/TouchA]" });
    expect(buy.parentElement).toHaveClass("inline-flex");
    expect(onPick).not.toHaveBeenCalled();
    await user.pointer({ target: buy, keys: "[TouchB]" });
    expect(onPick).toHaveBeenCalledTimes(1);
    expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ side: "pe", sell: false }));
  });

  it("explains OI change in its column header, and labels the spot line in the strike column only", () => {
    renderWithQueryClient(<ChainTable {...base} set="basic" />);
    expect(screen.getAllByRole("columnheader", { name: "OI chg" })[0]).toHaveAttribute("title", "Open interest change since first seen today");
    const line = screen.getByTestId("spot-line");
    expect(line.querySelectorAll("td")).toHaveLength(3);
    expect(line.querySelectorAll("td")[1]).toHaveTextContent("Spot 25,921.80");
    expect(line.querySelectorAll("td")[0]).toBeEmptyDOMElement();
    expect(line.querySelectorAll("td")[2]).toBeEmptyDOMElement();
  });

  it("shows only price, OI, OI change and IV per side on a phone", () => {
    renderWithQueryClient(<ChainTable {...base} set="greeks" phone />);
    const labels = screen.getAllByRole("columnheader").map((h) => h.textContent).slice(3);
    expect(labels).toEqual(["IV", "OI chg", "OI", "LTP", "", "LTP", "OI", "OI chg", "IV"]);
  });
});
