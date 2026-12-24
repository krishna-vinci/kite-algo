import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";

import { EventsPanel } from "./events-panel";
import { apiFetch } from "@/lib/api/client";

// 25 Dec, 12:30 am in India; still 24 Dec in UTC.
const clock = vi.hoisted(() => ({ now: new Date("2026-12-24T19:00:00Z") }));
vi.mock("@/features/market/hooks/use-now", () => ({ useNow: () => clock.now }));
vi.mock("@/lib/api/client", () => ({ apiFetch: vi.fn(), ApiClientError: class extends Error {} }));

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

it("loads only the selected feed and keeps date-only events separate from incidents", async () => {
  const user = userEvent.setup();
  const url = "https://zerodha.com/markets/";
  vi.mocked(apiFetch)
    .mockResolvedValueOnce({ data: [], source: "biquote" })
    .mockResolvedValueOnce({ data: [{ title: "GDP", day: "2027-01-02", url, prev: "0" }], source: "zerodha" })
    .mockResolvedValueOnce({ data: [{ title: "Order display incident", day: "2026-01-02", url }], source: "zerodha", stale: true });
  render(<QueryClientProvider client={new QueryClient()}><EventsPanel /></QueryClientProvider>);
  const picker = screen.getByRole("combobox", { name: "Event source" });
  expect(apiFetch).toHaveBeenCalledTimes(1);
  await user.selectOptions(picker, "india");
  expect((await screen.findByRole("link", { name: "GDP" })).getAttribute("href")).toBe(url);
  expect(screen.getByText("2 Jan 2027")).toBeTruthy();
  expect(screen.getByText(/Release times unconfirmed/)).toBeTruthy();
  await user.selectOptions(picker, "disclosures");
  expect(await screen.findByRole("link", { name: "Order display incident" })).toBeTruthy();
  expect(screen.queryByText("GDP")).toBeNull();
  expect(screen.getByText(/Stale/)).toBeTruthy();
  expect(vi.mocked(apiFetch).mock.calls.map(([path]) => path)).toEqual([
    "/api/market/calendar", "/api/market/zerodha/india", "/api/market/zerodha/disclosures",
  ]);
});

const circulars = [
  { title: "Expiry change for INFY contracts", day: "2026-12-25", url: "https://nsearchives.nseindia.com/a.pdf" },
  { title: "Settlement holiday", day: "2026-12-24", url: "https://www.bseindia.com/b" },
];
const india = [
  { title: "Past event", day: "2026-12-24", url: "https://zerodha.com/markets/", importance: "High" },
  { title: "Bank loan growth", day: "2026-12-25", url: "https://zerodha.com/markets/", importance: "Medium", prev: "0", unit: "%" },
  { title: "Industrial output", day: "2026-12-28", url: "https://zerodha.com/markets/", importance: "High" },
];

/** Answers by path, so a test can switch sources in any order. An Error is thrown, a missing feed fails. */
function show(feeds: Record<string, unknown>) {
  vi.mocked(apiFetch).mockImplementation((async (path: string) => {
    const reply = path === "/api/market/calendar" ? (feeds.calendar ?? []) : feeds[path.split("/").pop()!];
    if (reply === undefined || reply instanceof Error) throw reply ?? new Error(`unexpected ${path}`);
    return Array.isArray(reply) ? { data: reply, as_of: "2026-12-24T18:58:00Z", source: "zerodha", stale: false, warnings: [] } : reply;
  }) as never);
  render(<QueryClientProvider client={new QueryClient()}><EventsPanel /></QueryClientProvider>);
  const user = userEvent.setup();
  return { user, choose: (feed: string) => user.selectOptions(screen.getByRole("combobox", { name: "Event source" }), feed) };
}

const requests = (feed: string) => vi.mocked(apiFetch).mock.calls.filter(([path]) => path === `/api/market/zerodha/${feed}`).length;

it("marks an unconfirmed time in the default view and shows no filter there", async () => {
  const base = {
    period: null, country: "IN", currency: "INR", importance: "high", unit: "%", multiplier: null, digits: 1,
    actual: null, forecast: null, previous: null, revised_previous: null,
  };
  show({ calendar: [
    { ...base, id: 1, name: "CPI", time: "2026-12-25T05:00:00Z", time_exact: true },
    { ...base, id: 2, name: "GDP", time: "2026-12-26", time_exact: false },
  ] });
  expect(await screen.findByText("10:30")).toBeTruthy();
  expect(screen.getAllByText("Time not confirmed")).toHaveLength(1);
  expect(screen.getByText("Tomorrow")).toBeTruthy();
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "High only" })).toBeNull();
});

