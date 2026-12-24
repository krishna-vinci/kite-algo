/** Canonical `EXCHANGE:SYMBOL` keys the live stream accepts, and how many it allows. */

/** The server's cap per connection until its welcome frame says otherwise (ALERTS_MARKET_MAX_INSTRUMENTS). */
export const DEFAULT_INSTRUMENT_LIMIT = 25;

/** The index strip may hold up to 8 tiles, and they come first: this much of the cap is theirs. */
export const STRIP_RESERVE = 8;

/** What a page may add on top of the strip. */
export function pageBudget(limit: number | null | undefined): number {
  return Math.max(0, (limit ?? DEFAULT_INSTRUMENT_LIMIT) - STRIP_RESERVE);
}

/** NSE and BSE indices by Kite name: "NIFTY 50" is NSE:NIFTY 50, SENSEX is BSE:SENSEX. */
export function indexKey(name: string): string {
  return name === "SENSEX" ? "BSE:SENSEX" : `NSE:${name}`;
}

/** The index each option underlying follows. */
export const INDEX_OF_UNDERLYING: Record<string, string> = {
  NIFTY: "NIFTY 50",
  BANKNIFTY: "NIFTY BANK",
  FINNIFTY: "NIFTY FIN SERVICE",
  SENSEX: "SENSEX",
};

export function stockKey(symbol: string): string {
  return `NSE:${symbol}`;
}

/** An option contract by its trading symbol: NFO for NSE underlyings, BFO for SENSEX. */
export function optionKey(underlying: string, tradingSymbol: string): string {
  return `${underlying === "SENSEX" ? "BFO" : "NFO"}:${tradingSymbol}`;
}
