import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  activateAlertsWorkflow, createAlertsWorkflow, fetchAlertsCapabilities, fetchAlertsChannels, fetchAlertsUniverses, fetchScanPastResults,
  patchAlertsWorkflow, previewScan, triggerAlertsScreenerRun,
} from "@/features/alerts/api";
import capabilities from "@/features/alerts/lib/scan-capabilities.fixture.json";
import { RULE_TEMPLATES, emptyScan, makeRule, type ScanDraft } from "@/features/alerts/lib/scan";
import type { AlertsCapabilities } from "@/features/alerts/types";

import { ScanForm } from "./scan-form";

const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/features/market/components/candle-chart", () => ({ CandleChart: () => null }));
vi.mock("@/features/market/hooks/use-market-queries", () => ({ useCandles: () => ({ data: [], isLoading: false }) }));
vi.mock("@/features/alerts/api", () => Object.fromEntries([
  "fetchAlertsCapabilities", "fetchAlertsChannels", "fetchAlertsUniverses", "createAlertsWorkflow", "patchAlertsWorkflow",
  "activateAlertsWorkflow", "triggerAlertsScreenerRun", "previewScan", "fetchScanPastResults",
].map((name) => [name, vi.fn()])));

const { features } = capabilities as unknown as AlertsCapabilities;
const start = (over: Partial<ScanDraft> = {}): ScanDraft => ({
  ...emptyScan(), universe: { union: [{ kind: "index", name: "Nifty500" }], exclude: [], deduplicate: true }, ...over,
});
const breakout = () => makeRule({ left: "close", op: "crosses_above", right: ["highest", { period: 20 }] }, features);

function show(initial?: ScanDraft, editing?: { workflowId: string; revision: number; name: string }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ScanForm scope="owner" initial={initial} editing={editing} /></QueryClientProvider>);
}
const sent = () => vi.mocked(createAlertsWorkflow).mock.calls[0][0].document as { stages: Array<{ conditions: unknown }>; screener: Record<string, unknown> };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchAlertsCapabilities).mockResolvedValue({ capabilities } as never);
  vi.mocked(fetchAlertsChannels).mockResolvedValue({ channels: [{ name: "phone", enabled: true }] } as never);
  vi.mocked(fetchAlertsUniverses).mockResolvedValue({ universes: [] } as never);
  vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "new" } as never);
  vi.mocked(patchAlertsWorkflow).mockResolvedValue({ revision: 3 } as never);
  vi.mocked(activateAlertsWorkflow).mockResolvedValue({} as never);
  vi.mocked(triggerAlertsScreenerRun).mockResolvedValue({ ok: true, run_id: "r", status: "complete" });
});

