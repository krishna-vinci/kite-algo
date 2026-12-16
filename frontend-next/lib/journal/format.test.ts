import { describe, expect, it } from "vitest";

import { closedBy, duration, exitReasonLabel, percentOf, ratio } from "@/lib/journal/format";

describe("journal numbers", () => {
  it("shows the win rate, a fraction from the API, as a percentage", () => {
    expect(percentOf(0.6)).toBe("60.0%");
    expect(percentOf(0.6667)).toBe("66.7%");
    expect(percentOf(1)).toBe("100.0%");
    expect(percentOf(0)).toBe("0.0%");
    expect(percentOf(0.6, 0)).toBe("60%");
    expect(percentOf("0.64")).toBe("64.0%");
    expect(percentOf(null)).toBe("–");
    expect(percentOf(undefined)).toBe("–");
  });

  it("writes holding times the way a person says them", () => {
    expect(duration(30)).toBe("30 s");
    expect(duration(2520)).toBe("42 min");
    expect(duration(3900)).toBe("1 h 5 min");
    expect(duration(7200)).toBe("2 h");
    expect(duration(172_800)).toBe("2 days");
    expect(duration(null)).toBe("–");
  });

  it("puts exit reasons in plain words", () => {
    expect(exitReasonLabel("trailing")).toBe("Trailing stop");
    expect(exitReasonLabel("cap")).toBe("Max loss cap");
    expect(exitReasonLabel("something_new")).toBe("Something new");
    expect(closedBy("target")).toBe("Closed by target");
    expect(closedBy("owner")).toBe("Closed by you (Exit now)");
    expect(closedBy(null)).toBe("Closed");
    expect(ratio(2.1)).toBe("2.10");
    expect(ratio(null)).toBe("–");
  });
});
