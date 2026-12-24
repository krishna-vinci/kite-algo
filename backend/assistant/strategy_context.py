"""One exact setup, mode, version and run explained from platform records. Read-only.

Only saved duty preferences are ever written here. They carry no trading authority.
Private rows stay local: nothing in this module calls a model or a provider.
"""

from datetime import datetime, time, timedelta
import json
import logging
from math import isfinite
import re
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

from backend.market.market_hours import IST
from backend.platform.reason_text import reason_text
from backend.strategies.redaction import redact_text

log = logging.getLogger(__name__)
GRACE = timedelta(minutes=15)
CLAIM_GRACE = timedelta(minutes=5)
MINUTE = timedelta(minutes=1)
SAMPLE = 500
_ACTIVE = ("queued", "starting", "running", "fencing", "recovery_required")
_SECRET = re.compile(
    r"secret|(?<!instrument)(?<!instrument_)token|passw|credential|api_?key", re.I
)
_ORDER_ISSUES = ("refused", "partial_fill", "fill_failed", "fill_unknown", "fill_pending")

_BOUND = """
    LEFT JOIN strategy_run_bindings b ON b.strategy_run_id=j.run_id
      AND b.strategy_id=j.strategy_id AND b.owner_id=j.owner_id
      AND b.account_id=j.account_scope AND b.execution_environment=j.execution_mode
"""
_JOB_SCOPE = """
    j.owner_id=:owner AND j.strategy_id=:sid AND j.account_scope=:account
    AND j.execution_mode=:mode
    AND (CAST(:version AS text) IS NULL OR j.version_id=:version)
"""
# Rebuild, fill and position triggers only update state. They are not holds.
_DECISION_SCOPE = """
    d.owner_id=:owner AND d.strategy_id=:sid AND d.account_id=:account
    AND d.execution_environment=:mode AND NOT starts_with(d.trigger_key, 'rebuild:')
    AND (d.status<>'noop' OR coalesce(
        coalesce(d.snapshot->'input', d.snapshot)->>'kind', '') NOT IN ('fill','position'))
"""


def read_only(db):
    # One consistent snapshot. PostgreSQL itself refuses a write in this request.
    db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    db.execute(text("SET LOCAL statement_timeout='8s'"))


def setup(db, owner, strategy_id):
    # Imported here so loading the assistant never loads the API package first.
    from backend.api.services.hosted_strategy_authz import authorize_account_scope

    row = db.execute(
        text("""
        SELECT h.id, s.name, s.idea_id, h.default_account_scope AS account
        FROM hosted_strategies h JOIN strategies s ON s.id=h.id
          AND s.owner_id=h.owner_id AND s.account_scope=h.default_account_scope
        WHERE h.id=:sid AND h.owner_id=:owner
    """),
        dict(sid=strategy_id, owner=owner),
    ).first()
    if row is None:
        raise HTTPException(404, "Strategy not found")
    authorize_account_scope(row.account)
    return row


def _version(db, strategy_id, version_id):
    number = db.scalar(
        text(
            "SELECT version FROM hosted_strategy_versions WHERE id=:id AND strategy_id=:sid"
        ),
        dict(id=version_id, sid=strategy_id),
    )
    if number is None:
        raise HTTPException(404, "Version not found")
    return number


def _job(db, scope, job_id=None):
    row = db.execute(
        text(f"""
        SELECT j.*, v.version, v.source_sha256, v.risk_policy, b.strategy_run_id AS bound_run
        FROM strategy_jobs j
        JOIN hosted_strategy_versions v ON v.id=j.version_id AND v.strategy_id=j.strategy_id
        {_BOUND}
        WHERE {_JOB_SCOPE} AND (CAST(:job AS text) IS NULL OR j.id=:job)
        ORDER BY j.created_at DESC, j.id DESC LIMIT 1
    """),
        dict(scope, job=job_id),
    ).first()
    if row is None and job_id is not None:
        raise HTTPException(404, "Run not found for this strategy, mode and version")
    return row


