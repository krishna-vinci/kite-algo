import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { MarketContext } from "@/features/assistant/components/market-context";

const URL = "/api/assistant/market-context";
const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
const row = (kind: "event" | "bulletin", value: string, extra = {}) => ({
  kind, value, day: kind === "event" ? "2026-12-24" : "2026-12-23", label: kind === "event" ? "High · 24 Dec · Time unconfirmed" : "Published 23 Dec", url: "https://example.com/source", ...extra,
});
const card = (rows: object[], extra = {}) => ({
  title: "Market context", as_of: new Date().toISOString(), source: "Synthetic calendar, Zerodha", warnings: [], rows, ...extra,
});

function stub(...answers: (() => Promise<Response>)[]) {
  const f = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(() => (answers.length > 1 ? answers.shift()! : answers[0])());
  vi.stubGlobal("fetch", f);
  return f;
}
const toggle = () => screen.getByRole("button", { name: "India events and broker notices" });

async function open(rows: object[], props: { symbols?: string[] } = {}, extra = {}) {
  const f = stub(() => reply(card(rows, extra)));
  const user = userEvent.setup();
  render(<MarketContext {...props} />);
  await user.click(toggle());
  await screen.findByRole("button", { name: "Refresh events and notices" });
  return { f, user };
}
const group = (name: string) => within(screen.getByRole("region", { name }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/** Only the clock is faked, so clicks and replies still run. */
function at(iso: string) {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(iso));
}

describe("market context", () => {
  it("reads nothing until opened, then once, without parameters or a write", async () => {
    const f = stub(() => reply(card([row("event", "Policy decision"), row("bulletin", "Margin update", { url: "javascript:alert(1)" })])));
    const user = userEvent.setup();
    render(<MarketContext symbols={["INFY"]} />);
    expect(f).not.toHaveBeenCalled();
    await user.click(toggle());
    expect((await screen.findByRole("link", { name: "Policy decision" })).getAttribute("href")).toBe("https://example.com/source");
    expect(screen.getByText("Margin update")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Margin update" })).toBeNull(); // not a web link
    expect(screen.getByText(/Synthetic calendar, Zerodha · as of .* IST/)).toBeTruthy();
    await user.click(toggle());
    expect(screen.queryByText("Policy decision")).toBeNull();
    await user.click(toggle());
    expect(screen.getByText("Policy decision")).toBeTruthy();
    expect(f).toHaveBeenCalledTimes(1);
    expect(f.mock.calls[0]).toEqual([URL, { credentials: "same-origin" }]);
  });

  it("shows gaps even when there are no rows", async () => {
    await open([], {}, { as_of: null, warnings: ["The event calendar is unavailable."] });
    expect(screen.getByText(/update time unknown/)).toBeTruthy();
    expect(screen.getByText("The event calendar is unavailable.")).toBeTruthy();
    expect(group("India events").getByText(/some information is missing/)).toBeTruthy();
  });

  it("shows a few rows first and the rest on request", async () => {
    const { user } = await open(Array.from({ length: 5 }, (_, i) => row("bulletin", `Notice ${i + 1}`)));
    expect(group("Broker notices").getAllByRole("listitem")).toHaveLength(3);
    await user.click(screen.getByRole("button", { name: "Show all 5" }));
    expect(group("Broker notices").getAllByRole("listitem")).toHaveLength(5);
  });

  it("offers a retry after a failure or an incomplete reply", async () => {
    stub(() => reply({ detail: "Source unavailable" }, 503), () => reply({ title: "Market context" }), () => reply(card([row("event", "Policy decision")])));
    const user = userEvent.setup();
    render(<MarketContext />);
    await user.click(toggle());
    expect((await screen.findByRole("alert")).textContent).toMatch(/Could not load.*Source unavailable/);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/reply was incomplete/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Policy decision")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps the earlier copy, labelled, when a refresh fails", async () => {
    stub(() => reply(card([row("event", "Policy decision")], { as_of: "2020-01-01T05:00:00Z" })), () => reply({}, 500));
    const user = userEvent.setup();
    render(<MarketContext />);
    await user.click(toggle());
    expect(await screen.findByText(/from another day/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Refresh events and notices" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/earlier copy/);
    expect(screen.getByText("Policy decision")).toBeTruthy();
  });

  it("tells the age again on reopening, without a new request", async () => {
    at("2026-12-24T05:10:00Z");
    const { f, user } = await open([row("event", "Policy decision")], {}, { as_of: "2026-12-24T05:00:00Z" });
    expect(screen.getByText(/as of .* IST · 10 min old at 10:40\sam/)).toBeTruthy();
    await user.click(toggle());
    vi.setSystemTime(new Date("2026-12-24T08:15:00Z"));
    await user.click(toggle());
    expect(screen.getByText(/3 hr 15 min old at 1:45\spm/)).toBeTruthy();
    expect(screen.queryByText(/another day/)).toBeNull();
    expect(f).toHaveBeenCalledTimes(1);
  });

  it("does not promise newer data when the copy just read is already old", async () => {
    at("2026-12-24T05:00:00Z");
    const { user } = await open([row("event", "Policy decision")], {}, { as_of: "2026-12-22T05:00:00Z" });
    expect(screen.getByText("Even the latest copy is from another day.")).toBeTruthy();
    expect(screen.getByText(/2 days old at/)).toBeTruthy();
    await user.click(toggle());
    vi.setSystemTime(new Date("2026-12-24T06:00:00Z"));
    await user.click(toggle());
    expect(screen.getByText("This copy is from another day. Refresh to check for a newer one.")).toBeTruthy();
  });

  it("warns about yesterday's copy even when its source time is unknown", async () => {
    at("2026-12-24T05:00:00Z");
    const { user } = await open([row("event", "Policy decision")], {}, { as_of: null });
    expect(screen.queryByText(/another day/)).toBeNull();
    await user.click(toggle());
    vi.setSystemTime(new Date("2026-12-24T19:00:00Z")); // 25 Dec in India
    await user.click(toggle());
    expect(screen.getByText(/update time unknown/)).toBeTruthy();
    expect(screen.getByText(/This copy is from another day/)).toBeTruthy();
    expect(screen.getByText("High · 24 Dec (yesterday) · Time unconfirmed")).toBeTruthy();
  });

  it("does not give an age when the source is ahead of this clock", async () => {
    at("2026-12-24T05:00:00Z");
    await open([], {}, { as_of: "2026-12-24T06:00:00Z" });
    expect(screen.getByText(/age unknown, clocks differ/)).toBeTruthy();
  });

  it("adds the Indian relative day to the exact date, and leaves a label with another date alone", async () => {
    at("2026-12-23T19:00:00Z"); // 24 Dec in India
    await open([row("event", "Policy decision"), row("bulletin", "Margin update"), row("bulletin", "Odd date", { day: "2026-12-03" })]);
    expect(screen.getByText("High · 24 Dec (today) · Time unconfirmed")).toBeTruthy();
    expect(screen.getByText("Published 23 Dec (yesterday)")).toBeTruthy();
    expect(screen.getByText("Published 23 Dec")).toBeTruthy();
    expect(screen.getByText(/publish date, not when a change takes effect/)).toBeTruthy();
  });
});

describe("beside a strategy", () => {
  const MATCHES = "Symbol matches";

  it("puts whole-word matches first and keeps the rest apart", async () => {
    await open([row("event", "Policy decision"), row("bulletin", "Infy ex-date"), row("bulletin", "INFYBEES launch")], { symbols: ["infy", "INFY"] });
    expect(group(MATCHES).getAllByRole("listitem")).toHaveLength(1);
    expect(group(MATCHES).getByText("Infy ex-date")).toBeTruthy();
    expect(group("Other notices").getByText("INFYBEES launch")).toBeTruthy();
    expect(group("Other notices").queryByText("Infy ex-date")).toBeNull();
    expect(group("India events").getByText("Policy decision")).toBeTruthy();
    expect(screen.getByText(/not what was known at an earlier decision/)).toBeTruthy();
  });

  it("says which symbols each title names, and keeps a long list short", async () => {
    await open(
      [row("bulletin", "INFY and TCS results"), row("bulletin", "WIPRO, ITC, SBIN, INFY, TCS in ban list"), row("bulletin", "INFYBEES launch")],
      { symbols: ["INFY", "TCS", "WIPRO", "ITC", "SBIN"] },
    );
    const [first, second, ...others] = group(MATCHES).getAllByRole("listitem");
    expect(others).toHaveLength(0);
    expect(within(first).getByText(/names/).textContent).toBe(" · names INFY, TCS");
    expect(within(second).getByText(/names/).textContent).toBe(" · names INFY, TCS, WIPRO +2 more");
    expect(group("Other notices").queryByText(/names/)).toBeNull();
  });

  it("keeps unavailable notices apart from no match", async () => {
    await open([row("event", "Policy decision")], { symbols: ["INFY"] }, { warnings: ["Broker notices are unavailable."] });
    expect(group(MATCHES).getByText(/Could not check/)).toBeTruthy();
    expect(screen.queryByText(/No title names/)).toBeNull();
    expect(group("Other notices").getByText(/some information is missing/)).toBeTruthy();
  });

  it("qualifies no match when only part of the information arrived", async () => {
    await open([row("bulletin", "Margin update")], { symbols: ["INFY"] }, { warnings: ["Some notices are missing."] });
    expect(group(MATCHES).getByText("No title names INFY, but some information is missing.")).toBeTruthy();
  });

  it("does not doubt the notices when only the India calendar failed", async () => {
    await open([row("bulletin", "Margin update")], { symbols: ["INFY"] }, { warnings: ["India calendar unavailable."] });
    expect(group(MATCHES).getByText("No title names INFY.")).toBeTruthy();
    expect(group("India events").getByText("None shown; some information is missing.")).toBeTruthy();
    expect(screen.getByText("India calendar unavailable.")).toBeTruthy();
  });

  it("does not doubt the India events when only the bulletins failed", async () => {
    await open([], { symbols: ["INFY"] }, { warnings: ["Broker bulletins unavailable."] });
    expect(group("India events").getByText("None listed.")).toBeTruthy();
    expect(group(MATCHES).getByText(/Could not check/)).toBeTruthy();
    expect(group("Other notices").getByText(/some information is missing/)).toBeTruthy();
  });

  it("calls a stale list out of date, not missing", async () => {
    const warnings = ["Broker bulletins stale. Last retrieved 23 Dec 09:00 IST."];
    await open([row("bulletin", "Margin update")], { symbols: ["INFY"] }, { warnings });
    expect(group(MATCHES).getByText("No title names INFY in this out-of-date copy.")).toBeTruthy();
    expect(group("India events").getByText("None listed.")).toBeTruthy();
    expect(screen.queryByText(/some information is missing/)).toBeNull();
    expect(screen.getByText(warnings[0])).toBeTruthy();
  });

  it("counts an unnamed warning against both lists, even beside a named one", async () => {
    await open([], { symbols: ["INFY"] }, { warnings: ["Broker bulletins stale. Last retrieved 23 Dec 09:00 IST.", "A source did not answer."] });
    expect(group("India events").getByText(/some information is missing/)).toBeTruthy();
    expect(group("Other notices").getByText(/some information is missing/)).toBeTruthy();
    expect(group(MATCHES).getByText(/Could not check/)).toBeTruthy();
  });

  it.each([
    ["M&M", "M&M bonus issue", true],
    ["M&M", "M&MFIN results", false],
    ["BAJAJ-AUTO", "Bajaj-Auto: record date", true],
    ["ACE", "ACE split", true],
    ["ACE", "How to ace expiry day", false],
  ])("for %s, reads “%s” as a match: %s", async (symbol, title, match) => {
    await open([row("bulletin", title)], { symbols: [symbol] });
    expect(Boolean(group(MATCHES).queryByText(title))).toBe(match);
    if (!match) expect(group(MATCHES).getByText(`No title names ${symbol}.`)).toBeTruthy();
  });

  it("does not match a symbol that is also a market name, and says so", async () => {
    await open([row("bulletin", "BSE and LT session timings")], { symbols: ["BSE", "LT"] });
    expect(screen.queryByRole("region", { name: MATCHES })).toBeNull();
    expect(screen.getByText(/too short or too common: BSE, LT\./)).toBeTruthy();
    expect(group("Broker notices").getByText("BSE and LT session timings")).toBeTruthy();
  });

  it("does not infer the underlying from a derivative code", async () => {
    await open([row("bulletin", "NIFTY expiry")], { symbols: ["NIFTY26DEC24500CE", "INFY26DECFUT"] });
    expect(screen.queryByRole("region", { name: MATCHES })).toBeNull();
    expect(screen.getByText(/Option and futures codes are excluded/)).toBeTruthy();
    expect(group("Broker notices").getByText("NIFTY expiry")).toBeTruthy();
  });

  it("says there is nothing to match when no symbols are given", async () => {
    await open([row("event", "Policy decision")], { symbols: [" "] });
    expect(screen.getByText(/no symbols to match/)).toBeTruthy();
    expect(screen.queryByText(/No title names/)).toBeNull();
  });
});
