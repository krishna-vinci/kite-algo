import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import SafetyPage from "@/app/(app)/safety/page";
import { ApiClientError, apiFetch } from "@/lib/api/client";
import type { AccountClosePreview, AccountCloseStatus, KillSwitchStatus, WriteClaim } from "@/lib/platform/types";
import { renderWithQueryClient } from "@/tests/render-with-query-client";

vi.mock("@/lib/api/client", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api/client")>(),
  apiFetch: vi.fn(),
}));

const base = "/api/platform";
const api = vi.mocked(apiFetch);
const noOperation = () => new ApiClientError(404, {});
const closeStatus: AccountCloseStatus = {
  operation_id: "close-1",
  state: "working",
  complete: false,
  reason: null,
  gtt_warning: "GTTs stay active in Kite and may trigger after account close.",
  rows: [{
    symbol: "ITC",
    exchange: "NSE",
    product: "MIS",
    quantity_at_start: 10,
    quantity_left: 4,
    state: "working",
    reason: "Waiting for Kite.",
    reason_code: null,
  }],
};
const killStatus: KillSwitchStatus = {
  operation_id: "kill-1",
  status: "in_progress",
  account_close: closeStatus,
  strategies: [],
};
const claim: WriteClaim = {
  claim_id: "claim-1",
  tradingsymbol: "ITC",
  exchange: "NSE",
  product: "MIS",
  side: "SELL",
  quantity: 10,
  age_seconds: 120,
  state: "unknown",
  reconcile_reason: null,
};

function preview(symbol = "ITC"): AccountClosePreview {
  return {
    confirm_token: `${Math.floor(Date.now() / 1000) + 120}.${"0".repeat(64)}`,
    gtts: [],
    gtt_warning: closeStatus.gtt_warning,
    rows: [
      { tradingsymbol: "LONGPE", exchange: "NFO", product: "NRML", quantity_at_start: 25, phase: 3, state: "open", code: "", orders: [] },
      { tradingsymbol: symbol, exchange: "NSE", product: "MIS", quantity_at_start: 10, phase: 2, state: "open", code: "",
        orders: [{ order_id: "stop-1", transaction_type: "SELL", order_type: "SL", pending_quantity: 10 }] },
      { tradingsymbol: "SHORTCE", exchange: "NFO", product: "NRML", quantity_at_start: -25, phase: 1, state: "open", code: "", orders: [] },
      { tradingsymbol: "HOLDINGS", exchange: "NSE", product: "CNC", quantity_at_start: 0, phase: 0, state: "open", code: "",
        orders: [{ order_id: "holding-1", transaction_type: "SELL", order_type: "LIMIT", pending_quantity: 80 }] },
    ],
  };
}

let onReadiness: () => Promise<unknown>;
let onPreview: () => Promise<AccountClosePreview>;
let onActive: () => Promise<AccountCloseStatus>;
let onProgress: () => Promise<AccountCloseStatus>;
let onKillStatus: () => Promise<KillSwitchStatus>;
let onClose: () => Promise<unknown>;
let onKill: () => Promise<KillSwitchStatus>;
let onClaims: () => Promise<{ claims: WriteClaim[] }>;
let onResolve: () => Promise<WriteClaim>;

beforeEach(() => {
  vi.resetAllMocks();
  onReadiness = async () => ({ entry_open: true });
  onPreview = async () => preview();
  onActive = async () => { throw noOperation(); };
  onProgress = async () => closeStatus;
  onKillStatus = async () => { throw noOperation(); };
  onClose = async () => ({ state: "open", operation_id: closeStatus.operation_id });
  onKill = async () => killStatus;
  onClaims = async () => ({ claims: [] });
  onResolve = async () => ({ ...claim, state: "not_sent" });

  api.mockImplementation(async (path, options) => {
    switch (path) {
      case `${base}/readiness`: return onReadiness();
      case `${base}/account-close/preview`: return onPreview();
      case `${base}/account-close/active`: return onActive();
      case `${base}/account-close`: return onClose();
      case `${base}/account-close/close-1`: return onProgress();
      case `${base}/kill-switch`: return options?.method === "POST" ? onKill() : onKillStatus();
      case `${base}/write-claims`: return onClaims();
      case `${base}/write-claims/claim-1/resolve`: return onResolve();
      default: throw new Error(`Unexpected request to ${path}`);
    }
  });
});

afterEach(() => vi.useRealTimers());