def _decisions(db, scope, jobs, limit, *, start=None, end=None, evaluation=None):
    """Newest decisions, plus the newest that were not holds, for exactly these jobs."""
    if not jobs:
        return []
    return db.execute(
        text(f"""
        WITH jobs AS MATERIALIZED (
            SELECT j.id, j.version_id, b.strategy_run_id AS run_id
            FROM strategy_jobs j {_BOUND}
            WHERE {_JOB_SCOPE} AND j.id=ANY(CAST(:jobs AS text[]))
              AND b.strategy_run_id IS NOT NULL
        ), session AS NOT MATERIALIZED (
            SELECT d.evaluation_id, d.trigger_key, d.job_id, d.status, d.decision_time AS at,
                   d.committed_at AS decided_at, d.proposal->>'target_kind' AS target_kind, d.revision
            FROM hosted_session_decisions d
            JOIN jobs j ON j.id=d.job_id AND j.run_id=d.run_id AND j.version_id=d.version_id
            WHERE {_DECISION_SCOPE}
              AND (CAST(:start AS timestamptz) IS NULL OR d.decision_time>=:start)
              AND (CAST(:end AS timestamptz) IS NULL OR d.decision_time<:end)
              AND (CAST(:evaluation AS text) IS NULL OR d.evaluation_id=:evaluation)
        ), picked AS (
            (SELECT * FROM session ORDER BY revision DESC LIMIT :limit)
            UNION
            (SELECT * FROM session WHERE status<>'noop' ORDER BY revision DESC LIMIT :limit)
            UNION
            (SELECT p.evaluation_id, CAST(NULL AS text), j.id, 'plan', p.created_at,
                    p.created_at, p.target_kind, CAST(NULL AS bigint)
             FROM strategy_plans p JOIN jobs j ON j.run_id=p.strategy_run_id
               AND (p.job_id IS NULL OR p.job_id=j.id)
             WHERE p.strategy_id=:sid AND p.account_id=:account
               AND (CAST(:start AS timestamptz) IS NULL OR p.created_at>=:start)
               AND (CAST(:end AS timestamptz) IS NULL OR p.created_at<:end)
               AND (CAST(:evaluation AS text) IS NULL OR p.evaluation_id=:evaluation)
               AND NOT EXISTS (SELECT 1 FROM hosted_session_decisions x
                   WHERE x.strategy_id=p.strategy_id AND x.evaluation_id=p.evaluation_id)
             ORDER BY p.created_at DESC LIMIT :limit)
        )
        SELECT k.*, CAST(p.plan_id AS text) AS plan_id, p.proposal_status, n.reason_code,
               r.status AS request_status, r.refusal_code, r.decision_at AS request_decided_at
        FROM picked k JOIN jobs j ON j.id=k.job_id
        LEFT JOIN strategy_plans p ON p.strategy_id=:sid AND p.evaluation_id=k.evaluation_id
          AND p.account_id=:account AND p.strategy_run_id=j.run_id
          AND (p.job_id IS NULL OR p.job_id=j.id)
        LEFT JOIN LATERAL (
            SELECT reason_code FROM strategy_proposal_journal
            WHERE p.proposal_status='refused' AND strategy_id=:sid
              AND proposal_id=p.proposal_id AND event='validation_refused'
            ORDER BY created_at DESC LIMIT 1
        ) n ON true
        LEFT JOIN LATERAL (
            SELECT status, refusal_code, decision_at FROM hosted_execution_requests
            WHERE plan_id=p.plan_id AND owner_id=:owner AND strategy_id=:sid
              AND account_id=:account AND execution_environment=:mode
              AND strategy_run_id=j.run_id AND (job_id IS NULL OR job_id=j.id)
            ORDER BY created_at DESC LIMIT 1
        ) r ON true
        ORDER BY k.at DESC, k.evaluation_id DESC
    """),
        dict(
            scope, jobs=jobs, limit=limit, start=start, end=end, evaluation=evaluation
        ),
    ).all()


_REQUESTS = {
    None: "No execution request is recorded.",
    "requested": "It is waiting to be processed.",
    "awaiting_approval": "It is waiting for your approval.",
    "queued": "It is queued.",
    "dispatching": "It is being sent.",
    "executed": "It was sent for execution. Check the fills.",
    "dispatch_unresolved": "The app cannot confirm whether its orders were sent.",
}


def _decision(row):
    code = None
    if row.status == "claimed":
        outcome = "undecided"
        why = "The strategy started this decision but has not recorded an answer."
    elif row.status == "noop":
        outcome, why = "hold", "The strategy ran and chose no change."
    elif row.proposal_status == "refused":
        outcome, code = "refused", row.reason_code
        why = reason_text(code, fallback="The app's checks refused this proposal.")
    elif row.request_status == "rejected":
        outcome, code = "refused", row.refusal_code
        why = "This proposal was rejected at approval."
    elif row.request_status == "refused":
        outcome, code = "refused", row.refusal_code
        why = reason_text(code, fallback="The app refused to execute this proposal.")
    else:
        outcome = "proposed"
        why = "The strategy proposed a change. " + _REQUESTS.get(
            row.request_status, "Its execution state is unknown."
        )
    request = None
    if row.request_status:
        request = dict(
            status=row.request_status,
            refusal_code=row.refusal_code,
            decided_at=row.request_decided_at,
        )
    return dict(
        evaluation_id=row.evaluation_id,
        trigger_key=row.trigger_key,
        outcome=outcome,
        explanation=why,
        reason_code=code,
        target_kind=row.target_kind,
        decided_at=row.decided_at,
        plan_id=row.plan_id,
        request=request,
    )


def _step(state, quantity, filled):
    """(status, pending quantity). An acknowledgement alone never proves a fill."""
    if state == "no_op":
        return "no_change", None
    if state in ("rejected", "cancelled", "residual_abandoned", "repair_required"):
        return ("partial", 0) if filled else ("failed", None)
    if state == "filled":
        return ("filled", 0) if quantity and filled == quantity else ("unknown", None)
    if state in (
        "pending",
        "open",
        "partial",
        "partially_filled",
        "withheld",
        "releasing",
        "finalizing",
    ):
        if quantity is None or filled is None:
            partial = state in ("partial", "partially_filled") or filled
            return ("partial" if partial else "pending"), None
        if filled >= quantity:  # Complete, but the ledger has not confirmed it yet.
            return "pending", None
        return ("partial" if filled else "pending"), quantity - filled
    return "unknown", None


