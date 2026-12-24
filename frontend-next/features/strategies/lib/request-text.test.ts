import { describe, expect, it } from "vitest";

import type { ExecutionRequestRow } from "@/lib/hosted-strategies/types";

import { refusalCode, refusalSentence, requestOutcome } from "./request-text";

describe("refusal text", () => {
  it("says what happened and what to do, without the code", () => {
    const sentence = refusalSentence("ALLOCATION_EXCEEDED");
    expect(sentence).toMatch(/more money than you gave this strategy/);
    expect(sentence).toMatch(/Raise its money/);
    expect(sentence).not.toContain("ALLOCATION_EXCEEDED");
  });

  it("never shows a code it does not know as the headline", () => {
    expect(refusalSentence("SOMETHING_BRAND_NEW")).toMatch(/Check Kite/);
    expect(refusalSentence("SOMETHING_BRAND_NEW")).not.toContain("SOMETHING_BRAND_NEW");
    expect(refusalSentence("NEW_FEED_UNAVAILABLE")).toMatch(/Try again/);
    expect(refusalSentence(null)).toBe("No reason was recorded.");
  });

  it("keeps the code available for a Details disclosure", () => {
    expect(refusalCode(" ALLOCATION_EXCEEDED ")).toBe("ALLOCATION_EXCEEDED");
    expect(refusalCode(undefined)).toBe("");
  });

  it("explains a refused request in the outcome", () => {
    const request = { status: "refused", refusal_code: "MARKET_CLOSED", refusal_detail: {} } as unknown as ExecutionRequestRow;
    const outcome = requestOutcome(request, []);
    expect(outcome.label).toBe("Not placed");
    expect(outcome.detail).toMatch(/market was closed/);
  });
});
