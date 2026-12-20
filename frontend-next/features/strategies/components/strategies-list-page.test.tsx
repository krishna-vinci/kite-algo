import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { StrategiesListPage } from "@/features/strategies/components/strategies-list-page";
import { approveExecutionRequest, rejectExecutionRequest, setHostedScheduleEnabled, submitOptionExit, fetchOptionExit } from "@/lib/hosted-strategies/api";
import { archiveStrategy, bulkStrategies, fetchStrategiesOverviewV2 } from "@/lib/owner/strategies-v2";
import { renderWithQueryClient } from "@/tests/render-with-query-client";
import { codeRowV2, strategyRowV2 } from "@/tests/strategy-v2";

vi.mock("@/lib/owner/api", () => ({ fetchPortfolio: vi.fn().mockResolvedValue({ funds: { available: 78352, opening: 0, collateral: 0, used: 21648 }, positions: [], holdings: [], orders: [] }) }));
vi.mock("@/lib/owner/strategies-v2", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/owner/strategies-v2")>()),
  fetchStrategiesOverviewV2: vi.fn(),
  archiveStrategy: vi.fn(),
  unarchiveStrategy: vi.fn(),
  bulkStrategies: vi.fn(),
  fetchOptionExits: vi.fn().mockReturnValue(new Promise(() => {})),
}));
vi.mock("@/lib/hosted-strategies/api", () => ({
  approveExecutionRequest: vi.fn(),
  rejectExecutionRequest: vi.fn(),
  setHostedScheduleEnabled: vi.fn(),
  fetchOptionExit: vi.fn(),
  submitOptionExit: vi.fn(),
  submitFlatten: vi.fn(),
}));

const waiting = strategyRowV2({
  strategy_id: "hs_wait",
  name: "NIFTY bull call spread 25900/26000",
  state: "waiting_approval",
  holdings: [],
  holds_text: "",
  nearest_exit: null,
  schedule_enabled: null,
  option_run_id: null,
  pnl: { today: null, total: null, realized: null, unrealized: null, as_of: null },
  pending_approval: { request_id: "req_1", summary: "Buys 25900 CE, sells 26000 CE, 1 lot.", max_loss_inr: 3120 },
  needs_action: { code: "APPROVAL_WAITING", text: "Waiting." },
});
const paused = codeRowV2({ strategy_id: "hs_paused", name: "intraday-check-live", tab: "paused", state: "paused", holdings: [], holds_text: "", schedule_enabled: false, pnl: { today: 0, total: 0, realized: 0, unrealized: 0, as_of: null }, raw_error: "Request: refused. OPTION_EXPIRY_CUTOFF_PASSED", state_text: "", last_event_text: "Stopped on 11 Dec." });
const done = strategyRowV2({ strategy_id: "hs_done", name: "NIFTY bull call spread 26000/26100", tab: "done", state: "done", holdings: [], holds_text: "", nearest_exit: null, pnl: { today: 331, total: 331, realized: 331, unrealized: 0, as_of: null }, outcome_text: "Target +₹331", last_event_text: "Entered 10:06, closed 10:48, 42 min" });
const practice = codeRowV2({ strategy_id: "hs_paper", name: "nifty-trend-paper-4", mode: "paper" });

function renderPage() {
  return renderWithQueryClient(<StrategiesListPage />);
}

