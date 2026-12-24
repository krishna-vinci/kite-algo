import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { NiftyReport } from "@/features/assistant/components/report";
import type { Member, Report } from "@/features/assistant/lib/api";

const member = (symbol: string, points: Member["points"], extra: Partial<Member> = {}): Member => ({
  symbol, sector: "Banks", weight_pct: 5, close: 100, net_profit: 10, profit_yoy_pct: 5, profitable: true, ema20: 1, ema50: 1, ema20_rising: true,
  rsi14: 55, relative_20d_pct: 1, above_low_40d_pct: 2, above_low_60d_pct: 3, strong: true, qualified: true, near_miss: false, points, ...extra,
});
/** `status` as nifty_report._attribution sends it: complete, partial or unavailable. */
const window = (extra = {}) => ({ status: "complete", covered_sessions: 30, index_move: 12.3, residual: 0, leaders: null, laggards: null, ...extra });

const MEMBERS = [
  member("ALPHA", { "30": 4, "40": -9 }),
  member("BRAVO", { "30": -20, "40": 1 }, { strong: false, qualified: false }),
  member("CHARLIE", { "30": 15, "40": 2 }, { strong: null, sector: "IT" }),
  member("DELTA", { "30": 0, "40": 3 }),
  member("ECHO", { "30": null }, { weight_pct: null }),
];

function show(members: Member[] | null = MEMBERS, extra: Partial<Report> & { unknown?: number } = {}) {
  render(<NiftyReport report={{ as_of: "2026-12-18", members, attribution: { "30": window(), "40": window({ covered_sessions: 38, status: "partial", index_move: null }) }, ...extra }} />);
  return userEvent.setup();
}
const drivers = (name = "Points from listed stocks") => within(screen.getByRole("region", { name }));
/** The one-line summary of each listed member. The details are closed, so hidden elements count too. */
const rows = () => [...screen.getByLabelText("Members").querySelectorAll("summary")].map((row) => row.textContent ?? "");
const order = (user: ReturnType<typeof userEvent.setup>, label: string) => user.selectOptions(screen.getByLabelText("Order members"), label);

afterEach(cleanup);

describe("what moved the index", () => {
  it("names the biggest movers each way with their strength", () => {
    show();
    const text = (name: string) => [...drivers().getByRole("list", { name }).children].map((row) => row.textContent);
    expect(text("Added most")).toEqual(["CHARLIEStrength unknown+15.0 pts", "ALPHAStrong+4.0 pts"]);
    expect(text("Took most")).toEqual(["BRAVONot strong−20.0 pts"]);
    expect(drivers().getByText("Of 3 listed stocks strong now: 1 added points, 0 took points, 1 at zero, 1 unknown.")).toBeTruthy();
    expect(drivers().getByText("+12.3 pts")).toBeTruthy();
  });

  it("says what is missing instead of treating it as zero", async () => {
    const user = show();
    expect(drivers().getByText(/Points known for 4 of 5 listed stocks, over 30 of 30 sessions\. Not the full index move\./)).toBeTruthy();
    expect(screen.getByText("Weight").parentElement!.textContent).toBe("Weight (1): ECHO"); // once, under Missing data
    expect(drivers().queryByText(/weight/i)).toBeNull();
    await user.selectOptions(screen.getByLabelText("Points window"), "40");
    expect(drivers().getByText(/over 38 of 40 sessions\. Status: partial\./)).toBeTruthy();
    expect(drivers().getByText("Unknown")).toBeTruthy(); // the index move
    await user.selectOptions(screen.getByLabelText("Points window"), "50");
    expect(drivers().getByText("Points unavailable for 50 sessions.")).toBeTruthy(); // one line for the whole window
    expect(drivers().queryByText(/Unknown|Added most|Took most|Points known/)).toBeNull();
  });

  it("drops the caution only when members and sessions are complete", () => {
    show(Array.from({ length: 50 }, (_, i) => member(`S${i}`, { "30": i })));
    const note = drivers("What moved the index").getByText("Points known for 50 of 50 members, over 30 of 30 sessions.");
    expect(note.className).not.toContain("text-warn");
    expect(drivers("What moved the index").getByText("Took most: none")).toBeTruthy();
    expect(screen.queryByText(/of 50 members listed|not only/)).toBeNull();
    cleanup();
    show([member("ALPHA", { "30": 4 })]); // complete points, but one stock is not the index
    expect(screen.getByText("Only 1 of 50 members listed.")).toBeTruthy();
    expect(drivers().getByText(/Points known for 1 of 1 listed stocks.*Not the full index move/)).toBeTruthy();
  });

  const FALLING = Array.from({ length: 50 }, (_, i) => member(`S${i + 1}`, { "30": -1 }));
  it.each([
    ["every stock's points", { points: { S00: 20, S1: -1, GONE: null } }],
    ["only leaders, as an older report", { leaders: [{ symbol: "S00", points: 20 }], laggards: [{ symbol: "S1", points: -1 }] }],
  ])("counts a stock that is no longer a member, from %s", (_, extra) => {
    show(FALLING, { attribution: { "30": window(extra) } });
    const moved = drivers("What moved the index");
    expect([...moved.getByRole("list", { name: "Added most" }).children].map((row) => row.textContent)).toEqual(["S00Not a member now+20.0 pts"]);
    expect(moved.getByText(/50 of 50 members.*Also counts 1 no longer in the index\. Each stock counts only while it was a member\./)).toBeTruthy();
  });

  it("does not call an unmatched stock a former member", () => {
    show(MEMBERS.slice(0, 1), { unknown: 0, attribution: { "30": window({ points: { ALPHA: 4, ZULU: 90 } }) } });
    expect(screen.queryByText(/ZULU|Not a member now|no longer in the index/)).toBeNull();
  });

  it("says when the server did not rank a window, and when a ranking covers known points only", () => {
    const empty = { leaders: [], laggards: [] };
    show(FALLING, { attribution: { "30": window({ ...empty, status: "partial", covered_sessions: 29 }), "40": window({ ...empty, covered_sessions: 40 }) } });
    expect(screen.getByText(/Covered 29 of 30.*Leaders and laggards not ranked, data incomplete/)).toBeTruthy();
    expect(screen.getByText(/Covered 40 of 40.*Leaders: None.*Laggards: None/)).toBeTruthy();
    expect(drivers("What moved the index").getByText("Took most among known points")).toBeTruthy();
    expect(drivers("What moved the index").getByText("Added most: none among known points")).toBeTruthy();
  });

  it("starts on the first window that has points, and is absent without members", () => {
    show([member("ALPHA", { "30": null, "40": 2 })]);
    expect((screen.getByLabelText("Points window") as HTMLSelectElement).value).toBe("40");
    cleanup();
    show(null);
    expect(screen.getByText("Member list unavailable.")).toBeTruthy();
    expect(screen.queryByRole("region", { name: /What moved|Points from/ })).toBeNull();
  });
});

