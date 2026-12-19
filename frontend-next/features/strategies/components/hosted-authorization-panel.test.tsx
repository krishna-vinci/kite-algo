import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { SetupRisk } from "@/lib/owner/strategies-v2";
import { HostedAuthorizationPanel } from "./hosted-authorization-panel";
import type {
  AuthorizationStatus,
  ExecutionGrant,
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

// A version that can place trades and is a bounded code-options version.
const TRADING_VERSION: HostedVersion = { ...VERSIONS[0], capabilities_snapshot: { capabilities: { trade: true } },
  risk_policy: { allowed_structure_families: ["vertical_spread"] } };

function grantFixture(): ExecutionGrant {
  return {
    grant_id: "g-1", owner_id: "app:admin", strategy_id: "s-1", canonical_strategy_id: "s-1", version_id: "v-1",
    version_number: 1, source_sha256: "a".repeat(64), account_id: "kite:paper", execution_environment: "paper",
    policy_hash: "b".repeat(64), policy_snapshot: POLICY, issued_by: "app:admin", issued_at: "2026-09-23T04:00:00+00:00",
    expires_at: null, status: "active", revoked_by: null, revoked_at: null, revocation_reason: null, superseded_by: null,
    superseded_at: null, supersession_reason: null, request_key: "internal-key", content_sha256: "d".repeat(64),
    created_at: null, idempotent: false,
  };
}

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

function renderPanel(versions: HostedVersion[] = VERSIONS, environment = "paper", risk?: SetupRisk) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <HostedAuthorizationPanel
        strategy={{ ...strategy(), default_execution_mode: environment }}
        versions={versions}
        risk={risk}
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

  it("offers an account funding split only as an explicit opt-in that needs the individual money and excludes shared funds", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", shared_options_version_ids: ["v-1"] }));
    renderPanel([TRADING_VERSION]);
    const user = userEvent.setup();
    const split = await screen.findByRole("checkbox", { name: "Add an account funding split" });
    expect(split).not.toBeChecked();
    expect(screen.queryByLabelText("Account trading budget (₹)")).not.toBeInTheDocument();

    await user.click(split);
    expect(screen.getByRole("checkbox", { name: "Use shared options funds" })).toBeDisabled();
    // No amount is assumed and the individual money is still required.
    expect(screen.getByLabelText("Account trading budget (₹)")).toHaveValue("");
    expect(screen.getByRole("button", { name: /^allow$/i })).toBeDisabled();
    await user.type(screen.getByLabelText(/money for this strategy/i), "1000");
    expect(screen.getByRole("button", { name: /^allow$/i })).toBeDisabled();
    await user.type(screen.getByLabelText("Account trading budget (₹)"), "5000");
    await user.type(screen.getByLabelText("Investing reserve (₹)"), "1000");
    await user.type(screen.getByLabelText("Cash buffer (₹)"), "0");
    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    await waitFor(() => expect(issueExecutionGrant).toHaveBeenCalledWith("s-1", expect.objectContaining({
      account_funding: { policy_version: 1, trading_budget_inr: 5000, investing_reserve_inr: 1000, cash_buffer_inr: 0 },
    })));
    expect(vi.mocked(issueExecutionGrant).mock.calls[0][1]).not.toHaveProperty("shared_options_funding");
    expect(saveAdmissionPolicy).toHaveBeenCalledWith("s-1", { allocation_inr: 1000 });
  });

  it("sends no split unless it was chosen", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", shared_options_version_ids: ["v-1"] }));
    renderPanel([TRADING_VERSION]);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText(/money for this strategy/i), "1000");
    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    await waitFor(() => expect(issueExecutionGrant).toHaveBeenCalled());
    expect(vi.mocked(issueExecutionGrant).mock.calls[0][1]).not.toHaveProperty("account_funding");
  });

  it("shows a pinned split, carries it into a renewal, and needs a visible choice to drop it", async () => {
    const pinned = { policy_version: 1 as const, account_id: "kite:paper", execution_environment: "paper",
      trading_budget_inr: 5000, investing_reserve_inr: 1000, cash_buffer_inr: 0 };
    vi.mocked(fetchAdmissionPolicy).mockResolvedValue({ strategy_id: "s-1", account_id: "kite:paper", allocation_inr: 1000,
      daily_loss_budget_inr: null, has_legacy_gross_limit: false, updated_by: "app:admin" });
    vi.mocked(fetchAuthorization).mockResolvedValue(status({
      authorization_mode: "autonomous", policy_concrete: true, grant_usable: true,
      active_grant: { ...grantFixture(),
        policy_snapshot: { admission: { ...POLICY.admission!, allocation_inr: 1000 }, protection: POLICY.protection, account_funding: pinned } },
    }));
    renderPanel([TRADING_VERSION]);
    const user = userEvent.setup();
    expect(await screen.findByTestId("grant-account-split")).toHaveTextContent(/pinned/i);
    expect(screen.getByText("Account trading budget")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /change money/i }));

    // The split is prefilled, so renewing keeps it.
    expect(await screen.findByLabelText("Account trading budget (₹)")).toHaveValue("5000");
    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    await waitFor(() => expect(issueExecutionGrant).toHaveBeenCalledTimes(1));
    expect(vi.mocked(issueExecutionGrant).mock.calls[0][1]).toEqual(expect.objectContaining({
      account_funding: { policy_version: 1, trading_budget_inr: 5000, investing_reserve_inr: 1000, cash_buffer_inr: 0 },
    }));

    // Turning it off is not silent: Allow waits for an explicit confirmation.
    await user.click(await screen.findByRole("button", { name: /change money/i }));
    await user.click(await screen.findByRole("checkbox", { name: "Add an account funding split" }));
    expect(screen.getByRole("button", { name: /^allow$/i })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /Remove its current account funding split/ }));
    await user.click(screen.getByRole("button", { name: /^allow$/i }));
    await waitFor(() => expect(issueExecutionGrant).toHaveBeenCalledTimes(2));
    expect(vi.mocked(issueExecutionGrant).mock.calls[1][1]).not.toHaveProperty("account_funding");
  });

  it("makes a new bounded options permission clear the daily loss limit first, but not a naked-permitted one", async () => {
    vi.mocked(fetchAuthorization).mockResolvedValue(status({ authorization_mode: "autonomous", shared_options_version_ids: ["v-1"] }));
    const saved = { strategy_id: "s-1", account_id: "kite:paper", allocation_inr: 1000, daily_loss_budget_inr: 50,
      has_legacy_gross_limit: false, updated_by: "app:admin" };
    vi.mocked(fetchAdmissionPolicy).mockResolvedValue(saved);
    vi.mocked(saveAdmissionPolicy).mockImplementationOnce(async () => {
      const cleared = { ...saved, daily_loss_budget_inr: null };
      vi.mocked(fetchAdmissionPolicy).mockResolvedValue(cleared);
      return cleared;
    });
    const first = renderPanel([TRADING_VERSION]);
    const user = userEvent.setup();
    expect(await screen.findByTestId("daily-limit-blocked")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^allow$/i })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Clear saved daily loss limit" }));
    expect(saveAdmissionPolicy).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm clear daily loss limit" }));
    await waitFor(() => expect(saveAdmissionPolicy).toHaveBeenCalledExactlyOnceWith("s-1", { daily_loss_budget_inr: null }));
    await waitFor(() => expect(screen.queryByTestId("daily-limit-blocked")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /^allow$/i })).toBeEnabled();
    expect(issueExecutionGrant).not.toHaveBeenCalled();
    first.unmount();

    vi.mocked(fetchAdmissionPolicy).mockResolvedValue(saved);
    renderPanel([{ ...TRADING_VERSION, risk_policy: { allowed_structure_families: ["vertical_spread"], naked_permitted: true } }]);
    expect(await screen.findByRole("button", { name: /^allow$/i })).toBeEnabled();
    expect(screen.queryByTestId("daily-limit-blocked")).not.toBeInTheDocument();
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
it("shows the saved book, pending reserves and separate gross option units without a synthetic margin", async () => {
  renderPanel(VERSIONS, "live", {
    pending_inr: 1200, available_margin_inr: null, margin_as_of: null, covered: 2, total: 3,
    concentration: [{ underlying: "NIFTY", exchange: "NFO", product: "NRML", unit: "call units", long_qty: 65, short_qty: 65 }],
  });
  const summary = await screen.findByRole("region", { name: "Setup exposure" });
  expect(summary).toHaveTextContent("Reserved for pending requests ₹1,200");
  expect(summary).toHaveTextContent("Available account margin at reservation · unavailable");
  expect(summary).toHaveTextContent("2 of 3 open positions identified");
  expect(summary).toHaveTextContent("NIFTY NFO NRML · call units · 65 long · 65 short");
});
