"""App-authenticated operator API for the alerts platform (Phase 6 6A.1).

The platform itself lives under ``/api/worker/*``, which is exempt from
app-cookie middleware and authenticates with a WORKER TOKEN. A browser has no
worker token and must not be given one (it would mean shipping a long-lived
credential into the page), so the operator UI needs a cookie-authenticated
surface. This router is that surface.

Design constraints, all deliberate:

- **Cookie auth only.** ``require_app_user`` on every route; no worker token is
  accepted here, and no route is mounted under an ``auth_exempt_path`` prefix,
  so the global middleware also gates it.
- **Server-side scope authorization.** The owner is decided by
  :func:`require_operator_scope` from a server allowlist; the client's ``scope``
  is a selection, never an authority.
- **No duplicated logic.** Serializers and payload builders are imported from
  the worker routers (``serialize_channel``, ``capabilities_payload``, …) and
  the same services are called, so the operator view cannot drift from the SDK
  view of the same data. Worker routes are untouched.
- **Nothing that sends by accident.** A test-send requires an explicit request;
  preview routes never persist.
"""

from __future__ import annotations

import contextlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from backend.alerts.explain import describe_stage
from backend.api.routers.worker_workflows import (
    _alerts_db,
    _parse_issues,
    _preview_evaluate,
    _validation_issues,
    _warning_issues,
    capabilities_payload,
    serialize_channel,
)
from backend.api.routers.worker_notifications import build_test_destination
from backend.api.schemas.workflows import (
    ChannelCreateRequest,
    IssueEnvelope,
    PreviewResponse,
    WorkflowCreateRequest,
    WorkflowFrequencyRequest,
    WorkflowPatchRequest,
    WorkflowValidateRequest,
    issue,
)
from backend.api.services.alerts_operator import (
    list_scope_options,
    require_operator_scope,
)
from backend.api.services.csrf import enforce_same_origin
from backend.workflows.compiler import (
    WorkflowValidationError,
    collect_warnings,
    compile_document,
)
from backend.workflows.watch import summary_of
from backend.workflows.parser import (
    WorkflowParseError,
    document_to_yaml,
    parse_workflow_dict,
    parse_workflow_yaml,
)
from backend.workflows.repository import (
    IN_FORCE_STATUSES,
    pause_held,
    snoozed_until,
    TERMINAL_SUBSCRIPTION_STATES,
    DomainConflict,
    IdempotencyConflict,
    RevisionConflict,
    SqlAlchemyWorkflowRepository,
    Workflow as WorkflowModel,
    WorkflowRevision,
)

router = APIRouter(prefix="/alerts", tags=["Alerts (operator)"])

__all__ = ["router"]

#: Client-facing staleness contract, matching the worker health endpoint.
STALE_AFTER_SECONDS = 300




def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


# ---------------------------------------------------------------------------
# scopes
# ---------------------------------------------------------------------------


@router.get("/scopes")
async def list_scopes(
    request: Request,
    session_factory: Any = Depends(_alerts_db),
):
    """Authorized alert scopes for this operator, and which hold data.

    Returns ONLY authorized scopes. The UI uses this to populate its scope
    picker so an operator whose alerts live under a token scope (``kite:paper-a``
    from the SDK, say) can select it instead of seeing an empty page and
    assuming nothing is configured — without the browser being able to reach any
    scope the server has not authorized.
    """
    from backend.app.auth import require_app_user

    user = require_app_user(request)
    options = list_scope_options(user, session_factory)
    return {
        "ok": True,
        "scopes": [
            {
                "scope": option.scope,
                "is_default": option.is_default,
                "has_data": option.has_data,
            }
            for option in options
        ],
        "note": (
            "Scopes come from ALERTS_OPERATOR_SCOPES on the server; the browser "
            "selects among them and can never request another. An empty list of "
            "workflows under an authorized scope means no alerts exist for it."
        ),
    }


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------


