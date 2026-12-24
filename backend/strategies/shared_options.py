"""Versioned, owner-issued shared trading funds. No allocation fallback."""
from __future__ import annotations

import math
from datetime import timezone

from sqlalchemy import inspect, select, text

from .attribution_models import StrategyPlan, StrategyPositionProjection, StrategyProjectionState
from .financing import PENDING_COMMITMENT_STATUSES
from .models import HostedExecutionGrant, HostedExecutionRequest, StrategyJob

KEY = "shared_options_funding"
ACCOUNT_KEY = "account_funding"


def normalize_policy(values, account_id, environment):
    fields = ("trading_budget_inr", "investing_reserve_inr", "cash_buffer_inr")
    if (set(values) != {"policy_version", *fields} or type(values["policy_version"]) is not int
            or values["policy_version"] != 1):
        raise ValueError("Shared options funding requires policy version 1 and all three amounts")
    if any(type(values[k]) not in (int, float) or not math.isfinite(values[k]) or values[k] < 0 for k in fields):
        raise ValueError("Funding amounts must be finite and nonnegative")
    if values["trading_budget_inr"] <= 0:
        raise ValueError("The trading budget must be positive")
    return {
        "policy_version": 1, "account_id": str(account_id), "execution_environment": environment,
        **{k: float(values[k]) for k in fields},
    }


def funding_grants(db, account_id, environment):
    """Only persisted active grants establish an account pool."""
    grant = HostedExecutionGrant
    if db.get_bind().dialect.name == "sqlite" and not inspect(db.connection()).has_table(grant.__tablename__):
        return {}
    rows = db.execute(select(grant).where(
        grant.account_id == account_id, grant.execution_environment == environment, grant.status == "active",
    )).scalars()
    return {row.strategy_id: row for row in rows if KEY in (row.policy_snapshot or {})
            or ACCOUNT_KEY in (row.policy_snapshot or {})}


def shared_grants(db, account_id, environment):
    return {sid: grant for sid, grant in funding_grants(db, account_id, environment).items()
            if KEY in grant.policy_snapshot}


def funding_policies(db, account_id, environment):
    return {sid: grant.policy_snapshot.get(KEY) or grant.policy_snapshot[ACCOUNT_KEY]
            for sid, grant in funding_grants(db, account_id, environment).items()}


def paper_cash(db, account_id):
    if db.get_bind().dialect.name == "sqlite" and not inspect(db.connection()).has_table("paper_accounts", schema="public"):
        return None
    cash = db.scalar(text(
        "SELECT available_funds FROM public.paper_accounts WHERE account_scope=:account AND currency='INR'"
    ), {"account": account_id})
    return float(cash) if cash is not None and math.isfinite(float(cash)) else None


def cash_buffer(db, account_id, environment):
    policies = funding_policies(db, account_id, environment)
    return max((p["cash_buffer_inr"] for p in policies.values()), default=0.0)


def grant_matches_plan(db, grant, plan, now):
    expiry = grant.expires_at
    if expiry is not None and (expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)) <= now:
        return False
    shared = KEY in grant.policy_snapshot
    if shared and (plan.get("resolved_plan") or {}).get("target_kind") != "option_structure":
        return False
    # Require the persisted job pin even when another version has the same policy.
    return db.execute(select(StrategyPlan.plan_id).join(
        StrategyJob, StrategyJob.id == StrategyPlan.job_id,
    ).where(
        StrategyPlan.plan_id == plan["plan_id"],
        StrategyPlan.plan_kind == "option_structure" if shared else True,
        StrategyPlan.strategy_id == grant.strategy_id, StrategyPlan.account_id == grant.account_id,
        StrategyJob.version_id == grant.version_id, StrategyJob.strategy_id == grant.strategy_id,
        StrategyJob.account_scope == grant.account_id, StrategyJob.execution_mode == grant.execution_environment,
    )).scalar_one_or_none() is not None


def investing(resolved):
    legs = (resolved or {}).get("legs") or ()
    return bool(legs) and all(leg.get("product") == "CNC" for leg in legs)


def headroom(db, policy, *, usable, required, is_investing=False, exclude_plan_id=None,
             enforce_trading_budget=True):
    """Charge a pending request once against each applicable limit.

    Broker live balance already reflects fills. Keep consumed trading holds
    against the category until a complete later publication proves it flat.
    """
    account, env = policy["account_id"], policy["execution_environment"]
    hold, state = HostedExecutionRequest, StrategyProjectionState
    rows = db.execute(select(
        hold, StrategyPlan.resolved_plan, state.last_rebuild_at, state.content_sha256,
    ).join(StrategyPlan, StrategyPlan.plan_id == hold.plan_id).outerjoin(state, (
        (state.strategy_id == hold.canonical_strategy_id) & (state.account_id == account)
        & (state.execution_environment == env)
    )).where(
        hold.account_id == account, hold.execution_environment == env,
        hold.hold_status.in_(PENDING_COMMITMENT_STATUSES + ("consumed",)),
        hold.hold_notional_inr > 0,
    )).all()
    pos = StrategyPositionProjection
    open_setups = set(db.execute(select(pos.strategy_id).where(
        pos.account_id == account, pos.execution_environment == env,
        pos.net_quantity != 0, pos.product != "CNC",
    )).scalars()) if enforce_trading_budget and not is_investing else set()
    backed = set()
    committed = pending = investing_pending = 0.0
    own_hold = None
    for request, resolved, published, digest in rows:
        owner = request.canonical_strategy_id
        if investing(resolved):
            if request.hold_status != "consumed" and request.plan_id != exclude_plan_id:
                investing_pending += request.hold_notional_inr
            continue
        backed.add(owner)
        if request.plan_id == exclude_plan_id:
            own_hold = request.hold_notional_inr
            continue
        if request.hold_status == "consumed":
            if (owner not in open_setups and digest and published and request.hold_consumed_at
                    and published >= request.hold_consumed_at):
                continue
        else:
            pending += request.hold_notional_inr
        committed += request.hold_notional_inr

    available = None
    if usable is not None and math.isfinite(usable) and math.isfinite(committed + investing_pending):
        cash = usable - policy["cash_buffer_inr"] - pending
        if is_investing:
            available = cash - investing_pending
        elif not enforce_trading_budget:
            # Legacy allocations do not opt into a peer's category cap. They
            # must still leave the investing reserve and pending orders funded.
            available = cash - max(investing_pending, policy["investing_reserve_inr"])
        elif not (open_setups - backed):
            available = min(
                policy["trading_budget_inr"] - committed,
                cash - max(investing_pending, policy["investing_reserve_inr"]),
            )
    if exclude_plan_id is not None and not is_investing:
        if own_hold is None:
            available = None
        elif available is not None:
            available = min(available, own_hold)
    return {
        **policy, "available_inr": available, "committed_inr": committed,
        "required_inr": required, "pending_inr": pending, "investing_pending_inr": investing_pending,
    }
