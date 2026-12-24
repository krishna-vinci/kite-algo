"use client";

import { useEffect, useRef, useState } from "react";

import {
  atmStrikeOf,
  columnsFor,
  inTheMoney,
  maxOpenInterest,
  spotLineAfter,
  type ColumnKey,
  type ColumnSet,
  type Side,
} from "@/features/options/lib/chain-model";
import { arrowPercent, moveClass, num, oiCompact, price, signedOi, whole } from "@/features/market/lib/format";
import { useLiveQuote } from "@/features/live/hooks";
import { optionKey } from "@/features/live/keys";
import { contractKey } from "@/features/options/lib/legs";
import type { OptionChainRow, OptionContractView } from "@/lib/options/types";
import { cn } from "@/lib/utils";

const LABELS: Record<ColumnKey, string> = {
  oi: "OI",
  oi_change: "OI chg",
  volume: "Volume",
  iv: "IV",
  ltp: "LTP",
  delta: "Delta",
  gamma: "Gamma",
  theta: "Theta",
  vega: "Vega",
};

/** Row indexes around the nearest strike that stream live prices: `count` rows, a little more of them above it. */
export function liveRowRange(rows: OptionChainRow[], atm: number | null, count: number): Set<number> {
  if (count <= 0 || atm == null) return new Set();
  const center = rows.findIndex((row) => row.strike != null && Math.abs(row.strike - atm) < 1e-6);
  if (center < 0) return new Set();
  const below = Math.floor((count - 1) / 2);
  const start = Math.max(0, center - below);
  return new Set(Array.from({ length: Math.min(count, rows.length - start) }, (_, i) => start + i));
}

/** Hover text for the columns that need it. */
const HEADER_TIPS: Partial<Record<ColumnKey, string>> = {
  oi_change: "Open interest change since first seen today",
};

export type PickEvent = { row: OptionChainRow; side: Side; sell: boolean };

type ChainTableProps = Readonly<{
  rows: OptionChainRow[];
  spot: number | null;
  atm: number | null;
  set: ColumnSet;
  phone: boolean;
  /** Changes when the underlying, expiry or window changes: the table re-centres on the nearest strike. */
  centerKey: string;
  /** The underlying, to name each contract for the live stream. */
  underlying: string;
  /** How many contracts per side may stream (what is left of the server's cap). */
  liveContracts: number;
  onPick: (event: PickEvent) => void;
}>;

/** 84K, 4.2K, 1.3L: short enough for a phone column. */
function signedShort(value: number): string {
  if (value === 0) return "0";
  const abs = Math.abs(value);
  const sign = value < 0 ? "−" : "+";
  if (abs >= 1e5) return `${sign}${(abs / 1e5).toFixed(1)}L`;
  if (abs >= 1e4) return `${sign}${Math.round(abs / 1e3)}K`;
  if (abs >= 1e3) return `${sign}${(abs / 1e3).toFixed(1)}K`;
  return `${sign}${Math.round(abs)}`;
}

function ivText(contract: OptionContractView | null): string {
  if (contract?.iv == null || contract.iv_source === "expiry_fallback") return "";
  return `${(contract.iv * 100).toFixed(1)}%`;
}

function tooltip(contract: OptionContractView): string {
  const bid = contract.bid != null ? `${price(contract.bid)}${contract.bid_qty != null ? ` x ${whole(contract.bid_qty)}` : ""}` : "–";
  const ask = contract.ask != null ? `${price(contract.ask)}${contract.ask_qty != null ? ` x ${whole(contract.ask_qty)}` : ""}` : "–";
  return contract.bid != null || contract.ask != null ? `Bid ${bid} · Ask ${ask}` : "";
}