describe("ScanForm", () => {
  it("saves a ready-made scan with no schedule and no messages, then runs it", async () => {
    show(start());
    expect(await screen.findByRole("button", { name: "Save and run" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /^EMA 9 crosses EMA 18/ }));
    expect(screen.getByRole("listitem", { name: "EMA 9 crosses above EMA 18" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save and run" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/alerts/screeners/new?scope=owner"));
    expect(sent().stages[0].conditions).toEqual({ all: [{ left: { indicator: "ema", period: 9 }, op: "crosses_above", right: { indicator: "ema", period: 18 } }] });
    expect(sent().screener).not.toHaveProperty("schedule");
    expect(sent().screener).not.toHaveProperty("attachments");
    expect(triggerAlertsScreenerRun).toHaveBeenCalledTimes(1);
  });

  it("adds a searched rule and asks again for a number whose meaning changed", async () => {
    show(start());
    fireEvent.click(await screen.findByRole("button", { name: "Choose your own rule" }));
    fireEvent.change(screen.getByLabelText("Search rules"), { target: { value: "rsi level" } });
    fireEvent.click(screen.getByRole("button", { name: "RSI level" }));
    const row = screen.getByRole("listitem", { name: "RSI 14 is at least 60" });
    fireEvent.change(within(row).getByLabelText("Check"), { target: { value: "x:volume_surge" } });
    expect(screen.getByText("Enter a number.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save and run" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Check"), { target: { value: "x:engulfing" } });
    fireEvent.change(screen.getByLabelText("Shape"), { target: { value: "-1" } });
    expect(screen.getByRole("listitem", { name: "Bearish engulfing candle" })).toBeInTheDocument();
  });

  it("adds rules within the day and repeats in market hours", async () => {
    show(start({ must: [breakout()] }));
    fireEvent.click(await screen.findByRole("button", { name: "Add a rule within the day" }));
    fireEvent.click(screen.getByRole("button", { name: "Price crosses the day's VWAP" }));
    fireEvent.change(screen.getByLabelText("Candles within the day"), { target: { value: "5minute" } });
    fireEvent.change(screen.getByLabelText("Run it"), { target: { value: "5m" } });
    expect(screen.getByRole("button", { name: "Test on the past" })).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/Use today’s price so far/));
    fireEvent.click(screen.getByRole("button", { name: "Save and run" }));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalled());
    expect(sent().stages[1]).toMatchObject({ timeframe: "5minute", input: "scan" });
    expect(sent().screener).toMatchObject({ live: true, schedule: { every: "5m", calendar: "nse_equity" } });
  });

  it("says that repeating a scan of completed days finds nothing new", async () => {
    show(start({ must: [breakout()] }));
    fireEvent.change(await screen.findByLabelText("Run it"), { target: { value: "15m" } });
    expect(screen.getByText(/change once a day/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Use today’s price so far/));
    expect(screen.queryByText(/change once a day/)).not.toBeInTheDocument();
  });

  it("offers option values for the option list only", async () => {
    show(start({
      universe: { union: [{ kind: "index", name: "NIFTY options near the money" }], exclude: [], deduplicate: true },
      rank: { by: { kind: "field", name: "option.oi_change_pct" }, direction: "desc" },
    }));
    fireEvent.click(await screen.findByRole("button", { name: /^Fresh option selling/ }));
    expect(screen.getByRole("listitem", { name: "Open interest change today is at least 10%" })).toBeInTheDocument();
    expect(screen.queryByText("Then, within the day")).not.toBeInTheDocument();
    expect(within(screen.getByLabelText("Rank by")).queryByText("RSI")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save and run" })).toBeEnabled();
  });

  it("tries the unsaved scan and marks the result old when a rule changes", async () => {
    vi.mocked(previewScan).mockResolvedValue({
      ok: true, status: "partial", coverage: { expected: 500, evaluated: 498 }, data_freshness: { candle_dates: ["2026-12-24"] }, not_checked: { no_data: 2 },
      members: [{ instrument_key: "NSE:SBIN", passed: true, exclusion_reason: null, rank: 1, score: 1, values: { close: 800 } }],
    });
    show(start({ must: [breakout()] }));
    fireEvent.click(await screen.findByRole("button", { name: "See today’s matches" }));
    expect(await screen.findByText(/1 of 498 checked stocks match, on the 24 Dec close/)).toHaveTextContent("2 not checked: 2 no recent candle.");
    expect(screen.getByText("SBIN")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Mine" } });
    expect(screen.queryByText(/changed since this result/)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Compare with: days"), { target: { value: "50" } });
    expect(screen.getByText(/changed since this result/)).toBeInTheDocument();
    expect(createAlertsWorkflow).not.toHaveBeenCalled();
  });

  it("shows what followed earlier matches, with its limits", async () => {
    const outcome = { matches: 40, average_pct: 1.234, median_pct: 0.5, rose_pct: 55, nifty_average_pct: -0.4, beat_nifty_pct: 60 };
    vi.mocked(fetchScanPastResults).mockResolvedValue({
      ok: true, sessions: 60, from: "2026-09-28", to: "2026-12-24", stocks: 500, stocks_with_history: 498, average_list_size: 6.4, matches: 41,
      after: [{ ...outcome, sessions: 1 }, { ...outcome, sessions: 5 }, { ...outcome, sessions: 20, average_pct: null }], latest: [],
    });
    show(start({ must: [breakout()] }));
    fireEvent.click(await screen.findByRole("button", { name: "Test on the past" }));
    const table = await screen.findByRole("table", { name: "What followed" });
    expect(within(table).getByRole("row", { name: /^1 day/ })).toHaveTextContent("+1.23%");
    expect(within(table).getByRole("row", { name: /^20 days/ })).toHaveTextContent("–");
    expect(screen.getByText(/dropped from it are missing/)).toBeInTheDocument();
  });

  it("does not offer a past test for company results", async () => {
    show(start({ must: [makeRule({ left: "fundamentals.pe_ratio", op: "lte", right: 40 }, features)] }));
    expect(await screen.findByRole("button", { name: "Test on the past" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "See today’s matches" })).toBeEnabled();
  });

  it("keeps a paused scan's state and its other messages when rules change", async () => {
    show(start({ name: "Mine", must: [breakout()], messages: [{ id: "top", trigger: "top_n", channels: ["phone"], top_n: 5 }] }), { workflowId: "wf", revision: 2, name: "Mine" });
    const joins = await screen.findByLabelText("Message me when a stock joins the list");
    await waitFor(() => expect(joins).toBeEnabled());
    fireEvent.click(joins);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(activateAlertsWorkflow).toHaveBeenCalledWith("wf", { revision: 3, scope: "owner", keepState: true }));
    const { document } = vi.mocked(patchAlertsWorkflow).mock.calls[0][1];
    expect((document?.screener as { attachments: unknown }).attachments).toEqual([
      { id: "top", trigger: "top_n", channels: ["phone"], top_n: 5 }, { id: "entry", trigger: "entry", channels: ["phone"] },
    ]);
    expect(triggerAlertsScreenerRun).not.toHaveBeenCalled();
  });

  it("does not offer a past test for company dates", async () => {
    show(start({ must: [makeRule(RULE_TEMPLATES.find((item) => item.group === "Company dates")!.seed, features)] }));
    expect(await screen.findByText(/Company dates cannot be tested on the past/)).toBeInTheDocument();
  });

  it("never saves twice when switching on fails", async () => {
    vi.mocked(activateAlertsWorkflow).mockRejectedValue(new Error("refused"));
    show(start({ must: [breakout()] }));
    fireEvent.click(await screen.findByRole("button", { name: "Save and run" }));
    expect(await screen.findByRole("link", { name: "Open the scan" })).toHaveAttribute("href", "/alerts/screeners/new?scope=owner");
    expect(screen.getByRole("button", { name: "Save and run" })).toBeDisabled();
  });
});
