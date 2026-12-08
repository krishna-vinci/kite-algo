import type { TradingReadiness } from "@/lib/platform/types";

type CheckCopy = { label: string; ok: string; problem: string };

/** What each server check means to the owner, and what it stops when it fails. */
const CHECKS: Record<string, CheckCopy> = {
  broker: { label: "Kite login", ok: "Connected", problem: "Kite login has expired" },
  ticks: { label: "Live prices", ok: "Arriving", problem: "Live prices have stopped" },
  ingest: { label: "Orders and trades", ok: "Up to date", problem: "Orders and trades are not up to date" },
  unknown_outcomes: { label: "Order results", ok: "All known", problem: "The result of an order is not known" },
  stuck_work: { label: "Stuck orders", ok: "None", problem: "An order has been open for too long" },
  redis: { label: "App services", ok: "Running", problem: "An app service is down" },
  heartbeats: { label: "Background jobs", ok: "Running", problem: "A background job has stopped" },
  backups: { label: "Backup", ok: "Done in the last day", problem: "No backup in the last day" },
};

export type CheckView = {
  key: string;
  label: string;
  text: string;
  state: "ok" | "resting" | "problem";
  blocksBuying: boolean;
  detail: string;
};

export function readinessChecks(readiness: TradingReadiness | undefined): CheckView[] {
  const checks = readiness?.checks ?? {};
  const order = Object.keys(CHECKS);
  const rank = (key: string) => (key in CHECKS ? order.indexOf(key) : order.length);
  return Object.entries(checks)
    .sort(([a], [b]) => rank(a) - rank(b))
    .map(([key, check]) => {
      const copy = CHECKS[key] ?? { label: key.replaceAll("_", " "), ok: "Working", problem: check.detail };
      const state = check.status === "ok" ? "ok" : check.status === "skipped" ? "resting" : "problem";
      return {
        key,
        label: copy.label,
        text: state === "ok" ? copy.ok : state === "resting" ? "Market closed" : copy.problem,
        state,
        blocksBuying: check.gates_entries,
        detail: check.detail,
      };
    });
}

/** The server marks the price check "skipped" outside trading hours, holidays included. */
export function marketClosed(readiness: TradingReadiness | undefined): boolean | null {
  const ticks = readiness?.checks?.ticks;
  return ticks ? ticks.status === "skipped" : null;
}
