import type { ExitRuleView, StrategyHolding, StrategyRowV2 } from "@/lib/owner/strategies-v2";

export const lowerRule: ExitRuleView = {
  rule: "index_lower_boundary",
  label: "Range lower",
  level: 25733,
  live_value: 25778,
  distance: 45,
  distance_text: "45 pts away",
  unit: "index",
  operator: "lte",
  activation: null,
  giveback: null,
  best: null,
  armed: null,
};

export const leg = (over: Partial<StrategyHolding> = {}): StrategyHolding => ({
  symbol: "NIFTY26D2226000CE",
  exchange: "NFO",
  product: "NRML",
  quantity: -65,
  average_price: 21.4,
  live_price: 18.7,
  pnl: 175.5,
  run_id: "opt_run_1",
  ...over,
});

/** A holding iron condor on real money. Override only what a test is about. */
export function strategyRowV2(over: Partial<StrategyRowV2> = {}): StrategyRowV2 {
  return {
    strategy_id: "hs_condor",
    name: "NIFTY iron condor 25500/25600/26000/26100",
    type: "options_trade",
    template_key: "nifty_iron_condor",
    mode: "live",
    tab: "active",
    state: "holding",
    state_text: "The strategy is holding open positions.",
    needs_action: null,
    holds_text: "Iron condor 25500 to 26100, 1 lot",
    holdings: [
      leg({ symbol: "NIFTY26D2226100CE", quantity: 65, average_price: 9.1, live_price: 8.1, pnl: -65 }),
      leg({ symbol: "NIFTY26D2225500PE", quantity: 65, average_price: 14.3, live_price: 13.8, pnl: -32.5 }),
      leg({ symbol: "NIFTY26D2226000CE", quantity: -65, average_price: 21.4, live_price: 18.7, pnl: 175.5 }),
      leg({ symbol: "NIFTY26D2225600PE", quantity: -65, average_price: 24.6, live_price: 22.6, pnl: 130 }),
    ],
    pnl: { today: 208, total: 208, realized: 0, unrealized: 208, as_of: "2026-12-16T06:01:00Z" },
    nearest_exit: lowerRule,
    next_run_text: "Managed until 22 Dec expiry. Closes by its rules.",
    outcome_text: null,
    last_event_text: "The option trade entered. All legs are filled.",
    raw_error: null,
    pending_approval: null,
    schedule_enabled: true,
    archived_at: null,
    option_run_id: "opt_run_1",
    has_active_job: false,
    ...over,
  };
}

export function codeRowV2(over: Partial<StrategyRowV2> = {}): StrategyRowV2 {
  return strategyRowV2({
    strategy_id: "hs_trend",
    name: "nifty-trend-live",
    type: "code",
    template_key: null,
    holds_text: "6 NIFTYBEES",
    holdings: [{ symbol: "NIFTYBEES", exchange: "NSE", product: "CNC", quantity: 6, average_price: 291.2, live_price: 288.53, pnl: -16.04, run_id: null }],
    pnl: { today: -29, total: -16.04, realized: 0, unrealized: -16.04, as_of: null },
    nearest_exit: null,
    next_run_text: "Next run tomorrow 09:30.",
    last_event_text: "Last run 09:30: no order needed, holding 6",
    option_run_id: null,
    ...over,
  });
}
