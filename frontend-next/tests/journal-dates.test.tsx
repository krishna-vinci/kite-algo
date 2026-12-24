import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import JournalMonthPage from "@/app/(app)/journal/month/page";
import JournalWeekPage from "@/app/(app)/journal/week/page";
import { JournalShell } from "@/components/journal/journal-shell";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

const mocks = vi.hoisted(() => ({
  path: "/journal",
  search: "",
  push: vi.fn(),
  fetchPeriodView: vi.fn(),
  workspace: { selectedMode: "live", selectedEnvironmentId: "env-live-1" },
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mocks.push, replace: vi.fn() }),
  usePathname: () => mocks.path,
  useSearchParams: () => new URLSearchParams(mocks.search),
}));
vi.mock("@/lib/journal/api-v2", () => ({ fetchPeriodView: mocks.fetchPeriodView }));
vi.mock("@/components/workspace/workspace-provider", () => ({
  useWorkspace: () => ({
    environments: [],
    environmentsLoading: false,
    environmentsError: null,
    setSelectedMode: vi.fn(),
    setSelectedEnvironmentId: vi.fn(),
    ...mocks.workspace,
  }),
}));
vi.mock("@/components/workspace/mode-toggle", () => ({ ModeToggle: () => null }));
vi.mock("@/components/workspace/environment-selector", () => ({ EnvironmentSelector: () => null }));

const analyticsHref = () => screen.getByRole("tab", { name: /Analytics/ }).getAttribute("href");
const shell = () => renderWithQueryClient(<JournalShell><p>content</p></JournalShell>);

beforeEach(() => {
  mocks.path = "/journal";
  mocks.search = "";
  mocks.push.mockReset();
  mocks.fetchPeriodView.mockReset().mockResolvedValue(null);
  mocks.workspace = { selectedMode: "live", selectedEnvironmentId: "env-live-1" };
  vi.useFakeTimers({ toFake: ["Date"] });
  // 00:30 on 1 January in India. It is still 31 December in UTC and in New York.
  vi.setSystemTime(new Date("2026-12-31T19:00:00Z"));
  vi.stubEnv("TZ", "America/New_York");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

describe("Journal dates follow the day in India", () => {
  it("opens the bare day view on the Indian day and steps back over the year", () => {
    shell();
    expect(screen.getByText(/01 Jan,? 2027/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to today" })).toBeDisabled();
    expect(analyticsHref()).toContain("date=2027-01-01");
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(mocks.push).toHaveBeenCalledWith("/journal?date=2026-12-31");
  });

  it("keeps an explicit date and its scope, and Today goes to the Indian day", () => {
    mocks.search = "env=env-live-1&mode=live&date=2026-12-31";
    shell();
    expect(screen.getByText(/31 Dec,? 2026/)).toBeInTheDocument();
    expect(analyticsHref()).toContain("date=2026-12-31");
    fireEvent.click(screen.getByRole("button", { name: "Go to today" }));
    expect(mocks.push).toHaveBeenCalledWith("/journal?env=env-live-1&mode=live&date=2027-01-01");
  });

  it("carries the chosen workspace into its links with the same day", () => {
    mocks.workspace = { selectedMode: "paper", selectedEnvironmentId: "env-paper-1" };
    shell();
    expect(analyticsHref()).toBe("/journal/analytics?env=env-paper-1&mode=paper&date=2027-01-01&review=day");
  });

  it("reads the new week from 00:00 IST on Monday", async () => {
    vi.setSystemTime(new Date("2027-01-03T18:30:00Z"));
    renderWithQueryClient(<JournalWeekPage />);
    await waitFor(() => expect(mocks.fetchPeriodView).toHaveBeenCalledWith({
      environment_id: "env-live-1", from: "2027-01-04", to: "2027-01-10", granularity: "day",
    }));
  });

  it("reads the whole week across the year for an explicit date", async () => {
    mocks.search = "env=env-live-1&date=2026-12-30";
    renderWithQueryClient(<JournalWeekPage />);
    await waitFor(() => expect(mocks.fetchPeriodView).toHaveBeenCalledWith({
      environment_id: "env-live-1", from: "2026-12-28", to: "2027-01-03", granularity: "day",
    }));
  });

  it("reads the new month from 00:00 IST on the 1st, and an explicit month as given", async () => {
    renderWithQueryClient(<JournalMonthPage />);
    await waitFor(() => expect(mocks.fetchPeriodView).toHaveBeenCalledWith(
      expect.objectContaining({ from: "2027-01-01", to: "2027-01-31" }),
    ));
    cleanup();

    mocks.fetchPeriodView.mockClear();
    mocks.search = "date=2026-12-31";
    renderWithQueryClient(<JournalMonthPage />);
    await waitFor(() => expect(mocks.fetchPeriodView).toHaveBeenCalledWith(
      expect.objectContaining({ from: "2026-12-01", to: "2026-12-31" }),
    ));
  });
});