@router.get("/capabilities")
async def operator_capabilities(
    request: Request,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Everything the UI may offer, straight from the platform registry.

    Uses the worker route's *builder* (``capabilities_payload``) rather than
    calling the worker handler: that handler authorizes a worker bearer token,
    which a browser session cannot present — delegating to it made the route
    401 for an authenticated operator, which broke the entire authoring form
    (it renders from these capabilities).
    """
    _ = (request, scope)
    return {"ok": True, "capabilities": capabilities_payload(session_factory)}


# ---------------------------------------------------------------------------
# workflows
# ---------------------------------------------------------------------------


def _lifecycle_state(session: Any, workflow: Any, payload: Dict[str, Any]) -> str:
    """The operator-facing lifecycle:
    archived | draft | paused | active | triggered | expired.
    """
    if workflow.archived_at is not None:
        return "archived"
    if payload.get("active_revision") is None:
        return "draft"
    return _lifecycle_states_for_workflows(session, [workflow.id]).get(
        str(workflow.id), "active"
    )


def _effective_lifecycle(revision: WorkflowRevision, states: List[str]) -> str:
    """Lifecycle of an in-force revision, given its subscription states.

    A screener is paused through its revision; an alert through its
    subscriptions. An alert with nothing left to evaluate has finished, and must
    not read as still watching.
    """
    if revision.status == "paused":
        return "paused"
    if _is_screener(revision) or not states:
        return "active"
    live = [state for state in states if state not in TERMINAL_SUBSCRIPTION_STATES]
    if live:
        return "paused" if all(state == "paused" for state in live) else "active"
    return "triggered" if "completed" in states else "expired"


def _rule_summary(document: Any) -> Optional[Dict[str, Any]]:
    """The first stage's simple comparison, or None when it is not one.

    Deliberately narrow: a sequence, a group or an indicator operand is not
    described here, because a wrong one-line rule is worse than no rule.
    """
    stages = getattr(document, "stages", None) or []
    if not stages:
        return None
    stage = stages[0]
    # A sequence replaces the stage's own conditions; groups/any/not mean the
    # rule is not a single comparison.
    if getattr(stage, "sequence", None) is not None:
        return None
    conditions = getattr(stage, "conditions", None) or ()
    if len(conditions) != 1:
        return None
    condition = conditions[0]
    left = getattr(condition, "left", None)
    right = getattr(condition, "right", None)
    if str(getattr(left, "kind", "")) != "field" or str(getattr(right, "kind", "")) != "value":
        return None
    if getattr(left, "offset", None) is not None or getattr(right, "params", None):
        return None
    value = getattr(right, "value", None)
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    return {
        "field": str(getattr(left, "name", "") or ""),
        "operator": str(getattr(condition, "op", "") or ""),
        "value": numeric,
        "clock": str(getattr(stage, "clock", "") or ""),
        "timeframe": str(getattr(stage, "timeframe", "") or ""),
    }


def _rule_text(document: Any) -> str:
    """Every rule that can fire (or select a stock), in plain words."""
    fired = {alert.source for alert in document.alerts}
    stages = [
        stage for stage in document.stages
        if stage.type != "feature" and (stage.id in fired or not fired or stage.type == "filter")
    ]
    return "; ".join(text for stage in stages if (text := describe_stage(stage, summary_of(document.watch))))


def _enrich_workflow(
    session: Any, workflow: WorkflowModel, session_factory: Any
) -> Dict[str, Any]:
    """List-row view: lifecycle, definition summary, freshness, warnings.

    Warnings are computed from the STORED document so the list can flag a
    workflow whose rule can never emit (e.g. level-only with a transition
    trigger) without the operator opening it.
    """
    revisions = session.execute(
        select(WorkflowRevision)
        .where(WorkflowRevision.workflow_id == workflow.id)
        .order_by(WorkflowRevision.revision.desc())
    ).scalars().all()
    latest = revisions[0] if revisions else None
    # The revision in force: a paused screener's own status is "paused".
    active = next((r for r in revisions if r.status in IN_FORCE_STATUSES), None)

    summary: Dict[str, Any] = {
        "workflow_id": workflow.id,
        "name": workflow.name,
        "archived": workflow.archived_at is not None,
        "archived_at": _iso(workflow.archived_at),
        "created_at": _iso(workflow.created_at),
        "updated_at": _iso(workflow.updated_at),
        "latest_revision": _revision_summary(latest),
        "active_revision": _revision_summary(active),
        "kind": "screener" if _is_screener(latest) else "alert",
        "instruments": [],
        "instrument_summary": None,
        "has_universe": False,
        "alerts": [],
        "channels": [],
        "warnings": [],
        "subscription_count": 0,
        # Freshness is ALWAYS a populated object, never null: a null here was
        # indistinguishable from "not computed", which is the same failure mode
        # as reporting an unknown state as healthy. The detail endpoint refines
        # this per subscription with tick-level precision.
        "freshness": _empty_freshness(),
    }
    if latest is None:
        return summary

    try:
        document = parse_workflow_dict(latest.document)
    except (WorkflowParseError, ValueError, TypeError):
        summary["warnings"] = [
            {
                "where": "document",
                "code": "unparsable",
                "message": "the stored revision no longer parses; it will not activate",
                "severity": "error",
            }
        ]
        return summary

    keys = [instrument.key() for instrument in document.instruments]
    summary["instruments"] = keys
    summary["session"] = document.session
    summary["has_universe"] = document.universe is not None
    if document.watch is not None:
        summary["watch"] = {
            **document.watch, **summary_of(document.watch), **_last_value(session, active or latest),
        }
    summary["instrument_summary"] = _instrument_summary(keys, document)
    summary["alerts"] = [
        {
            "id": alert.id,
            "source": alert.source,
            "trigger": alert.trigger,
            # Carried so the list can preselect the right notification frequency
            # in its Repeat dialog instead of guessing from the trigger alone.
            "reminder_interval_s": getattr(alert, "reminder_interval_s", None),
        }
        for alert in document.alerts
    ]
    # A compact rule for the list row, so the operator reads "crosses above
    # 125,000" instead of opening every alert. Canonical pieces only: the UI owns
    # the wording, and anything that is not a simple field-vs-constant comparison
    # reports None rather than a half-description.
    summary["rule"] = _rule_summary(document)
    summary["rule_text"] = _rule_text(document)
    if document.screener is not None:
        schedule = document.screener.schedule
        summary["schedule"] = schedule.to_document_dict() if schedule is not None else None
    summary["channels"] = sorted(
        {name for alert in document.alerts for name in (alert.channels or ())}
    )
    try:
        summary["warnings"] = [
            {
                "where": warning.where,
                "code": warning.code,
                "message": warning.message,
                "severity": warning.severity,
            }
            for warning in collect_warnings(document)
        ]
    except Exception:
        summary["warnings"] = []

    return summary


def _last_value(session: Any, revision: WorkflowRevision) -> Dict[str, Any]:
    """The calculated number as the worker last saw it, with its time."""
    from backend.workflows.repository import AlertSubscription, EvaluationCheckpoint

    state = session.execute(
        select(EvaluationCheckpoint.state)
        .join(AlertSubscription, AlertSubscription.id == EvaluationCheckpoint.subscription_id)
        .where(AlertSubscription.revision_id == revision.id)
        .order_by(EvaluationCheckpoint.updated_at.desc())
    ).scalars().first() or {}
    return {"value": state.get("last_value"), "value_at": state.get("last_tick_ts")}


def _empty_freshness() -> Dict[str, Any]:
    return {
        "last_evaluated_at": None,
        "evaluation_age_s": None,
        "subscription_count": 0,
        "stale_subscriptions": 0,
        "stale": None,
        "stale_after_seconds": STALE_AFTER_SECONDS,
    }


def _freshness_for_workflows(
    session: Any, workflow_ids: List[str]
) -> Dict[str, Dict[str, Any]]:
    """Evaluation recency per workflow, in ONE query for the whole page.

    Derived from ``evaluation_checkpoints.updated_at``, which advances on EVERY
    accepted observation (the service persists a checkpoint even for suppressed
    evaluations). So for an LTP subscription it doubles as "when did we last
    receive a usable tick", and for a candle subscription as "when did the last
    bar complete" — which is why one query can answer the list page's question
    without reading per-subscription state.

    A workflow with no subscriptions yet reports ``stale: None`` and a zero
    count, not ``False``: nothing has been evaluated, so "not stale" would be a
    claim about data that does not exist.
    """
    if not workflow_ids:
        return {}
    from backend.workflows.repository import (
        AlertSubscription,
        EvaluationCheckpoint,
        WorkflowRevision,
    )

    rows = session.execute(
        select(
            WorkflowRevision.workflow_id,
            func.count(AlertSubscription.id),
            func.max(EvaluationCheckpoint.updated_at),
        )
        .join(AlertSubscription, AlertSubscription.revision_id == WorkflowRevision.id)
        .outerjoin(
            EvaluationCheckpoint,
            EvaluationCheckpoint.subscription_id == AlertSubscription.id,
        )
        .where(WorkflowRevision.workflow_id.in_(workflow_ids))
        .group_by(WorkflowRevision.workflow_id)
    ).all()

    now = datetime.now(timezone.utc)
    result: Dict[str, Dict[str, Any]] = {}
    for workflow_id, count, latest in rows:
        total = int(count or 0)
        entry = _empty_freshness()
        entry["subscription_count"] = total
        if latest is not None:
            moment = latest if latest.tzinfo else latest.replace(tzinfo=timezone.utc)
            age = max(0.0, (now - moment).total_seconds())
            entry["last_evaluated_at"] = _iso(latest)
            entry["evaluation_age_s"] = round(age, 3)
            if age > STALE_AFTER_SECONDS:
                # Every subscription is at least this old, because `latest` is
                # the newest checkpoint across the workflow.
                entry["stale_subscriptions"] = total
                entry["stale"] = True
            else:
                entry["stale"] = False
        result[str(workflow_id)] = entry
    return result


def _activity_for_workflows(session: Any, workflow_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """When each rule last fired, and when each scan last ran and how it ended."""
    if not workflow_ids:
        return {}
    from backend.workflows.repository import SignalEvent
    from backend.workflows.screener_repository import ScreenerRun

    result: Dict[str, Dict[str, Any]] = {}
    for workflow_id, fired_at in session.execute(
        select(SignalEvent.workflow_id, func.max(SignalEvent.fired_at))
        .where(SignalEvent.workflow_id.in_(workflow_ids))
        .where(SignalEvent.occurrence_key.notlike("correction:%"))
        .where(SignalEvent.occurrence_key.notlike("contract_expired:%"))
        .where(SignalEvent.occurrence_key.notlike("position_closed:%"))
        .group_by(SignalEvent.workflow_id)
    ).all():
        result.setdefault(str(workflow_id), {})["last_fired_at"] = _iso(fired_at)
    latest = (
        select(ScreenerRun.workflow_id, func.max(ScreenerRun.created_at).label("newest"))
        .where(ScreenerRun.workflow_id.in_(workflow_ids))
        .group_by(ScreenerRun.workflow_id)
        .subquery()
    )
    for run in session.execute(
        select(ScreenerRun).join(
            latest,
            (ScreenerRun.workflow_id == latest.c.workflow_id)
            & (ScreenerRun.created_at == latest.c.newest),
        )
    ).scalars():
        result.setdefault(str(run.workflow_id), {})["last_run"] = {
            "run_id": str(run.id),
            "status": run.status,
            "at": _iso(run.completed_at or run.created_at),
            "failure_reason": run.failure_reason,
        }
    return result


def _revision_summary(revision: Optional[WorkflowRevision]) -> Optional[Dict[str, Any]]:
    if revision is None:
        return None
    return {
        "revision_id": revision.id,
        "revision": int(revision.revision),
        "status": revision.status,
        "canonical_hash": revision.canonical_hash,
        "created_at": _iso(revision.created_at),
        "activated_at": _iso(revision.activated_at),
    }


def _is_screener(revision: Optional[WorkflowRevision]) -> bool:
    if revision is None:
        return False
    document = revision.document if isinstance(revision.document, dict) else {}
    return bool(document.get("screener"))


def _instrument_summary(keys: List[str], document: Any) -> str:
    """A short, honest description of what this workflow covers."""
    if document.universe is not None:
        refs = [
            ref.name for ref in list(document.universe.refs or ())
        ]
        base = ", ".join(refs) if refs else "A stock list"
        if keys:
            return f"{base} + {len(keys)} instrument(s)"
        return base
    if document.watch is not None:
        return keys[0].partition(":")[2].partition(" #")[0]
    if not keys:
        return "no instruments"
    if len(keys) <= 3:
        return ", ".join(keys)
    return f"{', '.join(keys[:3])} +{len(keys) - 3} more"


def _lifecycle_states_for_workflows(
    session: Any, workflow_ids: List[str]
) -> Dict[str, str]:
    """Effective lifecycle per workflow, in two queries for the whole page.

    Pausing an alert acts on SUBSCRIPTIONS while the revision stays active, so
    the revision status alone would tell the list "active" for a workflow the
    operator explicitly paused — and the row would then offer the wrong action.
    """
    if not workflow_ids:
        return {}
    from backend.workflows.repository import AlertSubscription

    revisions = session.execute(
        select(WorkflowRevision)
        .where(WorkflowRevision.workflow_id.in_(workflow_ids))
        .where(WorkflowRevision.status.in_(IN_FORCE_STATUSES))
    ).scalars().all()
    states: Dict[str, List[str]] = {}
    for revision_id, state, config in session.execute(
        select(
            AlertSubscription.revision_id,
            AlertSubscription.state,
            AlertSubscription.config,
        ).where(AlertSubscription.revision_id.in_([r.id for r in revisions]))
    ).all():
        # A departed universe member is parked by the sync, not by the operator.
        if not (config or {}).get("universe_departed"):
            states.setdefault(str(revision_id), []).append(str(state))
    return {
        str(revision.workflow_id): _effective_lifecycle(
            revision, states.get(str(revision.id), [])
        )
        for revision in revisions
    }


@router.get("/workflows")
async def list_workflows(
    request: Request,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    include_archived: bool = Query(False),
):
    """Enriched workflow list for the operator UI."""
    _ = request
    with session_factory() as session:
        statement = select(WorkflowModel).where(WorkflowModel.owner_id == scope)
        if not include_archived:
            statement = statement.where(WorkflowModel.archived_at.is_(None))
        workflows = session.execute(
            statement.order_by(WorkflowModel.created_at.desc())
        ).scalars().all()
        rows = [
            _enrich_workflow(session, workflow, session_factory)
            for workflow in workflows
        ]
        freshness = _freshness_for_workflows(
            session, [workflow.id for workflow in workflows]
        )
        lifecycles = _lifecycle_states_for_workflows(
            session, [workflow.id for workflow in workflows]
        )
        activity = _activity_for_workflows(
            session, [workflow.id for workflow in workflows]
        )
        snoozes = {key: snoozed_until(session, key) for key, state in lifecycles.items() if state == "paused"}
    for row in rows:
        row.update(activity.get(row["workflow_id"], {}))
        row["freshness"] = freshness.get(row["workflow_id"], _empty_freshness())
        # Archived and never-activated rows keep their own state; the batch only
        # covers rows that have a revision in force.
        if row.get("archived"):
            row["lifecycle_state"] = "archived"
        elif row.get("active_revision") is None:
            row["lifecycle_state"] = "draft"
        else:
            row["lifecycle_state"] = lifecycles.get(row["workflow_id"], "active")
            row["snoozed_until"] = snoozes.get(row["workflow_id"])
    return {"ok": True, "scope": scope, "workflows": rows}


@router.get("/workflows/{workflow_id}")
async def get_workflow(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    include_yaml: bool = Query(True),
):
    """One workflow with its readable definition and optional YAML."""
    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        payload = _enrich_workflow(session, workflow, session_factory)
        # The detail view answers "is it armed, when was it last evaluated", so it
        # cannot report the empty defaults the list placeholders start from —
        # otherwise an alert with a live subscription reads as never evaluated.
        payload["freshness"] = _freshness_for_workflows(session, [workflow.id]).get(
            workflow.id, _empty_freshness()
        )
        payload["subscription_count"] = payload["freshness"].get("subscription_count", 0)
        active_id = (payload.get("active_revision") or {}).get("revision_id")
        latest_id = (payload.get("latest_revision") or {}).get("revision_id")
        revision = session.get(WorkflowRevision, active_id or latest_id)
        payload["document"] = revision.document if revision is not None else None
        payload["revision_in_force"] = (
            _revision_summary(revision) if revision is not None else None
        )
        # Pause/Resume act on the SUBSCRIPTIONS while the revision stays active,
        # so `active_revision.status` alone told the operator "ACTIVE" for a
        # workflow that was explicitly paused. Report the effective state, and
        # keep the raw revision status alongside it.
        payload["lifecycle_state"] = _lifecycle_state(session, workflow, payload)
        if payload["lifecycle_state"] == "paused":
            payload["snoozed_until"] = snoozed_until(session, workflow_id)
        if include_yaml and revision is not None:
            try:
                document = parse_workflow_dict(revision.document)
                payload["yaml"] = document_to_yaml(document)
            except (WorkflowParseError, ValueError, TypeError) as exc:
                payload["yaml"] = None
                payload["yaml_error"] = f"{type(exc).__name__}: {exc}"
    return {"ok": True, "scope": scope, **payload}


def _owned_revision(
    session: Any, workflow_id: str, scope: str, revision: Optional[int]
) -> tuple:
    workflow = session.get(WorkflowModel, workflow_id)
    if workflow is None or workflow.owner_id != scope:
        raise HTTPException(status_code=404, detail="Workflow not found")
    statement = select(WorkflowRevision).where(
        WorkflowRevision.workflow_id == workflow_id
    )
    if revision is not None:
        statement = statement.where(WorkflowRevision.revision == revision)
    else:
        statement = statement.order_by(WorkflowRevision.revision.desc())
    stored = session.execute(statement.limit(1)).scalar_one_or_none()
    if stored is None:
        raise HTTPException(
            status_code=404, detail=f"Revision {revision} not found" if revision else "No revisions"
        )
    return workflow, stored


# ---------------------------------------------------------------------------
# validation / preview (pure)
# ---------------------------------------------------------------------------


def _document_from_payload(payload: Any):
    if (payload.yaml_text is None) == (payload.document is None):
        raise HTTPException(
            status_code=422,
            detail={
                "ok": False,
                "issues": [
                    issue(
                        "request", "bad_request",
                        "provide exactly one of yaml_text or document",
                    ).model_dump()
                ],
            },
        )
    if payload.yaml_text is not None:
        return parse_workflow_yaml(payload.yaml_text)
    return parse_workflow_dict(payload.document)


@router.post("/workflows/validate")
async def operator_validate(
    request: Request,
    payload: WorkflowValidateRequest,
    scope: str = Depends(require_operator_scope),
):
    """Validate a document; warnings are reported with ``ok: true``.

    Same contract as the worker route, so the structured editor and the SDK see
    one truth — including the advisory level-vs-crossing warning.
    """
    _ = scope
    enforce_same_origin(request)
    try:
        document = _document_from_payload(payload)
    except WorkflowParseError as exc:
        return IssueEnvelope(ok=False, issues=_parse_issues(exc)).model_dump()
    except HTTPException as exc:
        raise exc
    try:
        compile_document(document)
    except WorkflowValidationError as exc:
        return IssueEnvelope(ok=False, issues=_validation_issues(exc)).model_dump()
    return IssueEnvelope(ok=True, issues=_warning_issues(document)).model_dump()


@router.post("/workflows/preview")
async def operator_preview(
    request: Request,
    payload: WorkflowValidateRequest,
    scope: str = Depends(require_operator_scope),
):
    """Pure dry-run. Persists nothing, activates nothing, sends nothing."""
    _ = scope
    enforce_same_origin(request)
    try:
        document = _document_from_payload(payload)
    except WorkflowParseError as exc:
        return PreviewResponse(ok=False, issues=_parse_issues(exc)).model_dump()
    try:
        compile_document(document)
    except WorkflowValidationError as exc:
        return PreviewResponse(
            ok=False,
            issues=_validation_issues(exc),
            instruments=[instrument.key() for instrument in document.instruments],
            stages=[stage.id for stage in document.stages],
            alerts=[alert.id for alert in document.alerts],
        ).model_dump()
    report = _preview_evaluate(document, payload.observations)
    return PreviewResponse(
        ok=True,
        issues=_warning_issues(document),
        instruments=[instrument.key() for instrument in document.instruments],
        stages=[stage.id for stage in document.stages],
        alerts=[alert.id for alert in document.alerts],
        **report,
        note=(
            "preview only: compiled and evaluated in memory over the supplied "
            "samples; nothing is persisted, no notification is sent, and no "
            "evaluation state changes. A preview cannot guarantee a future "
            "market event."
        ),
    ).model_dump()


# ---------------------------------------------------------------------------
# lifecycle
# ---------------------------------------------------------------------------


def _parse_document_or_422(payload: Any):
    """Parse a caller-supplied document, reporting a bad one as 422.

    A document that fails to PARSE (a missing non-empty field, a malformed
    operand) is the caller's mistake, not a server fault. Without this the parse
    error escaped as an unhandled exception, so the editor's save answered
    "Internal Server Error" with no way for the UI to say what was wrong.
    """
    try:
        return _document_from_payload(payload)
    except WorkflowParseError as exc:
        raise HTTPException(
            status_code=422,
            detail={"ok": False, "issues": [item.model_dump() for item in _parse_issues(exc)]},
        ) from exc


@router.post("/workflows")
async def create_workflow(
    request: Request,
    payload: WorkflowCreateRequest,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Create a workflow + first revision for the authorized scope."""
    enforce_same_origin(request)
    document = _parse_document_or_422(payload)
    try:
        compiled = compile_document(document)
    except WorkflowValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "ok": False,
                "issues": [item.model_dump() for item in _validation_issues(exc)],
            },
        ) from exc
    repository = SqlAlchemyWorkflowRepository(session_factory)
    name = str(payload.name or document.name).strip()
    try:
        workflow, revision = repository.create_workflow(
            scope, name, compiled.document.to_document_dict(),
            compiled.canonical_hash,
            idempotency_key=payload.idempotency_key,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "ok": True,
        "workflow_id": workflow.id,
        "name": workflow.name,
        "created": True,
        "revision": int(revision.revision),
        "revision_id": revision.id,
        "revision_status": revision.status,
        "canonical_hash": revision.canonical_hash,
    }


