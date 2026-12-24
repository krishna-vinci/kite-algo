import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HostedStrategyDetailPage } from "./hosted-strategy-detail-page";
import { StrategyOverviewTab } from "./strategy-overview-tab";
import { useLiveQuotes } from "@/features/live/hooks";
import { PortfolioDecision } from "./portfolio-decision";
import { fetchPortfolio, fetchPracticeHoldings, fetchStrategiesOverview } from "@/lib/owner/api";
import { strategyOverview } from "@/tests/strategy-overview";
import { hostedKeys } from "@/features/strategies/hooks/keys";
import { ideaKeys } from "@/features/ideas/hooks/use-ideas";
import { ApiClientError } from "@/lib/api/client";
import type { AuthorizationStatus, HostedJobSummary, HostedSchedule, HostedStrategy, HostedStrategyOptions, SourceReadiness } from "@/lib/hosted-strategies/types";

const searchMock = vi.hoisted(() => ({ value: "" }));

it("keeps the recorded target and distinguishes a near miss from the exact breadth cutoff", () => {
  const { rerender } = render(<PortfolioDecision breadth={0.39999} fraction={0} sessions={150} pullbackCount={2} />);
  expect(screen.getByText("Just under 40%")).toBeInTheDocument();
  expect(screen.getByText("0% momentum")).toBeInTheDocument();
  rerender(<PortfolioDecision breadth={0.4} fraction={0.5} sessions={200} pullbackCount={1} />);
  expect(screen.getByText("Minimum met")).toBeInTheDocument();
  expect(screen.getByText("50% momentum")).toBeInTheDocument();
  expect(screen.getByText(/at or below its 200-day average/)).toBeInTheDocument();
});

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/strategies/s-1",
  useSearchParams: () => new URLSearchParams(searchMock.value),
}));

vi.mock("@/lib/hosted-strategies/api", () => ({
  fetchHostedOptions: vi.fn(),
  fetchHostedStrategies: vi.fn(),
  fetchHostedStrategy: vi.fn(),
  createHostedStrategy: vi.fn(),
  updateHostedStrategy: vi.fn(),
  createHostedVersion: vi.fn(),
  fetchHostedVersions: vi.fn(),
  fetchHostedJobs: vi.fn(),
  fetchHostedJob: vi.fn(),
  runHostedStrategy: vi.fn(),
  stopHostedJob: vi.fn(),
  fetchHostedJobLogs: vi.fn(),
  fetchHostedJobNotifications: vi.fn(),
  inspectHostedReconciliation: vi.fn(),
  reconcileHostedJob: vi.fn(),
  fetchAuthorization: vi.fn(),
  fetchExecutionGrants: vi.fn(),
  fetchExecutionRequests: vi.fn(),
  fetchAdmissionPolicy: vi.fn().mockResolvedValue(null),
  fetchHostedSchedule: vi.fn(),
  fetchHostedScheduleOccurrences: vi.fn(),
  fetchOperatorCalendar: vi.fn(),
  fetchPlan: vi.fn(),
  fetchHostedPositions: vi.fn(),
  approveExecutionRequest: vi.fn(),
  rejectExecutionRequest: vi.fn(),
  setAuthorizationMode: vi.fn(),
  issueExecutionGrant: vi.fn(),
  revokeExecutionGrant: vi.fn(),
  saveAdmissionPolicy: vi.fn(),
  saveHostedSchedule: vi.fn(),
  setHostedScheduleEnabled: vi.fn(),
  checkSourceReadiness: vi.fn(),
  fetchOptionRuns: vi.fn().mockResolvedValue({ strategy_id: "s-1", coverage: "complete", coverage_reason: "", runs: [] }),
  fetchManualIntervention: vi.fn(),
  respondToManualIntervention: vi.fn(),
  fetchFlattenStatus: vi.fn().mockResolvedValue(null),
  fetchPendingWork: vi.fn(),
}));

vi.mock("@/lib/owner/strategies-v2", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/owner/strategies-v2")>()),
  fetchStrategiesOverviewV2: vi.fn().mockRejectedValue(new Error("overview unavailable")),
}));

vi.mock("@/lib/owner/api", () => ({
  fetchPracticeHoldings: vi.fn(),
  fetchPortfolio: vi.fn().mockRejectedValue(new Error("not needed")),
  fetchStrategiesOverview: vi.fn().mockResolvedValue({ strategies: [], recent_runs: [] }),
  fetchStrategyTrades: vi.fn().mockResolvedValue({ strategy_id: "s-1", trades: [] }),
}));

