import { describe, expect, it } from "vitest";

import { normalizeRuntimeStatus } from "@/features/trading/api";

describe("normalizeRuntimeStatus", () => {
  it("normalizes auth, broker, and runtime health into the UI shape", () => {
    const status = normalizeRuntimeStatus({
      app: { authenticated: true },
      broker: { connected: true, status: "connected", mode: "system" },
      runtime: { websocket: { status: "connected" }, paper_runtime: { available: true } },
    });

    expect(status.appAuthenticated).toBe(true);
    expect(status.brokerStatus).toBe("connected");
    expect(status.paperAvailable).toBe(true);
  });
});