describe("a screened report", () => {
  const matched = () => drivers("Points from matched stocks");

  it("keeps matched stocks apart from the whole index when every member was checked", async () => {
    const user = show(MEMBERS.slice(0, 3), { unknown: 0, breadth: { strong: { count: 20, known: 50, weight_pct: 45, covered_weight_pct: 100 } } });
    expect(screen.getByText("3 stocks matched this screen.")).toBeTruthy();
    expect(screen.queryByText(/could not be checked|of 50 members listed|What moved the index/)).toBeNull();
    expect(screen.getByText("Matched stocks (3)")).toBeTruthy();
    expect(matched().getByText("Whole NIFTY 50").parentElement!.textContent).toBe("Whole NIFTY 50+12.3 pts");
    const note = matched().getByText("Points known for 3 of 3 matched stocks, over 30 of 30 sessions. Not the full index move.");
    expect(note.className).not.toContain("text-warn"); // expected here, not a gap
    expect(matched().getByText(/^Of 1 matched stock strong now: 1 added points/)).toBeTruthy();

    expect(screen.getByText("Whole NIFTY 50 coverage").parentElement!.textContent).toContain("20 of 50 · 45.00% weight");
    expect(screen.getByText("Whole NIFTY 50, not only matched stocks").nextElementSibling!.textContent).toContain("Point windows");
    await order(user, "Points: taken");
    expect(rows().map((row) => row.slice(0, 7))).toEqual(["#1BRAVO"]);
    expect(screen.getByText(/ranked among matched stocks, not the whole index/)).toBeTruthy();
  });

  it("says how many could not be checked, and which matches lack points", () => {
    show(MEMBERS.slice(3), { unknown: 4 });
    expect(screen.getByText("2 stocks matched this screen; 4 could not be checked.")).toBeTruthy();
    expect(matched().getByText(/Points known for 1 of 2 matched stocks/).className).toContain("text-warn");
  });

  it("keeps the whole-index evidence when nothing matched", () => {
    show([], { unknown: 0 });
    expect(screen.getByText("No stocks matched this screen.")).toBeTruthy();
    expect(screen.queryByRole("region", { name: /Points from/ })).toBeNull();
    expect(screen.getByText(/Index move 12\.3 pts/)).toBeTruthy();
  });
});