vi.mock("@/features/live/hooks", async (original) => ({
  ...(await original<typeof import("@/features/live/hooks")>()),
  useLiveQuotes: vi.fn(() => new Map()),
}));

vi.mock("@/features/strategies/hooks/use-decision-journal", () => ({
  useDecisionJournal: () => ({ isLoading: true, data: undefined, refetch: vi.fn() }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

import {
  checkSourceReadiness,
  fetchAuthorization,
  fetchHostedJobs,
  fetchHostedOptions,
  fetchHostedSchedule,
  fetchHostedStrategy,
  fetchHostedVersions,
  fetchManualIntervention,
  fetchOptionRuns,
  fetchFlattenStatus,
  respondToManualIntervention,
  runHostedStrategy,
} from "@/lib/hosted-strategies/api";
import { fetchStrategiesOverviewV2 } from "@/lib/owner/strategies-v2";
import { strategyRowV2 } from "@/tests/strategy-v2";
import { toast } from "sonner";

function renderPage(
  ui: ReactElement = <HostedStrategyDetailPage strategyId="s-1" />,
  existingClient?: QueryClient,
) {
  const client = existingClient ?? new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function strategy(partial: Partial<HostedStrategy> = {}): HostedStrategy {
  return {
    strategy_id: "s-1",
    owner_id: "owner",
    name: "NIFTY trend",
    template_id: "python-strategy",
    description: null,
    default_execution_mode: "paper",
    default_job_kind: "finite",
    default_account_scope: "kite:paper",
    max_duration_s: 21600,
    progress_deadline_s: 600,
    stale_exit_policy: "none",
    status: "active",
    created_at: null,
    updated_at: null,
    ...partial,
  };
}

function job(partial: Partial<HostedJobSummary> = {}): HostedJobSummary {
  return {
    job_id: "j-1",
    strategy_id: "s-1",
    owner_id: "owner",
    attempt: 2,
    status: "running",
    desired_state: "started",
    execution_mode: "paper",
    account_scope: "kite:paper",
    run_id: "run-1",
    replacement_blocked: true,
    recovery_required_at: null,
    reconciled_at: null,
    created_at: null,
    updated_at: null,
    ...partial,
  };
}

function options(partial: Partial<HostedStrategyOptions> = {}): HostedStrategyOptions {
  return {
    account_scopes: ["kite:paper"],
    execution_modes: ["paper", "dry_run"],
    job_kinds: ["finite", "continuous"],
    stale_exit_policies: ["none"],
    hosted_execution_only: true,
    ...partial,
  };
}

const VERSION = {
  version_id: "v-1",
  strategy_id: "s-1",
  version: 1,
  source: "def main(ctx):\n    return 0\n",
  source_sha256: "a".repeat(64),
  parameters_schema: { type: "object", properties: {}, required: [] },
  capabilities_snapshot: {},
  created_by: "owner",
  created_at: null,
};

function prime(partial: { strategy?: Partial<HostedStrategy>; options?: Partial<HostedStrategyOptions>; jobs?: HostedJobSummary[] }) {
  vi.mocked(fetchHostedStrategy).mockResolvedValue(strategy(partial.strategy));
  vi.mocked(fetchHostedOptions).mockResolvedValue(options(partial.options));
  vi.mocked(fetchHostedVersions).mockResolvedValue({ versions: [VERSION] });
  vi.mocked(fetchHostedJobs).mockResolvedValue({ jobs: partial.jobs ?? [] });
}

describe("Practice holdings", () => {
  const share = { exchange: "NSE", symbol: "ABC", product: "CNC", quantity: 2, average_price: 100 };
  const setup = strategyOverview({ fills: 1, holding: [share] });

  it("does not show an unpublished Practice fill as a flat book", () => {
    renderPage(<StrategyOverviewTab strategy={{ ...setup, holding: [], holdings_updating: true }} />);
    expect(screen.getByRole("status")).toHaveTextContent("Updating Practice holdings");
    expect(screen.queryByText("Nothing")).toBeNull();
    expect(screen.queryByText("No trades yet")).toBeNull();
  });

  it("shows dated closes, valuation and the saved allocation without a broker portfolio", async () => {
    vi.mocked(fetchPortfolio).mockClear();
    vi.mocked(fetchPracticeHoldings).mockResolvedValueOnce({
      marks: { "NSE:ABC": { token: 10, close: "105.000000", day: "2026-12-21" } },
      reason: { day: "2026-12-21", breadth: 239 / 493, momentum_fraction: 1, trend_sessions: 150,
        ranks: { "NSE:ABC": 2 }, pullbacks: [] },
    });
    renderPage(<StrategyOverviewTab strategy={setup} />);
    const why = await screen.findByRole("region", { name: "Why this portfolio?" });
    expect(why).toHaveTextContent("48.48%");
    expect(why).toHaveTextContent("150-day average");
    expect(why).toHaveTextContent("100% momentum");
    expect(screen.getByText(/Momentum #2/)).toBeInTheDocument();
    expect(screen.getByText(/Close ·/)).toBeInTheDocument();
    expect(screen.getAllByText(/₹105\.00/)).toHaveLength(2);
    expect(screen.getByText("₹210")).toBeInTheDocument();
    expect(screen.getByText("+₹10")).toBeInTheDocument();
    expect(screen.queryByText("Result so far")).toBeNull();
    expect(screen.getByText("Includes closing prices")).toBeInTheDocument();
    expect(fetchPortfolio).not.toHaveBeenCalled();
  });

  it("keeps exchanges separate and rejects a mismatched tick without adding an investing panel", async () => {
    vi.mocked(fetchPracticeHoldings).mockResolvedValueOnce({
      marks: { "NSE:ABC": { token: 10, close: 105, day: "2026-12-21" },
        "BSE:ABC": { token: 11, close: 102, day: "2026-12-21" } },
      reason: null,
    });
    const tick = {
      freshness: "LIVE", broker_token: 10, origin: "tick", session_state: "open", age_ms: 0,
      change_absolute: null, change_percent: null, ohlc: null, exchange_timestamp: null,
      received_at: null, server_time: null,
    } as const;
    vi.mocked(useLiveQuotes).mockReturnValue(new Map([
      ["NSE:ABC", { ...tick, instrument_key: "NSE:ABC", last_price: 110 }],
      ["BSE:ABC", { ...tick, instrument_key: "BSE:ABC", last_price: 999 }],
    ]));
    const other = strategyOverview({ fills: 2, holding: [share, { ...share, exchange: "BSE" }] });
    renderPage(<StrategyOverviewTab strategy={other} />);
    expect(await screen.findByText("₹424")).toBeInTheDocument();
    expect(screen.getByText("+₹20")).toBeInTheDocument();
    expect(screen.getByText("+₹4")).toBeInTheDocument();
    expect(screen.queryByText("+₹24")).toBeNull();
    expect(screen.queryByText("Why this portfolio?")).not.toBeInTheDocument();
    vi.mocked(useLiveQuotes).mockReturnValue(new Map());
  });
});

describe("HostedStrategyDetailPage run-now gating", () => {
  beforeEach(() => {
    vi.mocked(fetchHostedStrategy).mockReset();
    vi.mocked(fetchHostedOptions).mockReset();
    vi.mocked(fetchHostedVersions).mockReset();
    vi.mocked(fetchHostedJobs).mockReset();
    vi.mocked(runHostedStrategy).mockReset();
    vi.mocked(toast.error).mockReset();
  });

  it("opens a scoped intervention from a notification without sending a response", async () => {
    prime({});
    vi.mocked(fetchManualIntervention).mockResolvedValue({ enabled: true, armed: true, incident: {
      incident_id: "incident-1", state: "review", needs_action: "evidence_unavailable",
    } });
    searchMock.value = "intervention=option-42";
    try {
      renderPage();
      expect(await screen.findByText("Needs review")).toBeInTheDocument();
      expect(fetchManualIntervention).toHaveBeenCalledWith("s-1", "option-42", expect.any(AbortSignal));
      expect(respondToManualIntervention).not.toHaveBeenCalled();
    } finally {
      searchMock.value = "";
    }
  });

  it("keeps a live strategy on real money and holds Run now when the server does not offer live", async () => {
    prime({ strategy: { default_execution_mode: "live", default_account_scope: "kite:live" } });
    renderPage();

    await waitFor(() =>
      expect(screen.getByTestId("run-now-blocked-reason")).toHaveTextContent(/Real-money trading is switched off/),
    );
    expect(screen.getByRole("button", { name: /run now/i })).toBeDisabled();
    // The stored mode stays visible; it was not rewritten to paper.
    expect(screen.getByText("Real money")).toBeInTheDocument();
    expect(screen.queryByText("Practice")).not.toBeInTheDocument();
  });

  it("says real money before a live run, and sends nothing until that is confirmed", async () => {
    prime({
      strategy: {
        default_execution_mode: "live",
        default_account_scope: "kite:live",
        authorization_mode: "autonomous",
      },
      options: { execution_modes: ["paper", "live"], live_lanes: ["cnc"] },
    });
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    vi.mocked(runHostedStrategy).mockRejectedValue(new ApiClientError(409, { detail: "STRATEGY_BLOCKED" }));
    renderPage();

    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: /run now/i });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    expect(await screen.findByText(/can place real orders at once/)).toBeInTheDocument();
    expect(runHostedStrategy).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Run with real money" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(vi.mocked(toast.error).mock.calls[0][0]).toMatch(/not finished or not checked/);
  });

  it("starts from the settings the schedule already uses", async () => {
    prime({});
    vi.mocked(fetchHostedVersions).mockResolvedValue({
      versions: [
        {
          ...VERSION,
          parameters_schema: {
            type: "object",
            properties: { quantity: { type: "integer", default: 1 } },
            required: ["quantity"],
          },
        },
      ],
    });
    vi.mocked(fetchHostedSchedule).mockResolvedValue({
      version_id: "v-1",
      params_snapshot: { quantity: 25 },
    } as unknown as HostedSchedule);
    renderPage();

    const user = userEvent.setup();
    const button = await screen.findByRole("button", { name: /run now/i });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    expect(await screen.findByLabelText(/quantity/i)).toHaveValue("25");
    expect(screen.getByRole("button", { name: "Run on practice" })).toBeEnabled();
  });

  it("offers Stop instead of Run now while a run is going", async () => {
    prime({ jobs: [job({ status: "running", replacement_blocked: true })] });
    renderPage();

    expect(await screen.findByRole("button", { name: /stop this run/i })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /run now/i })).not.toBeInTheDocument();
  });

  it("reviews the pinned source and launches only explicit finite paper practice from Setup", async () => {
    prime({});
    vi.mocked(fetchHostedVersions).mockResolvedValue({
      versions: [VERSION, { ...VERSION, version_id: "v-2", version: 2, source: "def main(ctx):\n    pass\n" }],
    });
    vi.mocked(fetchHostedSchedule).mockResolvedValue({
      version_id: "v-1", params_snapshot: { trigger: { kind: "received_tick" } },
      schedule_kind: "market_session", execution_mode: "paper", enabled: false,
      manually_paused: true, timezone: "Asia/Kolkata", next_occurrence_at: null,
    } as unknown as HostedSchedule);
    vi.mocked(fetchAuthorization).mockResolvedValue({ authorization_mode: "approval_based" } as AuthorizationStatus);
    vi.mocked(checkSourceReadiness).mockResolvedValue({ status: "ready", checks: [] } as unknown as SourceReadiness);
    vi.mocked(runHostedStrategy).mockRejectedValue(new ApiClientError(409, { detail: "STRATEGY_BLOCKED" }));
    searchMock.value = "tab=setup";
    try {
      renderPage();
      const user = userEvent.setup();
      expect(await screen.findByText("Version 1 is pinned to the schedule.")).toBeInTheDocument();
      expect(screen.getByText(/Configured trigger received tick/i)).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Review permission" })).toHaveAttribute("href", "?tab=limits");
      await user.click(screen.getByRole("button", { name: "Check saved code" }));
      expect(await screen.findByText(/saved source passed/i)).toBeInTheDocument();
      expect(checkSourceReadiness).toHaveBeenCalledWith(VERSION.source);
      await user.click(screen.getByRole("button", { name: "Run paper practice" }));
      expect(screen.getByText(/Simulated fills may differ from live fills/)).toBeInTheDocument();
      expect(runHostedStrategy).not.toHaveBeenCalled();
      await user.click(screen.getByRole("button", { name: "Run on practice" }));
      await waitFor(() => expect(runHostedStrategy).toHaveBeenCalledWith("s-1", expect.objectContaining({
        version_id: "v-1", execution_mode: "paper", job_kind: "finite",
      })));
    } finally {
      searchMock.value = "";
    }
  });

  it("shows option backup evidence on Setup even when the positions list is incomplete", async () => {
    prime({});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.mocked(fetchOptionRuns).mockResolvedValueOnce({
      strategy_id: "s-1", coverage: "unknown", coverage_reason: "option_backup_inventory_truncated",
      runs: [{
        option_run_id: "run-1", status: "exited", structure_generation: 1, structure_digest: "",
        underlying: "NIFTY", expiry: "2026-12-24", product: "NRML", protective_exit_unresolved: false,
        coverage: "unknown", legs: [], repairable: false, protection_owner: null,
        backup_protection: { state: "retiring", reason: "retirement_unconfirmed", observed_at: null },
      }],
    }).mockRejectedValueOnce(new Error("backup inventory unavailable"));
    searchMock.value = "tab=setup";
    try {
      renderPage(<HostedStrategyDetailPage strategyId="s-1" />, client);
      expect(await screen.findByText("Some runs with possible backup protection are missing from this list.")).toBeInTheDocument();
      expect(screen.getByText("Kite alert retirement unconfirmed.")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Review option positions" })).toHaveAttribute("href", "?tab=advanced");
      await act(async () => { await client.refetchQueries({ queryKey: hostedKeys.optionRuns("s-1") }); });
      await waitFor(() => expect(screen.queryByText("Kite alert retirement unconfirmed.")).not.toBeInTheDocument());
      expect(screen.getByText("Backup inventory could not be fully checked.")).toBeInTheDocument();
    } finally {
      searchMock.value = "";
    }
  });

  it("labels scoped inventory and withholds the empty result while stale or offline", async () => {
    prime({});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const key = hostedKeys.optionRuns("s-1", "paper");
    const oldInventory = { strategy_id: "s-1", coverage: "complete", coverage_reason: "", runs: [{
      option_run_id: "closed-run", status: "exited", structure_generation: 1, structure_digest: "",
      underlying: "NIFTY", expiry: "2026-12-24", product: "NRML", protective_exit_unresolved: false,
      coverage: "complete", legs: [], repairable: false, protection_owner: null,
      backup_protection: { state: "server_only" as const, reason: "trigger_reconciled", observed_at: null },
    }] };
    client.setQueryData(key, oldInventory, { updatedAt: Date.now() - 120_000 });
    vi.mocked(fetchOptionRuns).mockImplementationOnce(() => new Promise(() => {}));
    const connection = vi.spyOn(window.navigator, "onLine", "get").mockReturnValue(true);
    const empty = "No option run with open or unresolved backup status was listed in this mode.";
    searchMock.value = "tab=setup";
    try {
      renderPage(<HostedStrategyDetailPage strategyId="s-1" />, client);
      expect(await screen.findByText(/Showing · Practice · Inventory read 2 min ago/)).toBeInTheDocument();
      expect(screen.getByText(/Backup inventory is out of date/)).toBeInTheDocument();
      expect(screen.queryByText(empty)).not.toBeInTheDocument();

      act(() => { client.setQueryData(key, oldInventory); });
      expect(await screen.findByText(empty)).toBeInTheDocument();
      act(() => {
        connection.mockReturnValue(false);
        window.dispatchEvent(new Event("offline"));
      });
      expect(await screen.findByText(/Coverage refresh paused/)).toBeInTheDocument();
      expect(screen.queryByText(empty)).not.toBeInTheDocument();
    } finally {
      connection.mockRestore();
      window.dispatchEvent(new Event("online"));
      searchMock.value = "";
    }
  });

  it("holds the launch when the mode capability could not be loaded", async () => {
    vi.mocked(fetchHostedStrategy).mockResolvedValue(strategy());
    vi.mocked(fetchHostedOptions).mockRejectedValue(new Error("options unavailable"));
    vi.mocked(fetchHostedVersions).mockResolvedValue({ versions: [VERSION] });
    vi.mocked(fetchHostedJobs).mockResolvedValue({ jobs: [] });
    renderPage();

    await waitFor(() =>
      expect(screen.getByTestId("run-now-blocked-reason")).toHaveTextContent(
        /could not check what this strategy can do/,
      ),
    );
    expect(screen.getByRole("button", { name: /run now/i })).toBeDisabled();
  });
});

describe("HostedStrategyDetailPage real-order targets and Setup", () => {
  const schedule = (partial: Partial<HostedSchedule>) => ({
    version_id: "v-1", params_snapshot: {}, schedule_kind: "interval", execution_mode: "paper", enabled: true,
    manually_paused: false, timezone: "Asia/Kolkata", next_occurrence_at: null, ...partial,
  }) as unknown as HostedSchedule;

  beforeEach(() => {
    vi.mocked(fetchHostedStrategy).mockReset();
    vi.mocked(fetchHostedSchedule).mockReset();
    vi.mocked(fetchOptionRuns).mockClear();
  });

  it("warns about real orders when a practice default has a live schedule, and reads the live book first", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({ execution_mode: "live" }));
    renderPage();
    expect(await screen.findByText("Real orders may be sent.")).toBeInTheDocument();
    await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "live"));
    expect(fetchOptionRuns).not.toHaveBeenCalledWith("s-1", "paper");
    const banner = screen.getByTestId("scope-banner");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveTextContent("Real orders may be sent.");
    const book = within(banner).getByTestId("scope-book");
    expect(book).toHaveTextContent("Options list, history, performance and Flatten");
    expect(within(book).getByRole("button", { name: "Real money" })).toHaveAttribute("aria-pressed", "true");
    expect(book).toHaveTextContent("Schedule · Real money");

    // The practice book stays one labelled click away, and is read on its own.
    await userEvent.setup().click(screen.getByRole("button", { name: "Practice" }));
    await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "paper"));
    expect(within(screen.getByTestId("scope-banner")).getByRole("button", { name: "Practice" })).toHaveAttribute("aria-pressed", "true");
    expect(within(screen.getByTestId("scope-banner")).getByRole("button", { name: "Real money" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByTestId("scope-banner")).toHaveTextContent("Real orders may be sent.");
  });

  it("follows the run going now over a live default, and never reads a test-only default as live", async () => {
    prime({ strategy: { default_execution_mode: "live", default_account_scope: "kite:live" },
      options: { execution_modes: ["paper", "live"] }, jobs: [job({ execution_mode: "paper" })] });
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    const first = renderPage();
    await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "paper"));
    const banner = screen.getByTestId("scope-banner");
    expect(banner).toHaveTextContent("Real orders may be sent.");
    expect(within(banner).getByRole("button", { name: "Practice" })).toHaveAttribute("aria-pressed", "true");
    expect(within(banner).getByRole("button", { name: "Real money" })).toHaveAttribute("aria-pressed", "false");
    await userEvent.setup().click(screen.getByRole("button", { name: "Real money" }));
    await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "live"));
    first.unmount();

    vi.mocked(fetchOptionRuns).mockClear();
    prime({ strategy: { default_execution_mode: "dry_run" } });
    renderPage();
    await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "paper"));
    expect(fetchOptionRuns).not.toHaveBeenCalledWith("s-1", "live");
  });

  it("sells from the book on screen, with the real-money warning only for the live book", async () => {
    prime({ jobs: [job({ execution_mode: "live" })] });
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    vi.mocked(fetchFlattenStatus).mockClear();
    searchMock.value = "tab=advanced";
    try {
      renderPage();
      const user = userEvent.setup();
      await user.click((await screen.findAllByTestId("option-control-flatten"))[0]);
      expect(await screen.findByText(/sends real orders to Kite/)).toBeInTheDocument();
      await waitFor(() => expect(fetchFlattenStatus).toHaveBeenCalledWith("s-1", "live"));
    } finally {
      searchMock.value = "";
    }
  });

  it("scopes the option list to the live book while an intervention run keeps its own id", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({ execution_mode: "live" }));
    vi.mocked(fetchManualIntervention).mockResolvedValue({ enabled: false } as never);
    searchMock.value = "intervention=option-9";
    try {
      renderPage();
      await waitFor(() => expect(fetchManualIntervention).toHaveBeenCalledWith("s-1", "option-9", expect.any(AbortSignal)));
      await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "live"));
    } finally {
      searchMock.value = "";
    }
  });

  it("keeps Stop available for an options trade that holds nothing yet", async () => {
    prime({ jobs: [job({ status: "running" })] });
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [{
      strategy_id: "s-1", name: "NIFTY trend", type: "options_trade", template_key: null, mode: "paper", tab: "active",
      state: "running", state_text: "", needs_action: null, holds_text: "", holdings: [],
      pnl: { today: null, total: null, realized: null, unrealized: null, as_of: null }, nearest_exit: null,
      next_run_text: null, outcome_text: null, last_event_text: null, raw_error: null, pending_approval: null,
      schedule_enabled: true, archived_at: null, option_run_id: null, has_active_job: true,
    }] });
    try {
      renderPage();
      expect(await screen.findByRole("button", { name: /stop this run/i })).toBeEnabled();
      expect(screen.queryByRole("button", { name: /exit now/i })).not.toBeInTheDocument();
    } finally {
      vi.mocked(fetchStrategiesOverviewV2).mockRejectedValue(new Error("overview unavailable"));
    }
  });

  it("labels the figures and Exit now with their own book, never the one picked for the lists", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({ execution_mode: "live" }));
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [{
      strategy_id: "s-1", name: "NIFTY trend", type: "options_trade", template_key: null, mode: "paper", tab: "active",
      state: "holding", state_text: "", needs_action: null, holds_text: "1 NIFTY", holdings: [{
        symbol: "NIFTY", exchange: "NFO", product: "NRML", quantity: 1, average_price: 1, live_price: 1, pnl: 0, run_id: "r-1",
      }],
      pnl: { today: null, total: null, realized: null, unrealized: null, as_of: null }, nearest_exit: null,
      next_run_text: null, outcome_text: null, last_event_text: null, raw_error: null, pending_approval: null,
      schedule_enabled: true, archived_at: null, option_run_id: null, has_active_job: false,
    }] });
    try {
      renderPage();
      // The lists follow the live schedule; the row and its Exit now are Practice, and the page says so.
      const positions = await screen.findByTestId("row-book-note");
      expect(positions).toHaveTextContent("Positions, P&L and Exit now");
      expect(positions).toHaveTextContent("Practice");
      const banner = screen.getByTestId("scope-banner");
      expect(banner).toHaveTextContent("Real orders may be sent.");
      const lists = within(banner).getByTestId("scope-book");
      expect(lists).toHaveTextContent("Options list, history, performance and Flatten");
      expect(within(lists).getByRole("button", { name: "Real money" })).toHaveAttribute("aria-pressed", "true");
      await waitFor(() => expect(fetchOptionRuns).toHaveBeenCalledWith("s-1", "live"));
      expect(screen.getByTestId("overview-book-note")).toHaveTextContent("Positions and figures are for Practice. Performance and strategy reports are for Real money.");
      expect(screen.getByRole("button", { name: "Exit now" })).toBeEnabled();
      // Confirmation names the actual book and sends nothing by itself.
      await userEvent.setup().click(screen.getByRole("button", { name: "Exit now" }));
      expect(await screen.findByText(/Exit NIFTY trend \(Practice\) now\?/)).toBeInTheDocument();
    } finally {
      vi.mocked(fetchStrategiesOverviewV2).mockRejectedValue(new Error("overview unavailable"));
    }
  });

  it.each(["idea=parent", ""])("refreshes the setup from its own strategy marks (%s)", async (search) => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValueOnce({
      strategies: [strategyRowV2({ strategy_id: "s-1", mode: "paper" })],
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    const idea = { id: "parent", name: "Momentum", kind: "code", updated_at: "2026-12-16T05:30:00Z" };
    const mark = { id: "s-1", label: "Portfolio", mode: "paper", as_of: "2026-12-16T06:01:30Z", pnl_today: 700.25, pnl_total: 30.25 };
    const refresh = (change: Partial<typeof mark>) => client.setQueryData(ideaKeys.detail(idea.id), {
      idea, setups: [{ ...mark, id: "other", pnl_total: 999 }, { ...mark, ...change }],
    });
    client.setQueryData(ideaKeys.list("all"), { items: [idea] });
    refresh({});
    searchMock.value = search;
    try {
      renderPage(<HostedStrategyDetailPage strategyId="s-1" />, client);
      const result = await screen.findByLabelText("Result of this setup");
      await waitFor(() => expect(result).toHaveTextContent("+₹700.25"));
      expect(result).toHaveTextContent("+₹30.25");
      refresh({ pnl_today: 711, pnl_total: 41 });
      await waitFor(() => expect(result).toHaveTextContent("+₹41"));
      refresh({ as_of: "2026-12-16T06:00:45Z" });
      await waitFor(() => expect(result).toHaveTextContent("+₹208"));
      refresh({});
      await waitFor(() => expect(result).toHaveTextContent("+₹30.25"));
      refresh({ mode: "live" });
      await waitFor(() => expect(result).toHaveTextContent("+₹208"));
    } finally {
      searchMock.value = "";
    }
  });

  it("keeps history off Overview, with the last event and the closing controls in reach", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    vi.mocked(fetchStrategiesOverview).mockResolvedValue({
      strategies: [{ ...strategyOverview({ fills: 0, holding: [] }), strategy_id: "s-1" }], recent_runs: [],
    });
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({
      strategies: [strategyRowV2({ strategy_id: "s-1", mode: "paper", type: "code", holdings: [] })],
    });
    try {
      renderPage();
      const last = await screen.findByRole("region", { name: "Last event" });
      expect(within(last).getByRole("link", { name: "Open timeline" })).toHaveAttribute("href", expect.stringContaining("?tab=activity"));
      const close = await screen.findByRole("region", { name: "Stop or close" });
      expect(close).toHaveTextContent("for Practice");
      expect(within(close).getByTestId("option-control-flatten")).toBeInTheDocument();
      expect(within(close).getByTestId("option-control-cancel-pending")).toBeInTheDocument();
      for (const name of ["Run history", "Trades", "What happened"]) {
        expect(screen.queryByRole("region", { name })).not.toBeInTheDocument();
      }
      const result = screen.getByLabelText("Result of this setup");
      expect(result).toHaveTextContent("State");
      expect(result).toHaveTextContent("Practice P&L before charges");
    } finally {
      vi.mocked(fetchStrategiesOverview).mockResolvedValue({ strategies: [], recent_runs: [] });
      vi.mocked(fetchStrategiesOverviewV2).mockRejectedValue(new Error("overview unavailable"));
    }
  });

  it("has four tabs and lists every setting under Manage", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
    searchMock.value = "tab=setup";
    try {
      renderPage();
      const manage = await screen.findByRole("navigation", { name: "Manage" });
      expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Overview", "Timeline", "Performance", "Manage"]);
      expect(within(manage).getAllByRole("link").map((link) => link.textContent)).toEqual(["Checklist", "Schedule", "Money", "Controls and code"]);
      expect(screen.queryByRole("region", { name: "Run history" })).not.toBeInTheDocument();
    } finally {
      searchMock.value = "";
    }
  });

  it("warns when the position is live even if the only scheduled book is practice", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({ execution_mode: "paper" }));
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValueOnce({
      strategies: [strategyRowV2({ strategy_id: "s-1", mode: "live" })],
    });
    renderPage();
    const banner = await screen.findByTestId("scope-banner");
    expect(banner).toHaveTextContent("Real orders may be sent.");
    expect(within(banner).getByTestId("row-book-note")).toHaveTextContent("Real money");
    expect(within(banner).getByTestId("scope-book")).toHaveTextContent("Practice");
    expect(within(banner).queryByRole("button", { name: "Real money" })).not.toBeInTheDocument();
  });

  it("treats an unreadable schedule as possibly live, and a practice setup with a practice schedule as not", async () => {
    prime({});
    vi.mocked(fetchHostedSchedule).mockRejectedValue(new Error("schedule unavailable"));
    const first = renderPage();
    expect(await screen.findByText("Real orders may be sent.")).toBeInTheDocument();
    // The warning does not invent a live book to pick.
    expect(screen.queryByRole("button", { name: "Real money" })).not.toBeInTheDocument();
    first.unmount();

    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({}));
    renderPage();
    await screen.findByRole("button", { name: /run now/i });
    expect(screen.queryByText("Real orders may be sent.")).not.toBeInTheDocument();
  });

  it("tells a switched-off setup from a paused one, and says live runs can send real orders", async () => {
    prime({ strategy: { status: "disabled", default_execution_mode: "live", default_account_scope: "kite:live" } });
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({ execution_mode: "live", manually_paused: true }));
    searchMock.value = "tab=setup";
    try {
      const first = renderPage();
      expect(await screen.findByText(/Switched off: it will not start/)).toBeInTheDocument();
      expect(screen.getByText("Each run can send real orders to Kite.")).toBeInTheDocument();
      first.unmount();

      vi.mocked(fetchHostedStrategy).mockResolvedValue(strategy({ status: "active" }));
      renderPage();
      expect(await screen.findByText(/Paused: it resumes/)).toBeInTheDocument();
    } finally {
      searchMock.value = "";
    }
  });
});