def _quantity(value):
    return abs(value) if type(value) is int and value else None


def _steps(db, scope, plans):
    """Current state of every order step, from the ledger of the selected mode only."""
    result = {plan: [] for plan in plans if plan}
    if not result or scope["mode"] == "dry_run":
        return result
    if scope["mode"] == "paper":
        query = """
            WITH steps AS (
                SELECT DISTINCT e.plan_id, e.step_no FROM strategy_plan_execution_events e
                JOIN strategy_plans p USING (plan_id)
                WHERE p.plan_id=ANY(CAST(:plans AS uuid[])) AND p.strategy_id=:sid
                  AND p.account_id=:account
            )
            SELECT CAST(t.plan_id AS text) AS plan_id, t.step_no,
                   coalesce(s.detail->>'tradingsymbol', o.detail->>'tradingsymbol') AS symbol,
                   coalesce(s.detail->>'side', o.detail->>'side') AS side,
                   coalesce(s.detail->'quantity', o.detail->'quantity') AS quantity,
                   coalesce(f.status, o.event) AS state,
                   coalesce(f.filled_quantity, nullif(o.filled_quantity, 0)) AS filled,
                   greatest(s.created_at, o.created_at, f.updated_at) AS recorded_at
            FROM steps t
            LEFT JOIN LATERAL (
                SELECT detail, created_at FROM strategy_plan_execution_events
                WHERE plan_id=t.plan_id AND step_no=t.step_no AND event='submitted'
                ORDER BY created_at DESC LIMIT 1
            ) s ON true
            LEFT JOIN LATERAL (
                -- An outcome from before the latest submission belongs to an older try.
                SELECT event, detail, filled_quantity, paper_order_id, created_at
                FROM strategy_plan_execution_events
                WHERE plan_id=t.plan_id AND step_no=t.step_no AND event<>'submitted'
                  AND (s.created_at IS NULL OR created_at>=s.created_at)
                ORDER BY created_at DESC LIMIT 1
            ) o ON true
            LEFT JOIN paper_order_fill_progress f
              ON f.account_scope=:account AND f.paper_order_id=o.paper_order_id
            ORDER BY t.plan_id, t.step_no
        """
    else:
        query = """
            SELECT CAST(plan_id AS text) AS plan_id, step_no,
                   detail #>> '{step_spec,tradingsymbol}' AS symbol,
                   detail #>> '{step_spec,side}' AS side,
                   coalesce(detail->'released_quantity', detail #> '{execution_order,quantity}',
                            detail #> '{step_spec,quantity}') AS quantity,
                   CASE WHEN state='pending' AND nullif(broker_order_ids->>0, '') IS NULL
                        THEN 'unknown' ELSE state END AS state,
                   -- Each count is cumulative, and one can lag behind another.
                   greatest(detail #> '{cursor,filled_quantity}', detail->'filled_quantity',
                            detail #> '{limit_timeout,filled_quantity}') AS filled,
                   updated_at AS recorded_at
            FROM order_request_steps
            WHERE plan_id=ANY(CAST(:plans AS uuid[])) AND strategy_id=:sid
              AND account_id=:account AND execution_environment='live'
            ORDER BY plan_id, step_no
        """
    for row in db.execute(text(query), dict(scope, plans=list(result))):
        quantity = _quantity(row.quantity)
        filled = row.filled if type(row.filled) is int and row.filled >= 0 else None
        if scope["mode"] == "live" and filled == 0:
            filled = None  # The live cursor starts at zero before any broker evidence.
        status, pending = _step(row.state, quantity, filled)
        result[row.plan_id].append(
            dict(
                symbol=row.symbol,
                side=row.side if row.side in ("BUY", "SELL") else None,
                requested_quantity=quantity,
                filled_quantity=filled,
                pending_quantity=pending,
                status=status,
                recorded_at=row.recorded_at,
                needs_action=row.state == "repair_required",
            )
        )
    return result


def _execution(decision, steps, mode):
    def result(status, message):
        # Problems first, so a long basket never hides the step that needs a look.
        ordered = sorted(steps, key=lambda s: s["status"] in ("filled", "no_change"))
        if any(s.get("needs_action") for s in steps):
            message += " An order needs your action."
        return dict(
            status=status,
            message=message,
            steps=[
                {k: v for k, v in s.items() if k != "needs_action"}
                for s in ordered[:50]
            ],
            truncated=len(steps) > 50,
        )

    states = {s["status"] for s in steps} - {"no_change"}
    if steps:
        if not states:
            return result(
                "not_applicable", "Holdings already matched the target. No order due."
            )
        if "unknown" in states:
            return result("unknown", "At least one order has no confirmed outcome.")
        if states == {"filled"}:
            return result("filled", "Every order filled.")
        if states == {"failed"}:
            return result("failed", "No order filled.")
        if states & {"filled", "partial"}:
            return result("partial", "Only part of the requested quantity filled.")
        return result("pending", "Orders are still open or being confirmed.")
    if not decision:
        return result("not_applicable", "No decision is recorded for this run.")
    if decision["outcome"] == "hold":
        return result(
            "not_applicable", "The strategy chose no change, so no order was due."
        )
    if mode == "dry_run":
        return result("not_applicable", "Dry runs do not send orders.")
    request = (decision["request"] or {}).get("status")
    if request in ("dispatching", "executed", "dispatch_unresolved"):
        return result("unknown", "Execution started, but no order step is recorded.")
    return result("not_started", "No order was sent for this decision.")


