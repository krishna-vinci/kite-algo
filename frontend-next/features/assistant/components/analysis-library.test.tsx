import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { confirmWorkflow, getWorkflows, previewAnalysis, workflowAction } from "@/features/assistant/lib/api";

import { AnalysisLibrary, parseDraft, type ScreenerRecipe } from "./analysis-library";

vi.mock("@/features/assistant/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/assistant/lib/api")>()),
  getWorkflows: vi.fn(),
  getWorkflowRun: vi.fn(),
  previewAnalysis: vi.fn(),
  confirmWorkflow: vi.fn(),
  workflowAction: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(window.location.search) }));

const result = (summary: string, columns: string[] = [], rows: (string | number | null)[][] = []) => ({
  result: { summary, card: { title: "Sample", as_of: "2026-01-05T05:00:00Z", source: "Kite", warnings: [], rows: [], table: { columns, rows } } },
});

const recipe: ScreenerRecipe = {
  kind: "analysis", analysis: "movement", sector: null, windows: [5], direction: "all", emas: [20], rsi: 14, lookback: 20,
  formulas: {}, schedule: "manual", minutes: 5, retention: 0, placement: "mine", title: "Fast movers", consecutive: 1,
};
const row = (id: string, patch: Partial<ScreenerRecipe>) => ({
  id, version: 3, recipe: { ...recipe, ...patch }, paused: false, next_run: null, last_run: null, last_status: null,
});

function list(...workflows: unknown[]) {
  vi.mocked(getWorkflows).mockResolvedValue({ workflows, notices: [] } as never);
}

beforeEach(() => {
  vi.resetAllMocks();
  list();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.pushState({}, "", "/");
});

