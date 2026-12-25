import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AlertsPage } from "./alerts-page";
import { MarketScans } from "./market-scans";
import { snoozeTimes } from "./watching-list";
import type { AlertsTrigger, AlertsWorkflowSummary } from "@/features/alerts/types";

const replaceMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: replaceMock, push: vi.fn() }),
  usePathname: () => "/alerts",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

vi.mock("@/features/alerts/api", () => ({
  fetchAlertsScopes: vi.fn(),
  fetchAlertsWorkflows: vi.fn(),
  pauseAlertsWorkflow: vi.fn(),
  resumeAlertsWorkflow: vi.fn(),
  fetchAlertsTriggers: vi.fn(),
  watchAlertsWorkflowAgain: vi.fn(),
}));

const LIVE_QUOTE = {
  instrument_key: "NSE:INFY",
  broker_token: 1,
  last_price: 1500,
  change_absolute: null,
  change_percent: null,
  ohlc: null,
  exchange_timestamp: null,
  received_at: null,
  server_time: null,
  age_ms: 800,
  session_state: "open" as const,
  freshness: "LIVE" as const,
  origin: "tick" as const,
};

vi.mock("@/features/alerts/lib/market-stream", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/features/alerts/lib/market-stream")>();
  class StubStream {
    register() {
      return () => undefined;
    }
    subscribeQuote(_key: string, listener: (quote: unknown) => void) {
      listener(LIVE_QUOTE);
      return () => undefined;
    }
    subscribeStatus() {
      return () => undefined;
    }
    getQuote() {
      return LIVE_QUOTE;
    }
    getStatus() {
      return { state: "live" as const, runtime: null, error: null, frames: 1, reconnects: 0 };
    }
    destroy() {
      return undefined;
    }
  }
  return { ...actual, AlertsMarketStream: StubStream };
});

vi.mock("@/features/assistant/components/assistant-watches", () => ({ AssistantWatches: () => null }));

import {
  fetchAlertsScopes, fetchAlertsTriggers, fetchAlertsWorkflows, pauseAlertsWorkflow, watchAlertsWorkflowAgain,
} from "@/features/alerts/api";

