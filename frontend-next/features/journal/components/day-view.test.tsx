import { screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DayView } from "@/features/journal/components/day-view";
import { fetchJournalDay, type JournalDay } from "@/lib/journal/v3";
import { trade } from "@/tests/journal-trade";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/journal/v3", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/journal/v3")>()), fetchJournalDay: vi.fn() }));

const day = (over: Partial<JournalDay> = {}): JournalDay => ({
  environment: "live",
  date: "2026-12-16",
  as_of: "2026-12-16T10:08:00Z",
  summary: { trades: 2, closed: 1, open: 1, wins: 1, win_rate: 1, expectancy: 309.5, gross: 331.5, charges: 22, net: 309.5, by_strategy: {}, by_exit_reason: {} },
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
    // One win in one closed trade, sent as the fraction 1.
    expect(within(numbers).getByText("100.0%")).toBeInTheDocument();
    expect(within(numbers).queryByText("1.0%")).not.toBeInTheDocument();
    expect(within(numbers).getByText("1 closed / 1 open")).toBeInTheDocument();
    expect(within(numbers).getByText("1 of 1 closed trades")).toBeInTheDocument();
    // Net result and expectancy are the same figure here.
    expect(within(numbers).getAllByText("+₹309.50")).toHaveLength(2);
  });

  it("groups the day by strategy, one line per run with its outcome", async () => {
    vi.mocked(fetchJournalDay).mockResolvedValue(
      day({
        trades: [
          trade({ idea_id: "si_1", idea_name: "Bull Call Spread", setup_label: "NIFTY · time exit 15:10" }),
          trade({ id: "t2", idea_id: "si_1", idea_name: "Bull Call Spread", setup_label: "NIFTY · stop 100%" }),
          trade({ id: "t3", strategy_id: "hs_z", strategy_name: "NIFTY iron condor", idea_id: null, idea_name: null, setup_label: null }),
        ],
      }),
    );
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    const group = await screen.findByRole("region", { name: "Bull Call Spread" });
    expect(within(group).getAllByRole("button")).toHaveLength(2);
    expect(within(group).getByText("NIFTY · time exit 15:10")).toBeInTheDocument();
    expect(within(group).getByRole("link", { name: "Bull Call Spread" })).toHaveAttribute("href", "/strategies/ideas/si_1");
    // A setup with no strategy keeps its own group.
    expect(screen.getByRole("region", { name: "NIFTY iron condor" })).toBeInTheDocument();
  });

  describe("strategy subtotals", () => {
    const pnl = (over: Partial<JournalDay["trades"][number]["pnl"]>) => ({ ...trade().pnl, ...over });
    const run = (id: string, over: Parameters<typeof trade>[0]) =>
      trade({ id, idea_id: "si_1", idea_name: "Bull Call Spread", legs: [], ...over });
    const closed = (id: string, gross: number | null, charges: number | null, net: number | null) =>
      run(id, { status: "closed", pnl: pnl({ gross, charges, net, freshness: "final" }) });
    const open = (id: string, gross: number | null) =>
      run(id, { status: "open", exit: null, pnl: pnl({ gross, charges: null, net: null, freshness: "marked" }) });

    async function group(trades: JournalDay["trades"]) {
      vi.mocked(fetchJournalDay).mockResolvedValue(day({ trades }));
      renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
      return screen.findByRole("region", { name: "Bull Call Spread" });
    }

    it("keeps closed results and open marks apart", async () => {
      const region = await group([closed("c1", 120, 20, 100), closed("c2", 60, 10, 50), open("o1", 208)]);
      expect(within(region).getByText("Closed, after charges").parentElement).toHaveTextContent("+₹150");
      expect(within(region).getByText("Open, before charges").parentElement).toHaveTextContent("+₹208");
      expect(region).not.toHaveTextContent("₹358");
    });

    it("does not call a closed subtotal net when charges are missing", async () => {
      const region = await group([closed("c1", 120, 20, 100), closed("c2", 60, null, null)]);
      expect(within(region).getByText("Closed, before charges").parentElement).toHaveTextContent("+₹180");
      expect(within(region).queryByText("Closed, after charges")).not.toBeInTheDocument();
      expect(within(region).getAllByText("Charges incomplete")).toHaveLength(1);
    });

    it("shows a dash, not a partial sum, when a result is missing", async () => {
      const region = await group([closed("c1", 120, 20, 100), closed("c2", null, null, null), open("o1", 208), open("o2", null)]);
      expect(within(region).getByText("Closed, result incomplete").parentElement).toHaveTextContent(/–$/);
      expect(within(region).getByText("Open, result incomplete").parentElement).toHaveTextContent(/–$/);
    });

    it("leaves unverified runs out and says so", async () => {
      const region = await group([closed("c1", 120, 20, 100), run("u1", { status: "unreconciled", pnl: pnl({ gross: 500 }) })]);
      expect(within(region).getByText("Closed, after charges").parentElement).toHaveTextContent("+₹100");
      expect(within(region).getByText("1 unverified, not counted")).toBeInTheDocument();
    });
  });

  it("shows open runs with their mark and writes the review", async () => {
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    expect(await screen.findByText("Open")).toBeInTheDocument();
    const review = screen.getByRole("region", { name: "Daily review" });
    expect(within(review).getByText(/A preview/)).toBeInTheDocument();
    expect(within(review).getByText("1 closed trade, ₹309.50 net.")).toBeInTheDocument();
    expect(within(review).getByText("Slow entry (sold leg waited).")).toBeInTheDocument();
  });

  it("flags a run that could not be reconciled with the broker", async () => {
    vi.mocked(fetchJournalDay).mockResolvedValue(day({ trades: [trade({ status: "unreconciled", reconciliation_reason: "broker_position_unknown" })] }));
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    expect(await screen.findByText("Position unverified")).toBeVisible();
  });

  it("does not call the day's result net when a closed trade has no charges", async () => {
    const fill = { trade_id: "f1", order_id: "o1", side: "BUY", quantity: 1, price: 100, reference_price: null, charges: 0, at: "2026-12-16T04:36:00Z" };
    const legs = [{ symbol: "X", exchange: "NSE", product: "CNC", open_quantity: 0, fills: [fill] }];
    vi.mocked(fetchJournalDay).mockResolvedValue(day({ trades: [trade({ legs })] }));
    renderWithQueryClient(<DayView environment="live" date="2026-12-16" />);
    expect(await screen.findByText("Net P&L, charges incomplete")).toBeInTheDocument();
    expect(screen.getByText(/net result is not known/)).toBeInTheDocument();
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
