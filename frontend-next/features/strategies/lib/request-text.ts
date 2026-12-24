/**
 * What a strategy asked for and what came of it, in one sentence each. This is
 * also the one place that turns a backend refusal code into plain words: what
 * happened, then what to do. Screens that want the code for support put
 * `refusalCode()` behind a "Details" disclosure.
 */

import { price, units } from "@/lib/format";
import type { ExecutionRequestRow } from "@/lib/hosted-strategies/types";
import type { StrategyTrade } from "@/lib/owner/types";

const REFUSALS: Record<string, string> = {
  // Money and limits
  ALLOCATION_EXCEEDED:
    "This buy needed more money than you gave this strategy. Raise its money on the strategy page, or wait until it sells something.",
  STRATEGY_NOTIONAL_LIMIT_EXCEEDED:
    "This buy needed more money than you gave this strategy. Raise its money on the strategy page.",
  DAILY_LOSS_BUDGET_EXCEEDED:
    "The strategy lost its daily limit today, so it stopped buying. It can still sell. It buys again tomorrow.",
  DAILY_LOSS_BUDGET_UNAVAILABLE:
    "The app could not work out today's loss for this strategy, so it did not buy. Try again in a minute.",
  ACCOUNT_DAILY_LOSS_CAP_REACHED:
    "Your account reached its loss limit for the day, so buying is paused. Selling still works.",
  ADMISSION_POLICY_MISSING: "This strategy has no money set. Set its money on the strategy page.",
  STRATEGY_RISK_POLICY_MISSING: "This strategy has no money set. Set its money on the strategy page.",
  ADMISSION_REFUSED: "The order was outside the limits you set. Check the strategy's money and try again.",
  POLICY_CHANGED: "The limits changed after the order was recorded, so it was not sent. Run the strategy again.",
  MARGIN_UNAVAILABLE: "Kite showed no usable cash, so the order was not placed. Check your funds in Kite.",
  MARGIN_INSUFFICIENT: "There was not enough cash in your account. Add funds in Kite or buy less.",
  MARGIN_QUOTE_STALE: "The cash check was out of date, so the order was not placed. Try again.",
  ACCOUNT_FUNDS_UNSECURED: "The cash for this order could not be confirmed, so it was not placed. Check your funds in Kite.",
  FINANCING_UNSECURED: "The cash for this order could not be confirmed, so it was not placed. Check your funds in Kite.",
  PLAN_ALLOCATION_UNAVAILABLE: "This strategy has no money set. Set its money on the strategy page.",
  RESERVATION_EXPIRED: "The cash set aside for this order ran out of time. Run the strategy again.",
  LIVE_RESERVATION_EXPIRED: "The cash set aside for this order ran out of time. Run the strategy again.",
  RESERVATION_REQUIRED: "The cash for this order was not set aside, so it was not placed. Run the strategy again.",
  LIVE_RESERVATION_REQUIRED: "The cash for this order was not set aside, so it was not placed. Run the strategy again.",
  LIVE_RESERVATION_MISMATCH: "The cash set aside did not match the order, so it was not placed. Run the strategy again.",
  RESERVATION_NOT_ACTIVE: "The cash set aside for this order was released. Run the strategy again.",
  LIVE_CAPACITY_SHORTFALL: "There was not enough room to place this order. Check your funds and holdings in Kite.",

  // Prices, market, instruments
  CALENDAR_RANGE_UNCOVERED: "The exchange calendar does not cover these dates yet, so no market days are shown.",
  MARKET_CLOSED: "The market was closed. The strategy will try again when it opens.",
  MARKET_CALENDAR_UNAVAILABLE: "The app could not tell whether the market is open, so it did not trade. Try again shortly.",
  MIS_ENTRY_CUTOFF_PASSED: "It is too late in the day to open a new intraday position. It can try again tomorrow.",
  OPTION_EXPIRY_CUTOFF_PASSED: "It is too close to expiry to open this position.",
  REFERENCE_PRICE_UNAVAILABLE: "There was no live price to size the order with. Try again when prices are flowing.",
  PLAN_REFERENCE_PRICE_UNAVAILABLE: "There was no live price to size the order with. Try again when prices are flowing.",
  LIVE_REFERENCE_PRICE_UNAVAILABLE: "There was no live price to size the order with. Try again when prices are flowing.",
  LIVE_QUOTE_MISSING: "There was no live price for this share. Try again when prices are flowing.",
  LIVE_QUOTE_STALE: "The latest price was too old to trade on. Try again when prices are flowing.",
  LIVE_QUOTE_MISMATCH: "The price did not match the share being traded, so nothing was placed. Run the strategy again.",
  POSITION_VALUATION_UNAVAILABLE: "The app could not value your holdings just now. Try again in a minute.",
  OPTION_PROTECTION_RULE_INVALID: "The strategy's stop-loss or target is written in a way the app cannot follow, so nothing was placed.",
  INSTRUMENT_UNRESOLVED: "The app could not find this share or contract. Check the symbol in the strategy.",
  INSTRUMENT_METADATA_MISSING: "The app does not know this share well enough to trade it. Close it in Kite.",
  EXCHANGE_NOT_SUPPORTED: "This exchange is not supported here. Close the position in Kite.",
  CATALOG_INVALID: "The share list is out of date, so nothing was placed. Try again after the morning refresh.",
  CATALOG_STATE_UNAVAILABLE: "The share list is not ready, so nothing was placed. Try again shortly.",
  SESSION_PRODUCT_INVALID: "This order type is not allowed at this time of day.",
  STAGED_CNC_SHORT_UNSUPPORTED: "Selling shares you do not hold is not supported. The strategy can only sell what it owns.",

  // Keeping intraday shares overnight
  CONVERSION_INSUFFICIENT_CASH: "There is not enough cash in Kite to keep these shares overnight.",
  CONVERSION_STRATEGY_MONEY_LIMIT: "Keeping these shares would use more than the money you set for this strategy.",
  CONVERSION_SQUAREOFF_DUE: "It is too close to the time intraday shares are sold. Nothing was changed.",
  CONVERSION_EXIT_IN_FLIGHT: "An order for this share is still open. Wait for it to finish, then try again.",
  CONVERSION_IN_PROGRESS: "Another change to keep shares overnight is still being checked. Try again in a minute.",
  CONVERSION_QUANTITY_UNAVAILABLE: "The strategy does not have that many intraday shares in Kite.",
  CONVERSION_MIS_POSITION_UNAVAILABLE: "The strategy does not hold this as intraday now.",
  CONVERSION_MIS_NOT_TODAY: "Only shares bought today can be kept overnight this way.",
  CONVERSION_SHORT_POSITION: "Shares that were sold first cannot be kept overnight.",
  CONVERSION_EQUITY_REQUIRED: "Only shares and ETFs can be kept overnight this way.",
  CONVERSION_KITE_REFUSED: "Kite refused. The shares are still intraday.",
  CONVERSION_NOT_APPLIED: "Kite did not make the change. The shares are still intraday and their stop-loss applies.",

  // Selling and holdings
  CORPORATE_ACTION_SUSPECTED: "This share may have had a split or bonus. Answer the question on Home, then it can trade again.",
  CNC_NEGATIVE_IS_HOLDING_SALE: "The app left this alone because it looks like a sale of shares you hold. Check it in Kite.",
  NO_POSITION: "There is nothing to sell here.",
  POSITION_FLAT: "There is nothing left to sell here.",
  STRATEGY_POSITION_ABSENT: "The strategy does not own any of this now, so there is nothing to sell.",
  BROKER_POSITION_ABSENT: "Kite no longer shows this position, so there is nothing to sell.",
  POSITION_REMAINS: "Some of the position is still open. Check it in Kite and sell again if needed.",
  POSITIONS_CHANGED: "Your positions changed while this was running. Check them and run it again.",
  POSITIONS_UNAVAILABLE: "The app could not read your positions from Kite. Try again in a minute.",
  POSITIONS_LAGGING: "Kite has not shown the latest positions yet. Wait a minute and try again.",
  POSITIONS_UNSTABLE: "Your positions kept changing, so the app stopped. Check Kite and try again.",
  HOLDINGS_UNAVAILABLE: "The app could not read your holdings from Kite. Try again in a minute.",
  STRATEGY_BOOK_UNAVAILABLE: "The app could not work out what this strategy owns. Try again in a minute.",
  SUB_LOT: "This is less than one lot, so it cannot be sold on its own. Close it in Kite.",
  HEDGE_PROTECTS_OPEN_SHORT: "This protects another open position, so it was kept. Close the other position first.",
  UNKNOWN_HEDGE: "The app could not tell what this protects, so it was left alone. Check it in Kite.",
  HOLDING_ORDER: "An order for this is already waiting in Kite.",
  BROKER_ORDER_WORKING: "An order for this is already waiting in Kite.",
  COORDINATE_WORKING: "An order for this is already waiting in Kite.",
  OWNER_FLATTEN_IN_PROGRESS: "Sell everything is already running for this strategy. Wait for it to finish.",
  ACCOUNT_CLOSE_IN_PROGRESS: "Closing the account is already in progress, so new orders are paused.",
  ACCOUNT_CLOSE_STOPPING: "Closing the account is stopping, so new orders are paused.",
  REDUCTION_ROUND_LIMIT: "The app tried several times to close this and stopped. Check it in Kite.",
  PHASE_TIMED_OUT: "This took too long and was stopped. Check Kite for what went through.",
  OPERATION_STALE: "This request was too old to act on. Start it again.",
  UNAPPROVED_ORDER: "An order here was not placed by the app, so it was left alone. Check it in Kite.",
  HOLDINGS_NOT_TOUCHED: "Shares you hold were left alone, as you asked.",

  // Orders at Kite
  ORDER_REJECTED: "Kite rejected the order. Check the reason in Kite.",
  LIVE_ORDER_REJECTED: "Kite rejected the order. Check the reason in Kite.",
  BROKER_REJECTED: "Kite rejected the order. Check the reason in Kite.",
  PAPER_ORDER_REJECTED: "The practice order was rejected. Check the strategy's settings.",
  PAPER_EXECUTION_FAILED: "The practice order failed. Try again.",
  BROKER_REJECTION_NOT_RECORDED: "Kite rejected the order but gave no reason. Check Kite.",
  RATE_LIMIT: "Kite is limiting how fast orders can be sent. Wait a moment and try again.",
  BROKER_RATE_LIMIT: "Kite is limiting how fast orders can be sent. Wait a moment and try again.",
  KITE_WRITE_DAILY_LIMIT: "You reached Kite's limit on orders for today. Nothing more can be sent until tomorrow.",
  KITE_WRITE_NOT_SENT: "The order was not sent to Kite. Try again.",
  KITE_WRITE_OUTCOME_UNKNOWN: "The app cannot tell whether Kite got this order. Check Kite before doing anything else.",
  DISPATCH_OUTCOME_UNKNOWN: "The app cannot tell whether Kite got this order. It will not send it again by itself. Check Kite.",
  EXECUTION_OUTCOME_UNKNOWN: "The app cannot tell what happened to this order. Nothing more was sent. Check Kite.",
  BROKER_OUTCOME_UNKNOWN: "The app cannot tell whether Kite got this order. Check Kite.",
  TRANSPORT_UNCERTAIN: "The connection to Kite dropped while sending. The app cannot tell whether it arrived. Check Kite.",
  LIVE_TRANSPORT_UNCERTAIN: "The connection to Kite dropped while sending. The app cannot tell whether it arrived. Check Kite.",
  UNKNOWN_ORDER_STATUS: "The app cannot tell what happened to this order. Check Kite.",
  PRE_SEND_OUTCOME_NOT_RECORDED: "The app cannot tell whether this order was sent. Check Kite.",
  ORDER_BOOK_UNAVAILABLE: "The app could not read your orders from Kite. Try again in a minute.",
  BROKER_ORDER_BOOK_UNAVAILABLE: "The app could not read your orders from Kite. Try again in a minute.",
  ORDER_FILLS_NOT_ACCOUNTED: "Kite shows fills the app has not recorded yet. Wait a minute and try again.",
  FILLS_NOT_ACCOUNTED: "Kite shows fills the app has not recorded yet. Wait a minute and try again.",
  CANCEL_NOT_ACCOUNTED: "A cancel has not been confirmed yet. Check Kite.",
  NO_OP: "No order was needed. The strategy already holds what it wanted.",
  PLAN_ALREADY_EXECUTED: "This order was already sent once and will not be sent again.",
  ROW_FAILED: "One step failed. Check Kite for what went through.",

  // Connection and trading switches
  SESSION_INVALID: "Kite is disconnected. Log in to Kite again, then retry.",
  KITE_SESSION_INVALID: "Kite is disconnected. Log in to Kite again, then retry.",
  KITE_SESSION_UNAVAILABLE: "Kite is disconnected. Log in to Kite again, then retry.",
  ACCOUNT_NOT_RECONCILED: "The app could not check your Kite account yet. Wait a minute and try again.",
  LIVE_ENTRY_NOT_READY: "A safety check is failing, so buying is paused. Open Safety to see which one.",
  LIVE_LANE_NOT_ENABLED: "Real-money trading of this kind is switched off. Turn it on in Settings.",
  LIVE_DISABLED: "Real-money trading is switched off. Turn it on in Settings.",
  PAPER_ONLY_EXECUTION: "This strategy only trades on practice. Allow real money on the strategy page.",
  LIVE_LANES_CLOSED: "New real-money trades were turned off.",
  LIVE_MIS_REDUCTION_REQUIRED: "Open intraday positions must be closed first. Close them, then try again.",

  // Permission to trade by itself
  GRANT_REQUIRED: "This strategy needs your permission to trade by itself. Allow it on the strategy page, or choose to be asked each time.",
  GRANT_REVOKED: "You stopped this strategy from trading by itself. Allow it again to resume.",
  GRANT_SUPERSEDED: "A newer permission replaced this one. Nothing to do.",
  GRANT_EXPIRED: "Your permission for this strategy to trade by itself ran out. Allow it again to resume.",
  GRANT_VERSION_MISMATCH: "Your permission was for an older version of this strategy. Allow it again for the new one.",
  GRANT_SOURCE_CHANGED: "The strategy changed after you allowed it. Review it and allow it again.",
  GRANT_POLICY_CHANGED: "The strategy's money changed after you allowed it. Review the money and allow it again.",
  GRANT_ACCOUNT_MISMATCH: "Your permission was for a different account. Allow it again.",
  GRANT_NOT_ACTIVE: "Your permission for this strategy is not active. Allow it again on the strategy page.",
  AUTHORIZATION_MODE_NOT_AUTONOMOUS: "This strategy asks you each time, so it did not trade by itself. Approve it, or allow it to trade by itself.",
  AWAITING_OWNER_APPROVAL: "This order is waiting for you to approve it.",
  OWNER_REJECTED: "You said no to this order. Nothing was sent.",
  LIVE_APPROVAL_REQUIRED: "This order needs your approval first.",
  LIVE_APPROVAL_INVALID: "What you hold changed after you approved, so the approval no longer fits. Run the strategy again.",
  LIVE_APPROVAL_VERSION_CHANGED: "The strategy changed after you approved. Review it and approve again.",
  AUTHORIZATION_POLICY_INCOMPLETE: "Set the strategy's money before allowing it to trade by itself.",

  // Strategy runs
  STRATEGY_BLOCKED: "This strategy has a run that is not finished or not checked. Stop it, check with Zerodha, then try again.",
  STRATEGY_DISABLED: "This strategy is turned off. Turn it on, then run it.",
  REPLACEMENT_CONFLICT: "A run for this strategy already exists. Wait for it or stop it.",
  IDEMPOTENCY_CONFLICT: "This request was already used with different settings. Start a new run.",
  STOP_RACE_LOST: "The run changed before it could be stopped. Reload and try again.",
  STALE_ATTEMPT: "That run was replaced by a newer one. Reload and stop the current run.",
  STALE_LEASE_EPOCH: "The run moved on. Reload and try again.",
  EVIDENCE_CHANGED: "Things changed while the app was checking, so nothing was cleared. Check again.",
  RECONCILE_RACE_LOST: "Another check finished first, so nothing more was cleared.",
  EXECUTION_QUIESCENCE_UNVERIFIED: "The app cannot yet tell that the run stopped trading, so it stays held. Wait and check again.",
  HOSTED_JOB_ACTIVE: "The run is still going. Stop it first.",
  HOSTED_ATTEMPT_FENCED: "That run was stopped and is waiting to be checked.",
  HOSTED_ATTEMPT_STOPPED: "The run was stopped before this order could be sent.",
  HOSTED_ATTEMPT_REPLACED: "A newer run replaced the one that made this order, so it was not sent.",
  HOSTED_ATTEMPT_RUN_REPLACED: "A newer run replaced the one that made this order, so it was not sent.",
  HOSTED_ATTEMPT_EPOCH_REPLACED: "A newer run replaced the one that made this order, so it was not sent.",
  HOSTED_ATTEMPT_TOKEN_REPLACED: "A newer run replaced the one that made this order, so it was not sent.",
  HOSTED_ATTEMPT_UNKNOWN: "The run that made this order is no longer known to the app, so it was not sent.",
  HOSTED_LEASE_EXPIRED: "The run took too long, so its order was not sent. Run it again.",
  HOSTED_ATTEMPT_NOT_CLEAN_EXIT: "The run did not finish cleanly, so its order was not sent. Check the run's log.",
  HOSTED_STOP_REQUESTED: "The run was asked to stop, so its order was not sent.",
  HOSTED_RAW_MUTATION_FORBIDDEN: "Strategies place orders through the app, not straight to Kite.",
  HOSTED_OWNER_POLICY_MUTATION_FORBIDDEN: "Only you can change a strategy's money. A strategy cannot change it.",
  STRATEGY_RUN_BINDING_MISSING: "This order is not tied to a strategy run, so it was not sent.",
  STRATEGY_RUN_NOT_BOUND: "This order is not tied to a strategy run, so it was not sent.",
  LIVE_RUN_BINDING_REQUIRED: "This order is not tied to a strategy run, so it was not sent.",
  LIVE_RUN_BINDING_MISMATCH: "This order belongs to a different run, so it was not sent.",
  TARGET_KIND_UNKNOWN: "The strategy asked for something this app cannot do.",
  PAYLOAD_INVALID: "The strategy's order was incomplete. Check the strategy's code.",
  AUTHORITY_MISMATCH: "The order did not match the strategy that sent it, so it was refused.",
  PLAN_NOT_FOUND: "The order could not be found. Run the strategy again.",
  PLAN_HASH_CHANGED: "The order changed after it was made, so it was not sent. Run the strategy again.",
  PLAN_HASH_MISMATCH: "The order changed after it was made, so it was not sent. Run the strategy again.",
  PLAN_NOT_VALIDATED: "The order was not checked, so it was not sent. Run the strategy again.",
  PLAN_KIND_UNSUPPORTED: "This kind of order is not supported here.",
  LIVE_PLAN_KIND_UNSUPPORTED: "This kind of order is not supported here.",
  LIVE_PLAN_COMPOSITION_EMPTY: "The order had nothing in it, so nothing was sent.",
  TOKEN_EXPIRED: "The run's access ran out before it could place this order. Run it again.",
  TOKEN_NOT_ACTIVE: "The run's access ended before it could place this order. Run it again.",

  // Options
  OPTION_STRUCTURE_ALREADY_OPEN: "This strategy already has an open options position. A new one waits until it is closed.",
  OPTION_STRUCTURE_UNRESOLVED: "The strategy's last options trade is not finished yet, so a new one waits.",
  OPTION_ADJUSTMENT_STALE_BASIS: "This change was based on old numbers. Check the position and try again.",
  OPTION_ADJUSTMENT_WOULD_UNHEDGE: "This change would leave a sold option without its protection, so it was refused.",
  OPTION_ADJUSTMENT_PROTECTION_ACTIVE: "A protective order is working on this position right now, so the change was refused.",
  OPTION_RUN_ADJUST_IN_FLIGHT: "A change to this position is already in progress.",
  OPTION_PROTECTIVE_EXIT_UNRESOLVED: "A protective exit for this position is not finished yet. Wait for it.",
  OPTION_RUN_REPAIR_AMBIGUOUS: "The app cannot explain this position well enough to fix it by itself. Check Kite.",
  OPTION_RUN_REPAIR_EVIDENCE_CHANGED: "This position changed since it was checked. Check it again before fixing.",
  OPTION_RUN_REPAIR_LIVE_UNSUPPORTED: "Closing a leftover real-money position this way is not available. Close it in Kite.",
  OPTION_RUN_NOT_REPAIRABLE: "This position cannot be fixed this way.",
  OPTION_RUN_REPAIR_ACTION_MISMATCH: "That fix does not apply to this position.",
  OPTION_RUN_REPAIR_STATE_CHANGED: "This position changed before the fix could be saved. Check it again.",
  OPTION_RUN_REPAIR_AUDIT_UNAVAILABLE: "This position has no run to record the fix against.",
  OPTION_RUN_STATE_CHANGED: "This position changed before the request could be saved. Check it again.",
  OPTION_RUN_STATE_INVALID: "This position is not in a state that allows this.",
  OPTION_RUN_EVIDENCE_AMBIGUOUS: "The app cannot read this position's fills well enough to act by itself. Check Kite.",
  OPTION_RUN_EXIT_IN_FLIGHT: "An exit for this position is already in progress.",
  OPTION_RUN_EXIT_EVIDENCE_CHANGED: "This position changed since the exit was shown. Refresh to see the current exit.",
  OPTION_RUN_EXIT_NOT_APPLICABLE: "This position is not in a state that can be exited this way.",
  OPTION_EXIT_BEFORE_ENTRY: "This has not been entered yet, so there is nothing to exit.",
  OPTION_OWNER_EXIT_LIVE_UNAVAILABLE: "Exiting this real-money position from here is not available right now. Exit it in Kite.",
  OPTION_NAKED_NOT_PERMITTED: "Selling options without protection is not allowed.",
  OPTION_NAKED_REQUIRES_STOP: "Selling options without protection needs a stop-loss.",
  OPTION_MAX_LOSS_EXCEEDED: "The most this could lose is more than you allow.",
  OPTION_EXPIRY_POLICY_NOT_ALLOWED: "This expiry is not allowed for this strategy.",
  OPTION_STRUCTURE_FAMILY_NOT_ALLOWED: "This kind of options trade is not allowed for this strategy.",
  OPTION_HEDGE_NOT_FILLED: "The protective option has not been bought yet, so the sale was held back.",
  OPTION_HEDGE_RELEASE_WITHHELD: "The protection must stay in place until the other legs close.",
  OPTION_PLAN_LEGS_MISSING: "The options order was incomplete, so nothing was sent.",
  OPTION_CHAIN_SNAPSHOT_UNAVAILABLE: "The options prices were not available, so nothing was sent. Try again.",
  OPTION_ADJUSTMENT_ROLL_INCOMPLETE: "Moving this position to a new expiry did not finish. Check the position.",
  LIVE_OPTION_MARGIN_EVIDENCE_STALE: "The cash check for this options order was out of date. Try again.",
  LIVE_OPTION_MARGIN_EVIDENCE_UNAVAILABLE: "The cash check for this options order was not available. Try again.",

  // Cancel, close, sell everything
  CANCEL_EVIDENCE_CHANGED: "The waiting orders changed since you looked. Refresh and try again.",
  CANCEL_ORDER_NOT_OWNED: "The app could not confirm this order belongs to this strategy, so it was left alone.",
  CANCEL_PROTECTIVE_ORDER_FORBIDDEN: "This is a protective order, so it is never cancelled from here.",
  CANCEL_REDUCTION_FORBIDDEN: "This order is closing a position, so it is never cancelled from here.",
  DEAD_SUBMISSION_EVIDENCE_UNAVAILABLE: "The app has nothing to show for this step yet, so it cannot be marked.",
  DEAD_SUBMISSION_EVIDENCE_CHANGED: "This step changed since you looked. Check it again.",
  DEAD_SUBMISSION_OPEN_REMAINDER: "Part of this order is still open, so it cannot be marked yet.",
  DEAD_SUBMISSION_PROTECTIVE_FORBIDDEN: "This is a protective exit. Resolve it as a protective exit.",
  DEAD_SUBMISSION_UNRESOLVED: "Some orders from this strategy have an unknown result. Check each one in Kite, mark what you found, then try again.",
  FLATTEN_EVALUATION_ACTIVE: "The strategy may still be running, so selling everything was refused. Stop it first.",
  FLATTEN_LIVE_NONOPTION_UNSUPPORTED: "An earlier try could not close real shares or futures. Sell everything again.",
  FLATTEN_OPERATION_NONE: "Sell everything has not been started for this strategy.",
  FLATTEN_PLAN_INCREASES_EXPOSURE: "The sell would have made the position bigger, so it was refused.",
  FLATTEN_REDUCTION_RUN_UNBOUND: "The app could not link this sale to the strategy, so it was refused.",
  FLATTEN_REDUCTION_PLAN_REFUSED: "The sale was refused. Check the position in Kite.",
  FLATTEN_REDUCTION_INSTRUMENT_UNKNOWN: "The app does not know this instrument, so it could not sell it. Close it in Kite.",
  FLATTEN_REDUCTION_PIPELINE_UNAVAILABLE: "Selling is not available right now, so this was not closed. Try again.",
  FLATTEN_UNATTRIBUTED_EXPOSURE: "Some holdings could not be tied to this strategy, so the app cannot say it is fully closed. Check Kite.",
  FLATTEN_OPTION_RUN_COVERAGE_UNKNOWN: "The app could not read every options position, so it cannot say they are all closed. Check Kite.",
  REDUCTION_PREFLIGHT_UNAVAILABLE: "The app could not check this sale first, so nothing was sent. Try again.",
  ACCOUNT_CLOSE_CONFIRMATION_IN_PROGRESS: "Closing the account is already being confirmed.",
  ACCOUNT_CLOSE_PREVIEW_UNAVAILABLE: "The app could not read your positions and orders for this review. Try again.",
  ACCOUNT_CLOSE_REASON_REQUIRED: "Enter a reason of up to 1,000 characters.",
  ACCOUNT_CLOSE_UNAVAILABLE: "Closing the account is unavailable right now.",
  ACCOUNT_CLOSE_LINK_UNREADABLE: "The app could not read the account close linked to the kill switch.",
  ACCOUNT_CLOSE_ATTEMPT_LIMIT: "The kill switch reached its limit of three tries to close the account. Check Kite.",
  AUTOSLICE_CHILDREN_UNVERIFIED: "Kite did not confirm that all the smaller orders are finished.",
  AUTOSLICE_SHORT_REQUIRED: "The app could not confirm that Kite accepted only part of the split order.",
  KILL_SWITCH_CONFIRM_REQUIRED: "Type FLATTEN ALL exactly as shown.",
  KILL_SWITCH_START_IN_PROGRESS: "The kill switch is already starting.",
  LIVE_LANES_NOT_CLOSED: "The app could not confirm that new real-money trades were turned off.",
  UNKNOWN_WRITE_CLAIM_REQUIRED: "This order no longer has an unknown result.",
  WRITE_CLAIM_CHANGED: "The order record changed. Refresh the list and check Kite again.",
  WRITE_CLAIM_HAS_BROKER_EVIDENCE: "There is a sign that Kite received this order, so it stays locked.",
  "Write claim not found": "This order record could not be found.",
  "Reason and evidence are required": "Enter both a reason and what you saw in Kite.",
  "Outcome, reason and evidence are required": "Choose what you found in Kite and enter both a reason and what you saw.",
};

