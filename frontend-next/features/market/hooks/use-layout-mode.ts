"use client";

import { useSyncExternalStore } from "react";

/** wide: full grid (large desk monitor); tabs: bottom row becomes tabs (laptop); phone: stacked. */
export type LayoutMode = "wide" | "tabs" | "phone";

const WIDE = "(min-width: 1600px)";
const TABS = "(min-width: 1024px)";

function subscribe(notify: () => void) {
  const lists = [window.matchMedia(WIDE), window.matchMedia(TABS)];
  lists.forEach((list) => list.addEventListener("change", notify));
  return () => lists.forEach((list) => list.removeEventListener("change", notify));
}

function snapshot(): LayoutMode {
  if (window.matchMedia(WIDE).matches) return "wide";
  return window.matchMedia(TABS).matches ? "tabs" : "phone";
}

export function useLayoutMode(): LayoutMode {
  return useSyncExternalStore(subscribe, snapshot, () => "wide");
}
