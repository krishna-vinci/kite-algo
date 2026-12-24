import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HostedSchedulePanel } from "./hosted-schedule-panel";
import type {
  HostedSchedule,
  HostedStrategy,
  HostedStrategyOptions,
  HostedVersion,
} from "@/lib/hosted-strategies/types";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

vi.mock("@/lib/hosted-strategies/api", () => ({
  fetchHostedSchedule: vi.fn(),
  fetchHostedScheduleOccurrences: vi.fn(),
  fetchOperatorCalendar: vi.fn(),
  saveHostedSchedule: vi.fn(),
  setHostedScheduleEnabled: vi.fn(),
}));

import {
  fetchHostedSchedule,
  fetchHostedScheduleOccurrences,
  fetchOperatorCalendar,
  saveHostedSchedule,
  setHostedScheduleEnabled,
} from "@/lib/hosted-strategies/api";

function strategy(): HostedStrategy {
  return {
    strategy_id: "s-1",
    owner_id: "app:admin",
    name: "opening range",
    template_id: "hosted:s-1",
    description: null,
    default_execution_mode: "paper",
    default_job_kind: "finite",
    default_account_scope: "kite:paper",
    max_duration_s: 21600,
    progress_deadline_s: 600,
    stale_exit_policy: "none",
    authorization_mode: "approval_based",
    status: "active",
    created_at: null,
    updated_at: null,
  };
}

const VERSIONS: HostedVersion[] = [
  {
    version_id: "v-1",
    strategy_id: "s-1",
    version: 1,
    source: "def main(ctx):\n    return 0\n",
    source_sha256: "a".repeat(64),
    parameters_schema: {
      type: "object",
      properties: { quantity: { type: "integer", minimum: 1 } },
      required: ["quantity"],
    },
    capabilities_snapshot: {},
    created_by: "app:admin",
    created_at: null,
  },
];

const OPTIONS: HostedStrategyOptions = {
  account_scopes: ["kite:paper"],
  execution_modes: ["paper"],
  job_kinds: ["finite", "continuous"],
  stale_exit_policies: ["none"],
  hosted_execution_only: true,
};

function schedule(overrides: Partial<HostedSchedule> = {}): HostedSchedule {
  return {
    schedule_id: "sch-1",
    strategy_id: "s-1",
    version_id: "v-1",
    version_number: 1,
    account_scope: "kite:paper",
    execution_mode: "paper",
    job_kind: "finite",
    params_snapshot: { quantity: 2 },
    schedule_kind: "daily",
    at_time: "09:30",
    weekday: null,
    day_of_month: null,
    calendar_dates: [],
    timezone: "Asia/Kolkata",
    window_end: null,
    squareoff_at: null,
    start_offset_min: null,
    stop_offset_min: null,
    enabled: true,
    manually_paused: false,
    max_duration_s: 21600,
    progress_deadline_s: 600,
    misfire_grace_seconds: 3600,
    overlap_policy: "defer_until_resolved",
    next_occurrence_at: "2026-09-24T04:00:00+00:00",
    next_occurrence_key: "sch-1:2026-09-24",
    last_occurrence: {
      occurrence_key: "sch-1:2026-09-20",
      due_at: "2026-09-20T04:00:00+00:00",
      status: "skipped",
      fired_at: null,
      evaluation_id: null,
      skip_reason: "MISFIRE_GRACE_EXCEEDED",
      detail: {},
    },
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <HostedSchedulePanel strategy={strategy()} versions={VERSIONS} options={OPTIONS} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchHostedSchedule).mockResolvedValue(null);
  vi.mocked(fetchHostedScheduleOccurrences).mockResolvedValue([]);
  vi.mocked(fetchOperatorCalendar).mockResolvedValue({
    schema_version: 1,
    source: "operator_imported_official_nse_document",
    source_as_of: "2026-09-01T00:00:00+00:00",
    retrieved_at: "2026-09-23T04:00:00+00:00",
    exchange: "NSE",
    segment: "CM",
    calendar_version: 1,
    official_source_document_sha256: "a".repeat(64),
    canonical_csv_sha256: "b".repeat(64),
    sessions: [
      {
        session_date: "2026-09-24",
        session_type: "REGULAR",
        opens_at: "2026-09-24T03:45:00+00:00",
        closes_at: "2026-09-24T10:00:00+00:00",
        verified: true,
        source_reference: "NSE",
      },
    ],
  });
  vi.mocked(saveHostedSchedule).mockResolvedValue(schedule());
  vi.mocked(setHostedScheduleEnabled).mockResolvedValue(schedule({ enabled: false }));
});