describe("coverage behind counts", () => {
  const change = { added: ["NEW"], removed: ["OLD"], newly_qualified: [], dropped: [] };
  const sector = { sector: "Other", count: 45, weight_pct: 80, qualified: 0 };

  it("says how many stocks were checked or compared", () => {
    show(undefined, { sectors: [{ ...sector, known: 0 }], changes: { "1": { ...change, compared: 1 } } });
    expect(screen.getByText(/45 stocks .* 0 qualified, 0 checked/)).toBeTruthy();
    expect(screen.getByText(/Added: NEW · Removed: OLD.*No longer qualified: None.*Checklist compared for 1 of 50/)).toBeTruthy();
  });

  it("does not guess the coverage an older report left out", () => {
    show(undefined, { sectors: [sector], changes: { "1": change } });
    expect(screen.getByText(/0 qualified, unknown number checked/)).toBeTruthy();
    expect(screen.getByText(/Checklist compared for an unknown number of 50/)).toBeTruthy();
  });
});

describe("breadth", () => {
  const row = (count: number, known: number, weight_pct: number | null, covered_weight_pct: number | null) => ({ count, known, weight_pct, covered_weight_pct });
  const none = row(0, 0, null, null); // what the server sends when no stock could be checked
  const section = () => screen.getByText("Whole NIFTY 50 coverage").parentElement!;

  it("says once that a report has no breadth", () => {
    show();
    expect(section().textContent).toBe("Whole NIFTY 50 coverageThis report has no breadth data.");
  });

  it("says once that nothing could be checked, which is not the same", () => {
    show(undefined, { breadth: { advancing: none, profitable: none, strong: none, qualified: none } });
    expect(section().textContent).toBe("Whole NIFTY 50 coverageCould not be checked for any stock: advancing, profitable, strong, qualified.");
  });

  it("shows how much of the index was checked only where it was not all of it", () => {
    show(undefined, { breadth: { advancing: row(32, 50, 61.2, 99.9), profitable: none, strong: row(0, 48, 0, 97.5), qualified: row(12, 41, 20.1, 84.3) } });
    expect(screen.getByText("32 of 50 · 61.20% weight")).toBeTruthy();
    expect(screen.getByText("0 of 48 checked · 0.00% of 97.50% weight checked")).toBeTruthy(); // a real zero
    expect(screen.getByText("12 of 41 checked · 20.10% of 84.30% weight checked")).toBeTruthy();
    expect(screen.getByText("Could not be checked for any stock: profitable.")).toBeTruthy();
  });

  it("says once that weights are unavailable", () => {
    show([member("ALPHA", { "30": 4 }, { weight_pct: null })], { breadth: { advancing: row(32, 50, null, null), qualified: row(12, 41, null, null) } });
    expect(screen.getByText("32 of 50")).toBeTruthy();
    expect(screen.getByText("12 of 41 checked")).toBeTruthy();
    expect(screen.getAllByText("Index weights unavailable.")).toHaveLength(1);
    expect(screen.queryByText(/Weights are estimates|weight ~/)).toBeNull();
  });
});

describe("dates", () => {
  it.each([
    ["a later day", "2026-12-20T04:42:00Z", /Earnings recorded by 20 Dec.*10:12 IST/],
    ["after midnight in India", "2026-12-18T19:45:00Z", /Earnings recorded by 19 Dec.*01:15 IST/],
    ["an older report without the time", undefined, /Earnings may be from a later date/],
    ["the day of the close", "2026-12-18T11:00:00Z", null],
  ])("keeps the price close apart from earnings read on %s", (_, observed_at, note) => {
    show(undefined, { observed_at });
    expect(screen.getByText("NIFTY 50 · 18 Dec 2026 close")).toBeTruthy();
    if (note) expect(screen.getByText(note)).toBeTruthy();
    else expect(screen.queryByText(/Earnings (recorded|may)/)).toBeNull();
    expect(screen.queryByText(/still awaited/)).toBeNull();
  });

  it("says when closing prices were still awaited", () => {
    show(undefined, { pending_close: true });
    expect(screen.getByText("Some closing prices were still awaited.")).toBeTruthy();
  });
});

