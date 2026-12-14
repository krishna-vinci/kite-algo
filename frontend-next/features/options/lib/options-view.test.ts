import { describe, expect, it } from "vitest";

import { parseOptionsView, writeOptionsView } from "@/features/options/lib/options-view";

describe("options page URL state", () => {
  it("reads underlying, expiry, column set and window", () => {
    const view = parseOptionsView(new URLSearchParams("underlying=BANKNIFTY&expiry=2026-12-30&cols=oi&window=20"));
    expect(view).toEqual({ underlying: "BANKNIFTY", expiry: "2026-12-30", cols: "oi", window: 20, windowSet: true, builder: false });
  });

  it("falls back to defaults for anything missing or malformed", () => {
    expect(parseOptionsView(new URLSearchParams("expiry=soon&cols=zzz&window=-3"))).toEqual({ underlying: "NIFTY", expiry: null, cols: "basic", window: 10, windowSet: true, builder: false });
    expect(parseOptionsView(new URLSearchParams("")).windowSet).toBe(false);
  });

  it("keeps defaults out of the URL and leaves other parameters alone", () => {
    const base = new URLSearchParams("foo=1&underlying=BANKNIFTY&cols=oi");
    const next = writeOptionsView(base, { underlying: "NIFTY", expiry: null, cols: "basic", window: 10, windowSet: false, builder: false });
    expect(next.toString()).toBe("foo=1");
    const set = writeOptionsView(new URLSearchParams(), { underlying: "SENSEX", expiry: "2026-12-17", cols: "greeks", window: 15, windowSet: true, builder: true });
    expect(Object.fromEntries(set)).toEqual({ underlying: "SENSEX", expiry: "2026-12-17", cols: "greeks", window: "15", builder: "1" });
  });
});
