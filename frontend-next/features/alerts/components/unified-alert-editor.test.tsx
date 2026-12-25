/**
 * The alert form: the common rule on one short page, nothing guessed, nothing
 * sent anywhere unless it was ticked, and an edit that never changes whether the
 * alert is running.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { AlertDraft } from "@/features/alerts/lib/authoring";
import { documentToDraft, emptyDraft } from "@/features/alerts/lib/authoring";

vi.mock("@/features/alerts/api", () => ({
  fetchAlertsCapabilities: vi.fn(),
  fetchAlertsChannels: vi.fn(),
  fetchAlertsUniverse: vi.fn(),
  createAlertsWorkflow: vi.fn(),
  patchAlertsWorkflow: vi.fn(),
  activateAlertsWorkflow: vi.fn(),
  validateAlertsWorkflow: vi.fn(),
  previewAlertsWorkflow: vi.fn(),
  fetchAlertsWorkflow: vi.fn(),
  watchAlertsWorkflowAgain: vi.fn(),
  fetchWatchablePositions: vi.fn(),
  fetchOptionChain: vi.fn(),
}));

vi.mock("@/features/alerts/components/advanced-definition-editor", () => ({
  AdvancedDefinitionEditor: ({ reason }: { reason?: string }) => (
    <div data-testid="code-view">code view {reason ?? ""}</div>
  ),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

// A stub stream keeps the live-price hooks deterministic without a socket.
const QUOTE = {
  instrument_key: "MCX:GOLD26DECFUT",
  broker_token: 111,
  last_price: 124_860,
  change_absolute: 400,
  change_percent: 0.32,
  ohlc: null,
  exchange_timestamp: "2026-09-15T11:00:00+00:00",
  received_at: "2026-09-15T11:00:01+00:00",
  server_time: "2026-09-15T11:00:01+00:00",
  age_ms: 1200,
  session_state: "open" as const,
  freshness: "LIVE" as const,
  origin: "tick" as const,
};

vi.mock("@/features/alerts/lib/market-stream", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/features/alerts/lib/market-stream")>();
  class StubStream {
    static instances: StubStream[] = [];
    registrations: string[] = [];
    constructor() {
      StubStream.instances.push(this);
    }
    register(key: string | null | undefined) {
      if (key) this.registrations.push(key);
      return () => undefined;
    }
    subscribeQuote(key: string, listener: (quote: unknown) => void) {
      if (key === QUOTE.instrument_key) listener(QUOTE);
      return () => undefined;
    }
    subscribeStatus() {
      return () => undefined;
    }
    getQuote(key?: string | null) {
      return key === QUOTE.instrument_key ? QUOTE : undefined;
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

import {
  activateAlertsWorkflow,
  createAlertsWorkflow,
  fetchAlertsCapabilities,
  fetchAlertsChannels,
  fetchAlertsWorkflow,
  fetchOptionChain,
  fetchWatchablePositions,
  patchAlertsWorkflow,
  previewAlertsWorkflow,
  validateAlertsWorkflow,
  watchAlertsWorkflowAgain,
} from "@/features/alerts/api";
import { AlertsMarketStreamProvider } from "@/features/alerts/hooks/use-market-stream";
import { UnifiedAlertEditor, type UnifiedEditorMode } from "./unified-alert-editor";

function renderWithQuery(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AlertsMarketStreamProvider scope="app:admin">{ui}</AlertsMarketStreamProvider>
    </QueryClientProvider>,
  );
}

function capabilities() {
  return {
    ok: true,
    capabilities: {
      operators: { crosses_above: "crossing", crosses_below: "crossing", gt: "level", lt: "level", rises_pct: "pct", falls_pct: "pct" },
      fields: ["ltp", "close", "change_pct"],
      fundamentals_fields: [],
      fundamentals_source: { table: "t", description: "", freshness_keys: [], columns: {} },
      clocks: { ltp: { label: "ltp" }, candle_close: { label: "candle_close" } },
      clock_aliases: {},
      triggers: ["once", "on_transition"],
      timeframes: ["minute", "5minute", "15minute", "day"],
      sessions: ["nse_equity", "mcx_commodity"],
      session_exchanges: { nse_equity: ["NSE", "NFO"], mcx_commodity: ["MCX"] },
      features: {
        rsi: { params: { period: { min: 2, max: 500 } }, inputs: ["close"], outputs: ["rsi"] },
        ema: {
          params: { period: { min: 1, max: 500 } },
          defaults: { period: 9 },
          inputs: ["close"],
          outputs: ["ema"],
        },
      },
      arithmetic: [],
      limits: { max_instruments: 100, max_conditions_per_group: 10 },
      hysteresis: { threshold: "constant" },
      stage_types: ["signal", "filter"],
      pairs: {},
      pair_lookback_bounds: [1, 100],
      pair_max_skew_bars: 5,
      breadth_modes: {},
      breadth_semantics: "",
      universe_ref_kinds: ["universe"],
      universe_index_source_lists: [],
      universe_source_kinds: ["explicit"],
      screener: {
        attachment_triggers: [],
        attachment_hysteresis: {},
        schedule_calendars: ["nse_equity"],
        schedule_note: "",
        stored_data_fields: [],
        run_statuses: [],
        tie_break: "",
      },
    },
  } as never;
}

function draftWithInstrument(overrides: Partial<AlertDraft> = {}): AlertDraft {
  const base = emptyDraft();
  return {
    ...base,
    instruments: ["MCX:GOLD26DECFUT"],
    session: "mcx_commodity",
    clock: "ltp",
    conditions: [
      { left: { kind: "field", name: "ltp" }, op: "crosses_above", right: { kind: "constant", value: 125_000 } },
    ],
    ...overrides,
  };
}

beforeAll(() => {
  // Radix Select scrolls its highlighted option into view; jsdom has no layout.
  Element.prototype.scrollIntoView = Element.prototype.scrollIntoView ?? (() => undefined);
});

afterEach(() => {
  cleanup();
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchAlertsCapabilities).mockResolvedValue(capabilities());
  vi.mocked(fetchAlertsChannels).mockResolvedValue({
    ok: true,
    channels: [
      { channel_id: "c1", name: "telegram_ops", provider: "telegram", enabled: true, secret_env: "T" },
    ],
  } as never);
});

const create = (initialDraft: AlertDraft = draftWithInstrument()) =>
  renderWithQuery(<UnifiedAlertEditor scope="app:admin" mode={{ kind: "create" }} initialDraft={initialDraft} />);
const edit = (state: "active" | "paused" | "triggered" | "draft", extra: Partial<Extract<UnifiedEditorMode, { kind: "edit" }>> = {}) =>
  renderWithQuery(
    <UnifiedAlertEditor
      scope="app:admin" initialDraft={draftWithInstrument()}
      mode={{ kind: "edit", workflowId: "wf-1", expectedRevision: 3, baseDocument: { version: 1 }, workflowName: "GOLD breakout", yaml: null, state, ...extra }}
    />,
  );
const button = (name: string) => screen.getByRole("button", { name });
const savedDocument = () =>
  (vi.mocked(createAlertsWorkflow).mock.calls[0][0] as unknown as {
    document: { stages: Array<Record<string, never>>; alerts: Array<Record<string, unknown>> };
  }).document;

describe("the alert form", () => {
  it("asks for the four things in order and says in one sentence what will be saved", async () => {
    create();
    for (const title of ["What to watch", "Tell me when", "How often", "Send to"]) {
      expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    }
    expect(screen.getByText("₹1,24,860.00")).toBeInTheDocument();
    expect(screen.getByText(/₹140\.00 above the current price/)).toBeInTheDocument();
    const summary = screen.getByTestId("alert-summary");
    expect(summary).toHaveTextContent("GOLD26DECFUT crosses above ₹1,25,000.00");
    expect(summary).toHaveTextContent("Shown in the app only.");
    fireEvent.click(screen.getByRole("radio", { name: "Once a day" }));
    expect(summary).toHaveTextContent("at most once a day");
    expect(screen.getByText(/never place orders/)).toBeInTheDocument();
  });

  it("asks for the missing side instead of guessing, and cannot be saved without it", async () => {
    create(draftWithInstrument({
      conditions: [{ left: { kind: "field", name: "ltp" }, op: "", right: { kind: "constant", value: Number.NaN } }],
    }));
    expect(await screen.findByText("Choose the direction: up or down.")).toBeInTheDocument();
    expect(button("Create alert")).toBeDisabled();
    expect(button("Save as draft")).toBeDisabled();
    fireEvent.click(screen.getByRole("radio", { name: "Crosses below" }));
    expect(screen.getByText("Enter the price.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Price level"), { target: { value: "120000" } });
    expect(button("Create alert")).toBeEnabled();
  });

  it("sends nowhere unless a destination is ticked, and then saves exactly that", async () => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    create();
    const box = await screen.findByRole("checkbox", { name: /telegram_ops/ });
    expect(box).not.toBeChecked();
    expect(screen.getByText(/No message will reach your phone/)).toBeInTheDocument();
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalledTimes(1));
    expect(savedDocument().alerts[0].channels).toEqual([]);

    vi.mocked(createAlertsWorkflow).mockClear();
    fireEvent.click(box);
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalledTimes(1));
    expect(savedDocument().alerts[0].channels).toEqual(["telegram_ops"]);
  });

  it("offers urgent only where a message could be kept waiting", async () => {
    vi.mocked(fetchAlertsChannels).mockResolvedValue({
      ok: true,
      channels: [
        { channel_id: "c1", name: "loud", provider: "telegram", enabled: true, secret_env: "T", destination: {} },
        { channel_id: "c2", name: "calm", provider: "telegram", enabled: true, secret_env: "T", destination: { preferences: { quiet_from: "22:00", quiet_to: "07:00" } } },
      ],
    } as never);
    create();
    fireEvent.click(await screen.findByRole("checkbox", { name: /loud/ }));
    expect(screen.queryByRole("checkbox", { name: /Urgent/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: /calm/ }));
    fireEvent.click(await screen.findByRole("checkbox", { name: /Urgent/ }));
    expect(screen.getByRole("checkbox", { name: /Urgent/ })).toBeChecked();
  });

  it("keeps a stored destination visible after it was turned off", async () => {
    const draft = draftWithInstrument();
    create({ ...draft, alert: { ...draft.alert, channels: ["old_phone"] } });
    await screen.findByText("turned off");
    expect(screen.getByRole("checkbox", { name: /old_phone/ })).toBeChecked();
  });

  it("measures a percentage move between completed candles and says so", async () => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "% in one candle" }));
    // The typed price never becomes a percentage.
    expect(screen.getByLabelText("Percent")).toHaveValue(null);
    fireEvent.click(screen.getByRole("radio", { name: "Falls by" }));
    fireEvent.change(screen.getByLabelText("Percent"), { target: { value: "2" } });
    expect(screen.getByText(/with the close of the candle before it/)).toBeInTheDocument();
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalled());
    expect(savedDocument().stages[0]).toMatchObject({
      clock: "candle_close", timeframe: "15minute",
      conditions: { all: [{ left: { field: "close" }, op: "falls_pct", right: 2 }] },
    });
  });

  it("watches today's change on the live price, with a fall stored as a negative limit", async () => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "% today" }));
    fireEvent.change(screen.getByLabelText("Percent"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("radio", { name: "Down by" }));
    expect(screen.getByLabelText("Percent")).toHaveValue(2);
    expect(screen.getByTestId("alert-summary")).toHaveTextContent(/is down 2% today/);
    expect(screen.getByText(/previous day’s close/)).toBeInTheDocument();
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalled());
    expect(savedDocument().stages[0]).toMatchObject({
      clock: "ltp", conditions: { all: [{ left: { field: "change_pct" }, op: "crosses_below", right: -2 }] },
    });
  });

  it("says that an alert on a contract ends when the contract expires", async () => {
    create({ ...draftWithInstrument(), instruments: ["MCX:GOLD27FEBFUT"] });
    expect(await screen.findByText(/ends when the contract expires/)).toBeInTheDocument();
  });

  it("compares one indicator with another and keeps levels free of rupee signs", async () => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "Indicator" }));
    expect(screen.getByLabelText("Watch")).toHaveValue("i:rsi");
    fireEvent.change(screen.getByLabelText("Compare with number"), { target: { value: "30" } });
    expect(screen.getByTestId("alert-summary")).toHaveTextContent("RSI 14 crosses above 30, on 15-minute candles");
    fireEvent.change(screen.getByLabelText("Watch"), { target: { value: "i:ema" } });
    fireEvent.change(screen.getByLabelText("Compare with"), { target: { value: "i:ema" } });
    fireEvent.change(screen.getByLabelText("Compare with period"), { target: { value: "19" } });
    expect(screen.getByText(/Touching does not count/)).toBeInTheDocument();
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalled());
    expect(savedDocument().stages[0]).toMatchObject({
      conditions: { all: [{ left: { indicator: "ema", period: 9 }, op: "crosses_above", right: { indicator: "ema", period: 19 } }] },
    });
  });

  it("offers a level from the live price and warns when the price is already past it", async () => {
    create();
    fireEvent.click(await screen.findByRole("button", { name: "+1%" }));
    expect(screen.getByLabelText("Price level")).toHaveValue(126108.6);
    fireEvent.change(screen.getByLabelText("Price level"), { target: { value: "124000" } });
    expect(screen.getByText(/wait for the price to move below the target/)).toBeInTheDocument();
  });

  it("warns that a rule about being above a level will not fire once", async () => {
    create(draftWithInstrument({
      conditions: [{ left: { kind: "field", name: "ltp" }, op: "gt", right: { kind: "constant", value: 125_000 } }],
    }));
    expect(await screen.findByText(/it will not fire with/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Keep reminding" }));
    expect(screen.queryByText(/it will not fire with/)).not.toBeInTheDocument();
  });

  it("opens Advanced for a stored alert that uses it, and saves every part", async () => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    const base = draftWithInstrument();
    create({
      ...base,
      conditions: [...base.conditions, { left: { kind: "indicator", name: "rsi", period: 14 }, op: "lt", right: { kind: "constant", value: 70 } }],
    });
    expect((await screen.findByText("Advanced")).closest("details")).toHaveAttribute("open");
    expect(screen.getByLabelText("condition 2 right value")).toHaveValue(70);
    expect(screen.getByTestId("alert-summary")).toHaveTextContent("with 1 more condition");
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalled());
    expect((savedDocument().stages[0] as never as { conditions: { all: unknown[] } }).conditions.all).toHaveLength(2);
  });

  it("checks the definition with the server before it is saved", async () => {
    vi.mocked(validateAlertsWorkflow).mockResolvedValue({
      ok: false, issues: [{ where: "stages[0].conditions", code: "bad_value", message: "The period is too long.", severity: "error" }],
    } as never);
    vi.mocked(previewAlertsWorkflow).mockResolvedValue({ ok: true } as never);
    create();
    expect(await screen.findByText("The period is too long.", undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(button("Create alert")).toBeDisabled();
  });

  it("reports a saved draft when switching on fails, and reuses one key on retry", async () => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    vi.mocked(activateAlertsWorkflow).mockRejectedValue(new Error("nope"));
    create();
    await screen.findByText("What to watch");
    fireEvent.click(button("Create alert"));
    expect(await screen.findByText(/Saved as a draft. Turning it on failed/)).toBeInTheDocument();
    fireEvent.click(button("Create alert"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalledTimes(2));
    const [first, second] = vi.mocked(createAlertsWorkflow).mock.calls.map(([payload]) => (payload as { idempotency_key?: string }).idempotency_key);
    expect(first).toBeTruthy();
    expect(second).toBe(first);
  });

  it("keeps what was entered when the server refuses", async () => {
    vi.mocked(createAlertsWorkflow).mockRejectedValue(new Error("boom"));
    create();
    fireEvent.change(await screen.findByLabelText("Price level"), { target: { value: "130000" } });
    fireEvent.click(button("Create alert"));
    expect(await screen.findByText("Could not save.")).toBeInTheDocument();
    expect(screen.getByLabelText("Price level")).toHaveValue(130000);
  });
});

describe("calculated numbers", () => {
  const strike = (at: number) => ({ strike: at, CE: `NFO:N${at}CE`, PE: `NFO:N${at}PE` });
  const share = { kind: "position", book: "paper", account: "p", instrument: "NSE:INFY", product: "CNC" };
  const saved = async () => {
    fireEvent.click(button("Save as draft"));
    await waitFor(() => expect(createAlertsWorkflow).toHaveBeenCalled());
    return savedDocument() as unknown as { watch: Record<string, unknown>; instruments: unknown[]; session: string; stages: Array<Record<string, unknown>> };
  };

  beforeEach(() => {
    vi.mocked(createAlertsWorkflow).mockResolvedValue({ workflow_id: "wf-1", ok: true } as never);
    vi.mocked(fetchOptionChain).mockResolvedValue({
      underlying: "NIFTY", spot: "NSE:NIFTY 50",
      expiries: [{ expiry: "2026-12-29", strikes: [strike(23950), strike(24000), strike(24050)] }],
    });
    vi.mocked(fetchWatchablePositions).mockResolvedValue({ positions: [
      { watch: { kind: "run", run_id: "r1" }, label: "NIFTY iron condor", book: "live", legs: ["A", "B"], pnl: -900,
        rules: [{ key: "stop_loss", label: "Stop loss", unit: "rupees", level: -1500, distance: 600 }] },
      { watch: share, label: "INFY", book: "paper", quantity: 10, average: 1000, stop: null, target: 1100, rules: [] },
    ] } as never);
  });

  it("watches one number of the option chain, asking again when the number changes", async () => {
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "Options" }));
    fireEvent.click(screen.getByRole("radio", { name: "IV and open interest" }));
    fireEvent.change(screen.getByLabelText("NIFTY option number"), { target: { value: "pcr" } });
    fireEvent.click(screen.getByRole("radio", { name: "Goes above" }));
    fireEvent.change(screen.getByLabelText("Level"), { target: { value: "1.3" } });
    expect(screen.getByTestId("alert-summary")).toHaveTextContent("NIFTY options put-call ratio near the money goes above 1.3");
    fireEvent.change(screen.getByLabelText("NIFTY option number"), { target: { value: "atm_iv" } });
    expect(screen.getByLabelText("Level")).toHaveValue(null);
  });

  it("adds a call and a put of one strike into one number", async () => {
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "Options" }));
    // The old price rule never becomes a premium rule.
    expect(screen.getByText("Choose the contracts.")).toBeInTheDocument();
    fireEvent.change(await screen.findByLabelText("Strike price"), { target: { value: await screen.findByText("24,000").then(() => "24000") } });
    fireEvent.click(screen.getByRole("radio", { name: "Goes above" }));
    fireEvent.change(screen.getByLabelText("Level"), { target: { value: "250" } });
    expect(screen.getByTestId("alert-summary")).toHaveTextContent("NIFTY 24000 straddle 29 Dec premium goes above 250 points");
    expect(await saved()).toMatchObject({
      watch: { kind: "legs", legs: [{ instrument: "NFO:N24000CE", weight: 1 }, { instrument: "NFO:N24000PE", weight: 1 }] },
      instruments: [], session: "nse_equity",
      stages: [{ clock: "ltp", conditions: { all: [{ left: { field: "ltp" }, op: "crosses_above", right: 250 }] } }],
    });
  });

  it("follows the money without asking for a strike, and says what a strike change does", async () => {
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "Options" }));
    fireEvent.click(screen.getByRole("radio", { name: "Follow the money" }));
    expect(screen.getByText(/the change itself never fires/)).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "% today" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Falls from its high" }));
    fireEvent.click(screen.getByRole("radio", { name: "%" }));
    fireEvent.change(screen.getByLabelText("Move"), { target: { value: "20" } });
    expect(await saved()).toMatchObject({
      watch: { kind: "atm", underlying: "NIFTY", shape: "straddle", width: 0, expiry: "nearest" },
      stages: [{ conditions: { all: [{ left: { field: "fall_from_high_pct" }, op: "crosses_above", right: 20 }] } }],
    });
  });

  it("measures the distance to a strategy's own stop in its own unit", async () => {
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "My position" }));
    fireEvent.click(await screen.findByRole("radio", { name: /NIFTY iron condor/ }));
    fireEvent.click(screen.getByRole("radio", { name: "Near Stop loss" }));
    expect(screen.getByText(/Set at -₹1,500, ₹600 away now/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Distance"), { target: { value: "300" } });
    expect(screen.getByTestId("alert-summary")).toHaveTextContent("NIFTY iron condor is within ₹300 of Stop loss");
    expect(await saved()).toMatchObject({
      watch: { kind: "run", run_id: "r1", measure: "rule", rule: "stop_loss", unit: "rupees" },
      stages: [{ conditions: { all: [{ op: "crosses_below", right: 300 }] } }],
    });
  });

  it("asks for a stop the app does not know, and follows a target it does", async () => {
    create();
    fireEvent.click(await screen.findByRole("radio", { name: "My position" }));
    fireEvent.click(await screen.findByRole("radio", { name: /INFY/ }));
    fireEvent.click(screen.getByRole("radio", { name: "Near the target" }));
    expect(screen.getByText(/target is at ₹1,100. The alert follows it/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "Near the stop" }));
    fireEvent.change(screen.getByLabelText("Distance"), { target: { value: "20" } });
    expect(screen.getByText("Enter the stop price.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Stop price"), { target: { value: "950" } });
    expect(await saved()).toMatchObject({ watch: { ...share, measure: "stop", level: 950, unit: "points" } });
    // Back on profit, nothing of the stop is left behind.
    fireEvent.click(screen.getByRole("radio", { name: "Profit or loss" }));
    fireEvent.click(screen.getByRole("radio", { name: "Goes below" }));
    fireEvent.change(screen.getByLabelText("Level"), { target: { value: "-1500" } });
    vi.mocked(createAlertsWorkflow).mockClear();
    expect((await saved()).watch).toEqual({ ...share, label: "INFY", measure: "pnl" });
  });

  it("opens a saved one as it is, and refuses to trim a rule it cannot show", () => {
    const document = {
      version: 1, name: "x", session: "nse_equity", watch: { ...share, label: "INFY", measure: "stop", unit: "points", level: 950 },
      instruments: [{ exchange: "POSITION", symbol: "INFY #1234abcd" }],
      stages: [{ id: "s", type: "signal", clock: "ltp", timeframe: "day", conditions: [
        { left: { kind: "field", name: "ltp" }, op: "crosses_below", right: { kind: "value", value: 20 } }] }],
      alerts: [{ id: "a", source: "s", trigger: "once", channels: [] }],
    };
    const opened = documentToDraft(document);
    expect(opened).toMatchObject({ ok: true, draft: { targeting: "position", watch: document.watch, instruments: [] } });
    const odd = structuredClone(document);
    odd.stages[0].conditions[0].op = "crosses_above";
    expect(documentToDraft(odd)).toMatchObject({ ok: false });
  });
});

describe("editing an alert", () => {
  beforeEach(() => {
    vi.mocked(patchAlertsWorkflow).mockResolvedValue({ ok: true, revision: 4 } as never);
    vi.mocked(activateAlertsWorkflow).mockResolvedValue({ ok: true } as never);
  });

  it("keeps a paused alert paused when it is saved", async () => {
    edit("paused");
    expect(await screen.findByText(/paused and stays paused/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /switch/i })).not.toBeInTheDocument();
    fireEvent.click(button("Save changes"));
    await waitFor(() =>
      expect(activateAlertsWorkflow).toHaveBeenCalledWith("wf-1", { revision: 4, scope: "app:admin", keepState: true }));
    expect(watchAlertsWorkflowAgain).not.toHaveBeenCalled();
  });

  it("restarts a finished alert, even when nothing was changed", async () => {
    vi.mocked(patchAlertsWorkflow).mockResolvedValue({ ok: true, revision: 3 } as never);
    edit("triggered");
    fireEvent.click(await screen.findByRole("button", { name: "Save and watch again" }));
    await waitFor(() => expect(watchAlertsWorkflowAgain).toHaveBeenCalledWith("wf-1", "app:admin"));
  });

  it("does not switch a draft on unless asked", async () => {
    edit("draft");
    fireEvent.click(await screen.findByRole("button", { name: "Save without switching on" }));
    await waitFor(() => expect(patchAlertsWorkflow).toHaveBeenCalled());
    expect(activateAlertsWorkflow).not.toHaveBeenCalled();
  });

  it("surfaces a conflict without dropping the changes", async () => {
    vi.mocked(patchAlertsWorkflow).mockRejectedValue(Object.assign(new Error("conflict"), { status: 409 }));
    vi.mocked(fetchAlertsWorkflow).mockResolvedValue({ ok: true, latest_revision: { revision: 9 } } as never);
    edit("active");
    fireEvent.change(await screen.findByLabelText("Price level"), { target: { value: "130000" } });
    fireEvent.click(button("Save changes"));
    expect(await screen.findByText(/changed while you were editing/)).toBeInTheDocument();
    expect(screen.getByLabelText("Price level")).toHaveValue(130000);
    expect(button("Load the newer version")).toBeInTheDocument();
  });

  it("edits as text, with the reason, when the form cannot show the rule", async () => {
    renderWithQuery(
      <UnifiedAlertEditor
        scope="app:admin" initialDraft={draftWithInstrument()} conversionError="This step uses a sequence."
        mode={{ kind: "edit", workflowId: "wf-1", expectedRevision: 2, baseDocument: { version: 1 }, workflowName: "Sequence alert", yaml: null }}
      />,
    );
    expect(await screen.findByTestId("code-view")).toBeInTheDocument();
    expect(screen.getByText("Editing as text")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back to the form" })).not.toBeInTheDocument();
  });

  it("offers the same definition as text while creating, and comes back to the form", async () => {
    create();
    fireEvent.click(await screen.findByRole("button", { name: "Edit as text", hidden: true }));
    expect((screen.getByLabelText("Alert definition") as HTMLTextAreaElement).value).toContain("MCX:GOLD26DECFUT");
    fireEvent.click(button("Back to the form"));
    expect(screen.getByLabelText("Price level")).toHaveValue(125000);
  });
});

describe("existing-alert actions", () => {
  it("reads the stored frequency back into a choice", async () => {
    const { frequencyOf } = await import("@/features/alerts/lib/plain-language");
    expect(frequencyOf({ trigger: "once" })).toBe("once");
    expect(frequencyOf({ trigger: "on_transition" })).toBe("repeated");
    expect(frequencyOf({ trigger: "reminder" })).toBe("reminder");
  });

  it("reports what a frequency change actually did", async () => {
    const { describeFrequencyResult } = await import("@/features/alerts/components/alert-actions");
    expect(
      describeFrequencyResult({ changed: true, trigger: "once", activated: true, revision: 4 }),
    ).toContain("put in force");
    expect(
      describeFrequencyResult({ changed: true, trigger: "once", activated: false, revision: 4 }),
    ).toContain("Activate it");
    expect(
      describeFrequencyResult({
        changed: false,
        trigger: "once",
        activated: true,
        revision: 1,
        note: "the alert already notifies this way",
      }),
    ).toBe("the alert already notifies this way");
  });
});
