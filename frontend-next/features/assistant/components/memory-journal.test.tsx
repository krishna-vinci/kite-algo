import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AskJournal } from "@/features/assistant/components/journal-ask";
import { MemoryTab } from "@/features/assistant/components/memory";

vi.mock("@/features/assistant/components/assistant-provider", () => ({
  useAssistant: () => ({ status: { memory: true, watches: false }, prefs: [], refreshPrefs: undefined }),
}));

const NOW = "2026-12-21T04:42:00Z";
const reply = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body)));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("memory approval", () => {
  const item = (id: string, status: "saved" | "suggested", revoked = false) => ({
    id, kind: "lesson", text: "Watch events", scope: "ALL", source_id: "", created_at: NOW, status, revoked, citations: [], synced: false,
  });
  const memory = (entry: object) => ({ items: [entry], pending_cleanup: 0, remote_enabled: false, warning: null });

  it("withdraws approval, then approves again only on an explicit press", async () => {
    const fetchMock = vi.fn((url: string, init: RequestInit = {}) => {
      if (!init.method) return reply(memory(item("m1", "saved")));
      if (url.endsWith("/m1/revoke")) return reply(memory(item("rv1", "suggested", true)));
      return reply(memory(item("rv1", "saved")));
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<MemoryTab />);

    await user.click(await screen.findByRole("button", { name: "Withdraw approval" }));
    const withdrawn = await screen.findByRole("region", { name: "Withdrawn, not recalled" });
    expect(within(withdrawn).getByRole("button", { name: "Forget" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve and save" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/approve"))).toHaveLength(0);

    await user.click(within(withdrawn).getByRole("button", { name: "Still valid, approve again" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Withdrawn, not recalled" })).toBeNull());
    expect(screen.getByRole("button", { name: "Withdraw approval" })).toBeTruthy();
  });
});

describe("journal evidence", () => {
  it("shows sample, exclusions, comparison and local counterexample links", async () => {
    const answer = {
      summary: "Summary", trades: [], card: { title: "Facts", as_of: NOW, source: "Journal", warnings: [], rows: [] },
      evidence: {
        settled: 3, wins: 2, losses: 1, flat: 0, small_sample: true, excluded: { open: 1 },
        counter_basis: "Trades that ended against the majority outcome",
        counterexamples: [{ id: "c", label: "Losing trade", date: "2026-12-18", url: "/journal?date=2026-12-18&trade_id=c", net: -50 }],
        comparison: { label: "Other trades", settled: 0, wins: 0, net: null, excluded: 0 },
      },
    };
    vi.stubGlobal("fetch", vi.fn(() => reply(answer)));
    const user = userEvent.setup();
    render(<AskJournal defaultMode="paper" />);
    await user.click(screen.getByRole("button", { name: "Ask Journal" }));

    const support = await screen.findByRole("region", { name: "What this rests on" });
    expect(support.textContent).toContain("3 settled · 2 won · 1 lost · 0 flat. Excluded: 1 open.");
    expect(support.textContent).toContain("Small sample");
    expect(support.textContent).toContain("Other trades: 0 settled, 0 won, net unknown");
    expect(within(support).getByRole("link", { name: "Losing trade" }).getAttribute("href")).toBe("/journal?date=2026-12-18&trade_id=c");
  });
});
