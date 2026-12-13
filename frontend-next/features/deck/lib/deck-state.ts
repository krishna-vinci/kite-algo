export const COLLAPSED_PX = 32;
export const MIN_PX = 160;
export const DEFAULT_PX = 280;
export const MAX_FRACTION = 0.6;
const KEY = "deck.state";

export type DeckState = { open: boolean; height: number };

export const DEFAULT_STATE: DeckState = { open: false, height: DEFAULT_PX };

/** Between 160 px and 60% of the window. */
export function clampHeight(height: number, viewportHeight: number): number {
  const max = Math.max(MIN_PX, Math.floor(viewportHeight * MAX_FRACTION));
  const value = Number.isFinite(height) ? height : DEFAULT_PX;
  return Math.round(Math.min(max, Math.max(MIN_PX, value)));
}

export function parseDeckState(raw: string | null | undefined): DeckState {
  try {
    const value = JSON.parse(raw ?? "") as Partial<DeckState> | null;
    return {
      open: value?.open === true,
      height: typeof value?.height === "number" && Number.isFinite(value.height) ? value.height : DEFAULT_PX,
    };
  } catch {
    return DEFAULT_STATE;
  }
}

type Store = Pick<Storage, "getItem" | "setItem">;

export function loadDeckRaw(storage: Store | undefined): string | null {
  try {
    return storage?.getItem(KEY) ?? null;
  } catch {
    return null;
  }
}

/** Storage can be blocked (private window): the deck then works for this page view only. */
export function saveDeckState(storage: Store | undefined, state: DeckState): boolean {
  try {
    storage?.setItem(KEY, JSON.stringify(state));
    return storage != null;
  } catch {
    return false;
  }
}
