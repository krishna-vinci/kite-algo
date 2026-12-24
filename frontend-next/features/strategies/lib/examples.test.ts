import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { NIFTY_TREND, OPTIONS_READY_MADE } from "./examples";

const folder = resolve(process.cwd(), "../examples/hosted_platform");

describe("ready-made strategies", () => {
  it("offers exactly the tested Nifty trend file", () => {
    expect(NIFTY_TREND.source).toBe(readFileSync(resolve(folder, "nifty_trend.py"), "utf8"));
    expect(NIFTY_TREND.schema).toEqual(
      JSON.parse(readFileSync(resolve(folder, "nifty_trend.schema.json"), "utf8")),
    );
  });

  it("bundles the tested ready-made options source and schema", () => {
    expect(OPTIONS_READY_MADE.source).toBe(readFileSync(resolve(folder, "options_ready_made.py"), "utf8"));
    expect(OPTIONS_READY_MADE.schema).toEqual(
      JSON.parse(readFileSync(resolve(folder, "options_ready_made.schema.json"), "utf8")),
    );
  });
});