describe("hosted schedule panel", () => {
  it("reports the runtime's next run, last occurrence and policies", async () => {
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule());
    vi.mocked(fetchHostedScheduleOccurrences).mockResolvedValue([
      {
        occurrence_key: "sch-1:2026-09-20",
        due_at: "2026-09-20T04:00:00+00:00",
        status: "skipped",
        fired_at: null,
        evaluation_id: null,
        skip_reason: "MISFIRE_GRACE_EXCEEDED",
        detail: {},
      },
    ]);
    renderPanel();

    expect(await screen.findByText(/every day at 09:30$/i)).toBeInTheDocument();
    expect(screen.getByTestId("schedule-next")).toHaveTextContent(/24 Sept?, 9:30 am/);
    expect(screen.getByTestId("schedule-last")).toHaveTextContent(/skipped/i);
    expect(screen.getByTestId("schedule-last")).toHaveTextContent(/MISFIRE_GRACE_EXCEEDED/);
    const policy = screen.getByTestId("schedule-policy").textContent ?? "";
    expect(policy).toMatch(/within 1 hour/i);
    expect(policy).toMatch(/waits for the earlier one to finish/i);
  });

  it("disables a schedule without touching the strategy", async () => {
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule());
    renderPanel();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /pause schedule/i }));
    await waitFor(() => expect(setHostedScheduleEnabled).toHaveBeenCalledWith("s-1", false));
  });

  it("keeps the saved settings when only the time is edited", async () => {
    vi.mocked(fetchHostedSchedule).mockResolvedValue(schedule({ params_snapshot: { quantity: 7 } }));
    renderPanel();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /edit schedule/i }));
    expect(screen.getByLabelText(/^quantity \*$/i)).toHaveValue("7");
    await user.clear(screen.getByLabelText(/^time \(24-hour/i));
    await user.type(screen.getByLabelText(/^time \(24-hour/i), "10:00");
    await user.click(screen.getByRole("button", { name: /save schedule/i }));
    await waitFor(() =>
      expect(saveHostedSchedule).toHaveBeenCalledWith(
        "s-1",
        expect.objectContaining({ at_time: "10:00", params: { quantity: 7 } }),
      ),
    );
  });

  it("creates a schedule with the operator's parameters and stamps the strategy identity", async () => {
    renderPanel();
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /create schedule/i });
    await user.type(screen.getByLabelText(/^quantity \*$/i), "3");
    await user.clear(screen.getByLabelText(/^time \(24-hour/i));
    await user.type(screen.getByLabelText(/^time \(24-hour/i), "15:45");
    await user.click(screen.getByRole("button", { name: /create schedule/i }));

    await waitFor(() =>
      expect(saveHostedSchedule).toHaveBeenCalledWith(
        "s-1",
        expect.objectContaining({
          version_id: "v-1",
          execution_mode: "paper",
          schedule_kind: "daily",
          at_time: "15:45",
          timezone: "Asia/Kolkata",
          enabled: true,
          // Exactly the operator's parameters: the platform stamps nothing.
          params: { quantity: 3 },
        }),
      ),
    );
  });

  it("shows a market-session schedule's readable cadence and offsets", async () => {
    vi.mocked(fetchHostedSchedule).mockResolvedValue(
      schedule({
        schedule_kind: "market_session",
        at_time: "09:15",
        start_offset_min: 10,
        stop_offset_min: 5,
      }),
    );
    renderPanel();

    expect(await screen.findByText(/10 min after market open/i)).toBeInTheDocument();
    expect(screen.getByText(/5 min before close/i)).toBeInTheDocument();
  });

  it("creates a market-session schedule with the configured offsets", async () => {
    renderPanel();
    const user = userEvent.setup();
    await screen.findByRole("button", { name: /create schedule/i });
    await user.type(screen.getByLabelText(/^quantity \*$/i), "3");
    await user.click(screen.getByLabelText(/repeats/i));
    await user.click(await screen.findByRole("option", { name: /all day/i }));
    await user.clear(screen.getByLabelText(/minutes after the market opens/i));
    await user.type(screen.getByLabelText(/minutes after the market opens/i), "15");
    await user.click(screen.getByRole("button", { name: /create schedule/i }));

    await waitFor(() =>
      expect(saveHostedSchedule).toHaveBeenCalledWith(
        "s-1",
        expect.objectContaining({
          schedule_kind: "market_session",
          start_offset_min: 15,
          stop_offset_min: 5,
        }),
      ),
    );
  });

  it("reports an uncovered exchange calendar instead of inventing sessions", async () => {
    const { ApiClientError } = await import("@/lib/api/client");
    vi.mocked(fetchOperatorCalendar).mockRejectedValue(
      new ApiClientError(503, { detail: { rejection_reason: "CALENDAR_RANGE_UNCOVERED" } }),
    );
    renderPanel();
    const message = await screen.findByTestId("calendar-unavailable");
    expect(message).toHaveTextContent(/calendar does not cover these dates/);
    expect(message).toHaveAttribute("role", "alert");
    expect(message).toHaveTextContent(/could not be checked/);
    expect(screen.queryByText(/From the exchange calendar/)).not.toBeInTheDocument();
  });

  describe("market days", () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });
    afterEach(() => {
      vi.useRealTimers();
    });
    const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
    const range = (from: string, to: string) => ({ exchange: "NSE", segment: "CM", from, to });

    it.each([
      ["23:59 IST", "2026-12-31T18:29:00Z", "2026-12-31", "2027-01-03"],
      ["00:00 IST", "2026-12-31T18:30:00Z", "2027-01-01", "2027-01-04"],
      ["05:29 IST", "2026-12-31T23:59:00Z", "2027-01-01", "2027-01-04"],
      // Never into next year for days it does not show: that calendar may not be imported yet.
      ["10:00 IST on 28 December", "2026-12-28T04:30:00Z", "2026-12-28", "2026-12-31"],
    ])("asks for the four days shown, from the day in India, at %s", async (_, instant, from, to) => {
      vi.setSystemTime(new Date(instant));
      renderPanel();
      await pass(50);
      expect(vi.mocked(fetchOperatorCalendar).mock.calls).toEqual([[range(from, to)]]);
    });

    it("moves to the new day at midnight with one read, and leaves the form alone", async () => {
      vi.setSystemTime(new Date("2026-12-31T18:29:45Z")); // 23:59:45 IST
      renderPanel();
      await pass(50);
      fireEvent.change(screen.getByLabelText(/^time \(24-hour/i), { target: { value: "10:45" } });
      await pass(30_000);
      await pass(30_000);
      expect(vi.mocked(fetchOperatorCalendar).mock.calls).toEqual([
        [range("2026-12-31", "2027-01-03")],
        [range("2027-01-01", "2027-01-04")],
      ]);
      expect(screen.getByLabelText(/^time \(24-hour/i)).toHaveValue("10:45");
      expect(saveHostedSchedule).not.toHaveBeenCalled();
    });

    it("names special sessions and days without one, withholds unverified hours, and reads both time forms as IST", async () => {
      vi.setSystemTime(new Date("2026-11-08T04:00:00Z"));
      const day = (session_date: string, session_type: string, opens_at: string | null, closes_at: string | null, verified = true) => ({
        session_date, session_type, opens_at, closes_at, verified, source_reference: "NSE",
      });
      const calendar = await fetchOperatorCalendar(range("", ""));
      vi.mocked(fetchOperatorCalendar).mockResolvedValue({
        ...calendar,
        sessions: [
          day("2026-11-08", "SPECIAL", "18:00:00", "19:00:00"),
          day("2026-11-09", "REGULAR", "2026-11-09T03:45:00+00:00", "2026-11-09T10:00:00+00:00"),
          day("2026-11-10", "HOLIDAY", null, null),
          day("2026-11-11", "REGULAR", "09:15:00", "15:30:00", false),
        ],
      });
      renderPanel();
      await pass(50);
      const rows = [...screen.getByTestId("calendar-sessions").children].map((row) => row.textContent);
      expect(rows).toEqual([
        "Today: special session, 18:00 to 19:00",
        "Tomorrow: 09:15 to 15:30",
        "Tue 10 Nov: no session",
        "Wed 11 Nov: not verified, no hours shown",
      ]);
    });

    it("says when the calendar has no days or no hours, and does not fill them in", async () => {
      vi.setSystemTime(new Date("2026-11-08T04:00:00Z"));
      const calendar = await fetchOperatorCalendar(range("", ""));
      vi.mocked(fetchOperatorCalendar).mockResolvedValue({ ...calendar, sessions: [] });
      const first = renderPanel();
      await pass(50);
      expect(screen.getByText(/lists no days for this exchange and segment/)).toBeInTheDocument();
      first.unmount();

      vi.mocked(fetchOperatorCalendar).mockResolvedValue({
        ...calendar, sessions: [{ ...calendar.sessions[0], session_date: "2026-11-08", session_type: "SPECIAL", opens_at: null, closes_at: null }],
      });
      renderPanel();
      await pass(50);
      expect(screen.getByTestId("calendar-sessions")).toHaveTextContent("Today: special session, hours not given");
    });
  });
});
