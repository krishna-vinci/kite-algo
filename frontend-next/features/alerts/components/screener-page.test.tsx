import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  createAlertsUniverse,
  fetchAlertsCapabilities,
  fetchAlertsScreenerRun,
  fetchAlertsScreenerRuns,
  fetchAlertsWorkflow,
  fetchScreenerDataStatus,
  resolveAlertsUniverse,
  triggerAlertsScreenerRun,
  warmScreenerCandles,
} from "@/features/alerts/api";
import type { AlertsScreenerRun, AlertsScreenerRunMember } from "@/features/alerts/types";

import { ScreenerPage } from "./screener-page";

vi.mock("@/features/market/components/candle-chart", () => ({ CandleChart: () => null }));
vi.mock("@/features/market/hooks/use-market-queries", () => ({ useCandles: () => ({ data: [], isLoading: false }) }));

vi.mock("@/features/alerts/api", () => ({
  createAlertsUniverse: vi.fn(),
  resolveAlertsUniverse: vi.fn(),
  fetchAlertsCapabilities: vi.fn(),
  fetchAlertsScreenerAttachments: vi.fn(),
  fetchAlertsScreenerRun: vi.fn(),
  fetchAlertsScreenerRuns: vi.fn(),
  fetchAlertsWorkflow: vi.fn(),
  fetchScreenerDataStatus: vi.fn(),
  triggerAlertsScreenerRun: vi.fn(),
  warmScreenerCandles: vi.fn(),
}));

function run(id: string, day: number, over: Partial<AlertsScreenerRun> = {}): AlertsScreenerRun {
  return {
    run_id: id,
    status: "complete",
    triggered_by: "schedule",
    as_of: `2026-12-${day}T10:00:00Z`,
    created_at: `2026-12-${day}T10:01:00Z`,
    completed_at: `2026-12-${day}T10:02:00Z`,
    coverage: { expected: 3, evaluated: 3, qualifying: 2, unavailable: 0 },
    data_freshness: null,
    failure_reason: null,
    ...over,
  };
}

function member(key: string, over: Partial<AlertsScreenerRunMember> = {}): AlertsScreenerRunMember {
  return { instrument_key: key, passed: true, exclusion_reason: null, rank: 1, score: 1.5, values: { close: 100, checks: [{ rule: "RSI 14 is above 60", name: "RSI 14", met: true, value: 61.234 }] }, ...over };
}

const MEMBERS = [
  member("NSE:LOW", { passed: false, rank: null, score: null, exclusion_reason: "below_threshold" }),
  member("NSE:SECOND", { rank: 2 }),
  member("NSE:FIRST", { rank: 1 }),
];

function serve(runs: AlertsScreenerRun[], members: Record<string, AlertsScreenerRunMember[]> = {}) {
  vi.mocked(fetchAlertsScreenerRuns).mockResolvedValue({ ok: true, workflow_id: "wf", runs, limit: 20, offset: 0, note: "" });
  vi.mocked(fetchAlertsScreenerRun).mockImplementation(async (id) => {
    const rows = members[id] ?? MEMBERS;
    return { ok: true, run: runs.find((item) => item.run_id === id)!, members: rows, member_count: rows.length, limit: 100, offset: 0 };
  });
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ScreenerPage workflowId="wf" scope="owner" />
    </QueryClientProvider>,
  );
}

const history = () => screen.getByRole("list", { name: "Run history" });

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchAlertsWorkflow).mockResolvedValue({ name: "Momentum", instrument_summary: "NIFTY 50" } as never);
  vi.mocked(fetchAlertsCapabilities).mockResolvedValue({ capabilities: { screener: { tie_break: "By symbol." } } } as never);
  vi.mocked(fetchScreenerDataStatus).mockResolvedValue({ ok: true, workflow_id: "wf", warming_supported: false });
});

