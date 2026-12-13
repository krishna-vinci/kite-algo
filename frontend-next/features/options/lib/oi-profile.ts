import type { OiProfile, OiProfileStrike, OiWall } from "@/lib/options/types";

export function wallStrike(wall: OiWall | undefined): number | null {
  if (wall == null) return null;
  return typeof wall === "number" ? wall : (wall.strike ?? null);
}

export type Walls = { call: number | null; put: number | null };

/**
 * The biggest call wall (call open interest at or above the price) and put wall (at or below it).
 * Uses the server's own walls when it sends them.
 */
export function findWalls(profile: Pick<OiProfile, "strikes" | "call_wall" | "put_wall" | "spot">, spot: number | null): Walls {
  const named = { call: wallStrike(profile.call_wall), put: wallStrike(profile.put_wall) };
  if (named.call != null && named.put != null) return named;
  const ref = spot ?? profile.spot ?? null;
  const best = (rows: OiProfileStrike[], key: "ce_oi" | "pe_oi") =>
    rows.reduce<OiProfileStrike | null>((top, row) => ((row[key] ?? 0) > (top?.[key] ?? 0) ? row : top), null)?.strike ?? null;
  const above = ref == null ? profile.strikes : profile.strikes.filter((row) => row.strike >= ref);
  const below = ref == null ? profile.strikes : profile.strikes.filter((row) => row.strike <= ref);
  return { call: named.call ?? best(above, "ce_oi"), put: named.put ?? best(below, "pe_oi") };
}

/** Rows sorted by strike, with null open interest as zero. */
export function cleanStrikes(profile: OiProfile | undefined): OiProfileStrike[] {
  return [...(profile?.strikes ?? [])].filter((row) => Number.isFinite(row.strike)).sort((a, b) => a.strike - b.strike);
}

/** Longest bar in the chart: open interest on either side. */
export function maxProfileOi(rows: OiProfileStrike[]): number {
  return Math.max(0, ...rows.flatMap((row) => [row.ce_oi ?? 0, row.pe_oi ?? 0]));
}
