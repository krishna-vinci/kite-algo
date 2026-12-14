import { parseColumnSet, parseUnderlying, parseWindow, type ColumnSet } from "@/features/options/lib/chain-model";

export type OptionsView = {
  underlying: ReturnType<typeof parseUnderlying>;
  /** Null until the owner picks one; the page then uses the first useful expiry. */
  expiry: string | null;
  cols: ColumnSet;
  window: number;
  /** True when the URL names the window; otherwise the page picks one that fits the screen. */
  windowSet: boolean;
  /** The right-hand column shows the builder instead of the charts. */
  builder: boolean;
};

const DATE = /^\d{4}-\d{2}-\d{2}$/;

/** `?underlying=BANKNIFTY&expiry=2026-12-17&cols=oi&window=15`. */
export function parseOptionsView(search: URLSearchParams): OptionsView {
  const expiry = search.get("expiry");
  return {
    underlying: parseUnderlying(search.get("underlying")),
    expiry: expiry && DATE.test(expiry) ? expiry : null,
    cols: parseColumnSet(search.get("cols")),
    window: parseWindow(search.get("window")),
    windowSet: search.has("window"),
    builder: search.get("builder") === "1",
  };
}

/** Defaults stay out of the URL. */
export function writeOptionsView(current: URLSearchParams, view: OptionsView): URLSearchParams {
  const next = new URLSearchParams(current);
  const put = (key: string, value: string | null, isDefault: boolean) => {
    if (value == null || isDefault) next.delete(key);
    else next.set(key, value);
  };
  put("underlying", view.underlying, view.underlying === "NIFTY");
  put("expiry", view.expiry, view.expiry == null);
  put("cols", view.cols, view.cols === "basic");
  // An explicit choice stays in the URL, even when it equals the default.
  put("window", String(view.window), !view.windowSet);
  put("builder", "1", !view.builder);
  return next;
}
