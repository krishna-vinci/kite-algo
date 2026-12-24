import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Notebook, notebookMarkdown } from "@/features/assistant/components/notebook";
import type { Turn } from "@/features/assistant/lib/api";
import type { Note } from "@/features/assistant/lib/notebook";

const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/features/assistant/components/notebook-templates", () => ({ NotebookTemplates: () => <p>Template list</p> }));

const snapshot: Turn = {
  message_id: "m1", thread_id: "t1", text: "What moved?", scope: "NIFTY", answer: "One rose.", created_at: "2026-12-18T10:01:00Z", skill: "analysis",
  card: { title: "Synthetic breadth", as_of: "2026-12-18T10:00:00Z", source: "Synthetic candles", warnings: [], rows: [], table: { columns: ["Stock", "Day %"], rows: [["ALPHA", 1.25]] } },
};
const note = (extra: Partial<Note> = {}): Note => ({
  id: "n1", title: "Breadth idea", day: "2026-12-18", body: "First thought", tags: ["ALPHA"], version: 1,
  created_at: "2026-12-18T10:00:00Z", updated_at: "2026-12-18T10:00:00Z", snapshots: [], links: [], outcomes: [], ...extra,
});
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();
const reply = (body: unknown, status = 200) => fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));
const sent = (i: number) => JSON.parse(String(fetchMock.mock.calls[i][1]?.body));
const url = (i: number) => fetchMock.mock.calls[i][0];
const show = (noteId: string | null, props = {}) => render(<Notebook noteId={noteId} templates={false} memory={false} {...props} />);
const body = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Note" });

