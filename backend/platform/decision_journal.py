"""Recent decisions of one setup in one mode, and its latest target against its own book.

Read-only. A recorded target is an intention: fills come only from the order
ledger and holdings only from the published book. Missing evidence stays unknown.
"""

from datetime import datetime, timezone

from sqlalchemy import text

from backend.assistant import strategy_context as records
from backend.strategies.redaction import redact_text

LIMIT = 20
SCAN = 500  # Newest records considered, so a long history is never read in full.
ROWS = 50

_DECISIONS = f"""
    WITH session AS NOT MATERIALIZED (
        SELECT d.evaluation_id, d.trigger_key, d.job_id, d.run_id, d.version_id, d.status,
               d.decision_time AS at, d.committed_at AS decided_at, d.revision
        FROM (
            SELECT * FROM public.hosted_session_decisions
            WHERE owner_id=:owner AND strategy_id=:sid AND account_id=:account
              AND execution_environment=:mode
            ORDER BY revision DESC LIMIT :scan
        ) d
        JOIN public.strategy_jobs j
          ON j.id=d.job_id AND j.run_id=d.run_id AND j.version_id=d.version_id
        {records._BOUND}
        WHERE {records._JOB_SCOPE} AND b.strategy_run_id IS NOT NULL
          AND {records._DECISION_SCOPE}
    ), picked AS (
        (SELECT * FROM session ORDER BY revision DESC LIMIT :half)
        UNION
        -- A strategy that holds on every tick must not hide its last real proposal.
        (SELECT * FROM session WHERE status<>'noop' ORDER BY revision DESC LIMIT :half)
        UNION
        (SELECT p.evaluation_id, CAST(NULL AS text), p.job_id, p.strategy_run_id, j.version_id,
                'plan', p.created_at, p.created_at, CAST(NULL AS bigint)
         FROM (
             SELECT * FROM public.strategy_plans
             WHERE strategy_id=:sid AND account_id=:account
             ORDER BY created_at DESC LIMIT :scan
         ) p
         JOIN public.strategy_run_bindings b ON b.strategy_run_id=p.strategy_run_id
           AND b.owner_id=:owner AND b.strategy_id=:sid AND b.account_id=:account
           AND b.execution_environment=:mode
         LEFT JOIN public.strategy_jobs j ON j.id=p.job_id AND j.run_id=p.strategy_run_id
           AND {records._JOB_SCOPE}
         WHERE (p.job_id IS NULL OR j.id IS NOT NULL)
           AND NOT EXISTS (SELECT 1 FROM public.hosted_session_decisions x
               WHERE x.strategy_id=p.strategy_id AND x.evaluation_id=p.evaluation_id)
         ORDER BY p.created_at DESC LIMIT :half)
    )
    SELECT k.evaluation_id, k.trigger_key, k.job_id, k.run_id, k.status, k.at, k.decided_at, v.version,
           coalesce(p.target_kind, d.proposal->>'target_kind') AS target_kind,
           coalesce(p.payload, d.proposal->'payload')->'exchange' AS exchange,
           coalesce(p.payload, d.proposal->'payload')->'tradingsymbol' AS symbol,
           coalesce(p.payload, d.proposal->'payload')->'product' AS product,
           coalesce(p.payload, d.proposal->'payload')->'target_quantity' AS quantity,
           d.next_state #> '{{target,momentum}}' AS momentum,
           d.next_state #> '{{target,pullback}}' AS pullback,
           d.next_state #> '{{before,momentum}}' AS before_momentum,
           d.next_state #> '{{before,pullback}}' AS before_pullback,
           CAST(p.plan_id AS text) AS plan_id, p.proposal_status, n.reason_code,
           r.status AS request_status, r.refusal_code, r.decision_at AS request_decided_at
    FROM picked k
    LEFT JOIN public.hosted_session_decisions d
      ON k.status<>'plan' AND d.strategy_id=:sid AND d.evaluation_id=k.evaluation_id
      AND d.owner_id=:owner AND d.account_id=:account AND d.execution_environment=:mode
      AND d.job_id=k.job_id AND d.run_id=k.run_id AND d.version_id=k.version_id
    LEFT JOIN public.hosted_strategy_versions v ON v.id=k.version_id AND v.strategy_id=:sid
    LEFT JOIN public.strategy_plans p ON p.strategy_id=:sid AND p.evaluation_id=k.evaluation_id
      AND p.account_id=:account AND p.strategy_run_id=k.run_id
      AND (p.job_id IS NULL OR p.job_id=k.job_id)
    LEFT JOIN LATERAL (
        SELECT reason_code FROM public.strategy_proposal_journal
        WHERE p.proposal_status='refused' AND strategy_id=:sid
          AND proposal_id=p.proposal_id AND event='validation_refused'
        ORDER BY created_at DESC LIMIT 1
    ) n ON true
    LEFT JOIN LATERAL (
        SELECT status, refusal_code, decision_at FROM public.hosted_execution_requests
        WHERE plan_id=p.plan_id AND owner_id=:owner AND strategy_id=:sid
          AND account_id=:account AND execution_environment=:mode
          AND strategy_run_id=k.run_id AND (job_id IS NULL OR job_id=k.job_id)
        ORDER BY created_at DESC LIMIT 1
    ) r ON true
    ORDER BY k.at DESC, k.revision DESC NULLS LAST, k.evaluation_id DESC
    LIMIT :limit
"""


