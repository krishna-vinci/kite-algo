"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * Hands its children the pixel size of the box they fill, so charts draw at full resolution
 * instead of scaling a fixed drawing. `initial` is used until the first measurement (and in tests).
 */
export function Sized({
  initial = { w: 420, h: 240 },
  height,
  className,
  children,
}: Readonly<{ initial?: { w: number; h: number }; height?: number; className?: string; children: (size: { w: number; h: number }) => ReactNode }>) {
  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState(initial);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      const w = Math.round(entry.contentRect.width);
      const h = Math.round(entry.contentRect.height);
      if (w > 0 && h > 0) setSize((current) => (current.w === w && current.h === h ? current : { w, h }));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return (
    <div ref={ref} style={height ? { height } : undefined} className={cn("min-h-0 w-full overflow-auto", height ? "flex-none" : "flex-1", className)}>
      {children(size)}
    </div>
  );
}
