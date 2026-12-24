import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { TopBar } from "@/components/top-bar";
import { usePlatformStatus } from "@/features/platform/hooks/use-platform-queries";
import { useKillSwitchProgress, useSafetyReadiness } from "@/features/platform/hooks/use-safety-queries";

vi.mock("@/components/theme-toggle", () => ({ ThemeToggle: () => null }));
vi.mock("@/features/live/live-badge", () => ({ LiveBadge: () => null }));
vi.mock("@/features/market/components/index-strip", () => ({ IndexStrip: () => null }));
vi.mock("@/features/market/components/market-status", () => ({ MarketStatus: () => null }));
vi.mock("@/features/platform/hooks/use-platform-queries", () => ({ usePlatformStatus: vi.fn() }));
vi.mock("@/features/platform/hooks/use-safety-queries", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/features/platform/hooks/use-safety-queries")>(),
  useKillSwitchProgress: vi.fn(),
  useSafetyReadiness: vi.fn(),
}));

const loaded = (data: unknown) => ({ data, isError: false, isLoading: false }) as never;
const failed = (data?: unknown) => ({ data, isError: true, isLoading: false }) as never;
const loading = () => ({ data: undefined, isError: false, isLoading: true }) as never;
const live = (enabled: boolean, lanes: string[]) => ({ live: { enabled, lanes_open: lanes } });
const kill = (status: string, extra = {}) => ({ operation_id: "k-1", status, strategies: [], ...extra });

function link() {
  render(<TopBar />);
  return screen.getByRole("link");
}

/** The state that shows where there is room for one only. */
const compact = (element: HTMLElement) => element.querySelector(".lg\\:hidden");

beforeEach(() => {
  vi.mocked(usePlatformStatus).mockReturnValue(loaded(live(false, [])));
  vi.mocked(useKillSwitchProgress).mockReturnValue(loaded(null));
  vi.mocked(useSafetyReadiness).mockReturnValue(loaded({ entry_open: true, checks: {} }));
});

describe("TopBar safety state", () => {
  it("shows a quiet normal state in one link to Safety", () => {
    const element = link();
    expect(element).toHaveAttribute("href", "/safety");
    expect(element).toHaveAccessibleName("Real money off, account-wide. Kill switch off. Ready. Open Safety");
    expect(within(element).getByText("Real money off")).not.toHaveClass("text-live");
    expect(compact(element)).toBeNull();
  });

  it("states real money as an account permission and names what it covers", () => {
    vi.mocked(usePlatformStatus).mockReturnValue(loaded(live(true, ["cnc", "options"])));
    const element = link();
    expect(within(element).getByText("Real money allowed")).toHaveClass("text-live");
    expect(element).toHaveAccessibleName(/Real money allowed for delivery, options, account-wide/);
    expect(element).toHaveAttribute("title", expect.stringContaining("Practice setups stay Practice."));
  });

  it("keeps loading, unknown and off apart", () => {
    vi.mocked(usePlatformStatus).mockReturnValue(loading());
    const { rerender } = render(<TopBar />);
    expect(screen.getByText("Checking real money")).toBeInTheDocument();
    // A failed refresh does not keep presenting the old permission as current.
    vi.mocked(usePlatformStatus).mockReturnValue(failed(live(true, ["cnc"])));
    rerender(<TopBar />);
    expect(screen.getByText("Real money unknown")).not.toHaveClass("text-live");
    expect(screen.queryByText("Real money allowed")).not.toBeInTheDocument();
    expect(screen.queryByText("Real money off")).not.toBeInTheDocument();
  });

  it("puts a running kill switch first on small screens", () => {
    vi.mocked(useKillSwitchProgress).mockReturnValue(loaded(kill("in_progress")));
    vi.mocked(useSafetyReadiness).mockReturnValue(loaded({ entry_open: false, checks: {} }));
    const element = link();
    expect(compact(element)).toHaveTextContent("Kill switch running");
    expect(element).toHaveAccessibleName(/Kill switch running\. Entries blocked/);
  });

  it("does not call an unfinished kill switch off", () => {
    vi.mocked(useKillSwitchProgress).mockReturnValue(loaded(kill("blocked")));
    const element = link();
    expect(compact(element)).toHaveTextContent("Check kill switch");
    expect(within(element).queryByText("Kill switch off")).not.toBeInTheDocument();
  });

  it("says when the kill switch cannot be read, without hiding blocked entries", () => {
    vi.mocked(useKillSwitchProgress).mockReturnValue(failed());
    const first = render(<TopBar />);
    expect(compact(screen.getByRole("link"))).toHaveTextContent("Kill switch unknown");
    first.unmount();

    vi.mocked(useSafetyReadiness).mockReturnValue(loaded({ entry_open: false, checks: {} }));
    const element = link();
    expect(compact(element)).toBeNull();
    expect(within(element).getByText("Entries blocked")).toHaveClass("flex");
    expect(element).toHaveAccessibleName(/Kill switch unknown\. Entries blocked/);
  });

  it("does not show old checks as ready after a failed read", () => {
    vi.mocked(useSafetyReadiness).mockReturnValue(failed({ entry_open: true, checks: {} }));
    const element = link();
    expect(within(element).getByText("Status unknown")).toBeInTheDocument();
    expect(within(element).queryByText("Ready")).not.toBeInTheDocument();
  });
});
