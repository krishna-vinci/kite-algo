/**
 * One scan as the form holds it: rules, ranking, schedule and messages.
 *
 * The rule vocabulary (titles, settings, limits, units) comes from the server's
 * capabilities. A stored scan the form cannot show in full is refused with a
 * reason, never opened and trimmed on save.
 */

import { emptyUniverseDraft, instrumentKeyFromDocument, refsFromDocument, universeDraftIssues, universeRefToDocument, type UniverseDraft } from "@/features/alerts/lib/authoring";
import type { AlertsCapabilities, FeatureCapability } from "@/features/alerts/types";

export type Features = AlertsCapabilities["features"];
export type Value =
  | { kind: "number"; value: number }
  | { kind: "field"; name: string }
  | { kind: "feature"; name: string; params: Record<string, number | string> };

/** Today only, on any of the last N days, or on each of the last N days. */
export type Span = { kind: "now" | "within" | "every"; bars: number };

export type ScanRule = { id: number; left: Value; op: string; right: Value; /** The right side multiplied by this. */ times: number | null; span: Span };

/** Where a rule reads its numbers: daily candles, candles within the day, or option samples. */
export type Place = "day" | "inside" | "option";
export type CandleSize = "60minute" | "15minute" | "5minute";
export const OPTIONS_LIST = "NIFTY options near the money";

export type ScanDraft = {
  name: string;
  session: string;
  instruments: string[];
  universe: UniverseDraft;
  /** Every one of these must hold. */
  must: ScanRule[];
  /** At least `atLeast` of these must hold. */
  some: ScanRule[];
  atLeast: number;
  /** None of these may hold. */
  none: ScanRule[];
  /** Checked on smaller candles, for the stocks that met the daily rules. All must hold. */
  inside: { size: CandleSize; rules: ScanRule[] };
  /** Counts today as an unfinished candle, at its price so far. */
  live: boolean;
  rank: { by: Value; direction: "asc" | "desc" };
  topN: number;
  /** Null runs only when asked. */
  schedule: { every: string; at: string } | null;
  /** Stored messages, kept whole; the form edits joins and leaves only. */
  messages: Array<Record<string, unknown>>;
};

let nextId = 1;
const NOW: Span = { kind: "now", bars: 3 };

// -- values -----------------------------------------------------------------

export const FIELD_LABELS: Record<string, string> = {
  close: "Closing price", open: "Opening price", high: "Day's high", low: "Day's low", volume: "Volume",
  change_pct: "Change that day", weekly_change_pct: "Change over 5 days", turnover: "Money traded that day",
  "fundamentals.pe_ratio": "PE ratio", "fundamentals.market_cap": "Market cap",
  "fundamentals.latest_roce_pct": "ROCE", "fundamentals.latest_roe_pct": "ROE",
  "fundamentals.dividend_yield_pct": "Dividend yield",
  "fundamentals.quarterly_revenue_yoy_pct": "Quarterly sales growth",
  "fundamentals.quarterly_profit_yoy_pct": "Quarterly profit growth",
  "fundamentals.promoter_holding_pct": "Promoter holding",
  "fundamentals.promoter_holding_change_1y_pct": "Change in promoter holding, 1 year",
  "fundamentals.fii_holding_change_1y_pct": "Change in FII holding, 1 year",
  "fundamentals.fii_holding_pct": "FII holding", "fundamentals.dii_holding_pct": "DII holding",
  "fundamentals.dii_holding_change_1y_pct": "Change in DII holding, 1 year",
  "fundamentals.debt_to_equity": "Debt to equity",
  "event.days_to_results": "Days to the results", "event.days_to_dividend": "Days to the dividend date",
  "event.days_to_split_or_bonus": "Days to the split or bonus",
  "option.premium": "Premium", "option.premium_change_pct": "Premium change today",
  "option.oi": "Open interest", "option.oi_change_pct": "Open interest change today",
  "option.iv": "Implied volatility", "option.iv_change": "Implied volatility change today",
  "option.from_spot_pct": "Strike's distance from spot", "option.spread_pct": "Gap between bid and ask",
  "option.pcr": "Put-call ratio near the money", "option.atm_iv": "At-the-money volatility",
  "option.straddle_pct": "At-the-money straddle, % of spot", "option.iv_rank": "IV rank",
};
/** The same fields when one candle is not a whole day. */
const INSIDE_LABELS: Record<string, string> = { high: "Candle's high", low: "Candle's low" };
export const fieldLabel = (name: string, place: Place = "day") =>
  (place === "inside" ? INSIDE_LABELS[name] : undefined) ?? FIELD_LABELS[name] ?? name.replaceAll("_", " ");
const FIELD_UNITS: Record<string, string> = {
  close: "price", open: "price", high: "price", low: "price", volume: "shares", turnover: "rupees",
  "fundamentals.market_cap": "crore", "fundamentals.pe_ratio": "", "fundamentals.debt_to_equity": "times",
  "option.premium": "price", "option.oi": "", "option.iv_change": "points", "option.pcr": "",
  "event.days_to_results": "days", "event.days_to_dividend": "days", "event.days_to_split_or_bonus": "days",
};
export const PRICE_FIELDS = ["close", "open", "high", "low", "volume", "change_pct", "weekly_change_pct", "turnover"];