const FALLBACK = "Something went wrong, so the order was not placed. Check Kite for what went through, then try again.";

/** Words only: what happened and what to do. Never the code. */
export function refusalSentence(code: string | null | undefined): string {
  const key = String(code ?? "").trim();
  if (!key) return "No reason was recorded.";
  const known = REFUSALS[key];
  if (known) return known;
  if (/_(UNAVAILABLE|UNREADABLE|MISSING)$/.test(key)) {
    return "The app could not read something it needs, so nothing was sent. Try again in a minute.";
  }
  if (/_(STALE|CHANGED|DRIFT)/.test(key)) {
    return "Things changed while this was being checked, so nothing was sent. Run it again.";
  }
  if (/_(UNKNOWN|UNCERTAIN|UNRESOLVED)$/.test(key)) {
    return "The app cannot tell what happened. Check Kite before doing anything else.";
  }
  return FALLBACK;
}

/** Empty string when there is no code. For a small "Details" disclosure. */
export function refusalCode(code: string | null | undefined): string {
  return String(code ?? "").trim();
}

/** Alias kept for the options screens. */
export const withRefusalCopy = (code: string | null | undefined): string =>
  refusalCode(code) ? refusalSentence(code) : "";

type Json = Record<string, unknown>;

function object(value: unknown): Json {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Json) : {};
}

