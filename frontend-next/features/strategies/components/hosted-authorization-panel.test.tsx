import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HostedAuthorizationPanel } from "./hosted-authorization-panel";
import type {
  AuthorizationStatus,
  HostedStrategy,
  HostedVersion,
  PolicySnapshot,
} from "@/lib/hosted-strategies/types";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

vi.mock("@/lib/hosted-strategies/api", () => ({
  fetchAuthorization: vi.fn(),
  fetchExecutionGrants: vi.fn(),
  fetchAdmissionPolicy: vi.fn(),
  setAuthorizationMode: vi.fn(),
  issueExecutionGrant: vi.fn(),
  revokeExecutionGrant: vi.fn(),
  saveAdmissionPolicy: vi.fn(),
}));

import {
  fetchAdmissionPolicy,
  fetchAuthorization,
  fetchExecutionGrants,
  issueExecutionGrant,
  revokeExecutionGrant,
  saveAdmissionPolicy,
  setAuthorizationMode,
} from "@/lib/hosted-strategies/api";
import { toast } from "sonner";

const POLICY: PolicySnapshot = {
  admission: {
    account_id: "kite:paper",
    allocation_inr: null,
    daily_loss_budget_inr: null,
  },
  protection: { stale_exit_policy: "none", max_duration_s: 21600, progress_deadline_s: 600 },
};

function strategy(): HostedStrategy {
  return {
    strategy_id: "s-1",
    owner_id: "app:admin",
    name: "opening range",
    template_id: "hosted:s-1",
    description: null,
    default_execution_mode: "paper",
    default_job_kind: "finite",
    default_account_scope: "kite:paper",
    max_duration_s: 21600,
    progress_deadline_s: 600,
    stale_exit_policy: "none",
    authorization_mode: "approval_based",
    status: "active",
    created_at: null,
    updated_at: null,
  };
}

const VERSIONS: HostedVersion[] = [
  {
    version_id: "v-1",
    strategy_id: "s-1",
    version: 1,
    source: "def main(ctx):\n    return 0\n",
    source_sha256: "a".repeat(64),
    parameters_schema: {},
    capabilities_snapshot: {},
    created_by: "app:admin",
    created_at: null,
  },
];

function status(overrides: Partial<AuthorizationStatus> = {}): AuthorizationStatus {
  return {
    strategy_id: "s-1",
    authorization_mode: "approval_based",
    active_grant: null,
    policy_snapshot: POLICY,
    policy_hash: "b".repeat(64),
    policy_concrete: false,
    grant_usable: false,
    blocking_reasons: [],
    evaluated_at: null,
    ...overrides,
  };
}

function renderPanel(versions: HostedVersion[] = VERSIONS, environment = "paper") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <HostedAuthorizationPanel
        strategy={{ ...strategy(), default_execution_mode: environment }}
        versions={versions}
        options={{
          account_scopes: ["kite:paper"],
          execution_modes: environment === "live" ? ["paper", "live"] : ["paper"],
          job_kinds: ["finite"],
          stale_exit_policies: ["none"],
          hosted_execution_only: true,
        }}
      />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(fetchAuthorization).mockResolvedValue(status());
  vi.mocked(fetchExecutionGrants).mockResolvedValue([]);
  vi.mocked(fetchAdmissionPolicy).mockResolvedValue(null);
  vi.mocked(setAuthorizationMode).mockResolvedValue({
    strategy_id: "s-1",
    authorization_mode: "autonomous",
    previous_mode: "approval_based",
    changed: true,
  });
  vi.mocked(saveAdmissionPolicy).mockResolvedValue({
    strategy_id: "s-1",
    account_id: "kite:paper",
    allocation_inr: 100000,
    daily_loss_budget_inr: null,
    updated_by: "app:admin",
  });
  vi.mocked(issueExecutionGrant).mockResolvedValue({
    grant_id: "g-1",
    owner_id: "app:admin",
    strategy_id: "s-1",
    canonical_strategy_id: "s-1",
    version_id: "v-1",
    version_number: 1,
    source_sha256: "a".repeat(64),
    account_id: "kite:paper",
    execution_environment: "paper",
    policy_hash: "b".repeat(64),
    policy_snapshot: POLICY,
    issued_by: "app:admin",
    issued_at: "2026-09-23T04:00:00+00:00",
    expires_at: null,
    status: "active",
    revoked_by: null,
    revoked_at: null,
    revocation_reason: null,
    superseded_by: null,
    superseded_at: null,
    supersession_reason: null,
    request_key: "internal-key",
    content_sha256: "d".repeat(64),
    created_at: null,
    idempotent: false,
  });
  vi.mocked(revokeExecutionGrant).mockResolvedValue({
    grant: {
      grant_id: "g-1",
      owner_id: "app:admin",
      strategy_id: "s-1",
      canonical_strategy_id: "s-1",
      version_id: "v-1",
      version_number: 1,
      source_sha256: "a".repeat(64),
      account_id: "kite:paper",
      execution_environment: "paper",
      policy_hash: "b".repeat(64),
      policy_snapshot: POLICY,
      issued_by: "app:admin",
      issued_at: "2026-09-23T04:00:00+00:00",
      expires_at: null,
      status: "revoked",
      revoked_by: "app:admin",
      revoked_at: "2026-09-23T05:00:00+00:00",
      revocation_reason: null,
      superseded_by: null,
      superseded_at: null,
      supersession_reason: null,
      request_key: "internal-key",
      content_sha256: "d".repeat(64),
      created_at: null,
      idempotent: false,
    },
    revoked_at: "2026-09-23T05:00:00+00:00",
  });
});