def _units(momentum, pullback):
    """Combined units per share, or None unless both recorded maps are clean."""
    total = {}
    for sleeve in (momentum, pullback):
        if not isinstance(sleeve, dict):
            return None
        for name, quantity in sleeve.items():
            exchange, _, symbol = name.partition(":")
            if not exchange or not symbol or type(quantity) is not int or quantity < 0:
                return None
            total[name] = total.get(name, 0) + quantity
    return total


def _target(row):
    """(target units, previous target units) by EXCHANGE:SYMBOL. None means not recorded."""
    if row.status == "claimed":
        return None, None
    if row.target_kind == "single_instrument":
        named = all(isinstance(v, str) and v for v in (row.exchange, row.symbol))
        if not named or type(row.quantity) is not int:
            return None, None
        return {f"{row.exchange}:{row.symbol}": row.quantity}, None
    # Weights are not units. Only a recorded unit map can be compared.
    if row.target_kind not in (None, "target_weights"):
        return None, None
    target = _units(row.momentum, row.pullback)
    previous = _units(row.before_momentum, row.before_pullback)
    if target is not None:
        # The recorded map is the whole portfolio, so a dropped share is an exit.
        for name in previous or ():
            target.setdefault(name, 0)
    return target, previous


def _changes(target, previous):
    if target is None:
        return None
    return [
        dict(
            instrument=name,
            previous=None if previous is None else previous.get(name, 0),
            target=units,
        )
        for name, units in sorted(target.items())
        if previous is None or previous.get(name, 0) != units
    ]


def _compare(target, product, whole_portfolio, positions):
    """Recorded target against the book. `positions` is None when the book is not verified."""
    book, clean = {}, positions is not None and len(positions) <= SCAN
    for row in positions or ():
        verified = row.identity_kind == "canonical" and row.unresolved_reason is None
        clean = clean and verified
        book.setdefault(f"{row.exchange}:{row.tradingsymbol}", []).append(
            (row.product, row.net_quantity if verified else None)
        )
    result, used = [], set()
    for name, units in target.items():
        found = [p for p in book.get(name, ()) if product is None or p[0] == product]
        used.update((name, p[0]) for p in found)
        if positions is None or len(found) > 1:
            held = None
        elif found:
            held = found[0][1]
        else:
            held = 0 if clean else None
        status = "unknown" if held is None else "matched" if held == units else "different"
        result.append(
            dict(
                instrument=name,
                product=found[0][0] if len(found) == 1 else product,
                target=units,
                held=held,
                status=status,
            )
        )
    if whole_portfolio:
        result += [
            dict(instrument=name, product=p[0], target=None, held=p[1], status="not_in_target")
            for name, rows in book.items()
            for p in rows
            if (name, p[0]) not in used
        ]
    return sorted(result, key=lambda r: (r["status"] == "matched", r["instrument"]))


