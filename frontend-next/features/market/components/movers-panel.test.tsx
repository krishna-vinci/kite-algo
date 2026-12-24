import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MoversPanel, topShare, type TopShare } from "@/features/market/components/movers-panel";
import type { MoverStock, MoversData, MoversPeriod } from "@/features/market/types";

const state = vi.hoisted(() => ({ movers: {} as Record<string, unknown> }));
vi.mock("@/features/market/hooks/use-market-queries", () => ({ useMovers: () => state.movers }));
vi.mock("@/features/market/hooks/use-live-movers", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/market/hooks/use-live-movers")>()),
  useLiveMovers: (data: unknown) => data,
}));
vi.mock("@/features/market/hooks/use-theme-name", () => ({ useThemeName: () => "dark" }));
vi.mock("@/features/market/components/treemap", () => ({
  Treemap: ({ heatCap }: { heatCap: number }) => <p data-heat-cap={heatCap}>Treemap chart</p>,
}));

const stock = (symbol: string, points: number | null, weight_pct: number | null = 12.5): MoverStock => ({
  symbol, sector: "Banks", weight_pct, ltp: 100, prev_close: 100, change_pct: 0, points,
});

// Added 100 (top three 90), taken 10 (top three 8). The net move is 90, so a share of net would read 100%.
const STOCKS = [
  stock("HDFCBANK", 40), stock("RELIANCE", 30), stock("INFY", 20), stock("LT", 10),
  stock("TCS", -4), stock("ITC", -2), stock("SBIN", -2), stock("WIPRO", -2),
];

function setMovers(stocks: MoverStock[], over: Partial<MoversData> = {}, query: Record<string, unknown> = {}) {
  const data: MoversData = {
    index: "NIFTY 50", index_ltp: 25090, index_prev_close: 25000, index_change_points: 90, residual_points: 0, period: "1D",
    stocks, sectors: [], breadth: { advancers: 4, decliners: 4, unchanged: 0 }, ...over,
  };
  state.movers = { data, asOf: undefined, source: "kite", stale: false, warnings: [], error: null, isLoading: false, isFetching: false, refetch: vi.fn(), ...query };
}

function show({ indexName = "NIFTY 50", period = "1D" as MoversPeriod, compact = false } = {}) {
  render(
    <MoversPanel indexName={indexName} view="treemap" onView={vi.fn()} period={period} onPeriod={vi.fn()} selected={null} onSelect={vi.fn()} compact={compact} />,
  );
}

const button = () => screen.getByRole("button", { expanded: false });
const openDetail = async () => {
  await userEvent.setup().click(button());
  return screen.getByRole("group", { name: "Top 3 share" });
};

describe("topShare", () => {
  const result = (stocks: MoverStock[]) => topShare(stocks) as TopShare;

  it("measures each side against its own total, not the net move", () => {
    const { up, down } = result(STOCKS);
    expect(up.sharePct).toBeCloseTo(90);
    expect(down.sharePct).toBeCloseTo(80);
    expect(up.top.map((s) => s.symbol)).toEqual(["HDFCBANK", "RELIANCE", "INFY"]);
    expect(down.total).toBeCloseTo(-10);
  });

  it("still answers when the two sides cancel out", () => {
    const even = result([stock("A", 5, 50), stock("B", -5, 50)]);
    expect(even.up.sharePct).toBeCloseTo(100);
    expect(even.down.sharePct).toBeCloseTo(100);
  });

  it("gives no share for an empty or negligible side", () => {
    const flat = result([stock("A", 0.04, 50), stock("B", 0, 50)]);
    expect(flat.up).toMatchObject({ count: 1, sharePct: null });
    expect(flat.down).toMatchObject({ count: 0, sharePct: null });
  });

  it("refuses thin coverage, missing weights and weights that add up to too much", () => {
    expect(topShare([stock("A", 5, 60), stock("B", null, 40)])).toMatch(/cover 60\.0% of the index/);
    expect(topShare([stock("A", 5, 90), stock("B", 5, null)])).toMatch(/cover 90\.0% of the index/);
    expect(topShare([stock("A", 5, 60), stock("B", 5, 60)])).toMatch(/add up to 120\.0%/);
    expect(topShare([])).toMatch(/cover 0\.0%/);
  });
});

