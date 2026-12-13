export const optionsKeys = {
  session: (underlying: string) => ["options", "session", underlying] as const,
  expiries: (underlying: string) => ["options", "expiries", underlying] as const,
  chain: (underlying: string, expiry: string, window?: number) => ["options", "chain", underlying, expiry, window ?? "default"] as const,
  oiProfile: (underlying: string, expiry: string, window?: number) => ["options", "oi-profile", underlying, expiry, window ?? "default"] as const,
  ivSmile: (underlying: string, expiries: string) => ["options", "iv-smile", underlying, expiries] as const,
  pcr: (underlying: string, expiry: string) => ["options", "pcr", underlying, expiry] as const,
  maxPain: (underlying: string, expiry: string) => ["options", "max-pain", underlying, expiry] as const,
};
