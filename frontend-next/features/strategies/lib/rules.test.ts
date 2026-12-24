import { describe, expect, it } from "vitest";

import { barTone, levelText, liveValueText, ruleFill, ruleKind, ruleTag } from "@/features/strategies/lib/rules";
import { lowerRule } from "@/tests/strategy-v2";

const target = { ...lowerRule, rule: "profit_target", label: "Profit target", level: 1175, live_value: 208, distance: 967, distance_text: "₹967 to go", unit: "inr" };
const time = { ...lowerRule, rule: "time_exit", label: "Time exit", level: "12:30", live_value: "11:31", distance: 59, distance_text: "59 min left", unit: "time" };
const trailing = { ...lowerRule, rule: "trailing_stop", label: "Trailing stop", level: null, live_value: 208, distance: 783, distance_text: "Not armed, arms at ₹991", unit: "inr", activation: 991, giveback: 30, best: 208, armed: false };

describe("exit rule drawing", () => {
  it("tells boundaries, targets and time exits apart", () => {
    expect(ruleKind(lowerRule)).toBe("danger");
    expect(ruleKind(target)).toBe("good");
    expect(ruleKind(trailing)).toBe("good");
    expect(ruleKind(time)).toBe("time");
  });

  it("fills as a rule gets closer to firing", () => {
    expect(ruleFill(target)).toBeCloseTo(17.7, 0);
    expect(ruleFill({ ...target, distance: 0 })).toBe(100);
    expect(ruleFill({ ...target, distance: -5 })).toBe(100);
    expect(ruleFill({ ...target, distance: null })).toBe(0);
    expect(ruleFill(lowerRule)).toBeGreaterThan(55);
    expect(ruleFill({ ...lowerRule, distance: 500 })).toBe(0);
    expect(ruleFill(time)).toBeCloseTo(84, 0);
  });

  it("fills a trailing stop towards the profit that arms it, then towards the give-back", () => {
    expect(ruleFill(trailing)).toBeCloseTo((208 / 991) * 100, 3);
    expect(ruleFill({ ...trailing, armed: true, best: 1000, live_value: 985, giveback: 30 })).toBeCloseTo(50, 3);
  });

  it("colours a boundary by how close it is, and leaves targets green", () => {
    expect(barTone(lowerRule)).toBe("warn");
    expect(barTone({ ...lowerRule, distance: 10 })).toBe("red");
    expect(barTone({ ...lowerRule, distance: 120 })).toBe("blue");
    expect(barTone(target)).toBe("good");
  });

  it("writes the level, the live value and a tag", () => {
    expect(levelText(lowerRule)).toBe("Level 25,733");
    expect(levelText(trailing)).toBe("starts at ₹991, gives back ₹30");
    expect(liveValueText(lowerRule)).toBe("index 25,778");
    expect(liveValueText(target)).toBe("now ₹208");
    expect(liveValueText(time)).toBe("now 11:31");
    expect(ruleTag(trailing)).toBe("Not armed");
    expect(ruleTag({ ...lowerRule, distance: -3 })).toBe("Crossed");
    expect(ruleTag(lowerRule)).toBeNull();
  });
});
