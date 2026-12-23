import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DecisionJournal } from "@/features/strategies/components/decision-journal";
import type { Decision, DecisionJournalData } from "@/features/strategies/hooks/use-decision-journal";

const api = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ apiFetch: api.apiFetch }));

const decision = (over: Partial<Decision> = {}): Decision => ({
  id: "e-2",
  job_id: "j-1",
  at: "2026-12-21T04:42:00Z",
  version: 3,
  outcome: "refused",
  explanation: "This proposal was rejected at approval.",
  strategy_summary: "Monthly ranking refreshed.",
  target_kind: "target_weights",
  changes: [{ instrument: "NSE:ABC", previous: 4, target: 6 }],
  changes_total: 1,
  execution: { status: "not_started", message: "No order was sent for this decision.", steps: [], truncated: false },
  ...over,
});

const hold = decision({
  id: "e-1", outcome: "hold", explanation: "The strategy ran and chose no change.", changes: null, changes_total: null,
  execution: { status: "not_applicable", message: "", steps: [], truncated: false },
});

const journal = (over: Partial<DecisionJournalData> = {}): DecisionJournalData => ({
  strategy_id: "s 1",
  environment: "paper",
  as_of: "2026-12-21T05:00:00Z",
  newest_version: 3,
  decisions: [decision(), hold],
  comparison: {
    holdings_known: true, holdings_as_of: "2026-12-21T04:50:00Z", total: 2, matched: 1,
    rows: [
      { instrument: "NSE:ABC", product: "CNC", target: 6, held: 4, status: "different" },
      { instrument: "NSE:XYZ", product: "CNC", target: 1, held: 1, status: "matched" },
    ],
  },
  ...over,
});

function show(mode = "paper") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <DecisionJournal strategyId="s 1" mode={mode} />
    </QueryClientProvider>,
  );
}

beforeEach(() => { api.apiFetch.mockReset(); });
afterEach(cleanup);

describe("DecisionJournal", () => {
  it("shows a refused plan as planned, beside what is actually held", async () => {
    api.apiFetch.mockResolvedValue(journal());
    show();
    expect(await screen.findByText("Refused")).toBeTruthy();
    expect(api.apiFetch.mock.calls[0][0]).toBe("/api/strategies/s%201/decisions?environment=paper");
    expect(screen.getByText(/These are not fills/)).toBeTruthy();
    expect(screen.getByText(/4 → 6/)).toBeTruthy();
    expect(screen.getAllByText(/Strategy note · Monthly ranking refreshed/).length).toBeGreaterThan(0);
    expect(screen.queryByText("Orders from this decision")).toBeNull();
    expect(screen.getByText(/1 of 2 match\./)).toBeTruthy();
    const row = within(screen.getByRole("table")).getByText("NSE:ABC").closest("tr");
    expect(row?.textContent).toBe("NSE:ABC64Different");
    expect(screen.getByText("Earlier decisions (1)").closest("details")?.open).toBe(false);
  });

  it("keeps unconfirmed holdings and fills unknown instead of zero", async () => {
    api.apiFetch.mockResolvedValue(journal({
      decisions: [decision({
        outcome: "proposed", explanation: "The strategy proposed a change.",
        execution: {
          status: "unknown", message: "At least one order has no confirmed outcome.", truncated: false,
          steps: [{ symbol: "ABC", side: "BUY", requested_quantity: 2, filled_quantity: null, pending_quantity: null, status: "unknown" }],
        },
      })],
      comparison: {
        holdings_known: false, holdings_as_of: null, total: 1, matched: 0,
        rows: [{ instrument: "NSE:ABC", product: null, target: 6, held: null, status: "unknown" }],
      },
    }));
    show();
    expect(await screen.findByText("Outcome not confirmed")).toBeTruthy();
    expect(screen.getByText(/requested 2, filled Not known/)).toBeTruthy();
    expect(screen.getByText(/holdings are not confirmed yet/)).toBeTruthy();
    expect(within(screen.getByRole("table")).getByText("Not known")).toBeTruthy();
  });

  it("stays useful with a partial or empty history", async () => {
    api.apiFetch.mockResolvedValue(journal({ decisions: [hold], comparison: null, newest_version: 4 }));
    show();
    expect(await screen.findByText("No change")).toBeTruthy();
    expect(screen.getByText(/no recorded target quantities/)).toBeTruthy();
    expect(screen.getByText(/The newest version is 4/)).toBeTruthy();
    cleanup();

    api.apiFetch.mockResolvedValue(journal({ decisions: [], comparison: null }));
    show();
    expect(await screen.findByText(/No recent decision is recorded/)).toBeTruthy();
  });

  it("offers a retry on failure and reads nothing for another mode", async () => {
    api.apiFetch.mockRejectedValue(new Error("boom"));
    show("live");
    expect(await screen.findByText("Could not load recent decisions.")).toBeTruthy();
    cleanup();
    api.apiFetch.mockClear();
    expect(show("dry_run").container.innerHTML).toBe("");
    expect(api.apiFetch).not.toHaveBeenCalled();
  });
});