/** Which values each place has. */
export function fieldsFor(place: Place, capabilities: AlertsCapabilities): string[] {
  if (place === "option") return Object.keys(capabilities.option_fields ?? {});
  const names = place === "inside" ? ["close", "open", "high", "low", "volume"] : PRICE_FIELDS;
  return names.filter((name) => capabilities.fields.includes(name));
}
export function featuresFor(place: Place, features: Features): string[] {
  if (place === "option") return [];
  return Object.keys(features).filter((name) => {
    const spec = features[name];
    if (place === "inside") return !spec.scan_only && !spec.daily_only && (spec.listed !== false || name === "vwap_session");
    return spec.listed !== false && !spec.intraday_only;
  });
}

export const isOptionScan = (draft: ScanDraft) =>
  !draft.instruments.length && draft.universe.union.some((ref) => ref.kind === "index" && ref.name === OPTIONS_LIST);

const usesField = (rule: ScanRule, prefix: string) =>
  [rule.left, rule.right].some((value) => value.kind === "field" && value.name.startsWith(prefix));

export const usesCompanyResults = (rule: ScanRule) =>
  usesField(rule, "fundamentals.");

/** Announced dates are only known ahead, so they cannot be tested on the past. */
export const usesCompanyDates = (rule: ScanRule) => usesField(rule, "event.");

/** The words for each shape a rule can take, or null when the rule is a number. */
export function statesOf(value: Value, features: Features): Record<string, string> | null {
  if (value.kind !== "feature") return null;
  const feature = features[value.name];
  const states = value.params.output ? feature?.output_states?.[String(value.params.output)] : feature?.states;
  return states && Object.keys(states).length ? states : null;
}

export function unitOf(value: Value, features: Features): string {
  if (value.kind === "number") return "";
  if (value.kind === "field") return FIELD_UNITS[value.name] ?? "percent";
  return features[value.name]?.unit ?? "";
}

export function affixes(unit: string): { prefix?: string; suffix?: string } {
  if (unit === "percent") return { suffix: "%" };
  if (unit === "times") return { suffix: "×" };
  if (unit === "price" || unit === "rupees") return { prefix: "₹" };
  if (unit === "crore") return { prefix: "₹", suffix: "crore" };
  if (unit === "days") return { suffix: "days" };
  return {};
}

/** A feature with every setting filled, so what is shown is what is saved. */
export function feature(name: string, features: Features, params: Record<string, number | string> = {}): Value {
  const spec = features[name];
  const filled: Record<string, number | string> = {};
  for (const key of Object.keys(spec?.params ?? {})) {
    const fallback = spec?.defaults?.[key] ?? (key === "period" ? 20 : undefined);
    if (fallback !== undefined) filled[key] = fallback;
  }
  return { kind: "feature", name, params: { ...filled, ...params } };
}

const CANDLE = { week: ["week", "weekly"], month: ["month", "monthly"] } as const;

/** "20-day high", "weekly RSI 14": the server's own wording template, filled in. */
export function valueText(value: Value, features: Features, template?: string, place: Place = "day"): string {
  if (value.kind === "number") return Number.isFinite(value.value) ? value.value.toLocaleString("en-IN", { maximumFractionDigits: 4 }) : "…";
  if (value.kind === "field") return fieldLabel(value.name, place);
  const spec = features[value.name];
  const { params } = value;
  const candle = CANDLE[params.candles as "week"] ?? null;
  const word = candle?.[0] ?? (place === "inside" ? "candle" : "day");
  const count = (raw: unknown) => `${raw} ${word}${raw === 1 ? "" : "s"}`;
  const pattern = template ?? spec?.label ?? value.name;
  const text = pattern.replace(/\{(\w+)\}/g, (_match, key: string) =>
    key === "n" ? String(params.period) : key === "size" ? `${params.period}-${word}`
      : key === "period" || key === "over" ? count(params[key]) : String(params[key] ?? ""));
  const output = !template && params.output ? ` ${spec?.output_labels?.[String(params.output)] ?? params.output}` : "";
  const named = candle && !/\{(size|period)\}/.test(pattern) ? `${candle[1]} ${text}` : text;
  return named + output;
}

export const OPERATORS: Record<string, string> = {
  gt: "is above", gte: "is at least", lt: "is below", lte: "is at most",
  crosses_above: "crosses above", crosses_below: "crosses below",
};

export const SPAN_WORD: Record<Place, string> = { day: "days", inside: "candles", option: "samples" };

