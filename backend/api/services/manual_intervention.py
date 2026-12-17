"""Read broker evidence for a pre-authorized, single-generation option run."""

from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import quote

from sqlalchemy import text

from backend.options.protection.backup_stop import backup_pending
from backend.options.protection.staged_exit import StagedStructureExit, unresolved_stage_claim
from backend.strategies import manual_intervention as intervention
from backend.strategies.account_truth import AccountTruthStore

logger = logging.getLogger(__name__)


def _read_broker(account):
    from backend.api.routers.worker_shared import _load_live_kite_for_account
    from backend.execution.reduction.positions import _parse_payload
    from backend.options.protection.backup_stop import KiteAlerts

    kite = _load_live_kite_for_account(account)
    KiteAlerts(kite)  # Register the existing alert inventory route.
    snapshot = {
        "holdings": kite.holdings(), "gtts": kite.get_gtts(),
        "alerts": kite._request("backup_stop.alerts", "GET"),
        "trades": kite.trades(), "orders": kite.orders(),
    }
    if not all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
               for rows in snapshot.values()):
        raise ValueError("Incomplete broker inventory")
    snapshot["positions"] = _parse_payload(kite.positions())
    return snapshot


def _alert_liability(snapshot, symbols):
    for alert in snapshot["alerts"]:
        if alert.get("type") == "simple" or alert.get("status") == "deleted":
            continue
        basket = alert.get("basket") or {}
        items = basket.get("items") if isinstance(basket, dict) else None
        if not items or any(not item.get("tradingsymbol") or item["tradingsymbol"] in symbols for item in items):
            return True
    for gtt in snapshot["gtts"]:
        if gtt.get("status") in ("cancelled", "deleted", "expired", "disabled"):
            continue
        orders = gtt.get("orders")
        if not orders or any(not row.get("tradingsymbol") or row["tradingsymbol"] in symbols for row in orders):
            return True
    return False


def _evidence(factory, run, snapshot):
    """Require exact broker, fill and ownership agreement. Never manufacture a run trade."""
    policy = run.metadata["manual_intervention"]
    account = policy["account_id"]
    if run.status == "adjusting" and not policy.get("incident"):
        return {"changed": False}
    own = StagedStructureExit.own_open_by_leg(run)
    legs = []
    seen = set()
    for leg in StagedStructureExit.known_run_legs(run):
        key = (leg["exchange"], leg["tradingsymbol"], leg.get("product") or run.product)
        if key in seen or not leg.get("instrument_token"):
            raise ValueError("Ambiguous leg identity")
        seen.add(key)
        row = snapshot["positions"].get(key)
        if row is not None and row.instrument_token != leg["instrument_token"]:
            raise ValueError("Instrument identity mismatch")
        legs.append(dict(exchange=key[0], tradingsymbol=key[1], product=key[2],
                         instrument_token=leg["instrument_token"], expected=own.get(leg["leg_id"], 0),
                         remaining=row.quantity if row else 0))
    changed = [leg for leg in legs if leg["remaining"] != leg["expected"]]
    result = {"legs": legs, "changed": bool(changed)}
    if not changed and not policy.get("incident"):
        return result
    if not legs or any(policy[k] != v for k, v in intervention.binding(run).items()):
        return {**result, "needs_action": "structure_changed"}
    if run.status not in ("entered", "exited", "settled") or (
            run.metadata.get("owner_exit_action") and run.status == "entered"):
        return {**result, "needs_action": "another_action_in_progress"}
    if unresolved_stage_claim(run.orders):
        return {**result, "needs_action": "unresolved_stage"}
    symbols = {leg["tradingsymbol"] for leg in legs}
    if _alert_liability(snapshot, symbols) or backup_pending(run):
        return {**result, "needs_action": "check_order_capable_alerts"}
    relevant = {}
    working = False
    for order in snapshot["orders"]:
        if order.get("tradingsymbol") not in symbols:
            continue
        if order.get("status") not in ("COMPLETE", "CANCELLED", "REJECTED"):
            working = True
        oid = str(order["order_id"])
        if oid in relevant and relevant[oid] != order:
            return {**result, "needs_action": "conflicting_order_snapshots"}
        relevant[oid] = order
    with factory() as db:
        siblings = db.execute(text("""
            SELECT r.legs FROM public.option_run_states r
            JOIN public.strategy_plan_option_runs b ON b.option_run_id=r.strategy_run_id
            WHERE b.phase='entry' AND b.account_id=:account AND b.execution_environment='live'
              AND r.strategy_run_id<>:run AND r.status NOT IN ('exited', 'settled')
        """), {"account": account, "run": run.strategy_run_id}).scalars()
        for raw in siblings:
            sibling = json.loads(raw) if isinstance(raw, str) else raw
            if any(leg["tradingsymbol"] in symbols for leg in sibling):
                return {**result, "needs_action": "shared_or_unattributed_position"}
        reason = AccountTruthStore(factory).verify_option_residual(
            db, policy=policy, legs=legs, orders=relevant, trades=snapshot["trades"],
        )
    if working:
        return {**result, "verified": bool(changed and not reason), "needs_action": "working_broker_order"}
    if reason:
        return {**result, "needs_action": reason}
    return {**result, "verified": bool(changed), "flat": all(leg["remaining"] == 0 for leg in legs)}


