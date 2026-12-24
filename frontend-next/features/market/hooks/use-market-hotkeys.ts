"use client";

import { useEffect, useRef } from "react";

export type MarketHotkeys = {
  onNifty: () => void;
  onBankNifty: () => void;
  onBoth: () => void;
  onStraddle: () => void;
  onInterval: () => void;
  onMoversView: () => void;
  onSigmaMode: () => void;
  onEscape: () => void;
};

function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

/** 1, 2, 3, O, I, T, S and Esc. Never fires while typing or with a modifier held. */
export function useMarketHotkeys(handlers: MarketHotkeys) {
  const ref = useRef(handlers);
  useEffect(() => {
    ref.current = handlers;
  });

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
      if (typing(event.target)) return;
      const h = ref.current;
      switch (event.key.toLowerCase()) {
        case "1":
          return h.onNifty();
        case "2":
          return h.onBankNifty();
        case "3":
          return h.onBoth();
        case "o":
          return h.onStraddle();
        case "i":
          return h.onInterval();
        case "t":
          return h.onMoversView();
        case "s":
          return h.onSigmaMode();
        case "escape":
          return h.onEscape();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
}