describe("missing data", () => {
  const noEarnings = { net_profit: null, profit_yoy_pct: null, profitable: null, qualified: null, near_miss: null, earnings_as_of: null, earnings_observed_at: null };
  const noClose = {
    close: null, ema20: null, ema50: null, ema20_rising: null, rsi14: null, change_pct: null, relative_20d_pct: null,
    above_low_40d_pct: null, above_low_60d_pct: null, strong: null, qualified: null, near_miss: null,
  };
  const cause = (name: string) => screen.getByText(name).parentElement!.textContent;

  it("groups stocks by cause and names each cause once", () => {
    show([
      member("ALPHA", { "30": 4 }, { ...noEarnings, checks: { above_ema20: true, profitable: null } }), member("BRAVO", { "30": 1 }, noEarnings),
      member("CHARLIE", { "30": null }, noClose), member("DELTA", { "30": 2 }, { ema50: null, strong: null, qualified: null, near_miss: null }), member("ECHO", { "30": 3 }),
    ]);
    expect(screen.getByText("Missing data (4)").parentElement!.querySelectorAll("li")).toHaveLength(3);
    expect(cause("Earnings")).toBe("Earnings (2): ALPHA, BRAVO");
    expect(cause("Closing price")).toBe("Closing price (1): CHARLIE");
    expect(cause("Some price history")).toBe("Some price history (1): DELTA");

    const list = screen.getByLabelText("Members");
    expect(list.textContent).not.toContain("Unknown");
    expect(rows()[0]).toMatch(/Not assessed$/);
    expect(within(list).getAllByText("Not available: Earnings.")).toHaveLength(2);
    expect(within(list).getByText("Not checked: profitable")).toBeTruthy();
    expect(within(list).queryAllByText("Earnings quarter ended")).toHaveLength(0); // no empty dates
  });

  it("does not list every symbol when all of them share a gap, and still shows a result with no known cause", () => {
    show([member("ALPHA", { "30": 4 }, { weight_pct: null, weight_as_of: null }), member("BRAVO", { "30": 1 }, { weight_pct: null, weight_as_of: null, strong: null })]);
    expect(cause("Weight")).toBe("Weight (2): every stock listed");
    expect(screen.getByText("Missing data (2)").parentElement!.textContent).toContain("Strong (1): BRAVO");
  });

  it("says once per section what an older report left out", () => {
    show(undefined, { attribution: null });
    expect(screen.getAllByText("Not in this report.")).toHaveLength(3); // point windows, changes and sectors
    cleanup();
    show(undefined, { changes: { "1": { added: [], removed: [], compared: 0, newly_qualified: null, dropped: null } } });
    expect(screen.getByText("Added: None · Removed: None Checklist could not be compared")).toBeTruthy();
  });
});

describe("checklist figures", () => {
  it("does not round an RSI just under 50 up to the level it failed", () => {
    show([member("ALPHA", { "30": 4 }, { rsi14: 49.96, checks: { rsi_at_least_50: false } })]);
    const list = within(screen.getByLabelText("Members"));
    expect(list.getByText("Fail · rsi at least 50")).toBeTruthy();
    expect(Number(list.getByText("RSI14").nextElementSibling!.textContent)).toBeLessThan(50);
  });
});

describe("ranking members", () => {
  it("ranks by size either way, puts unknown points last and returns to the checklist", async () => {
    const user = show();
    const before = rows();
    expect(before[0]).toMatch(/^ALPHA.*Qualified$/);
    await order(user, "Points: biggest either way");
    expect(rows().map((row) => row.match(/^(#\d)?([A-Z]+?)(?=Banks|IT)/)?.slice(1))).toEqual([["#1", "BRAVO"], ["#2", "CHARLIE"], ["#3", "ALPHA"], ["#4", "DELTA"], [undefined, "ECHO"]]);
    expect(rows()[3]).toContain("0.0 pts");
    expect(rows()[4]).toContain("Points unknown");
    await order(user, "Checklist order");
    expect(rows()).toEqual(before);
  });

  it("keeps a member's rank, window and order while searching and filtering", async () => {
    const user = show();
    await order(user, "Points: biggest either way");
    await user.type(screen.getByLabelText("Filter members by symbol"), "alp");
    expect(rows()).toHaveLength(1);
    expect(rows()[0]).toMatch(/^#3ALPHA.*\+4\.0 pts$/);
    await user.selectOptions(screen.getByLabelText("Points window"), "40");
    expect(rows()[0]).toMatch(/^#1ALPHA.*−9\.0 pts$/);
    expect(screen.getByText(/Estimated points over 40 sessions/)).toBeTruthy();
    await user.clear(screen.getByLabelText("Filter members by symbol"));
    await user.selectOptions(screen.getByLabelText("Filter members by status"), "Strong");
    expect(rows().map((row) => row.slice(0, 7))).toEqual(["#1ALPHA", "#2DELTA", "ECHOBan"]);
  });

  it("lists only members that added or took points, and counts the unknown ones left out", async () => {
    const user = show();
    await order(user, "Points: added");
    expect(rows().map((row) => row.slice(0, 7))).toEqual(["#1CHARL", "#2ALPHA"]);
    expect(screen.getByText("Showing 2 of 5")).toBeTruthy();
    expect(screen.getByText(/1 with unknown points left out/)).toBeTruthy();
    await order(user, "Points: taken");
    expect(rows().map((row) => row.slice(0, 7))).toEqual(["#1BRAVO"]);
  });
});