it("searches loaded circulars by Indian day without a request, and clears back to all", async () => {
  const { user, choose } = show({ circulars });
  await choose("circulars");
  const box = await screen.findByRole("searchbox", { name: "Search loaded titles" });
  expect(screen.getByText(/^Today ·/)).toBeTruthy();
  expect(screen.getByText(/^Yesterday ·/)).toBeTruthy();
  expect(screen.getByRole("status").textContent).toBe("2 loaded, 24 Dec 2026 to 25 Dec 2026");

  await user.type(box, "infy EXPIRY");
  expect(screen.getByRole("status").textContent).toMatch(/^1 of 2/);
  expect(screen.queryByText(/Settlement holiday/)).toBeNull();
  await user.clear(box);
  await user.type(box, "TCS");
  expect(screen.getByText(/No loaded title matches "TCS"/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Clear search" }));
  expect(screen.getAllByRole("link")).toHaveLength(2);
  expect(document.activeElement).toBe(box);
  expect(requests("circulars")).toBe(1);
});

it("filters India events to high impact, counts days ahead, and drops past days", async () => {
  const { user, choose } = show({ india });
  await choose("india");
  expect(await screen.findByRole("link", { name: "Bank loan growth" })).toBeTruthy();
  expect(screen.queryByText(/Past event/)).toBeNull();
  expect(screen.getByText("Medium · Prev 0 %")).toBeTruthy();
  expect(screen.getByText(/^Mon, in 3 days ·/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "High only" }));
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(screen.getByRole("link", { name: "Industrial output" })).toBeTruthy();
});

it("offers to show all when no loaded India event is high impact", async () => {
  const { user, choose } = show({ india: [india[1]] });
  await choose("india");
  await user.click(await screen.findByRole("button", { name: "High only" }));
  expect(screen.getByText(/None of the loaded events is high impact/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Show all" }));
  expect(screen.getByRole("link", { name: "Bank loan growth" })).toBeTruthy();
});

it("keeps a failed source, an empty source and no match apart, and carries the search across notices", async () => {
  const { user, choose } = show({ circulars, bulletin: new Error("down"), disclosures: [] });
  await choose("circulars");
  await user.type(await screen.findByRole("searchbox"), "infy");
  await choose("bulletin");
  expect(await screen.findByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.queryByText(/No loaded title matches/)).toBeNull();
  await choose("disclosures");
  expect(await screen.findByText("No items in this feed right now.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  await choose("circulars");
  expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("infy");
  expect(screen.getAllByRole("link")).toHaveLength(1);
});

it("refreshes a stale source once, only when asked", async () => {
  const feeds: Record<string, unknown> = { circulars: { data: circulars, as_of: "2026-12-24T12:00:00Z", source: "zerodha", stale: true, warnings: [] } };
  const { user, choose } = show(feeds);
  await choose("circulars");
  expect(await screen.findByText(/^Stale/)).toBeTruthy();
  expect(requests("circulars")).toBe(1);
  feeds.circulars = circulars;
  await user.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(screen.queryByText(/^Stale/)).toBeNull());
  expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
  expect(requests("circulars")).toBe(2);
});

type SessionRow = { session_date: string; session_type: string; opens_at: string | null; closes_at: string | null; verified: boolean };
const regular = (session_date: string, over: Partial<SessionRow> = {}): SessionRow => ({
  session_date, session_type: "REGULAR", opens_at: "09:15:00", closes_at: "15:30:00", verified: true, ...over,
});
const closed = (day: string) => regular(day, { session_type: "HOLIDAY", opens_at: null, closes_at: null });
const CHRISTMAS_WEEK = [
  closed("2026-12-25"), closed("2026-12-26"), regular("2026-12-27", { session_type: "SPECIAL", opens_at: "18:00:00", closes_at: "19:00:00" }),
  regular("2026-12-28"), regular("2026-12-29"), regular("2026-12-30"), regular("2026-12-31"),
];
const NEW_YEAR_WEEK = [
  regular("2027-01-01"), closed("2027-01-02"), closed("2027-01-03"), regular("2027-01-04"), regular("2027-01-05"), regular("2027-01-06"), regular("2027-01-07"),
];
const calendarOf = (sessions: SessionRow[], over = {}) => ({
  exchange: "NSE", segment: "CM", source_as_of: "2026-12-22", retrieved_at: "2026-12-24T18:55:00Z", sessions, ...over,
});

/** Opens the NSE sessions. `weeks` is keyed by the first day asked for, or "day only" for one day; an Error is thrown. */
async function showSessions(weeks: Record<string, unknown>) {
  vi.mocked(apiFetch).mockImplementation((async (path: string) => {
    if (!path.startsWith("/api/strategies/calendar?")) return { data: [], source: "biquote" };
    const asked = new URLSearchParams(path.split("?")[1]);
    const reply = weeks[asked.get("from") === asked.get("to") ? `${asked.get("from")} only` : asked.get("from")!];
    if (!reply || reply instanceof Error) throw reply ?? new Error(`unexpected ${path}`);
    return reply;
  }) as never);
  render(<QueryClientProvider client={new QueryClient()}><EventsPanel /></QueryClientProvider>);
  const user = userEvent.setup();
  expect(sessionRequests()).toEqual([]);
  await user.selectOptions(screen.getByRole("combobox", { name: "Event source" }), "NSE cash sessions");
  return user;
}
const sessionRequests = () => vi.mocked(apiFetch).mock.calls.map(([path]) => path).filter((path) => path.startsWith("/api/strategies/calendar"));
const sessionRows = async () => within(await screen.findByRole("list", { name: "NSE cash sessions" })).getAllByRole("listitem").map((li) => li.textContent);

it("shows seven verified NSE cash days from today in India, asked for only when chosen", async () => {
  await showSessions({ "2026-12-25": calendarOf(CHRISTMAS_WEEK) });
  const rows = await sessionRows();
  expect(rows).toHaveLength(7);
  expect(rows[0]).toMatch(/25 Dec.*Today.*No session · Holiday/);
  expect(rows[1]).toMatch(/26 Dec.*No session · Weekend/);
  expect(rows[2]).toMatch(/27 Dec.*18:00–19:00 Special session/); // a Sunday session is the calendar's word, not ours
  expect(rows[3]).toMatch(/28 Dec.*09:15–15:30 Regular/);
  expect(sessionRequests()).toEqual(["/api/strategies/calendar?exchange=NSE&segment=CM&from=2026-12-25&to=2026-12-31"]);
  expect(screen.getByText(/not live status.*not F&O, settlement or other exchanges/)).toBeTruthy();
  expect(screen.getByText(/Calendar imported .*22 Dec · Read today, 12:25\sam/)).toBeTruthy();
  expect(screen.queryByText(/checked/i)).toBeNull(); // a read is not a check against NSE
  expect(screen.queryByRole("button", { name: /only$/ })).toBeNull();
  expect(screen.queryByRole("button", { name: /Refresh|Retry/ })).toBeNull();
});

it("moves by week across the year end, and comes back from the cache", async () => {
  const user = await showSessions({ "2026-12-25": calendarOf(CHRISTMAS_WEEK), "2027-01-01": calendarOf(NEW_YEAR_WEEK) });
  await sessionRows();
  await user.click(screen.getByRole("button", { name: "Next week" }));
  await waitFor(async () => expect((await sessionRows())[0]).toMatch(/1 Jan.*09:15–15:30 Regular/));
  expect(screen.getByText("1 Jan 2027 to 7 Jan 2027")).toBeTruthy();
  expect((await sessionRows()).join()).not.toMatch(/Today/);
  await user.click(screen.getByRole("button", { name: "Today" }));
  expect((await sessionRows())[0]).toMatch(/25 Dec.*Today/);
  await user.click(screen.getByRole("button", { name: "Next week" }));
  await user.click(screen.getByRole("button", { name: "Previous week" }));
  expect(screen.getByText("25 Dec 2026 to 31 Dec 2026")).toBeTruthy();
  expect(sessionRequests()).toHaveLength(2);
});

it("shows no hours for a day that is missing, unverified or malformed", async () => {
  await showSessions({ "2026-12-25": calendarOf([
    closed("2026-12-25"),
    regular("2026-12-28"),
    regular("2026-12-29", { verified: false }),
    regular("2026-12-30", { closes_at: null }),
    regular("2026-12-31", { session_type: "HALF_DAY" }),
  ]) });
  const rows = await sessionRows();
  for (const i of [1, 2, 4, 5, 6]) expect(rows[i]).toMatch(/Not verified, no hours shown/);
  expect(rows.join().match(/\d{2}:\d{2}/g)).toEqual(["09:15", "15:30"]);
  expect(rows[1]).not.toMatch(/Weekend/);
});

it.each([
  ["another segment", calendarOf(CHRISTMAS_WEEK, { segment: "FO" })],
  ["another exchange", calendarOf(CHRISTMAS_WEEK, { exchange: "MCX" })],
  ["other dates", calendarOf(NEW_YEAR_WEEK)],
  ["a repeated day", calendarOf([...CHRISTMAS_WEEK, regular("2026-12-28")])],
])("refuses a reply for %s", async (_name, reply) => {
  await showSessions({ "2026-12-25": reply });
  expect(await screen.findByText(/did not match NSE cash sessions/)).toBeTruthy();
  expect(screen.queryByRole("list", { name: "NSE cash sessions" })).toBeNull();
  expect(screen.queryByText(/09:15/)).toBeNull();
});

it("asks again for a failed week only on Retry, even after leaving it", async () => {
  const weeks: Record<string, unknown> = { "2026-12-25": new Error("down"), "2027-01-01": calendarOf(NEW_YEAR_WEEK) };
  const user = await showSessions(weeks);
  expect(await screen.findByText(/could not be loaded, so no hours are shown/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Next week" }));
  await sessionRows();
  await user.click(screen.getByRole("button", { name: "Today" }));
  expect(screen.getByText(/could not be loaded/)).toBeTruthy();
  expect(sessionRequests()).toHaveLength(2);
  weeks["2026-12-25"] = calendarOf(CHRISTMAS_WEEK);
  await user.click(screen.getByRole("button", { name: "Retry" }));
  expect(await sessionRows()).toHaveLength(7);
  expect(sessionRequests()).toHaveLength(3);
});

it("offers the first day of a week that failed, and reads that one day only when asked", async () => {
  const user = await showSessions({ "2026-12-25": new Error("uncovered"), "2026-12-25 only": calendarOf([closed("2026-12-25")]) });
  const show = await screen.findByRole("button", { name: "Show 25 Dec 2026 only" });
  expect(screen.getByText(/may not cover all seven days/)).toBeTruthy();
  expect(sessionRequests()).toHaveLength(1);
  await user.click(show);
  const rows = await sessionRows();
  expect(rows).toHaveLength(1);
  expect(rows[0]).toMatch(/25 Dec.*Today.*No session · Holiday/);
  expect(screen.getByText(/could not be loaded/)).toBeTruthy(); // the week is still not known
  expect(sessionRequests().slice(1)).toEqual(["/api/strategies/calendar?exchange=NSE&segment=CM&from=2026-12-25&to=2026-12-25"]);
});

it.each([
  ["fails", new Error("uncovered"), /^25 Dec 2026 could not be read, so no hours are shown/],
  ["is for another day", calendarOf([regular("2026-12-28")]), /did not match NSE cash sessions for 25 Dec 2026/],
  ["is not verified", calendarOf([regular("2026-12-25", { verified: false })]), /Not verified, no hours shown/],
])("shows no hours when the single day %s", async (_name, reply, message) => {
  const user = await showSessions({ "2026-12-25": new Error("uncovered"), "2026-12-25 only": reply });
  await user.click(await screen.findByRole("button", { name: "Show 25 Dec 2026 only" }));
  expect(await screen.findByText(message)).toBeTruthy();
  expect(screen.queryByText(/09:15/)).toBeNull();
  expect(sessionRequests()).toHaveLength(2);
});

it("labels a copy from an earlier day, and keeps it when a refresh fails", async () => {
  const weeks: Record<string, unknown> = { "2026-12-25": calendarOf(CHRISTMAS_WEEK, { retrieved_at: "2026-12-24T05:00:00Z" }) };
  const user = await showSessions(weeks);
  expect(await screen.findByText("This copy was not read today.")).toBeTruthy();
  weeks["2026-12-25"] = new Error("down");
  await user.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByText(/Could not refresh. This is the earlier copy/)).toBeTruthy();
  expect(await sessionRows()).toHaveLength(7);
});