def _notes(db, scope, run_id, decision):
    if not run_id:
        return []
    refs = [
        decision[k]
        for k in ("evaluation_id", "trigger_key", "plan_id")
        if decision and decision[k]
    ]
    rows = db.execute(
        text("""
        SELECT * FROM (
            SELECT e.cursor, e.created_at, e.event_type,
                   coalesce(e.payload_json #>> '{metadata,strategy_report,summary}', e.summary) AS body,
                   coalesce(e.payload_json #>> '{metadata,strategy_report,decision_id}'
                                =ANY(CAST(:refs AS text[])), false)
                   OR coalesce(e.payload_json #>> '{metadata,decision_id}'
                                =ANY(CAST(:refs AS text[])), false)
                   OR coalesce(e.payload_json #>> '{metadata,evaluation_id}'
                                =ANY(CAST(:refs AS text[])), false)
                   OR coalesce(e.related_resource_id=ANY(CAST(:refs AS text[])), false) AS linked
            FROM worker_execution_events e
            WHERE e.strategy_run_id=:run AND e.account_id=:account
              AND e.event_kind='decision' AND e.event_source='worker'
        ) n WHERE body IS NOT NULL AND body<>''
        ORDER BY linked DESC, cursor DESC LIMIT 10
    """),
        dict(run=run_id, account=scope["account"], refs=refs),
    )
    return [
        dict(
            at=r.created_at,
            kind=r.event_type.removeprefix("decision."),
            text=redact_text(r.body)[:600],
            linked=r.linked,
        )
        for r in rows
    ]


def _missing(job, run_id, decision, notes, execution, mode):
    out = []

    def add(code, message):
        out.append(dict(code=code, message=message))

    if job is None:
        add("no_run", "No run is recorded for this mode and version.")
        return out
    if not run_id:
        add("no_run", "This run has not started, or its record is not verified.")
    if decision is None:
        add("no_decision", "No decision is recorded. This does not mean it held.")
        return out
    outcome = decision["outcome"]
    if outcome == "undecided":
        add("decision_unfinished", "The decision has no recorded answer.")
        return out
    if outcome != "refused" and not any(n["linked"] for n in notes):
        add("no_reason", "The strategy did not record a reason for this decision.")
    if outcome == "proposed":
        if not decision["plan_id"]:
            add("no_plan", "No checked plan is recorded for this proposal.")
        elif mode != "dry_run" and not decision["request"] and not execution["steps"]:
            add("no_request", "No execution request is recorded for this plan.")
    if execution["status"] == "unknown":
        code = "fill_unknown" if execution["steps"] else "no_execution"
        add(code, execution["message"])
    return out


def _exceptions(issues):
    """Order problems first, then newest. Returns the shown items and whether any were cut."""
    issues = sorted(issues, key=lambda i: i["at"], reverse=True)
    issues.sort(key=lambda i: i["code"] not in _ORDER_ISSUES)
    return issues[:20], len(issues) > 20