describe("AnalysisLibrary", () => {
  it("separates drafts from saved screeners and promotes the same workflow", async () => {
    list(row("a", {}), row("b", { title: "Idea", placement: "draft" }), { ...row("c", {}), recipe: { title: "Morning brief", schedule: "morning" } });
    vi.mocked(workflowAction).mockResolvedValue({});
    const user = userEvent.setup();
    render(<AnalysisLibrary />);

    expect(await screen.findByRole("article", { name: "Fast movers" })).toBeInTheDocument();
    expect(screen.queryByText("Idea")).not.toBeInTheDocument();
    expect(screen.queryByText("Morning brief")).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "AI drafts" }));
    await user.click(screen.getByRole("button", { name: "Move to My screeners" }));

    expect(workflowAction).toHaveBeenCalledWith("b", "promote", 3);
    await waitFor(() => expect(getWorkflows).toHaveBeenCalledTimes(2));
    expect(confirmWorkflow).not.toHaveBeenCalled();
  });

  it("opens a chat link as an unsaved draft and writes only on preview and confirm", async () => {
    const onDraftClose = vi.fn();
    const link = JSON.stringify({ ...recipe, title: "From chat", schedule: "interval", retention: 30 });
    vi.mocked(previewAnalysis).mockResolvedValue({
      recipe: { title: "From chat", schedule: "manual" }, sample: { summary: "2 movers" }, description: "On demand only.",
      historical_matches: null, preview_id: "p1", next_run: null, expires_at: "2999-01-01T00:00:00Z",
    } as never);
    vi.mocked(confirmWorkflow).mockResolvedValue({} as never);
    const user = userEvent.setup();
    render(<AnalysisLibrary draft={link} onDraftClose={onDraftClose} />);

    expect(await screen.findByRole("group", { name: "New screener" })).toBeInTheDocument();
    expect(previewAnalysis).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(previewAnalysis).toHaveBeenCalledWith(
      expect.objectContaining({ title: "From chat", schedule: "manual", retention: 0, placement: "draft" }),
      undefined,
    );
    expect(confirmWorkflow).not.toHaveBeenCalled();

    await user.click(await screen.findByRole("button", { name: "Confirm and save" }));
    expect(confirmWorkflow).toHaveBeenCalledWith("p1");
    expect(onDraftClose).toHaveBeenCalledOnce();
  });

  it("rejects links it cannot read in full", () => {
    expect(parseDraft("{bad")).toBeNull();
    expect(parseDraft(JSON.stringify({ ...recipe, volume_above: 2 }))).toBeNull();
    expect(parseDraft(JSON.stringify({ ...recipe, windows: "5" }))).toBeNull();
    expect(parseDraft(JSON.stringify(recipe))).toMatchObject({ placement: "draft" });
  });

  it("reveals a linked draft with its last scheduled summary", async () => {
    window.history.pushState({}, "", "/alerts/screeners?workflow=b");
    list(row("a", {}), { ...row("b", { title: "Idea", placement: "draft" }), last_run: "2026-01-05T05:00:00Z", last_status: "4 movers" });
    render(<AnalysisLibrary />);

    expect(await screen.findByRole("article", { name: "Idea" })).toHaveTextContent(/Last scheduled check .* 4 movers/);
    expect(screen.getByRole("tab", { name: "AI drafts" })).toHaveAttribute("aria-selected", "true");
    expect(workflowAction).not.toHaveBeenCalled();
  });

  it("compares aligned stocks and marks missing values", async () => {
    list(row("a", {}));
    vi.mocked(workflowAction)
      .mockResolvedValueOnce(result("first", ["Symbol", "Move %"], [["TCS", 1], ["INFY", 2]]))
      .mockResolvedValueOnce(result("second", ["Stock", "Move %"], [["TCS", 3], ["SBIN", null]]));
    const user = userEvent.setup();
    render(<AnalysisLibrary />);

    await user.click(await screen.findByRole("button", { name: "Refresh now" }));
    await screen.findByText("first");
    await user.click(screen.getByRole("button", { name: "Refresh now" }));

    const table = within(await screen.findByRole("table", { name: /comparison/i }));
    expect(table.getByRole("row", { name: /TCS/ })).toHaveTextContent("1 → 3change +2");
    expect(table.getByRole("row", { name: /INFY/ })).toHaveTextContent("2 → not listedchange unavailable");
    expect(table.getByRole("row", { name: /SBIN/ })).toHaveTextContent("not listed → missing");
  });

  it("shows the sample after saving, without a run, beside the prior definition's result", async () => {
    list(row("a", {}));
    vi.mocked(workflowAction).mockResolvedValue(result("old result"));
    vi.mocked(previewAnalysis).mockResolvedValue({
      recipe: { ...recipe, sector: "IT" }, sample: result("new sample").result, description: "On demand only.",
      preview_id: "p2", next_run: null, expires_at: "2999-01-01T00:00:00Z",
    } as never);
    vi.mocked(confirmWorkflow).mockResolvedValue({ id: "a" } as never);
    const user = userEvent.setup();
    render(<AnalysisLibrary />);

    await user.click(await screen.findByRole("button", { name: "Refresh now" }));
    await user.click(screen.getByRole("button", { name: "Edit" }));
    await user.type(screen.getByLabelText("NIFTY 50 sector"), "IT");
    list({ ...row("a", { sector: "IT" }), version: 4 });
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await user.click(await screen.findByRole("button", { name: "Confirm and save" }));

    expect(await screen.findByRole("region", { name: "Current result" })).toHaveTextContent(/Sample at save.*data as of 5 Jan.*new sample/);
    await waitFor(() => expect(screen.getByRole("region", { name: "Prior result" })).toHaveTextContent(/Previous definition.*All NIFTY 50.*old result/));
    expect(screen.getByText(/Not compared: analysis, sector/)).toBeInTheDocument();
    expect(workflowAction).toHaveBeenCalledTimes(1);
  });

  it("refreshes once a minute only after opting in", async () => {
    vi.useFakeTimers();
    list(row("a", {}));
    vi.mocked(workflowAction).mockResolvedValue({ result: { summary: "1 mover" } });
    render(<AnalysisLibrary />);
    const tick = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

    await tick(60_000);
    expect(workflowAction).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("checkbox", { name: /refresh every minute/i }));
    await tick(0);
    expect(workflowAction).toHaveBeenCalledTimes(1);
    expect(screen.getByText("1 mover")).toBeInTheDocument();

    await tick(60_000);
    expect(workflowAction).toHaveBeenCalledTimes(2);
    expect(workflowAction).toHaveBeenLastCalledWith("a", "run", 3);
  });
});