function Cell({
  column,
  contract,
  side,
  strike,
  maxOi,
  phone,
  active,
  liveKey,
  onTouch,
  onPick,
  itm,
}: Readonly<{
  column: ColumnKey;
  contract: OptionContractView | null;
  side: Side;
  strike: number | null;
  maxOi: number;
  phone: boolean;
  /** This half of the row is showing its B and S buttons because it was tapped. */
  active: boolean;
  /** The contract's live-stream key for rows near the price; the others keep the polled price. */
  liveKey: string | null;
  onTouch: () => void;
  onPick: (sell: boolean) => void;
  itm: boolean;
}>) {
  const live = useLiveQuote(column === "ltp" ? liveKey : null);
  const base = cn("py-[3px] text-right whitespace-nowrap tabular-nums", phone ? "px-[3px] text-[11px]" : "px-1.5 sm:px-2", itm && "bg-blue-soft");
  if (!contract) return <td className={base} />;
  switch (column) {
    case "oi": {
      const width = contract.oi && maxOi > 0 ? Math.max(2, (contract.oi / maxOi) * 100) : 0;
      return (
        <td className={cn(base, "relative text-muted-foreground")}>
          <span
            aria-hidden
            className={cn("absolute inset-y-[3px] opacity-25", side === "ce" ? "right-0 bg-blue" : "left-0 bg-dim")}
            style={{ width: `${width}%` }}
          />
          <span className="relative">{contract.oi ? oiCompact(contract.oi) : ""}</span>
        </td>
      );
    }
    case "oi_change":
      return (
        <td className={cn(base, contract.oi_change == null || contract.oi_change === 0 ? "text-muted-foreground" : contract.oi_change > 0 ? "text-gain" : "text-loss")}>
          {contract.oi_change == null ? "" : phone ? signedShort(contract.oi_change) : signedOi(contract.oi_change)}
        </td>
      );
    case "volume":
      return <td className={cn(base, "text-muted-foreground")}>{contract.volume ? oiCompact(contract.volume) : ""}</td>;
    case "iv":
      return <td className={cn(base, "text-muted-foreground")}>{ivText(contract)}</td>;
    case "delta":
      return <td className={cn(base, "text-muted-foreground")}>{contract.delta == null ? "" : num(contract.delta, 2)}</td>;
    case "gamma":
      return <td className={cn(base, "text-muted-foreground")}>{contract.gamma == null ? "" : num(contract.gamma, 4)}</td>;
    case "theta":
      return <td className={cn(base, "text-muted-foreground")}>{contract.theta == null ? "" : num(contract.theta, 2)}</td>;
    case "vega":
      return <td className={cn(base, "text-muted-foreground")}>{contract.vega == null ? "" : num(contract.vega, 2)}</td>;
    case "ltp": {
      if (contract.ltp == null) return <td className={cn(base, "text-muted-foreground")}>–</td>;
      const shownPrice = live?.last_price ?? contract.ltp;
      const shownPct = live?.last_price != null && contract.prev_close ? (live.last_price / contract.prev_close - 1) * 100 : contract.change_pct;
      const name = `${whole(strike)} ${side === "ce" ? "call" : "put"}`;
      const buttons = "size-[18px] rounded-sm border text-[11px] leading-none font-semibold";
      const shown = active ? "inline-flex" : "hidden group-focus-within/ltp:inline-flex group-hover/ltp:inline-flex";
      // Wait for click. Showing B/S on pointer down can turn the same tap into a leg.
      return (
        <td
          tabIndex={0}
          title={tooltip(contract) || undefined}
          aria-label={`${name} at ${price(contract.ltp)}. Press B to buy, S to sell`}
          onClick={(event) => {
            if (event.target instanceof Element && event.target.closest("button")) return;
            if ("pointerType" in event.nativeEvent && event.nativeEvent.pointerType === "mouse") return;
            onTouch();
          }}
          onKeyDown={(event) => {
            if (event.ctrlKey || event.metaKey || event.altKey) return;
            const key = event.key.toLowerCase();
            if (key === "b" || key === "s") {
              event.preventDefault();
              onPick(key === "s");
            }
          }}
          className={cn(base, "group/ltp relative p-0 outline-offset-[-2px] hover:bg-secondary focus-visible:bg-secondary")}
        >
          <span className={cn("flex w-full items-baseline justify-end gap-1.5 py-[3px] font-medium", phone ? "px-[3px]" : "px-1.5 sm:px-2")}>
            {price(shownPrice)}
            {!phone && shownPct != null ? (
              <span className={cn("w-[52px] text-[11px] font-normal", moveClass(shownPct))}>{arrowPercent(shownPct, 1)}</span>
            ) : null}
          </span>
          <span
            className={cn(
              "absolute top-1/2 z-[6] -translate-y-1/2 items-center gap-0.5",
              "right-0.5",
              shown,
            )}
          >
            <button
              type="button"
              onClick={() => onPick(false)}
              aria-label={`Buy ${name} at ${price(contract.ltp)}`}
              className={cn(buttons, "border-gain/60 bg-background text-gain hover:bg-gain hover:text-background")}
            >
              B
            </button>
            <button
              type="button"
              onClick={() => onPick(true)}
              aria-label={`Sell ${name} at ${price(contract.ltp)}`}
              className={cn(buttons, "border-loss/60 bg-background text-loss hover:bg-loss hover:text-background")}
            >
              S
            </button>
          </span>
        </td>
      );
    }
  }
}

