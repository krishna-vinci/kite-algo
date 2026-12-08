const KITE_BROWSER_SESSION_HINT_KEY = "kite_browser_session_ready";
const KITE_BROWSER_SESSION_EVENT = "kite-browser-session-change";

function notify() {
  if (typeof window === "undefined") {
    return;
  }
  window.dispatchEvent(new Event(KITE_BROWSER_SESSION_EVENT));
}

export function clearKiteBrowserSessionHint() {
  if (typeof window === "undefined") {
    return;
  }
  window.localStorage.removeItem(KITE_BROWSER_SESSION_HINT_KEY);
  notify();
}
