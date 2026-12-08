/**
 * A polling interval that is quick while the market is open and slow when nothing
 * can change. Hidden tabs never poll (react-query pauses them by default).
 */
export function pollEvery(openMs: number, closedMs: number) {
  return () => (inMarketHours(new Date()) ? openMs : closedMs);
}

/** NSE hours on a weekday. Holidays come from the server's readiness check. */
export function inMarketHours(now: Date): boolean {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(now);
  const part = (type: string) => parts.find((item) => item.type === type)?.value ?? "";
  if (["Sat", "Sun"].includes(part("weekday"))) return false;
  const minutes = Number(part("hour")) * 60 + Number(part("minute"));
  return minutes >= 9 * 60 && minutes <= 15 * 60 + 45;
}