/** Calls left, strike in the middle, puts right. The nearest strike is highlighted and the spot line sits between two strikes. */
export function ChainTable({ rows, spot, atm: namedAtm, set, phone, centerKey, underlying, liveContracts, onPick }: ChainTableProps) {
  const [touched, setTouched] = useState<string | null>(null);
  const atm = atmStrikeOf(rows, spot, namedAtm);
  const maxOi = maxOpenInterest(rows);
  const liveRows = liveRowRange(rows, atm, liveContracts);
  const lineAfter = spotLineAfter(rows.map((row) => row.strike), spot);
  const calls = columnsFor(set, "ce", phone);
  const puts = columnsFor(set, "pe", phone);
  const scroller = useRef<HTMLDivElement>(null);
  const centered = useRef<string | null>(null);

  // Put the nearest strike in the middle of the window once per view; later refreshes leave the scroll alone.
  useEffect(() => {
    const box = scroller.current;
    if (!box || atm == null || phone || centered.current === centerKey) return;
    const row = box.querySelector<HTMLElement>("[data-atm='true']");
    if (!row) return;
    centered.current = centerKey;
    box.scrollTop = Math.max(0, row.offsetTop - box.clientHeight / 2 + row.clientHeight / 2);
  }, [atm, centerKey, phone, rows.length]);

  const head = cn("sticky z-10 bg-background py-1 text-right font-normal text-muted-foreground whitespace-nowrap", phone ? "px-[3px] text-[10px]" : "px-1.5 text-[11px] sm:px-2");
  return (
    <div ref={scroller} className={cn("min-h-0 flex-1 overflow-auto", phone && "-mx-3")} data-testid="chain-scroll">
      <table className={cn("w-full border-separate border-spacing-0", phone ? "text-[11px]" : "text-[13px]")}>
        <thead>
          <tr>
            <th colSpan={calls.length} className={cn(head, "top-0 text-center font-semibold text-foreground")}>
              Calls
            </th>
            <th className={cn(head, "top-0 text-center")}>Strike</th>
            <th colSpan={puts.length} className={cn(head, "top-0 text-center font-semibold text-foreground")}>
              Puts
            </th>
          </tr>
          <tr>
            {calls.map((key) => (
              <th
                key={`c-${key}`}
                title={HEADER_TIPS[key]}
                className={cn(head, "top-[26px] border-b", key === "ltp" && !phone && "pr-[68px]", HEADER_TIPS[key] && "cursor-help")}
              >
                {LABELS[key]}
              </th>
            ))}
            <th className={cn(head, "top-[26px] border-b text-center")} />
            {puts.map((key) => (
              <th key={`p-${key}`} title={HEADER_TIPS[key]} className={cn(head, "top-[26px] border-b text-left", HEADER_TIPS[key] && "cursor-help")}>
                {LABELS[key]}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => {
            const isAtm = atm != null && row.strike != null && Math.abs(row.strike - atm) < 1e-6;
            return (
              <FragmentRow key={row.strike ?? index}>
                <tr data-atm={isAtm ? "true" : undefined} className={cn(isAtm && "bg-accent")}>
                  {calls.map((key) => (
                    <Cell
                      key={`c-${key}`}
                      column={key}
                      contract={row.ce}
                      side="ce"
                      strike={row.strike}
                      maxOi={maxOi}
                      phone={phone}
                      liveKey={liveRows.has(index) && row.ce?.tsym ? optionKey(underlying, row.ce.tsym) : null}
                      active={touched === contractKey(row.strike, "ce")}
                      onTouch={() => setTouched((current) => (current === contractKey(row.strike, "ce") ? null : contractKey(row.strike, "ce")))}
                      itm={!isAtm && inTheMoney("ce", row.strike, spot)}
                      onPick={(sell) => onPick({ row, side: "ce", sell })}
                    />
                  ))}
                  <td className={cn("py-[3px] text-center font-semibold tabular-nums", phone ? "px-1" : "px-2", isAtm && "text-foreground")}>
                    {whole(row.strike)}
                    {isAtm ? <span className="sr-only"> nearest to the price</span> : null}
                  </td>
                  {puts.map((key) => (
                    <Cell
                      key={`p-${key}`}
                      column={key}
                      contract={row.pe}
                      side="pe"
                      strike={row.strike}
                      maxOi={maxOi}
                      phone={phone}
                      liveKey={liveRows.has(index) && row.pe?.tsym ? optionKey(underlying, row.pe.tsym) : null}
                      active={touched === contractKey(row.strike, "pe")}
                      onTouch={() => setTouched((current) => (current === contractKey(row.strike, "pe") ? null : contractKey(row.strike, "pe")))}
                      itm={!isAtm && inTheMoney("pe", row.strike, spot)}
                      onPick={(sell) => onPick({ row, side: "pe", sell })}
                    />
                  ))}
                </tr>
                {lineAfter === index && spot != null ? (
                  <tr aria-hidden data-testid="spot-line">
                    <td colSpan={calls.length} className="h-0 border-t border-foreground/70 p-0" />
                    <td className="relative h-0 border-t border-foreground/70 p-0">
                      <span className="absolute top-1/2 left-1/2 z-[5] -translate-x-1/2 -translate-y-1/2 rounded-sm bg-foreground px-1 text-[10px] leading-3 whitespace-nowrap text-background tabular-nums">
                        Spot {phone ? whole(spot) : num(spot, 2)}
                      </span>
                    </td>
                    <td colSpan={puts.length} className="h-0 border-t border-foreground/70 p-0" />
                  </tr>
                ) : null}
              </FragmentRow>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function FragmentRow({ children }: Readonly<{ children: React.ReactNode }>) {
  return <>{children}</>;
}