def _daily(db, scope, job, exact, day, now):
    start = datetime.combine(day, time.min, IST)
    end = start + timedelta(days=1)
    args = dict(scope, start=start, end=end, job=job.id if job else None, exact=exact)
    if exact:
        args["version"] = job.version_id
    issues = []

    def issue(code, message, at, row=None, evaluation=None):
        issues.append(
            dict(
                code=code,
                message=message,
                at=at,
                job_id=row,
                evaluation_id=evaluation,
            )
        )

    jobs = db.execute(
        text(f"""
        SELECT j.id, j.status, j.completion_state, j.exit_code, j.created_at,
               EXISTS (SELECT 1 FROM hosted_session_decisions d
                   WHERE {_DECISION_SCOPE} AND d.job_id=j.id AND d.run_id=b.strategy_run_id
                     AND d.decision_time>=:start AND d.decision_time<:end)
               OR EXISTS (SELECT 1 FROM strategy_plans p
                   WHERE p.strategy_id=:sid AND p.account_id=:account
                     AND p.strategy_run_id=b.strategy_run_id AND (p.job_id IS NULL OR p.job_id=j.id)
                     AND p.created_at>=:start AND p.created_at<:end) AS decided
        FROM strategy_jobs j {_BOUND}
        WHERE {_JOB_SCOPE} AND (j.id=:job OR
            (NOT :exact AND j.created_at>=:start AND j.created_at<:end))
        ORDER BY j.created_at DESC LIMIT 101
    """),
        args,
    ).all()
    truncated = len(jobs) > 100
    today = start <= now < end
    # An old finished run says nothing about today.
    jobs = [
        j
        for j in jobs[:100]
        if j.decided
        or start <= j.created_at < end
        or (today and j.status in _ACTIVE)
    ]
    for j in jobs:
        if (
            j.status in ("failed", "hung", "recovery_required")
            or j.completion_state == "timeout"
            or (j.completion_state == "exited" and j.exit_code not in (0, None))
        ):
            issue("job_problem", "The run did not finish normally.", j.created_at, j.id)
    silent = [j for j in jobs if not j.decided and j.status not in _ACTIVE]
    if silent:
        # One item: some strategies store nothing when they hold, on every run.
        count = "1 run" if len(silent) == 1 else f"{len(silent)} runs"
        issue(
            "no_decision",
            f"{count} ended without a recorded decision. This is not proof of a hold.",
            silent[0].created_at,
            silent[0].id if len(silent) == 1 else None,
        )

    slots = db.execute(
        text("""
        SELECT o.due_at, o.status, o.skip_reason, h.updated_at>o.due_at AS changed
        FROM strategy_schedule_occurrences o JOIN hosted_strategy_schedules h
          ON h.id=o.schedule_id AND h.strategy_id=o.strategy_id
        WHERE h.owner_id=:owner AND h.strategy_id=:sid AND h.account_scope=:account
          AND h.execution_mode=:mode
          AND (CAST(:version AS text) IS NULL OR h.version_id=:version)
          AND o.due_at>=:start AND o.due_at<:end
          AND (o.status IN ('skipped','expired') OR (o.status='pending' AND o.due_at<:late))
          AND coalesce(o.skip_reason, '')<>'schedule_changed'
          AND NOT starts_with(coalesce(o.skip_reason, ''), 'market_')
        ORDER BY o.due_at DESC LIMIT 21
    """),
        dict(args, late=now - GRACE),
    ).all()
    for slot in slots:
        overdue = slot.status == "pending"
        message = (
            "A scheduled run is overdue."
            if overdue
            else reason_text(
                slot.skip_reason, fallback="A scheduled run did not start."
            )
        )
        if slot.changed:
            message += " The schedule changed later, so its mode then is not confirmed."
        issue("run_overdue" if overdue else "run_missed", message, slot.due_at)

    rows = _decisions(
        db, args, [j.id for j in jobs if j.decided], 21, start=start, end=end
    )
    # Holds raise no exception, so only a cut in the other two groups matters.
    plans = sum(row.status == "plan" for row in rows)
    holds = sum(row.status == "noop" for row in rows)
    truncated = truncated or plans > 20 or len(rows) - plans - holds > 20
    decided = [(row, _decision(row)) for row in rows]
    steps = _steps(db, scope, [d["plan_id"] for _, d in decided])
    unfinished = False
    for row, decision in decided:
        ref = dict(at=row.at, row=row.job_id, evaluation=row.evaluation_id)
        if decision["outcome"] == "undecided" and row.at < now - CLAIM_GRACE:
            unfinished = True
            issue("decision_unfinished", decision["explanation"], **ref)
        if decision["outcome"] == "refused":
            issue("refused", decision["explanation"], **ref)
        execution = _execution(
            decision, steps.get(decision["plan_id"], []), scope["mode"]
        )
        code = dict(
            partial="partial_fill",
            pending="fill_pending",
            failed="fill_failed",
            unknown="fill_unknown",
        ).get(execution["status"])
        if code:
            issue(code, execution["message"], **ref)

    outcomes = {d["outcome"] for _, d in decided}
    if "proposed" in outcomes:
        status, message = "acted", "The strategy proposed a change. Check its fills."
    elif "refused" in outcomes:
        status, message = "refused", "Every proposed change was refused."
    elif unfinished:
        status, message = "undecided", "A decision was started but not finished."
    elif "hold" in outcomes:
        status, message = "hold", "The strategy ran and chose no change."
    elif outcomes or any(j.status in _ACTIVE for j in jobs):
        status, message = "undecided", "The run has not finished. No decision yet."
    elif jobs or slots:
        status, message = "missing", "No decision is recorded. This is not a hold."
    else:
        status, message = "not_recorded", "Nothing shows that a run was due."
    shown, cut = _exceptions(issues)
    return dict(
        day=day.isoformat(),
        status=status,
        message=message,
        exceptions=shown,
        truncated=truncated or cut,
    )


def _since_entry(db, job_id, now):
    """The card, and whether it could be read. Its failure must not hide the rest."""
    try:
        from backend.assistant import since_entry

        with db.begin_nested():
            return since_entry.for_job(db, job_id, now), True
    except Exception:
        log.exception("Since entry unavailable")
        return None, False