describe("hosted authorization panel", () => {
  it("sends a supported setup loss stop only after explicit live-grant opt-in", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", setup_loss_stop_supported: true }));
    const user = userEvent.setup();
    renderPanel([{ ...VERSIONS[0], capabilities_snapshot: { capabilities: { trade: true } }, risk_policy: null }], "live");
    const stop = await screen.findByRole("checkbox", { name: "Enable automatic setup loss stop" });
    expect(stop).not.toBeChecked();
    expect(issueExecutionGrant).not.toHaveBeenCalled();
    await user.click(stop);
    expect(screen.getByRole("button", { name: "Allow with real money" })).toBeDisabled();
    await user.type(screen.getByLabelText("Money for this strategy (₹)"), "1000");
    await user.type(screen.getByLabelText("Stop buying for the day after losing (₹)"), "0");
    await user.click(screen.getByRole("button", { name: "Allow with real money" }));
    await waitFor(() => expect(issueExecutionGrant).toHaveBeenCalledWith("s-1", expect.objectContaining({
      setup_loss_stop: true, execution_environment: "live",
    })));
    expect(saveAdmissionPolicy).toHaveBeenCalledWith("s-1", { allocation_inr: 1000, daily_loss_budget_inr: 0 });
  });

  it("requires an explicit shared funding opt-in and sends no setup allocation update", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", shared_options_version_ids: ["v-1"] }));
    renderPanel([{ ...VERSIONS[0], capabilities_snapshot: { capabilities: { trade: true } },
      risk_policy: { allowed_structure_families: ["vertical_spread"] } }]);
    const user = userEvent.setup();
    const shared = await screen.findByRole("checkbox", { name: "Use shared options funds" });
    expect(shared).not.toBeChecked();
    expect(issueExecutionGrant).not.toHaveBeenCalled();
    await user.click(shared);
    expect(screen.getByRole("button", { name: /^allow$/i })).toBeDisabled();
    await user.type(screen.getByLabelText("Shared options trading budget (₹)"), "5000");
    await user.type(screen.getByLabelText("Investing reserve (₹)"), "1000");
    await user.type(screen.getByLabelText("Cash buffer (₹)"), "0");
    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    await waitFor(() => expect(issueExecutionGrant).toHaveBeenCalledWith("s-1", expect.objectContaining({
      shared_options_funding: { policy_version: 1, trading_budget_inr: 5000, investing_reserve_inr: 1000, cash_buffer_inr: 0 },
    })));
    expect(saveAdmissionPolicy).not.toHaveBeenCalled();
    expect(setAuthorizationMode).not.toHaveBeenCalled();
  });

  it("clears only the retained limits after separate confirmation and waits for a new opt-in", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", shared_options_version_ids: ["v-1"] }));
    const saved = { strategy_id: "s-1", account_id: "kite:paper", allocation_inr: 1000,
      daily_loss_budget_inr: null, has_legacy_gross_limit: false, updated_by: "app:admin" };
    vi.mocked(fetchAdmissionPolicy).mockResolvedValue(saved);
    vi.mocked(saveAdmissionPolicy).mockImplementationOnce(async () => {
      const cleared = { ...saved, allocation_inr: null };
      vi.mocked(fetchAdmissionPolicy).mockResolvedValue(cleared);
      return cleared;
    });
    renderPanel([{ ...VERSIONS[0], capabilities_snapshot: { capabilities: { trade: true } },
      risk_policy: { allowed_structure_families: ["vertical_spread"] } }]);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Clear saved individual limits" }));
    expect(screen.getByText(/invalidates any permission/i)).toBeInTheDocument();
    expect(saveAdmissionPolicy).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm clear limits" }));
    expect(await screen.findByRole("checkbox", { name: "Use shared options funds" })).not.toBeChecked();
    expect(saveAdmissionPolicy).toHaveBeenCalledExactlyOnceWith("s-1", { allocation_inr: null });
    expect(issueExecutionGrant).not.toHaveBeenCalled();
    expect(revokeExecutionGrant).not.toHaveBeenCalled();
  });

  it("keeps a legacy gross cap when the selected version supports shared funds", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", shared_options_version_ids: ["v-1"] }));
    vi.mocked(fetchAdmissionPolicy).mockResolvedValue({ strategy_id: "s-1", account_id: "kite:paper", allocation_inr: 6000,
      daily_loss_budget_inr: null, has_legacy_gross_limit: true, updated_by: "app:admin" });
    renderPanel([{ ...VERSIONS[0], capabilities_snapshot: { capabilities: { trade: true } },
      risk_policy: { allowed_structure_families: ["vertical_spread"] } }]);
    expect(await screen.findByText(/legacy gross limit prevents switching/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear saved individual limits" })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Use shared options funds" })).not.toBeInTheDocument();
    expect(saveAdmissionPolicy).not.toHaveBeenCalled();
  });

  it("says a version that cannot trade has nothing for anyone to approve", async () => {
    renderPanel();
    expect(
      await screen.findByTestId("authorization-no-trade-capability"),
    ).toHaveTextContent(/will never place an order/i);
  });

  it("does not add the notice for a version that can trade", async () => {
    renderPanel([
      {
        ...VERSIONS[0],
        // The shape the server really stores: the flags are nested.
        capabilities_snapshot: { schema_version: 2, capabilities: { data: true, trade: true, notify: false } },
      },
    ]);
    await waitFor(() => expect(screen.getByTestId("grant-summary")).toBeInTheDocument());
    expect(screen.queryByTestId("authorization-no-trade-capability")).toBeNull();
  });

  it("issues nothing merely because the page rendered", async () => {
    renderPanel();
    await waitFor(() => expect(screen.getByText(/ask me each time/i)).toBeInTheDocument());
    expect(issueExecutionGrant).not.toHaveBeenCalled();
    expect(setAuthorizationMode).not.toHaveBeenCalled();
    expect(saveAdmissionPolicy).not.toHaveBeenCalled();
  });

  it("asks the owner for real limits and states exactly what a grant authorizes", async () => {
    renderPanel();
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByTestId("grant-summary")).toBeInTheDocument());

    // Without limits the button refuses: the platform never invents capital.
    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/set the money/i));
    expect(issueExecutionGrant).not.toHaveBeenCalled();

    await user.type(screen.getByLabelText(/money for this strategy/i), "100000");
    await waitFor(() =>
      expect(screen.getByTestId("grant-summary")).toHaveTextContent(/money for this strategy ₹1,00,000/),
    );
    expect(screen.getByTestId("grant-summary")).toHaveTextContent(/version 1 of opening range/);
    expect(screen.getByTestId("grant-summary")).toHaveTextContent(/Practice/);

    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    await waitFor(() => expect(setAuthorizationMode).toHaveBeenCalled());
    await waitFor(() => expect(saveAdmissionPolicy).toHaveBeenCalledWith("s-1", { allocation_inr: 100000 }));
    await waitFor(() =>
      expect(issueExecutionGrant).toHaveBeenCalledWith(
        "s-1",
        expect.objectContaining({
          version_id: "v-1",
          execution_environment: "paper",
          idempotency_key: expect.stringMatching(/^grant-/),
        }),
      ),
    );
  });

  it("shows an active grant with what it is bound to and revokes on confirmation", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(
      status({
        authorization_mode: "autonomous",
        policy_concrete: true,
        grant_usable: true,
        active_grant: {
          grant_id: "g-1",
          owner_id: "app:admin",
          strategy_id: "s-1",
          canonical_strategy_id: "s-1",
          version_id: "v-1",
          version_number: 1,
          source_sha256: "a".repeat(64),
          account_id: "kite:paper",
          execution_environment: "paper",
          policy_hash: "b".repeat(64),
          policy_snapshot: {
            admission: { ...POLICY.admission!, allocation_inr: 100000 },
            protection: POLICY.protection,
          },
          issued_by: "app:admin",
          issued_at: "2026-09-23T04:00:00+00:00",
          expires_at: null,
          status: "active",
          revoked_by: null,
          revoked_at: null,
          revocation_reason: null,
          superseded_by: null,
          superseded_at: null,
          supersession_reason: null,
          request_key: "internal-key",
          content_sha256: "d".repeat(64),
          created_at: null,
          idempotent: false,
        },
      }),
    );
    renderPanel();
    expect(await screen.findByText(/allowed to trade by itself within/i)).toBeInTheDocument();
    expect(screen.getByText("₹1,00,000")).toBeInTheDocument();
    // Revocation is never described as cancelling an in-flight order.
    expect(screen.getByText(/does not cancel orders already at Kite/i)).toBeInTheDocument();

    const user = userEvent.setup();
    // Limits can be changed without stopping first; the saved numbers are the start.
    expect(screen.queryByLabelText(/money for this strategy/i)).toBeNull();
    await user.click(screen.getByRole("button", { name: /change money/i }));
    expect(screen.getByLabelText(/money for this strategy/i)).toBeInTheDocument();
    expect(revokeExecutionGrant).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: /stop trading by itself/i }));
    await user.click(screen.getByRole("button", { name: /stop trading by itself/i }));
    await waitFor(() =>
      expect(revokeExecutionGrant).toHaveBeenCalledWith("s-1", { grant_id: "g-1", reason: null }),
    );
  });
});
