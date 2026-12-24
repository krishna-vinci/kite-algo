"""Crash-safe hosted session decisions. Callbacks must be free of side effects."""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from typing import Any, Callable


def _authority(ctx):
    if ctx.session is None or not ctx.run.session_nonce:
        raise ValueError("A claimed hosted market session is required")
    return {"strategy_run_id": ctx.run_id, "schema_version": 1}, ctx.run.session_nonce


def checkpoint(ctx) -> dict[str, Any]:
    """Return committed state and cursor plus any trigger still awaiting resolution."""
    scope, nonce = _authority(ctx)
    return ctx.client.decision_checkpoint(scope, session_nonce=nonce)


def decide(ctx, *, trigger_key: str, snapshot: dict, watermark: dict, callback: Callable) -> dict[str, Any]:
    """Decide once per session trigger. Retry with the same inputs after interruption.

    The callback receives a dict containing trigger_key, evaluation_id, decision_time,
    revision, state, snapshot and watermark. It returns next_state plus an explicit
    proposal (target_kind and payload) or None for a no-op. Delivery freezes a plan
    only. Request execution separately, after checking proposal_result.
    """
    scope, nonce = _authority(ctx)
    claim = ctx.client.begin_decision(
        dict(scope, trigger_key=trigger_key, snapshot=snapshot, watermark=watermark), session_nonce=nonce,
    )
    if claim["status"] in ("delivered", "noop"):
        return claim
    if claim["status"] != "claimed" or claim["trigger_key"] != trigger_key:
        raise RuntimeError("Unexpected decision claim")
    observation = {k: deepcopy(claim[k]) for k in (
        "trigger_key", "evaluation_id", "decision_time", "revision", "state", "snapshot", "watermark",
    )}
    result = callback(observation)
    if not isinstance(result, dict) or set(result) != {"next_state", "proposal"}:
        raise ValueError("A decision requires next_state and an explicit proposal or None")
    return ctx.client.commit_decision(
        dict(scope, trigger_key=trigger_key, evaluation_id=claim["evaluation_id"], revision=claim["revision"],
             lease_epoch=claim["lease_epoch"], next_state=result["next_state"], proposal=result["proposal"]),
        session_nonce=nonce,
    )


def request_decision_execution(ctx, decision: dict[str, Any]) -> dict[str, Any]:
    """Explicitly request the delivered plan through the normal execution gate.

    After a lost acknowledgement, fetch the same decision with decide() and
    retry this call. Only the bound evaluation and frozen plan determine the
    request key. A returned request can still need approval or reconciliation.
    """
    _authority(ctx)
    result = decision.get("proposal_result") or {}
    plan = result.get("plan") or {}
    evaluation_id = str(decision.get("evaluation_id") or "")
    prefix = f"session:{ctx.session.schedule_id}:{ctx.session.date}:"
    if (
        decision.get("status") != "delivered" or result.get("status") != "validated"
        or not plan.get("plan_id") or not result.get("proposal_id")
        or plan.get("proposal_id") != result["proposal_id"]
        or not re.fullmatch(re.escape(prefix) + r"[0-9]+", evaluation_id)
        or decision.get("strategy_run_id") != ctx.run_id
        or decision.get("execution_environment") != ctx.execution_mode
        or plan.get("account_id") != ctx.run.config.account_scope
        or f"hosted:{plan.get('strategy_id')}" != ctx.template_id
    ):
        raise ValueError("A delivered, validated plan for this session and run is required")
    plan_id = plan["plan_id"]
    key = hashlib.sha256(f"{evaluation_id}\n{plan_id}".encode()).hexdigest()
    return ctx.request_execution(plan_id, idempotency_key=f"session-decision:{key}")
