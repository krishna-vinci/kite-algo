import { accountCloseRunning, killSwitchRunning } from "@/features/platform/hooks/use-safety-queries";
import { safetyRefusal } from "@/features/platform/lib/safety";
import type { AccountCloseStatus, KillSwitchStatus, SafetyPosition } from "@/lib/platform/types";

const rowStates: Record<string, string> = {
  open: "Waiting to start",
  working: "In progress",
  partial: "Partly closed",
  uncertain: "Waiting for Kite to confirm",
  closed: "Closed",
  noop: "No further action",
  blocked: "Needs attention",
  unsupported: "Left in Kite",
  exhausted: "Stopped before closing",
};

const killLiveReasons: Record<string, string> = {
  ended_by_owner: "The kill switch ended after the real-money settings changed.",
  day_changed: "This kill switch ended when the trading day changed.",
  market_closed: "An exchange was closed. Check the positions in Kite.",
  owner_action_required: "Your real-money positions or orders need your attention in Kite.",
};

function positionKey(row: SafetyPosition) {
  return `${row.exchange}:${row.symbol}:${row.product}`;
}

function PositionName({ position }: { position: SafetyPosition }) {
  return <>{position.symbol} ({position.exchange} · {position.product})</>;
}

function RemainingPositions({ positions }: { positions: SafetyPosition[] }) {
  const open = positions.filter((row) => row.quantity_left !== null && row.quantity_left !== 0);
  if (!open.length) return null;

  return (
    <div>
      <p className="font-semibold">These positions are still open. Close them in Kite:</p>
      <ul className="mt-1 list-disc space-y-1 pl-5">
        {open.map((row) => (
          <li className="break-words" key={positionKey(row)}>
            <PositionName position={row} /> · {row.quantity_left} left
          </li>
        ))}
      </ul>
    </div>
  );
}

function ProgressRows({ rows }: { rows: AccountCloseStatus["rows"] }) {
  if (!rows.length) return null;

  return (
    <ul aria-label="Position progress" className="divide-y rounded-md border">
      {rows.map((row) => (
        <li className="space-y-1.5 p-2.5" key={positionKey(row)}>
          <p className="break-words font-medium"><PositionName position={row} /></p>
          <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <div><dt className="text-muted-foreground">Start quantity</dt><dd>{row.quantity_at_start}</dd></div>
            <div><dt className="text-muted-foreground">Quantity left</dt><dd>{row.quantity_left ?? "Unknown"}</dd></div>
            <div className="col-span-2 sm:col-span-1">
              <dt className="text-muted-foreground">State</dt><dd>{rowStates[row.state] ?? "Unknown"}</dd>
            </div>
          </dl>
          <p className="break-words text-muted-foreground">
            {row.state === "open" && !row.reason_code ? "Waiting for earlier positions to finish." : row.reason}
          </p>
        </li>
      ))}
    </ul>
  );
}

export function SafetyProgress({
  operation, killSwitch,
}: {
  operation?: Partial<AccountCloseStatus> | null;
  killSwitch?: KillSwitchStatus;
}) {
  const running = killSwitch ? killSwitchRunning(killSwitch) : accountCloseRunning(operation?.state);
  const complete = killSwitch ? killSwitch.status === "complete" : operation?.complete === true;
  const rows = operation?.rows ?? [];
  const brokerRemainder = killSwitch?.account_close?.remaining;
  const positions = brokerRemainder?.positions ?? rows.filter((row) =>
    row.state !== "unsupported" && row.reason_code !== "CNC_NEGATIVE_IS_HOLDING_SALE",
  );
  const paper = killSwitch?.strategies.filter((row) => row.execution_environment === "paper") ?? [];
  const paperClosed = paper.filter((row) => row.status === "complete").length;
  const liveReason = killSwitch?.live_state && killLiveReasons[killSwitch.live_state];

  return (
    <div className="space-y-3 rounded-lg border bg-background/40 p-2.5 text-sm sm:p-3">
      <h3 className="font-semibold">{killSwitch ? "Kill switch progress" : "Close account progress"}</h3>
      <p role="status" className="font-medium">
        {running ? "In progress" : complete ? "Everything is closed" : "Needs attention"}
      </p>
      {complete && !killSwitch && <p className="text-muted-foreground">The positions covered by this close are flat.</p>}
      {!running && !complete && (
        <>
          <RemainingPositions positions={positions} />
          <p>Check Kite for any other open positions or working orders.</p>
          {!!brokerRemainder?.orders.length && (
            <p className="break-words">
              Kite still reports working orders for {Array.from(new Set(brokerRemainder.orders.map((order) => order.symbol))).join(", ")}.
            </p>
          )}
        </>
      )}
      {operation?.reason && !complete && <p className="text-muted-foreground">{operation.reason}</p>}
      {liveReason && <p className="text-muted-foreground">{liveReason}</p>}
      {killSwitch?.account_close?.error && (
        <p className="text-muted-foreground">{safetyRefusal(killSwitch.account_close.error)}</p>
      )}
      <ProgressRows rows={rows} />
      {paper.length > 0 && (
        <p className="text-muted-foreground">
          Practice trading: {paperClosed} of {paper.length} {paper.length === 1 ? "strategy is flat" : "strategies are flat"}.
          {!running && paperClosed < paper.length ? " Check the remaining practice positions in Strategies." : ""}
        </p>
      )}
      {operation?.gtt_warning && <p className="text-muted-foreground">{operation.gtt_warning}</p>}
    </div>
  );
}
