import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Delivery } from "@/features/assistant/components/delivery";

const ROOT = "/api/assistant/delivery";
const NOW = "2026-12-21T04:42:00Z";
const reply = (body: unknown, status = 200) => Promise.resolve(new Response(status === 204 ? null : JSON.stringify(body), { status }));

const off = { active: false, version: 0, status: "Off", settings: null, channels: [{ id: "c1", name: "phone" }], unread: 0, events: [], digests: [] };
const settings = { channel_id: null, interrupt: "none", schedule: { morning: "08:45" }, quiet: null, expires_on: "2999-01-01" };
const on = { ...off, active: true, version: 1, status: "Ready", settings };
const preview = {
  preview_id: "p1", expires_at: "2999-01-01T00:00:00Z", version: 0, settings: { ...settings, channel_id: "c1", channel_name: "phone" },
  channels: ["in_app", "ntfy"], next_digests: [{ slot: "morning", at: NOW }], description: ["A morning digest at 08:45 IST."],
  sample: { subject: "Morning digest", body: "1 update" },
};

type Route = (url: string, init: RequestInit) => Promise<Response> | undefined;
function mockApi(state: object, route: Route = () => undefined) {
  const f = vi.fn((url: string, init: RequestInit = {}) => route(url, init) ?? (url === ROOT && !init.method ? reply(state) : reply({}, 500)));
  vi.stubGlobal("fetch", f);
  return f;
}
const calls = (f: ReturnType<typeof mockApi>, url: string, method: string) => f.mock.calls.filter(([u, i]) => u === url && i?.method === method);
const sent = (call: unknown[]) => JSON.parse((call[1] as RequestInit).body as string);

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Delivery", () => {
  it("renders nothing when the feature is off on the server", async () => {
    const f = mockApi({}, () => reply({ detail: "Not found" }, 404));
    const view = render(<Delivery />);
    await waitFor(() => expect(f).toHaveBeenCalled());
    await waitFor(() => expect(view.container.innerHTML).toBe(""));
  });

  it("previews all five choices and saves only on Confirm; a change drops the preview", async () => {
    const f = mockApi(off, (url) =>
      url === `${ROOT}/preview` ? reply(preview) : url === `${ROOT}/confirm` ? reply({ ...on, settings: preview.settings }) : undefined,
    );
    const user = userEvent.setup();
    render(<Delivery />);
    await user.click(await screen.findByRole("button", { name: "Set up" }));
    expect(screen.queryByLabelText("Push")).toBeNull(); // hidden until a channel is chosen
    await user.selectOptions(screen.getByLabelText("Send to"), "c1");
    await user.click(screen.getByLabelText("Morning"));
    const ends = new Date(Date.now() + 30 * 86_400_000).toISOString().slice(0, 10); // inside the input's allowed range
    fireEvent.change(screen.getByLabelText("Ends after"), { target: { value: ends } });
    await user.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByText(preview.description[0])).toBeTruthy();
    expect(screen.getByText("Sample push (not sent)")).toBeTruthy();
    expect(sent(calls(f, `${ROOT}/preview`, "POST")[0])).toEqual({
      channel_id: "c1", interrupt: "explicit", schedule: { morning: "08:45" }, quiet: { start: "21:00", end: "07:00" }, expires_on: ends,
    });
    await user.click(screen.getByLabelText("Evening"));
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
    expect(calls(f, `${ROOT}/confirm`, "POST")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Preview" }));
    await user.click(await screen.findByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/Push to phone/)).toBeTruthy();
    expect(sent(calls(f, `${ROOT}/confirm`, "POST")[0])).toEqual({ preview_id: "p1" });
  });

  it("asks for a new preview after a 409 or an expired preview", async () => {
    let expiresAt = "2000-01-01T00:00:00Z";
    const f = mockApi(off, (url) =>
      url === `${ROOT}/preview` ? reply({ ...preview, expires_at: expiresAt }) : url === `${ROOT}/confirm` ? reply({ detail: "Settings changed." }, 409) : undefined,
    );
    const user = userEvent.setup();
    render(<Delivery />);
    await user.click(await screen.findByRole("button", { name: "Set up" }));
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await user.click(await screen.findByRole("button", { name: "Confirm" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/expired/);
    expect(calls(f, `${ROOT}/confirm`, "POST")).toHaveLength(0);
    expect(sent(calls(f, `${ROOT}/preview`, "POST")[0])).toMatchObject({ channel_id: null, interrupt: "none", schedule: {}, quiet: null });

    expiresAt = "2999-01-01T00:00:00Z";
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await user.click(await screen.findByRole("button", { name: "Confirm" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Settings changed.*Preview again/);
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  });

  it("links only to app paths, opens saved results and marks the shown revision read", async () => {
    const link = (href: string, label: string) => ({ ref: label, label, href });
    const event = {
      id: "e1", kind: "screen", summary: "INFY results published", explicit: false, revision: 2, unread: true, updated_at: NOW,
      links: [link("/strategies/s1", "Strategy"), link("//evil.test/x", "Protocol relative"), link("javascript:alert(1)", "Script"),
        link("/\\evil.test", "Backslash"), link("/\t/evil.test", "Tab"), link("https://evil.test", "External"), link("/api/assistant/history", "Api"),
        link("/assistant?tab=workflows&run=r1", "Result")],
    };
    const digest = { id: "d1", slot: "morning", logical_at: NOW, title: "Morning digest", total: 3, items: [{ ...event, id: "e2", summary: "Digest item", links: [] }] };
    const f = mockApi({ ...on, unread: 1, events: [event], digests: [digest] }, (url) =>
      url === `${ROOT}/read` ? reply(null, 204)
      : url === "/api/assistant/workflows/runs/r1" ? reply({ id: "r1", logical_at: NOW, recipe: { title: "Screen" }, result: { summary: "Saved body" } })
      : undefined,
    );
    const user = userEvent.setup();
    render(<Delivery />);

    expect((await screen.findByRole("link", { name: "Strategy" })).getAttribute("href")).toBe("/strategies/s1");
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(screen.getByText("Script").closest("a")).toBeNull();
    expect(screen.getByText("2 more")).toBeTruthy();

    await user.click(screen.getByText("5 more links"));
    await user.click(screen.getByRole("button", { name: "Result" }));
    expect(await screen.findByText("Saved body")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Mark read: INFY results published" }));
    await waitFor(() => expect(calls(f, `${ROOT}/read`, "POST")).toHaveLength(1));
    expect(sent(calls(f, `${ROOT}/read`, "POST")[0])).toEqual({ event_id: "e1", revision: 2 });
  });

  it("turns off only after a second click", async () => {
    let state: object = on;
    const f = mockApi(on, (url, init) => {
      if (url !== ROOT) return undefined;
      if (init.method !== "DELETE") return reply(state);
      state = off;
      return reply(null, 204);
    });
    const user = userEvent.setup();
    render(<Delivery />);
    await user.click(await screen.findByRole("button", { name: "Turn off" }));
    expect(calls(f, ROOT, "DELETE")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Confirm turn off" }));
    expect(await screen.findByRole("button", { name: "Set up" })).toBeTruthy();
    expect(calls(f, ROOT, "DELETE")[0][1]?.headers).toMatchObject({ "X-Kite-Assistant": "1" });
  });
});