describe("ScreenerPage", () => {
  it("opens on the newest run's matches in rank order, without starting anything", async () => {
    serve([run("old", 10), run("new", 12)]);
    renderPage();
    const table = await screen.findByRole("table", { name: "Matches" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("FIRST");
    expect(rows[0]).toHaveTextContent("61.23");
    expect(rows[1]).toHaveTextContent("SECOND");
    expect(screen.getByRole("heading", { name: "Latest matches" })).toBeInTheDocument();
    expect(screen.getByText(/Finished .* · Data as of/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Screeners" })).toHaveAttribute("href", "/alerts/screeners?view=classic&scope=owner");
    expect(screen.getByText("below threshold")).toBeInTheDocument();
    expect(table.compareDocumentPosition(history()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    expect(vi.mocked(fetchAlertsScreenerRun).mock.calls.map(([id]) => id)).toEqual(["new"]);
    expect(triggerAlertsScreenerRun).not.toHaveBeenCalled();
    expect(warmScreenerCandles).not.toHaveBeenCalled();
  });

  it("marks an earlier run clearly and returns to the latest", async () => {
    serve([run("new", 12), run("old", 10)], { old: [member("NSE:OLDMATCH")] });
    renderPage();
    await screen.findByText("FIRST");
    fireEvent.click(within(history()).getByRole("button", { name: /^Show run from/ }));

    expect(await screen.findByText("OLDMATCH")).toBeInTheDocument();
    expect(screen.getByText("You are looking at an earlier run.")).toBeInTheDocument();
    const heading = screen.getByRole("heading", { name: "Matches from an earlier run" });
    expect(heading).toHaveFocus();
    expect(screen.queryByText("Latest matches")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Back to latest" }));
    expect(await screen.findByText("FIRST")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Latest matches" })).toHaveFocus();
    expect(screen.queryByText("You are looking at an earlier run.")).not.toBeInTheDocument();
  });

  it("flags a partial result and still shows its matches", async () => {
    serve([run("new", 12, { status: "partial", coverage: { expected: 5, evaluated: 3, qualifying: 2, unavailable: 2 } })]);
    renderPage();
    expect(await screen.findByRole("table", { name: "Matches" })).toBeInTheDocument();
    const result = screen.getByRole("region", { name: "Latest matches" });
    expect(within(result).getByRole("status")).toHaveTextContent("Checked 3 of 5 stocks");
    expect(within(result).getByRole("status")).toHaveTextContent("keeps its last complete result");
  });

  it("shows why the latest run failed and offers the last complete one", async () => {
    serve([run("bad", 12, { status: "failed", failure_reason: "universe_down", coverage: {} }), run("good", 10)], { bad: [] });
    renderPage();
    const result = await screen.findByRole("region", { name: "Latest run failed" });
    expect(within(result).getByRole("status")).toHaveTextContent("universe_down");
    expect(screen.queryByRole("table", { name: "Matches" })).not.toBeInTheDocument();
    expect(screen.queryByText("No stocks matched.")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^See last complete run/ }));
    expect(await screen.findByText("FIRST")).toBeInTheDocument();
    expect(screen.getByText("You are looking at an earlier run.")).toBeInTheDocument();
  });

  it("tells no matches apart from nothing checked and from an unknown count", async () => {
    const empty = (coverage: Record<string, unknown>) => serve([run("new", 12, { coverage })], { new: [] });
    empty({ expected: 3, evaluated: 3, qualifying: 0 });
    const first = renderPage();
    expect(await screen.findByText("No stocks matched.")).toBeInTheDocument();
    first.unmount();

    empty({ expected: 3, evaluated: 0, qualifying: 0 });
    const second = renderPage();
    expect(await screen.findByText("No stocks were checked, so this is not a market result.")).toBeInTheDocument();
    second.unmount();

    empty({});
    renderPage();
    expect(await screen.findByText("No matches are listed.")).toBeInTheDocument();
    expect(screen.queryByText(/Scanned 0 of 0/)).not.toBeInTheDocument();
  });

  it("says when some matches are not listed", async () => {
    serve([run("new", 12, { coverage: { expected: 200, evaluated: 200, qualifying: 120 } })]);
    renderPage();
    expect(await screen.findByText("The run found 120 matches, but only 2 are listed here.")).toBeInTheDocument();
  });

  it("marks what is new, says why, and lists what left", async () => {
    serve([run("new", 12)]);
    vi.mocked(fetchAlertsScreenerRun).mockResolvedValue({
      ok: true, run: run("new", 12), member_count: 2, limit: 100, offset: 0, compared_with: "2026-12-11",
      dropped: [{ instrument_key: "NSE:GONE", reason: "condition_filter" }, { instrument_key: "NSE:QUIET", reason: "no_data" }],
      members: [
        member("NSE:FRESH", { change: "new", days_listed: 1, listed_since: "2026-12-12" }),
        member("NSE:STAYED", { rank: 2, change: "continuing", days_listed: 4, listed_since: "2026-12-09" }),
      ],
    });
    renderPage();
    const table = await screen.findByRole("table", { name: "Matches" });
    expect(within(table).getByRole("row", { name: /FRESH/ })).toHaveTextContent("New");
    expect(within(table).getByRole("row", { name: /STAYED/ })).toHaveTextContent("9 Dec");
    expect(screen.getByText("GONE (does not match), QUIET (no recent candle)")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Why STAYED is listed" }));
    expect(screen.getByText("RSI 14 is above 60")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "New 1" }));
    expect(within(table).queryByText("STAYED")).not.toBeInTheDocument();

    // Only the stocks on screen are kept, and the list is filled straight away.
    vi.mocked(createAlertsUniverse).mockResolvedValue({ ok: true, universe_id: "u", name: "Buy zone", kind: "explicit" });
    fireEvent.click(screen.getByRole("button", { name: "Save as a list" }));
    fireEvent.change(screen.getByLabelText("List name"), { target: { value: " Buy zone " } });
    fireEvent.click(screen.getByRole("button", { name: "Save 1" }));
    expect(await screen.findByText(/Saved as “Buy zone”/)).toBeInTheDocument();
    expect(createAlertsUniverse).toHaveBeenCalledWith({ name: "Buy zone", kind: "explicit", source_config: { members: ["NSE:FRESH"] } }, expect.anything());
    expect(resolveAlertsUniverse).toHaveBeenCalledWith("Buy zone", expect.anything());
  });

  it("lets the owner choose the columns", async () => {
    window.localStorage.clear();
    const check = (name: string, value: number) => ({ rule: `${name} is above 1`, name, met: true, value, shown: String(value) });
    serve([run("new", 12)], { new: [member("NSE:FRESH", { values: { close: 100, checks: [check("RSI 14", 61), check("ADX 14", 30)] } })] });
    renderPage();
    const table = await screen.findByRole("table", { name: "Matches" });
    fireEvent.click(screen.getByLabelText("ADX 14"));
    expect(within(table).queryByRole("columnheader", { name: "ADX 14" })).not.toBeInTheDocument();
    expect(within(table).getByRole("columnheader", { name: "RSI 14" })).toBeInTheDocument();
  });

  it("does not read a running scan's members", async () => {
    serve([run("now", 12, { status: "running", completed_at: null, as_of: null, coverage: {} })]);
    renderPage();
    expect(await screen.findByRole("heading", { name: "Scan in progress" })).toBeInTheDocument();
    expect(fetchAlertsScreenerRun).not.toHaveBeenCalled();
  });

  it("keeps failed reads apart from empty results and lets the owner retry", async () => {
    serve([run("new", 12)]);
    vi.mocked(fetchAlertsScreenerRun).mockRejectedValueOnce(new Error("down"));
    const first = renderPage();
    expect(await screen.findByText("Could not load the matches")).toBeInTheDocument();
    expect(screen.queryByText("No stocks matched.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("FIRST")).toBeInTheDocument();
    first.unmount();

    vi.mocked(fetchAlertsScreenerRuns).mockRejectedValue(new Error("down"));
    renderPage();
    expect(await screen.findByText("Could not load runs")).toBeInTheDocument();
    expect(screen.queryByText(/has not run yet/)).not.toBeInTheDocument();
  });

  it("returns to the latest run after a new scan is accepted", async () => {
    serve([run("new", 12), run("old", 10)]);
    vi.mocked(triggerAlertsScreenerRun).mockResolvedValue({ ok: true, run_id: "next", status: "running" });
    renderPage();
    await screen.findByText("FIRST");
    fireEvent.click(within(history()).getByRole("button", { name: /^Show run from/ }));
    expect(screen.getByText("You are looking at an earlier run.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(screen.queryByText("You are looking at an earlier run.")).not.toBeInTheDocument());
    expect(triggerAlertsScreenerRun).toHaveBeenCalledTimes(1);
  });
});
