"use client";

import { useCallback, useSyncExternalStore } from "react";

import { DEFAULT_STATE, loadDeckRaw, parseDeckState, saveDeckState, type DeckState } from "@/features/deck/lib/deck-state";

const listeners = new Set<() => void>();
let memory: string | null = null;

function read(): string {
  const stored = typeof window === "undefined" ? null : loadDeckRaw(window.localStorage);
  return stored ?? memory ?? "";
}

function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => {
    listeners.delete(notify);
  };
}

/** Open or closed and the open height, remembered in localStorage (server render: closed). */
export function useDeckState(): [DeckState, (patch: Partial<DeckState>) => void] {
  const raw = useSyncExternalStore(subscribe, read, () => "");
  const state = raw ? parseDeckState(raw) : DEFAULT_STATE;
  const update = useCallback((patch: Partial<DeckState>) => {
    const next = { ...(read() ? parseDeckState(read()) : DEFAULT_STATE), ...patch };
    // Only when storage is blocked does the choice live in memory for this page view.
    const saved = saveDeckState(typeof window === "undefined" ? undefined : window.localStorage, next);
    memory = saved ? null : JSON.stringify(next);
    listeners.forEach((notify) => notify());
  }, []);
  return [state, update];
}