@router.patch("/workflows/{workflow_id}")
async def patch_workflow(
    request: Request,
    workflow_id: str,
    payload: WorkflowPatchRequest,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Add a draft revision under optimistic concurrency (409 on conflict)."""
    enforce_same_origin(request)
    document = _parse_document_or_422(payload)
    try:
        compiled = compile_document(document)
    except WorkflowValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "ok": False,
                "issues": [item.model_dump() for item in _validation_issues(exc)],
            },
        ) from exc
    # A save that changes nothing is not a conflict and not a new revision: the
    # platform's contract is that a no-op keeps the canonical semantics (the
    # worker route has always done this). Without the check the insert hit the
    # (workflow, canonical_hash) unique constraint and the operator saw the
    # "this alert changed while you were editing" banner for their own no-op.
    repository = SqlAlchemyWorkflowRepository(session_factory)
    with session_factory() as session:
        existing = session.execute(
            select(WorkflowRevision)
            .where(WorkflowRevision.workflow_id == workflow_id)
            .where(WorkflowRevision.canonical_hash == compiled.canonical_hash)
            .order_by(WorkflowRevision.revision.desc())
            .limit(1)
        ).scalar_one_or_none()
        if existing is None:
            has_any = session.execute(
                select(WorkflowRevision.id)
                .where(WorkflowRevision.workflow_id == workflow_id)
                .limit(1)
            ).first()
            if has_any is None:
                raise HTTPException(status_code=404, detail="Workflow has no revisions")
        else:
            # Revisions are content-addressed per workflow, so a definition that
            # is already stored is not a new revision and definitely not a
            # conflict: report which revision it is so the operator can activate
            # it. This is what made "save without changing anything" (and going
            # back to a previous definition) look like someone else's edit.
            return {
                "ok": True,
                "workflow_id": workflow_id,
                "changed": False,
                "revision": int(existing.revision),
                "revision_id": existing.id,
                "revision_status": str(existing.status),
                "canonical_hash": str(existing.canonical_hash),
                "note": (
                    "this definition is already stored as revision "
                    f"{int(existing.revision)}; activate it to put it in force"
                ),
            }
    try:
        revision = repository.add_draft_revision(
            workflow_id,
            compiled.document.to_document_dict(),
            compiled.canonical_hash,
            expected_revision=payload.expected_revision,
        )
    except RevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "ok": False,
                "rejection_reason": "REVISION_CONFLICT",
                "message": str(exc),
            },
        ) from exc
    except DomainConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Workflow not found") from None
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "changed": True,
        "revision": int(revision.revision),
        "revision_id": revision.id,
        "revision_status": revision.status,
        "canonical_hash": revision.canonical_hash,
    }


@router.post("/workflows/{workflow_id}/archive")
async def archive_workflow(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Archive the workflow and every one of its revisions, and stop its alerts.

    Events and deliveries are RETAINED so an archived workflow stays inspectable
    (spec E-30).
    """
    enforce_same_origin(request)
    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        revisions_archived = SqlAlchemyWorkflowRepository(
            session_factory
        ).archive_workflow(workflow_id, db=session)
        session.commit()
        archived_at = _iso(workflow.archived_at)
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "archived": True,
        "archived_at": archived_at,
        "revisions_archived": revisions_archived,
    }


