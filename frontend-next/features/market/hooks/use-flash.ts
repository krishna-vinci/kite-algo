"use client";

import { useEffect, useState } from "react";

/** "up" or "down" for 150 ms after a number changes, so live updates are visible without animation. */
export function useFlash(value: number | null | undefined): "up" | "down" | null {
  const [seen, setSeen] = useState(value);
  const [flash, setFlash] = useState<"up" | "down" | null>(null);

  if (value !== seen) {
    setSeen(value);
    if (value != null && seen != null && Number.isFinite(value) && Number.isFinite(seen)) {
      setFlash(value > seen ? "up" : "down");
    }
  }

  useEffect(() => {
    if (!flash) return;
    const timer = window.setTimeout(() => setFlash(null), 150);
    return () => window.clearTimeout(timer);
  }, [flash]);

  return flash;
}

export function flashClass(flash: "up" | "down" | null): string {
  if (!flash) return "";
  return flash === "up" ? "bg-gain/15 motion-reduce:bg-transparent" : "bg-loss/15 motion-reduce:bg-transparent";
}