def _nifty_after(db, at, now):
    """The index's own move after a decision, in one verified session. Never a trade result."""

    def result(message, start=None, points=()):
        return dict(
            benchmark="NIFTY 50", message=message, start=start, points=list(points)
        )

    if at is None:
        return result("The decision time is not recorded.")
    session = db.execute(
        text("""
        SELECT (session_date + opens_at) AT TIME ZONE 'Asia/Kolkata' AS opens_at,
               (session_date + closes_at) AT TIME ZONE 'Asia/Kolkata' AS closes_at
        FROM exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND verified AND session_date=:day
          AND opens_at IS NOT NULL AND closes_at IS NOT NULL
          AND calendar_version=(
              SELECT max(calendar_version) FROM exchange_calendar_source_documents
              WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now)
    """),
        dict(day=at.astimezone(IST).date(), now=now),
    ).first()
    if session is None:
        return result("No verified NSE session is recorded for that day.")
    opens, closes = session.opens_at, session.closes_at
    if not opens <= at < closes:
        return result("The decision was made outside NSE market hours.")
    # Round up to a minute close. The first close is one minute after the open.
    start = opens + max(1, -((opens - at) // MINUTE)) * MINUTE
    if start > now:
        return result("The first minute after this decision has not finished.")
    tokens = db.scalars(
        text("""
        SELECT DISTINCT instrument_token FROM kite_indices
        WHERE exchange='NSE' AND UPPER(tradingsymbol)='NIFTY 50' LIMIT 2
    """)
    ).all()
    if len(tokens) != 1:
        return result("The NIFTY 50 index could not be identified for certain.")
    ends = {minutes: start + minutes * MINUTE for minutes in (0, 15, 60)}
    rows = db.execute(
        text("""
        SELECT ts, close FROM historical_candles
        WHERE instrument_token=:token AND interval='minute'
          AND ts=ANY(CAST(:bars AS timestamptz[]))
          AND updated_at >= ts + interval '1 minute' AND updated_at <= :now
    """),
        # A bar is stored under its start, so its close is the price one minute later.
        dict(
            token=tokens[0],
            bars=[end - MINUTE for end in ends.values() if end <= min(now, closes)],
            now=now,
        ),
    )
    levels = {ts + MINUTE: float(close) for ts, close in rows}
    levels = {end: x for end, x in levels.items() if isfinite(x) and x > 0}
    base = levels.get(start)
    if base is None:
        return result("No NIFTY 50 price is recorded for the minute after this decision.")
    points = []
    for minutes in (15, 60):
        end = ends[minutes]
        level = levels.get(end)
        status = "ready" if level else "missing"
        if end > closes:
            status = "after_close"
        elif end > now:
            status = "pending"
        change = round((level / base - 1) * 100, 2) + 0.0 if level else None
        points.append(
            dict(minutes=minutes, status=status, at=end, level=level, change_pct=change)
        )
    return result(None, dict(at=start, level=base), points)


def _optional_nifty_after(db, at, now):
    """A gap in market data must not hide the strategy's own records."""
    try:
        with db.begin_nested():
            return _nifty_after(db, at, now)
    except Exception:
        log.exception("NIFTY 50 after decision unavailable")
        return dict(
            benchmark="NIFTY 50",
            message="NIFTY 50 prices could not be read.",
            start=None,
            points=[],
        )


def context(
    factory,
    owner,
    strategy_id,
    mode,
    now,
    *,
    job_id,
    version_id,
    evaluation_id,
    day,
    include_entry=False,
):
    today = now.astimezone(IST).date()
    if day and day > today:
        raise HTTPException(422, "Choose today or an earlier day")
    with factory() as db:
        read_only(db)
        strategy = setup(db, owner, strategy_id)
        number = _version(db, strategy_id, version_id) if version_id else None
        scope = dict(
            owner=owner,
            sid=strategy.id,
            account=strategy.account,
            mode=mode,
            version=version_id,
        )
        job = _job(db, scope, job_id)
        if job:
            version_id, number = job.version_id, job.version
            if job_id:
                day = day or job.created_at.astimezone(IST).date()
        run_id = job.bound_run if job else None
        jobs = [job.id] if run_id else []
        decisions = [_decision(r) for r in _decisions(db, scope, jobs, 10)]
        decisions = decisions[:20]
        decision = decisions[0] if decisions else None
        if evaluation_id:
            found = _decisions(db, scope, jobs, 1, evaluation=evaluation_id)
            if not found:
                raise HTTPException(404, "Decision not found in this run")
            decision = _decision(found[0])
        nifty = None
        # Read only for one decision the owner picked, and only when it led to no trade.
        if evaluation_id and decision["outcome"] in ("hold", "refused"):
            nifty = _optional_nifty_after(db, decision["decided_at"], now)
        plan = decision["plan_id"] if decision else None
        steps = _steps(db, scope, [plan]).get(plan, [])
        execution = _execution(decision, steps, mode)
        notes = _notes(db, scope, run_id, decision)
        missing = _missing(job, run_id, decision, notes, execution, mode)
        card = None
        if run_id and include_entry:  # Can read the account's whole fill history.
            card, readable = _since_entry(db, job.id, now)
            if not readable:
                missing.append(
                    dict(
                        code="since_entry_unavailable",
                        message="The Since entry view could not be read.",
                    )
                )
        day = day or today
        return dict(
            as_of=now,
            scope=dict(
                strategy_id=strategy.id,
                strategy_name=strategy.name,
                mode=mode,
                selection="exact" if job_id else "latest",
                job_id=job.id if job else None,
                run_id=run_id,
                version_id=version_id,
                version_number=number,
                evaluation_id=decision["evaluation_id"] if decision else None,
                day=day.isoformat(),
            ),
            job=dict(
                id=job.id,
                status=job.status,
                job_kind=job.job_kind,
                attempt=job.attempt,
                created_at=job.created_at,
                last_progress_at=job.last_progress_at,
                completion_state=job.completion_state,
            )
            if job
            else None,
            decision=decision,
            decisions=decisions,
            notes=notes,
            execution=execution,
            missing=missing,
            daily=_daily(db, scope, job, bool(job_id), day, now),
            since_entry=card,
            nifty_after=nifty,
            duties=saved_duties(db, owner, strategy.id, mode, version_id),
        )


# Comparison ---------------------------------------------------------------


def _flat(value, prefix):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out.update(_flat(item, f"{prefix}.{key}"))
        return out
    return {prefix: value}


def _settings(job):
    return {
        **_flat(job.params_snapshot or {}, "params"),
        **_flat(job.policy_snapshot or {}, "policy"),
        **_flat(job.risk_policy or {}, "risk"),
        "job_kind": job.job_kind,
        "max_duration_s": job.max_duration_s,
        "progress_deadline_s": job.progress_deadline_s,
    }


def _redact(key, value):
    if value is None:
        return None
    if _SECRET.search(key):
        return "[hidden]"
    if isinstance(value, dict):
        return {k: _redact(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact("", v) for v in value]
    if isinstance(value, str):
        # A string can itself hold quoted JSON, which redact_text does not parse.
        return "[hidden]" if _SECRET.search(value) else redact_text(value)
    return value


def _shown(key, value):
    value = _redact(key, value)
    if isinstance(value, list):
        value = json.dumps(value, sort_keys=True)
    return value[:200] if isinstance(value, str) else value


def _side(db, owner, root, mode, ref):
    strategy = root
    if ref.strategy_id and ref.strategy_id != root.id:
        strategy = setup(db, owner, ref.strategy_id)
        if not root.idea_id or strategy.idea_id != root.idea_id:
            raise HTTPException(422, "Choose two setups of the same strategy idea")
    scope = dict(
        owner=owner, sid=strategy.id, account=strategy.account, mode=mode, version=None
    )
    job = _job(db, scope, ref.job_id)
    if job is None:
        return None
    rows = _decisions(db, scope, [job.id] if job.bound_run else [], SAMPLE + 1)
    truncated = len(rows) > SAMPLE
    rows = rows[:SAMPLE]
    decisions = [_decision(r) for r in rows]
    counts = {
        k: sum(d["outcome"] == k for d in decisions)
        for k in ("hold", "proposed", "refused", "undecided")
    }
    view = dict(
        strategy_id=strategy.id,
        strategy_name=strategy.name,
        job_id=job.id,
        run_id=job.bound_run,
        version_id=job.version_id,
        version_number=job.version,
        first_decision_at=rows[-1].at if rows else None,
        last_decision_at=rows[0].at if rows else None,
        sample=dict(decisions=len(rows), truncated=truncated, **counts),
    )
    return dict(
        view=view,
        job=job,
        triggers={d["trigger_key"]: d for d in decisions if d["trigger_key"]},
    )


def _mismatches(paper, live):
    out = []

    def add(kind, field, a, b, message):
        out.append(dict(kind=kind, field=field, paper=a, live=b, message=message))

    a, b = paper["job"], live["job"]
    if a.source_sha256 != b.source_sha256:
        add(
            "version",
            "source",
            f"v{a.version} ({a.source_sha256[:8]})",
            f"v{b.version} ({b.source_sha256[:8]})",
            "The two runs used different code.",
        )
    ours, theirs = _settings(a), _settings(b)
    for key in sorted(ours.keys() | theirs.keys()):
        x, y = ours.get(key), theirs.get(key)
        if x != y or (key in ours) != (key in theirs):
            add("settings", key, _shown(key, x), _shown(key, y), "Settings differ.")
    a, b = paper["view"], live["view"]
    for kind, field, message in (
        ("cutoff", "last_decision_at", "The two runs stop at different times."),
        ("sample", "first_decision_at", "The two runs start at different times."),
    ):
        x, y = a[field], b[field]
        if (x is None) != (y is None) or (x and abs(x - y) > timedelta(minutes=5)):
            add(kind, field, *(v and v.isoformat() for v in (x, y)), message)
    x, y = a["sample"], b["sample"]
    if x["decisions"] != y["decisions"] or not x["decisions"]:
        message = "The runs have different numbers of decisions."
        if not x["decisions"] and not y["decisions"]:
            message = "Neither run has a recorded decision."
        add("sample", "decisions", x["decisions"], y["decisions"], message)
    if x["truncated"] or y["truncated"]:
        add(
            "sample",
            "truncated",
            x["truncated"],
            y["truncated"],
            f"Only the newest {SAMPLE} decisions of each run were checked.",
        )
    ours, theirs = paper["triggers"].keys(), live["triggers"].keys()
    if ours != theirs:
        add(
            "sample",
            "unmatched_triggers",
            len(ours - theirs),
            len(theirs - ours),
            "Some decisions had no matching trigger in the other run.",
        )
    return out


def compare(factory, owner, strategy_id, paper_ref, live_ref, now):
    with factory() as db:
        read_only(db)
        root = setup(db, owner, strategy_id)
        paper = _side(db, owner, root, "paper", paper_ref)
        live = _side(db, owner, root, "live", live_ref)
    pairs = []
    if paper and live:
        mismatches = _mismatches(paper, live)
        for key, decision in paper["triggers"].items():  # Already newest first.
            if other := live["triggers"].get(key):
                pairs.append(
                    dict(
                        trigger_key=key,
                        same_outcome=decision["outcome"] == other["outcome"],
                        paper=decision,
                        live=other,
                    )
                )
        message = (
            "These runs are not like for like. Check the differences first."
            if mismatches
            else "Same code, settings, times and decision count."
        )
    else:
        mismatches = [
            dict(
                kind="missing_side",
                field=field,
                paper=paper["view"]["job_id"] if paper else None,
                live=live["view"]["job_id"] if live else None,
                message=f"No {label} run is recorded.",
            )
            for field, label, side in (
                ("paper", "Practice", paper),
                ("live", "live", live),
            )
            if side is None
        ]
        message = "A run is missing, so there is nothing to compare."
    return dict(
        as_of=now,
        comparable=not mismatches,
        message=message,
        mismatches=mismatches[:50],
        mismatches_truncated=len(mismatches) > 50,
        paper=paper["view"] if paper else None,
        live=live["view"] if live else None,
        pairs=pairs[:50],
    )


# Duties -------------------------------------------------------------------


def _duties_ready(db):
    return db.scalar(
        text("""
        SELECT to_regclass('assistant_strategy_duties') IS NOT NULL
           AND to_regclass('assistant_strategy_duty_previews') IS NOT NULL
    """)
    )


def _saved(db, owner, strategy_id, mode, version_id):
    return db.execute(
        text("""
        SELECT duties, updated_at FROM assistant_strategy_duties
        WHERE owner=:owner AND strategy_id=:sid AND mode=:mode AND version_id=:version
    """),
        dict(owner=owner, sid=strategy_id, mode=mode, version=version_id),
    ).first()


def saved_duties(db, owner, strategy_id, mode, version_id):
    ready = _duties_ready(db)
    row = _saved(db, owner, strategy_id, mode, version_id) if ready else None
    other = ready and db.scalar(
        text("""
        SELECT EXISTS (SELECT 1 FROM assistant_strategy_duties
            WHERE owner=:owner AND strategy_id=:sid AND mode=:mode
              AND version_id IS DISTINCT FROM :version AND duties<>CAST('[]' AS jsonb))
    """),
        dict(owner=owner, sid=strategy_id, mode=mode, version=version_id),
    )
    return dict(
        available=bool(ready),
        version_id=version_id,
        selected=row.duties if row else [],
        saved_for_other_version=bool(other) and row is None,
        updated_at=row.updated_at if row else None,
    )


def _require_duties(db):
    if not _duties_ready(db):
        raise HTTPException(503, "Duties are not available yet")


def preview_duties(factory, owner, strategy_id, mode, version_id, duties, now):
    record = dict(preview_id=uuid4().hex, expires_at=now + timedelta(minutes=10))
    with factory.begin() as db:
        strategy = setup(db, owner, strategy_id)
        number = _version(db, strategy.id, version_id)
        _require_duties(db)
        row = _saved(db, owner, strategy.id, mode, version_id)
        db.execute(
            text(
                "DELETE FROM assistant_strategy_duty_previews WHERE owner=:owner AND expires_at<=:now"
            ),
            dict(owner=owner, now=now),
        )
        db.execute(
            text("""
            INSERT INTO assistant_strategy_duty_previews
                (owner,id,strategy_id,mode,version_id,duties,base_updated_at,expires_at)
            VALUES (:owner,:preview_id,:sid,:mode,:version,CAST(:duties AS jsonb),:base,:expires_at)
        """),
            dict(
                record,
                owner=owner,
                sid=strategy.id,
                mode=mode,
                version=version_id,
                duties=json.dumps(duties),
                base=row.updated_at if row else None,
            ),
        )
    return dict(
        record,
        mode=mode,
        version_id=version_id,
        version_number=number,
        current=row.duties if row else [],
        duties=duties,
        message=f"This only changes what is shown first for version {number}. "
        "It gives no permission to trade.",
    )


def confirm_duties(factory, owner, strategy_id, preview_id, now):
    with factory.begin() as db:
        strategy = setup(db, owner, strategy_id)
        _require_duties(db)
        draft = db.execute(
            text("""
            DELETE FROM assistant_strategy_duty_previews
            WHERE owner=:owner AND id=:id AND strategy_id=:sid AND expires_at>:now
            RETURNING mode, version_id, duties, base_updated_at
        """),
            dict(owner=owner, id=preview_id, sid=strategy.id, now=now),
        ).first()
        saved = draft and db.execute(
            text("""
            INSERT INTO assistant_strategy_duties
                (owner,strategy_id,mode,version_id,duties,updated_at)
            VALUES (:owner,:sid,:mode,:version,CAST(:duties AS jsonb),clock_timestamp())
            ON CONFLICT (owner,strategy_id,mode,version_id) DO UPDATE
                SET duties=excluded.duties, updated_at=excluded.updated_at
                WHERE assistant_strategy_duties.updated_at=:base
            RETURNING version_id
        """),
            dict(
                owner=owner,
                sid=strategy.id,
                mode=draft.mode,
                version=draft.version_id,
                duties=json.dumps(draft.duties),
                base=draft.base_updated_at,
            ),
        ).first()
        if not saved:
            raise HTTPException(409, "The preview expired or changed. Preview again.")
        return saved_duties(db, owner, strategy.id, draft.mode, draft.version_id)
