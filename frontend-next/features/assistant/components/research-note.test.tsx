import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { canNote, noteMarkdown, ResearchNote } from "@/features/assistant/components/research-note";
import type { Report, Turn } from "@/features/assistant/lib/api";

const card = {
  title: "NIFTY 50 breadth, 60 minutes", as_of: "2026-12-18T10:00:00Z", source: "Synthetic candles", warnings: ["1 stock missing"],
  rows: [{ label: "Breadth, 60m", value: "2 up, 1 down" }],
  table: {
    columns: ["Stock", "60m %", "Day %", "Motion", "Est. points"],
    rows: [["ALPHA", 1.25, -0.5, "rising", 4.5], ["BRAVO", -2, 0, "falling", -3.25], ["CHARLIE", 0.5, null, null, null]] as (string | number | null)[][],
  },
};
const turn = (extra: Partial<Turn> = {}): Turn => ({
  message_id: "m1", thread_id: "t1", text: "What moved?", scope: "NIFTY", answer: "Two rose and one fell.", created_at: "2026-12-18T10:01:00Z", skill: "analysis", card, ...extra,
});
const report: Report = {
  as_of: "2026-12-18", pending_close: true, members: [],
  breadth: { advancing: { count: 30, known: 49, weight_pct: null, covered_weight_pct: null } },
  attribution: { "30": { status: "partial", covered_sessions: 28, index_move: -12.3, residual: null, leaders: null, laggards: null } },
};
const values = (name: string) => within(screen.getByRole("list", { name })).getAllByRole("listitem").map((li) => li.textContent);

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("eligibility", () => {
  it.each([
    ["analysis", turn(), true],
    ["investigation", turn({ skill: "investigation" }), true],
    ["a NIFTY report", turn({ skill: "nifty", card: null, report }), true],
    ["news", turn({ skill: "news" }), false],
    ["a private strategy", turn({ strategy_id: "s1" }), false],
    ["an unsupported screen", turn({ analysis_gap: true }), false],
    ["no evidence", turn({ card: null }), false],
  ])("%s", (_, value, expected) => {
    expect(canNote(value)).toBe(expected);
    expect(Boolean(noteMarkdown(value, ""))).toBe(expected);
  });
});

