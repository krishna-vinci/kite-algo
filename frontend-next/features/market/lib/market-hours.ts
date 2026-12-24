/** NSE cash session in IST: 09:15 to 15:30, Monday to Friday. Holidays come from the readiness check. */

const OPEN_MIN = 9 * 60 + 15;
const CLOSE_MIN = 15 * 60 + 30;

export type SessionState = {
  open: boolean;
  /** Milliseconds until 15:30 while open, otherwise null. */
  msToClose: number | null;
};

function istParts(now: Date) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(now);
  const part = (type: string) => parts.find((item) => item.type === type)?.value ?? "";
  return {
    weekend: ["Sat", "Sun"].includes(part("weekday")),
    seconds: (Number(part("hour")) % 24) * 3600 + Number(part("minute")) * 60 + Number(part("second")),
  };
}

/**
 * @param holiday the server's read of "market closed today" (true: closed, false: open, null: unknown).
 */
export function sessionState(now: Date, holiday: boolean | null = null): SessionState {
  const { weekend, seconds } = istParts(now);
  const inside = !weekend && seconds >= OPEN_MIN * 60 && seconds < CLOSE_MIN * 60;
  // The readiness check reports "closed" for the whole day on a holiday. During the clock's
  // session that means a holiday, so it can only veto an open session, never open one.
  const open = inside && holiday !== true;
  return { open, msToClose: open ? CLOSE_MIN * 60_000 - seconds * 1000 : null };
}

/** True from 15:30 IST to midnight (the day's session is over). */
export function pastClose(now: Date): boolean {
  return istParts(now).seconds >= CLOSE_MIN * 60;
}
