"""Seed the execution-request row that holds an approval in tests.

An approval is stored on the ``hosted_execution_requests`` row that wrote it, so a
test that calls ``ApprovalService.approve`` directly, or seeds an approval, first
needs such a row for the plan. ``seed_approval_holder`` inserts a minimal one (and,
where the table exists, the hosted strategy it must belong to).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import inspect

_NOW = datetime(2026, 9, 1, 3, 0, tzinfo=timezone.utc)


def seed_approval_holder(
    session_factory: Any,
    *,
    plan_id: str,
    strategy_id: str,
    account_id: str,
    owner_id: str = "app:owner",
    plan_hash: str = "h" * 64,
    request_id: Optional[str] = None,
    request_status: str = "queued",
    refusal_code: Optional[str] = None,
    approval: Optional[Mapping[str, Any]] = None,
) -> str:
    """Insert one request row for ``plan_id`` and return its ``request_id``.

    ``approval`` (optional) also writes an approval onto the row, as the service
    does: ``approval_id``, ``status`` (default ``active``), ``plan_hash``,
    ``reservation_id``, ``actor_kind`` and any other pin, plus ``valid_until``.
    """
    from backend.strategies.models import HostedExecutionRequest, HostedStrategy

    request_id = request_id or str(uuid.uuid4())
    with session_factory() as session:
        if inspect(session.get_bind()).has_table("hosted_strategies"):
            if session.get(HostedStrategy, strategy_id) is None:
                session.add(
                    HostedStrategy(
                        id=strategy_id,
                        owner_id=owner_id,
                        name=f"hosted {strategy_id}",
                        template_id=f"hosted:{strategy_id}",
                        default_account_scope=account_id,
                        max_duration_s=3600,
                        progress_deadline_s=600,
                        stale_exit_policy="none",
                    )
                )
                session.flush()
        row = HostedExecutionRequest(
            request_id=request_id,
            owner_id=owner_id,
            strategy_id=strategy_id,
            canonical_strategy_id=strategy_id,
            account_id=account_id,
            execution_environment="live",
            strategy_run_id=f"run-{request_id}",
            version_id="version-1",
            source_sha256="s" * 64,
            policy_hash="p" * 64,
            plan_id=plan_id,
            plan_hash=plan_hash,
            authorization_mode="approval_based",
            status=request_status,
            refusal_code=refusal_code,
            idempotency_key=f"key-{request_id}",
            request_hash="r" * 64,
        )
        if approval is not None:
            values: Dict[str, Any] = dict(approval)
            pins = {
                "plan_hash": plan_hash,
                "exposure_snapshot_version": 1,
                "exposure_snapshot_hash": "e" * 64,
                "reconciliation_version": 0,
                "catalog_generation": str(uuid.uuid4()),
                "session_product_snapshot": {},
                "actor_id": owner_id,
            }
            for key in list(values):
                if key in (
                    "approval_id", "status", "actor_kind", "evidence", "valid_from", "valid_until",
                ):
                    continue
                pins[key] = values.pop(key)
            row.approval_id = str(values.get("approval_id") or uuid.uuid4())
            row.approval_pins = pins
            row.approval_status = str(values.get("status") or "active")
            row.approval_actor_kind = str(values.get("actor_kind") or "manual")
            row.approval_evidence = dict(values.get("evidence") or {})
            row.approval_valid_from = values.get("valid_from") or _NOW
            row.approval_valid_until = values.get("valid_until") or (_NOW + timedelta(days=3650))
        session.add(row)
        session.commit()
    return request_id
