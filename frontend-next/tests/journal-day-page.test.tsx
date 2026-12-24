import { waitFor, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import JournalDayPage from "@/app/(app)/journal/page";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

const fetchJournalDayMock = vi.hoisted(() => vi.fn());
const useWorkspaceMock = vi.hoisted(() => vi.fn());

vi.mock("@/lib/journal/v3", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/journal/v3")>()),
  fetchJournalDay: fetchJournalDayMock,
}));
vi.mock("@/components/workspace/workspace-provider", () => ({ useWorkspace: useWorkspaceMock }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

describe("Journal day page", () => {
  beforeEach(() => {
    fetchJournalDayMock.mockReset();
    window.history.replaceState({}, "", "/journal?date=2026-05-01");
  });

  it("asks for the day of the selected money type, with the date from the address", async () => {
    useWorkspaceMock.mockReturnValue({ selectedMode: "paper" });
    fetchJournalDayMock.mockResolvedValue({
      environment: "paper",
      date: "2026-05-01",
      as_of: "2026-05-01T10:00:00Z",
      summary: { trades: 0, closed: 0, open: 0, wins: 0, win_rate: null, expectancy: null, gross: 0, charges: 0, net: 0, by_strategy: {}, by_exit_reason: {} },
      trades: [],
      incidents: [],
      review: null,
    });
    renderWithQueryClient(<JournalDayPage />);
    await waitFor(() => expect(fetchJournalDayMock).toHaveBeenCalledWith({ environment: "paper", date: "2026-05-01" }, expect.anything()));
    expect(await screen.findByText(/No trades on 2026-05-01/)).toBeInTheDocument();
  });

  it("uses real money for anything that is not practice", async () => {
    useWorkspaceMock.mockReturnValue({ selectedMode: "live" });
    fetchJournalDayMock.mockRejectedValue(new Error("down"));
    renderWithQueryClient(<JournalDayPage />);
    await waitFor(() => expect(fetchJournalDayMock).toHaveBeenCalledWith({ environment: "live", date: "2026-05-01" }, expect.anything()));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not load the day/i);
  });
});
