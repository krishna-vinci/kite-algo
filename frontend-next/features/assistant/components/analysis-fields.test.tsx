import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnalysisFields, filterConflict, isFilterList, type Analysis } from "./analysis-fields";

const value: Analysis = {
  kind: "analysis", analysis: "movement", sector: null, windows: [5], direction: "all", emas: [20], rsi: 14, lookback: 20,
  formulas: {}, schedule: "manual", minutes: 5, retention: 0, placement: "mine",
};

function Form({ submit }: { submit: (v: Analysis) => void }) {
  const [v, setV] = useState(value);
  return (
    <form onSubmit={e => { e.preventDefault(); submit(v); }}>
      <AnalysisFields value={v} onChange={setV} />
      <button type="submit">Preview</button>
    </form>
  );
}

afterEach(cleanup);

describe("AnalysisFields", () => {
  it("never submits an older value while the field shows invalid text", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    const field = screen.getByLabelText("Time ranges (minutes)");

    await user.clear(field);
    await user.type(field, "abc");
    await user.click(screen.getByRole("button", { name: "Preview" }));

    expect(submit).not.toHaveBeenCalled();
    expect(field).toHaveValue("abc");
    expect(field).toHaveAttribute("aria-invalid", "true");
  });

  it("applies valid typing on Enter without needing a blur", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    const field = screen.getByLabelText("Time ranges (minutes)");

    await user.clear(field);
    await user.type(field, "15, 60{Enter}");

    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ windows: [15, 60] }));
    expect(field).toHaveValue("15, 60");
  });
});