function renderPage(ui: ReactElement = <AlertsPage />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function workflow(partial: Partial<AlertsWorkflowSummary> = {}): AlertsWorkflowSummary {
  return {
    workflow_id: "wf-1",
    name: "NIFTY breakout",
    archived: false,
    archived_at: null,
    created_at: null,
    updated_at: null,
    latest_revision: null,
    active_revision: {
      revision_id: "r1",
      revision: 1,
      status: "active",
      canonical_hash: "hash",
      created_at: null,
      activated_at: null,
    },
    kind: "alert",
    instruments: ["NSE:INFY"],
    instrument_summary: "NSE:INFY",
    has_universe: false,
    alerts: [],
    channels: ["telegram-primary"],
    warnings: [],
    subscription_count: 1,
    freshness: {
      last_evaluated_at: null,
      evaluation_age_s: 12,
      subscription_count: 1,
      stale_subscriptions: 0,
      stale: false,
      stale_after_seconds: 300,
    },
    ...partial,
  };
}

const list = (...workflows: AlertsWorkflowSummary[]) =>
  vi.mocked(fetchAlertsWorkflows).mockResolvedValue({ ok: true, scope: "paper-a", workflows } as never);

function trigger(partial: Partial<AlertsTrigger> = {}): AlertsTrigger {
  return {
    id: "e-1",
    workflow_id: "wf-1",
    workflow_name: "NIFTY breakout",
    kind: "alert",
    instrument_key: "NSE:INFY",
    fired_at: "2026-12-24T04:32:05+00:00",
    reasons: ["Price crossed above 1,600: it was 1,598.50, then 1,601"],
    others: [],
    basis: "Checked on the live price",
    members: [],
    member_count: 0,
    deliveries: [],
    ...partial,
  };
}
const feed = (...triggers: AlertsTrigger[]) =>
  vi.mocked(fetchAlertsTriggers).mockResolvedValue({ ok: true, triggers, next_before: null });

const screener = () =>
  workflow({
    workflow_id: "s-1",
    name: "Gap scan",
    kind: "screener",
    instruments: [],
    instrument_summary: "NIFTY 50",
    has_universe: true,
  });

beforeEach(() => {
  vi.clearAllMocks();
  window.history.pushState({}, "", "/");
  vi.mocked(fetchAlertsScopes).mockResolvedValue({
    ok: true,
    scopes: [{ scope: "paper-a", is_default: true, has_data: true }],
    note: "",
  } as never);
  feed();
});

describe("Alerts, Watching", () => {
  it("shows the stock, the rule in words, the last check, the distance and where it sends", async () => {
    list(workflow({
      rule_text: "Price crosses above 1,600",
      rule: { field: "ltp", operator: "crosses_above", value: 1600, clock: "ltp", timeframe: "day" } as never,
      freshness: {
        last_evaluated_at: "2026-09-15T10:00:00+00:00", evaluation_age_s: 12, subscription_count: 1,
        stale_subscriptions: 0, stale: false, stale_after_seconds: 300,
      },
    }));
    renderPage();
    const row = (await screen.findByRole("link", { name: "INFY" })).closest("li") as HTMLElement;
    expect(within(row).getByText("Price crosses above 1,600")).toBeInTheDocument();
    expect(within(row).getByText(/checked 12s ago/)).toBeInTheDocument();
    expect(within(row).getByText("₹100.00 (6.7%) to go")).toBeInTheDocument();
    expect(within(row).getByText(/Sends to telegram-primary/)).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Watching 1" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByRole("tab")).toHaveLength(2);
  });

  it("pauses from the row, and a paused rule stays listed with Resume", async () => {
    list(workflow());
    vi.mocked(pauseAlertsWorkflow).mockResolvedValue({ ok: true } as never);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Pause INFY" }));
    await waitFor(() => expect(pauseAlertsWorkflow).toHaveBeenCalledWith("wf-1", "paper-a", undefined));
    list(workflow({ lifecycle_state: "paused" } as never));
    renderPage();
    expect((await screen.findAllByRole("button", { name: "Resume INFY" })).length).toBeGreaterThan(0);
  });

  it("snoozes from the row, and says when a snoozed rule goes on", async () => {
    list(workflow());
    vi.mocked(pauseAlertsWorkflow).mockResolvedValue({ ok: true } as never);
    const view = renderPage();
    fireEvent.keyDown(await screen.findByRole("button", { name: /More.*INFY|INFY.*more/i }), { key: "Enter" });
    fireEvent.click(await screen.findByRole("menuitem", { name: "Snooze until tomorrow, 09:00" }));
    await waitFor(() => expect(pauseAlertsWorkflow).toHaveBeenCalledWith("wf-1", "paper-a", expect.stringMatching(/T03:30:00.000Z$/)));
    view.unmount();
    list(workflow({ lifecycle_state: "paused", snoozed_until: "2026-12-28T03:30:00+00:00" } as never));
    renderPage();
    expect(await screen.findByText(/Goes on by itself 28 Dec 2026, 09:00/)).toBeInTheDocument();
  });

  it("counts a snooze in Indian days", () => {
    // 01:00 on 26 December in India is still the 25th in UTC.
    expect(snoozeTimes(new Date("2026-12-25T19:30:00Z")).map((item) => item.until)).toEqual([
      "2026-12-25T20:30:00.000Z", "2026-12-27T03:30:00.000Z", "2027-01-02T03:30:00.000Z",
    ]);
  });

  it("does not make a never-checked rule look healthy, and says what is wrong with a broken one", async () => {
    list(workflow({
      freshness: { last_evaluated_at: null, evaluation_age_s: null, subscription_count: 0, stale_subscriptions: 0, stale: null, stale_after_seconds: 300 },
      warnings: [{ where: "alert:main", code: "level_only_transition", message: "This rule can never fire.", severity: "error" }],
    }));
    renderPage();
    expect(await screen.findByText("not checked yet")).toBeInTheDocument();
    expect(screen.getByText("Needs attention")).toBeInTheDocument();
    expect(screen.getByText("This rule can never fire.")).toBeInTheDocument();
  });

  it("includes scheduled scans, and keeps finished, draft and archived rules findable", async () => {
    list(
      workflow(),
      { ...screener(), schedule: { every: "900s" }, last_run: { run_id: "r", status: "failed", at: "2026-12-24T04:30:00+00:00", failure_reason: "No candles" } },
      workflow({ workflow_id: "wf-2", instruments: ["NSE:TCS"], lifecycle_state: "triggered" } as never),
      workflow({ workflow_id: "wf-3", instruments: ["NSE:SBIN"], archived: true, lifecycle_state: "archived" } as never),
    );
    renderPage();
    expect(await screen.findByRole("link", { name: "Gap scan" })).toHaveAttribute("href", "/alerts/screeners/s-1");
    expect(screen.getByText(/Runs every 15 minutes/)).toBeInTheDocument();
    expect(screen.getByText(/Last run failed 24 Dec 2026, 10:00 IST/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "TCS" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "finished" } });
    expect(screen.getByRole("link", { name: "TCS" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "archived" } });
    expect(screen.getByRole("link", { name: "SBIN" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "running" } });
    fireEvent.change(screen.getByLabelText("Search alerts"), { target: { value: "sbin" } });
    expect(screen.getByText("Nothing here matches “sbin”.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /1 more match/ })).toBeInTheDocument();
  });

  it("opens a chat search link over every state", async () => {
    window.history.pushState({}, "", "/alerts?filter=all&q=TCS");
    list(workflow(), workflow({ workflow_id: "wf-2", instruments: ["NSE:TCS"], lifecycle_state: "triggered" } as never));
    renderPage();
    expect(await screen.findByRole("link", { name: "TCS" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "INFY" })).not.toBeInTheDocument();
  });

  it("tells an empty list apart from one that failed to load", async () => {
    list();
    renderPage();
    expect(await screen.findByText(/Nothing is being watched/)).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /new alert/i })[0]).toHaveAttribute("href", "/alerts/new");
    vi.mocked(fetchAlertsWorkflows).mockRejectedValue(new Error("boom"));
    renderPage();
    expect(await screen.findByText("Could not load alerts")).toBeInTheDocument();
    expect(screen.getByText("boom")).toBeInTheDocument();
  });
});

