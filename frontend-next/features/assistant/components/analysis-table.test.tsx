import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { AnalysisTable } from "./analysis-table";

const OLD = ["Stock", "Sector", "30m %", "15m %", "Day %", "Motion", "Weight %", "Est. points", "Travel %"];
const NEW = [...OLD, "Preceding 30m %", "Prior travel %", "Travel change pp", "Efficiency %"];
const ROWS = [
  ["ALPHA", "Banks", 1.5, 0.4, 2, "Rising", 9, 30, 3, -0.5, 2, 1, 50],
  ["BRAVO", "IT", -2, -1, -3, "Falling", 4, -20, 4, 1, 5, -1, 50],
  ["CHARLIE", "IT", 0, null, 0.777, "Flat", null, null, 0, null, null, null, null],
];
const old = ROWS.map((row) => row.slice(0, OLD.length));

const headers = () => screen.getAllByRole("columnheader").map((th) => th.textContent!.replace(/ [↕↑↓]$/, ""));
const stocks = () => screen.getAllByRole("rowheader").map((th) => th.textContent);
const options = (label: string) => within(screen.getByLabelText(label)).getAllByRole("option").map((o) => o.textContent);
const show = (user: ReturnType<typeof userEvent.setup>, view: string) => user.selectOptions(screen.getByLabelText("Columns to show"), view);

afterEach(cleanup);

describe("intraday column views", () => {
  it("keeps daily indicators and intraday point estimates in separate views", async () => {
    const user = userEvent.setup();
    const daily = ["Close", "EMA 8", "RSI 14", "Points (30)"];
    render(<AnalysisTable columns={[...NEW, ...daily]} rows={ROWS.map(row => [...row, 104, 102, 54, 3])} />);
    await show(user, "daily");
    expect(headers()).toEqual(["Stock", ...daily]);
    await show(user, "impact");
    expect(headers()).toContain("Est. points");
    expect(headers()).not.toContain("Points (30)");
  });

  it("starts on a short summary and switches to movement, impact and every column", async () => {
    const user = userEvent.setup();
    render(<AnalysisTable columns={NEW} rows={ROWS} />);
    expect(headers()).toEqual(["Stock", "30m %", "Day %", "Est. points", "Motion"]);
    expect(screen.getByText(/5 of 13 columns shown\. 15m % and the rest are under All columns\./)).toBeTruthy();

    await show(user, "Movement");
    expect(headers()).toEqual(["Stock", "30m %", "15m %", "Preceding 30m %", "Travel %", "Prior travel %", "Travel change pp", "Efficiency %", "Motion"]);
    expect(screen.getByText(/divided by total minute travel; blank when there was no travel/)).toBeTruthy();
    expect(within(screen.getByRole("row", { name: /^CHARLIE/ })).getAllByText("—")).toHaveLength(5); // unknown, not zero

    await show(user, "Index impact");
    expect(headers()).toEqual(["Stock", "Est. points", "Weight %", "30m %", "Day %"]);

    await show(user, "All columns");
    expect(headers()).toEqual(NEW);
    expect(screen.queryByText(/columns shown/)).toBeNull();
  });

  it("works with older results that lack the added metrics", async () => {
    const user = userEvent.setup();
    render(<AnalysisTable columns={OLD} rows={old} />);
    await show(user, "Movement");
    expect(headers()).toEqual(["Stock", "30m %", "15m %", "Travel %", "Motion"]);
    expect(screen.queryByText(/Efficiency/)).toBeNull();
  });

  it("sorts with unknowns last and never by a hidden column", async () => {
    const user = userEvent.setup();
    render(<AnalysisTable columns={NEW} rows={ROWS} />);
    await show(user, "Index impact");
    await user.click(screen.getByRole("button", { name: "Weight %" }));
    expect(stocks()).toEqual(["BRAVO", "ALPHA", "CHARLIE"]);
    await user.click(screen.getByRole("button", { name: "Weight %" }));
    expect(stocks()).toEqual(["ALPHA", "BRAVO", "CHARLIE"]);
    await user.click(screen.getByRole("button", { name: "Weight %" }));

    await show(user, "Movement"); // Weight % is not here
    expect(stocks()).toEqual(["ALPHA", "BRAVO", "CHARLIE"]);
    expect(screen.getAllByRole("columnheader").every((th) => th.getAttribute("aria-sort") === "none")).toBe(true);
    await show(user, "Index impact");
    expect(stocks()).toEqual(["BRAVO", "ALPHA", "CHARLIE"]);
    expect(screen.getByRole("columnheader", { name: "Weight %" }).getAttribute("aria-sort")).toBe("ascending");
  });

  it("offers bars and search only for what is shown, plus stock and sector", async () => {
    const user = userEvent.setup();
    render(<AnalysisTable columns={NEW} rows={ROWS} />);
    expect(options("Metric bar")).toEqual(["Bars: off", "Bars: 30m %", "Bars: Day %", "Bars: Est. points"]);
    await user.selectOptions(screen.getByLabelText("Metric bar"), "Bars: Day %");
    await show(user, "Movement");
    expect((screen.getByLabelText("Metric bar") as HTMLSelectElement).value).toBe("-1");

    const search = screen.getByLabelText("Search stocks");
    await user.type(search, "banks");
    expect(stocks()).toEqual(["ALPHA"]);
    await user.clear(search);
    await user.type(search, "0.777"); // Day %, hidden here
    expect(screen.getByText("No matching stocks")).toBeTruthy();
    await show(user, "All columns");
    expect(stocks()).toEqual(["CHARLIE"]);
  });

  it("starts clean when the table changes, and keeps choices when only the rows do", async () => {
    const user = userEvent.setup();
    const view = render(<AnalysisTable columns={NEW} rows={ROWS} />);
    await show(user, "Index impact");
    await user.click(screen.getByRole("button", { name: "Est. points" }));
    await user.type(screen.getByLabelText("Search stocks"), "a");
    view.rerender(<AnalysisTable columns={NEW} rows={[...ROWS]} />);
    expect(screen.getByRole("columnheader", { name: "Est. points" }).getAttribute("aria-sort")).toBe("ascending");

    const next = NEW.map((name) => name.replace("30m", "60m"));
    view.rerender(<AnalysisTable columns={next} rows={ROWS} />);
    expect(headers()).toEqual(["Stock", "60m %", "Day %", "Est. points", "Motion"]);
    expect((screen.getByLabelText("Search stocks") as HTMLInputElement).value).toBe("");
    expect(stocks()).toEqual(["ALPHA", "BRAVO", "CHARLIE"]);
    expect(screen.getAllByRole("columnheader").every((th) => th.getAttribute("aria-sort") === "none")).toBe(true);
  });
});

describe("other tables", () => {
  it.each([
    ["a generic table", ["Symbol", "Close", "Volume"]],
    ["no intraday window", OLD.filter((name) => !/^\d+m %$/.test(name))],
    ["a missing column", OLD.filter((name) => name !== "Motion")],
  ])("keeps every column for %s", (_, columns) => {
    render(<AnalysisTable columns={columns} rows={[columns.map((_name, i) => (i ? i : "ALPHA"))]} />);
    expect(headers()).toEqual(columns);
    expect(screen.queryByLabelText("Columns to show")).toBeNull();
    expect(screen.queryByText(/columns shown/)).toBeNull();
  });
});
