import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { confirmWorkflow, getWorkflowRun, getWorkflows, previewAnalysis, workflowAction } from "@/features/assistant/lib/api";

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

const result = (summary: string, columns: string[] = [], rows: (string | number | null)[][] = [], as_of = "2026-01-05T05:00:00Z") => ({
  result: { summary, card: { title: "Sample", as_of, source: "Kite", warnings: [], rows: [], table: { columns, rows } } },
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

  describe("examples", () => {
    const examples = () => screen.queryByRole("combobox", { name: "Start from an example (optional)" }) as HTMLSelectElement | null;
    const draft = { kind: "analysis", sector: null, direction: "all", formulas: {}, schedule: "manual", retention: 0, placement: "draft", title: "", consecutive: 1 };
    async function openNew() {
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "New screener" }));
      return user;
    }

    it.each<[string, object, RegExp]>([
      ["15, 60 and 120 minute movement", { analysis: "movement", windows: [15, 60, 120] }, /estimated effect on the index/],
      ["Technology: EMA, RSI and index points", { analysis: "technicals", sector: "Information Technology", emas: [8, 16, 50], rsi: 14, lookback: 30 }, /contributed over 30 sessions/],
      ["60-minute gainers against the day", { analysis: "movement", windows: [60], direction: "gainers" }, /change for the day/],
    ])("fills the form with %s and asks nothing until Preview", async (name, expected, about) => {
      const user = await openNew();
      await user.selectOptions(examples()!, name);
      expect(screen.getByText(about)).toBeInTheDocument();
      expect(previewAnalysis).not.toHaveBeenCalled();

      await user.click(screen.getByRole("button", { name: "Preview" }));
      expect(previewAnalysis).toHaveBeenCalledTimes(1);
      expect(previewAnalysis).toHaveBeenCalledWith(expect.objectContaining({ ...draft, ...expected }), undefined);
      expect(confirmWorkflow).not.toHaveBeenCalled();
      expect(workflowAction).not.toHaveBeenCalled();
    });

    it("can be edited, and an edit is never replaced by another example", async () => {
      const user = await openNew();
      await user.selectOptions(examples()!, "15, 60 and 120 minute movement");
      expect(screen.getByLabelText("Time ranges (minutes)")).toHaveValue("15, 60, 120");
      expect(examples()).toBeEnabled();
      await user.selectOptions(screen.getByLabelText("Direction"), "losers");
      expect(examples()).toBeDisabled();
      expect(screen.getByText(/your edits are kept/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Preview" }));
      expect(previewAnalysis).toHaveBeenCalledWith(expect.objectContaining({ ...draft, windows: [15, 60, 120], direction: "losers" }), undefined);
    });

    it("also protects text that is not valid yet", async () => {
      const user = await openNew();
      await user.type(screen.getByLabelText("Time ranges (minutes)"), ", x");
      expect(examples()).toBeDisabled();
      expect(screen.getByLabelText("Time ranges (minutes)")).toHaveValue("15, 60, 120, 300, x");
    });

    it("returns to the blank screener, which is not a draft", async () => {
      const user = await openNew();
      await user.selectOptions(examples()!, "60-minute gainers against the day");
      await user.selectOptions(examples()!, "Blank screener");
      await user.click(screen.getByRole("button", { name: "Preview" }));
      expect(previewAnalysis).toHaveBeenCalledWith(expect.objectContaining({ windows: [15, 60, 120, 300], direction: "all", placement: "mine" }), undefined);
    });

    it("opens nothing by itself and is not offered when editing, copying or reviewing a link", async () => {
      list(row("a", {}));
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await screen.findByRole("article", { name: "Fast movers" });
      expect(screen.queryByRole("group", { name: "New screener" })).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Edit" }));
      expect(screen.getByRole("group", { name: "Edit screener" })).toHaveFocus();
      expect(examples()).toBeNull();
      await user.click(screen.getByRole("button", { name: "Close" }));
      await user.click(screen.getByRole("button", { name: "Save as copy" }));
      expect(screen.getByRole("group", { name: "New screener" })).toBeInTheDocument();
      expect(examples()).toBeNull();
      cleanup();
      render(<AnalysisLibrary draft={JSON.stringify(recipe)} />);
      expect(await screen.findByRole("group", { name: "New screener" })).toBeInTheDocument();
      expect(examples()).toBeNull();
    });
  });

  describe("filters", () => {
    const filters = ["day_down", "volatility_up"];
    const link = JSON.stringify({ ...recipe, direction: "gainers", filters });
    const reply = (sent: object) => ({
      recipe: { ...recipe, ...sent }, sample: { summary: "sample" }, description: "On demand only.", preview_id: "p1", next_run: null, expires_at: "2999-01-01T00:00:00Z",
    });

    it("keeps them from a link through review, scheduling, preview and confirm", async () => {
      vi.mocked(previewAnalysis).mockImplementation(async sent => reply({ ...sent, filters: [...sent.filters!].reverse() }) as never);
      vi.mocked(confirmWorkflow).mockResolvedValue({} as never);
      const user = userEvent.setup();
      render(<AnalysisLibrary draft={link} />);
      expect(await screen.findByRole("button", { name: "Remove Down on the day" })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Remove Rising volatility" })).toBeInTheDocument();
      await user.selectOptions(screen.getByLabelText("Schedule"), "interval");
      await user.click(screen.getByRole("button", { name: "Preview" }));
      expect(previewAnalysis).toHaveBeenCalledWith(expect.objectContaining({ filters, schedule: "interval", placement: "draft" }), undefined);
      expect(confirmWorkflow).not.toHaveBeenCalled();
      await user.click(await screen.findByRole("button", { name: "Confirm and save" }));
      expect(confirmWorkflow).toHaveBeenCalledWith("p1");
    });

    it.each([["dropped", undefined], ["changed", ["day_down"]]])("offers nothing to confirm when the preview %s them", async (_, got) => {
      vi.mocked(previewAnalysis).mockResolvedValue(reply({ filters: got }) as never);
      const user = userEvent.setup();
      render(<AnalysisLibrary draft={link} />);
      await user.click(await screen.findByRole("button", { name: "Preview" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(/did not keep your filters.*Nothing was saved/);
      expect(screen.queryByRole("button", { name: "Confirm and save" })).not.toBeInTheDocument();
    });

    it("shows them on a saved card and carries them into an edit", async () => {
      list(row("a", { filters }));
      vi.mocked(previewAnalysis).mockImplementation(async sent => reply(sent) as never);
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      const saved = await screen.findByRole("article", { name: "Fast movers" });
      expect(saved).toHaveTextContent("All NIFTY 50 · Down on the day · Rising volatility");
      await user.click(screen.getByRole("button", { name: "Edit" }));
      await user.click(screen.getByRole("button", { name: "Remove Down on the day" }));
      await user.click(screen.getByRole("button", { name: "Preview" }));
      expect(previewAnalysis).toHaveBeenCalledWith(expect.objectContaining({ filters: ["volatility_up"] }), { workflow_id: "a", version: 3 });
    });

    it("does not preview filters that cannot match together", async () => {
      render(<AnalysisLibrary draft={JSON.stringify({ ...recipe, direction: "gainers", filters: ["falling_faster"] })} />);
      expect(await screen.findByText(/Falling faster never matches gainers/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
    });

    describe("with daily technicals on movement", () => {
      const mixed = { ...recipe, direction: "gainers" as const, emas: [8, 16], include_daily: true, filters: ["volatility_up", "rsi_gt_55"] };

      it("keeps both kinds of condition from a link to confirm, and names both time scopes", async () => {
        vi.mocked(previewAnalysis).mockImplementation(async sent => reply(sent) as never);
        vi.mocked(confirmWorkflow).mockResolvedValue({} as never);
        const user = userEvent.setup();
        render(<AnalysisLibrary draft={JSON.stringify(mixed)} />);
        expect(await screen.findByRole("checkbox", { name: "Include daily technicals" })).toBeChecked();
        await user.click(screen.getByRole("button", { name: "Preview" }));
        expect(previewAnalysis).toHaveBeenCalledWith(
          expect.objectContaining({ analysis: "movement", windows: [5], direction: "gainers", emas: [8, 16], include_daily: true, filters: mixed.filters }), undefined);
        expect(await screen.findByRole("region", { name: "Screener preview" })).toHaveTextContent(/Minute columns run to the data time.*last completed daily session/);
        await user.click(screen.getByRole("button", { name: "Confirm and save" }));
        expect(confirmWorkflow).toHaveBeenCalledWith("p1");
      });

      it("offers nothing to confirm when the preview dropped the daily part", async () => {
        vi.mocked(previewAnalysis).mockImplementation(async sent => reply({ ...sent, include_daily: undefined }) as never);
        const user = userEvent.setup();
        render(<AnalysisLibrary draft={JSON.stringify(mixed)} />);
        await user.click(await screen.findByRole("button", { name: "Preview" }));
        expect(await screen.findByRole("alert")).toHaveTextContent(/did not keep your daily technicals choice.*Nothing was saved/);
        expect(screen.queryByRole("button", { name: "Confirm and save" })).not.toBeInTheDocument();
      });

      it("reads the choice strictly and adds no field when it is off", () => {
        const parse = (patch: object) => parseDraft(JSON.stringify({ ...recipe, ...patch }));
        expect(parse({ include_daily: true })).toMatchObject({ analysis: "movement", include_daily: true });
        for (const off of [{}, { include_daily: false }, { include_daily: null }, { analysis: "technicals", include_daily: false }]) {
          expect(parse(off)).not.toBeNull();
          expect(parse(off)).not.toHaveProperty("include_daily");
        }
        for (const bad of [{ include_daily: "true" }, { include_daily: 1 }, { analysis: "technicals", include_daily: true }, { include_daily: true, formulas: { x: "close" } }])
          expect(parse(bad)).toBeNull();
      });

      it("shows both parts on a saved card", async () => {
        list(row("a", mixed));
        render(<AnalysisLibrary />);
        expect(await screen.findByRole("article", { name: "Fast movers" })).toHaveTextContent(
          "Price movement over 5 min · gainers · plus last completed daily session · EMA 8, 16 · RSI 14 · 20 sessions · All NIFTY 50 · RSI above 55 · Rising volatility");
      });
    });

    it("rejects a link with any filter it does not know", async () => {
      const parse = (value: unknown) => parseDraft(JSON.stringify({ ...recipe, filters: value }));
      expect(parse(filters)?.filters).toEqual(filters);
      expect(parse([])).not.toHaveProperty("filters");
      for (const bad of [["day_up", "volume_up"], ["rsi_gt_101"], ["day_up", "day_up"], "day_up", ["day_up", "rising_faster", "volatility_up", "rsi_gt_1", "rsi_lt_2"]]) {
        expect(parse(bad)).toBeNull();
      }
      render(<AnalysisLibrary draft={JSON.stringify({ ...recipe, filters: ["volume_up"] })} />);
      expect(await screen.findByText(/draft link could not be read. Nothing was saved/)).toBeInTheDocument();
      expect(screen.queryByRole("group", { name: "New screener" })).not.toBeInTheDocument();
    });
  });

  it("rejects links it cannot read in full", () => {
    expect(parseDraft("{bad")).toBeNull();
    expect(parseDraft(JSON.stringify({ ...recipe, volume_above: 2 }))).toBeNull();
    expect(parseDraft(JSON.stringify({ ...recipe, windows: "5" }))).toBeNull();
    expect(parseDraft(JSON.stringify(recipe))).toMatchObject({ placement: "draft" });
  });

  it("reveals a linked draft with its last scheduled summary", async () => {
    window.history.pushState({}, "", "/alerts/screeners?workflow=b");
    list(row("a", {}), { ...row("b", { title: "Idea", placement: "draft", schedule: "interval" }), last_run: "2026-01-05T05:00:00Z", last_status: "4 movers" });
    render(<AnalysisLibrary />);

    expect(await screen.findByRole("article", { name: "Idea" })).toHaveTextContent(/Last scheduled check .* 4 movers/);
    expect(screen.queryByRole("link", { name: "Screeners" })).not.toBeInTheDocument(); // the way back is named Alerts
    for (const link of screen.getAllByRole("link", { name: "Alerts" })) expect(link).toHaveAttribute("href", "/alerts");
    expect(screen.getByRole("tab", { name: "AI drafts" })).toHaveAttribute("aria-selected", "true");
    expect(workflowAction).not.toHaveBeenCalled();
  });

  it("shows a schedule's status before any check, and apart from an older check's result", async () => {
    const at = "2026-01-05T05:00:00Z";
    const waiting = { last_status: "Waiting for verified close data" };
    const history = [{ id: "n1", workflow_id: "b", version: 3, logical_at: at, summary: "4 movers" }];
    list(
      { ...row("a", { title: "New", schedule: "interval" }), ...waiting },
      { ...row("b", { title: "Late", schedule: "interval" }), ...waiting, last_run: at, history },
      { ...row("c", { title: "Done", schedule: "interval" }), last_status: "4 movers", last_run: at, history },
      { ...row("d", { title: "By hand" }), last_status: "Ready" },
    );
    render(<AnalysisLibrary />);
    expect(await screen.findByText("Status: Waiting for verified close data")).toBeInTheDocument();
    const card = (name: string) => screen.getByRole("article", { name });
    expect(card("Late")).toHaveTextContent(/Last scheduled check 5 Jan.* · 4 movers · Status: Waiting for verified close data/);
    expect(card("Done")).toHaveTextContent(/Last scheduled check 5 Jan.* · 4 movers/);
    expect(card("Done")).not.toHaveTextContent("Status:");
    expect(card("By hand")).not.toHaveTextContent("Status:");
  });

  it("compares aligned stocks and marks missing values", async () => {
    list(row("a", {}));
    vi.mocked(workflowAction)
      .mockResolvedValueOnce(result("first", ["Symbol", "Move %"], [["TCS", 1], ["INFY", 2]]))
      .mockResolvedValueOnce(result("second", ["Stock", "Move %"], [["TCS", 3], ["SBIN", null]], "2026-01-05T05:05:00Z"));
    const user = userEvent.setup();
    render(<AnalysisLibrary />);

    await user.click(await screen.findByRole("button", { name: "Refresh now" }));
    await screen.findByText("first");
    await user.click(screen.getByRole("button", { name: "Refresh now" }));

    const table = within(await screen.findByRole("table", { name: /comparison/i }));
    expect(table.getByRole("row", { name: /TCS/ })).toHaveTextContent("1 → 3+2");
    expect(table.getByRole("row", { name: /INFY/ })).toHaveTextContent("2 → not listedunavailable");
    expect(table.getByRole("row", { name: /SBIN/ })).toHaveTextContent("not listed → missingunavailable");
  });

  describe("what changed", () => {
    type Rows = (string | number | null)[][];
    async function compare(columns: string[], earlier: Rows, later: Rows, patch: { as_of?: string; warnings?: string[] } = {}) {
      list(row("a", {}));
      const next = result("second", columns, later);
      Object.assign(next.result.card, { as_of: "2026-01-05T05:05:00Z" }, patch);
      vi.mocked(workflowAction).mockResolvedValueOnce(result("first", columns, earlier)).mockResolvedValueOnce(next);
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "Refresh now" }));
      await screen.findByText("first");
      await user.click(screen.getByRole("button", { name: "Refresh now" }));
      await screen.findByText("second");
      return user;
    }
    const changes = () => within(screen.getByRole("region", { name: "What changed" }));
    const symbols = () => changes().getAllByRole("rowheader").map(cell => cell.textContent);
    const pick = (name: string) => changes().getByRole("combobox", { name });

    it("counts visibility and ranks one metric by size, keeping direction and unknowns", async () => {
      const user = await compare(["Symbol", "5m %", "RSI"],
        [["TCS", 1, 50], ["INFY", 2, 40], ["ITC", 0, 60], ["LT", null, 55], ["HDFC", 5, 70]],
        [["TCS", 1.5, 50], ["INFY", -2, 41], ["ITC", 0, 45], ["LT", 9, 55], ["SBIN", 7, 65]]);

      expect(changes().getByText("1 now visible · 1 no longer visible · 4 in both")).toBeInTheDocument();
      expect(changes().getByText(/may reflect data coverage.*not a trade signal/)).toBeInTheDocument();
      expect(changes().getByRole("status")).toHaveTextContent("5m %: 2 changed, 1 unchanged, 1 in both but missing a value.");
      expect(symbols()).toEqual(["INFY", "TCS", "ITC", "HDFC", "LT", "SBIN"]);
      expect(changes().getByRole("row", { name: /INFY/ })).toHaveTextContent("2 → -2-4");
      expect(changes().getByRole("row", { name: /ITC/ })).toHaveTextContent("0 → 00"); // a real zero
      expect(changes().getByRole("row", { name: /LT/ })).toHaveTextContent("missing → 9unavailable");

      await user.selectOptions(pick("Show"), "changed");
      expect(symbols()).toEqual(["INFY", "TCS"]);
      await user.selectOptions(pick("Metric"), "RSI");
      expect(symbols()).toEqual(["ITC", "INFY"]);
      expect(changes().getByRole("row", { name: /ITC/ })).toHaveTextContent("60 → 45-15");
      await user.selectOptions(pick("Show"), "new");
      expect(symbols()).toEqual(["SBIN"]);
      await user.selectOptions(pick("Show"), "gone");
      expect(symbols()).toEqual(["HDFC"]);
    });

    it("shows the largest changes first and the rest on request", async () => {
      const rows = (step: number) => Array.from({ length: 12 }, (_, i) => [`S${i}`, i * step]);
      const user = await compare(["Symbol", "Move %"], rows(1), rows(2));
      expect(symbols()).toHaveLength(8);
      expect(symbols()[0]).toBe("S11");
      await user.click(changes().getByRole("button", { name: "Show all 12" }));
      expect(symbols()).toHaveLength(12);
    });

    it("does not round a small change away or call unknown values unchanged", async () => {
      const user = await compare(["Symbol", "Move %", "RSI"], [["TCS", 1, 50], ["LT", 1, 50]], [["TCS", 1.0002, null], ["LT", 1, null]]);
      expect(changes().getByRole("row", { name: /TCS/ })).toHaveTextContent("+<0.001");
      await user.selectOptions(pick("Show"), "changed");
      expect(symbols()).toEqual(["TCS"]);
      await user.selectOptions(pick("Metric"), "RSI");
      expect(changes().getByText("No symbol has RSI in both results.")).toBeInTheDocument();
    });

    it.each<[string, Rows, Rows, RegExp]>([
      ["a repeated symbol", [["TCS", 1]], [["TCS", 2], [" tcs ", 3]], /Not compared: the later result lists tcs more than once/],
      ["a missing symbol", [[null, 1], ["TCS", 1]], [["TCS", 2]], /Not compared: the earlier result has a row without a valid symbol/],
      ["a blank symbol", [["TCS", 1]], [[" ", 2]], /Not compared: the later result has a row without a valid symbol/],
    ])("refuses %s without counting or ranking", async (_, earlier, later, reason) => {
      await compare(["Symbol", "Move %"], earlier, later);
      expect(screen.getByText(reason)).toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "What changed" })).not.toBeInTheDocument();
      expect(screen.getByRole("region", { name: "Result A" })).toBeInTheDocument();
    });

    it("does not offer a metric whose column name is repeated", async () => {
      await compare(["Symbol", "Move %", "RSI", "RSI"], [["TCS", 1, 50, 60]], [["TCS", 2, 51, 61]]);
      expect(within(pick("Metric")).getAllByRole("option").map(option => option.textContent)).toEqual(["Move %"]);
    });

    it("says when a result has warnings", async () => {
      await compare(["Symbol", "Move %"], [["TCS", 1]], [["TCS", 2]], { warnings: ["2 stocks had no price."] });
      expect(changes().getByText(/has data warnings/)).toBeInTheDocument();
      expect(changes().queryByText(/different days|same time/)).not.toBeInTheDocument();
    });

    it("orders by the data's time, not by which result arrived last", async () => {
      await compare(["Symbol", "Move %"], [["TCS", 3], ["SBIN", 1]], [["TCS", 1], ["INFY", 1]], { as_of: "2026-01-05T04:55:00Z" });
      expect(changes().getByRole("row", { name: /TCS/ })).toHaveTextContent("1 → 3+2");
      expect(changes().getByRole("row", { name: /SBIN/ })).toHaveTextContent("not listed → 1");
      expect(changes().getByRole("table", { name: /10:25 IST → .*10:30 IST/ })).toBeInTheDocument();
    });

    it.each([
      ["the same", "2026-01-05T05:00:00Z", /same time, so this is not a change over time/],
      ["unknown", "", /which came first is not known/],
    ])("claims no direction when the data time is %s", async (_, as_of, note) => {
      const user = await compare(["Symbol", "Move %"], [["TCS", 3], ["SBIN", 1]], [["TCS", 1], ["INFY", 1]], { as_of });
      expect(changes().getByText(note)).toBeInTheDocument();
      expect(changes().getByText("1 only in result B · 1 only in result A · 1 in both")).toBeInTheDocument();
      expect(changes().getByRole("table", { name: /result A \/ result B/ })).toBeInTheDocument();
      expect(screen.getByRole("region", { name: "Result A" })).toHaveTextContent("second");
      expect(changes().getByRole("row", { name: /TCS/ }).textContent).toBe("TCS1 / 32"); // 1 and 3 are 2 apart, unsigned
      expect(screen.getByRole("region", { name: "What changed" }).textContent).not.toMatch(/→|longer|earlier|later/);
      await user.selectOptions(pick("Show"), "gone");
      expect(symbols()).toEqual(["INFY"]);
    });

    async function viewSaved(run: object, saved: Partial<ScreenerRecipe> = {}) {
      const notice = { id: "n1", workflow_id: "a", version: 3, logical_at: "2999-01-01T00:00:00Z", summary: "Friday check" };
      list({ ...row("a", saved), history: [notice] });
      vi.mocked(workflowAction).mockResolvedValue(result("today", ["Symbol", "Day %"], [["TCS", 0.5]]));
      vi.mocked(getWorkflowRun).mockResolvedValue({ ...notice, ...result("friday", ["Symbol", "Day %"], [["TCS", 2]], "2026-01-02T09:50:00Z"), ...run } as never);
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "Refresh now" }));
      await screen.findByText("today");
      await user.click(screen.getByText("History (1)"));
      await user.click(screen.getByRole("button", { name: "View" }));
      await screen.findByText("friday");
    }

    it("warns when a saved result is from another day, whatever its check time says", async () => {
      await viewSaved({ recipe });
      expect(changes().getByText(/from different days, so Day %/)).toBeInTheDocument();
      expect(changes().getByRole("row", { name: /TCS/ })).toHaveTextContent("2 → 0.5-1.5");
      expect(workflowAction).toHaveBeenCalledTimes(1);
    });

    it("compares mixed results only with the same daily settings, and separates the two time scopes", async () => {
      const mixed = { include_daily: true };
      await viewSaved({ recipe: { ...recipe, ...mixed } }, mixed);
      expect(changes().getByText(/Daily columns change only when a new daily session completes/)).toBeInTheDocument();
      expect(screen.getByRole("region", { name: "Result A" })).toHaveTextContent(/Daily columns .* use the last completed daily session/);
    });

    it.each([["no daily part", {}], ["another RSI period", { include_daily: true, rsi: 21 }]])("does not compare a mixed result with one that has %s", async (_, other) => {
      await viewSaved({ recipe: { ...recipe, ...other } }, { include_daily: true });
      expect(screen.getByText(/^Not compared: analysis, sector, formulas or periods differ/)).toBeInTheDocument();
    });

    it("says when the results were filtered differently", async () => {
      await viewSaved({ recipe: { ...recipe, filters: ["day_up"] } });
      expect(changes().getByText(/result filters differ \(Up on the day \/ none\), so the lists differ by design/)).toBeInTheDocument();
    });

    it("does not say definitions differ when one cannot be read", async () => {
      await viewSaved({ recipe: { title: "Old" } });
      expect(screen.getByText("Not compared: the definition of a result is unavailable.")).toBeInTheDocument();
    });
  });

  describe("keeping work in progress", () => {
    const previewed = { recipe, sample: { summary: "sample" }, description: "On demand only.", preview_id: "p1", next_run: null, expires_at: "2999-01-01T00:00:00Z" };
    const name = () => screen.getByLabelText("Name (optional)");
    beforeEach(() => { vi.mocked(previewAnalysis).mockResolvedValue(previewed as never); });

    const second = JSON.stringify({ ...recipe, title: "Second link" });

    it("keeps an open edit when a draft link arrives, and opens the link after it is closed", async () => {
      list(row("a", {}));
      const onDraftClose = vi.fn();
      const user = userEvent.setup();
      const view = render(<AnalysisLibrary onDraftClose={onDraftClose} />);
      await user.click(await screen.findByRole("button", { name: "Edit" }));
      await user.type(name(), " today");
      view.rerender(<AnalysisLibrary draft={second} onDraftClose={onDraftClose} />);
      expect(screen.getByRole("group", { name: "Edit screener" })).toBeInTheDocument();
      expect(name()).toHaveValue("Fast movers today");
      expect(screen.getByText(/Finish or close “Fast movers” to open the new draft “Second link”/)).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "Close" }));
      expect(name()).toHaveValue("Second link");
      expect(screen.getByRole("group", { name: "New screener" })).toHaveFocus();
      expect(onDraftClose).not.toHaveBeenCalled(); // the address still holds the link now open
      await user.click(screen.getByRole("button", { name: "Close" }));
      expect(onDraftClose).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole("group", { name: "New screener" })).not.toBeInTheDocument();
      expect(getWorkflows).toHaveBeenCalledTimes(1);
      expect(previewAnalysis).not.toHaveBeenCalled();
      expect(confirmWorkflow).not.toHaveBeenCalled();
    });

    it("keeps a linked draft's edits when its link leaves the address or a broken one arrives", async () => {
      const onDraftClose = vi.fn();
      const user = userEvent.setup();
      const view = render(<AnalysisLibrary draft={second} onDraftClose={onDraftClose} />);
      await user.type(name(), " edited");
      view.rerender(<AnalysisLibrary onDraftClose={onDraftClose} />);
      expect(name()).toHaveValue("Second link edited");
      view.rerender(<AnalysisLibrary draft="{bad" onDraftClose={onDraftClose} />);
      expect(name()).toHaveValue("Second link edited");
      expect(screen.getByRole("alert")).toHaveTextContent("This draft link could not be read");
      await user.click(screen.getByRole("button", { name: "Close" }));
      expect(screen.queryByRole("group", { name: "New screener" })).not.toBeInTheDocument();
      expect(onDraftClose).not.toHaveBeenCalled();
    });

    it("opens a waiting draft link only after a slow save answers", async () => {
      let answer!: (value: unknown) => void;
      vi.mocked(confirmWorkflow).mockReturnValue(new Promise(resolve => { answer = resolve; }) as never);
      const onDraftClose = vi.fn();
      const user = userEvent.setup();
      const view = render(<AnalysisLibrary draft={JSON.stringify(recipe)} onDraftClose={onDraftClose} />);
      await user.click(await screen.findByRole("button", { name: "Preview" }));
      await user.click(await screen.findByRole("button", { name: "Confirm and save" }));
      expect(screen.getByRole("button", { name: "New screener" })).toBeDisabled();
      view.rerender(<AnalysisLibrary draft={second} onDraftClose={onDraftClose} />);
      expect(name()).toHaveValue("Fast movers");
      expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();

      await act(async () => answer({ id: "b" }));
      expect(await screen.findByText("Screener saved.")).toBeInTheDocument();
      expect(name()).toHaveValue("Second link");
      expect(onDraftClose).not.toHaveBeenCalled();
      expect(confirmWorkflow).toHaveBeenCalledTimes(1);
      expect(previewAnalysis).toHaveBeenCalledTimes(1); // only the first form's
    });

    it("keeps an edit safe from other forms and leads back to it from the other tab", async () => {
      list(row("a", {}), row("b", { title: "Idea", placement: "draft" }));
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "Edit" }));
      await user.type(name(), " today");
      await user.click(screen.getByRole("button", { name: "Preview" }));
      await screen.findByRole("region", { name: "Screener preview" });

      await user.click(screen.getByRole("tab", { name: "AI drafts" }));
      expect(screen.getAllByRole("article")).toHaveLength(1);
      expect(screen.queryByRole("group", { name: "Edit screener" })).not.toBeInTheDocument();
      for (const action of ["New screener", "Edit", "Save as copy"]) expect(screen.getByRole("button", { name: action })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Refresh now" })).toBeEnabled();
      expect(screen.getByText(/Finish or close “Fast movers” before opening another/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Go to form" }));
      expect(screen.getByRole("group", { name: "Edit screener" })).toHaveFocus();
      expect(name()).toHaveValue("Fast movers today");
      expect(screen.getByRole("region", { name: "Screener preview" })).toBeInTheDocument();
      expect(previewAnalysis).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole("button", { name: "Close" }));
      expect(screen.queryByText(/Finish or close/)).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "New screener" })).toBeEnabled();
    });

    it("does not let its own card change under an open edit", async () => {
      list(row("a", { schedule: "interval", placement: "draft" }));
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(screen.getByRole("tab", { name: "AI drafts" }));
      const actions = ["Move to My screeners", "Pause", "Archive"];
      await user.click(await screen.findByRole("button", { name: "Edit" }));
      for (const action of actions) expect(screen.getByRole("button", { name: action })).toBeDisabled();
      expect(screen.getByText(/before opening another or changing its card/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Close" }));
      for (const action of actions) expect(screen.getByRole("button", { name: action })).toBeEnabled();
    });

    it("warns before saving without a verified sample, but does not block it", async () => {
      vi.mocked(previewAnalysis)
        .mockResolvedValueOnce({ ...previewed, sample: { summary: "No dated members for that sector.", matched: null } } as never)
        .mockResolvedValueOnce({ ...previewed, sample: result("4 movers").result } as never);
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "New screener" }));
      await user.click(screen.getByRole("button", { name: "Preview" }));
      expect(await screen.findByText(/^No verified sample/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Confirm and save" })).toBeEnabled();
      await user.click(screen.getByRole("button", { name: "Preview" }));
      await screen.findByText("4 movers");
      expect(screen.queryByText(/^No verified sample/)).not.toBeInTheDocument();
    });

    it("can still close a form whose card was archived elsewhere", async () => {
      const other = row("b", { title: "Other", schedule: "interval" });
      list(row("a", {}), other);
      vi.mocked(workflowAction).mockResolvedValue({});
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      const card = within(await screen.findByRole("article", { name: "Fast movers" }));
      await user.click(card.getByRole("button", { name: "Edit" }));
      expect(card.getByRole("button", { name: "Archive" })).toBeDisabled(); // not from under its own form

      list(other);
      await user.click(screen.getByRole("button", { name: "Pause" })); // reloads the list
      await waitFor(() => expect(screen.queryByRole("article", { name: "Fast movers" })).not.toBeInTheDocument());
      expect(screen.getByRole("group", { name: "Edit screener" })).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Close" }));
      expect(screen.getByRole("button", { name: "New screener" })).toBeEnabled();
    });

    it("clears a generated title when its condition is removed", async () => {
      list(row("a", { title: "NIFTY 50 · gainers · 5m · down versus previous close", direction: "gainers", filters: ["day_down"] }));
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "Save as copy" }));
      await user.click(screen.getByRole("button", { name: "Remove Down on the day" }));
      expect(name()).toHaveValue("");
    });

    it("drops a copied automatic name only when what it describes changes", async () => {
      list(row("a", { title: "NIFTY 50 · movement · 5m" }));
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "Save as copy" }));
      await user.selectOptions(screen.getByLabelText("Schedule"), "interval");
      expect(name()).toHaveValue("NIFTY 50 · movement · 5m (copy)");
      await user.clear(screen.getByLabelText("Time ranges (minutes)"));
      await user.type(screen.getByLabelText("Time ranges (minutes)"), "60");
      expect(name()).toHaveValue("");
    });

    it("previews a trimmed sector and can still be confirmed", async () => {
      vi.mocked(confirmWorkflow).mockResolvedValue({} as never);
      const user = userEvent.setup();
      render(<AnalysisLibrary />);
      await user.click(await screen.findByRole("button", { name: "New screener" }));
      await user.type(screen.getByLabelText("NIFTY 50 sector"), "IT {Enter}");
      expect(previewAnalysis).toHaveBeenCalledWith(expect.objectContaining({ sector: "IT" }), undefined);
      await user.click(await screen.findByRole("button", { name: "Confirm and save" }));
      expect(confirmWorkflow).toHaveBeenCalledWith("p1");
      expect(previewAnalysis).toHaveBeenCalledTimes(1);
    });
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

    expect(await screen.findByRole("region", { name: "Result A" })).toHaveTextContent(/Preview sample saved.*data as of 5 Jan.*new sample/);
    await waitFor(() => expect(screen.getByRole("region", { name: "Result B" })).toHaveTextContent(/Different definition.*All NIFTY 50.*old result/));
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