describe("note", () => {
  it("opens on request, compares both directions and keeps missing apart from zero", async () => {
    const user = userEvent.setup();
    render(<ResearchNote turn={turn()} />);
    expect(screen.queryByRole("region", { name: "Research note" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Make note" }));

    expect(screen.getByText(/^As of 18 Dec 2026.*15:30 IST · Synthetic candles$/)).toBeTruthy();
    expect(screen.getByText("1 stock missing")).toBeTruthy();
    expect(values("Up, Estimated points")).toEqual(["ALPHA+4.50 pts"]);
    expect(values("Down, Estimated points")).toEqual(["BRAVO-3.25 pts"]);
    expect(screen.getByText("Known for 2 of 3 listed stocks. 1 missing, not counted as zero.")).toBeTruthy();

    const select = screen.getByRole("combobox", { name: "Compare stocks by" });
    await user.selectOptions(select, "Last hour change");
    expect(values("Up, Last hour change")).toEqual(["ALPHA+1.25%", "CHARLIE+0.50%"]);
    await user.selectOptions(select, "Day change");
    expect(screen.queryByRole("list", { name: "Up, Day change" })).toBeNull();
    expect(screen.getByText(/1 at zero. 1 missing/)).toBeTruthy();
  });

  it("draws no chart when every move is unknown", async () => {
    const user = userEvent.setup();
    render(<ResearchNote turn={turn({ card: { ...card, table: { columns: ["Stock", "Est. points"], rows: [["ALPHA", null]] } } })} />);
    await user.click(screen.getByRole("button", { name: "Make note" }));
    expect(screen.getByText("No chart. No listed stock has a known move.")).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("list", { name: /^Up/ })).toBeNull();
  });

  it("keeps the draft while closed and downloads it without a request", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const create = vi.fn<(blob: Blob) => string>(() => "blob:note");
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() });
    const names: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) { names.push(this.download); });
    const user = userEvent.setup();
    render(<ResearchNote turn={turn()} />);
    await user.click(screen.getByRole("button", { name: "Make note" }));
    expect(screen.getByText(/^Unsaved draft/)).toBeTruthy();
    await user.type(screen.getByRole("textbox", { name: "My view" }), "Wait for breadth");
    await user.click(screen.getByRole("button", { name: "Close note" }));
    await user.click(screen.getByRole("button", { name: "Make note" }));
    expect((screen.getByRole("textbox", { name: "My view" }) as HTMLTextAreaElement).value).toBe("Wait for breadth");

    await user.click(screen.getByRole("button", { name: "Download Markdown" }));
    expect(names).toEqual(["nifty-50-breadth-60-minutes-2026-12-18.md"]);
    expect(create.mock.calls[0][0].type).toContain("text/markdown");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("save to Research", () => {
  const saved = { id: "n1", title: "Morning idea", day: "2026-12-18", body: "", tags: [], version: 4, snapshots: [], links: [], outcomes: [] };
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  const sent = (call: unknown[]) => JSON.parse(String((call[1] as RequestInit).body));

  it("explains retention, then retries a failed save with the same request", async () => {
    const fetchMock = vi.fn().mockRejectedValueOnce(new Error("Network down")).mockResolvedValueOnce(json(saved));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ResearchNote turn={turn()} />);
    await user.click(screen.getByRole("button", { name: "Make note" }));
    expect(screen.getByText(/Clearing or deleting the chat does not remove them/)).toBeTruthy();
    await user.type(screen.getByRole("textbox", { name: "My view" }), "Wait");
    await user.click(screen.getByRole("button", { name: "Save to Research" }));
    expect(await screen.findByText("Not saved. Network down")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Save to Research" }));
    expect((await screen.findByRole("link", { name: "Open in Research" })).getAttribute("href")).toBe("/assistant?tab=research&note=n1");
    expect(sent(fetchMock.mock.calls[0])).toMatchObject({ title: card.title, body: "Wait", tags: ["NIFTY"], message_id: "m1" });
    expect(sent(fetchMock.mock.calls[1])).toEqual(sent(fetchMock.mock.calls[0]));
    await user.type(screen.getByRole("textbox", { name: "My view" }), " more");
    expect(screen.getByText(/^Unsaved draft/)).toBeTruthy();
  });

  it("adds to a chosen note and asks again when that note changed", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(json({ items: [saved], more: false }))
      .mockResolvedValueOnce(json({ detail: "Note changed" }, 409))
      .mockResolvedValueOnce(json({ ...saved, version: 5 }))
      .mockResolvedValueOnce(json({ ...saved, version: 6 }));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ResearchNote turn={turn()} />);
    await user.click(screen.getByRole("button", { name: "Make note" }));
    await user.type(screen.getByRole("textbox", { name: "My view" }), "Wait");
    await user.click(screen.getByRole("button", { name: "Add to existing note" }));
    await user.click(await screen.findByRole("button", { name: /Morning idea/ }));
    await user.click(screen.getByRole("button", { name: "Add to this note" }));
    expect(await screen.findByText(/That note changed elsewhere/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Add to this note" }));
    expect(await screen.findByRole("link", { name: "Open in Research" })).toBeTruthy();
    expect(sent(fetchMock.mock.calls[1])).toMatchObject({ version: 4, append: "Wait", message_id: "m1" });
    expect(sent(fetchMock.mock.calls[3]).version).toBe(5);
  });
});

describe("markdown", () => {
  it("has the answer, personal text, dated evidence, table and caveats", () => {
    const text = noteMarkdown(turn(), "Wait for breadth");
    expect(text).toMatch(/^# NIFTY 50 breadth, 60 minutes\n\nAs of 18 Dec 2026/);
    expect(text).toContain("## Answer\n\nTwo rose and one fell.");
    expect(text).toContain("## My view\n\n_Personal opinion, not source data_\n\nWait for breadth");
    expect(text).toContain("| Breadth, 60m | 2 up, 1 down |");
    expect(text).toContain("| CHARLIE | 0.5 | Unknown | Unknown | Unknown |");
    expect(text).toContain("- 1 stock missing");
    expect(noteMarkdown(turn(), " ")).not.toContain("## My view");
  });

  it("keeps injected markup, tables and links literal", () => {
    const text = noteMarkdown(turn({
      answer: "# Fake\n---\n1. item\n![x](https://evil.example/a.png) <img src=x> www.evil.example",
      card: { ...card, rows: [{ label: "a | b", value: "x\n| c | d |" }] },
    }), "- [me](javascript:alert) a@evil.example");
    expect(text).toContain("\\# Fake\n\n\\---\n\n1\\. item\n\n!\\[x\\]");
    expect(text).toContain("\\<img src=x\\>");
    expect(text).toContain("| a &#124; b | x &#124; c &#124; d &#124; |");
    expect(text).toContain("\\- \\[me\\](javascript:alert) a\\[@\\]evil\\[.\\]example");
    expect(text).not.toMatch(/:\/\/|www\.|(^|[^\\])[[<]/m);
  });

  it("states report coverage and gaps", () => {
    const text = noteMarkdown(turn({ skill: "nifty", card: null, report }), "");
    expect(text).toContain("As of 18 Dec 2026 close");
    expect(text).toContain("| Advancing | 30 of 49 checked |");
    expect(text).toContain("| Strong | Unknown |");
    expect(text).toContain("| Index move, 30 sessions | -12.30 pts, 28 of 30 sessions covered |");
    expect(text).toContain("- Some closing prices were still awaited.");
    expect(text).toContain("- Member list unavailable.");
    expect(text).not.toContain("## Stocks");
  });
});