describe("filters", () => {
  const menu = () => screen.getByLabelText("Add a filter (optional)");
  const options = () => [...menu().querySelectorAll("option")].map(o => o.textContent);

  it("adds daily filters with a chosen RSI level, and removes them", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    expect(options()).not.toContain("RSI above a level");
    await user.selectOptions(screen.getByLabelText("Analysis"), "technicals");
    expect(options()).not.toContain("Rising volatility");

    await user.selectOptions(menu(), "RSI above a level");
    expect(options()).not.toContain("RSI above a level");
    const level = screen.getByLabelText("RSI above");
    expect(level).toHaveValue("60");
    await user.clear(level);
    await user.type(level, "70");
    await user.selectOptions(menu(), "Above all EMAs");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(submit).toHaveBeenLastCalledWith(expect.objectContaining({ filters: ["rsi_gt_70", "above_emas"] }));

    await user.click(screen.getByRole("button", { name: "Remove RSI above 70" }));
    expect(menu()).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Remove Above all EMAs" }));
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(submit.mock.lastCall![0].filters).toBeUndefined();
  });

  it("never submits an RSI level outside 0 to 100", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    await user.selectOptions(screen.getByLabelText("Analysis"), "technicals");
    await user.selectOptions(menu(), "RSI below a level");
    await user.clear(screen.getByLabelText("RSI below"));
    await user.type(screen.getByLabelText("RSI below"), "101");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(submit).not.toHaveBeenCalled();
  });

  it("keeps a filter that no longer fits and says why", async () => {
    const user = userEvent.setup();
    render(<Form submit={vi.fn()} />);
    await user.selectOptions(menu(), "Up on the day");
    await user.selectOptions(screen.getByLabelText("Analysis"), "technicals");
    expect(screen.getByText(/Up on the day works only with Price movement/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove Up on the day" }));
    expect(screen.queryByText(/works only with/)).not.toBeInTheDocument();
  });

  it("offers no fifth filter", async () => {
    const user = userEvent.setup();
    render(<Form submit={vi.fn()} />);
    for (const name of ["Up on the day", "Rising volatility", "Rising faster", "Reversed up"]) await user.selectOptions(menu(), name);
    expect(options()).toEqual(["4 filters is the most"]);
    expect(screen.getByText(/one motion at a time. Keep one of: Rising faster, Reversed up/)).toBeInTheDocument();
  });

  it.each<[string, Partial<Analysis>, RegExp | ""]>([
    ["opposite days", { filters: ["day_up", "day_down"] }, /both up and down/],
    ["gainers that fall", { direction: "gainers", filters: ["falling_faster"] }, /Falling faster never matches gainers/],
    ["losers that turn up", { direction: "losers", filters: ["reversed_up"] }, /never matches losers/],
    ["an RSI range that is empty", { analysis: "technicals", filters: ["rsi_gt_60", "rsi_lt_40"] }, /above 60 and below 40/],
    ["an RSI above 100", { analysis: "technicals", filters: ["rsi_gt_100"] }, /never above 100/],
    ["alignment of one EMA", { analysis: "technicals", emas: [20], filters: ["ema_stack"] }, /at least two/],
    ["an RSI range", { analysis: "technicals", filters: ["rsi_gt_40", "rsi_lt_60"] }, ""],
    ["gainers still down on the day", { direction: "gainers", filters: ["day_down", "rising_faster", "volatility_up"] }, ""],
    ["no filters", {}, ""],
    ["daily filters on plain movement", { filters: ["day_up", "rsi_gt_60"] }, /RSI above 60 works only with Daily technicals.*tick Include daily technicals/],
    ["both kinds with daily technicals", { include_daily: true, emas: [8, 16], filters: ["rising_faster", "rsi_gt_55", "ema_stack"] }, ""],
    ["alignment of one EMA on movement", { include_daily: true, filters: ["ema_stack"] }, /at least two/],
  ])("checks %s", (_, patch, expected) => {
    const conflict = filterConflict({ ...value, ...patch });
    if (expected) expect(conflict).toMatch(expected);
    else expect(conflict).toBe("");
  });

  it("adds daily settings and filters to movement only when asked, and keeps every movement choice", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    const include = screen.getByRole("checkbox", { name: "Include daily technicals" });
    expect(include).not.toBeChecked();
    expect(screen.queryByLabelText("Daily EMAs")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(submit.mock.lastCall![0]).toEqual(value); // no new field by default

    await user.selectOptions(screen.getByLabelText("Direction"), "gainers");
    await user.selectOptions(menu(), "Rising faster");
    await user.click(include);
    expect(screen.getByText(/last completed daily session, not the minute data/)).toBeInTheDocument();
    expect(screen.getByLabelText("Time ranges (minutes)")).toHaveValue("5");
    expect(screen.queryByLabelText("Formulas (optional)")).not.toBeInTheDocument();
    await user.clear(screen.getByLabelText("Daily EMAs"));
    await user.type(screen.getByLabelText("Daily EMAs"), "8, 16");
    await user.clear(screen.getByLabelText("Daily lookback (sessions)"));
    await user.type(screen.getByLabelText("Daily lookback (sessions)"), "30");
    expect(options()).toContain("Rising volatility");
    await user.selectOptions(menu(), "RSI above a level");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(submit).toHaveBeenLastCalledWith({
      ...value, direction: "gainers", include_daily: true, emas: [8, 16], lookback: 30, filters: ["rising_faster", "rsi_gt_60"],
    });

    // Turning it off keeps the filter and says why it no longer fits.
    await user.click(include);
    expect(screen.getByText(/RSI above 60 works only with Daily technicals/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove RSI above 60" })).toBeInTheDocument();
  });

  it("keeps both kinds of filter when a mixed screener becomes daily only", async () => {
    const submit = vi.fn();
    const user = userEvent.setup();
    render(<Form submit={submit} />);
    await user.click(screen.getByRole("checkbox", { name: "Include daily technicals" }));
    await user.selectOptions(menu(), "Rising volatility");
    await user.selectOptions(menu(), "Above all EMAs");
    await user.selectOptions(screen.getByLabelText("Analysis"), "technicals");
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.getByText(/Rising volatility works only with Price movement/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(submit.mock.lastCall![0]).toMatchObject({ analysis: "technicals", filters: ["volatility_up", "above_emas"] });
    expect(submit.mock.lastCall![0].include_daily).toBeUndefined();
  });

  it("knows only the exact filter names", () => {
    expect(isFilterList(["day_up", "volatility_up", "rsi_gt_0", "rsi_lt_100"])).toBe(true);
    for (const bad of ["volume_up", "constructor", "rsi_gt_101", "rsi_gt_060", "rsi_gt_60.5", "DAY_UP", 1]) expect(isFilterList([bad])).toBe(false);
    expect(isFilterList(["day_up", "day_up"])).toBe(false);
    expect(isFilterList("day_up")).toBe(false);
  });
});