describe("Alerts, Triggered", () => {
  beforeEach(() => window.history.pushState({}, "", "/alerts?tab=triggered"));

  it("says why it fired with the recorded values, the time in India and what happened to the message", async () => {
    list(workflow());
    feed(trigger({
      deliveries: [
        { channel: "my-phone", provider: "telegram", total: 1, sent: 1, failed: 0, pending: 0, error: null },
        { channel: "backup", provider: "ntfy", total: 1, sent: 0, failed: 1, pending: 0, error: "timeout" },
        { channel: "evening", provider: "ntfy", total: 1, sent: 0, failed: 0, pending: 1, error: null, held_until: "2026-12-24T12:30:00+00:00" },
      ],
    }));
    renderPage();
    expect(await screen.findByText("Price crossed above 1,600: it was 1,598.50, then 1,601")).toBeInTheDocument();
    expect(screen.getByText("10:02:05")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "24 Dec 2026" })).toBeInTheDocument();
    expect(screen.getByText("Sent to my-phone.")).toBeInTheDocument();
    expect(screen.getByText("Could not send to backup: timeout.")).toBeInTheDocument();
    expect(screen.getByText(/Will be sent to evening 24 Dec 2026, 18:00.*as you chose/)).toBeInTheDocument();
    expect(screen.getByText("Still watching")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Watch again" })).not.toBeInTheDocument();
  });

  it("restarts a finished one-time rule, once per rule", async () => {
    list(workflow({ lifecycle_state: "triggered", channels: [] } as never));
    feed(trigger(), trigger({ id: "e-0", fired_at: "2026-12-23T04:32:05+00:00" }));
    vi.mocked(watchAlertsWorkflowAgain).mockResolvedValue({ ok: true } as never);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Watch again" }));
    await waitFor(() => expect(watchAlertsWorkflowAgain).toHaveBeenCalledWith("wf-1", "paper-a"));
    expect(screen.getAllByText("Shown in the app only.")).toHaveLength(2);
  });

  it("shows a scan as one entry, and never invents a reason it cannot read", async () => {
    list(screener());
    feed(
      trigger({
        id: "g", workflow_id: "s-1", workflow_name: "Gap scan", kind: "screener", instrument_key: null, reasons: [], basis: null,
        member_count: 2,
        members: [
          { instrument_key: "NSE:TCS", action: "entry", rank: 1, prev_rank: null, close: 4000, change_pct: 2.5 },
          { instrument_key: "NSE:SBIN", action: "exit", rank: null, prev_rank: 3, close: null, change_pct: null },
        ],
      }),
      trigger({ id: "old", reasons: [], basis: null }),
    );
    renderPage();
    expect(await screen.findByText("Gap scan: 2 stocks changed")).toBeInTheDocument();
    expect(screen.getByText(/TCS ₹4,000\.00 \(\+2\.50%\)/)).toBeInTheDocument();
    expect(screen.getByText("Left:")).toBeInTheDocument();
    expect(screen.getByText(/saved in an older form/)).toBeInTheDocument();
  });
});

describe("Market scans", () => {
  it("lists only the chosen account's scans, with links that keep it", async () => {
    window.history.pushState({}, "", "/alerts/screeners?view=classic&scope=paper-b");
    vi.mocked(fetchAlertsScopes).mockResolvedValue({
      ok: true,
      scopes: [
        { scope: "paper-a", is_default: true, has_data: true },
        { scope: "paper-b", is_default: false, has_data: true },
      ],
      note: "",
    } as never);
    list(workflow(), screener());
    renderPage(<MarketScans />);
    expect(await screen.findByRole("link", { name: "Gap scan" })).toHaveAttribute("href", "/alerts/screeners/s-1?scope=paper-b");
    expect(screen.getByRole("link", { name: "New scan" })).toHaveAttribute("href", "/alerts/screeners/new?scope=paper-b");
    expect(screen.queryByRole("link", { name: "INFY" })).not.toBeInTheDocument();
    expect(fetchAlertsWorkflows).toHaveBeenCalledWith({ scope: "paper-b", includeArchived: false });
  });
});
