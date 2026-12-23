import { describe, expect, it } from "vitest";

import { fromEpisode, fromJournalTrade, fromTotals } from "@/features/journal/lib/net-result";
import type { JournalV2ExecutionFillView } from "@/lib/journal/types-v2";
import type { TradeFill, TradeLeg, TradePnl } from "@/lib/journal/v3";

const fill = (order_id: string, charges: number | null): TradeFill => ({
  trade_id: `t-${order_id}`, order_id, side: "BUY", quantity: 1, price: 100, reference_price: null, charges, at: "2026-12-16T04:36:00Z",
});
const legs = (...fills: TradeFill[]): TradeLeg[] => [{ symbol: "X", exchange: "NSE", product: "CNC", open_quantity: 0, fills }];
const pnl: TradePnl = { gross: 100, charges: 5, net: 95, realized: 100, unrealized: 0, as_of: null, freshness: "final", day: null };
const trade = (environment: string, ...fills: TradeFill[]) => fromJournalTrade({ environment, status: "closed", pnl, legs: legs(...fills) });

const episodeFill = (over: Partial<JournalV2ExecutionFillView> = {}): JournalV2ExecutionFillView => ({
  fact_id: 1, leg_id: 1, source_type: "live_fill", source_fact_key: "k", order_id: "o1", trade_id: "t1",
  fill_timestamp: "2026-12-16T04:36:00Z", side: "buy", quantity: 1, price: "100", gross_cash_flow: "-100",
  fees_amount: "3", taxes_amount: "2", slippage_amount: "0", brokerage: "2", exchange_txn_charge: "1", stt: "2",
  stamp_duty: "0", sebi_charge: "0", gst: "0", margin_required: null, charges_status: "reconciled", payload: {}, ...over,
});
const outcome = { gross_pnl: "100", net_pnl: "95", total_charges: "5" };

describe("net result facts", () => {
  it("calls practice charges an estimate and never claims to know the live basis in the journal", () => {
    expect(trade("paper", fill("a", 5))).toMatchObject({ basis: "estimated", charges: 5, net: 95 });
    expect(trade("live", fill("a", 5))).toMatchObject({ basis: "recorded", charges: 5, net: 95 });
  });

  it("keeps the net unknown when any order has no charges", () => {
    expect(trade("live", fill("a", 0))).toMatchObject({ basis: "unknown", charges: null, net: null });
    expect(trade("live", fill("a", 5), fill("b", null))).toMatchObject({ incomplete: true, charges: 5, net: null, netOfKnown: 95 });
    // One order filled in two parts records its charges once.
    expect(trade("paper", fill("a", 5), fill("a", 0))).toMatchObject({ incomplete: false, net: 95 });
  });

  it("does not read a zero total on real trades as free", () => {
    expect(fromTotals({ environment: "paper", gross: "10", charges: "0", net: "10", trades: 1 })).toMatchObject({ basis: "unknown", net: null });
  });

  it("uses the fill status and items for a closed live trade", () => {
    const facts = fromEpisode("live", outcome, [episodeFill()]);
    expect(facts).toMatchObject({ basis: "actual", charges: 5, net: 95 });
    expect(facts.items).toEqual([
      { label: "Brokerage", amount: 2 },
      { label: "Exchange charges", amount: 1 },
      { label: "STT", amount: 2 },
    ]);
    expect(fromEpisode("live", outcome, [episodeFill({ charges_status: "broker_quoted" })]).basis).toBe("estimated");
  });

  it("never itemises a combined practice estimate and warns about repeated order estimates", () => {
    expect(fromEpisode("paper", outcome, [episodeFill({ charges_status: "estimated" })]).items).toBeUndefined();
    const part = episodeFill({ charges_status: "broker_quoted" });
    expect(fromEpisode("live", outcome, [part, { ...part, fact_id: 2 }]).warning).toMatch(/filled in parts/);
  });
});
