/**
 * A polling interval that is quick while the market is open and slow when nothing
 * can change. Hidden tabs never poll (react-query pauses them by default).
 */
export function pollEvery(openMs: number, closedMs: number) {
  return () => (inMarketHours(new Date()) ? openMs : closedMs);
}

/** Align strategy refreshes to the wall clock so request duration and page mount time don't add drift. */
export function strategyPoll(openMs: number, closedMs: number) {
  return () => {
    const now = new Date();
    if (!inMarketHours(now)) return closedMs;
    const wait = openMs - now.getTime() % openMs;
    // A response just before the boundary shouldn't immediately start another request.
    return wait < 250 ? wait + openMs : wait;
  };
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
