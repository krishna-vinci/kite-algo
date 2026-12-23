import { createHash } from "node:crypto";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { parseSdkFile } from "./sdk-import";
import { SdkImportPanel } from "./sdk-import-panel";
import { SdkDraftGuide } from "./sdk-draft-guide";
import { ApiClientError } from "@/lib/api/client";
import {
  checkSourceReadiness,
  createHostedStrategy,
  createHostedVersion,
  fetchHostedOptions,
  fetchHostedVersions,
  issueExecutionGrant,
  runHostedStrategy,
  saveHostedSchedule,
} from "@/lib/hosted-strategies/api";

vi.mock("@/lib/hosted-strategies/api", () => ({
  checkSourceReadiness: vi.fn(),
  createHostedStrategy: vi.fn(),
  createHostedVersion: vi.fn(),
  fetchHostedOptions: vi.fn(),
  fetchHostedStrategies: vi.fn(),
  fetchHostedVersions: vi.fn(),
  issueExecutionGrant: vi.fn(),
  runHostedStrategy: vi.fn(),
  saveHostedSchedule: vi.fn(),
}));

const SOURCE = "def main(ctx):\n    return 0\n";
const BODY = {
  target: "hosted",
  source: SOURCE,
  parameters_schema: {},
  capabilities: { data: true, trade: false, notify: false },
  risk_policy: null,
};
const hash = (text: string) => createHash("sha256").update(text).digest("hex");

function wrap(body: unknown = BODY, extra: Record<string, unknown> = {}) {
  const payload = JSON.stringify(body);
  return JSON.stringify({ format: "kite-algo/v1", payload, sha256: hash(payload), ...extra });
}

const VERSION = {
  version_id: "v-1",
  strategy_id: "s-1",
  version: 1,
  source: SOURCE,
  source_sha256: hash(SOURCE),
  parameters_schema: {},
  capabilities_snapshot: { capabilities: BODY.capabilities },
  created_by: "owner",
  created_at: null,
};

async function choose() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SdkImportPanel
        classify={(source) => ({ kind: "ready", source, result: {
          imports: { available: [], optional_available: [] },
        } as never })}
      />
    </QueryClientProvider>,
  );
  const text = wrap();
  const file = new File([text], "demo.kite.json");
  Object.defineProperty(file, "text", { value: () => Promise.resolve(text) });
  fireEvent.change(screen.getByLabelText("Choose a .kite.json file"), { target: { files: [file] } });
  const button = await screen.findByRole("button", { name: "Save imported version to Practice" });
  await waitFor(() => expect(button).toBeEnabled());
  return button;
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(checkSourceReadiness).mockResolvedValue({} as never);
  vi.mocked(fetchHostedOptions).mockResolvedValue({
    account_scopes: ["kite:paper"],
    execution_modes: ["paper"],
    job_kinds: ["finite"],
    stale_exit_policies: ["none"],
    hosted_execution_only: true,
  });
  vi.mocked(createHostedStrategy).mockResolvedValue({ strategy_id: "s-1" } as never);
  vi.mocked(createHostedVersion).mockResolvedValue(VERSION);
});

describe("parseSdkFile", () => {
  it("accepts an exact file", async () => {
    await expect(parseSdkFile(wrap())).resolves.toMatchObject({ source: SOURCE, risk_policy: null });
  });

  it.each([
    ["not JSON", "{"],
    ["extra outer field", wrap(BODY, { note: "x" })],
    ["wrong digest", wrap(BODY, { sha256: "0".repeat(64) })],
    ["extra payload field", wrap({ ...BODY, env: {} })],
    ["extra permission", wrap({ ...BODY, capabilities: { ...BODY.capabilities, admin: true } })],
    ["non-boolean permission", wrap({ ...BODY, capabilities: { ...BODY.capabilities, trade: 1 } })],
    ["array schema", wrap({ ...BODY, parameters_schema: [] })],
    ["other target", wrap({ ...BODY, target: "worker" })],
  ])("rejects %s", async (_label, text) => {
    await expect(parseSdkFile(text)).rejects.toThrow();
  });
});

it("copies the local SDK steps without submitting the surrounding form", async () => {
  const writeText = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("blocked"));
  const submit = vi.fn((event) => event.preventDefault());
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  try {
    render(<form onSubmit={submit}><SdkDraftGuide /></form>);
    fireEvent.click(screen.getByText("Create a review file with the Python SDK"));
    const copy = screen.getByRole("button", { name: "Copy commands" });
    fireEvent.click(copy);
    expect(await screen.findByText("Commands copied.")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith(screen.getByRole("region", { name: /Commands to create/ }).textContent);
    fireEvent.click(copy);
    expect(await screen.findByText(/Copy was blocked/)).toBeInTheDocument();
    expect(submit).not.toHaveBeenCalled();
  } finally {
    vi.unstubAllGlobals();
  }
});

describe("SdkImportPanel", () => {
  it("saves only, sending the file identity, and shows a receipt", async () => {
    fireEvent.click(await choose());
    expect(await screen.findByText("Version ID: v-1")).toBeInTheDocument();
    expect(createHostedStrategy).toHaveBeenCalledWith(expect.objectContaining({ execution_mode: "paper" }));
    expect(createHostedVersion).toHaveBeenCalledWith(
      "s-1",
      expect.objectContaining({ sdk_payload: JSON.stringify(BODY), sdk_sha256: hash(JSON.stringify(BODY)) }),
    );
    for (const action of [runHostedStrategy, saveHostedSchedule, issueExecutionGrant]) {
      expect(action).not.toHaveBeenCalled();
    }
  });

  it("never attaches to an existing setup on a name collision", async () => {
    // The constructor shape is not under test: only the class and status matter.
    vi.mocked(createHostedStrategy).mockRejectedValue(
      Object.assign(Object.create(ApiClientError.prototype), { status: 409 }),
    );
    fireEvent.click(await choose());
    expect(await screen.findByText(/already taken/)).toBeInTheDocument();
    expect(createHostedVersion).not.toHaveBeenCalled();
    expect(fetchHostedVersions).not.toHaveBeenCalled();
  });

  it("recovers a lost response by reading the version back", async () => {
    vi.mocked(createHostedVersion).mockRejectedValue(new Error("lost"));
    vi.mocked(fetchHostedVersions).mockResolvedValue({ versions: [VERSION] });
    fireEvent.click(await choose());
    expect(await screen.findByText("Version ID: v-1")).toBeInTheDocument();
    expect(createHostedVersion).toHaveBeenCalledTimes(1);
  });

  it("reads back before retrying after an unconfirmed save", async () => {
    vi.mocked(createHostedVersion).mockRejectedValue(new Error("lost"));
    vi.mocked(fetchHostedVersions).mockRejectedValueOnce(new Error("offline"));
    const button = await choose();
    fireEvent.click(button);
    await waitFor(() => expect(fetchHostedVersions).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(button).toHaveTextContent("Save imported version"));
    await waitFor(() => expect(button).toBeEnabled());
    vi.mocked(fetchHostedVersions).mockResolvedValue({ versions: [VERSION] });
    fireEvent.click(button);
    expect(await screen.findByText("Version ID: v-1")).toBeInTheDocument();
    expect(createHostedStrategy).toHaveBeenCalledTimes(1);
    expect(createHostedVersion).toHaveBeenCalledTimes(1);
  });
});
