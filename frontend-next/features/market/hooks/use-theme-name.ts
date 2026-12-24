"use client";

import { useTheme } from "next-themes";

import type { ThemeName } from "@/features/market/lib/heat-color";

/** The theme in effect ("dark" until the stored or OS choice is known). */
export function useThemeName(): ThemeName {
  const { resolvedTheme } = useTheme();
  return resolvedTheme === "light" ? "light" : "dark";
}
