import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { IndexStrip } from "@/features/market/components/index-strip";
import { fetchIndices } from "@/features/market/api";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/features/market/api", () => ({ fetchIndices: vi.fn() }));

function quote(symbol: string, ltp: number, change: number, pct: number) {
  return { symbol, ltp, prev_close: ltp - change, open: null, high: null, low: null, change, change_pct: pct };
}

const envelope = (data: unknown[]) => ({ data, as_of: "2026-12-14T04:00:00Z", source: "kite", stale: false, warnings: [] });

describe("IndexStrip", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    vi.mocked(fetchIndices).mockResolvedValue(
      envelope([quote("NIFTY 50", 24812.35, 142.6, 0.58), quote("NIFTY BANK", 53406.1, -88.45, -0.17), quote("INDIA VIX", 13.42, -0.31, -2.26)]) as never,
    );
  });

  it("shows each index with its price, a signed change and an arrow", async () => {
    renderWithQueryClient(<IndexStrip />);
    expect(await screen.findByText("24,812.35")).toBeInTheDocument();
    expect(screen.getByText("BANK NIFTY")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: /NIFTY 50 24,812.35, up 142.60 points, 0.58 percent/ })).toBeInTheDocument();
    expect(screen.getByText(/▲0\.58%/)).toBeInTheDocument();
    expect(screen.getByText(/▼0\.17%/)).toBeInTheDocument();
    expect(screen.getByText(/−88\.45/)).toBeInTheDocument();
  });

  it("pins another index for the session and can remove it", async () => {
    const user = userEvent.setup();
    renderWithQueryClient(<IndexStrip />);
    await screen.findByText("24,812.35");
    await user.click(screen.getByRole("button", { name: "Add index to the strip" }));
    vi.mocked(fetchIndices).mockResolvedValue(
      envelope([quote("NIFTY 50", 24812.35, 142.6, 0.58), quote("SENSEX", 81000, 300, 0.37)]) as never,
    );
    await user.click(await screen.findByRole("button", { name: /SENSEX/ }));
    await waitFor(() => expect(fetchIndices).toHaveBeenLastCalledWith(["NIFTY 50", "NIFTY BANK", "INDIA VIX", "SENSEX"], expect.anything()));
    expect(window.sessionStorage.getItem("market.strip.extra")).toBe('["SENSEX"]');

    await user.click(await screen.findByRole("button", { name: "Remove SENSEX from the strip" }));
    expect(window.sessionStorage.getItem("market.strip.extra")).toBe("[]");
  });
});
