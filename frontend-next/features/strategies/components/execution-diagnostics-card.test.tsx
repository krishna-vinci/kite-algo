import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { fetchExecutionDiagnostics } from "@/lib/hosted-strategies/api";
import { ExecutionDiagnosticsCard } from "./execution-diagnostics-card";

vi.mock("@/lib/hosted-strategies/api", () => ({ fetchExecutionDiagnostics: vi.fn() }));

it("shows recorded ACK and partial fills separately and leaves missing slippage unknown", async () => {
  const stamp = "2026-12-17T04:00:00.000Z";
  vi.mocked(fetchExecutionDiagnostics).mockResolvedValue({
    job_id: "job-1", run_id: "run-1", environment: "live", truncated: false,
    evaluations: [{
      evaluation_id: "eval-1", plan_id: "plan-1", request_id: "req-1", status: "delivered", input_at: null,
      decision_at: null, proposal_at: stamp, queued_at: stamp, dispatch_started_at: stamp, input_to_decision_ms: null,
      dispatch_queue_ms: 0,
      legs: [{ step_no: 1, state: "partial", exchange: "NSE", symbol: "TEST", product: "CNC", side: "BUY",
        requested_quantity: 10, outstanding_quantity: 6, bid: 149, ask: 151, quote_as_of: stamp,
        decision_to_last_fill_ms: null, charges_inr: 4.5, charges_status: "estimated",
        target_quantity: 10, filled_quantity: 4, writer_claimed_at: stamp, broker_placed_at: null, broker_sent_at: null,
        ack_recorded_at: stamp, first_fill_at: "2026-12-17T04:00:03.000Z", last_fill_at: "2026-12-17T04:00:07.000Z",
        claim_to_ack_ms: 20, ack_to_first_fill_ms: 3000, fill_span_ms: 4000, decision_price: null, average_fill_price: 150,
        slippage_per_unit: null, fill_coverage: "observed", broker_order_ids: ["fake-broker-order"] }],
    }],
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ExecutionDiagnosticsCard strategyId="strategy-1" jobId="job-1" running={false} />
    </QueryClientProvider>,
  );
  expect(fetchExecutionDiagnostics).not.toHaveBeenCalled();
  await userEvent.setup().click(screen.getByText("Execution diagnostics"));
  expect(await screen.findByText("4 of 10")).toBeInTheDocument();
  expect(fetchExecutionDiagnostics).toHaveBeenCalledWith("strategy-1", "job-1", expect.any(AbortSignal));
  for (const [label, value] of [["Broker send", "Unknown"], ["Recorded ACK to first fill", "3.000 s"],
    ["First to last fill", "4.000 s"], ["Adverse slippage per unit (₹)", "Unknown"],
    ["Release bid / ask (₹)", "149.00 / 151.00"], ["Charges (₹)", "4.50 (estimated)"],
    ["Unfilled quantity", "6"], ["Decision to last fill", "Unknown"], ["Average fill price (₹)", "150.00"]]) {
    expect(within(screen.getByText(label).parentElement!).getByText(value)).toBeInTheDocument();
  }
});
