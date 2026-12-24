import type { IndexKey } from "@/features/market/types";

export type IndexOption = {
  key: IndexKey;
  /** Kite index name, as the `/api/market` endpoints expect it. */
  name: string;
  /** What the owner calls it. */
  label: string;
  hotkey: string;
};

export const INDEX_OPTIONS: IndexOption[] = [
  { key: "NIFTY", name: "NIFTY 50", label: "NIFTY", hotkey: "1" },
  { key: "BANKNIFTY", name: "NIFTY BANK", label: "BANK NIFTY", hotkey: "2" },
];

export const DEFAULT_INDEX: IndexKey = "NIFTY";

export function indexOption(key: IndexKey): IndexOption {
  return INDEX_OPTIONS.find((option) => option.key === key) ?? INDEX_OPTIONS[0];
}

export function parseIndexKey(value: string | null | undefined): IndexKey {
  const text = String(value ?? "").toUpperCase().replace(/[\s_-]/g, "");
  return text === "BANKNIFTY" || text === "NIFTYBANK" ? "BANKNIFTY" : "NIFTY";
}

/** Indices the backend accepts (backend/market/sources/kite_source.py INDEX_KEYS). */
export const ALLOWED_INDICES = [
  "NIFTY 50",
  "NIFTY BANK",
  "INDIA VIX",
  "NIFTY FIN SERVICE",
  "NIFTY MID SELECT",
  "NIFTY NEXT 50",
  "NIFTY IT",
  "SENSEX",
] as const;

/** Always on the strip, in this order. */
export const STRIP_DEFAULTS = ["NIFTY 50", "NIFTY BANK", "INDIA VIX"] as const;

const SHORT_LABELS: Record<string, string> = {
  "NIFTY 50": "NIFTY 50",
  "NIFTY BANK": "BANK NIFTY",
  "INDIA VIX": "INDIA VIX",
  "NIFTY FIN SERVICE": "FIN NIFTY",
  "NIFTY MID SELECT": "MIDCAP SELECT",
  "NIFTY NEXT 50": "NEXT 50",
  "NIFTY IT": "NIFTY IT",
  SENSEX: "SENSEX",
};

export function indexLabel(name: string): string {
  return SHORT_LABELS[name] ?? name;
}
