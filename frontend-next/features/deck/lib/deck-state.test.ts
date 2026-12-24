import { describe, expect, it } from "vitest";

import { DEFAULT_STATE, clampHeight, loadDeckRaw, parseDeckState, saveDeckState } from "@/features/deck/lib/deck-state";

function fakeStorage() {
  const data = new Map<string, string>();
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v) };
}

describe("deck state", () => {
  it("keeps the height between 160 px and 60% of the window", () => {
    expect(clampHeight(50, 1000)).toBe(160);
    expect(clampHeight(900, 1000)).toBe(600);
    expect(clampHeight(320, 1000)).toBe(320);
    expect(clampHeight(Number.NaN, 1000)).toBe(280);
    expect(clampHeight(500, 200)).toBe(160);
  });

  it("remembers open and height", () => {
    const storage = fakeStorage();
    saveDeckState(storage, { open: true, height: 340 });
    expect(parseDeckState(loadDeckRaw(storage))).toEqual({ open: true, height: 340 });
  });

  it("falls back to closed when nothing or junk is stored", () => {
    expect(parseDeckState(null)).toEqual(DEFAULT_STATE);
    expect(parseDeckState("not json")).toEqual(DEFAULT_STATE);
    expect(parseDeckState('{"open":"yes","height":"tall"}')).toEqual(DEFAULT_STATE);
  });

  it("survives storage that throws", () => {
    const blocked = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
    expect(loadDeckRaw(blocked)).toBeNull();
    expect(() => saveDeckState(blocked, DEFAULT_STATE)).not.toThrow();
  });
});
