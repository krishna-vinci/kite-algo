"""Owner-only option intervention. Lifecycle writes cannot create or reset this metadata."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import inspect, text


def enabled():
    return os.getenv("KITE_MANUAL_INTERVENTION_ENABLED") == "1"


def _field(db, path):
    if db.get_bind().dialect.name == "sqlite":
        return f"json_extract(metadata, '$.manual_intervention.{path}')"
    return "metadata #>> '{manual_intervention," + path.replace(".", ",") + "}'"


def manual_intervention_blocker(session, *, strategy_id, account_id):
    """A verified flat broker snapshot alone does not reconcile the strategy ledger."""
    if session.get_bind().dialect.name == "sqlite":
        inspector = inspect(session.connection())
        if "public" not in inspector.get_schema_names() or not inspector.has_table("option_run_states", schema="public"):
            return None
    incident = _field(session, "incident.incident_id")
    row = session.execute(text(f"""
        SELECT strategy_run_id, {incident} FROM public.option_run_states
        WHERE {_field(session, 'strategy_id')} = :strategy
          AND {_field(session, 'account_id')} = :account AND {incident} IS NOT NULL
          AND COALESCE({_field(session, 'incident.state')}, '') <> 'resolved'
        LIMIT 1
    """), {"strategy": strategy_id, "account": account_id}).first()
    if row:
        return {"reason": "OPTION_MANUAL_INTERVENTION", "option_run_id": row[0], "incident_id": row[1]}
    return None


def watched_runs(factory):
    with factory() as db:
        return list(db.execute(text(f"""
            SELECT strategy_run_id FROM public.option_run_states
            WHERE {_field(db, 'armed_at')} IS NOT NULL
              AND COALESCE({_field(db, 'incident.state')}, '') NOT IN ('flat','resolved')
              AND (status NOT IN ('exited','settled') OR {_field(db, 'incident.incident_id')} IS NOT NULL)
        """)).scalars())


def _persist(db, run, policy):
    expr = ("json_set(metadata, '$.manual_intervention', json(:value))"
            if db.get_bind().dialect.name == "sqlite"
            else "jsonb_set(metadata, '{manual_intervention}', CAST(:value AS jsonb), true)")
    db.execute(text(f"""
        UPDATE public.option_run_states SET metadata = {expr}
        WHERE strategy_run_id = :run
    """), {"run": run.strategy_run_id, "value": json.dumps(policy)})
    db.commit()


def binding(run):
    return {
        "structure_digest": (run.protection or {}).get("structure_digest"),
        "generation": str(run.metadata.get("structure_generation", 1)),
    }


def _matches_structure(policy, run):
    return all(policy.get(k) == v for k, v in binding(run).items())


def _closed_legs(legs):
    return {(leg["exchange"], leg["tradingsymbol"], leg["product"]): leg
            for leg in legs if leg.get("expected") and leg.get("remaining") == 0}


def closed_legs(incident):
    """Previously verified closures fence replacement inventory, never authorize a send."""
    # Before the durable list existed, the last verified observation was all we kept.
    previous = incident.get("legs") if incident.get("detected_at") and not incident.get("needs_action") else None
    return _closed_legs(incident.get("closed_legs") or previous or [])


def view(policy, run):
    incident = policy.get("incident")
    matches = _matches_structure(policy, run)
    was_armed = bool(policy.get("armed_at"))
    armed = was_armed and matches and (incident or {}).get("state") != "resolved"
    return {"enabled": enabled(), "armed": armed, "incident": incident,
            "rearm_required": was_armed and not matches and incident is None}


def _check_scope(policy, scope):
    if policy and any(policy.get(k) != scope[k] for k in ("account_id", "strategy_id", "owner_id")):
        raise ValueError("Option intervention scope changed")


def _require_reconciled(db, policy, run, now):
    from backend.options.protection.staged_exit import unresolved_stage_claim
    from backend.strategies.account_truth import AccountTruthStore, coordinate_of

    incident = policy["incident"]
    if (incident["state"] != "flat" or run.status not in ("exited", "settled")
            or unresolved_stage_claim(run.orders) or not incident.get("legs")):
        raise ValueError("Awaiting terminal option reconciliation")
    released = db.execute(text("""
        SELECT 1 FROM public.option_protection_owners WHERE option_run_id=:option_run_id
          AND account_id=:account_id AND strategy_id=:strategy_id AND execution_environment='live'
          AND state='released' AND owner_run_id IS NULL
    """), policy).first()
    if not released:
        raise ValueError("Protection owner still active")
    account = policy["account_id"]
    truth = AccountTruthStore()
    manual = truth.manual_residual_by_coordinate(account_id=account, db=db)
    for leg in incident["legs"]:
        seen = db.execute(text("""
            SELECT last_reconciled_at FROM public.account_positions a
            WHERE a.account_id=:account AND a.instrument_token=:instrument_token AND a.product=:product
              AND a.exchange=:exchange AND a.tradingsymbol=:tradingsymbol AND a.net_quantity=0
              AND NOT EXISTS (
                SELECT 1 FROM strategy_position_projection p WHERE p.account_id=:account
                  AND p.exchange=:exchange AND p.tradingsymbol=:tradingsymbol AND p.product=:product
                  AND p.execution_environment='live' AND p.net_quantity<>0
              )
        """), {**leg, "account": account}).scalar_one_or_none()
        if isinstance(seen, str):
            seen = datetime.fromisoformat(seen)
        if (not seen or not seen.tzinfo or not 0 <= (now - seen).total_seconds() <= 180
                or seen < datetime.fromisoformat(incident["flat_at"])
                or manual.get(coordinate_of(leg), 0) or truth.option_write_pending(db, account, leg)):
            raise ValueError("Awaiting reconciled broker and strategy books")


def respond(factory, store, scope, *, action=None, incident_id=None,
            expected_generation=None, expected_structure_digest=None, clock):
    """Serialize owner choices and expiry using the same durable option run row."""
    from backend.options.protection.staged_exit import unresolved_stage_claim

    with factory() as db:
        run = store.get_run_in_session(db, scope["option_run_id"], for_update=action is not None)
        policy = run.metadata.get("manual_intervention") or {}
        _check_scope(policy, scope)
        if not action:
            return view(policy, run)
        if scope["execution_environment"] != "live" or not enabled():
            raise ValueError("Live intervention monitoring is disabled")
        now = clock()
        incident = policy.get("incident")
        if action == "arm":
            current = binding(run)
            if (expected_generation is None or not expected_structure_digest
                    or current["generation"] != str(expected_generation)
                    or current["structure_digest"] != expected_structure_digest):
                raise ValueError("Option structure changed. Review the run before arming.")
            if (incident_id or incident is not None or _matches_structure(policy, run)
                    or run.status != "entered" or run.pending_legs or run.failed_legs
                    or run.metadata.get("owner_exit_action") or unresolved_stage_claim(run.orders)
                    or any(row.get("stage_digest") and row.get("state") in ("submitted", "partial")
                           for row in run.orders)):
                raise ValueError("Only a clean entered live structure can be armed")
            policy = {k: scope[k] for k in ("account_id", "strategy_id", "owner_id", "option_run_id")}
            policy.update(armed_at=now.isoformat(), **current)
        elif action == "resolve":
            if not incident or incident["incident_id"] != incident_id:
                raise ValueError("Incident changed")
            _require_reconciled(db, policy, run, now)
            incident.update(state="resolved", resolved_at=now.isoformat(), resolved_by=scope["owner_id"])
        else:
            if (not incident or incident["incident_id"] != incident_id or incident["state"] != "waiting"
                    or now >= datetime.fromisoformat(incident["deadline"])):
                raise ValueError("Incident changed or exit already due. Refresh the run.")
            if action not in ("exit_now", "takeover"):
                raise ValueError("Unknown incident action")
            if action == "exit_now" and (
                incident.get("needs_action") or not incident.get("legs") or run.status != "entered"
                or run.metadata.get("owner_exit_action") or unresolved_stage_claim(run.orders)
                or any(row.get("stage_digest") and row.get("state") in ("submitted", "partial")
                       for row in run.orders)
                or not _matches_structure(policy, run)
            ):
                raise ValueError("Exit evidence changed. Refresh the run.")
            incident.update(state="claimed" if action == "exit_now" else "takeover",
                            response=action, responded_at=now.isoformat(), actor=scope["owner_id"])
        _persist(db, run, policy)
        return view(policy, run)


def reconcile(factory, store, observed, evidence, clock):
    """First verified break starts one deadline. A review or takeover cannot mint a send."""
    with factory() as db:
        run = store.get_run_in_session(db, observed.strategy_run_id, for_update=True)
        policy = run.metadata.get("manual_intervention")
        # Routine metric writes can occur during the read. Only changes to
        # the authority, book, generation or competing orders invalidate it.
        if (not policy or policy != observed.metadata.get("manual_intervention")
                or run.status != observed.status or run.trades != observed.trades
                or run.orders != observed.orders or run.legs != observed.legs
                or binding(run) != binding(observed)
                or any(run.metadata.get(key) != observed.metadata.get(key)
                       for key in ("owner_exit_action", "backup_stops", "structure_generation_history"))):
            return None
        now = clock()
        incident = policy.get("incident")
        if incident and incident["state"] in ("flat", "resolved"):
            return None
        if not incident and not evidence.get("changed"):
            return None
        if not incident:
            incident = policy["incident"] = {"incident_id": str(uuid4()), "state": "review"}
        before = json.dumps(incident, sort_keys=True)
        closed = closed_legs(incident)
        if evidence.get("verified"):
            closed.update(_closed_legs(evidence.get("legs") or []))
        if closed:
            incident["closed_legs"] = list(closed.values())
            if any(leg.get("remaining") and (leg["exchange"], leg["tradingsymbol"], leg["product"]) in closed
                   for leg in evidence.get("legs") or []):
                evidence = {**evidence, "needs_action": "manual_leg_reopened"}
        if evidence.get("verified") and incident["state"] == "review":
            incident.update(state="waiting", detected_at=now.isoformat(),
                            deadline=(now + timedelta(seconds=60)).isoformat())
        if evidence.get("flat") and not evidence.get("needs_action"):
            incident.update(state="flat", flat_at=now.isoformat())
        elif incident["state"] == "waiting" and now >= datetime.fromisoformat(incident["deadline"]):
            incident["state"] = "claimed"
            incident["claimed_at"] = now.isoformat()
        if evidence.get("legs"):
            incident["legs"] = evidence["legs"]
        incident["needs_action"] = evidence.get("needs_action")
        if before != json.dumps(incident, sort_keys=True):
            _persist(db, run, policy)
        return incident
