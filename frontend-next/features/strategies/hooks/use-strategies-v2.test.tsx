import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, act } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { ideaKeys, useCachedMarks, useSetup } from "@/features/ideas/hooks/use-ideas";
import { useExitNow } from "@/features/strategies/hooks/use-strategies-v2";
import { submitFlatten } from "@/lib/hosted-strategies/api";
import { strategyPoll } from "@/lib/owner/market";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";
import { fetchIdea, fetchIdeas } from "@/lib/strategy-ideas/api";

vi.mock("@/lib/strategy-ideas/api", () => ({
  fetchIdea: vi.fn(() => new Promise(() => {})),
  fetchIdeas: vi.fn(() => new Promise(() => {})),
  launchIdea: vi.fn(),
  matchSetup: vi.fn(),
  patchIdea: vi.fn(),
}));

vi.mock("@/lib/hosted-strategies/api", () => ({
  approveExecutionRequest: vi.fn(),
  rejectExecutionRequest: vi.fn(),
  setHostedScheduleEnabled: vi.fn(),
  submitFlatten: vi.fn(),
  submitOptionExit: vi.fn(),
}));

function run(mode: string) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(() => useExitNow(), { wrapper });
  const row = { strategy_id: "s-1", type: "code", mode } as unknown as StrategyRowV2;
  return act(() => result.current.mutateAsync({ row }));
}

describe("useExitNow", () => {
  it("never sends a Flatten for a test-only or unrecognised book", async () => {
    await expect(run("dry_run")).rejects.toThrow(/no practice or real-money book/);
    await expect(run("mystery")).rejects.toThrow(/no practice or real-money book/);
    expect(submitFlatten).not.toHaveBeenCalled();
  });

  it("flattens the row's own book", async () => {
    vi.mocked(submitFlatten).mockResolvedValue({ status: "accepted" } as never);
    await run("live");
    expect(submitFlatten).toHaveBeenCalledWith("s-1", { reason: "owner_flatten", stop_evaluator: true }, "live");
  });
});

it("shares the newest cached P&L between the list and the setup without extra requests", () => {
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const older = { mode: "live", pnl_today: 1, pnl_total: 10, as_of: "2026-01-15T05:00:01Z" };
  const newer = { mode: "live", pnl_today: 2, pnl_total: 20, as_of: "2026-01-15T05:00:02Z" };
  const idea = (amounts: typeof older) => ({
    id: "i1", name: "Synthetic", kind: "options", setup_count: 1, sole_setup_id: "s1", books: [{ ...amounts, setup_count: 1 }],
  });
  client.setQueryData(ideaKeys.list("all"), { items: [idea(newer)] });
  client.setQueryData(ideaKeys.detail("i1"), { idea: idea(older), setups: [{ ...older, id: "s1", label: "Setup A" }], compare: [] });

  const cached = renderHook(() => useCachedMarks(["i1", "i2"]), { wrapper });
  expect(cached.result.current).toEqual([{ ...older, id: "s1" }]);
  expect(fetchIdea).not.toHaveBeenCalled();

  const setup = renderHook(() => useSetup("s1", "i1"), { wrapper });
  expect(setup.result.current?.setup).toEqual({ ...newer, id: "s1", label: "Setup A" });
  expect(fetchIdeas).not.toHaveBeenCalled();
});

it("aligns visible strategy pages after staggered responses and keeps after-hours polling slow", () => {
  vi.useFakeTimers();
  try {
    const overview = strategyPoll(5_000, 30_000);
    const list = strategyPoll(10_000, 60_000);
    vi.setSystemTime(new Date("2026-12-24T05:00:06.100Z"));
    const next = Date.now() + overview();
    vi.advanceTimersByTime(2_200);
    expect(Date.now() + list()).toBe(next);
    vi.setSystemTime(new Date("2026-12-24T13:00:00Z"));
    expect(overview()).toBe(30_000);
    expect(list()).toBe(60_000);
  } finally {
    vi.useRealTimers();
  }
});
