/** Where the old ready-made page now lives: the Options page with its builder open, with any other parameters kept. */
export function readyMadeRedirect(params: Record<string, string | string[] | undefined> | undefined): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (key === "builder" || value === undefined) continue;
    for (const item of Array.isArray(value) ? value : [value]) search.append(key, item);
  }
  search.set("builder", "1");
  return `/options?${search.toString()}`;
}