beforeEach(() => {
  fetchMock.mockReset();
  push.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("list", () => {
  it("searches by text and date, then loads more", async () => {
    const user = userEvent.setup();
    reply({ items: [], more: false });
    reply({ items: [note()], more: true });
    reply({ items: [note(), note({ id: "n2", title: "Second idea" })], more: false });
    show(null);
    expect(await screen.findByText("No notes yet.")).toBeTruthy();
    await user.type(screen.getByRole("searchbox", { name: "Search notes" }), "ALPHA");
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-12-18" } });
    await user.click(screen.getByRole("button", { name: "Search" }));
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Second idea")).toBeTruthy();
    expect(screen.getAllByText("Breadth idea")).toHaveLength(1);
    expect(url(1)).toBe("/api/assistant/notebook?q=ALPHA&day=2026-12-18");
    expect(url(2)).toBe("/api/assistant/notebook?q=ALPHA&day=2026-12-18&offset=1");
  });

  it("creates two blank notes on one date as separate requests", async () => {
    const user = userEvent.setup();
    reply({ items: [], more: false });
    reply(note());
    reply(note({ id: "n2" }));
    show(null);
    await user.click(screen.getByRole("button", { name: "New note" }));
    fireEvent.change(screen.getByLabelText("Note date"), { target: { value: "2026-12-18" } });
    await user.click(screen.getByRole("button", { name: "Create note" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/assistant?tab=research&note=n1"));
    await user.click(await screen.findByRole("button", { name: "Create note" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/assistant?tab=research&note=n2"));
    expect(sent(1)).toMatchObject({ title: "Untitled note", day: "2026-12-18", body: "", tags: [] });
    expect(sent(2).request_id).not.toBe(sent(1).request_id);
  });

  it("creates a review and offers templates only when enabled", async () => {
    const user = userEvent.setup();
    reply({ items: [], more: false });
    reply(note({ id: "r1", period: "month" }));
    const view = show(null);
    expect(screen.queryByRole("button", { name: "Templates" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "New review" }));
    await user.selectOptions(screen.getByLabelText("Period"), "month");
    fireEvent.change(screen.getByLabelText("Any date in the period"), { target: { value: "2026-12-18" } });
    await user.click(screen.getByRole("button", { name: "Create review" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/assistant?tab=research&note=r1"));
    expect(url(1)).toBe("/api/assistant/notebook/review");
    expect(sent(1)).toMatchObject({ day: "2026-12-18", period: "month" });
    view.rerender(<Notebook noteId={null} templates memory={false} />);
    await user.click(screen.getByRole("button", { name: "Templates" }));
    expect(screen.getByText("Template list")).toBeTruthy();
  });
});

describe("closing range", () => {
  const openNote = async () => {
    const user = userEvent.setup();
    reply({ items: [], more: false });
    show(null);
    await user.click(screen.getByRole("button", { name: "New note" }));
    await user.click(screen.getByText("Check a NIFTY 50 closing range"));
    return { user, range: screen.getByLabelText("Range in percent, either way (optional)") };
  };

  it("sends a valid range as a number and blocks an invalid one", async () => {
    const { user, range } = await openNote();
    for (const bad of ["0", "20.01", "1.255", "1,5"]) {
      await user.clear(range);
      await user.type(range, bad);
      await user.click(screen.getByRole("button", { name: "Create note" }));
      expect(screen.getByRole("alert").textContent).toContain("0.01 to 20");
    }
    expect(fetchMock).toHaveBeenCalledTimes(1);
    reply(note());
    await user.clear(range);
    await user.type(range, "0.75");
    await user.click(screen.getByRole("button", { name: "Create note" }));
    await waitFor(() => expect(push).toHaveBeenCalled());
    expect(sent(1).range_pct).toBe(0.75);
  });

  it("needs today's date and is not offered for reviews", async () => {
    const { user, range } = await openNote();
    await user.type(range, "1");
    fireEvent.change(screen.getByLabelText("Note date"), { target: { value: "2020-01-02" } });
    await user.click(screen.getByRole("button", { name: "Create note" }));
    expect(screen.getByRole("alert").textContent).toContain("today's date");
    await user.click(screen.getByRole("button", { name: "New review" }));
    expect(screen.queryByText("Check a NIFTY 50 closing range")).toBeNull();
    reply(note({ id: "r1", period: "week" }));
    await user.click(screen.getByRole("button", { name: "Create review" }));
    await waitFor(() => expect(push).toHaveBeenCalled());
    expect(sent(1)).not.toHaveProperty("range_pct");
  });

  it("shows the locked result with its data quality and exports it", async () => {
    const saved = note({
      id: "range", prediction: { range_pct: 0.5, status: "missed", move_pct: 0.82, previous_day: "2026-12-17", reason: "Synthetic <b>gap</b>" },
    });
    reply(saved);
    show("range");
    expect(await screen.findByText("Status missed")).toBeTruthy();
    expect(screen.getByText("Move 0.82%")).toBeTruthy();
    expect(screen.getByText("Previous trading day 17 Dec 2026")).toBeTruthy();
    expect(screen.getByText("Synthetic <b>gap</b>")).toBeTruthy();
    const text = notebookMarkdown(saved);
    expect(text).toContain("## NIFTY 50 closing range\n\n- Close stays within 0.50% either way");
    expect(text).toContain("- Status missed");
    expect(text).not.toMatch(/[^\\]<b>/);
    expect(notebookMarkdown(note())).not.toContain("closing range");
  });

  it("keeps a pending result unknown", async () => {
    reply(note({ id: "pending", prediction: { range_pct: 1, status: "pending", move_pct: null, previous_day: null, reason: null } }));
    show("pending");
    expect(await screen.findByText("Status pending")).toBeTruthy();
    expect(screen.getByText("Move not known yet")).toBeTruthy();
    expect(screen.getByText("Previous trading day unknown")).toBeTruthy();
  });
});

describe("editing", () => {
  it("keeps edits after a conflict and saves over only when asked", async () => {
    const user = userEvent.setup();
    const theirs = note({ id: "conflict", version: 2, body: "Their thought" });
    reply(note({ id: "conflict" }));
    reply({ detail: "Note changed" }, 409);
    reply(theirs);
    reply({ ...theirs, version: 3, body: "First thought, mine" });
    show("conflict");
    await user.type(await body(), ", mine");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/^This note changed elsewhere/)).toBeTruthy();
    expect(screen.getByText("Their thought")).toBeTruthy();
    expect((await body()).value).toBe("First thought, mine");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Save" }).disabled).toBe(true);
    await user.click(screen.getByRole("button", { name: "Keep my edits" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeTruthy();
    expect(sent(1)).toMatchObject({ version: 1, title: "Breadth idea", body: "First thought, mine", tags: ["ALPHA"] });
    expect(sent(3).version).toBe(2);
  });

  it("treats a lost reply as saved when the note already holds the edits", async () => {
    const user = userEvent.setup();
    reply(note({ id: "lost" }));
    fetchMock.mockRejectedValueOnce(new Error("Network down"));
    reply(note({ id: "lost", version: 2, body: "First thought, mine" }));
    show("lost");
    await user.type(await body(), ", mine");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeTruthy();
    expect(screen.queryByText("Unsaved edits")).toBeNull();
  });

  it("restores unsaved edits after leaving the note and warns before unload", async () => {
    const user = userEvent.setup();
    const leave = () => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    reply(note({ id: "kept" }));
    reply(note({ id: "kept" }));
    const view = show("kept");
    await user.type(await body(), ", later");
    expect(leave()).toBe(true);
    view.unmount();
    show("kept");
    expect((await body()).value).toBe("First thought, later");
    await user.click(screen.getByRole("button", { name: "Discard edits" }));
    await user.click(screen.getByRole("button", { name: "Confirm discard" }));
    expect((await body()).value).toBe("First thought");
    expect(leave()).toBe(false);
  });
});

describe("evidence", () => {
  it("links sources, flags stale ones and updates the review", async () => {
    const user = userEvent.setup();
    const links = [{ id: "s1", title: "Source one", version: 2, stale: true }];
    reply(note({ id: "review", period: "week", links }));
    reply(note({ id: "review", period: "week", version: 2, links: [{ ...links[0], version: 3, stale: false }] }));
    show("review", { memory: true });
    expect((await screen.findByText("Source one")).getAttribute("href")).toBe("/assistant?tab=research&note=s1");
    expect(screen.getByText("Changed since version 2")).toBeTruthy();
    expect(screen.getByText("Add an approved lesson in Memory").getAttribute("href")).toBe("/assistant?tab=memory");
    await user.click(screen.getByText("Update review"));
    expect(await screen.findByText("Version 3")).toBeTruthy();
    expect(sent(1)).toMatchObject({ day: "2026-12-18", period: "week" });
  });

  it("flags a stale review on the page and in Markdown until it is updated", async () => {
    const user = userEvent.setup();
    const stale = note({ id: "stale", period: "week", review_stale: true });
    reply(stale);
    reply(note({ id: "stale", period: "week", version: 2, review_stale: false }));
    show("stale");
    expect(await screen.findByText(/^Review out of date.*Choose Update review below\.$/)).toBeTruthy();
    expect(notebookMarkdown(stale)).toContain("_Review out of date. Sources or automatic scores changed._");
    await user.click(screen.getByRole("button", { name: "Update review" }));
    expect(await screen.findByText("Review updated.")).toBeTruthy();
    expect(screen.queryByText(/^Review out of date/)).toBeNull();
    expect(notebookMarkdown(note({ period: "week" }))).not.toContain("out of date");
  });

  it("requires a measure and leaves an unscored outcome unknown", async () => {
    const user = userEvent.setup();
    const outcome = { mode: "paper" as const, trade_id: "trade-1", definition: "Closed above entry", met: null, comment: "" };
    reply(note({ id: "outcome" }));
    reply({ summary: "", card: snapshot.card, trades: [{ id: "trade-1", label: "ALPHA long", date: "2026-12-18", url: "/x" }] });
    reply(note({ id: "outcome", version: 2, outcomes: [{ ...outcome, strategy: "", setup_version: null, created_at: "2026-12-19T10:00:00Z" }] }));
    show("outcome");
    await user.click(await screen.findByText("Find trades"));
    await user.selectOptions(await screen.findByLabelText("Trade"), "trade-1");
    const submit = screen.getByText<HTMLButtonElement>("Link outcome");
    expect(submit.disabled).toBe(true);
    await user.type(screen.getByLabelText("What you measured"), "Closed above entry");
    await user.click(submit);
    expect(await screen.findByText("You have not scored this yet.")).toBeTruthy();
    expect(screen.getByText(/Strategy unknown · Setup version unknown/)).toBeTruthy();
    expect(sent(2)).toMatchObject({ version: 1, outcome });
  });

  it("shows a saved chart and exports everything as literal Markdown", async () => {
    const saved = note({
      id: "export", body: "<img src=x> https://evil.example", snapshots: [snapshot, { ...snapshot, message_id: "m2", strategy_id: "s1", answer: "Private strategy" }],
      links: [{ id: "s1", title: "Source | one", version: 2, stale: true }],
      outcomes: [{ mode: "live", trade_id: "trade-1", strategy: "", setup_version: null, definition: "Held", met: false, comment: "", created_at: "2026-12-19T10:00:00Z" }],
    });
    reply(saved);
    show("export");
    expect(await screen.findByText("+1.25%")).toBeTruthy();
    const text = notebookMarkdown(saved);
    expect(text).toContain("# Breadth idea\n\n18 Dec 2026");
    expect(text).toContain("- Source &#124; one, version 2, changed since");
    expect(text).toContain("| trade-1 | live | Unknown | Unknown | Held | Not met | None |");
    expect(text).toContain("### Synthetic breadth");
    expect(text).toContain("| ALPHA | 1.25 |");
    expect(text).toContain("One saved answer cannot be exported.");
    expect(text).not.toMatch(/Private strategy|:\/\/|[^\\]<img/);
  });
});