function postCalls(path: string) {
  return api.mock.calls.filter(([url, options]) => url === `${base}/${path}` && options?.method === "POST");
}

function getCalls(path: string) {
  return api.mock.calls.filter(([url, options]) => url === `${base}/${path}` && !options?.method);
}

async function advance(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

async function openPreview() {
  const review = screen.getByRole("button", { name: "Review eligible positions and orders" });
  await waitFor(() => expect(review).toBeEnabled());
  fireEvent.click(review);
  return screen.findByRole("button", { name: "Close these 3 positions" });
}

describe("Safety", () => {
  it("shows the close order and expires a review after two minutes", async () => {
    renderWithQueryClient(<SafetyPage />);
    // Let queries finish before switching to a fake clock for the review.
    await screen.findByText("No account close or kill switch is in progress.");
    expect(await screen.findByText("Entry checks passed.")).toBeInTheDocument();
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-08T09:00:00Z"));

    fireEvent.click(screen.getByRole("button", { name: "Review eligible positions and orders" }));
    await advance(5);
    const table = screen.getByRole("table", { name: "Positions in this review" });
    expect(screen.getByText("No account close or kill switch is in progress.")).toBeInTheDocument();
    expect(within(table).getByRole("columnheader", { name: "Quantity" })).toBeInTheDocument();
    const rows = within(table).getAllByRole("row");
    expect(rows.slice(1).map((row) => within(row).getAllByRole("cell")[0].textContent)).toEqual(["SHORTCENFO", "ITCNSE", "LONGPENFO"]);
    expect(screen.getByText(/ITC \(MIS\).*Stop-loss/)).toBeVisible();
    expect(screen.queryByText("HOLDINGS")).not.toBeInTheDocument();
    expect(screen.getByText(closeStatus.gtt_warning)).toBeVisible();
    fireEvent.change(screen.getByLabelText("Reason for closing the account"), { target: { value: "Reduce risk" } });

    const close = screen.getByRole("button", { name: "Close these 3 positions" });
    expect(screen.getByRole("timer")).toHaveTextContent("120 seconds");
    await advance(119_000);
    expect(close).toBeEnabled();
    await advance(1_000);
    expect(close).toBeDisabled();
    expect(screen.getByText(/This review expired/)).toBeVisible();
    fireEvent.click(close);
    expect(postCalls("account-close")).toHaveLength(0);
    // A shorter server expiry takes precedence over the two-minute local limit.
    onPreview = async () => ({ ...preview(), confirm_token: `${Math.floor(Date.now() / 1000) + 15}.signed` });
    fireEvent.click(screen.getByRole("button", { name: "Review eligible positions and orders" }));
    await advance(5);
    expect(screen.getByRole("button", { name: "Close these 3 positions" })).toBeEnabled();
    expect(screen.getByRole("timer")).toHaveTextContent("15 seconds");
    await advance(15_000);
    expect(screen.getByRole("button", { name: "Close these 3 positions" })).toBeDisabled();
  });

  it("names each failed check, says what it blocks and links an expired login", async () => {
    onReadiness = async () => ({
      entry_open: false,
      checks: {
        broker: { status: "failed", detail: "token", gates_entries: true },
        backups: { status: "failed", detail: "old", gates_entries: false },
        redis: { status: "ok", detail: "", gates_entries: true },
      },
    });
    renderWithQueryClient(<SafetyPage />);
    const list = await screen.findByRole("list", { name: "Problems found" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("Kite login has expired");
    expect(rows[0]).toHaveTextContent("Blocks new real-money trades.");
    expect(within(rows[0]).getByRole("link", { name: "Go to Kite login" })).toHaveAttribute("href", "/settings?tab=connection");
    expect(rows[1]).toHaveTextContent("No backup in the last day");
    expect(rows[1]).toHaveTextContent("Does not block new trades.");
  });

  it("shows a problem that does not block trades next to passed entry checks", async () => {
    onReadiness = async () => ({
      entry_open: true,
      checks: { backups: { status: "failed", detail: "old", gates_entries: false } },
    });
    renderWithQueryClient(<SafetyPage />);
    expect(await screen.findByText("No backup in the last day")).toBeVisible();
    expect(screen.getByText("Entry checks passed.")).toBeVisible();
    expect(screen.queryByText("Blocks new real-money trades.")).not.toBeInTheDocument();
  });

  it("says so when trades are blocked but no check is named", async () => {
    onReadiness = async () => ({ entry_open: false, checks: {} });
    renderWithQueryClient(<SafetyPage />);
    expect(await screen.findByText("The server did not say which check is blocking trades.")).toBeVisible();
  });

  it("offers another try when the checks cannot be read", async () => {
    onReadiness = async () => { throw new ApiClientError(500, {}); };
    renderWithQueryClient(<SafetyPage />);
    const again = await screen.findByRole("button", { name: "Check again" });
    expect(screen.queryByText("Entry checks passed.")).not.toBeInTheDocument();
    onReadiness = async () => ({ entry_open: true });
    fireEvent.click(again);
    expect(await screen.findByText("Entry checks passed.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Check again" })).not.toBeInTheDocument();
  });

  it("offers no submission when the review has no closeable positions or orders", async () => {
    onPreview = async () => ({ ...preview(), rows: [] });
    renderWithQueryClient(<SafetyPage />);
    const button = screen.getByRole("button", { name: "Review eligible positions and orders" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText("There is nothing to close.")).toBeVisible();
    expect(screen.queryByLabelText("Reason for closing the account")).not.toBeInTheDocument();
  });

  it("offers to cancel leftover orders when no position is open", async () => {
    const orphan = { ...preview().rows[1], quantity_at_start: 0, phase: 0 };
    onPreview = async () => ({ ...preview(), rows: [orphan] });
    renderWithQueryClient(<SafetyPage />);
    const review = screen.getByRole("button", { name: "Review eligible positions and orders" });
    await waitFor(() => expect(review).toBeEnabled());
    fireEvent.click(review);
    const button = await screen.findByRole("button", { name: "Cancel this order" });
    fireEvent.change(screen.getByLabelText("Reason for closing the account"), { target: { value: "Clean up" } });
    fireEvent.click(button);
    await waitFor(() => expect(postCalls("account-close")).toHaveLength(1));
  });

  it("keeps the kill switch usable when its status cannot be read", async () => {
    onKillStatus = async () => { throw new ApiClientError(500, {}); };
    renderWithQueryClient(<SafetyPage />);
    expect((await screen.findAllByText(/Could not check what is running/)).length).toBeGreaterThan(0);
    fireEvent.change(screen.getByLabelText("Type FLATTEN ALL to confirm"), { target: { value: "FLATTEN ALL" } });
    fireEvent.change(screen.getByLabelText("Reason for using the kill switch"), { target: { value: "Emergency" } });
    fireEvent.click(screen.getByRole("button", { name: "Activate kill switch" }));
    await waitFor(() => expect(postCalls("kill-switch")).toHaveLength(1));
  });

  it("replaces a changed preview and waits for another explicit confirmation", async () => {
    const replacement = preview("INFY");
    replacement.confirm_token = replacement.confirm_token.replace(/0$/, "1");
    onClose = async () => { throw new ApiClientError(409, {
      detail: { code: "ACCOUNT_CLOSE_PREVIEW_CHANGED", preview: replacement },
    }); };
    renderWithQueryClient(<SafetyPage />);

    const button = await openPreview();
    fireEvent.change(screen.getByLabelText("Reason for closing the account"), { target: { value: "Reduce risk" } });
    fireEvent.click(button);
    expect(await screen.findByText(/Something changed\. Please review again\./)).toBeVisible();
    expect(screen.getByText("INFY")).toBeVisible();
    expect(screen.queryByText("ITC")).not.toBeInTheDocument();
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(postCalls("account-close")).toHaveLength(1);

    onClose = async () => ({ state: "open", operation_id: closeStatus.operation_id });
    fireEvent.change(screen.getByLabelText("Reason for closing the account"), { target: { value: "Reduce risk" } });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() => expect(postCalls("account-close")).toHaveLength(2));
    expect(postCalls("account-close")[1][1]?.json).toEqual({
      confirm_token: replacement.confirm_token, reason: "Reduce risk",
    });
  });

  it("only sends one close request for two submits in the same render", async () => {
    let finish!: (result: unknown) => void;
    onClose = () => new Promise((resolve) => { finish = resolve; });
    renderWithQueryClient(<SafetyPage />);
    const button = await openPreview();
    fireEvent.change(screen.getByLabelText("Reason for closing the account"), { target: { value: "Reduce risk" } });
    const form = button.closest("form")!;
    act(() => {
      fireEvent.submit(form);
      fireEvent.submit(form);
    });

    await waitFor(() => expect(postCalls("account-close")).toHaveLength(1));
    expect(button).toBeDisabled();
    expect(screen.queryByText("Positions and orders closed. Holdings kept.")).not.toBeInTheDocument();
    finish({ state: "open", operation_id: closeStatus.operation_id });
    expect(await screen.findByText("Close account progress")).toBeVisible();
    expect(postCalls("account-close")).toHaveLength(1);
  });

  it("requires the exact kill switch phrase and a reason, then polls to completion", async () => {
    const final = { ...killStatus, status: "complete", account_close: { ...closeStatus, state: "complete", complete: true } };
    renderWithQueryClient(<SafetyPage />);
    await screen.findByText("No account close or kill switch is in progress.");
    const button = screen.getByRole("button", { name: "Activate kill switch" });
    const phrase = screen.getByLabelText("Type FLATTEN ALL to confirm");
    fireEvent.change(phrase, { target: { value: "FLATTEN ALL" } });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Reason for using the kill switch"), { target: { value: "Risk limit" } });
    fireEvent.change(phrase, { target: { value: "FLATTEN ALL " } });
    expect(button).toBeDisabled();
    expect(postCalls("kill-switch")).toHaveLength(0);
    fireEvent.change(phrase, { target: { value: "FLATTEN ALL" } });
    expect(button).toBeEnabled();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings?tab=live-trading");

    vi.useFakeTimers();
    onKillStatus = async () => killStatus;
    fireEvent.click(button);
    await advance(5);
    expect(screen.getByText("Kill switch progress")).toBeVisible();
    expect(screen.queryByText("Positions and orders closed. Holdings kept.")).not.toBeInTheDocument();
    expect(postCalls("kill-switch")[0][1]?.json).toEqual({ confirm: "FLATTEN ALL", reason: "Risk limit" });
    onKillStatus = async () => ({
      ...final,
      status: "blocked",
      strategies: [{ execution_environment: "paper", status: "in_progress" }],
    });
    await advance(2_010);
    expect(screen.getByText(/0 of 1 strategy is flat/i)).toBeVisible();
    expect(screen.queryByText("Positions and orders closed. Holdings kept.")).not.toBeInTheDocument();
    onKillStatus = async () => final;
    await advance(2_010);
    expect(screen.getByText("Positions and orders closed. Holdings kept.")).toBeVisible();
    const reads = getCalls("kill-switch").length;
    await advance(6_000);
    expect(getCalls("kill-switch")).toHaveLength(reads);
  });

  it("discovers a running account close on reload, lists the final remainder and stops polling", async () => {
    onActive = async () => closeStatus;
    const first = renderWithQueryClient(<SafetyPage />);
    expect(await screen.findByText("Close account progress")).toBeVisible();
    first.unmount();
    api.mockClear();

    vi.useFakeTimers();
    renderWithQueryClient(<SafetyPage />);
    await advance(5);
    expect(getCalls("account-close/active")).toHaveLength(1);
    expect(getCalls("account-close/close-1")).toHaveLength(1);
    expect(screen.getByText("Waiting for Kite.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Review eligible positions and orders" })).toBeDisabled();

    onProgress = async () => ({
      ...closeStatus,
      state: "blocked",
      rows: [{ ...closeStatus.rows[0], state: "blocked", reason: "The exchange is closed." }],
    });
    await advance(2_010);
    expect(screen.getByText("These positions are still open. Close them in Kite:")).toBeVisible();
    expect(screen.getByText(/ITC \(NSE · MIS\) · 4 left/)).toBeVisible();
    expect(screen.getByText("The exchange is closed.")).toBeVisible();
    expect(screen.queryByText("Positions and orders closed. Holdings kept.")).not.toBeInTheDocument();

    const reads = getCalls("account-close/close-1").length;
    await advance(6_000);
    expect(getCalls("account-close/close-1")).toHaveLength(reads);
  });

  it("stops kill-switch polling when the server reports an owner ended it", async () => {
    onKillStatus = async () => killStatus;
    vi.useFakeTimers();
    renderWithQueryClient(<SafetyPage />);
    await advance(5);
    expect(screen.getByText("Kill switch progress")).toBeVisible();

    onKillStatus = async () => ({ ...killStatus, status: "blocked", live_state: "ended_by_owner" });
    await advance(2_010);
    expect(screen.getByText("The kill switch ended after the real-money settings changed.")).toBeVisible();
    const reads = getCalls("kill-switch").length;
    await advance(6_000);
    expect(getCalls("kill-switch")).toHaveLength(reads);
  });

  it("shows job stops, closed lanes and what is left in Kite instead of claiming everything is closed", async () => {
    onKillStatus = async () => ({
      ...killStatus,
      status: "complete",
      account_close: { ...closeStatus, state: "complete", complete: true },
      jobs: [
        { strategy_id: "s-1", job_id: "j-1", outcome: "stopped" },
        { strategy_id: "s-2", job_id: "j-2", outcome: "stop_requested" },
      ],
      waiting_on_jobs: [{ strategy_id: "s-2", job_id: "j-2", state: "stopping" }],
      lanes_closed: { cnc: false, mis: false, futures: false, options: false },
    });
    renderWithQueryClient(<SafetyPage />);
    const stops = await screen.findByRole("list", { name: "Strategy stops" });
    expect(within(stops).getByText("Strategy s-1: Stopped")).toBeVisible();
    expect(within(stops).getByText("Strategy s-2: Stop requested, not yet confirmed")).toBeVisible();
    expect(screen.getByText(/Real-money trading turned off for: Delivery, Intraday, Futures, Options/)).toBeVisible();
    expect(screen.getByText(/Waiting for 1 strategy job to stop/)).toBeVisible();
    expect(screen.getByText("Not closed by this action. Check these in Kite:")).toBeVisible();
    expect(screen.getByText(/Shares you hold \(holdings\) are not sold/)).toBeVisible();
    expect(screen.queryByText("Everything is closed")).not.toBeInTheDocument();
  });

  it("lists the GTTs the kill switch cancelled and kept", async () => {
    onKillStatus = async () => ({
      ...killStatus,
      status: "complete",
      account_close: {
        ...closeStatus, state: "complete", complete: true,
        gtts_cancelled: [{ id: 11, symbol: "ITC", reason: "buy_leg" }],
        gtts_kept: [{ id: 12, symbol: "TCS", reason: "protective_sell_kept" }],
      },
    });
    renderWithQueryClient(<SafetyPage />);
    expect(await screen.findByText("Positions and orders closed. Holdings kept.")).toBeVisible();
    expect(screen.getByText("ITC (GTT 11): could add a purchase")).toBeVisible();
    expect(screen.getByText("TCS (GTT 12): protects your holdings")).toBeVisible();
  });

  it("requires an attestation, reason and evidence and explains a refusal", async () => {
    onClaims = async () => ({ claims: [claim] });
    onResolve = async () => { throw new ApiClientError(409, { detail: "WRITE_CLAIM_HAS_BROKER_EVIDENCE" }); };
    renderWithQueryClient(<SafetyPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Mark unknown order for ITC" }));

    const dialog = within(screen.getByRole("dialog"));
    const save = dialog.getByRole("button", { name: "Save" });
    await user.click(dialog.getByRole("radio", { name: "I checked Kite. This order was never created" }));
    expect(dialog.queryByRole("radio", { name: /smaller orders/ })).not.toBeInTheDocument();
    fireEvent.change(dialog.getByLabelText("Reason"), { target: { value: "  " } });
    fireEvent.change(dialog.getByLabelText("What you saw in Kite"), { target: { value: "Checked the Kite order list" } });
    expect(save).toBeDisabled();
    fireEvent.change(dialog.getByLabelText("Reason"), { target: { value: "No matching order" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);

    const refusal = await dialog.findByRole("alert");
    expect(refusal).toHaveTextContent("There is a sign that Kite received this order");
    expect(refusal).toHaveTextContent("Nothing is confirmed. Check Kite.");
    expect(postCalls("write-claims/claim-1/resolve")[0][1]?.json).toEqual({
      outcome: "never_created", reason: "No matching order", evidence: "Checked the Kite order list",
    });
  });

  it("offers the smaller-orders attestation for a short split order", async () => {
    onClaims = async () => ({ claims: [{ ...claim, state: "working", reconcile_reason: "AUTOSLICE_SHORT" }] });
    renderWithQueryClient(<SafetyPage />);
    const user = userEvent.setup();
    const trigger = await screen.findByRole("button", { name: "Mark unknown order for ITC" });
    trigger.focus();
    await user.keyboard("{Enter}");
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("radio", { name: /smaller orders/ })).toBeVisible();
    expect(dialog.queryByRole("radio", { name: /never created/ })).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});