function list(value: unknown): Json[] {
  return Array.isArray(value) ? value.map(object) : [];
}

type Leg = { side: string; quantity: number; symbol: string };

function legText(leg: Leg): string {
  return `${leg.side === "SELL" ? "Sell" : "Buy"} ${units(leg.quantity)} ${leg.symbol}`;
}

export function requestLegs(request: ExecutionRequestRow): Leg[] {
  const steps = list(object(request.execution_detail?.result).steps);
  const sent = steps.flatMap((step) => {
    const detail = object(step.detail);
    const spec = object(detail.step_spec);
    const symbol = spec.tradingsymbol ?? detail.tradingsymbol;
    const side = spec.side ?? detail.side;
    const quantity = Number(spec.quantity ?? detail.quantity);
    return typeof symbol === "string" && typeof side === "string" && quantity > 0
      ? [{ side: side.toUpperCase(), quantity, symbol }]
      : [];
  });
  if (sent.length > 0) return sent;
  const admission = object(object(request.refusal_detail?.admission).detail);
  return list(admission.per_instrument).flatMap((row) => {
    const delta = Number(row.delta);
    return typeof row.tradingsymbol === "string" && delta
      ? [{ side: delta < 0 ? "SELL" : "BUY", quantity: Math.abs(delta), symbol: row.tradingsymbol }]
      : [];
  });
}