describe("Strategies page", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [strategyRowV2(), codeRowV2(), practice, waiting, paused, done] });
  });

  it("shows the strip, the tabs with their counts and one row per active strategy", async () => {
    renderPage();
    const summary = await screen.findByRole("group", { name: "Summary" }).catch(() => screen.findByLabelText("Summary"));
    expect(within(summary).getByText("P&L today")).toBeInTheDocument();
    // Real money only, finished trades of the day included: 208 - 29 + 331.
    expect(within(summary).getByText("+₹510")).toBeInTheDocument();
    expect(within(summary).getByText("₹21,648")).toBeInTheDocument();
    expect(within(summary).getByText("Waiting for your yes or no")).toBeInTheDocument();
    expect(within(summary).getByRole("button", { name: "Review" })).toBeInTheDocument();
    // One approval is waiting and no other issue exists, so it must not claim that nothing needs the owner.
    expect(within(summary).queryByText("Nothing needs you")).not.toBeInTheDocument();
    expect(within(summary).getByText("No issues besides approvals")).toBeInTheDocument();
    expect(within(summary).getByText("Account funds in use")).toBeInTheDocument();
    expect(within(summary).getByText("₹78,352 free")).toBeInTheDocument();
    expect(within(summary).getByText("Real-money strategies only")).toBeInTheDocument();

    expect(screen.getByRole("tab", { name: /Active/ })).toHaveTextContent("4");
    expect(screen.getByRole("tab", { name: /Paused/ })).toHaveTextContent("1");
    expect(screen.getByRole("tab", { name: /Done/ })).toHaveTextContent("1");
    const condor = screen.getByTestId("strategy-hs_condor");
    expect(within(condor).getByText("Options trade")).toBeInTheDocument();
    expect(within(condor).getByText("Real money")).toBeInTheDocument();
    expect(within(condor).getByText("Range lower 25,733, 45 pts away")).toBeInTheDocument();
    expect(within(condor).getByText("Holding")).toBeInTheDocument();
    expect(within(condor).queryByText(/Holds:/)).not.toBeInTheDocument();
    expect(screen.getByTestId("state-hs_condor")).toHaveAttribute("title", expect.stringContaining("Holds: Iron condor"));
  });

  it("renders each state as one short word with no sentences in the row", async () => {
    const user = userEvent.setup();
    const sentence = "The strategy is closing its positions.";
    const exiting = strategyRowV2({ strategy_id: "hs_exiting", name: "Exiting trade", state: "exiting", state_text: sentence });
    const error = codeRowV2({ strategy_id: "hs_error", name: "Errored trade", state: "error", needs_action: { code: "EXIT_STUCK", text: "The exit has not finished." }, last_event_text: "The broker rejected the order." });
    const flat = strategyRowV2({
      strategy_id: "hs_flat", name: "Closed spread", tab: "done", state: "done", holdings: [], holds_text: "", nearest_exit: null,
      needs_action: null, outcome_text: "Time exit −₹172.25", last_event_text: "The option trade is closed.",
    });
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [strategyRowV2(), exiting, error, flat] });
    renderPage();
    const holding = await screen.findByTestId("strategy-hs_condor");
    expect(within(holding).getByText("Holding")).toBeInTheDocument();
    expect(within(holding).getByText("Range lower 25,733, 45 pts away")).toBeInTheDocument();
    expect(within(holding).getByRole("button", { name: /Exit NIFTY iron condor.* now/ })).toBeInTheDocument();
    expect(within(holding).queryByText(/entered|Managed until/i)).not.toBeInTheDocument();

    const stuck = screen.getByTestId("strategy-hs_exiting");
    expect(within(stuck).getByText("Exiting")).toBeInTheDocument();
    expect(within(stuck).queryByText(sentence)).not.toBeInTheDocument();

    const broken = screen.getByTestId("strategy-hs_error");
    expect(within(broken).getByText("Error")).toBeInTheDocument();
    expect(within(broken).queryByText(/Needs you|rejected/)).not.toBeInTheDocument();
    expect(screen.getByTestId("state-hs_error")).toHaveAttribute("title", expect.stringContaining("Needs you: The exit has not finished."));

    await user.click(screen.getByRole("tab", { name: /Done/ }));
    const finished = screen.getByTestId("strategy-hs_flat");
    expect(within(finished).getByText("Done")).toBeInTheDocument();
    expect(within(finished).getByText("Time exit −₹172.25")).toBeInTheDocument();
    expect(within(finished).queryByText(/Holds|closed\./)).not.toBeInTheDocument();
    expect(within(finished).queryByRole("button", { name: /Exit|Pause/ })).not.toBeInTheDocument();
    expect(within(finished).getByText("–")).toBeInTheDocument();
  });

  it("does not imply zero exposure or an all-clear when strategies fail to load", async () => {
    vi.mocked(fetchStrategiesOverviewV2).mockRejectedValue(new Error("Unavailable"));
    renderPage();
    expect(await screen.findByText("Could not load your strategies.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Summary")).not.toBeInTheDocument();
    expect(screen.queryByText("Nothing needs you")).not.toBeInTheDocument();
  });

  it("filters by money and kind, and the counts follow", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByTestId("strategy-hs_condor");
    await user.click(screen.getByRole("button", { name: "Practice" }));
    expect(screen.queryByTestId("strategy-hs_condor")).not.toBeInTheDocument();
    expect(screen.getByTestId("strategy-hs_paper")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Active/ })).toHaveTextContent("1");
    await user.click(screen.getByRole("button", { name: "All" }));
    await user.click(screen.getByRole("button", { name: "Code" }));
    expect(screen.queryByTestId("strategy-hs_condor")).not.toBeInTheDocument();
    expect(screen.getByTestId("strategy-hs_trend")).toBeInTheDocument();
  });

  it("approves and rejects a waiting trade from its row", async () => {
    const user = userEvent.setup();
    vi.mocked(approveExecutionRequest).mockResolvedValue({} as never);
    vi.mocked(rejectExecutionRequest).mockResolvedValue({} as never);
    renderPage();
    const row = await screen.findByTestId("strategy-hs_wait");
    expect(within(row).getByText("Waiting")).toBeInTheDocument();
    expect(within(row).getByText("Max loss ₹3,120")).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: /^Approve with real money/ })).toHaveAccessibleDescription("Ref req_1");
    expect(screen.getByTestId("state-hs_wait")).toHaveAttribute("title", expect.stringContaining("Buys 25900 CE"));
    expect(within(row).queryByRole("button", { name: /Exit/ })).not.toBeInTheDocument();
    await user.click(within(row).getByRole("button", { name: "Approve with real money: NIFTY bull call spread 25900/26000" }));
    await waitFor(() => expect(approveExecutionRequest).toHaveBeenCalledWith("hs_wait", "req_1"));
    await user.click(within(row).getByRole("button", { name: "Reject NIFTY bull call spread 25900/26000" }));
    await waitFor(() => expect(rejectExecutionRequest).toHaveBeenCalledWith("hs_wait", "req_1"));
  });

  it("names the practice approval and submits once while busy", async () => {
    const user = userEvent.setup();
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    vi.mocked(approveExecutionRequest).mockImplementationOnce(async () => {
      await pending;
      return {} as never;
    });
    const paperWaiting = { ...waiting, strategy_id: "hs_pw", name: "Practice spread", mode: "paper" as const };
    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [paperWaiting] });
    renderPage();
    const row = await screen.findByTestId("strategy-hs_pw");
    const button = within(row).getByRole("button", { name: "Approve practice: Practice spread" });
    expect(button).toHaveTextContent("Approve practice");
    await user.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    await user.click(button);
    expect(approveExecutionRequest).toHaveBeenCalledTimes(1);
    expect(approveExecutionRequest).toHaveBeenCalledWith("hs_pw", "req_1");
    finish();
    await waitFor(() => expect(button).toBeEnabled());
  });

  it("pauses a row without leaving the page", async () => {
    const user = userEvent.setup();
    vi.mocked(setHostedScheduleEnabled).mockResolvedValue({} as never);
    renderPage();
    const row = await screen.findByTestId("strategy-hs_trend");
    await user.click(within(row).getByRole("button", { name: "Pause nifty-trend-live" }));
    await waitFor(() => expect(setHostedScheduleEnabled).toHaveBeenCalledWith("hs_trend", false));
  });

  it("asks before Exit now and sends nothing until it is confirmed", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOptionExit).mockResolvedValue({ evidence_digest: "d" } as never);
    vi.mocked(submitOptionExit).mockResolvedValue({ status: "accepted", action_id: "a", evidence_digest: "d", items: [] });
    renderPage();
    const row = await screen.findByTestId("strategy-hs_condor");
    await user.click(within(row).getByRole("button", { name: /Exit NIFTY iron condor.* now/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/This uses real money/)).toBeInTheDocument();
    expect(submitOptionExit).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(submitOptionExit).not.toHaveBeenCalled();
  });

  it("leaves Archive off for a strategy that holds something, and says why", async () => {
    const user = userEvent.setup();
    renderPage();
    const row = await screen.findByTestId("strategy-hs_condor");
    await user.click(within(row).getByRole("button", { name: /More actions for NIFTY iron condor/ }));
    const item = await screen.findByRole("menuitem", { name: /Archive/ });
    expect(item).toHaveAttribute("aria-disabled", "true");
    expect(item).toHaveTextContent(/Exit first/);
    expect(archiveStrategy).not.toHaveBeenCalled();
  });

  it("archives a flat strategy, and bulk archive reports the ones it skipped", async () => {
    const user = userEvent.setup();
    vi.mocked(archiveStrategy).mockResolvedValue({ strategy_id: "hs_paused", archived_at: "x", schedule_enabled: false });
    vi.mocked(bulkStrategies).mockResolvedValue({
      results: [
        { strategy_id: "hs_paused", ok: true, status: 200, code: null, message: null, archived_at: "x", schedule_enabled: false },
      ],
    });
    renderPage();
    await user.click(await screen.findByRole("tab", { name: /Paused/ }));
    const row = screen.getByTestId("strategy-hs_paused");
    await user.click(within(row).getByRole("button", { name: /More actions for intraday-check-live/ }));
    await user.click(await screen.findByRole("menuitem", { name: /Archive/ }));
    await waitFor(() => expect(archiveStrategy).toHaveBeenCalledWith("hs_paused"));

    await user.click(within(row).getByRole("checkbox", { name: "Select intraday-check-live" }));
    const bulk = screen.getByRole("region", { name: "Bulk actions" });
    expect(bulk).toHaveTextContent("1 selected");
    expect(within(bulk).getByRole("button", { name: "Resume" })).toBeInTheDocument();
    await user.click(within(bulk).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(bulkStrategies).toHaveBeenCalledWith("archive", ["hs_paused"]));
  });

  it("keeps sentences in a tooltip and shows a finished trade's one short outcome", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("tab", { name: /Paused/ }));
    const row = screen.getByTestId("strategy-hs_paused");
    expect(within(row).queryByText("details")).not.toBeInTheDocument();
    expect(within(row).queryByText(/OPTION_EXPIRY_CUTOFF_PASSED|Stopped on/)).not.toBeInTheDocument();
    expect(screen.getByTestId("state-hs_paused")).toHaveAttribute("title", expect.stringContaining("OPTION_EXPIRY_CUTOFF_PASSED"));
    await user.click(screen.getByRole("tab", { name: /Done/ }));
    const finished = screen.getByTestId("strategy-hs_done");
    expect(within(finished).getByText("Done")).toBeInTheDocument();
    expect(within(finished).getByText("Target +₹331")).toBeInTheDocument();
    expect(within(finished).queryByText(/Entered 10:06/)).not.toBeInTheDocument();
    expect(within(finished).getByRole("link", { name: "Journal entry" })).toHaveAttribute("href", "/journal");
    expect(within(finished).queryByRole("button", { name: /Exit/ })).not.toBeInTheDocument();
  });

  it("says so when a tab is empty, when nothing exists, and when the list cannot be loaded", async () => {
    const user = userEvent.setup();
    const first = renderPage();
    await user.click(await screen.findByRole("tab", { name: /Archived/ }));
    expect(await screen.findByText("Nothing is archived.")).toBeInTheDocument();
    first.unmount();

    vi.mocked(fetchStrategiesOverviewV2).mockResolvedValue({ strategies: [] });
    const second = renderPage();
    expect(await screen.findByText("No strategies yet")).toBeInTheDocument();
    second.unmount();

    vi.mocked(fetchStrategiesOverviewV2).mockRejectedValue(new Error("down"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not load your strategies/i);
    expect(screen.queryByText("No strategies yet")).not.toBeInTheDocument();
  });
});
