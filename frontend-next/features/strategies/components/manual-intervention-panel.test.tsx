import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ApiClientError } from "@/lib/api/client";
import { fetchManualIntervention, fetchOptionRun, respondToManualIntervention } from "@/lib/hosted-strategies/api";
import type { ManualInterventionView, OptionRun, OptionRunDetail } from "@/lib/hosted-strategies/types";
import { ManualInterventionPanel } from "./manual-intervention-panel";

vi.mock("@/lib/hosted-strategies/api", () => ({
  fetchManualIntervention: vi.fn(), fetchOptionRun: vi.fn(), respondToManualIntervention: vi.fn(),
}));

function view(state: NonNullable<ManualInterventionView["incident"]>["state"] = "waiting"): ManualInterventionView {
  return {
    enabled: true, armed: true,
    incident: {
      incident_id: "incident-1", state, deadline: new Date(Date.now() + 60_000).toISOString(), needs_action: null,
      legs: [{ instrument_token: 1, exchange: "NFO", tradingsymbol: "TESTOPT", product: "NRML", expected: -2,
        remaining: state === "flat" || state === "resolved" ? 0 : -1 }],
    },
  };
}

function renderPanel(run?: OptionRun) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ManualInterventionPanel strategyId="setup-1" optionRunId="option-1" run={run} deepLink={!run} />
    </QueryClientProvider>,
  );
}

beforeEach(() => { vi.resetAllMocks(); });
afterEach(() => { vi.restoreAllMocks(); });

it("reads and confirms only, then refuses a confirmation if the fresh legs changed", async () => {
  const waiting = view();
  const changed = view("claimed");
  vi.mocked(fetchManualIntervention).mockResolvedValueOnce(waiting).mockResolvedValue(changed);
  const user = userEvent.setup();
  renderPanel();
  await user.click(await screen.findByRole("button", { name: "Exit now" }));
  expect(respondToManualIntervention).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Confirm exit now" }));
  expect(await screen.findByText("Exit assigned to the server")).toBeInTheDocument();
  expect(await screen.findByRole("alert")).toHaveTextContent(/intervention changed/i);
  expect(respondToManualIntervention).not.toHaveBeenCalled();
});

it("passes the incident id only on explicit confirmation and refreshes after a 409", async () => {
  const waiting = view();
  vi.mocked(fetchManualIntervention).mockResolvedValue(waiting);
  vi.mocked(respondToManualIntervention).mockImplementationOnce(async () => {
    vi.mocked(fetchManualIntervention).mockResolvedValue(view("takeover"));
    throw new ApiClientError(409, { detail: "Incident changed" });
  });
  const user = userEvent.setup();
  renderPanel();
  await user.click(await screen.findByRole("button", { name: "I'll handle it in Kite" }));
  await user.click(screen.getByRole("button", { name: "Confirm takeover" }));
  expect(await screen.findByText("You are handling it in Kite")).toBeInTheDocument();
  expect(await screen.findByRole("alert")).toHaveTextContent(/refreshed intervention status/i);
  expect(respondToManualIntervention).toHaveBeenCalledExactlyOnceWith("setup-1", "option-1", {
    action: "takeover", incident_id: "incident-1",
  });
});

it("withholds actions without a deadline or leg evidence and with a server blocker", async () => {
  vi.mocked(fetchManualIntervention).mockResolvedValue({ enabled: true, armed: true, incident: {
    incident_id: "incident-1", state: "review", needs_action: "working_broker_order",
  } });
  renderPanel();
  expect(await screen.findByText(/exit blocked.*working broker order/i)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Exit now" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Resolve flat incident" })).not.toBeInTheDocument();
});

it("offers takeover during a broker evidence outage with an active deadline", async () => {
  const waiting = view();
  waiting.incident = { ...waiting.incident!, needs_action: "evidence_unavailable", legs: undefined };
  vi.mocked(fetchManualIntervention).mockResolvedValue(waiting);
  vi.mocked(respondToManualIntervention).mockResolvedValue(view("takeover"));
  const user = userEvent.setup();
  renderPanel();
  await user.click(await screen.findByRole("button", { name: "I'll handle it in Kite" }));
  expect(screen.queryByRole("button", { name: "Exit now" })).not.toBeInTheDocument();
  expect(respondToManualIntervention).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Confirm takeover" }));
  await waitFor(() => expect(respondToManualIntervention).toHaveBeenCalledExactlyOnceWith("setup-1", "option-1", {
    action: "takeover", incident_id: "incident-1",
  }));
});

