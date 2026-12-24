import { accountCloseRunning, killSwitchRunning } from "@/features/platform/hooks/use-safety-queries";
import { safetyRefusal } from "@/features/platform/lib/safety";
import type { AccountCloseGttAction, AccountCloseStatus, KillSwitchJob, KillSwitchStatus, SafetyPosition } from "@/lib/platform/types";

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

const jobOutcomes: Record<string, string> = {
  stopped: "Stopped",
  stop_requested: "Stop requested, not yet confirmed",
  already_stopping: "Already stopping",
  failed: "Could not be stopped",
  unreadable: "Could not be read",
};

const laneNames: Record<string, string> = {
  cnc: "Delivery",
  mis: "Intraday",
  futures: "Futures",
  options: "Options",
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

function StopEvidence({ killSwitch }: { killSwitch: KillSwitchStatus }) {
  const jobs: KillSwitchJob[] = killSwitch.jobs ?? [];
  const waiting = killSwitch.waiting_on_jobs ?? [];
  const lanes = Object.entries(killSwitch.lanes_closed ?? {}).filter(([, open]) => !open).map(([lane]) => laneNames[lane] ?? lane);
  if (!jobs.length && !waiting.length && !lanes.length) return null;

  return (
    <div className="space-y-1.5">
      {lanes.length > 0 && <p>Real-money trading turned off for: {lanes.join(", ")}.</p>}
      {waiting.length > 0 && (
        <p className="font-semibold">
          Waiting for {waiting.length} {waiting.length === 1 ? "strategy job" : "strategy jobs"} to stop before any position is closed.
        </p>
      )}
      {jobs.length > 0 && (
        <ul aria-label="Strategy stops" className="list-disc space-y-1 pl-5">
          {jobs.map((job) => (
            <li className="break-words" key={job.job_id ?? job.strategy_id}>
              Strategy {job.strategy_id || "unknown"}: {jobOutcomes[job.outcome ?? ""] ?? "Unknown"}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

const gttReasons: Record<string, string> = {
  buy_leg: "could add a purchase",
  no_holding_to_protect: "had no holding to protect",
  protective_sell_kept: "protects your holdings",
  holdings_unreadable: "holdings could not be read",
};

function GttList({ title, items }: { title: string; items?: AccountCloseGttAction[] }) {
  if (!items?.length) return null;

  return (
    <div>
      <p className="font-semibold">{title}</p>
      <ul className="mt-1 list-disc space-y-1 pl-5">
        {items.map((gtt) => (
          <li className="break-words" key={gtt.id}>
            {gtt.symbol || "Symbol unavailable"} (GTT {gtt.id}): {gttReasons[gtt.reason] ?? gtt.reason}
          </li>
        ))}
      </ul>
    </div>
  );
}

function LeftInKite({ operation }: { operation?: Partial<AccountCloseStatus> | null }) {
  const reported = !!(operation?.gtts_cancelled || operation?.gtts_kept || operation?.gtts_failed);
  return (
    <div className="space-y-1.5">
      <GttList title="GTT orders cancelled:" items={operation?.gtts_cancelled} />
      <GttList title="Sell GTT orders kept to protect your holdings:" items={operation?.gtts_kept} />
      <p className="font-semibold">Not closed by this action. Check these in Kite:</p>
      <ul className="mt-1 list-disc space-y-1 pl-5">
        <li>Shares you hold (holdings) are not sold.</li>
        {!reported && <li>{operation?.gtt_warning || "GTT orders stay active and can still trigger."}</li>}
        <li>Commodity and currency positions, and orders on other exchanges.</li>
        <li>Sell orders on delivery shares you hold.</li>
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
        {running ? "In progress" : complete ? "Positions and orders closed. Holdings kept." : "Needs attention"}
      </p>
      {killSwitch && <StopEvidence killSwitch={killSwitch} />}
      {complete && !killSwitch && <p className="text-muted-foreground">The positions covered by this close are flat.</p>}
      {complete && <LeftInKite operation={operation} />}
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
      {!complete && <GttList title="GTT orders that could not be cancelled. Cancel them in Kite:" items={operation?.gtts_failed} />}
      {!complete && operation?.gtt_warning && <p className="text-muted-foreground">{operation.gtt_warning}</p>}
    </div>
  );
}
