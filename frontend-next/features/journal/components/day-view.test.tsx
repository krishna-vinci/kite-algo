import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DayView } from "@/features/journal/components/day-view";
import { patchEpisodeNotes } from "@/lib/journal/api-v2";
import { fetchJournalDay, type JournalDay } from "@/lib/journal/v3";
import { trade } from "@/tests/journal-trade";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/journal/v3", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/journal/v3")>()), fetchJournalDay: vi.fn() }));
vi.mock("@/lib/journal/api-v2", () => ({ patchEpisodeNotes: vi.fn() }));

const day = (over: Partial<JournalDay> = {}): JournalDay => ({
  environment: "live",
  date: "2026-12-16",
  as_of: "2026-12-16T10:08:00Z",
  summary: { trades: 2, closed: 1, open: 1, wins: 1, win_rate: 0.6, expectancy: 309.5, gross: 331.5, charges: 22, net: 309.5, by_strategy: {}, by_exit_reason: {} },
  trades: [
    trade(),
    trade({
      id: "open-1",
      strategy_name: "NIFTY iron condor",
      status: "open",
      closed_at: null,
      exit: null,
      pnl: { gross: 208, charges: null, net: null, realized: 0, unrealized: 208, as_of: null, freshness: "marked", day: null },
      incidents: [{ kind: "link_down", reason: "network lost", count: 1 }],
    }),
  ],
  incidents: [{ kind: "slow_entry", reason: "sold leg waited", count: 1, strategy_id: "hs_x", option_run_id: null, first_at: null, last_at: null }],
  review: { status: "preview", as_of: null, text: "1 closed trade, ₹309.50 net. Exit reasons: target 1." },
  ...over,
});

describe("Journal day view", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchJournalDay).mockResolvedValue(day());
  });

  it("shows the win rate as a percentage of the fraction the API sends", async () => {
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    const numbers = await screen.findByLabelText("The day in numbers");
    expect(within(numbers).getByText("60.0%")).toBeInTheDocument();
    expect(within(numbers).queryByText("0.6%")).not.toBeInTheDocument();
    expect(within(numbers).getByText("1 closed / 1 open")).toBeInTheDocument();
    expect(within(numbers).getByText("1 of 1 closed trades")).toBeInTheDocument();
    // Net result and expectancy are the same figure here.
    expect(within(numbers).getAllByText("+₹309.50")).toHaveLength(2);
  });

  it("tells each closed trade as a story the app wrote", async () => {
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    const card = await screen.findByRole("article", { name: "NIFTY bull call spread 26000/26100" });
    expect(within(card).getByText("10:06. Approved by you. 1 lot. Bought 26000 CE, 65 at ₹41.20, sold 26100 CE, 65 at ₹14.80.")).toBeInTheDocument();
    expect(within(card).getByText("10:47. Target rule fired: level ₹330, live value ₹331.")).toBeInTheDocument();
    expect(within(card).getByText("42 min")).toBeInTheDocument();
    expect(within(card).getByText("Closed by target. +₹331.50 before ₹22 charges")).toBeInTheDocument();
    expect(within(card).getByText("Real money")).toBeInTheDocument();
    expect(within(card).getByText("Exit: target")).toBeInTheDocument();
    expect(within(card).getByText("2 legs, one trade")).toBeInTheDocument();
  });

  it("puts open trades under Still open with their mark and incidents, and writes the review", async () => {
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    const open = await screen.findByRole("article", { name: "NIFTY iron condor" });
    expect(within(open).getByText("open, before charges")).toBeInTheDocument();
    expect(within(open).getByText(/network lost/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /Still open/ })).toBeInTheDocument();
    const review = screen.getByRole("region", { name: "Daily review" });
    expect(within(review).getByText(/A preview/)).toBeInTheDocument();
    expect(within(review).getByText("1 closed trade, ₹309.50 net.")).toBeInTheDocument();
    expect(within(review).getByText("Slow entry (sold leg waited).")).toBeInTheDocument();
  });

  it("saves an owner note when the box loses focus, and only when it changed", async () => {
    const user = userEvent.setup();
    vi.mocked(patchEpisodeNotes).mockResolvedValue({} as never);
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    const note = await screen.findByRole("textbox", { name: "Optional note for NIFTY bull call spread 26000/26100" });
    await user.click(note);
    await user.tab();
    expect(patchEpisodeNotes).not.toHaveBeenCalled();
    await user.type(note, "Entry was slow");
    await user.tab();
    await waitFor(() =>
      expect(patchEpisodeNotes).toHaveBeenCalledWith({ environment_id: "live-env", episode_id: "39d116c2-2515-4bf1-b585-0ba9619bdd56", notes: "Entry was slow" }),
    );
  });

  it("flags a trade that could not be reconciled with the broker", async () => {
    vi.mocked(fetchJournalDay).mockResolvedValue(day({ trades: [trade({ status: "unreconciled", reconciliation_reason: "broker_position_unknown" })] }));
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    expect(await screen.findByRole("note")).toHaveTextContent("Needs a check: broker position unknown.");
  });

  it("says so for an empty day and for a day that cannot be loaded", async () => {
    vi.mocked(fetchJournalDay).mockResolvedValue(day({ trades: [], review: null, incidents: [] }));
    const first = renderWithQueryClient(<DayView environment="live" date="2026-12-15" />);
    expect(await screen.findByText("No trades on 2026-12-15")).toBeInTheDocument();
    first.unmount();
    vi.mocked(fetchJournalDay).mockRejectedValue(new Error("down"));
    renderWithQueryClient(<DayView environment="paper" date="2026-12-14" />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not load the day/i);
  });
});
