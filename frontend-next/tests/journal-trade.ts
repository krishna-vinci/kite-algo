import type { JournalTrade } from "@/lib/journal/v3";

/** A closed, approved bull call spread that hit its target. Override only what a test is about. */
export function trade(over: Partial<JournalTrade> = {}): JournalTrade {
  return {
    id: "39d116c2-2515-4bf1-b585-0ba9619bdd56",
    strategy_id: "hs_x",
    strategy_name: "NIFTY bull call spread 26000/26100",
    strategy_type: "options",
    template_key: "NIFTY:bull_call_spread",
    option_run_id: "opt_run_x",
    position_episode_id: null,
    environment: "live",
    environment_id: "live-env",
    status: "closed",
    reconciliation_reason: "fills_flat",
    opened_at: "2026-12-16T04:36:00Z",
    closed_at: "2026-12-16T05:18:00Z",
    entry: { reason: "owner_approved", parameters: { lots: 1 }, approval: { actor: "owner" } },
    exit: { reason: "target", rule: "target", level: 330, value: 331, unit: "inr", triggered_at: "2026-12-16T05:17:58Z" },
    holding_seconds: 2520,
    pnl: { gross: 331.5, charges: 22, net: 309.5, realized: 331.5, unrealized: 0, as_of: "2026-12-16T05:18:00Z", freshness: "final", day: null },
    max_gain: 331.5,
    max_drawdown: 46,
    index: { symbol: "NIFTY", entry: 25712, exit: 25746, move: 34 },
    slippage: -26,
    legs: [
      { symbol: "NIFTY26D2226000CE", exchange: "NFO", product: "NRML", open_quantity: 0, fills: [{ trade_id: "t1", order_id: "o1", side: "BUY", quantity: 65, price: 41.2, reference_price: 40.8, charges: 10, at: "2026-12-16T04:36:00Z" }] },
      { symbol: "NIFTY26D2226100CE", exchange: "NFO", product: "NRML", open_quantity: 0, fills: [{ trade_id: "t2", order_id: "o2", side: "SELL", quantity: 65, price: 14.8, reference_price: null, charges: 10, at: "2026-12-16T04:36:10Z" }] },
    ],
    tags: [],
    incidents: [],
    notes: [],
    ...over,
  };
}
