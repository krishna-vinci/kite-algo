export type MarketQuoteSymbol = "NIFTY" | "BANKNIFTY";

export type MarketQuote = {
  symbol: MarketQuoteSymbol;
  token: number;
  lastPrice: number | null;
  changePercent: number | null;
  connected: boolean;
};
