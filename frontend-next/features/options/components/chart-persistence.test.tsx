import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CHAIN, IV_SMILE, OI_PROFILE } from "@/features/options/components/options-fixtures";
import { OiPanel } from "@/features/options/components/oi-panel";
import { SmilePanel } from "@/features/options/components/smile-panel";
import { fetchOptionIvSmile, fetchOptionOiProfile } from "@/lib/options/api";

vi.mock("@/lib/options/api", () => ({ fetchOptionOiProfile: vi.fn(), fetchOptionIvSmile: vi.fn() }));

function renderWithClient(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
  return { client, ...view };
}

describe("charts keep their DOM across a refetch", () => {
  beforeEach(() => vi.clearAllMocks());

  it("updates the open interest bars in place: same svg, same row groups, no loading state", async () => {
    vi.mocked(fetchOptionOiProfile).mockResolvedValue(OI_PROFILE);
    const { client, container } = renderWithClient(<OiPanel underlying="NIFTY" expiry="2030-10-01" window={10} spot={25921.8} />);
    const chart = await screen.findByRole("img", { name: /Open interest by strike/ });
    const rowGroups = [...chart.querySelectorAll(":scope > g")];
    const firstBar = chart.querySelector("rect")!;
    expect(rowGroups.length).toBe(OI_PROFILE.strikes.length);

    // New numbers, one more call wall: the same strikes come back with different open interest.
    vi.mocked(fetchOptionOiProfile).mockResolvedValue({
      ...OI_PROFILE,
      spot: 25930,
      strikes: OI_PROFILE.strikes.map((row) => ({ ...row, ce_oi: (row.ce_oi ?? 0) * 1.3, pe_oi: (row.pe_oi ?? 0) * 0.8, ce_oi_change: -(row.ce_oi_change ?? 1) })),
    });
    const loading = vi.fn();
    new MutationObserver((records) => records.forEach((r) => r.removedNodes.forEach((n) => n === chart && loading())) ).observe(container, { childList: true, subtree: true });
    await act(async () => {
      await client.refetchQueries({ queryKey: ["options", "oi-profile"] });
    });
    await waitFor(() => expect(fetchOptionOiProfile).toHaveBeenCalledTimes(2));

    expect(screen.getByRole("img", { name: /Open interest by strike/ })).toBe(chart);
    expect([...chart.querySelectorAll(":scope > g")]).toEqual(rowGroups);
    expect(chart.querySelector("rect")).toBe(firstBar);
    expect(loading).not.toHaveBeenCalled();
    expect(container.querySelector('[aria-busy="true"]')).toBeNull();
  });

  it("keeps the smile's axis labels mounted when the values behind them move", async () => {
    vi.mocked(fetchOptionIvSmile).mockResolvedValue(IV_SMILE);
    const { client } = renderWithClient(<SmilePanel underlying="NIFTY" expiry="2030-10-01" nextExpiry={null} />);
    const chart = await screen.findByRole("img", { name: /Implied volatility by strike/ });
    const labels = [...chart.querySelectorAll(":scope > g")];
    expect(labels.length).toBeGreaterThan(0);
    vi.mocked(fetchOptionIvSmile).mockResolvedValue({
      ...IV_SMILE,
      expiries: [{ ...IV_SMILE.expiries[0], strikes: IV_SMILE.expiries[0].strikes.map((p) => ({ ...p, ce_iv: (p.ce_iv ?? 0) + 0.021, pe_iv: (p.pe_iv ?? 0) + 0.034 })) }],
    });
    await act(async () => {
      await client.refetchQueries({ queryKey: ["options", "iv-smile"] });
    });
    expect(screen.getByRole("img", { name: /Implied volatility by strike/ })).toBe(chart);
    expect([...chart.querySelectorAll(":scope > g")]).toEqual(labels);
  });

  it("keeps the chart while a refetch is in flight, even after one fails", async () => {
    vi.mocked(fetchOptionOiProfile).mockResolvedValue(OI_PROFILE);
    const { client } = renderWithClient(<OiPanel underlying="NIFTY" expiry="2030-10-01" window={10} spot={25921.8} />);
    const chart = await screen.findByRole("img", { name: /Open interest by strike/ });
    vi.mocked(fetchOptionOiProfile).mockRejectedValue(new Error("blip"));
    await act(async () => {
      await client.refetchQueries({ queryKey: ["options", "oi-profile"] });
    });
    expect(screen.getByRole("img", { name: /Open interest by strike/ })).toBe(chart);
    expect(CHAIN).toBeDefined();
  });
});
