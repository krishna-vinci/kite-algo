import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import JournalDayPage from "@/app/(app)/journal/page";
import { LeftRail } from "@/components/left-rail";
import { AssistantProvider } from "@/features/assistant/components/assistant-provider";

const env = vi.hoisted(() => ({ path: "/dashboard", params: new URLSearchParams(), mode: "live", openRun: vi.fn() }));
vi.mock("next/navigation", () => ({ usePathname: () => env.path, useSearchParams: () => env.params }));
vi.mock("@/features/strategies/hooks/use-hosted-strategies-queries", () => ({ usePendingApprovals: () => ({ data: { count: 0 } }) }));
vi.mock("@/components/workspace/workspace-provider", () => ({ useWorkspace: () => ({ selectedMode: env.mode }) }));
vi.mock("@/features/ideas/components/run-drawer", () => ({ useRunDrawer: () => ({ openRun: env.openRun, active: false }) }));
vi.mock("@/features/journal/components/day-view", () => ({ DayView: ({ environment, date }: { environment: string; date: string }) => <p data-testid="day">{environment} {date}</p> }));
vi.mock("@/features/journal/lib/ranges", () => ({ istDate: () => "2026-12-21" }));

const reply = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
const stubStatus = (status: object) => {
  const f = vi.fn((url: string) => reply(url.endsWith("/status") ? status : url.endsWith("/history") ? { turns: [] } : {}));
  vi.stubGlobal("fetch", f);
  return f;
};
const NAV = [{ label: "Alerts", href: "/alerts", group: "trade" as const }];

beforeEach(() => {
  env.path = "/dashboard";
  env.params = new URLSearchParams();
  env.mode = "live";
  env.openRun.mockClear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("rail", () => {
  it("links to the assistant page only when it is enabled, and no longer opens an overlay", async () => {
    stubStatus({ enabled: true, chat: true, jev: false, watches: false });
    env.path = "/assistant";
    render(<AssistantProvider><LeftRail navigation={NAV} activeHref="/assistant" /></AssistantProvider>);
    const link = await screen.findByRole("link", { name: "AI" });
    expect(link.getAttribute("href")).toBe("/assistant");
    expect(link.getAttribute("aria-current")).toBe("page");
    expect(screen.queryByRole("button", { name: "Ask" })).toBeNull();
  });

  it("is absent when the assistant is disabled", async () => {
    const f = stubStatus({ enabled: false, chat: false, jev: false, watches: false });
    render(<AssistantProvider><LeftRail navigation={NAV} activeHref="/alerts" /></AssistantProvider>);
    await waitFor(() => expect(f).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: "Alerts" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "AI" })).toBeNull();
  });
});

describe("journal deep link", () => {
  it("opens the trade drawer once when the link matches the workspace mode", async () => {
    env.params = new URLSearchParams("date=2026-12-18&environment=live&trade_id=t-1");
    const view = render(<JournalDayPage />);
    await waitFor(() => expect(env.openRun).toHaveBeenCalledTimes(1));
    expect(env.openRun).toHaveBeenCalledWith({ environment: "live", date: "2026-12-18", tradeId: "t-1" });
    view.rerender(<JournalDayPage />);
    expect(env.openRun).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("asks before showing the other mode, then shows it with a visible label", async () => {
    env.mode = "live";
    env.params = new URLSearchParams("date=2026-12-18&environment=paper&trade_id=t-2");
    const user = userEvent.setup();
    render(<JournalDayPage />);
    expect((await screen.findByRole("alert")).textContent).toMatch(/paper.*workspace is in live/);
    expect(screen.getByTestId("day").textContent).toBe("live 2026-12-18"); // still the workspace's mode
    expect(env.openRun).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Show the paper journal" }));
    await waitFor(() => expect(env.openRun).toHaveBeenCalledWith({ environment: "paper", date: "2026-12-18", tradeId: "t-2" }));
    expect(screen.getByTestId("day").textContent).toBe("paper 2026-12-18");
    expect(screen.getByRole("status").textContent).toMatch(/paper.*workspace is in live/);
  });

  it("leaves the journal alone when there is no trade in the link", () => {
    env.params = new URLSearchParams("date=2026-12-18");
    render(<JournalDayPage />);
    expect(env.openRun).not.toHaveBeenCalled();
    expect(screen.getByTestId("day").textContent).toBe("live 2026-12-18");
  });
});
