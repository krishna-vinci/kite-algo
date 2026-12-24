import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";

import { StrategyDetailHeader } from "@/features/strategies/components/strategy-detail-header";
import type { SetupInfo } from "@/features/ideas/hooks/use-ideas";
import type { StrategyRowV2 } from "@/lib/owner/strategies-v2";

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("next/link", async () => {
  const react = await import("react");
  return { default: ({ children, ...props }: React.ComponentProps<"a">) => react.createElement("a", props, children) };
});
vi.mock("@/features/strategies/components/strategy-tabs", () => ({ StrategySectionLink: () => null }));
vi.mock("@/features/strategies/hooks/use-strategies-v2", () => ({
  usePauseResume: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useArchiveActions: () => ({ archive: { mutateAsync: vi.fn() }, unarchive: { mutateAsync: vi.fn() } }),
}));
vi.mock("@/lib/owner/queries", () => ({ useNow: () => new Date("2026-01-15T06:00:00Z") }));

function show(mark: { pnl_today: number | null; pnl_total: number | null; as_of: string }) {
  const row = {
    strategy_id: "s1", name: "Synthetic", type: "code", template_key: null, mode: "live", tab: "active", state: "done", state_text: "Done",
    needs_action: null, holds_text: "", holdings: [], pnl: { today: 3, total: 30, realized: 30, unrealized: 0, as_of: "2026-01-15T05:00:13Z" },
    nearest_exit: null, next_run_text: null, outcome_text: null, last_event_text: null, raw_error: null, pending_approval: null,
    schedule_enabled: null, archived_at: null, option_run_id: null, has_active_job: false,
  } satisfies StrategyRowV2;
  const setup = { ideaId: "i1", ideaName: "Parent", kind: "code", setup: { id: "s1", label: "Setup A", mode: "live", lots: 1, ...mark } } as unknown as SetupInfo;
  const html = renderToStaticMarkup(createElement(StrategyDetailHeader, {
    setup, name: "Synthetic", description: null, mode: "live", row, loading: false, failed: false,
    onRetry: vi.fn(), onExit: vi.fn(), onEdit: vi.fn(), runControl: null, fallbackActions: null,
  }));
  return html.split("<dl")[1].split("</dl>")[0];
}

it("uses the shared overview on a tie and a setup snapshot only when it is newer", () => {
  const tie = show({ pnl_today: 7, pnl_total: 70, as_of: "2026-01-15T05:00:13Z" });
  expect(tie).toContain("+₹30");
  expect(tie).not.toContain("+₹70");
  const newer = show({ pnl_today: 7, pnl_total: 70, as_of: "2026-01-15T05:00:14Z" });
  expect(newer).toContain("+₹70");
  expect(newer).toContain("As of 10:30:14");
});

it("does not show an older amount over a newer unknown one", () => {
  const html = show({ pnl_today: null, pnl_total: null, as_of: "2026-01-15T05:00:14Z" });
  expect(html).not.toContain("₹");
  expect(html).toContain("As of 10:30:14");
});
