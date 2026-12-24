import { describe, expect, it } from "vitest";

import { buildTimeline, eventTimeLabel, shortSymbol } from "@/features/strategies/lib/timeline";
import type { ExecutionRequestRow, HostedJobSummary } from "@/lib/hosted-strategies/types";
import type { StrategyTrade } from "@/lib/owner/types";

const trade = (over: Partial<StrategyTrade>): StrategyTrade => ({
  order_id: "o1", at: "2026-12-16T05:32:36Z", symbol: "NIFTY26D2226000CE", exchange: "NFO", product: "NRML", side: "SELL", quantity: 65, price: 21.4, ...over,
});

describe("strategy timeline", () => {
  it("writes fills in plain words with the order id folded away", () => {
    const [event] = buildTimeline({ trades: [trade({})] });
    expect(event.text).toBe("Sold 26000 CE, 65 at ₹21.40");
    expect(event.ids).toBe("order o1");
  });

  it("puts the newest first across fills, decisions and runs", () => {
    const request = {
      request_id: "req_1", created_at: "2026-12-16T05:30:00Z", decision_at: "2026-12-16T05:32:31Z", decision_kind: "approve", decision_actor: "owner", status: "executed", refusal_code: null, updated_at: "2026-12-16T05:33:00Z",
      execution_detail: {}, refusal_detail: {},
    } as unknown as ExecutionRequestRow;
    const job = { job_id: "j1", status: "stopped", created_at: "2026-12-16T03:00:00Z" } as HostedJobSummary;
    const events = buildTimeline({ trades: [trade({})], requests: [request], jobs: [job] });
    expect(events.map((event) => event.text)).toEqual([
      "Sold 26000 CE, 65 at ₹21.40",
      "Approved by you.",
      "Asked to trade: Trade request.",
      expect.stringMatching(/^Ran\./),
    ]);
  });

  it.each([
    ["manual", "app:admin", "Approved by you."],
    ["automatic", "owner", "Approved automatically."],
  ])("uses the %s decision kind even when the actor looks different", (kind, actor, text) => {
    const request = {
      request_id: "r", decision_at: "2026-12-22T07:25:54Z", decision_kind: kind,
      decision_actor: actor, status: "executed",
    } as ExecutionRequestRow;
    expect(buildTimeline({ requests: [request] })[0].text).toBe(text);
  });

  it("says a refused request was not placed, in a sentence", () => {
    const request = { request_id: "r", created_at: null, decision_at: null, decision_kind: null, status: "refused", refusal_code: "MARKET_CLOSED", updated_at: "2026-12-16T05:30:00Z", execution_detail: {}, refusal_detail: {} } as unknown as ExecutionRequestRow;
    const [event] = buildTimeline({ requests: [request] });
    expect(event.text).toMatch(/^Not placed\. The market was closed/);
    expect(event.tone).toBe("warn");
  });

  it("shows the clock for today and the day for older events, in IST", () => {
    const now = new Date("2026-12-16T06:00:00Z");
    expect(eventTimeLabel("2026-12-16T05:32:36Z", now)).toBe("11:02:36");
    expect(eventTimeLabel("2026-12-09T04:00:00Z", now)).toBe("Wed 9 Dec 09:30");
    expect(shortSymbol("NIFTYBEES")).toBe("NIFTYBEES");
  });
});
