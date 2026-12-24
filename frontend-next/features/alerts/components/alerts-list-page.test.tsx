import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AlertsListPage, ClassicScreeners } from "./alerts-list-page";
import type { AlertsWorkflowSummary } from "@/features/alerts/types";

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

import { fetchAlertsScopes, fetchAlertsWorkflows } from "@/features/alerts/api";

function renderPage(ui: ReactElement = <AlertsListPage />) {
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
});

describe("AlertsListPage", () => {
  it("renders lifecycle and freshness as separate signals", async () => {
    // The row answers two different questions: is the alert switched on
    // (lifecycle/state) and is the market data current (freshness). One badge
    // must never stand in for the other.
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-a",
      workflows: [
        workflow({
          freshness: {
            last_evaluated_at: "2026-09-15T10:00:00+00:00",
            evaluation_age_s: 12,
            subscription_count: 1,
            stale_subscriptions: 0,
            stale: false,
            stale_after_seconds: 300,
          },
        }),
      ],
    } as never);

    renderPage();

    expect(await screen.findByText("NIFTY breakout")).toBeInTheDocument();
    // lifecycle: active with a real evaluation and a live feed
    expect(screen.getByText("Watching")).toBeInTheDocument();
    // freshness: independent of the lifecycle
    expect(screen.getByText("Live price")).toBeInTheDocument();
    expect(screen.getByText(/checked 12s ago/)).toBeInTheDocument();
    expect(screen.getByText(/NSE:INFY/)).toBeInTheDocument();
  });

  it("shows 'not checked yet' when the backend reports stale === null", async () => {
    // A never-evaluated workflow must not read as healthy. stale === null is the
    // API's explicit "nothing has been evaluated" signal.
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-a",
      workflows: [
        workflow({
          freshness: {
            last_evaluated_at: null,
            evaluation_age_s: null,
            subscription_count: 0,
            stale_subscriptions: 0,
            stale: null,
            stale_after_seconds: 300,
          },
        }),
      ],
    } as never);

    renderPage();

    await screen.findByText("NIFTY breakout");
    expect(screen.getByText("not checked yet")).toBeInTheDocument();
  });

  it("surfaces a never-firing warning badge with its message", async () => {
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-a",
      workflows: [
        workflow({
          warnings: [
            {
              where: "alert:main",
              code: "level_only_transition",
              message: "a level condition cannot emit this transition trigger",
              severity: "error",
            },
          ],
        }),
      ],
    } as never);

    renderPage();

    // The state badge carries the verdict; the message and its code live in the
    // row's diagnostics rather than in the row's headline.
    await screen.findByText("NIFTY breakout");
    const table = screen.getByRole("table");
    expect(within(table).getByText("Needs attention")).toBeInTheDocument();
    fireEvent.click(within(table).getByText("Details"));
    expect(
      screen.getByText("a level condition cannot emit this transition trigger"),
    ).toBeInTheDocument();
    expect(screen.getByText(/level_only_transition/)).toBeInTheDocument();
  });

  it("renders an empty state that distinguishes empty from unauthorized", async () => {
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-a",
      workflows: [],
    } as never);

    renderPage();

    expect(await screen.findByText("No alerts yet")).toBeInTheDocument();
    expect(screen.getByText(/when a price crosses a level you choose/i)).toBeInTheDocument();
  });

  it("renders a destructive alert when the list request fails", async () => {
    vi.mocked(fetchAlertsWorkflows).mockRejectedValue(new Error("boom"));

    renderPage();

    expect(await screen.findByText("Could not load alerts")).toBeInTheDocument();
    expect(screen.getByText("boom")).toBeInTheDocument();
  });

  it("leaves screeners to the Screeners page and links there", async () => {
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-a",
      workflows: [workflow(), screener()],
    } as never);

    renderPage();

    expect(await screen.findByText("NIFTY breakout")).toBeInTheDocument();
    expect(screen.queryByText("Gap scan")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Screeners" })).toHaveAttribute("href", "/alerts/screeners");
    expect(screen.queryByRole("link", { name: /new screener/i })).not.toBeInTheDocument();
  });

  it("lists only the chosen account's classic screeners, with links that keep it", async () => {
    window.history.pushState({}, "", "/alerts/screeners?view=classic&scope=paper-b");
    vi.mocked(fetchAlertsScopes).mockResolvedValue({
      ok: true,
      scopes: [
        { scope: "paper-a", is_default: true, has_data: true },
        { scope: "paper-b", is_default: false, has_data: true },
      ],
      note: "",
    } as never);
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-b",
      workflows: [workflow(), screener()],
    } as never);

    renderPage(<ClassicScreeners />);

    expect(await screen.findByRole("link", { name: "Gap scan" })).toHaveAttribute(
      "href",
      "/alerts/screeners/s-1?scope=paper-b",
    );
    expect(screen.getByRole("link", { name: /new classic screener/i })).toHaveAttribute(
      "href",
      "/alerts/screeners/new?scope=paper-b",
    );
    expect(screen.queryByText("NIFTY breakout")).not.toBeInTheDocument();
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
    expect(fetchAlertsWorkflows).toHaveBeenCalledTimes(1);
    expect(fetchAlertsWorkflows).toHaveBeenCalledWith({ scope: "paper-b", includeArchived: false });
  });

  it("exposes the archived toggle and the new-alert entry point", async () => {
    vi.mocked(fetchAlertsWorkflows).mockResolvedValue({
      ok: true,
      scope: "paper-a",
      workflows: [],
    } as never);

    renderPage();

    expect(await screen.findByLabelText("Include archived")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /new alert/i })).toHaveAttribute(
      "href",
      "/alerts/new",
    );
  });
});