@router.post("/workflows/{workflow_id}/pause")
async def pause_workflow(
    request: Request,
    workflow_id: str,
    until: Optional[datetime] = None,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Pause until resumed, or with ``until`` for a while (an alert only)."""
    if until is not None:
        until = until.astimezone(timezone.utc) if until.tzinfo else until.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        if not now < until <= now + timedelta(days=31):
            raise HTTPException(status_code=422, detail="Choose a time within the next month.")
    return _set_state(
        request, workflow_id, scope, session_factory, "paused", until
    )


@router.post("/workflows/{workflow_id}/resume")
async def resume_workflow(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    return _set_state(request, workflow_id, scope, session_factory, "active")


@router.post("/workflows/{workflow_id}/watch-again")
def watch_workflow_again(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Restart a one-time alert that has fired. Its history is kept."""
    enforce_same_origin(request)
    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope or workflow.archived_at is not None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        try:
            restarted = SqlAlchemyWorkflowRepository(session_factory).watch_again(
                workflow_id, db=session
            )
        except DomainConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
    return {"ok": True, "workflow_id": workflow_id, "state": "active", "updated": restarted}


def _set_state(
    request: Request, workflow_id: str, scope: str, session_factory: Any, state: str,
    until: Optional[datetime] = None,
):
    enforce_same_origin(request)
    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        try:
            revision, updated = SqlAlchemyWorkflowRepository(
                session_factory
            ).set_workflow_paused(workflow_id, state == "paused", db=session, until=until)
            if until is not None and _is_screener(revision):
                raise DomainConflict("A scan can be paused, not snoozed.")
        except DomainConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        # Commit expires the instance on a default session, and the session is
        # closed on exit: read the values while it is still attached.
        revision_number = int(revision.revision)
        revision_status = str(revision.status)
        session.commit()
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "revision": revision_number,
        "revision_status": revision_status,
        "state": state,
        "updated": updated,
    }


# ---------------------------------------------------------------------------
# health, events, deliveries
# ---------------------------------------------------------------------------


