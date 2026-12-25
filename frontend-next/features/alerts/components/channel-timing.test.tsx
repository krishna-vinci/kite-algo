import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { ChannelTiming, describeTiming } from "./channel-timing";
import { setAlertsChannelPreferences } from "@/features/alerts/api";
import type { AlertsChannel } from "@/features/alerts/types";

vi.mock("@/features/alerts/api", () => ({ setAlertsChannelPreferences: vi.fn() }));

const channel: AlertsChannel = {
  channel_id: "c1", name: "phone", provider: "telegram", destination: { preferences: { daily_at: "18:00" } },
  secret_env: "T", enabled: true, created_at: null,
};

it("says in one line when a destination is messaged", () => {
  expect(describeTiming({})).toBe("Messages right away");
  expect(describeTiming({ quiet_from: "22:00", quiet_to: "07:00", daily_at: "18:00", strategy: "problems" }))
    .toBe("Normal messages once a day at 18:00 · quiet from 22:00 to 07:00 · strategy failures");
});

it("saves only what is switched on, and stays open with the reason when refused", async () => {
  vi.mocked(setAlertsChannelPreferences).mockRejectedValueOnce(new Error("Pick another time.")).mockResolvedValueOnce({ ok: true, channel });
  const onClose = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><ChannelTiming channel={channel} scope="owner" onClose={onClose} /></QueryClientProvider>);
  fireEvent.click(screen.getByLabelText("One message a day for normal alerts"));
  fireEvent.click(screen.getByLabelText("Quiet hours"));
  fireEvent.change(screen.getByLabelText("Quiet from"), { target: { value: "21:30" } });
  fireEvent.change(screen.getByLabelText("News about strategies"), { target: { value: "problems" } });
  fireEvent.click(screen.getByRole("button", { name: "Save times" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Save times" }));
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  const [id, preferences, scope] = vi.mocked(setAlertsChannelPreferences).mock.calls[1];
  expect([id, scope]).toEqual(["c1", "owner"]);
  expect(JSON.parse(JSON.stringify(preferences))).toEqual({ quiet_from: "21:30", quiet_to: "07:00", strategy: "problems" });
});