describe("HostedStrategyDetailPage job list freshness", () => {
  beforeEach(() => {
    vi.mocked(fetchHostedStrategy).mockReset();
    vi.mocked(fetchHostedOptions).mockReset();
    vi.mocked(fetchHostedVersions).mockReset();
    vi.mocked(fetchHostedJobs).mockReset();
  });

  it("keeps refreshing the job list until a queued attempt reports its real terminal state", async () => {
    // The deployed symptom this pins: after "Create and run" the operator lands
    // on the strategy page, and the list kept showing "Queued" more than 40s
    // later even though GET /jobs already returned recovery_required. The
    // polling decision itself is pinned by `anyJobStillMoving`; this pins the
    // visible behaviour: when the list is refetched, it shows the server's real
    // terminal state instead of a stale "Queued".
    vi.mocked(fetchHostedStrategy).mockResolvedValue(strategy());
    vi.mocked(fetchHostedOptions).mockResolvedValue(options());
    vi.mocked(fetchHostedVersions).mockResolvedValue({ versions: [VERSION] });
    vi.mocked(fetchHostedJobs).mockResolvedValueOnce({
      jobs: [job({ status: "queued", replacement_blocked: true })],
    });

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    searchMock.value = "tab=activity";
    renderPage(<HostedStrategyDetailPage strategyId="s-1" />, client);
    await waitFor(() => expect(screen.getByText("Queued")).toBeInTheDocument());

    vi.mocked(fetchHostedJobs).mockResolvedValue({
      jobs: [job({ status: "recovery_required", replacement_blocked: true })],
    });
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["hosted", "jobs", "s-1"] });
    });

    await waitFor(() => expect(screen.getByText("Stopped, needs checking")).toBeInTheDocument());
    expect(screen.queryByText("Queued")).not.toBeInTheDocument();
  });
});
