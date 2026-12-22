import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OptionsOverview } from "@/features/strategies/components/options-overview";
import type { ProtectionCheck, StrategyRowV2 } from "@/lib/owner/strategies-v2";

vi.mock("@/features/strategies/hooks/use-strategies-v2", () => ({
  useOptionExits: () => ({ data: undefined, isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock("@/features/strategies/hooks/use-strategy-timeline", () => ({
  useStrategyTimeline: () => ({ events: [], isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock("@/features/strategies/components/exit-rules-card", () => ({ ExitRulesCard: () => <section aria-label="Exit rules" /> }));
vi.mock("@/features/strategies/components/payoff-chart", () => ({ PayoffChart: () => null }));
vi.mock("@/features/strategies/components/timeline-feed", () => ({ TimelineFeed: () => null }));
vi.mock("@/features/strategies/components/strategy-parts", () => ({ Pnl: ({ value }: { value: number | null }) => <span>{String(value)}</span> }));
vi.mock("@/features/strategies/lib/payoff", () => ({ buildPayoff: () => null }));

// 10:30 IST on 21 Dec 2026.
const NOW = "2026-12-21T05:00:00Z";

const leg = (symbol: string, quantity: number) => ({
  symbol, exchange: "NFO", product: "NRML", quantity, average_price: 100, live_price: 90, pnl: -10,
  run_id: "r1", strike: 24500, option_type: "CE" as const, expiry: "2026-12-31", lot_size: 65,
});

const row = (over: Partial<StrategyRowV2> = {}): StrategyRowV2 => ({
  strategy_id: "s1", name: "Straddle", type: "options_trade", template_key: null, mode: "live", tab: "active", state: "holding",
  state_text: "", needs_action: null, holds_text: "", holdings: [leg("NIFTY24500CE", -65), leg("NIFTY24500PE", -65)],
  pnl: { today: null, total: null, realized: null, unrealized: -20, as_of: null },
  nearest_exit: {
    rule: "index_lower", label: "Index lower level", level: 24000, live_value: 24400, distance: 400, distance_text: "400 points to go",
    unit: "index", operator: null, activation: null, giveback: null, best: null, armed: null,
  },
  next_run_text: null, outcome_text: null, last_event_text: null, raw_error: null, pending_approval: null, schedule_enabled: null,
  archived_at: null, option_run_id: "r1", has_active_job: true,
  ...over,
});

const check = (over: Partial<ProtectionCheck> = {}): ProtectionCheck => ({
  checked_at: "2026-12-21T04:59:50Z", incomplete: false, intervention: null, deadline: null, ...over,
});

function glance(r: StrategyRowV2) {
  render(<OptionsOverview row={r} onEdit={() => undefined} />);
  return screen.queryByRole("region", { name: "Protection at a glance" });
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(NOW));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("options overview protection glance", () => {
  it("shows the active exit, the last check in IST with its date, the legs left and no incident, without promising cover", () => {
    const g = within(glance(row({ protection_check: check() }))!);
    expect(g.getByText("Index lower level")).toBeTruthy();
    expect(g.getByText("400 points to go")).toBeTruthy();
    expect(g.getByText("21 Dec 2026, 10:29 IST")).toBeTruthy();
    expect(g.queryByText(/Stale/)).toBeNull();
    expect(g.getByText("2 legs")).toBeTruthy();
    expect(g.getByText("None recorded")).toBeTruthy();
    expect(g.getByText(/does not show the position is covered right now/)).toBeTruthy();
    expect(g.queryByText(/protected|armed|monitor/i)).toBeNull();
  });

  it("flags an old or incomplete check", () => {
    const g = within(glance(row({ protection_check: check({ checked_at: "2026-12-21T03:30:00Z", incomplete: true }) }))!);
    expect(g.getByText("21 Dec 2026, 09:00 IST")).toBeTruthy();
    expect(g.getByText("Stale · over 30 seconds old")).toBeTruthy();
    expect(g.getByText("Incomplete")).toBeTruthy();
  });

  it("shows an open incident with its action and deadline, and when the deadline has passed", () => {
    const waiting = within(glance(row({ protection_check: check({ intervention: "waiting", deadline: "2026-12-21T05:30:00Z" }) }))!);
    expect(waiting.getByText("Action needed")).toBeTruthy();
    expect(waiting.getByText("Waiting for you")).toBeTruthy();
    expect(waiting.getByText("21 Dec 2026, 11:00 IST")).toBeTruthy();
    expect(waiting.getByText(/Act by/)).toBeTruthy();
    cleanup();

    const late = within(glance(row({ protection_check: check({ intervention: "takeover", deadline: "2026-12-21T04:50:00Z" }) }))!);
    expect(late.getByText("Manual takeover in progress")).toBeTruthy();
    expect(late.getByText(/Deadline passed/)).toBeTruthy();
    expect(late.queryByText("Action needed")).toBeNull();
    cleanup();

    const other = within(glance(row({ protection_check: check({ intervention: "needs_review" }) }))!);
    expect(other.getByText("Needs review")).toBeTruthy();
  });

  it("treats a resolved incident as history", () => {
    const g = within(glance(row({ protection_check: check({ intervention: "resolved", deadline: "2026-12-21T04:50:00Z" }) }))!);
    expect(g.getByText("Resolved")).toBeTruthy();
    expect(g.queryByText(/Deadline|Act by|Action needed/)).toBeNull();
  });

  it("says nothing was recorded, or that it is not available, rather than inventing a state", () => {
    const none = within(glance(row({ protection_check: null }))!);
    expect(none.getByText("No check recorded")).toBeTruthy();
    expect(none.getByText("None recorded")).toBeTruthy();
    cleanup();

    const unknown = within(glance(row())!);
    expect(unknown.getAllByText("Not available")).toHaveLength(2);
    expect(unknown.queryByText("No check recorded")).toBeNull();
    cleanup();

    const noExit = within(glance(row({ nearest_exit: null, protection_check: check() }))!);
    expect(noExit.getByText("None found")).toBeTruthy();
  });

  it("is hidden for a position that is not a single run, and leaves the existing view and controls alone", () => {
    expect(glance(row({ option_run_id: null, protection_check: check() }))).toBeNull();
    expect(screen.getByRole("region", { name: "Open run" })).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
    cleanup();

    glance(row({ protection_check: check({ intervention: "waiting" }) }));
    expect(screen.queryAllByRole("button")).toHaveLength(0); // the glance adds none
    expect(screen.getByRole("region", { name: "Exit rules" })).toBeTruthy();
  });

  it("uses singular for one leg", () => {
    const g = within(glance(row({ holdings: [leg("NIFTY24500CE", -65)], protection_check: check() }))!);
    expect(g.getByText("1 leg")).toBeTruthy();
  });
});