export function requestTitle(request: ExecutionRequestRow): string {
  const legs = requestLegs(request);
  if (legs.length === 0) return "Trade request";
  if (legs.length <= 3) return legs.map(legText).join(", ");
  return `${legs.slice(0, 2).map(legText).join(", ")} and ${legs.length - 2} more`;
}

export function requestOrderIds(request: ExecutionRequestRow): string[] {
  const result = object(request.execution_detail?.result);
  const ids = [result.broker_order_ids, result.paper_order_ids].flatMap((value) =>
    Array.isArray(value) ? value.map(String) : [],
  );
  return [...new Set(ids)];
}

export type RequestOutcome = { label: string; detail: string | null; tone: "good" | "bad" | "wait" | "quiet" };

/**
 * The request only says the order was sent. The strategy's own trades say
 * whether it filled, so they are read together; without a trade it is never
 * called done.
 */
export function requestOutcome(
  request: ExecutionRequestRow,
  trades: readonly StrategyTrade[],
): RequestOutcome {
  switch (request.status) {
    case "awaiting_approval":
      return { label: "Waiting for you", detail: null, tone: "wait" };
    case "requested":
    case "queued":
      return { label: "In the queue", detail: "Nothing has been sent yet.", tone: "wait" };
    case "dispatching":
      return { label: "Sending", detail: "Waiting for the answer.", tone: "wait" };
    case "rejected":
      return { label: "You said no", detail: "Nothing was sent.", tone: "quiet" };
    case "dispatch_unresolved":
      return {
        label: "Result not known",
        detail: "The app cannot tell whether Kite got this order. It will not be sent again by itself.",
        tone: "bad",
      };
    case "refused": {
      const inner = object(request.refusal_detail?.admission).rejection_reason;
      const code = typeof inner === "string" ? inner : request.refusal_code;
      return { label: "Not placed", detail: refusalSentence(code), tone: "bad" };
    }
  }
  if (request.status !== "executed") return { label: request.status, detail: null, tone: "quiet" };

  const ids = new Set(requestOrderIds(request));
  const fills = trades.filter((trade) => ids.has(trade.order_id));
  if (fills.length > 0) {
    const quantity = fills.reduce((sum, fill) => sum + fill.quantity, 0);
    const value = fills.reduce((sum, fill) => sum + fill.quantity * fill.price, 0);
    const wanted = requestLegs(request).reduce((sum, leg) => sum + leg.quantity, 0);
    const several = new Set(fills.map((fill) => fill.symbol)).size > 1;
    return {
      label: wanted > quantity ? `${units(quantity)} of ${units(wanted)} done` : "Done",
      detail: several ? null : `At ${price(value / quantity)}`,
      tone: "good",
    };
  }
  switch (request.outcome_state) {
    case "filled":
      return { label: "Done", detail: null, tone: "good" };
    case "partial":
      return { label: "Partly done", detail: null, tone: "wait" };
    case "rejected":
      return { label: "Rejected by Kite", detail: null, tone: "bad" };
    case "failed":
      return { label: "Failed", detail: null, tone: "bad" };
    case "no_op":
      return { label: "Nothing to do", detail: "It already held what it wanted.", tone: "quiet" };
    case "accepted":
      return { label: "At Kite", detail: "Accepted. No trade seen yet.", tone: "wait" };
    case "uncertain":
      return { label: "Result not known", detail: "The connection to Kite failed while sending.", tone: "bad" };
    default:
      return { label: "Sent", detail: "No trade seen for it.", tone: "quiet" };
  }
}
