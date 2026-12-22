import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { StrategyReports, istStamp, type StrategyReport } from "@/features/strategies/components/strategy-reports";

const api = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ apiFetch: api.apiFetch }));

const report = (over: Partial<StrategyReport> = {}): StrategyReport => ({
  title: "Rebalance check",
  summary: "Two names are above their target weight.",
  metrics: { drift_pct: 3.25, needs_action: true, note: null },
  rows: [
    { symbol: "INFY", target: 10, current: 13.5, flagged: true },
    { symbol: "TCS", target: 10, current: null, flagged: false },
  ],
  series: { drift: [1, 2.5, 2, 3.25], flat: [4, 4, 4] },
  decision_id: "dec-12345678901",
  recorded_at: "2026-12-21T04:42:00Z",
  job_id: "job-12345678901",
  run_id: "run-12345678901",
  version_id: "ver-12345678901",
  mode: "paper",
  ...over,
});

function renderReports(props: Partial<Parameters<typeof StrategyReports>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ui = (p: typeof props) => (
    <QueryClientProvider client={client}>
      <StrategyReports strategyId="s 1" mode="paper" {...p} />
    </QueryClientProvider>
  );
  const view = render(ui(props));
  return { ...view, again: (p: typeof props) => view.rerender(ui(p)) };
}

beforeEach(() => { api.apiFetch.mockReset(); });
afterEach(cleanup);

describe("StrategyReports", () => {
  it("shows reports as strategy commentary with an IST timestamp, bounded figures, a table and independent charts", async () => {
    api.apiFetch.mockResolvedValue({ reports: [report()] });
    renderReports({ jobId: "j1" });

    expect(await screen.findByText("Rebalance check")).toBeTruthy();
    expect(api.apiFetch).toHaveBeenCalledWith("/api/platform/strategies/s%201/reports?mode=paper&job_id=j1");
    expect(screen.getByText("Strategy commentary")).toBeTruthy();
    expect(screen.getByText(/Check holdings and trades/)).toBeTruthy();
    expect(screen.getByText(/Recorded .*10:12 IST/)).toBeTruthy();
    expect(screen.getByText("Two names are above their target weight.")).toBeTruthy();

    expect(screen.getByText("3.25")).toBeTruthy();
    expect(screen.getAllByText("Yes").length).toBeGreaterThan(0); // booleans read as words
    expect(screen.queryByText("true")).toBeNull();
    const table = screen.getByRole("table", { name: /rows recorded by the strategy/ });
    expect(within(table).getByText("INFY")).toBeTruthy();
    expect(within(table).getByText("13.5")).toBeTruthy();
    expect(within(table).getAllByText("—").length).toBeGreaterThan(0); // null is unknown, not zero

    const drift = screen.getByRole("img", { name: /drift: 4 values, from 1 to 3.25, lowest 1, highest 3.25/ });
    expect(drift.getAttribute("viewBox")).toBe("0 0 120 36");
    expect(screen.getByRole("img", { name: /flat: 3 values/ })).toBeTruthy();
    expect(screen.getByText(/recorded sequence/)).toBeTruthy();
    expect(screen.getByText(/Run run-1234… · job job-1234… · version ver-1234… · decision dec-1234…/)).toBeTruthy();
  });

  it("keeps recorded execution separate and leaves uncertain quantities unknown", async () => {
    api.apiFetch.mockResolvedValue({ reports: [report()], execution: [
      { symbol: "XYZ", side: "BUY", requested_quantity: 7, filled_quantity: null, pending_quantity: null,
        status: "unknown", recorded_at: "2026-12-21T04:42:00Z" },
    ] });
    renderReports();
    const summary = await screen.findByText("Recorded execution · 1 step");
    summary.click();
    const table = within(screen.getByRole("table", { name: "Execution records for this run" }));
    expect(table.getByText("XYZ")).toBeTruthy();
    expect(table.getByText("unknown")).toBeTruthy();
    expect(table.getAllByText("—")).toHaveLength(2);
  });

  it("renders nothing when there are no reports, on error and while loading", async () => {
    api.apiFetch.mockResolvedValue({ reports: [] });
    const empty = renderReports();
    await waitFor(() => expect(api.apiFetch).toHaveBeenCalled());
    expect(empty.container.innerHTML).toBe("");
    cleanup();

    api.apiFetch.mockRejectedValue(new Error("boom"));
    const failed = renderReports();
    await waitFor(() => expect(api.apiFetch).toHaveBeenCalledTimes(2));
    expect(failed.container.innerHTML).toBe("");
    cleanup();

    api.apiFetch.mockReturnValue(new Promise(() => undefined));
    expect(renderReports().container.innerHTML).toBe("");
  });

  it("does not fetch until the mode is a known one, and refetches per mode", async () => {
    api.apiFetch.mockResolvedValue({ reports: [report()] });
    const view = renderReports({ mode: undefined });
    await Promise.resolve();
    expect(api.apiFetch).not.toHaveBeenCalled();

    view.again({ mode: "bogus" });
    expect(api.apiFetch).not.toHaveBeenCalled();

    view.again({ mode: "live" });
    await screen.findByText("Rebalance check");
    view.again({ mode: "dry_run" });
    await waitFor(() => expect(api.apiFetch).toHaveBeenCalledTimes(2));
    expect(api.apiFetch.mock.calls.map(([url]) => url)).toEqual([
      "/api/platform/strategies/s%201/reports?mode=live",
      "/api/platform/strategies/s%201/reports?mode=dry_run",
    ]);
  });

  it("caps the table, keeps the newest reports up front and treats text as text", async () => {
    const rows = Array.from({ length: 60 }, (_, i) => ({ n: i, label: i === 0 ? "<img src=x onerror=alert(1)>" : `row ${i}` }));
    const many = Array.from({ length: 5 }, (_, i) => report({ title: `Report ${i}`, recorded_at: `2026-12-2${i}T04:00:00Z`, run_id: `run-${i}`, rows: i === 4 ? rows : [] }));
    api.apiFetch.mockResolvedValue({ reports: many });
    const { container } = renderReports();

    await screen.findByText("Report 4");
    expect(screen.getByText("Showing the first 25 of 60 rows.")).toBeTruthy();
    expect(screen.getAllByRole("row")).toHaveLength(26); // header and 25
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("Earlier reports (2)")).toBeTruthy();
    const headings = screen.getAllByRole("heading", { level: 3, hidden: true }).map((h) => h.textContent);
    expect(headings).toEqual(["Report 4", "Report 3", "Report 2", "Report 1", "Report 0"]);
  });

  it("reads an unparseable time as unknown instead of now", () => {
    expect(istStamp("not a time")).toBe("time unknown");
    expect(istStamp("2026-12-21T18:30:00Z")).toMatch(/22 Dec 2026, 00:00 IST/);
  });
});
