import type { IvSmileResponse, OiProfile, OptionChain } from "@/lib/options/types";

type Over = Record<string, unknown>;
const contract = (token: number, strike: number, type: "CE" | "PE", over: Over = {}) => ({
  token, tsym: `NIFTY${strike}${type}`, lot_size: 75, ltp: 100, iv: 0.14, oi: 1_000_000, delta: type === "CE" ? 0.5 : -0.5,
  gamma: 0.001, theta: -2, vega: 5, rho: null, updated_at: null, oi_change: 50_000, volume: 120_000, prev_close: 95, change: 5,
  change_pct: 5.26, bid: 99.9, ask: 100.4, bid_qty: 75, ask_qty: 150, ...over,
});

/** The chain in the shape the final backend serves (483f0ad). */
export const CHAIN: OptionChain = {
  underlying: "NIFTY",
  expiry: "2030-10-01",
  spot_ltp: 25921.8,
  atm_strike: 25900,
  strikes: [25800, 25900, 26000],
  window: 10,
  stale: false,
  warnings: [],
  oi_change_basis: "since_first_seen_today",
  chain: [
    { strike: 25800, ce: contract(1, 25800, "CE", { ltp: 180, oi: 800_000, oi_change: -20_000 }), pe: contract(2, 25800, "PE", { ltp: 60, oi: 2_000_000, oi_change: 90_000 }) },
    { strike: 25900, ce: contract(3, 25900, "CE", { ltp: 130, iv: 0.12 }), pe: contract(4, 25900, "PE", { ltp: 110, iv: 0.14 }) },
    { strike: 26000, ce: contract(5, 26000, "CE", { ltp: 80, oi: 3_000_000 }), pe: contract(6, 26000, "PE", { ltp: 170, oi: 500_000 }) },
  ],
  updated_at: "2026-12-14T05:00:00Z",
};

export const OI_PROFILE: OiProfile = {
  underlying: "NIFTY",
  expiry: "2030-10-01",
  atm_strike: 25900,
  window: 10,
  spot: 25921.8,
  max_pain: 25900,
  call_wall: 26000,
  put_wall: 25800,
  pcr_oi: 1.17,
  pcr_oi_change: 1.4,
  strikes: [
    { strike: 25800, ce_oi: 800_000, pe_oi: 2_000_000, ce_oi_change: -20_000, pe_oi_change: 90_000 },
    { strike: 25900, ce_oi: 1_000_000, pe_oi: 1_000_000, ce_oi_change: 50_000, pe_oi_change: 50_000 },
    { strike: 26000, ce_oi: 3_000_000, pe_oi: 500_000, ce_oi_change: 200_000, pe_oi_change: 0 },
  ],
  stale: false,
  warnings: [],
};

export const IV_SMILE: IvSmileResponse = {
  underlying: "NIFTY",
  iv_unit: "decimal",
  stale: false,
  warnings: [],
  expiries: [
    {
      expiry: "2030-10-01",
      atm_strike: 25900,
      atm_iv: 0.13,
      available: true,
      strikes: [
        { strike: 25800, ce_iv: 0.15, pe_iv: 0.16 },
        { strike: 25900, ce_iv: 0.12, pe_iv: 0.14 },
        { strike: 26000, ce_iv: 0.13, pe_iv: 0.12 },
      ],
    },
  ],
};
