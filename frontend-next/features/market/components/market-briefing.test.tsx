import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MarketBriefing } from "@/features/market/components/market-briefing";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import type { TradingReadiness } from "@/lib/platform/types";
import { codeRowV2, strategyRowV2 } from "@/tests/strategy-v2";

const state = vi.hoisted(() => ({ overview: {} as Record<string, unknown> }));
vi.mock("@/features/strategies/hooks/use-strategies-v2", () => ({ useStrategiesV2: () => state.overview }));

const READ_AT = "2026-12-14T05:00:00Z"; // 10:30 am IST
const pnl = (today: number | null, as_of: string | null = READ_AT, total = today) => ({ today, total, realized: null, unrealized: null, as_of });
const ok = { status: "ok", age_s: null, detail: "", gates_entries: true };
const query = <T,>(data: T, extra = {}) => ({
  data, isLoading: false, isError: false, isPaused: false, dataUpdatedAt: Date.parse(READ_AT), refetch: vi.fn(), ...extra,
});
let readiness: ReturnType<typeof query<TradingReadiness | undefined>>;
const show = (strategies: StrategyRowV2[], extra = {}) => {
  state.overview = query({ strategies }, extra);
  render(<MarketBriefing readiness={readiness} />);
};

const condor = strategyRowV2({ strategy_id: "condor", name: "Iron condor", mode: "live", needs_action: null, pnl: pnl(208) });
const trend = codeRowV2({ strategy_id: "trend", name: "Trend code", mode: "paper", needs_action: null, pnl: pnl(-40) });

describe("MarketBriefing", () => {
  beforeEach(() => {
    readiness = query({ entry_open: true, checks: { broker: ok, ticks: ok } });
  });

  it("keeps real money and Practice apart and links each holding to its setup", () => {
    show([condor, trend]);
    const real = within(screen.getByRole("group", { name: "Real money" }));
    const practice = within(screen.getByRole("group", { name: "Practice" }));
    expect(real.getByText("+₹208")).toBeInTheDocument();
    expect(real.getByRole("link", { name: "1 open setup · Iron condor" })).toHaveAttribute("href", "/strategies/condor");
    expect(practice.getByText("−₹40")).toBeInTheDocument();
    expect(practice.getByRole("link", { name: "1 open setup · Trend code" })).toHaveAttribute("href", "/strategies/trend");
    expect(screen.queryByText("+₹168")).not.toBeInTheDocument();
    expect(screen.getByText(/before charges/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Review strategies" })).toHaveAttribute("href", "/strategies");
  });

  it("never presents partial results, including zero, as a daily total", () => {
    show([
      { ...condor, pnl: pnl(0) },
      { ...condor, strategy_id: "second", pnl: pnl(null, null, 500) },
      { ...trend, pnl: pnl(null, null) },
    ]);
    const real = screen.getByRole("group", { name: "Real money" });
    expect(real).toHaveTextContent("P&L unavailable");
    expect(real).not.toHaveTextContent("₹0");
    expect(within(real).getByRole("link", { name: "2 open setups" })).toHaveAttribute("href", "/strategies?mode=live");
    expect(screen.getByRole("group", { name: "Practice" })).toHaveTextContent("P&L unavailable");
  });

  it("leaves archived rows out and says when there is no real-money strategy", () => {
    show([{ ...condor, tab: "archived" }, trend]);
    expect(screen.getByRole("group", { name: "Real money" })).toHaveTextContent("no strategies");
    expect(screen.queryByText("+₹208")).not.toBeInTheDocument();
  });

  it("links a stuck strategy, a waiting approval and a failed check to where they are handled", () => {
    readiness = query({ entry_open: false, checks: { broker: { ...ok, status: "fail" } } });
    show([
      { ...condor, needs_action: { code: "EXIT_STUCK", text: "The exit has not finished." } },
      { ...trend, pending_approval: { request_id: "r1", summary: "Buys", max_loss_inr: null }, blocked_approvals: {} },
    ]);
    expect(screen.getByRole("link", { name: "Iron condor: The exit has not finished." })).toHaveAttribute("href", "/strategies/condor");
    expect(screen.getByRole("link", { name: "Trend code: waiting for approval" })).toHaveAttribute("href", "/strategies/approvals");
    expect(screen.getByRole("link", { name: "Kite login has expired" })).toHaveAttribute("href", "/settings?tab=connection");
    expect(screen.queryByText("Nothing needs you")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("points out a holding whose mode is neither real money nor Practice", () => {
    show([{ ...condor, mode: "something_new" }]);
    expect(screen.getByRole("link", { name: /not marked real money or Practice/ })).toHaveAttribute("href", "/strategies");
    expect(screen.queryByText("+₹208")).not.toBeInTheDocument();
  });

  it("flags intraday delays during trading and old dates even after close", () => {
    const old = { ...condor, pnl: pnl(208, "2026-12-14T04:50:00Z") };
    show([old]);
    expect(screen.getByText("Old prices from 10:20 am")).toHaveClass("text-warn");
    readiness = query({ entry_open: true, checks: { ticks: { ...ok, status: "skipped" } } });
    show([old]);
    expect(screen.getByText("Prices from 10:20 am")).not.toHaveClass("text-warn");
    show([{ ...condor, pnl: pnl(0, "2026-12-10T04:50:00Z") }]);
    expect(screen.getByText(/^Old prices from .*10 Dec/)).toHaveClass("text-warn");
    expect(screen.getByText("₹0")).toBeInTheDocument();
  });

  it("never says all is well when a refresh failed or the app status is unknown", () => {
    show([condor], { isError: true });
    expect(screen.getByText(/Could not refresh/)).toBeInTheDocument();
    expect(screen.queryByText("Nothing needs you")).not.toBeInTheDocument();
  });

  it("says the status is unknown when the safety check fails", () => {
    readiness = query(undefined, { isError: true });
    show([condor]);
    expect(screen.getByRole("link", { name: "App status not known" })).toHaveAttribute("href", "/safety");
    expect(screen.queryByText("Nothing needs you")).not.toBeInTheDocument();
  });

  it("shows no figures while loading, and offers a retry when nothing could be read", async () => {
    state.overview = query(undefined, { isLoading: true });
    const first = render(<MarketBriefing readiness={readiness} />);
    expect(screen.getByText("Reading your strategies")).toBeInTheDocument();
    expect(screen.queryByText(/₹/)).not.toBeInTheDocument();
    first.unmount();

    const refetch = vi.fn();
    state.overview = query(undefined, { isError: true, refetch });
    render(<MarketBriefing readiness={readiness} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(refetch).toHaveBeenCalledOnce();
    expect(screen.queryByText(/₹/)).not.toBeInTheDocument();
  });
});