@router.get("/workflows/{workflow_id}/events")
async def workflow_events(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Paginated signal events (retained for archived workflows too)."""
    from backend.workflows.repository import SignalEvent

    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        total = session.execute(
            select(func.count(SignalEvent.id)).where(
                SignalEvent.workflow_id == workflow_id
            )
        ).scalar_one()
        rows = session.execute(
            select(SignalEvent)
            .where(SignalEvent.workflow_id == workflow_id)
            .order_by(SignalEvent.fired_at.desc())
            .limit(limit)
            .offset(offset)
        ).scalars().all()
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "limit": limit,
        "offset": offset,
        "total": int(total or 0),
        "events": [
            {
                "event_id": row.id,
                "subscription_id": row.subscription_id,
                "occurrence_key": row.occurrence_key,
                "fired_at": _iso(row.fired_at),
                "evidence": dict(row.evidence or {}),
            }
            for row in rows
        ],
    }


@router.get("/workflows/{workflow_id}/deliveries")
async def workflow_deliveries(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: Optional[str] = Query(None),
):
    """Delivery history with per-attempt provider outcomes.

    This is the data that had NO endpoint before Phase 6: 'did my alert actually
    go out, and what did the provider say'. Provider acceptance is distinct from
    confirmed human receipt, and the response says so.
    """
    from backend.notifications.repository import (
        ChannelReference,
        Delivery,
        DeliveryAttempt,
    )
    from backend.workflows.repository import SignalEvent

    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        statement = (
            select(Delivery, SignalEvent, ChannelReference)
            .join(SignalEvent, Delivery.event_id == SignalEvent.id)
            .outerjoin(ChannelReference, Delivery.channel_id == ChannelReference.id)
            .where(SignalEvent.workflow_id == workflow_id)
        )
        if status:
            statement = statement.where(Delivery.status == status)
        rows = session.execute(
            statement.order_by(Delivery.created_at.desc()).limit(limit).offset(offset)
        ).all()
        delivery_ids = [row[0].id for row in rows]
        attempts: Dict[str, List[Any]] = {}
        if delivery_ids:
            attempt_rows = session.execute(
                select(DeliveryAttempt)
                .where(DeliveryAttempt.delivery_id.in_(delivery_ids))
                .order_by(DeliveryAttempt.attempt_no.asc())
            ).scalars().all()
            for attempt in attempt_rows:
                attempts.setdefault(attempt.delivery_id, []).append(attempt)

    return {
        "ok": True,
        "workflow_id": workflow_id,
        "limit": limit,
        "offset": offset,
        "deliveries": [
            {
                "delivery_id": delivery.id,
                "event_id": delivery.event_id,
                "channel_id": delivery.channel_id,
                "channel_name": getattr(channel, "name", None),
                "provider": getattr(channel, "provider", None),
                "status": delivery.status,
                "attempts": int(delivery.attempts or 0),
                "next_attempt_at": _iso(delivery.next_attempt_at),
                "delivered_at": _iso(delivery.delivered_at),
                "last_error": delivery.last_error,
                "created_at": _iso(delivery.created_at),
                "fired_at": _iso(event.fired_at),
                "attempt_log": [
                    {
                        "attempt_no": attempt.attempt_no,
                        "outcome": attempt.outcome,
                        "detail": attempt.detail,
                        # Captured by 20260912_000017; null for history recorded
                        # before it, which is an honest gap rather than a guess.
                        "provider_id": attempt.provider_id,
                        "created_at": _iso(attempt.created_at),
                    }
                    for attempt in attempts.get(delivery.id, [])
                ],
            }
            for delivery, event, channel in rows
        ],
        "note": (
            "A 'delivered' status means the PROVIDER ACCEPTED the message; it is "
            "not confirmation that a human read it. Provider acceptance and "
            "human receipt are different things and are reported separately."
        ),
    }


@router.post("/workflows/{workflow_id}/activate")
async def activate_workflow(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    revision: Optional[int] = Query(None, ge=1),
    keep_state: bool = Query(False),
):
    """Activate a revision (latest by default; an explicit one is the rollback path).

    ``keep_state`` is the edit path: a paused alert stays paused, and saving
    without a change is not an error.

    Re-validates the STORED document first, exactly as the worker route does, so
    an invalid stored revision never activates. Materialization delegates to
    ``EvaluationService.ensure_subscriptions`` — the single catalog-backed path —
    rather than a second copy of the loop.
    """
    from backend.workflows.service import EvaluationService

    enforce_same_origin(request)
    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        statement = select(WorkflowRevision).where(
            WorkflowRevision.workflow_id == workflow_id
        )
        if revision is not None:
            statement = statement.where(WorkflowRevision.revision == revision)
        else:
            statement = statement.order_by(WorkflowRevision.revision.desc())
        target = session.execute(statement.limit(1)).scalar_one_or_none()
        if target is None:
            raise HTTPException(
                status_code=404,
                detail=f"Revision {revision} not found" if revision else "Workflow has no revisions",
            )
        try:
            compile_document(parse_workflow_dict(target.document))
        except (WorkflowParseError, WorkflowValidationError) as exc:
            issues = (
                _parse_issues(exc) if isinstance(exc, WorkflowParseError)
                else _validation_issues(exc)
            )
            raise HTTPException(
                status_code=409,
                detail={"ok": False, "issues": [item.model_dump() for item in issues]},
            ) from exc
        target_id = target.id
        in_force = session.execute(
            select(WorkflowRevision.id)
            .where(WorkflowRevision.workflow_id == workflow_id)
            .where(WorkflowRevision.status.in_(IN_FORCE_STATUSES))
        ).scalars().first() if keep_state else None
        if in_force is not None and workflow.archived_at is None:
            result = {
                "ok": True,
                "workflow_id": workflow_id,
                "revision": int(target.revision),
                "revision_id": target.id,
                "canonical_hash": target.canonical_hash,
                "subscriptions_created": 0,
            }
        else:
            result = None

    if result is not None:
        if in_force != target_id:
            try:
                result["subscriptions_created"] = _replace_in_force(
                    session_factory, workflow_id, target_id, in_force
                )
            except DomainConflict as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return result

    repository = SqlAlchemyWorkflowRepository(session_factory)
    try:
        activated = repository.activate_revision(workflow_id, target_id)
    except DomainConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    created = EvaluationService(repository, session_factory).ensure_subscriptions(
        activated
    )
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "revision": int(activated.revision),
        "revision_id": activated.id,
        "revision_status": activated.status,
        "canonical_hash": activated.canonical_hash,
        "subscriptions_created": created,
        "note": (
            "A fresh activation is silent by design: an alert whose condition is "
            "already true initializes and does not notify unless the alert sets "
            "notify_if_already_true (spec E-9)."
        ),
    }


#: Frequency → (trigger, reminder seconds). Mirrors the editor's plain choices;
#: "reminder" needs an interval because otherwise it means nothing. Only the
#: engine's own ``reminder`` trigger repeats while a condition holds.
FREQUENCY_TRIGGERS = {
    "once": ("once", None),
    "daily": ("once_per_session", None),
    "repeated": ("on_transition", None),
    "reminder": ("reminder", None),
}
DEFAULT_REMINDER_INTERVAL_S = 900


def _replace_in_force(
    session_factory: Any, workflow_id: str, revision_id: str, expected_id: str
) -> int:
    """Put a revision in force WITHOUT changing whether the alert is paused.

    One transaction: a paused alert is never observable as active in between.
    Returns how many subscriptions were created.
    """
    from backend.workflows.service import EvaluationService

    repository = SqlAlchemyWorkflowRepository(session_factory)
    with session_factory() as session:
        paused = pause_held(session, workflow_id, expected_id)
        until = snoozed_until(session, workflow_id)
        activated = repository.activate_revision(workflow_id, revision_id, db=session)
        created = EvaluationService(repository, session_factory).ensure_subscriptions(
            activated, db=session
        )
        session.flush()
        # Returning to a definition that already fired must watch again, not
        # come back finished. Nothing finished, or an end date passed: no change.
        with contextlib.suppress(DomainConflict):
            repository.watch_again(workflow_id, db=session)
        if paused:
            repository.set_workflow_paused(
                workflow_id, True, db=session, until=datetime.fromisoformat(until) if until else None)
        session.commit()
    return created


@router.post("/workflows/{workflow_id}/notification-frequency")
async def set_notification_frequency(
    request: Request,
    workflow_id: str,
    payload: WorkflowFrequencyRequest,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Change when an existing alert notifies, by writing a new revision.

    The operator's complaint that motivated this: "once" was only settable at
    creation, so an alert that fired once went quiet with no way to make it repeat
    without rebuilding it. This applies the change to the STORED document (merging
    onto it, so nothing else is lost), and if the alert is in force the new
    revision replaces it right away. A paused alert stays paused: Resume then
    starts it with the new frequency.
    """
    enforce_same_origin(request)
    frequency = str(payload.frequency or "").strip().lower()
    if frequency not in FREQUENCY_TRIGGERS:
        raise HTTPException(
            status_code=422,
            detail={
                "ok": False,
                "issues": [
                    issue(
                        "frequency",
                        "bad_value",
                        "frequency must be one of " + ", ".join(sorted(FREQUENCY_TRIGGERS)),
                    ).model_dump()
                ],
            },
        )
    interval = payload.reminder_interval_s
    if frequency == "reminder" and (interval is None or int(interval) <= 0):
        interval = DEFAULT_REMINDER_INTERVAL_S
    trigger_value = FREQUENCY_TRIGGERS[frequency][0]

    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        revision = session.execute(
            select(WorkflowRevision)
            .where(WorkflowRevision.workflow_id == workflow_id)
            .order_by(WorkflowRevision.revision.desc())
            .limit(1)
        ).scalar_one_or_none()
        if revision is None:
            raise HTTPException(status_code=409, detail="Workflow has no revisions")
        latest_revision = int(revision.revision)
        stored = dict(revision.document or {})
        active_revision_id = (
            session.execute(
                select(WorkflowRevision.id)
                .where(WorkflowRevision.workflow_id == workflow_id)
                .where(WorkflowRevision.status.in_(IN_FORCE_STATUSES))
            ).scalars().first()
        )

    alerts = stored.get("alerts")
    if not isinstance(alerts, list) or not alerts:
        raise HTTPException(status_code=409, detail="Workflow has no alerts to change")
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        alert["trigger"] = trigger_value
        alert["reminder_interval_s"] = int(interval) if frequency == "reminder" else None

    try:
        compiled = compile_document(parse_workflow_dict(stored))
    except WorkflowParseError as exc:
        raise HTTPException(
            status_code=422,
            detail={"ok": False, "issues": [item.model_dump() for item in _parse_issues(exc)]},
        ) from exc
    except WorkflowValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"ok": False, "issues": [item.model_dump() for item in _validation_issues(exc)]},
        ) from exc

    repository = SqlAlchemyWorkflowRepository(session_factory)
    with session_factory() as session:
        existing_row = session.execute(
            select(WorkflowRevision)
            .where(WorkflowRevision.workflow_id == workflow_id)
            .where(WorkflowRevision.canonical_hash == compiled.canonical_hash)
            .order_by(WorkflowRevision.revision.desc())
            .limit(1)
        ).scalar_one_or_none()
    if existing_row is not None:
        # This exact definition is already stored (asking for the frequency it
        # already has, or returning to one used before). Revisions are
        # content-addressed per workflow, so the honest move is to put that
        # revision in force when the alert is live — not to write a duplicate the
        # unique constraint refuses, and not to call it a conflict.
        reused_activated = False
        reused_error: Optional[str] = None
        if active_revision_id is not None and active_revision_id != existing_row.id:
            try:
                _replace_in_force(session_factory, workflow_id, existing_row.id, active_revision_id)
                reused_activated = True
            except DomainConflict as exc:
                reused_error = str(exc)
        return {
            "ok": True,
            "workflow_id": workflow_id,
            "changed": False,
            "revision": int(existing_row.revision),
            "revision_id": existing_row.id,
            "frequency": frequency,
            "trigger": trigger_value,
            "reminder_interval_s": int(interval) if frequency == "reminder" else None,
            "activated": reused_activated or active_revision_id == existing_row.id,
            "activation_error": reused_error,
            "subscriptions_created": 0,
            "previous_revision": latest_revision,
            "note": (
                "the alert already notifies this way"
                if int(existing_row.revision) == latest_revision
                else f"revision {int(existing_row.revision)} already holds this frequency"
            ),
        }
    expected = payload.expected_revision if payload.expected_revision is not None else latest_revision
    try:
        created_revision = repository.add_draft_revision(
            workflow_id,
            compiled.document.to_document_dict(),
            compiled.canonical_hash,
            expected_revision=expected,
        )
    except RevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "ok": False,
                "rejection_reason": "REVISION_CONFLICT",
                "message": str(exc),
            },
        ) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Workflow not found") from None

    activated = False
    activation_error: Optional[str] = None
    subscriptions_created = 0
    if active_revision_id is not None:
        # The alert is in force, so the change has to take effect now rather
        # than waiting for someone to activate the revision by hand.
        try:
            subscriptions_created = _replace_in_force(
                session_factory, workflow_id, created_revision.id, active_revision_id
            )
            activated = True
        except DomainConflict as exc:
            activation_error = str(exc)

    return {
        "ok": True,
        "workflow_id": workflow_id,
        "changed": True,
        "revision": int(created_revision.revision),
        "revision_id": created_revision.id,
        "frequency": frequency,
        "trigger": trigger_value,
        "reminder_interval_s": int(interval) if frequency == "reminder" else None,
        "activated": activated,
        "activation_error": activation_error,
        "subscriptions_created": subscriptions_created,
        "previous_revision": latest_revision,
    }


#: Row-level state that belongs to a workflow and has no cascade from it. Each is
#: deleted explicitly so a hard delete cannot leave orphans behind, and the order
#: matters (children before parents).
WORKFLOW_OWNED_TABLES = (
    "alert_session_counters",
    "alert_suppression_counters",
    "alert_breadth_state",
    "alert_breadth_triggers",
    "screener_attachment_state",
    "screener_run",
)