def _observe(factory, run):
    from backend.api.services.option_run_repair import option_run_repair_scope
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    policy = run.metadata["manual_intervention"]
    if not policy.get("incident"):
        if run.status != "entered" or run.metadata.get("owner_exit_action"):
            return {"changed": False}
        with factory() as db:
            symbols = {leg["tradingsymbol"] for leg in StagedStructureExit.known_run_legs(run)}
            if not AccountTruthStore(factory).recent_external_fill(db, policy, symbols):
                return {"changed": False}
    scope = option_run_repair_scope(
        SqlAlchemyStrategyRepository(factory), policy["owner_id"], policy["strategy_id"],
        run.strategy_run_id, factory,
    )
    if (scope["account_id"] != policy["account_id"] or scope["execution_environment"] != "live"
            or run.strategy_run_id != policy["option_run_id"]):
        raise ValueError("Binding changed")
    return _evidence(factory, run, _read_broker(scope["account_id"]))


def _notify(policy, incident):
    from backend.app.config import get_allowed_cors_origins
    from backend.platform.owner_alerts import alert_owner_nowait

    base = next((url for url in get_allowed_cors_origins() if url.startswith("https://")), "")
    url = (f"{base.rstrip('/')}/strategies/{quote(policy['strategy_id'], safe='')}"
           f"?intervention={quote(policy['option_run_id'], safe='')}")
    legs = incident.get("legs") or []
    positions = ", ".join(f"{leg['tradingsymbol']} {leg['expected']} to {leg['remaining']}" for leg in legs)
    state = incident["state"]
    reason = incident.get("needs_action") or ""
    deadline = incident.get("deadline")
    action = {
        "waiting": f"App will attempt residual exit at {deadline}. Respond on the run.",
        "claimed": "App owns the residual exit. Check open orders before acting.",
        "takeover": "Owner handling in Kite. Independent stops remain active.",
        "review": "Reconcile in Kite. No timer until verified.",
        "flat": "Broker flat. Verify reconciliation before resuming.",
    }[state]
    alert_owner_nowait(
        key=f"manual-option:{incident['incident_id']}:{state}:{reason}",
        title="Option intervention" + (" - short exposure" if any(leg["remaining"] < 0 for leg in legs) else ""),
        message=f"{positions}. {action} {reason} {url}", tags=("warning",),
    )


async def check_run(recovery, run_id):
    from backend.api.services.protection_runtime import submit_worker_protection_structure_exit

    factory, store = recovery.session_factory, recovery.store
    run = await asyncio.to_thread(store.get_run, run_id)
    policy = run.metadata.get("manual_intervention")
    if not policy or not intervention.enabled():
        return
    try:
        if StagedStructureExit.stage_records(run):
            staged = StagedStructureExit(session_factory=factory, run_store=store)
            receipts = await asyncio.to_thread(staged.reconcile_own_fills, run)
            if receipts["mismatched_fills"]:
                raise ValueError("Unmatched stage fills")
            run = await asyncio.to_thread(store.get_run, run_id)
        observation = await asyncio.to_thread(_observe, factory, run)
    except Exception:
        logger.warning("Manual intervention evidence unavailable for %s", run_id)
        if not policy.get("incident"):
            from backend.platform.owner_alerts import alert_owner_nowait

            alert_owner_nowait(
                key=f"manual-option:monitoring:{run_id}",
                title="Option intervention monitoring unavailable",
                message=f"Run {run_id}. Verify orders and positions in Kite. No manual change confirmed.",
            )
            return
        observation = {"needs_action": "evidence_unavailable"}
    incident = await asyncio.to_thread(intervention.reconcile, factory, store, run, observation, recovery.clock)
    if not incident:
        return
    try:
        _notify(policy, incident)
    except Exception:
        logger.warning("Could not notify about option intervention %s", run_id)
    if incident["state"] != "claimed" or incident.get("needs_action"):
        return

    # Repeat the check after winning the durable claim. The normal protection
    # submitter also re-reads positions and owns all stage claims and fill ingestion.
    current = await asyncio.to_thread(store.get_run, run_id)
    try:
        fresh = await asyncio.to_thread(_observe, factory, current)
        latest = await asyncio.to_thread(intervention.reconcile, factory, store, current, fresh, recovery.clock)
        if (not latest or latest["state"] != "claimed" or latest["incident_id"] != incident["incident_id"]
                or not fresh.get("verified") or fresh.get("needs_action") or current.status != "entered"):
            return
        from backend.options.protection.ownership import OptionProtectionOwnerStore

        owner = await asyncio.to_thread(OptionProtectionOwnerStore(session_factory=factory).read, run_id)
        if (not owner or owner["state"] != "active" or not owner["owner_run_id"]
                or owner["account_id"] != policy["account_id"] or owner["strategy_id"] != policy["strategy_id"]
                or owner["execution_environment"] != "live" or not intervention.enabled()):
            raise ValueError("No verified protection owner")
        worker_id = owner["owner_run_id"]
        outcome = await submit_worker_protection_structure_exit(recovery.request, {
            "strategy_run_id": worker_id, "owner_exit_option_run_id": run_id,
            "account_scope": policy["account_id"], "execution_mode": "live",
            "metadata": current.metadata, "runtime_state": {
                "backend_protection": {"structure": {"structure_digest": policy["structure_digest"]}},
            },
        }, {"status": "triggered", "triggered_rule": "manual_intervention"})
        if outcome.get("submitted") or outcome.get("complete"):
            return
        reason = outcome.get("reason") or "exit_not_submitted"
    except Exception:
        logger.warning("Could not verify manual intervention handoff for %s", run_id)
        reason = "handoff_unavailable"
    current = await asyncio.to_thread(store.get_run, run_id)
    await asyncio.to_thread(intervention.reconcile, factory, store, current,
                            {"needs_action": reason}, recovery.clock)
