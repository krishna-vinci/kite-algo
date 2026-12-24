"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo } from "react";

import { parseOptionsView, writeOptionsView, type OptionsView } from "@/features/options/lib/options-view";

/** Page state kept in the URL, so a link or an agent can open the exact view. */
export function useOptionsView() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const text = params.toString();
  const view = useMemo(() => parseOptionsView(new URLSearchParams(text)), [text]);

  const update = useCallback(
    (patch: Partial<OptionsView>) => {
      const next = writeOptionsView(new URLSearchParams(text), { ...view, ...patch });
      const query = next.toString();
      router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
    },
    [pathname, router, text, view],
  );

  return { view, update };
}
