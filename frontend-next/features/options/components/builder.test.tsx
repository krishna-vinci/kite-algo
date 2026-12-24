import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BuilderPanel } from "@/features/options/components/builder-panel";
import { CONFIRM_WORD } from "@/features/options/components/real-money-confirm";
import { setPracticeMoney } from "@/features/options/lib/ready-made";
import { fetchIdeas, launchIdea, matchSetup } from "@/lib/strategy-ideas/api";
import { readyMadeRedirect } from "@/features/options/lib/redirect";
import type { PayoffLeg } from "@/features/options/lib/payoff";
import { fetchOptionChain, previewReadyMade } from "@/lib/options/api";
import type { OptionChain, ReadyMadePreview } from "@/lib/options/types";
import { ApiClientError } from "@/lib/api/client";
import { distanceText } from "@/features/options/components/exits-panel";
import { previewErrorMessage } from "@/features/options/lib/preview-error";
import { inMarketHours } from "@/lib/owner/market";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/options/api", () => ({
  fetchOptionChain: vi.fn(),
  fetchReadyMadeStructures: vi.fn().mockResolvedValue(["iron_condor", "bull_call_spread", "buy_call", "bear_put_spread", "short_strangle", "long_straddle"]),
  previewReadyMade: vi.fn(),
}));
vi.mock("@/features/options/lib/ready-made", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/options/lib/ready-made")>()),
  setPracticeMoney: vi.fn().mockResolvedValue({ changed: true, available_funds: 1, blocked_funds: 0 }),
  fetchPracticeFunds: vi.fn().mockResolvedValue({ available_funds: 300000, blocked_funds: 0 }),
}));
vi.mock("@/lib/strategy-ideas/api", () => ({ fetchIdeas: vi.fn(), fetchIdea: vi.fn(), patchIdea: vi.fn(), matchSetup: vi.fn(), launchIdea: vi.fn() }));
vi.mock("@/lib/owner/market", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/owner/market")>()), inMarketHours: vi.fn().mockReturnValue(true) }));
vi.mock("@/features/strategies/hooks/use-hosted-strategies-queries", () => ({
  useHostedOptions: () => ({
    data: { execution_modes: ["paper", "live"], live_lanes: ["options"], account_scopes: ["kite:paper-1", "kite:XJJ446"] },
  }),
}));

const STRIKES = Array.from({ length: 11 }, (_, i) => 25400 + i * 100);
const contract = (strike: number, type: "CE" | "PE") => ({
  token: strike, tsym: `NIFTY${strike}${type}`, lot_size: 75, ltp: Math.max(5, type === "CE" ? 26000 - strike + 40 : strike - 25800 + 40) / 4,
  iv: 0.14, oi: 1000, delta: type === "CE" ? 0.4 : -0.4, gamma: 0.001, theta: -2, vega: 5, rho: null, updated_at: null,
});
const CHAIN: OptionChain = {
  underlying: "NIFTY", expiry: "2026-12-17", spot_ltp: 25900, atm_strike: 25900, strikes: STRIKES, updated_at: null,
  chain: STRIKES.map((strike) => ({ strike, ce: contract(strike, "CE"), pe: contract(strike, "PE") })),
};

const leg = (side: "BUY" | "SELL", type: "CE" | "PE", strike: number) => ({ side, option_type: type, strike, symbol: `N${strike}${type}`, quantity: 75, price: 50 });
const PREVIEW: ReadyMadePreview = {
  expiry: "2026-12-17", spot: 25900, updated_at: "now",
  legs: [leg("SELL", "CE", 26000), leg("BUY", "CE", 26200), leg("SELL", "PE", 25800), leg("BUY", "PE", 25600)],
  net_premium: { type: "credit", amount_inr: 5000 }, net_greeks: { delta: 0, gamma: 0, theta: 0, vega: 0 },
  max_loss_inr: 10000, max_profit_inr: 5000, breakevens: [25730, 26070], warnings: [], risk_policy: { naked_permitted: false },
  family: "neutral", bias: "neutral",
  defaults: { index_lower: 25650, index_upper: 26150, premium_stop_pct: 100, premium_target_pct: 50, trailing_pct: null, time_exit: "15:15", max_loss_inr: null },
  rules: [
    { key: "neutral-lower-emergency", label: "Index lower", threshold: 25650, unit: "index", distance_now: 250 },
    { key: "neutral-premium-stop", label: "Premium stop", threshold: 100, unit: "pct", role: "hard_stop", distance_now: 38.5, inr_at_trigger: 9000 },
    { key: "neutral-time-exit", label: "Time exit", threshold: 915, unit: "time", distance_now: 195 },
  ],
  margin: { required_inr: 120000, available_inr: 100000, source: "kite_basket" },
  pop: 0.62,
};

function Harness({ initial = [] as PayoffLeg[] }) {
  const [legs, setLegs] = useState<PayoffLeg[]>(initial);
  return (
    <BuilderPanel legs={legs} setLegs={setLegs} underlying="NIFTY" pageExpiry="2026-12-17" expiries={["2026-12-17", "2026-12-24"]} pageStrikes={STRIKES} lotSize={75} spot={25900} atmIv={0.14} now={new Date("2026-12-14T06:00:00Z")} />
  );
}

async function fillCondor(user: ReturnType<typeof userEvent.setup>) {
  renderWithQueryClient(<Harness />);
  await user.click(await screen.findByRole("tab", { name: "Neutral" }));
  await user.click(await screen.findByRole("button", { name: "Iron condor" }));
  await screen.findByRole("button", { name: /26,000 call: change to bought/ });
}

describe("strategy builder", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchOptionChain).mockResolvedValue(CHAIN);
    vi.mocked(previewReadyMade).mockResolvedValue(PREVIEW);
    vi.mocked(fetchIdeas).mockResolvedValue({ items: [] });
    vi.mocked(matchSetup).mockResolvedValue({ setup: null, suggested_label: "NIFTY · time exit 15:15" });
    vi.mocked(launchIdea).mockResolvedValue({ idea_id: "si_1", setup_id: "hs_1", setup_label: "x", job_id: "j", next_run_at: null, idempotent: false });
  });

  it("fills the legs from the server's preview with one click on a tile", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    expect(previewReadyMade).toHaveBeenCalledWith(
      { structure: "iron_condor", underlying: "NIFTY", expiry: "2026-12-17", lots: 1, distance_strikes: 4, wing_width: 2 },
    );
    expect(screen.getAllByRole("listitem").filter((li) => / (CE|PE)/.test(li.textContent ?? "") && /lot/.test(li.textContent ?? "")).length).toBeGreaterThanOrEqual(4);
    expect(screen.getByRole("button", { name: "Iron condor", pressed: true })).toBeInTheDocument();
    expect(screen.getAllByText("Iron condor").length).toBeGreaterThan(0);
  });

  it("moves every strike with Shift and narrows the shorts with Width, keeping it a condor", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(screen.getByRole("button", { name: "Shift up" }));
    expect(await screen.findByRole("button", { name: /26,100 call: change to bought/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Shift down" }));
    await user.click(screen.getByRole("button", { name: "Hedge up" }));
    expect(await screen.findByRole("button", { name: /26,300 call: strike up/ })).toBeInTheDocument();
    expect(screen.getAllByText("Iron condor").length).toBeGreaterThan(0);
  });

  it("lets one leg's strike, lots and side change, and calls the result Custom", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(screen.getByRole("button", { name: /26,200 call: one lot more/ }));
    expect(await screen.findByText("Custom")).toBeInTheDocument();
    expect(screen.getByText(/Custom trades cannot be launched yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /26,200 call: one lot less/ }));
    await waitFor(() => expect(screen.queryByText("Custom")).not.toBeInTheDocument());
  });

  it("prefills the neutral exits in percent, shows their rupees and distances, and drops the old rupee inputs", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    expect(await screen.findByLabelText("Range lower")).toHaveValue("25650");
    expect(screen.getByLabelText("Range upper")).toHaveValue("26150");
    expect(screen.getByText("Exit if NIFTY leaves the range")).toBeInTheDocument();
    expect(screen.getByLabelText("Premium stop (% rise in premium)")).toHaveValue("100");
    expect(screen.getByLabelText("Profit target (% of credit kept)")).toHaveValue("50");
    expect(screen.getByLabelText("Close at")).toHaveValue("15:15");
    expect(screen.queryByLabelText(/MTM/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /switch to/ })).not.toBeInTheDocument();
    expect(screen.getByText("250 pts away")).toBeInTheDocument();
    expect(screen.getByText("38.5% away")).toBeInTheDocument();
    expect(screen.getByText("195 min away")).toBeInTheDocument();
    expect(screen.getByText("−250 pts (−0.97%) from now")).toBeInTheDocument();
    // The rupees come from the legs on screen: 100% of the entry premium, then 50% of it.
    const premium = Number(screen.getByText(/^The strategy exits as a whole/).textContent?.match(/₹([\d,]+)/)?.[1].replace(/,/g, ""));
    expect(premium).toBeGreaterThan(0);
    expect(screen.getByText(`= ₹${premium.toLocaleString("en-IN")}`)).toBeInTheDocument();
  });

  it("shows trailing in percent when on, a time exit that can be switched off, and an optional max loss", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    expect(screen.queryByLabelText("Give back (%)")).not.toBeInTheDocument();
    await user.click(await screen.findByRole("checkbox", { name: "Trail the profit" }));
    await user.type(screen.getByLabelText("Start at (% of credit kept)"), "30");
    await user.type(screen.getByLabelText("Give back (%)"), "15");
    expect(screen.getByLabelText("Give back (%)")).toHaveValue("15");
    await user.click(screen.getByRole("checkbox", { name: "Time exit" }));
    expect(screen.queryByLabelText("Close at")).not.toBeInTheDocument();
    expect(screen.getByText("Holds overnight until an exit or expiry")).toBeInTheDocument();
    expect(screen.getByLabelText("Max loss (₹)")).toHaveValue("");
    expect(screen.getByText("Empty means no cap")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use the suggested rules" }));
    expect(screen.queryByLabelText("Give back (%)")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Close at")).toBeInTheDocument();
  });

  it("shows the summary figures, margin in red when short, and the plan or intuition tag is required to trade", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    expect(await screen.findByText("62%")).toBeInTheDocument();
    expect(screen.getByText("Margin needed").closest("div")).toHaveTextContent("₹1,20,000");
    expect(screen.getByText("Margin needed").closest("div")?.querySelector("dd")).toHaveClass("text-loss");
    expect(screen.getByText("Short by ₹20,000")).toBeInTheDocument();
    const trade = screen.getByRole("button", { name: "Trade on practice" });
    expect(trade).toBeDisabled();
    expect(screen.getByText("Choose Plan or Intuition first.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Plan" }));
    await waitFor(() => expect(trade).toBeEnabled());
    expect(screen.getByTestId("trade-max-loss")).toHaveTextContent("₹");
  });

  it("starts on practice with the legs, the exits and the tag, then says so", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(await screen.findByRole("button", { name: "Intuition" }));
    const trade = screen.getByRole("button", { name: "Trade on practice" });
    await waitFor(() => expect(trade).toBeEnabled());
    await user.click(trade);
    await waitFor(() => expect(launchIdea).toHaveBeenCalled());
    const input = vi.mocked(launchIdea).mock.calls[0][0];
    expect(input.params).toMatchObject({
      structure: "iron_condor", underlying: "NIFTY", expiry: "2026-12-17", lots: 1, tag: "intuition",
      exits: { index_lower: 25650, index_upper: 26150, premium_stop_pct: 100, premium_target_pct: 50, trailing_pct: null, time_exit: "15:15", max_loss_inr: null },
    });
    expect((input.params as { legs?: unknown[] }).legs).toHaveLength(4);
    expect((input.params as { legs?: unknown[] }).legs?.[0]).toEqual({ option_type: "CE", strike: 26000, side: "SELL", lots: 1, expiry: "2026-12-17" });
    expect(input).toMatchObject({ account_scope: "kite:paper-1", execution_mode: "paper", entry: { kind: "one_off" }, new_idea_name: "Iron condor" });
    expect(setPracticeMoney).toHaveBeenCalledWith("kite:paper-1", 200000);
    expect(await screen.findByText("Started on practice")).toBeInTheDocument();
  });

  it("reuses the last strategy and the matching setup", async () => {
    vi.mocked(fetchIdeas).mockResolvedValue({ items: [{ id: "si_9", name: "Condors", kind: "options", structure: "iron_condor", notes: null, status: "active", created_at: "", updated_at: "", setup_count: 1, open_run_count: 0, pnl_today: null, pnl_total: null, win_rate: null, state: "idle" }] });
    vi.mocked(matchSetup).mockResolvedValue({ setup: { id: "hs_9", label: "NIFTY · time exit 15:15" }, suggested_label: "NIFTY · time exit 15:15" });
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(await screen.findByRole("button", { name: "Plan" }));
    expect(await screen.findByText("NIFTY · time exit 15:15 · reused")).toBeInTheDocument();
    const trade = screen.getByRole("button", { name: "Trade on practice" });
    await waitFor(() => expect(trade).toBeEnabled());
    await user.click(trade);
    await waitFor(() => expect(launchIdea).toHaveBeenCalled());
    expect(vi.mocked(launchIdea).mock.calls[0][0]).toMatchObject({ idea_id: "si_9", setup_id: "hs_9" });
  });

  it("asks for the typed word before real money, then says it was sent for approval", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(await screen.findByRole("button", { name: "Plan" }));
    await user.click(screen.getByRole("button", { name: "Real money" }));
    await user.clear(screen.getByLabelText("Real money for it"));
    await user.type(screen.getByLabelText("Real money for it"), "50000");
    await user.click(await screen.findByRole("button", { name: "Review and trade with real money" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Confirm real money" });
    const confirm = within(dialog).getByRole("button", { name: "Confirm, real money" });
    expect(confirm).toBeDisabled();
    expect(launchIdea).not.toHaveBeenCalled();
    await user.type(within(dialog).getByLabelText(`Type ${CONFIRM_WORD} to confirm`), "real");
    await user.click(confirm);
    await waitFor(() => expect(launchIdea).toHaveBeenCalledTimes(1));
    expect(vi.mocked(launchIdea).mock.calls[0][0]).toMatchObject({ allocation_inr: 50000, execution_mode: "live", params: { tag: "plan" } });
    expect(await screen.findByText("Sent. Approve it in Approvals.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Approvals" })).toHaveAttribute("href", "/strategies/approvals");
  });

  it("tells the owner when a real-money trade will run if the market is closed", async () => {
    vi.mocked(inMarketHours).mockReturnValue(false);
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(await screen.findByRole("button", { name: "Plan" }));
    await user.click(screen.getByRole("button", { name: "Real money" }));
    await user.click(await screen.findByRole("button", { name: "Review and trade with real money" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Confirm real money" });
    await user.type(within(dialog).getByLabelText(`Type ${CONFIRM_WORD} to confirm`), "REAL");
    await user.click(within(dialog).getByRole("button", { name: "Confirm, real money" }));
    await waitFor(() => expect(launchIdea).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("Queued. Approve it in Approvals.")).toBeInTheDocument();
    expect(screen.getByText("It enters when the market opens, after you approve.")).toBeInTheDocument();
    vi.mocked(inMarketHours).mockReturnValue(true);
  });

  it("shows what the trade needs, starts real money from it, and refuses less", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    // The premium of every leg, bought and sold alike, times the lot size.
    const priced = (await screen.findAllByRole("listitem")).map((li) => li.textContent ?? "");
    expect(priced.length).toBeGreaterThan(0);
    const need = await screen.findByTestId("money-need");
    expect(need).toHaveTextContent(/^Needs at least ₹[\d,]+ \(the premium of every leg\)\.$/);
    const amount = Number((need.textContent ?? "").match(/₹([\d,]+)/)![1].replaceAll(",", ""));
    await user.click(screen.getByRole("button", { name: "Real money" }));
    const field = screen.getByLabelText("Real money for it") as HTMLInputElement;
    expect(Number(field.value)).toBe(Math.ceil((amount * 1.1) / 1000) * 1000);
    expect(Number(field.value) % 1000).toBe(0);
    await user.clear(field);
    await user.type(field, String(amount - 1));
    await user.click(screen.getByRole("button", { name: "Plan" }));
    expect(await screen.findByText(`Give it at least ₹${amount.toLocaleString("en-IN")}.`)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review and trade with real money" })).toBeDisabled();
    // Typing their own amount stops the prefill from coming back.
    await user.clear(field);
    await user.type(field, String(amount));
    await waitFor(() => expect(screen.getByRole("button", { name: "Review and trade with real money" })).toBeEnabled());
  });

  it("takes real money only for one lot of a hedged trade", async () => {
    const user = userEvent.setup();
    await fillCondor(user);
    await user.click(await screen.findByRole("button", { name: "Plan" }));
    await user.click(screen.getByRole("button", { name: "Real money" }));
    await user.type(screen.getByLabelText("Real money for it"), "50000");
    const trade = await screen.findByRole("button", { name: "Review and trade with real money" });
    await waitFor(() => expect(trade).toBeEnabled());
    for (const name of [/26,000 call: one lot more/, /26,200 call: one lot more/, /25,800 put: one lot more/, /25,600 put: one lot more/]) {
      await user.click(screen.getByRole("button", { name }));
    }
    await waitFor(() => expect(trade).toBeDisabled());
    expect(screen.getByText("Real money starts with exactly 1 lot.")).toBeInTheDocument();
  });
});

describe("preview errors", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchOptionChain).mockResolvedValue(CHAIN);
  });

  it("turns the server's refusals and validation lists into one sentence", () => {
    expect(previewErrorMessage(new ApiClientError(422, { detail: { code: "READY_MADE_EXIT_INVALID", message: "The lower index exit must be below the current index." } }))).toBe(
      "The lower index exit must be below the current index.",
    );
    expect(
      previewErrorMessage(new ApiClientError(422, { detail: [{ type: "value_error", loc: ["body", "exits"], msg: "Value error, Give premium_stop in points or percent, not both." }] })),
    ).toBe("Give premium_stop in points or percent, not both.");
    expect(previewErrorMessage(new ApiClientError(422, { detail: [{ msg: "Input should be 'plan' or 'intuition'" }] }))).toBe("Input should be 'plan' or 'intuition'");
    expect(previewErrorMessage(new Error("boom"))).toBe("boom");
  });

  it("shows a refused preview under the legs and says the trade is one-shot", async () => {
    const user = userEvent.setup();
    vi.mocked(previewReadyMade).mockResolvedValueOnce(PREVIEW);
    vi.mocked(previewReadyMade).mockRejectedValue(new ApiClientError(422, { detail: { code: "READY_MADE_EXIT_INVALID", message: "The lower index exit must be below the current index." } }));
    await fillCondor(user);
    expect(await screen.findByText("One trade, closes by its exit rules.")).toBeInTheDocument();
    // Editing an exit asks the server again, and its refusal is shown where the owner is looking.
    await user.clear(await screen.findByLabelText("Premium stop (% rise in premium)"));
    await user.type(screen.getByLabelText("Premium stop (% rise in premium)"), "120");
    expect(await screen.findByText("The lower index exit must be below the current index.")).toBeInTheDocument();
  });

  it("keeps a decimal on small distances", () => {
    expect(distanceText({ key: "k", label: "l", threshold: 1, unit: "pts", distance_now: 1.6 })).toBe("1.6 pts away");
    expect(distanceText({ key: "k", label: "l", threshold: 1, unit: "pts", distance_now: 38 })).toBe("38 pts away");
    expect(distanceText({ key: "k", label: "l", threshold: 1, unit: "index", distance_now: -2 })).toBe("passed");
  });
});

describe("the old ready-made address", () => {
  it("goes to the Options page with the builder open and keeps the other parameters", () => {
    expect(readyMadeRedirect(undefined)).toBe("/options?builder=1");
    expect(readyMadeRedirect({ underlying: "BANKNIFTY", expiry: "2026-12-30" })).toBe("/options?underlying=BANKNIFTY&expiry=2026-12-30&builder=1");
    expect(readyMadeRedirect({ builder: "0", cols: ["oi"], skip: undefined })).toBe("/options?cols=oi&builder=1");
  });
});