@router.delete("/workflows/{workflow_id}")
async def delete_workflow(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    keep_history: bool = Query(
        True,
        description=(
            "Keep the notification audit trail (signal events and delivery attempts) "
            "with its workflow attribution, while removing the definition and its "
            "evaluation state. Pass false to remove the history too."
        ),
    ),
):
    """Remove a workflow and stop it evaluating.

    Archive is the reversible option; this is the one an operator asks for when an
    alert was a mistake or a test. It is a real delete: the definition, its
    revisions, its subscriptions and the counters that belong to it are removed in
    one transaction, so nothing is left scheduled or half-referenced.

    The notification history is a separate question and the default keeps it:
    ``signal_events``/``deliveries`` are the record of what was actually sent, and
    ``signal_events.workflow_id`` keeps it attributable after the definition is
    gone (the subscription reference is detached, since that row no longer exists).
    """
    from sqlalchemy import bindparam, text as sql_text

    enforce_same_origin(request)

    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")

        revision_ids = [
            row[0]
            for row in session.execute(
                select(WorkflowRevision.id).where(WorkflowRevision.workflow_id == workflow_id)
            ).all()
        ]
        subscription_ids: List[str] = []
        if revision_ids:
            # Expanding bind parameters keep this portable (SQLite in tests,
            # PostgreSQL in production) without dialect branching.
            statement = sql_text(
                "SELECT id FROM alert_subscriptions WHERE revision_id IN :revisions"
            ).bindparams(bindparam("revisions", expanding=True))
            subscription_ids = [
                row[0] for row in session.execute(statement, {"revisions": revision_ids}).all()
            ]

        removed: Dict[str, int] = {}
        history = {"events_preserved": 0, "events_deleted": 0, "deliveries_deleted": 0}

        if keep_history:
            if subscription_ids:
                statement = sql_text(
                    "UPDATE signal_events SET subscription_id = NULL "
                    "WHERE subscription_id IN :subscriptions"
                ).bindparams(bindparam("subscriptions", expanding=True))
                result = session.execute(statement, {"subscriptions": subscription_ids})
                history["events_preserved"] = int(result.rowcount or 0)
        else:
            if subscription_ids:
                result = session.execute(
                    sql_text(
                        "DELETE FROM deliveries WHERE event_id IN ("
                        "SELECT id FROM signal_events WHERE workflow_id = :workflow_id)"
                    ),
                    {"workflow_id": workflow_id},
                )
                history["deliveries_deleted"] = int(result.rowcount or 0)
            result = session.execute(
                sql_text("DELETE FROM signal_events WHERE workflow_id = :workflow_id"),
                {"workflow_id": workflow_id},
            )
            history["events_deleted"] = int(result.rowcount or 0)

        if subscription_ids:
            checkpoints = sql_text(
                "DELETE FROM evaluation_checkpoints WHERE subscription_id IN :subscriptions"
            ).bindparams(bindparam("subscriptions", expanding=True))
            result = session.execute(checkpoints, {"subscriptions": subscription_ids})
            removed["evaluation_checkpoints"] = int(result.rowcount or 0)
            subscriptions = sql_text(
                "DELETE FROM alert_subscriptions WHERE id IN :subscriptions"
            ).bindparams(bindparam("subscriptions", expanding=True))
            result = session.execute(subscriptions, {"subscriptions": subscription_ids})
            removed["alert_subscriptions"] = int(result.rowcount or 0)

        for table in WORKFLOW_OWNED_TABLES:
            result = session.execute(
                sql_text(f"DELETE FROM {table} WHERE workflow_id = :workflow_id"),
                {"workflow_id": workflow_id},
            )
            if result.rowcount:
                removed[table] = int(result.rowcount)

        if revision_ids:
            result = session.execute(
                sql_text("DELETE FROM workflow_revisions WHERE workflow_id = :workflow_id"),
                {"workflow_id": workflow_id},
            )
            removed["workflow_revisions"] = int(result.rowcount or 0)

        session.execute(
            sql_text("DELETE FROM workflows WHERE id = :workflow_id"),
            {"workflow_id": workflow_id},
        )
        removed["workflows"] = 1
        session.commit()

    return {
        "ok": True,
        "workflow_id": workflow_id,
        "name": workflow.name,
        "deleted": removed,
        "history": history,
        "note": (
            "The definition and its evaluation state are gone. "
            + (
                "The notification history is kept, attributed to this workflow."
                if keep_history
                else "The notification history was removed as well."
            )
        ),
    }


# ---------------------------------------------------------------------------
# instrument search
# ---------------------------------------------------------------------------


@router.get("/instruments/search")
async def search_instruments(
    request: Request,
    scope: str = Depends(require_operator_scope),
    q: str = Query(..., min_length=1, description="symbol or company-name fragment"),
    exchange: Optional[str] = Query(None),
    segment: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
):
    """Search the instrument catalog by symbol or company name."""
    _ = scope
    from backend.broker_api.instruments.catalog import (
        CatalogUnavailableError,
        InstrumentCatalog,
    )

    try:
        catalog = InstrumentCatalog()
        descriptors = catalog.search(
            q, exchange=exchange, segment=segment, limit=limit
        )
    except CatalogUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"instrument catalog unavailable: {exc}",
        ) from exc
    return {
        "ok": True,
        "query": q,
        "results": [
            {
                "public_key": descriptor.public_key,
                "symbol": descriptor.tradingsymbol,
                "exchange": descriptor.exchange,
                "segment": descriptor.segment,
                "name": descriptor.name,
                "instrument_type": descriptor.instrument_type,
                "expiry": descriptor.expiry.isoformat() if descriptor.expiry else None,
                "strike": descriptor.strike,
                "option_type": descriptor.option_type,
                "underlying": descriptor.underlying,
                "lot_size": descriptor.lot_size,
                "lifecycle_status": descriptor.lifecycle_status,
            }
            for descriptor in descriptors
        ],
        "note": (
            "public_key is the qualified EXCHANGE:SYMBOL identity workflows use; "
            "broker instrument tokens are deliberately not exposed, because the "
            "operator never needs one and they change when the catalog moves."
        ),
    }


# ---------------------------------------------------------------------------
# health
# ---------------------------------------------------------------------------