def _book(db, scope):
    """(positions, published at). An unpublished book is unknown, never flat."""
    published = db.scalar(
        text("""
        SELECT last_rebuild_at FROM public.strategy_projection_state
        WHERE account_id=:account AND strategy_id=:sid AND execution_environment=:mode
    """),
        scope,
    )
    if published is None:
        return None, None
    rows = db.execute(
        text("""
        SELECT exchange, tradingsymbol, product, net_quantity, identity_kind, unresolved_reason
        FROM public.strategy_position_projection
        WHERE account_id=:account AND strategy_id=:sid AND execution_environment=:mode
          AND (net_quantity<>0 OR unresolved_reason IS NOT NULL)
        LIMIT :rows
    """),
        dict(scope, rows=SCAN + 1),
    ).all()
    return rows, published


def _comparison(db, scope, row):
    target, _ = _target(row)
    if target is None:
        return None
    product = row.product if isinstance(row.product, str) and row.product else None
    positions, published = _book(db, scope)
    compared = _compare(target, product, row.target_kind != "single_instrument", positions)
    return dict(
        holdings_known=positions is not None,
        holdings_as_of=published,
        total=len(compared),
        matched=sum(r["status"] == "matched" for r in compared),
        rows=compared[:ROWS],
    )


def _summaries(db, scope, rows):
    """Only explicitly linked worker reports, never a generic note from a nearby run."""
    if not rows:
        return {}
    events = db.execute(text("""
        SELECT strategy_run_id, payload_json #>> '{metadata,strategy_report,decision_id}' AS decision_id,
               left(payload_json #>> '{metadata,strategy_report,summary}', 500) AS summary
        FROM public.worker_execution_events
        WHERE account_id=:account AND strategy_run_id=ANY(CAST(:runs AS text[]))
          AND event_kind='decision' AND event_source='worker' AND event_type='decision.note'
          AND related_resource_type='strategy_report'
        ORDER BY cursor DESC LIMIT 100
    """), dict(scope, runs=list({r.run_id for r in rows})))
    notes = {}
    for event in events:
        if event.decision_id and event.summary:
            notes.setdefault((event.strategy_run_id, event.decision_id), redact_text(event.summary))
    return notes


def _entry(row, steps, mode, summary=None):
    decision = records._decision(row)
    # A hold can carry an older target forward, so it never lists changes.
    acted = decision["outcome"] in ("proposed", "refused")
    changes = _changes(*_target(row)) if acted else None
    return dict(
        id=row.evaluation_id,
        job_id=row.job_id,
        at=row.at,
        version=row.version,
        outcome=decision["outcome"],
        explanation=decision["explanation"],
        strategy_summary=summary,
        target_kind=decision["target_kind"],
        changes=None if changes is None else changes[:ROWS],
        changes_total=None if changes is None else len(changes),
        execution=records._execution(decision, steps, mode),
    )


def decision_journal(session_factory, *, owner, strategy_id, environment):
    with session_factory() as db:
        records.read_only(db)
        strategy = records.setup(db, owner, strategy_id)
        scope = dict(
            owner=owner, sid=strategy.id, account=strategy.account, mode=environment, version=None
        )
        rows = db.execute(
            text(_DECISIONS), dict(scope, scan=SCAN, half=LIMIT // 2, limit=LIMIT)
        ).all()
        steps = records._steps(db, scope, [row.plan_id for row in rows])
        notes = _summaries(db, scope, rows)
        newest = db.scalar(
            text("SELECT max(version) FROM public.hosted_strategy_versions WHERE strategy_id=:sid"),
            scope,
        )
        return dict(
            strategy_id=strategy.id,
            environment=environment,
            as_of=datetime.now(timezone.utc),
            newest_version=newest,
            decisions=[
                _entry(row, steps.get(row.plan_id, []), environment, notes.get((row.run_id, row.evaluation_id)))
                for row in rows
            ],
            comparison=_comparison(db, scope, rows[0]) if rows else None,
        )