it("keeps takeover but not Exit now while waiting once the run is no longer armed", async () => {
  vi.mocked(fetchManualIntervention).mockResolvedValue({ ...view(), armed: false });
  renderPanel();
  expect(await screen.findByRole("button", { name: "I'll handle it in Kite" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Exit now" })).not.toBeInTheDocument();
});

it("uses the server clock for takeover even when the browser is fifteen minutes ahead", async () => {
  const waiting = view();
  waiting.observed_at = new Date().toISOString();
  vi.spyOn(Date, "now").mockReturnValue(Date.parse(waiting.observed_at) + 900_000);
  vi.mocked(fetchManualIntervention).mockResolvedValue(waiting);
  vi.mocked(respondToManualIntervention).mockResolvedValue(view("takeover"));
  const user = userEvent.setup();
  renderPanel();
  expect(await screen.findByText(/60s remaining/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "I'll handle it in Kite" }));
  await user.click(screen.getByRole("button", { name: "Confirm takeover" }));
  await waitFor(() => expect(respondToManualIntervention).toHaveBeenCalledTimes(1));
});

it("offers audited resolution only on verified flat and displays the resolved state", async () => {
  vi.mocked(fetchManualIntervention).mockResolvedValue(view("flat"));
  vi.mocked(respondToManualIntervention).mockImplementationOnce(async () => {
    const resolved = view("resolved");
    vi.mocked(fetchManualIntervention).mockResolvedValue(resolved);
    return resolved;
  });
  const user = userEvent.setup();
  renderPanel();
  await user.click(await screen.findByRole("button", { name: "Resolve flat incident" }));
  await user.click(screen.getByRole("button", { name: "Confirm resolution" }));
  expect(await screen.findByText("Resolved")).toBeInTheDocument();
  expect(respondToManualIntervention).toHaveBeenCalledExactlyOnceWith("setup-1", "option-1", {
    action: "resolve", incident_id: "incident-1",
  });
  expect(screen.queryByRole("button", { name: "Arm manual intervention" })).not.toBeInTheDocument();
});

it("expires an already-open exit confirmation while the browser is waiting", async () => {
  const data = view();
  vi.mocked(fetchManualIntervention).mockResolvedValue(data);
  const user = userEvent.setup();
  renderPanel();
  await user.click(await screen.findByRole("button", { name: "Exit now" }));
  const confirm = screen.getByRole("button", { name: "Confirm exit now" });
  expect(confirm).toBeEnabled();
  vi.spyOn(Date, "now").mockReturnValue(Date.parse(data.incident!.deadline!) + 1);
  await user.click(confirm);
  await waitFor(() => expect(confirm).toBeDisabled());
  expect(respondToManualIntervention).not.toHaveBeenCalled();
});

const run: OptionRun = {
    option_run_id: "option-1", status: "entered", structure_generation: 1, structure_digest: "first",
    coverage: "known", protective_exit_unresolved: false, protection_owner: null, repairable: false,
    underlying: "TEST", expiry: "2026-12-31", product: "NRML", legs: [],
};

it("fails closed if the option generation changes during arming", async () => {
  vi.mocked(fetchManualIntervention).mockResolvedValue({ enabled: true, armed: false, incident: null });
  vi.mocked(fetchOptionRun).mockResolvedValue({ run: { ...run, structure_generation: 2, structure_digest: "changed" } } as OptionRunDetail);
  const user = userEvent.setup();
  renderPanel(run);
  await user.click(await screen.findByRole("button", { name: "Arm manual intervention" }));
  await user.click(screen.getByRole("button", { name: "Confirm arm" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/option run changed/i);
  expect(respondToManualIntervention).not.toHaveBeenCalled();
});

it("posts the generation and digest reviewed at confirmation", async () => {
  const adjusted = { ...run, structure_generation: 2, structure_digest: "second" };
  vi.mocked(fetchManualIntervention).mockResolvedValue({ enabled: true, armed: false, incident: null, rearm_required: true });
  vi.mocked(fetchOptionRun).mockResolvedValue({ run: adjusted } as OptionRunDetail);
  vi.mocked(respondToManualIntervention).mockResolvedValue({ enabled: true, armed: true, incident: null });
  const user = userEvent.setup();
  renderPanel(adjusted);
  expect(await screen.findByText("Review new generation")).toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: "Arm manual intervention" }));
  await user.click(screen.getByRole("button", { name: "Confirm arm" }));
  await waitFor(() => expect(respondToManualIntervention).toHaveBeenCalledExactlyOnceWith("setup-1", "option-1", {
    action: "arm", expected_generation: 2, expected_structure_digest: "second",
  }));
});