@router.get("/health")
async def platform_health(
    request: Request,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Worker-runtime health: the part the API cannot derive from the database.

    Reports ``available: false`` with a reason rather than zeros when the
    worker's health file cannot be read, so "nothing is quarantined" is never
    confused with "quarantine state is unknown".
    """
    from backend.api.services.alerts_runtime_health import runtime_health_view

    _ = scope
    return {"ok": True, "runtime": runtime_health_view()}


@router.get("/workflows/{workflow_id}/health")
async def workflow_health(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
):
    """Per-workflow health: durable facts merged with runtime facts.

    The durable half (tick age, stale reason, continuity invalidation,
    last evaluation, delivery counters) comes from the database, so it works
    across the API/worker process split and survives a worker restart. The
    runtime half (quarantine, failure counts) is merged from the worker's
    published health when reachable and otherwise reported as unknown.

    Lifecycle and data-freshness are reported as SEPARATE fields on purpose: a
    workflow can be ``active`` (lifecycle) while ``stale`` (no fresh data), and
    collapsing them into one status is how a stale alert gets mistaken for a
    working one.
    """
    from backend.api.services.alerts_runtime_health import (
        derive_subscription_freshness,
        runtime_health_view,
    )
    from backend.workflows.advanced_repository import suppression_summary
    from backend.workflows.repository import AlertSubscription, EvaluationCheckpoint

    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        active = session.execute(
            select(WorkflowRevision)
            .where(
                WorkflowRevision.workflow_id == workflow_id,
                WorkflowRevision.status == "active",
            )
            .order_by(WorkflowRevision.activated_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        subscriptions = []
        if active is not None:
            subscriptions = list(
                session.execute(
                    select(AlertSubscription)
                    .where(AlertSubscription.revision_id == active.id)
                    .order_by(AlertSubscription.created_at.asc(), AlertSubscription.id.asc())
                ).scalars().all()
            )

        all_ids = _workflow_subscription_ids(session, workflow_id)
        last_evaluated: Dict[str, Any] = {}
        states: Dict[str, Any] = {}
        if all_ids:
            # Newest checkpoint per subscription. This cannot be an aggregate:
            # ``state`` is JSONB and PostgreSQL has no max(jsonb), so the
            # previous ``func.max(state)`` passed on SQLite and 500'd here for
            # every workflow that has subscriptions.
            for subscription_id, updated, state in session.execute(
                select(
                    EvaluationCheckpoint.subscription_id,
                    EvaluationCheckpoint.updated_at,
                    EvaluationCheckpoint.state,
                )
                .where(EvaluationCheckpoint.subscription_id.in_(all_ids))
                .order_by(
                    EvaluationCheckpoint.subscription_id.asc(),
                    EvaluationCheckpoint.updated_at.desc(),
                )
            ).all():
                key = str(subscription_id)
                if key in last_evaluated:
                    continue
                last_evaluated[key] = updated
                states[key] = state

        document = None
        if active is not None:
            try:
                document = parse_workflow_dict(active.document)
            except (WorkflowParseError, ValueError, TypeError):
                document = None
        clock_by_stage = (
            {stage.id: stage.clock for stage in document.stages} if document else {}
        )
        alert_stage = (
            {alert.id: alert.source for alert in document.alerts} if document else {}
        )
        # Durable, per-workflow suppression counts. Unlike the runtime-only
        # counters these are PERSISTED in the same transaction that skipped the
        # event, so they survive a worker restart and need no health-file mount —
        # the API reads them from the database directly.
        suppressions = suppression_summary(session, workflow_id=workflow_id)

    now = datetime.now(timezone.utc)
    runtime = runtime_health_view()
    quarantined = runtime.get("quarantined") or {}
    failures = runtime.get("subscription_failures") or {}

    rows = []
    for sub in subscriptions:
        freshness = derive_subscription_freshness(
            state=states.get(sub.id),
            clock=clock_by_stage.get(alert_stage.get(sub.alert_id, "")),
            now=now,
            stale_after_s=STALE_AFTER_SECONDS,
        )
        evaluated_at = last_evaluated.get(sub.id)
        evaluated_age = None
        if evaluated_at is not None:
            moment = evaluated_at if evaluated_at.tzinfo else evaluated_at.replace(tzinfo=timezone.utc)
            evaluated_age = round(max(0.0, (now - moment).total_seconds()), 3)
        rows.append(
            {
                "subscription_id": sub.id,
                "alert_id": sub.alert_id,
                "instrument_key": sub.instrument_key,
                "state": str(sub.state),
                "last_evaluated_at": _iso(evaluated_at),
                "evaluation_age_s": evaluated_age,
                **freshness,
                "quarantined_until": quarantined.get(sub.id),
                "failures": (failures.get(sub.id) or {}).get("failures", 0),
                "last_error": (failures.get(sub.id) or {}).get("last_error"),
                "last_failure_at": (failures.get(sub.id) or {}).get("last_failure_at"),
            }
        )

    return {
        "ok": True,
        "workflow_id": workflow_id,
        "lifecycle": {
            "active": workflow.archived_at is None and active is not None,
            "archived": workflow.archived_at is not None,
            "archived_at": _iso(workflow.archived_at),
            "active_revision": _revision_summary(active),
        },
        "subscriptions": rows,
        "runtime": runtime,
        "suppressions": suppressions,
        "note": (
            "'suppressions' are DURABLE per-reason counts (for example "
            "'session_cap'), persisted when the notification was skipped, so "
            "they are available without the worker health file; the counters "
            "inside 'runtime' are in-memory worker facts and are UNKNOWN — not "
            "zero — when that file is unreadable. "
            "'lifecycle.active' is whether this workflow is switched on; the "
            "per-subscription 'stale'/'stale_reason' fields are whether fresh "
            "data is arriving. They are different questions — an active "
            "workflow can be receiving nothing, and the tick age is derived "
            "from a stored receipt timestamp so it grows without any tick."
        ),
    }


def _workflow_subscription_ids(session: Any, workflow_id: str) -> List[str]:
    from backend.workflows.repository import AlertSubscription

    return list(
        session.execute(
            select(AlertSubscription.id)
            .join(WorkflowRevision, AlertSubscription.revision_id == WorkflowRevision.id)
            .where(WorkflowRevision.workflow_id == workflow_id)
        ).scalars().all()
    )


# ---------------------------------------------------------------------------
# worker tokens (scope-aligned)
# ---------------------------------------------------------------------------

#: The alerts-platform actions a token minted from this surface may carry.
#: Deliberately excludes every execution action (`intents:submit`,
#: `risk:update`, `runs:*`, `gtt:*`): the alerts feature must not become a way
#: to obtain an order-placing credential, and a preset that could would be a
#: privilege escalation dressed as a convenience.
ALERTS_TOKEN_ACTIONS = frozenset(
    {
        "workflows:read",
        "workflows:write",
        "workflows:activate",
        "notifications:test",
        "signals:read",
        "signals:admin",
    }
)

#: Presets mirroring §7's least-privilege list. The server owns this mapping so
#: the UI cannot invent a broader preset than the backend will honour.
TOKEN_PRESETS: Dict[str, List[str]] = {
    "alerts_authoring": ["workflows:read", "workflows:write", "workflows:activate"],
    "alerts_read_only": ["workflows:read"],
    "notifications": ["workflows:read", "notifications:test"],
    "external_producers": ["signals:read", "signals:admin"],
}

#: Modes a token minted here may carry. `live` is excluded because alerts never
#: place orders, so an alerts token has no reason to be live-capable — and
#: excluding it means a leaked alerts credential cannot reach a broker account.
ALERTS_TOKEN_MODES = ("paper", "dry_run")


@router.get("/tokens/presets")
async def token_presets(
    request: Request,
    scope: str = Depends(require_operator_scope),
):
    """The presets and their exact action sets, from the server.

    Returned by the API rather than duplicated in the client so a preset can
    never drift from what the backend will actually grant.
    """
    from backend.api.services.alerts_operator import default_scope
    from backend.app.auth import require_app_user

    _ = scope
    user = require_app_user(request)
    return {
        "ok": True,
        "presets": [
            {
                "id": preset_id,
                "actions": actions,
                "description": _PRESET_DESCRIPTIONS.get(preset_id, ""),
            }
            for preset_id, actions in TOKEN_PRESETS.items()
        ],
        "all_actions": sorted(ALERTS_TOKEN_ACTIONS),
        "modes": list(ALERTS_TOKEN_MODES),
        "account_scope": default_scope(user),
        "note": (
            "the account scope is fixed server-side to the authorized scope and "
            "is not accepted from the client; a token's scope IS the alerts "
            "owner_id, so a token minted for another scope would read a "
            "different owner's alerts. No execution action is offered here."
        ),
    }


_PRESET_DESCRIPTIONS = {
    "alerts_authoring": "create, edit and switch alerts on or off",
    "alerts_read_only": "read alerts, events and delivery history",
    "notifications": "read alerts and send a channel test message",
    "external_producers": "register producers and issue their credentials",
}


@router.get("/tokens")
async def list_operator_tokens(
    request: Request,
    scope: str = Depends(require_operator_scope),
):
    """Worker tokens with their scope, and whether it matches this operator's."""
    from backend.api.services.alerts_operator import allowed_scopes
    from backend.app.auth import require_app_user
    from backend.api.routers.worker_shared import _repo

    _ = scope
    user = require_app_user(request)
    tokens = await _repo(request).list_tokens()
    authorized = set(allowed_scopes(user))
    return {
        "ok": True,
        "tokens": [
            {
                "token_id": token.get("token_id"),
                "label": token.get("name"),
                "account_scope": token.get("account_scope"),
                "allowed_actions": list(token.get("allowed_actions") or []),
                "allowed_modes": list(token.get("allowed_modes") or []),
                "status": token.get("status"),
                "created_at": token.get("created_at"),
                "last_used_at": token.get("last_used_at"),
                "expires_at": token.get("expires_at"),
                # Surfaced as a warning rather than hidden: a token pointing at
                # another scope silently sees an empty alerts view, which reads
                # as "nothing is configured" instead of "wrong scope".
                "scope_matches_operator": token.get("account_scope") in authorized,
            }
            for token in tokens
        ],
        "authorized_scopes": sorted(authorized),
    }


@router.post("/tokens")
async def create_operator_token(
    request: Request,
    payload: Dict[str, Any],
    scope: str = Depends(require_operator_scope),
):
    """Mint a worker token for the AUTHORIZED scope. One-time reveal.

    ``account_scope`` is taken from the authorization result, never the body: a
    body-supplied scope is ignored outright rather than validated, so there is
    no path on which a client value reaches the token row.
    """
    from backend.api.routers.worker_shared import _repo
    from backend.api.schemas.worker import WorkerTokenCreateRequest

    enforce_same_origin(request)

    preset = payload.get("preset")
    if preset is not None:
        if preset not in TOKEN_PRESETS:
            raise HTTPException(
                status_code=422,
                detail=f"unknown preset {preset!r}; known: {', '.join(sorted(TOKEN_PRESETS))}",
            )
        actions = list(TOKEN_PRESETS[preset])
    else:
        actions = list(payload.get("allowed_actions") or [])
        if not actions:
            raise HTTPException(
                status_code=422,
                detail="provide either a 'preset' or an explicit 'allowed_actions' list",
            )
    unsupported = sorted(set(actions) - ALERTS_TOKEN_ACTIONS)
    if unsupported:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "unsupported_actions",
                "unsupported": unsupported,
                "message": (
                    "this surface mints alerts tokens only; execution actions "
                    "are not offered here"
                ),
            },
        )

    modes = [str(mode).strip().lower() for mode in (payload.get("allowed_modes") or ["paper"])]
    unsupported_modes = sorted(set(modes) - set(ALERTS_TOKEN_MODES))
    if unsupported_modes:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "unsupported_modes",
                "unsupported": unsupported_modes,
                "message": (
                    "alerts tokens may only carry paper or dry_run: alerts never "
                    "place orders, so a live-capable alerts token would be "
                    "capability the feature does not need"
                ),
            },
        )

    label = str(payload.get("label") or "").strip()
    if not label:
        raise HTTPException(status_code=422, detail="a label is required so the token is identifiable later")

    create_payload = WorkerTokenCreateRequest(
        name=label,
        account_scope=scope,
        allowed_actions=sorted(set(actions)),
        allowed_modes=modes,
    )
    raw_token = f"kwa_{secrets.token_urlsafe(32)}"
    token_id = f"worker_{uuid.uuid4().hex[:16]}"
    record = await _repo(request).create_token(
        create_payload, raw_token=raw_token, token_id=token_id
    )
    return {
        "ok": True,
        "token": raw_token,
        "token_id": record.get("token_id"),
        "account_scope": record.get("account_scope"),
        "allowed_actions": list(record.get("allowed_actions") or []),
        "allowed_modes": list(record.get("allowed_modes") or []),
        "reveal_once": True,
        "note": (
            "this is the only time the token value is returned; it is not "
            "stored in readable form and cannot be shown again. Its scope is "
            "the authorized alerts scope, so it sees exactly the workflows this "
            "operator sees."
        ),
    }


@router.post("/tokens/{token_id}/revoke")
async def revoke_operator_token(
    request: Request,
    token_id: str,
    scope: str = Depends(require_operator_scope),
):
    from backend.api.routers.worker_shared import _repo

    enforce_same_origin(request)
    record = await _repo(request).revoke_token(token_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Worker token not found")
    return {"ok": True, "token": record}


# ---------------------------------------------------------------------------
# yaml (revision addressed)
# ---------------------------------------------------------------------------


@router.get("/workflows/{workflow_id}/revisions")
async def list_workflow_revisions(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    limit: int = Query(50, ge=1, le=500),
):
    """Revision history, newest first — what a rollback can roll back TO.

    ``POST /activate?revision=N`` accepts a revision number, but until this
    route existed nothing told the operator WHICH revisions existed: the detail
    payload carries only the latest and the active one, so a rollback would have
    meant guessing a number. Read-only and owner-scoped, like every other route
    here.
    """
    _ = request
    with session_factory() as session:
        workflow = session.get(WorkflowModel, workflow_id)
        if workflow is None or workflow.owner_id != scope:
            raise HTTPException(status_code=404, detail="Workflow not found")
        revisions = session.execute(
            select(WorkflowRevision)
            .where(WorkflowRevision.workflow_id == workflow_id)
            .order_by(WorkflowRevision.revision.desc())
            .limit(limit)
        ).scalars().all()
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "limit": limit,
        "revisions": [_revision_summary(revision) for revision in revisions],
    }


@router.get("/workflows/{workflow_id}/yaml")
async def workflow_yaml(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    revision: Optional[int] = Query(None, ge=1),
):
    """The readable YAML for one revision (latest when unspecified).

    ``revision`` addresses history explicitly, which is what a rollback or a
    diff view needs — the detail route can only render the definition in force.
    """
    with session_factory() as session:
        _workflow, stored = _owned_revision(session, workflow_id, scope, revision)
        document = parse_workflow_dict(stored.document)
        return {
            "ok": True,
            "workflow_id": workflow_id,
            "revision": int(stored.revision),
            "revision_id": stored.id,
            "revision_status": stored.status,
            "canonical_hash": stored.canonical_hash,
            "yaml": document_to_yaml(document),
            "round_trip": (
                "this YAML parses back to the same canonical hash shown above; "
                "the structured editor, the canvas and this text are views of "
                "one definition"
            ),
        }


