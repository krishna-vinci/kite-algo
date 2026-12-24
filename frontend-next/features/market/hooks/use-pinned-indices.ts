"use client";

import { useCallback, useSyncExternalStore } from "react";

import { ALLOWED_INDICES, STRIP_DEFAULTS } from "@/features/market/lib/indices";

const KEY = "market.strip.extra";
const listeners = new Set<() => void>();

function read(): string {
  try {
    return window.sessionStorage.getItem(KEY) ?? "[]";
  } catch {
    return "[]";
  }
}

function parse(raw: string): string[] {
  try {
    const value: unknown = JSON.parse(raw);
    return Array.isArray(value)
      ? value.filter((name): name is string => typeof name === "string" && (ALLOWED_INDICES as readonly string[]).includes(name) && !(STRIP_DEFAULTS as readonly string[]).includes(name))
      : [];
  } catch {
    return [];
  }
}

function write(names: string[]) {
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify(names));
  } catch {
    // Private mode: the pin lasts until the page reloads.
  }
  listeners.forEach((notify) => notify());
}

function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => {
    listeners.delete(notify);
  };
}

/** Extra indices pinned to the strip for this browser session (sessionStorage). */
export function usePinnedIndices() {
  const raw = useSyncExternalStore(subscribe, read, () => "[]");
  const extras = parse(raw);
  const add = useCallback((name: string) => {
    const current = parse(read());
    if (!current.includes(name)) write([...current, name]);
  }, []);
  const remove = useCallback((name: string) => write(parse(read()).filter((item) => item !== name)), []);
  return { extras, add, remove };
}