describe("MoversPanel top 3 share", () => {
  beforeEach(() => setMovers(STOCKS));

  it("shows both shares beside breadth, and the names and points only when opened", async () => {
    show();
    expect(screen.getByText("Treemap chart")).toBeInTheDocument();
    expect(screen.getByText("▲ 4")).toBeInTheDocument();
    expect(button()).toHaveTextContent(/90%.*80%/);
    expect(screen.queryByText("HDFCBANK")).not.toBeInTheDocument();

    const detail = await openDetail();
    expect(within(detail).getByText("3 of 4 stocks adding: 90% of +100.0 pts")).toBeInTheDocument();
    expect(within(detail).getByText("3 of 4 stocks taking: 80% of −10.0 pts")).toBeInTheDocument();
    expect(within(detail).getByText("HDFCBANK")).toBeInTheDocument();
    expect(within(detail).getByText("+40.0 pts")).toBeInTheDocument();
    expect(within(detail).queryByText("LT")).not.toBeInTheDocument();
    expect(detail).toHaveTextContent("NIFTY 50, 1D. Estimated points");
    expect(detail).not.toHaveTextContent("Partial");

    await userEvent.setup().click(screen.getByRole("button", { expanded: true }));
    expect(screen.queryByRole("group", { name: "Top 3 share" })).not.toBeInTheDocument();
  });

  it("keeps the leaders list and the same readout on a phone", () => {
    show({ compact: true });
    expect(screen.getByText("Adding points")).toBeInTheDocument();
    expect(screen.getByText("Taking points")).toBeInTheDocument();
    expect(button()).toHaveTextContent(/90%.*80%/);
  });

  it("marks partial coverage before and after opening", async () => {
    setMovers([stock("A", 5, 57), stock("B", -5, 40), stock("C", null, 3)]);
    show();
    expect(button()).toHaveTextContent("partial");
    const detail = await openDetail();
    expect(detail).toHaveTextContent("Partial: covers 97.0% of index weight, 1 stock left out.");
    expect(detail).toHaveTextContent("Only 1 stock is adding points.");
  });

  it.each([
    ["stale prices", { stale: true }],
    ["a failed refresh", { error: new Error("down") }],
  ])("gives no share for %s", async (_name, query) => {
    setMovers(STOCKS, {}, query);
    show();
    expect(button()).toHaveTextContent("not available");
    expect(await openDetail()).toHaveTextContent("Not worked out from old prices");
  });

  it.each([
    ["index", { indexName: "NIFTY BANK" }, "Loading NIFTY BANK, 1D."],
    ["period", { period: "1W" as MoversPeriod }, "Loading NIFTY 50, 1W."],
  ])("never labels the previous %s as the new one", async (_name, props, text) => {
    show(props);
    expect(button()).toHaveTextContent("not available");
    const detail = await openDetail();
    expect(detail).toHaveTextContent(text);
    expect(detail).not.toHaveTextContent("HDFCBANK");
  });

  it("keeps the no-weights message, with no share, when the index is unweighted", () => {
    setMovers(STOCKS.map((s) => ({ ...s, weight_pct: null, points: null })));
    show();
    expect(screen.getByText(/No index weights for NIFTY 50/)).toBeInTheDocument();
    expect(screen.queryByText("Top 3 share")).not.toBeInTheDocument();
  });

  it("gives the stocks a minimum height only while the detail is open", async () => {
    show();
    const box = screen.getByText("Treemap chart").parentElement;
    expect(box).toHaveClass("min-h-0");
    await openDetail();
    expect(screen.getByText("Treemap chart").parentElement).toBe(box); // same element: the chart is not remounted
    expect(box).toHaveClass("min-h-28");
    expect(box).not.toHaveClass("min-h-0");
    expect(box?.parentElement).toHaveClass("overflow-y-auto");
  });
});

describe("MoversPanel while the previous data is still shown", () => {
  it("shows the start date, warnings and colour scale of the chosen period only", () => {
    setMovers(STOCKS, { period: "1W", period_start: "2026-12-18" }, { warnings: ["Two quotes are missing"] });
    show({ period: "1W" });
    expect(screen.getByText("since 18 Dec")).toBeInTheDocument();
    expect(screen.getByText("Two quotes are missing")).toBeInTheDocument();
  });

  it("drops the old start date and warnings, and keeps the old colour scale with the old stocks", () => {
    setMovers(STOCKS, { period: "1W", period_start: "2026-12-18" }, { warnings: ["Two quotes are missing"] });
    show({ period: "1Y" });
    expect(screen.queryByText(/since/)).not.toBeInTheDocument();
    expect(screen.queryByText("Two quotes are missing")).not.toBeInTheDocument();
    expect(screen.getByText("Treemap chart")).toHaveAttribute("data-heat-cap", "5");
  });

  it.each([
    ["unweighted", STOCKS.map((s) => ({ ...s, weight_pct: null, points: null }))],
    ["empty", []],
  ])("does not say the new index has no weights because the previous one was %s", (_name, stocks) => {
    setMovers(stocks, { index: "NIFTY BANK" });
    show({ indexName: "NIFTY 50" });
    expect(screen.queryByText(/No index weights/)).not.toBeInTheDocument();
    expect(screen.queryByText("Treemap chart")).not.toBeInTheDocument();
  });
});