# ---------------------------------------------------------------------------
# canvas layout
# ---------------------------------------------------------------------------


def _layout_repo(request: Request, session_factory: Any = Depends(_alerts_db)):
    """Injectable so tests can swap it, mirroring the other repositories."""
    repository = getattr(request.app.state, "canvas_layout_repository", None)
    if repository is not None:
        return repository
    from backend.workflows.canvas_layout import CanvasLayoutRepository

    return CanvasLayoutRepository(session_factory)


def _owned_workflow_or_404(session: Any, workflow_id: str, scope: str) -> Any:
    workflow = session.get(WorkflowModel, workflow_id)
    if workflow is None or workflow.owner_id != scope:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return workflow


@router.get("/workflows/{workflow_id}/layout")
async def get_canvas_layout(
    request: Request,
    workflow_id: str,
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    repo: Any = Depends(_layout_repo),
):
    """Saved canvas positions for this workflow, plus the node-id contract.

    Positions are returned independent of the document, and the contract is
    included so the canvas never has to hard-code the namespace rules — the
    server that validates writes is the same one that documents them.
    """
    with session_factory() as session:
        _owned_workflow_or_404(session, workflow_id, scope)
    entries = repo.list_layout(scope, workflow_id)
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "nodes": [
            {
                "node_id": entry.node_id,
                "x": entry.x,
                "y": entry.y,
                "collapsed": entry.collapsed,
                "updated_at": entry.updated_at,
            }
            for entry in entries
        ],
        "contract": _layout_contract(),
    }


def _layout_contract() -> Dict[str, Any]:
    from backend.workflows.canvas_layout import (
        CANVAS_NAMESPACES,
        MAX_ABS_COORDINATE,
        MAX_NODE_ID_LENGTH,
    )

    return {
        "namespaces": list(CANVAS_NAMESPACES),
        "node_id_format": "<namespace>:<id>",
        "max_abs_coordinate": MAX_ABS_COORDINATE,
        "max_node_id_length": MAX_NODE_ID_LENGTH,
        "note": (
            "Layout is stored separately from the definition and can never "
            "change a canonical hash: saving positions creates no revision. "
            "Node ids are namespaced because stage ids, alert ids and channel "
            "names are separate id spaces that can legally collide, so a bare "
            "id would let two different nodes share one saved position."
        ),
    }


@router.put("/workflows/{workflow_id}/layout")
async def put_canvas_layout(
    request: Request,
    workflow_id: str,
    payload: Dict[str, Any],
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    repo: Any = Depends(_layout_repo),
):
    """Merge node positions. Cosmetic: no revision, no hash change.

    Deliberately NOT a PATCH on the workflow document. A layout-only change must
    not create a draft revision, so it does not participate in
    ``expected_revision`` conflict handling at all — two operators moving nodes
    is not a definition conflict.
    """
    from backend.workflows.canvas_layout import CanvasNodeIdError

    enforce_same_origin(request)
    with session_factory() as session:
        _owned_workflow_or_404(session, workflow_id, scope)

    raw_nodes = payload.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise HTTPException(
            status_code=422,
            detail={
                "ok": False,
                "error": "no_nodes",
                "message": "provide a non-empty 'nodes' list of {node_id, x, y[, collapsed]}",
            },
        )
    try:
        entries = repo.upsert_layout(scope, workflow_id, raw_nodes)
    except CanvasNodeIdError as exc:
        raise HTTPException(
            status_code=422,
            detail={"ok": False, "error": "invalid_node", "message": str(exc)},
        ) from exc
    return {
        "ok": True,
        "workflow_id": workflow_id,
        "saved": len(raw_nodes),
        "nodes": [
            {
                "node_id": entry.node_id,
                "x": entry.x,
                "y": entry.y,
                "collapsed": entry.collapsed,
                "updated_at": entry.updated_at,
            }
            for entry in entries
        ],
        "note": (
            "positions saved; the workflow definition was not modified, so no "
            "revision was created and the canonical hash is unchanged"
        ),
    }


@router.post("/workflows/{workflow_id}/layout/delete")
async def delete_canvas_layout(
    request: Request,
    workflow_id: str,
    payload: Dict[str, Any],
    scope: str = Depends(require_operator_scope),
    session_factory: Any = Depends(_alerts_db),
    repo: Any = Depends(_layout_repo),
):
    """Forget positions for nodes that left the document (explicit delete).

    POST rather than DELETE-with-body so the operation is a JSON mutation like
    every other one here and goes through the same origin assertion.
    """
    from backend.workflows.canvas_layout import CanvasNodeIdError

    enforce_same_origin(request)
    with session_factory() as session:
        _owned_workflow_or_404(session, workflow_id, scope)
    node_ids = payload.get("node_ids")
    if not isinstance(node_ids, list) or not node_ids:
        raise HTTPException(
            status_code=422,
            detail={"ok": False, "error": "no_nodes", "message": "provide 'node_ids'"},
        )
    try:
        removed = repo.delete_layout(scope, workflow_id, node_ids)
    except CanvasNodeIdError as exc:
        raise HTTPException(
            status_code=422,
            detail={"ok": False, "error": "invalid_node", "message": str(exc)},
        ) from exc
    return {"ok": True, "workflow_id": workflow_id, "removed": removed}


# ---------------------------------------------------------------------------
# notification channels
# ---------------------------------------------------------------------------


def _notification_repo_dep(request: Request, session_factory: Any = Depends(_alerts_db)):
    from backend.notifications.repository import SqlAlchemyNotificationRepository

    repository = getattr(request.app.state, "notification_repository", None)
    if repository is not None:
        return repository
    return SqlAlchemyNotificationRepository(session_factory)


@router.get("/channels")
async def list_channels(
    request: Request,
    scope: str = Depends(require_operator_scope),
    notification_repo: Any = Depends(_notification_repo_dep),
):
    _ = request
    channels = notification_repo.list_channels(scope)
    return {
        "ok": True,
        "channels": [serialize_channel(channel).model_dump() for channel in channels],
        "note": (
            "secret_env names a server-side environment variable resolved at send "
            "time; the secret VALUE is never stored in or returned by this API."
        ),
    }


@router.post("/channels")
async def upsert_channel(
    request: Request,
    payload: ChannelCreateRequest,
    scope: str = Depends(require_operator_scope),
    notification_repo: Any = Depends(_notification_repo_dep),
):
    enforce_same_origin(request)
    name = str(payload.name or "").strip()
    provider = str(payload.provider or "").strip().lower()
    if not name:
        raise HTTPException(status_code=422, detail="channel name is required")
    if provider not in ("telegram", "ntfy"):
        raise HTTPException(
            status_code=422,
            detail=f"unsupported provider {provider!r}; supported: telegram, ntfy",
        )
    channel = notification_repo.upsert_channel(
        scope,
        name=name,
        provider=provider,
        destination=dict(payload.destination or {}),
        secret_env=payload.secret_env,
        enabled=bool(payload.enabled),
    )
    return {"ok": True, "channel": serialize_channel(channel).model_dump()}


class ChannelPreferences(BaseModel):
    quiet_from: Optional[str] = None
    quiet_to: Optional[str] = None
    daily_at: Optional[str] = None
    strategy: Optional[str] = None


@router.put("/channels/{channel_id}/preferences")
def set_channel_preferences(
    request: Request,
    channel_id: str,
    payload: ChannelPreferences,
    scope: str = Depends(require_operator_scope),
    notification_repo: Any = Depends(_notification_repo_dep),
):
    """Quiet hours, one daily message, and strategy news for one destination."""
    from backend.notifications.preferences import clean

    enforce_same_origin(request)
    try:
        preferences = clean(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    channel = notification_repo.set_preferences(scope, channel_id, preferences)
    if channel is None:
        raise HTTPException(status_code=404, detail="Channel not found")
    return {"ok": True, "channel": serialize_channel(channel).model_dump()}


@router.post("/channels/{channel_id}/test")
async def test_channel(
    request: Request,
    channel_id: str,
    scope: str = Depends(require_operator_scope),
    notification_repo: Any = Depends(_notification_repo_dep),
):
    """Send a REAL test message — an explicit, deliberate operator action.

    Never called from any read path or automatically: this exists so an operator
    can confirm a destination works, and it is the only route here that contacts
    a provider.
    """
    import os

    from backend.notifications.adapters import get_adapter

    enforce_same_origin(request)
    channel = notification_repo.get_channel(channel_id)
    if channel is None or str(getattr(channel, "owner_id", "")) != scope:
        raise HTTPException(status_code=404, detail="Channel not found")
    destination, secret_env = build_test_destination(channel)
    if secret_env and os.environ.get(secret_env) is None:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "missing_env_secret",
                "secret_env": secret_env,
                "message": (
                    f"environment variable {secret_env} is not set on the server, "
                    "so this channel cannot send"
                ),
            },
        )
    adapter = get_adapter(channel.provider)
    body = None
    try:
        raw = await request.json()
        if isinstance(raw, dict):
            body = raw.get("message")
    except Exception:
        body = None
    outcome = await adapter.send(
        destination,
        f"[Test] {channel.name}",
        body or f"[Test] channel '{channel.name}' is wired up correctly.",
    )
    return {
        "ok": True,
        "status": getattr(outcome, "status", "unknown"),
        "provider_id": getattr(outcome, "provider_id", None),
        "detail": getattr(outcome, "detail", ""),
    }
