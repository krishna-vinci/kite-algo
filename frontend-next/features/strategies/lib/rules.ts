/**
 * How an exit rule is shown: what kind it is, how close it is to firing (the bar), and its words.
 * "Fill" is a drawing aid: 0 is far from firing, 100 is at the level. The distance text is the truth.
 */

import { ruleLevel } from "@/features/strategies/lib/v2-model";
import type { ExitRuleView } from "@/lib/owner/strategies-v2";

export type RuleKind = "danger" | "good" | "time";

export function ruleKind(rule: Pick<ExitRuleView, "rule" | "unit">): RuleKind {
  if (rule.unit === "time" || /time/i.test(rule.rule)) return "time";
  if (/target|trail/i.test(rule.rule)) return "good";
  return "danger";
}

const clamp = (value: number, low = 0, high = 100) => Math.max(low, Math.min(high, value));

/** A session is about six and a half hours, which is the scale a time exit counts down on. */
const SESSION_MINUTES = 375;

export function ruleFill(rule: ExitRuleView): number {
  const level = typeof rule.level === "number" ? rule.level : null;
  const distance = rule.distance;
  // A trailing stop first fills towards the profit that starts it, then towards the give-back.
  if (/trail/i.test(rule.rule) && rule.activation != null && rule.best != null) {
    if (rule.armed === false) return rule.activation > 0 ? clamp((rule.best / rule.activation) * 100) : 0;
    if (rule.giveback != null && rule.giveback > 0 && typeof rule.live_value === "number") {
      return clamp(((rule.best - rule.live_value) / rule.giveback) * 100);
    }
  }
  if (distance == null) return 0;
  if (distance <= 0) return 100;
  if (rule.unit === "time") return clamp(100 - (distance / SESSION_MINUTES) * 100);
  if (level == null || level === 0) return 0;
  // A boundary on the index counts down over about half a percent of its level, other rules over their whole level.
  const scale = rule.unit === "index" || rule.unit === "points" ? Math.abs(level) * 0.0047 : Math.abs(level);
  return clamp(100 - (distance / scale) * 100);
}

/** red when it is about to fire, yellow when close, blue otherwise; good rules are green. */
export function barTone(rule: ExitRuleView): "red" | "warn" | "good" | "blue" {
  const kind = ruleKind(rule);
  if (kind === "good") return "good";
  if (kind === "time") return "blue";
  const fill = ruleFill(rule);
  return fill >= 80 ? "red" : fill >= 55 ? "warn" : "blue";
}

export function liveValueText(rule: Pick<ExitRuleView, "live_value" | "unit">): string {
  const value = rule.live_value;
  if (value == null) return "";
  if (typeof value === "string") return `now ${value}`;
  const grouped = value.toLocaleString("en-IN", { maximumFractionDigits: 2 });
  if (rule.unit === "inr") return `now ${value < 0 ? "−" : ""}₹${Math.abs(value).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
  if (rule.unit === "pct") return `now ${grouped}%`;
  if (rule.unit === "index") return `index ${grouped}`;
  return `now ${grouped}`;
}

export function levelText(rule: ExitRuleView): string {
  const text = ruleLevel(rule);
  if (/trail/i.test(rule.rule) && rule.activation != null) {
    const show = (value: number) => (rule.unit === "inr" ? `₹${value.toLocaleString("en-IN")}` : rule.unit === "pct" ? `${value}%` : value.toLocaleString("en-IN"));
    return `starts at ${show(rule.activation)}${rule.giveback != null ? `, gives back ${show(rule.giveback)}` : ""}`;
  }
  return text ? `Level ${text}` : "";
}

export function ruleTag(rule: ExitRuleView): string | null {
  if (/trail/i.test(rule.rule) && rule.armed === false) return "Not armed";
  if (rule.distance != null && rule.distance < 0) return "Crossed";
  return null;
}
