import { describe, expect, it } from "vitest";

import capabilities from "@/features/alerts/lib/scan-capabilities.fixture.json";
import {
  READY_MADE, RULE_TEMPLATES, applyReadyMade, documentToScan, emptyScan, makeRule, offeredTemplates, ruleIssue, ruleText, scanIssues,
  scanToDocument, type ScanDraft,
} from "@/features/alerts/lib/scan";
import { resultRows, resultsCsv } from "@/features/alerts/lib/scan-results";
import type { AlertsCapabilities } from "@/features/alerts/types";

const server = capabilities as unknown as AlertsCapabilities;
const { features } = server;
const without = (draft: ScanDraft) => JSON.parse(JSON.stringify(draft, (key, value) => (key === "id" ? undefined : value)));
const draftWith = (over: Partial<ScanDraft>): ScanDraft => ({
  ...emptyScan(), name: "Scan", universe: { union: [{ kind: "index", name: "Nifty500" }], exclude: [], deduplicate: true }, ...over,
});

describe("scan rules", () => {
  it("offers only what the server computes, each ready to use", () => {
    expect(offeredTemplates(server)).toHaveLength(RULE_TEMPLATES.length);
    for (const { seed, title } of RULE_TEMPLATES) {
      const rule = makeRule(seed, features);
      expect(ruleIssue(rule, features), title).toBeNull();
      expect(ruleText(rule, features), title).not.toMatch(/undefined|NaN|\{|_/);
    }
  });

  it("offers every listed calculation somewhere", () => {
    const used = new Set(RULE_TEMPLATES.flatMap(({ seed }) => [seed.left, seed.right]).flatMap((side) => (Array.isArray(side) ? [side[0]] : [])));
    const missing = Object.keys(features).filter((name) => features[name].listed !== false && !used.has(name));
    // Reached through "Compare any two values", where they read better than as rules of their own.
    expect(missing.sort()).toEqual(["atr", "minus_di", "plus_di", "volume_sma", "wma"]);
  });

  it.each([
    ["Breaks the high of earlier days", "Closing price crosses above previous 20-day high"],
    ["Two averages cross", "EMA 9 crosses above EMA 18"],
    ["Supertrend direction", "Supertrend 10/3 points up"],
    ["Average money traded", "20-day average turnover is at least ₹10,00,00,000"],
    ["Market cap", "Market cap is at least ₹5,000 crore"],
  ])("reads %s as a sentence", (title, sentence) => {
    expect(ruleText(makeRule(RULE_TEMPLATES.find((item) => item.title === title)!.seed, features), features)).toBe(sentence);
  });

  it("opens every ready-made scan exactly as it was saved", () => {
    for (const ready of READY_MADE) {
      const draft = applyReadyMade(draftWith({ name: "" }), ready, features);
      expect(scanIssues(draft, features), ready.title).toEqual([]);
      const reopened = documentToScan(scanToDocument(draft));
      expect(reopened.ok && without(reopened.draft), ready.title).toEqual(without(draft));
    }
  });

  it("keeps groups, spans, candle sizes, multipliers and messages through a save", () => {
    const seed = RULE_TEMPLATES[0].seed;
    const rule = makeRule({ left: "close", op: "gt", right: ["sma", { period: 10, candles: "week" }], times: 1.05, span: { kind: "every", bars: 3 } }, features);
    const draft = draftWith({
      must: [rule], some: [makeRule(seed, features), makeRule(seed, features)], atLeast: 2, none: [makeRule(seed, features)],
      schedule: { every: "1d", at: "session_close" }, messages: [{ id: "a", trigger: "top_n", channels: ["x"], top_n: 5 }],
    });
    expect(ruleText(rule, features)).toBe("Closing price is above 1.05 × weekly SMA 10 for 3 days in a row");
    const reopened = documentToScan(scanToDocument(draft));
    expect(reopened.ok && without(reopened.draft)).toEqual(without(draft));
  });

  it("reads the form the server stores", () => {
    const value = (kind: string, over: object) => ({ kind, name: null, value: null, params: {}, source: null, offset: null, ...over });
    const reopened = documentToScan({
      name: "Stored", session: "nse_equity", instruments: [{ symbol: "INFY", exchange: "NSE" }],
      stages: [{
        id: "s", type: "filter", timeframe: "day", input: null, conditions: [], not_conditions: [], any_at_least: 1,
        any_conditions: [{ left: value("field", { name: "close" }), op: "gt", within_bars: 4,
          right: value("indicator", { params: { multiply: [{ indicator: "sma", period: 20 }, 1.02] } }) }],
      }],
      screener: { rank: { by: value("indicator", { name: "rsi", params: { period: 14 } }), direction: "desc" }, top_n: 5 },
    });
    expect(reopened.ok && ruleText(reopened.draft.some[0], features)).toBe("Closing price is above 1.02 × SMA 20 within the last 4 days");
    expect(reopened.ok && [reopened.draft.instruments, reopened.draft.schedule, reopened.draft.topN]).toEqual([["NSE:INFY"], null, 5]);
  });

  it.each([
    [{ stages: [{ conditions: [], sequence: { steps: [] } }] }, "time patterns"],
    [{ stages: [{ conditions: [] }, { conditions: [] }] }, "more than one step"],
    [{ stages: [{ conditions: [{ left: { field: "close" }, op: "gt", right: 1, hysteresis: { release: 2 } }] }] }, "does not show"],
    [{ stages: [{ conditions: [{ left: { indicator: "add", params: { add: [1, 2] } }, op: "gt", right: 1 }] }] }, "formula"],
    [{ stages: [{ conditions: [], timeframe: "5minute" }] }, "daily candles"],
  ])("refuses what it cannot show instead of dropping it", (part, reason) => {
    const result = documentToScan({ name: "x", screener: {}, ...part });
    expect(result.ok ? "" : result.reason).toContain(reason);
  });

  it("asks for what is missing", () => {
    const blank = makeRule({ left: "close", op: "gt", right: Number.NaN }, features);
    expect(scanIssues(emptyScan(), features)).toEqual(["Add at least one rule a stock must meet."]);
    expect(scanIssues(draftWith({ must: [blank] }), features)).toEqual(["Finish the marked rule."]);
    expect(ruleIssue(makeRule({ left: ["rsi", { period: 1 }], op: "gt", right: 5 }, features), features)).toBe("Use 2 to 500 for days.");
  });
});

describe("scan results", () => {
  const member = (key: string, values: object) => ({ instrument_key: key, passed: true, exclusion_reason: null, rank: 1, score: 1, values: values as Record<string, unknown> });

  it("makes one column for each value and none for a yes-or-no shape", () => {
    const { rows, columns } = resultRows([member("NSE:A", { close: 10, change_pct: 1, checks: [
      { rule: "volume", name: "Volume", met: true, value: 2.5, shown: "2.5×" }, { rule: "doji candle", name: "Doji", met: true, value: 1, shown: null },
      { rule: "close is above 5", name: "Close", met: true, value: 10, shown: "10" },
    ] })]);
    expect(columns).toEqual(["Volume"]);
    expect(rows[0].shown).toEqual({ Volume: "2.5×" });
  });

  it("writes a CSV a spreadsheet cannot run", () => {
    const { rows, columns } = resultRows([member("=CMD()", { close: -5, checks: [{ rule: 'a, "b"', name: "X", met: true, value: 1 }] })]);
    const line = resultsCsv(rows, columns).split("\r\n")[1];
    expect(line).toMatch(/^'=CMD\(\),-5,/);
    expect(line).toContain('"a, ""b"""');
  });
});