export function ruleText(rule: ScanRule, features: Features, place: Place = "day"): string {
  const states = statesOf(rule.left, features);
  let text: string;
  if (states && rule.right.kind === "number") {
    text = valueText(rule.left, features, states[String(rule.right.value)], place);
  } else {
    const { prefix = "", suffix = "" } = rule.right.kind === "number" ? affixes(unitOf(rule.left, features)) : {};
    const right = `${prefix}${valueText(rule.right, features, undefined, place)}${suffix && suffix.length > 1 ? ` ${suffix}` : suffix}`;
    text = `${valueText(rule.left, features, undefined, place)} ${OPERATORS[rule.op] ?? rule.op} ${rule.times == null ? "" : `${rule.times} × `}${right}`;
  }
  if (rule.span.kind === "within") text += ` within the last ${rule.span.bars} ${SPAN_WORD[place]}`;
  if (rule.span.kind === "every") text += ` for ${rule.span.bars} ${SPAN_WORD[place]} in a row`;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// -- making rules -----------------------------------------------------------

type Side = number | string | [name: string, params?: Record<string, number | string>];
type RuleSeed = { left: Side; op: string; right: Side; times?: number; span?: Span };

function side(raw: Side, features: Features): Value {
  if (typeof raw === "number") return { kind: "number", value: raw };
  if (typeof raw === "string") return { kind: "field", name: raw };
  return feature(raw[0], features, raw[1]);
}

export function makeRule(seed: RuleSeed, features: Features): ScanRule {
  return {
    id: nextId++, left: side(seed.left, features), op: seed.op, right: side(seed.right, features),
    times: seed.times ?? null, span: seed.span ?? NOW,
  };
}

const rule = (left: Side, op: string, right: Side, extra: Partial<RuleSeed> = {}): RuleSeed => ({ left, op, right, ...extra });

/** What "Add a rule" offers, in the groups a trader thinks in. Each starts filled in. */
export const RULE_TEMPLATES: ReadonlyArray<{ group: string; title: string; seed: RuleSeed }> = [
  { group: "Price", title: "Change that day", seed: rule("change_pct", "gte", 2) },
  { group: "Price", title: "Return over a period", seed: rule(["change_over", { period: 21 }], "gte", 10) },
  { group: "Price", title: "Gap at the open", seed: rule(["gap"], "gte", 1) },
  { group: "Price", title: "Near the 52-week high", seed: rule(["below_high", { period: 252 }], "lte", 5) },
  { group: "Price", title: "Above the 52-week low", seed: rule(["above_low", { period: 252 }], "gte", 30) },
  { group: "Price", title: "Price level", seed: rule("close", "gte", 100) },
  { group: "Breakout", title: "Breaks the high of earlier days", seed: rule("close", "crosses_above", ["highest", { period: 20 }]) },
  { group: "Breakout", title: "Breaks the low of earlier days", seed: rule("close", "crosses_below", ["lowest", { period: 20 }]) },
  { group: "Breakout", title: "Closes above the previous day's high", seed: rule("close", "gt", ["highest", { period: 1 }]) },
  { group: "Breakout", title: "Breaks last week's high", seed: rule("close", "crosses_above", ["week_high"]) },
  { group: "Breakout", title: "Breaks last week's low", seed: rule("close", "crosses_below", ["week_low"]) },
  { group: "Trend", title: "Price above an average", seed: rule("close", "gt", ["sma", { period: 200 }]) },
  { group: "Trend", title: "Two averages cross", seed: rule(["ema", { period: 9 }], "crosses_above", ["ema", { period: 18 }]) },
  { group: "Trend", title: "One average above another", seed: rule(["ema", { period: 20 }], "gt", ["ema", { period: 50 }]) },
  { group: "Trend", title: "Average is rising", seed: rule(["average_slope", { period: 50, over: 10 }], "gt", 0) },
  { group: "Trend", title: "Strong trend (ADX)", seed: rule(["adx"], "gte", 25) },
  { group: "Trend", title: "MACD crosses its signal", seed: rule(["macd", { output: "macd" }], "crosses_above", ["macd", { output: "signal" }]) },
  { group: "Trend", title: "Supertrend direction", seed: rule(["supertrend", { output: "direction" }], "gte", 1) },
  { group: "Trend", title: "Higher highs or lower lows", seed: rule(["structure"], "gte", 1) },
  { group: "Momentum", title: "RSI level", seed: rule(["rsi"], "gte", 60) },
  { group: "Momentum", title: "RSI recovers from oversold", seed: rule(["rsi"], "crosses_above", 30) },
  { group: "Momentum", title: "Stochastic crosses its signal", seed: rule(["stochastic", { output: "k" }], "crosses_above", ["stochastic", { output: "d" }]) },
  { group: "Momentum", title: "RSI divergence", seed: rule(["rsi_divergence"], "gte", 1) },
  { group: "Volatility", title: "Average daily range", seed: rule(["atr_percent"], "gte", 3) },
  { group: "Volatility", title: "Squeeze", seed: rule(["squeeze"], "gte", 1) },
  { group: "Volatility", title: "Breaks the upper Bollinger band", seed: rule("close", "crosses_above", ["bollinger", { output: "upper" }]) },
  { group: "Volatility", title: "Bollinger band width", seed: rule(["bollinger_width"], "lte", 8) },
  { group: "Volatility", title: "Narrowest range (NR7)", seed: rule(["narrow_range"], "gte", 1) },
  { group: "Volatility", title: "Inside bar", seed: rule(["inside_bar"], "gte", 1) },
  { group: "Volume", title: "Volume against its average", seed: rule(["volume_surge"], "gte", 2) },
  { group: "Volume", title: "Average money traded", seed: rule(["average_turnover"], "gte", 100_000_000) },
  { group: "Volume", title: "Price above VWAP of some days", seed: rule("close", "gt", ["vwap_over"]) },
  { group: "Volume", title: "Delivery the day before", seed: rule(["delivery"], "gte", 60) },
  { group: "Volume", title: "Delivery well above its average", seed: rule(["delivery"], "gt", ["delivery_average"], { times: 1.5 }) },
  { group: "Volume", title: "Buying against selling volume (OBV)", seed: rule(["obv_change"], "gt", 0) },
  { group: "Candles", title: "Engulfing candle", seed: rule(["engulfing"], "gte", 1) },
  { group: "Candles", title: "Hammer or shooting star", seed: rule(["hammer"], "gte", 1) },
  { group: "Candles", title: "Doji", seed: rule(["doji"], "gte", 1) },
  { group: "Candles", title: "Closes near the day's high", seed: rule(["close_position"], "gte", 80) },
  { group: "Strength", title: "Strength rank in this list", seed: rule(["strength_rank"], "gte", 80) },
  { group: "Strength", title: "Beats NIFTY 50", seed: rule(["vs_nifty"], "gt", 0) },
  { group: "Strength", title: "Beats its sector", seed: rule(["vs_sector"], "gt", 0) },
  { group: "Company results", title: "Sales growth", seed: rule("fundamentals.quarterly_revenue_yoy_pct", "gte", 15) },
  { group: "Company results", title: "Profit growth", seed: rule("fundamentals.quarterly_profit_yoy_pct", "gte", 15) },
  { group: "Company results", title: "ROCE", seed: rule("fundamentals.latest_roce_pct", "gte", 15) },
  { group: "Company results", title: "ROE", seed: rule("fundamentals.latest_roe_pct", "gte", 15) },
  { group: "Company results", title: "PE ratio", seed: rule("fundamentals.pe_ratio", "lte", 40) },
  { group: "Company results", title: "Debt to equity", seed: rule("fundamentals.debt_to_equity", "lte", 1) },
  { group: "Company results", title: "Market cap", seed: rule("fundamentals.market_cap", "gte", 5000) },
  { group: "Company results", title: "Dividend yield", seed: rule("fundamentals.dividend_yield_pct", "gte", 2) },
  { group: "Company results", title: "Promoter holding", seed: rule("fundamentals.promoter_holding_pct", "gte", 50) },
  { group: "Company results", title: "Change in promoter holding", seed: rule("fundamentals.promoter_holding_change_1y_pct", "gte", 0) },
  { group: "Company results", title: "Change in FII holding", seed: rule("fundamentals.fii_holding_change_1y_pct", "gt", 0) },
  { group: "Company results", title: "Change in DII holding", seed: rule("fundamentals.dii_holding_change_1y_pct", "gt", 0) },
  { group: "Company results", title: "FII holding", seed: rule("fundamentals.fii_holding_pct", "gte", 10) },
  { group: "Company results", title: "DII holding", seed: rule("fundamentals.dii_holding_pct", "gte", 10) },
  { group: "Company dates", title: "Results are coming up", seed: rule("event.days_to_results", "lte", 5) },
  { group: "Company dates", title: "No results in the next days", seed: rule("event.days_to_results", "gt", 5) },
  { group: "Company dates", title: "Dividend date is coming up", seed: rule("event.days_to_dividend", "lte", 5) },
  { group: "Company dates", title: "Split or bonus is coming up", seed: rule("event.days_to_split_or_bonus", "lte", 10) },
  { group: "Any two values", title: "Compare any two values", seed: rule("close", "gt", ["sma", { period: 50 }]) },
];

const INSIDE_GROUPS = ["Trend", "Momentum", "Volatility", "Candles"];
const INSIDE_TEMPLATES: typeof RULE_TEMPLATES = [
  { group: "Breakout", title: "Breaks the high of the first minutes", seed: rule("close", "crosses_above", ["opening_high"]) },
  { group: "Breakout", title: "Breaks the low of the first minutes", seed: rule("close", "crosses_below", ["opening_low"]) },
  { group: "Breakout", title: "Breaks the high of earlier candles", seed: rule("close", "crosses_above", ["highest", { period: 20 }]) },
  { group: "Breakout", title: "Breaks the low of earlier candles", seed: rule("close", "crosses_below", ["lowest", { period: 20 }]) },
  { group: "Volume", title: "Price above the day's VWAP", seed: rule("close", "gt", ["vwap_session"]) },
  { group: "Volume", title: "Price crosses the day's VWAP", seed: rule("close", "crosses_above", ["vwap_session"]) },
  { group: "Volume", title: "Volume against its average", seed: rule(["volume_surge"], "gte", 2) },
  ...RULE_TEMPLATES.filter(({ group, title }) => INSIDE_GROUPS.includes(group) && title !== "Average daily range"),
];
const OPTION_TEMPLATES: typeof RULE_TEMPLATES = [
  { group: "Contract", title: "Open interest rises", seed: rule("option.oi_change_pct", "gte", 10) },
  { group: "Contract", title: "Open interest falls", seed: rule("option.oi_change_pct", "lte", -10) },
  { group: "Contract", title: "Premium moves", seed: rule("option.premium_change_pct", "gte", 10) },
  { group: "Contract", title: "Premium level", seed: rule("option.premium", "gte", 50) },
  { group: "Contract", title: "Implied volatility", seed: rule("option.iv", "gte", 15) },
  { group: "Contract", title: "Implied volatility rises", seed: rule("option.iv_change", "gte", 1) },
  { group: "Contract", title: "Strike above or below spot", seed: rule("option.from_spot_pct", "gte", 0) },
  { group: "Contract", title: "Small gap between bid and ask", seed: rule("option.spread_pct", "lte", 1) },
  { group: "Whole chain", title: "Put-call ratio near the money", seed: rule("option.pcr", "gte", 1) },
  { group: "Whole chain", title: "At-the-money volatility", seed: rule("option.atm_iv", "gte", 12) },
  { group: "Whole chain", title: "Cost of the at-the-money straddle", seed: rule("option.straddle_pct", "gte", 1) },
  { group: "Whole chain", title: "IV rank (needs 60 recorded days)", seed: rule("option.iv_rank", "gte", 70) },
];

const available = (raw: Side, capabilities: AlertsCapabilities) =>
  typeof raw === "number" || (typeof raw === "string"
    ? capabilities.fields.includes(raw) || capabilities.fundamentals_fields.includes(raw)
      || raw in (capabilities.option_fields ?? {}) || raw in (capabilities.event_fields ?? {}) : raw[0] in capabilities.features);

/** Only what this server can compute. */
export const offeredTemplates = (capabilities: AlertsCapabilities, place: Place = "day") =>
  ({ day: RULE_TEMPLATES, inside: INSIDE_TEMPLATES, option: OPTION_TEMPLATES })[place].filter(({ seed }) => available(seed.left, capabilities) && available(seed.right, capabilities));

type ReadyMade = { title: string; about: string; must?: RuleSeed[]; some?: RuleSeed[]; atLeast?: number; rank: Side; /** Lowest first. */ ascending?: boolean; /** The list to check, when the scan is about one. */ list?: string;
  /** Uses today's price so far. */ live?: boolean; inside?: { size: CandleSize; rules: RuleSeed[] } };

export const READY_MADE: ReadonlyArray<ReadyMade> = [
  { title: "20-day breakout with volume", about: "Closes above the last 20 days' high on twice the usual volume.",
    must: [rule("close", "crosses_above", ["highest", { period: 20 }]), rule(["volume_surge"], "gte", 2)], rank: ["volume_surge"] },
  { title: "Near the 52-week high", about: "Within 5% of the high, above the 200-day average, ahead of NIFTY 50.",
    must: [rule(["below_high", { period: 252 }], "lte", 5), rule("close", "gt", ["sma", { period: 200 }]), rule(["vs_nifty"], "gt", 0)], rank: ["vs_nifty"] },
  { title: "EMA 9 crosses EMA 18", about: "The faster average moved above the slower one at the last close.",
    must: [rule(["ema", { period: 9 }], "crosses_above", ["ema", { period: 18 }])], rank: "change_pct" },
  { title: "Dip in an uptrend", about: "Above a rising 200-day average, with RSI below 40.",
    must: [rule("close", "gt", ["sma", { period: 200 }]), rule(["average_slope", { period: 200, over: 20 }], "gt", 0), rule(["rsi"], "lt", 40)], rank: ["vs_nifty"] },
  { title: "Squeeze breakout", about: "Tight range in the last 5 days, now above the upper Bollinger band.",
    must: [rule(["squeeze"], "gte", 1, { span: { kind: "within", bars: 5 } }), rule("close", "crosses_above", ["bollinger", { output: "upper" }])], rank: ["volume_surge"] },
  { title: "Quiet day", about: "Narrowest range of 7 days, inside the day before.",
    must: [rule(["narrow_range"], "gte", 1), rule(["inside_bar"], "gte", 1)], rank: ["average_turnover"] },
  { title: "Trend score, 4 of 6", about: "Lists stocks that pass at least four of six trend checks.",
    some: [rule("close", "gt", ["sma", { period: 50 }]), rule(["sma", { period: 50 }], "gt", ["sma", { period: 200 }]), rule(["adx"], "gte", 25),
      rule(["rsi"], "gte", 55), rule(["supertrend", { output: "direction" }], "gte", 1), rule(["below_high", { period: 252 }], "lte", 15)],
    atLeast: 4, rank: ["strength_rank"] },
  { title: "Market leaders", about: "Top fifth of the list by 6-month return, ahead of their sector.",
    must: [rule(["strength_rank"], "gte", 80), rule(["vs_sector"], "gt", 0)], rank: ["strength_rank"] },
  { title: "Growing and profitable", about: "Sales and profit up 15%, ROCE at least 15%, PE at most 40.",
    must: [rule("fundamentals.quarterly_revenue_yoy_pct", "gte", 15), rule("fundamentals.quarterly_profit_yoy_pct", "gte", 15),
      rule("fundamentals.latest_roce_pct", "gte", 15), rule("fundamentals.pe_ratio", "lte", 40)], rank: "fundamentals.latest_roce_pct" },
  { title: "Holdings losing strength", about: "Your holdings below the 50-day average or behind NIFTY 50.",
    some: [rule("close", "lt", ["sma", { period: 50 }]), rule(["vs_nifty"], "lt", 0)], atLeast: 1, rank: ["vs_nifty"], list: "My holdings" },
  { title: "Dates coming up in my holdings", about: "Results, dividend, split or bonus of a company you hold, within 5 days.",
    some: [rule("event.days_to_results", "lte", 5), rule("event.days_to_dividend", "lte", 5), rule("event.days_to_split_or_bonus", "lte", 5)],
    atLeast: 1, rank: "event.days_to_results", ascending: true, list: "My holdings" },
  { title: "Moving now on volume", about: "Up at least 2% today and above the last 20 days' high, at today's price so far.",
    must: [rule("change_pct", "gte", 2), rule("close", "gt", ["highest", { period: 20 }]), rule(["volume_surge"], "gte", 1)], rank: ["volume_surge"], live: true },
  { title: "Opening range breakout", about: "Up today with good turnover, then a 5-minute close above the first 15 minutes.",
    must: [rule("change_pct", "gte", 1), rule(["average_turnover"], "gte", 500_000_000)], rank: "change_pct", live: true,
    inside: { size: "5minute", rules: [rule("close", "crosses_above", ["opening_high", { minutes: 15 }])] } },
];
export const OPTION_READY_MADE: ReadonlyArray<ReadyMade> = [
  { title: "Fresh option selling", about: "Open interest up 10% today while the premium fell 10%.",
    must: [rule("option.oi_change_pct", "gte", 10), rule("option.premium_change_pct", "lte", -10)], rank: "option.oi_change_pct" },
  { title: "Fresh option buying", about: "Open interest up 10% today while the premium rose 10%.",
    must: [rule("option.oi_change_pct", "gte", 10), rule("option.premium_change_pct", "gte", 10)], rank: "option.oi_change_pct" },
  { title: "Sellers closing", about: "Open interest down 5% today while the premium rose 10%.",
    must: [rule("option.oi_change_pct", "lte", -5), rule("option.premium_change_pct", "gte", 10)], rank: "option.premium_change_pct" },
];

export function applyReadyMade(draft: ScanDraft, ready: ReadyMade, features: Features): ScanDraft {
  const make = (seeds: RuleSeed[] = []) => seeds.map((seed) => makeRule(seed, features));
  return {
    ...draft, name: draft.name || ready.title,
    ...(ready.list ? { instruments: [], universe: { ...draft.universe, union: [{ kind: "index" as const, name: ready.list }] } } : {}),
    must: make(ready.must), some: make(ready.some), atLeast: ready.atLeast ?? 1, none: [],
    live: Boolean(ready.live), inside: { size: ready.inside?.size ?? draft.inside.size, rules: make(ready.inside?.rules) },
    rank: { by: side(ready.rank, features), direction: ready.ascending ? "asc" : "desc" },
  };
}

export function emptyScan(): ScanDraft {
  return {
    name: "", session: "nse_equity", instruments: [], universe: { ...emptyUniverseDraft(), union: [{ kind: "index", name: "Nifty500" }] },
    must: [], some: [], atLeast: 1, none: [], inside: { size: "15minute", rules: [] }, live: false, rank: { by: { kind: "field", name: "change_pct" }, direction: "desc" },
    topN: 50, schedule: null, messages: [],
  };
}

// -- draft -> document ------------------------------------------------------

function valueToDocument(value: Value): unknown {
  if (value.kind === "number") return value.value;
  if (value.kind === "field") return { field: value.name };
  return { indicator: value.name, ...value.params };
}

function ruleToDocument(item: ScanRule): Record<string, unknown> {
  const right = valueToDocument(item.right);
  return {
    left: valueToDocument(item.left), op: item.op,
    right: item.times == null ? right : { multiply: [right, item.times] },
    ...(item.span.kind === "within" ? { within_bars: item.span.bars } : {}),
    ...(item.span.kind === "every" ? { for_bars: item.span.bars } : {}),
  };
}

export function scanToDocument(draft: ScanDraft): Record<string, unknown> {
  const named = (refs: UniverseDraft["union"]) => refs.filter((ref) => ref.name.trim()).map(universeRefToDocument);
  const union = named(draft.universe.union);
  const exclude = named(draft.universe.exclude);
  const conditions: Record<string, unknown> = {};
  if (draft.must.length) conditions.all = draft.must.map(ruleToDocument);
  if (draft.some.length) {
    conditions.any = draft.some.map(ruleToDocument);
    if (draft.atLeast > 1) conditions.at_least = draft.atLeast;
  }
  if (draft.none.length) conditions.not = draft.none.map(ruleToDocument);
  return {
    version: 1, name: draft.name.trim(), session: draft.session,
    instruments: draft.instruments,
    ...(union.length ? { universe: { union, ...(exclude.length ? { exclude } : {}), deduplicate: draft.universe.deduplicate } } : {}),
    stages: [
      { id: "scan", type: "filter", clock: "candle_close", timeframe: "day", conditions },
      ...(draft.inside.rules.length ? [{
        id: "inside", type: "filter", clock: "candle_close", timeframe: draft.inside.size, input: "scan",
        conditions: { all: draft.inside.rules.map(ruleToDocument) },
      }] : []),
    ],
    alerts: [],
    screener: {
      ...(draft.schedule ? { schedule: { every: draft.schedule.every, calendar: "nse_equity", ...(draft.schedule.at ? { at: draft.schedule.at } : {}) } } : {}),
      rank: { by: valueToDocument(draft.rank.by), direction: draft.rank.direction },
      top_n: draft.topN,
      ...(draft.live ? { live: true } : {}),
      ...(draft.messages.length ? { attachments: draft.messages } : {}),
    },
  };
}

// -- document -> draft ------------------------------------------------------

const INSIDE_SIZES = ["60minute", "15minute", "5minute"];
type Raw = Record<string, unknown>;
const record = (raw: unknown): Raw | null => (raw !== null && typeof raw === "object" && !Array.isArray(raw) ? (raw as Raw) : null);
const list = (raw: unknown): unknown[] => (Array.isArray(raw) ? raw : []);
class Unreadable extends Error {}

function readValue(raw: unknown): { value: Value; times: number | null } {
  if (typeof raw === "number") return { value: { kind: "number", value: raw }, times: null };
  const row = record(raw);
  if (!row || row.source != null || row.offset != null) throw new Unreadable("it reads a value from outside this form");
  const { kind, name, field, indicator, value, params, ...inline } = row;
  delete inline.source;
  delete inline.offset;
  if (field !== undefined || kind === "field") return { value: { kind: "field", name: String(field ?? name) }, times: null };
  if (kind === "value" || (value != null && kind === undefined)) return { value: { kind: "number", value: Number(value) }, times: null };
  const settings = { ...(record(params) ?? {}), ...inline };
  const feature = indicator ?? name;
  if (feature) {
    if (Object.values(settings).some((item) => typeof item !== "number" && typeof item !== "string")) throw new Unreadable("it uses a formula");
    return { value: { kind: "feature", name: String(feature), params: settings as Record<string, number | string> }, times: null };
  }
  const product = list(settings.multiply);
  if (Object.keys(settings).length === 1 && product.length === 2) {
    const [first, second] = product.map((item) => readValue(item));
    if (second.value.kind === "number" && first.value.kind !== "number" && first.times == null) return { value: first.value, times: second.value.value };
    if (first.value.kind === "number" && second.value.kind !== "number" && second.times == null) return { value: second.value, times: first.value.value };
  }
  throw new Unreadable("it uses a formula");
}

function readRule(raw: unknown): ScanRule {
  const row = record(raw);
  if (!row) throw new Unreadable("a rule is not readable");
  const { left, op, right, within_bars: within, for_bars: every, hysteresis, ...other } = row;
  if (hysteresis || Object.values(other).some((item) => item != null)) throw new Unreadable("a rule has settings this form does not show");
  if (!(String(op) in OPERATORS)) throw new Unreadable("a rule compares in a way this form does not show");
  const first = readValue(left);
  const second = readValue(right);
  if (first.times != null) throw new Unreadable("it uses a formula");
  const span: Span = typeof within === "number" ? { kind: "within", bars: within } : typeof every === "number" ? { kind: "every", bars: every } : NOW;
  return { id: nextId++, left: first.value, op: String(op), right: second.value, times: second.times, span };
}

export function documentToScan(document: Raw | null | undefined): { ok: true; draft: ScanDraft } | { ok: false; reason: string } {
  try {
    const screener = record(document?.screener);
    if (!document || !screener) throw new Unreadable("it is not a scan");
    const stages = list(document.stages).map(record);
    const [stage, inside] = stages;
    if (!stage || stages.length > 2) throw new Unreadable("it has more than one step");
    if (inside && (inside.type !== "filter" || inside.input !== stage.id || !INSIDE_SIZES.includes(String(inside.timeframe)))) {
      throw new Unreadable("it has more than one step");
    }
    const later = record(inside?.conditions);
    if (list(later?.any ?? inside?.any_conditions).length || list(later?.not ?? inside?.not_conditions).length || inside?.consecutive_bars) {
      throw new Unreadable("its rules within the day are grouped in a way this form does not show");
    }
    for (const key of ["input", "sequence", "breadth", "consecutive_bars", "function"]) {
      if (stage[key]) throw new Unreadable("it uses steps or time patterns");
    }
    if (list(document.alerts).length) throw new Unreadable("it also declares alerts");
    if (stage.timeframe && !["day", "1d"].includes(String(stage.timeframe))) throw new Unreadable("it does not use daily candles");
    const grouped = record(stage.conditions);
    const rules = (raw: unknown) => list(raw).map(readRule);
    const universe = record(document.universe);
    if (list(universe?.intersect).length) throw new Unreadable("it keeps only stocks that are in several lists");
    const union = refsFromDocument(universe?.union ?? universe?.refs);
    const rank = record(screener.rank);
    const by = rank ? readValue(rank.by) : { value: { kind: "field", name: "change_pct" } as Value, times: null };
    if (by.times != null || by.value.kind === "number") throw new Unreadable("it ranks by a formula");
    const schedule = record(screener.schedule);
    return {
      ok: true,
      draft: {
        name: String(document.name ?? ""), session: String(document.session ?? "nse_equity"),
        instruments: list(document.instruments).map(instrumentKeyFromDocument).filter(Boolean),
        universe: { union, exclude: refsFromDocument(universe?.exclude), deduplicate: universe?.deduplicate !== false },
        must: rules(grouped ? grouped.all : stage.conditions), some: rules(grouped?.any ?? stage.any_conditions),
        atLeast: Number(grouped?.at_least ?? stage.any_at_least ?? 1), none: rules(grouped?.not ?? stage.not_conditions),
        inside: {
          size: (inside?.timeframe as CandleSize | undefined) ?? "15minute",
          rules: inside ? rules(later ? later.all : inside.conditions) : [],
        },
        live: screener.live === true,
        rank: { by: by.value, direction: rank?.direction === "asc" ? "asc" : "desc" },
        topN: Number(screener.top_n ?? 1000),
        schedule: schedule ? { every: String(schedule.every ?? "1d"), at: String(schedule.at ?? "") } : null,
        messages: list(screener.attachments).map((item) => record(item) ?? {}),
      },
    };
  } catch (error) {
    if (error instanceof Unreadable) return { ok: false, reason: `This scan cannot be shown in the form: ${error.message}.` };
    throw error;
  }
}

// -- what is still missing --------------------------------------------------

function valueIssue(value: Value, features: Features): string | null {
  if (value.kind === "number") return Number.isFinite(value.value) ? null : "Enter a number.";
  if (value.kind === "field") return null;
  for (const [key, bounds] of Object.entries((features[value.name] as FeatureCapability | undefined)?.params ?? {})) {
    const set = value.params[key];
    if (set === undefined) continue;
    if (typeof set !== "number" || !Number.isFinite(set) || set < bounds.min || set > bounds.max) {
      return `Use ${bounds.min} to ${bounds.max} for ${(SETTING_LABELS[key] ?? key).toLowerCase()}.`;
    }
  }
  return null;
}

export const SETTING_LABELS: Record<string, string> = {
  period: "Days", minutes: "Minutes", over: "Over", smooth: "Smoothing", fast: "Fast", slow: "Slow", signal: "Signal", num_std: "Deviations", multiplier: "Multiplier",
};
export const MAX_SPAN = 60;

export function ruleIssue(item: ScanRule, features: Features): string | null {
  const problem = valueIssue(item.left, features) ?? valueIssue(item.right, features);
  if (problem) return problem;
  if (item.times != null && !(Number.isFinite(item.times) && item.times > 0)) return "Enter a multiplier above 0.";
  if (item.span.kind !== "now" && !(Number.isInteger(item.span.bars) && item.span.bars >= 1 && item.span.bars <= MAX_SPAN)) return `Use 1 to ${MAX_SPAN}.`;
  return null;
}

const readsOption = (rule: ScanRule) =>
  [rule.left, rule.right].every((value) => value.kind === "number" || (value.kind === "field" && value.name.startsWith("option.")));

export function scanIssues(draft: ScanDraft, features: Features): string[] {
  const issues: string[] = [];
  if (!draft.instruments.length) issues.push(...universeDraftIssues(draft.universe));
  const rules = [...draft.must, ...draft.some, ...draft.none, ...draft.inside.rules];
  const options = isOptionScan(draft);
  if (options && draft.universe.union.length > 1) issues.push("Check option contracts in a scan of their own.");
  if (options !== rules.some((item) => usesField(item, "option.")) && rules.length) {
    issues.push(options ? "Rules for stocks do not work on option contracts. Remove them." : "Option rules need the option list. Remove them or change the list.");
  } else if (options && (draft.inside.rules.length || rules.some((item) => !readsOption(item)))) {
    issues.push("Rules for stocks do not work on option contracts. Remove them.");
  }
  if (rules.length && options !== (draft.rank.by.kind === "field" && draft.rank.by.name.startsWith("option."))) {
    issues.push(options ? "Rank option contracts by an option value." : "Rank stocks by a stock value.");
  }
  if (!draft.must.length && !draft.some.length) issues.push(`Add at least one rule a ${options ? "contract" : "stock"} must meet.`);
  if (rules.some((item) => ruleIssue(item, features))) issues.push("Finish the marked rule.");
  if (draft.some.length && !(draft.atLeast >= 1 && draft.atLeast <= draft.some.length)) issues.push(`Choose 1 to ${draft.some.length} for the optional rules.`);
  if (!(Number.isInteger(draft.topN) && draft.topN >= 1 && draft.topN <= 1000)) issues.push("Keep between 1 and 1000 stocks.");
  if (valueIssue(draft.rank.by, features)) issues.push("Finish the ranking value.");
  return issues;
}

/** "NIFTY 500: 20-day breakout", from the first rules, until the person names it. */
export function suggestedScanName(draft: ScanDraft, features: Features): string {
  const where = draft.universe.union.map((ref) => ref.name).filter(Boolean).join(", ") || (draft.instruments.length ? `${draft.instruments.length} stocks` : "");
  const daily = [...draft.must, ...draft.some].map((item) => ruleText(item, features));
  const inside = draft.inside.rules.map((item) => ruleText(item, features, "inside"));
  const what = [...inside, ...daily].slice(0, 2).join(", ");
  return [where, what].filter(Boolean).join(": ").slice(0, 120);
}
