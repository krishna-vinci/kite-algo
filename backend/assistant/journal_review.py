"""Local, read-only Journal v3 questions. Never send a question or ledger row to Pi."""

import asyncio
from collections import Counter
from datetime import date as Day, datetime, time, timedelta
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from backend.journaling.strategy_analytics import performance_metrics
from backend.journaling.strategy_journal import load_trades
from backend.market.market_hours import IST

# Below this many settled trades, an outcome split is not presented as a pattern.
SMALL_SAMPLE = 10
PRIOR_DAYS = 90


class JournalQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["paper", "live"]
    date: Day | None = None
    period: Literal["day", "week", "range"] = "day"
    from_date: Day | None = None
    strategy: str | None = Field(None, min_length=1, max_length=180)
    trade_id: UUID | None = None
    as_of: str | None = Field(None, max_length=50)
    question: str = Field("", max_length=500)


def window(q, now):
    today = now.astimezone(IST).date()
    day = q.date or today
    clock = re.search(
        r"\b(?:at|by|as of)\s+(\d{1,2}:\d{2})(?:\s*([ap]m))?\b", q.question, re.I
    )
    if q.as_of and clock:
        embedded = (
            datetime.strptime(clock[1] + clock[2], "%I:%M%p")
            if clock[2]
            else datetime.strptime(clock[1], "%H:%M")
        )
        if q.as_of != embedded.strftime("%H:%M"):
            raise ValueError("Use only one cutoff time")
    when = q.as_of or (clock[1] if clock else None)
    if not when and re.search(r"\b(?:know|known|as of|knew)\b", q.question, re.I):
        raise ValueError("Specify a cutoff time such as 10:15 IST")
    if when:
        if re.fullmatch(r"\d{1,2}:\d{2}", when):
            # The form's time is already 24-hour. Only a time in the question can carry am or pm.
            suffix = clock[2] if clock and not q.as_of else None
            tm = (
                datetime.strptime(when + suffix, "%I:%M%p")
                if suffix
                else datetime.strptime(when, "%H:%M")
            )
            end = datetime.combine(day, tm.time(), IST)
        else:
            end = datetime.fromisoformat(when)
            if end.utcoffset() is None:
                raise ValueError("Specify an offset or an IST time like 10:15")
            end = end.astimezone(IST)
            if q.date and end.date() != day:
                raise ValueError("Cutoff must be on the selected day in IST")
            day = end.date()
        if end > now:
            raise ValueError("Future observations unavailable")
    else:
        if day > today:
            raise ValueError("Choose a past or current day")
        end = min(now, datetime.combine(day, time.max, IST))
    start = day
    if q.period == "range" or q.from_date:
        start = q.from_date
    elif q.period == "week":
        start = day - timedelta(days=6)
    if not start or not 0 <= (day - start).days < 93:
        raise ValueError("Choose 1–93 days ending on the selected date")
    return datetime.combine(start, time.min, IST), end, bool(when)


def period_scope(mode, start, end):
    """The window an answer used, as IST days and its exact upper bound."""
    end = end.astimezone(IST)
    return dict(
        mode=mode,
        from_date=start.date().isoformat(),
        to_date=end.date().isoformat(),
        through=end.isoformat(),
        partial=end < datetime.combine(end.date(), time.max, IST),
    )


def metrics(trades):
    m = performance_metrics(trades)
    return {
        **{
            k: m[k]
            for k in (
                "trades",
                "wins",
                "net",
                "gross",
                "charges",
                "max_drawdown",
                "slippage",
                "best_trade",
                "worst_trade",
            )
        },
        "excluded": len(trades) - m["trades"],
    }


def settled(trades):
    return [t for t in trades if t["status"] == "closed" and t["pnl"]["net"] is not None]


def exclusions(trades):
    return dict(
        Counter(
            "unpriced" if t["status"] == "closed" else t["status"]
            for t in trades
            if t["status"] != "closed" or t["pnl"]["net"] is None
        )
    )


def evidence(cohort, mode, *, selected=None, priors=(), other=None):
    """Sample, exclusions and the outcomes that argue the other way. No inference."""
    closed = settled(cohort)
    wins = sum(t["pnl"]["net"] > 0 for t in closed)
    losses = sum(t["pnl"]["net"] < 0 for t in closed)
    if selected:
        net = closed[0]["pnl"]["net"] if closed else 0
        direction, pool = (net > 0) - (net < 0), priors
        basis = "Earlier trades of this strategy that ended the other way"
        other = (
            f"Same strategy, closed in the {PRIOR_DAYS} days before this entry",
            priors,
        )
    else:
        direction, pool = (wins > losses) - (wins < losses), closed
        basis = "Trades that ended against the majority outcome"
    counter = None
    if direction:
        opposite = [t for t in settled(pool) if t["pnl"]["net"] * direction < 0]
        opposite.sort(key=lambda t: abs(t["pnl"]["net"]), reverse=True)
        counter = []
        for t in opposite[:3]:
            ref = trade_ref(t, mode)
            ref.pop("chart_url")
            counter.append(dict(ref, net=t["pnl"]["net"]))
    else:
        basis = "No majority or settled outcome to test against"
    comparison = None
    if other:
        label, trades = other
        m = metrics(trades)
        comparison = dict(
            label=label,
            settled=m["trades"],
            wins=m["wins"],
            net=m["net"] if m["trades"] else None,
            excluded=m["excluded"],
        )
    return dict(
        settled=len(closed),
        wins=wins,
        losses=losses,
        flat=len(closed) - wins - losses,
        excluded=exclusions(cohort),
        small_sample=len(closed) < SMALL_SAMPLE,
        counter_basis=basis,
        counterexamples=counter,
        comparison=comparison,
    )


def prior_trades(trades, selected):
    # Only outcomes already closed when the selected trade was opened.
    old = selected["opened_at"] - timedelta(days=PRIOR_DAYS)
    return [
        t
        for t in trades
        if t["id"] != selected["id"]
        and t["strategy_id"] == selected["strategy_id"]
        and t["closed_at"]
        and old <= t["closed_at"] <= selected["opened_at"]
    ]


def diverged(report):
    advances = (report or {}).get("breadth", {}).get("advancing", {})
    return (
        advances.get("known") == 50
        and advances["count"] < 25
        and (report.get("index_change_pct") or 0) > 0
    )


def market_context(db, at):
    # Read only public market evidence. Pinned trade identities stay out of the result.
    row = (
        db.execute(
            text("""
        SELECT summary
        FROM assistant_daily_briefs WHERE observed_at<=:at AND observed_at>:old
        ORDER BY observed_at DESC LIMIT 1
    """),
            dict(at=at, old=at - timedelta(days=7)),
        )
        .mappings()
        .first()
    )
    sample = (
        db.execute(
            text("""
        SELECT observed_at,payload->>'spot' AS spot,payload->>'atm' AS atm
        FROM assistant_option_samples WHERE observed_at<=:at AND observed_at>:old
          AND payload->>'status' IN ('ok','partial') AND payload->>'spot' IS NOT NULL
        ORDER BY observed_at DESC LIMIT 1
    """),
            dict(at=at, old=at - timedelta(minutes=5)),
        )
        .mappings()
        .first()
    )
    parts = [row["summary"]] if row else []
    if sample:
        parts.append(
            f"NIFTY {sample['spot']} · ATM {sample['atm'] or 'unknown'} at {stamp(sample['observed_at'])}"
        )
    return " · ".join(parts) or "No prior observation available"


def divergence_cohort(db, trades):
    # One batch even for a full quarter of trades. Do not use a report created after entry.
    if not trades:
        return []
    rows = db.execute(
        text("""
        SELECT at, b.report->'index_change_pct' AS change,
               b.report #> '{breadth,advancing}' AS advances
        FROM unnest(CAST(:times AS timestamptz[])) AS stamps(at)
        JOIN LATERAL (
            SELECT report FROM assistant_daily_briefs
            WHERE observed_at<=at AND observed_at>at-interval '7 days'
            ORDER BY observed_at DESC LIMIT 1
        ) b ON true
    """),
        dict(times=list({t["opened_at"] for t in trades})),
    )
    matched = {
        r.at
        for r in rows
        if diverged(
            dict(index_change_pct=r.change, breadth={"advancing": r.advances or {}})
        )
    }
    return [t for t in trades if t["opened_at"] in matched]


def stamp(dt):
    return dt.astimezone(IST).strftime("%d %b %H:%M IST")


def prior_candle(db, symbol, at, *, strict):
    # Stored timestamps mark the beginning of the bar. Never use the event's open bar.
    bar = db.execute(
        text("""
        SELECT c.ts, c.close FROM historical_candles c
        JOIN kite_indices i USING(instrument_token)
        WHERE i.exchange='NSE' AND i.tradingsymbol=:symbol AND c.interval='5minute'
          AND c.ts>:old AND c.ts<=:last
          AND (NOT :strict OR (c.created_at<=:at AND c.updated_at<=:at))
        ORDER BY c.ts DESC LIMIT 1
    """),
        dict(
            symbol=symbol,
            at=at,
            strict=strict,
            old=at - timedelta(minutes=10),
            last=at - timedelta(minutes=5),
        ),
    ).first()
    if not bar:
        return f"{symbol} · prior 5m bar unavailable"
    return f"{symbol} · 5m close {bar.close:,.2f} · bar starting {stamp(bar.ts)}"


def daily_proposals(db, owner, q, start, end):
    # Count once per saved intention. A dispatch acknowledgement proves no fill.
    # Group by step first so a later full fill resolves only its own partial.
    return db.execute(
        text("""
        WITH steps AS (
            SELECT p.proposal_id, p.proposal_status, e.step_no,
                   bool_or(e.event = 'filled' AND e.filled_quantity > 0) AS complete,
                   bool_or(e.event = 'partially_filled' AND e.filled_quantity > 0) AS partial,
                   bool_or(r.request_id IS NOT NULL OR
                       e.event IN ('rejected', 'failed', 'cancelled', 'residual_abandoned')) AS failed,
                   bool_or(e.event = 'no_op') AS noop
            FROM strategy_plans p
            JOIN strategy_run_bindings b ON b.strategy_run_id=p.strategy_run_id
                AND b.strategy_id=p.strategy_id AND b.account_id=p.account_id
            JOIN strategies s ON s.id=p.strategy_id AND s.owner_id=b.owner_id
                AND s.account_scope=p.account_id
            LEFT JOIN strategy_plan_execution_events e ON e.plan_id=p.plan_id AND e.created_at<=:end
            LEFT JOIN hosted_execution_requests r ON r.plan_id=p.plan_id
                AND r.canonical_strategy_id=p.strategy_id AND r.account_id=p.account_id
                AND r.owner_id=b.owner_id AND r.execution_environment=b.execution_environment
                AND r.strategy_run_id=p.strategy_run_id AND r.job_id IS NOT DISTINCT FROM p.job_id
                AND r.status IN ('refused','rejected') AND r.updated_at<=:end
            WHERE b.owner_id=:owner AND b.execution_environment=:mode
                AND p.created_at BETWEEN :start AND :end
                AND (CAST(:strategy AS text) IS NULL OR s.id=:strategy OR s.idea_id=:strategy OR s.name=:strategy)
            GROUP BY p.proposal_id, p.proposal_status, e.step_no
        ), proposals AS (
            SELECT proposal_id,
                   bool_or(complete OR partial) IS TRUE AS has_fill,
                   bool_or(partial AND complete IS NOT TRUE) AS partial,
                   bool_or((complete OR partial OR noop OR failed) IS NOT TRUE) AS missing,
                   bool_and(noop) IS TRUE AS noop,
                   proposal_status='refused' OR bool_or(failed) IS TRUE AS refused
            FROM steps GROUP BY proposal_id, proposal_status
        )
        SELECT count(*) AS total, count(*) FILTER (WHERE has_fill) AS filled,
               count(*) FILTER (WHERE partial) AS partial,
               count(*) FILTER (WHERE refused) AS refused,
               count(*) FILTER (WHERE missing AND NOT refused) AS missing,
               count(*) FILTER (WHERE noop) AS noop
        FROM proposals
        """),
        dict(owner=owner, mode=q.mode, strategy=q.strategy, start=start, end=end),
    ).one()


def decisions(db, owner, q, start, end, strict, selected):
    # A committed decision is immutable. Do not project its later delivery or status backwards.
    args = dict(
        owner=owner,
        mode=q.mode,
        start=start,
        end=end,
        strategy=q.strategy,
        run=selected["option_run_id"] if selected else None,
    )
    if selected and not args["run"]:
        return []
    rows = db.execute(
        text("""
        SELECT d.committed_at AS at, d.version_id, d.trigger_key, d.proposal IS NOT NULL AS proposed
        FROM hosted_session_decisions d JOIN strategies s ON s.id=d.strategy_id
          AND s.owner_id=d.owner_id AND s.account_scope=d.account_id
        WHERE d.owner_id=:owner AND d.execution_environment=:mode
          AND d.committed_at BETWEEN :start AND :end AND d.decision_time<=:end
          AND (CAST(:strategy AS text) IS NULL OR s.id=:strategy OR s.idea_id=:strategy OR s.name=:strategy)
          AND (CAST(:run AS text) IS NULL OR EXISTS (
              SELECT 1 FROM strategy_plan_option_runs b JOIN strategy_plans p USING(plan_id)
              WHERE b.option_run_id=:run AND b.execution_environment=:mode AND b.account_id=d.account_id
              AND b.strategy_id=d.strategy_id AND p.evaluation_id=d.evaluation_id AND b.created_at<=:end))
        ORDER BY d.committed_at DESC LIMIT 20
    """),
        args,
    ).mappings()
    events = [
        (
            r["at"],
            f"Version {r['version_id']} · {r['trigger_key']} · "
            + ("proposal" if r["proposed"] else "no proposal"),
        )
        for r in rows
    ]
    if selected and not strict:
        for r in db.execute(
            text("""
            SELECT b.phase,r.version_id,r.decision_kind,r.refusal_code,r.decision_at
            FROM strategy_plan_option_runs b JOIN hosted_execution_requests r
              ON r.plan_id=b.plan_id AND r.canonical_strategy_id=b.strategy_id
              AND r.execution_environment=b.execution_environment AND r.account_id=b.account_id
            WHERE b.option_run_id=:run AND b.execution_environment=:mode
              AND r.owner_id=:owner AND b.strategy_id=:selected_strategy AND r.decision_at<=:end
            ORDER BY r.decision_at DESC LIMIT 20
        """),
            {**args, "selected_strategy": selected["strategy_id"]},
        ):
            events.append(
                (
                    r.decision_at,
                    f"{r.phase} · version {r.version_id} · {r.refusal_code or r.decision_kind or 'decision'}",
                )
            )
    if not strict and not selected:
        for r in db.execute(
            text("""
            SELECT o.due_at,o.skip_reason,s.name FROM strategy_schedule_occurrences o
            JOIN hosted_strategy_schedules h ON h.id=o.schedule_id AND h.strategy_id=o.strategy_id
            JOIN strategies s ON s.id=o.strategy_id AND s.account_scope=h.account_scope AND s.owner_id=h.owner_id
            WHERE h.owner_id=:owner AND h.execution_mode=:mode AND o.status IN ('skipped','expired')
              AND o.skip_reason IS NOT NULL AND o.due_at BETWEEN :start AND :end
              AND (CAST(:strategy AS text) IS NULL OR s.id=:strategy OR s.idea_id=:strategy OR s.name=:strategy)
            ORDER BY o.due_at DESC LIMIT 10
        """),
            args,
        ):
            events.append((r.due_at, f"{r.name} · skipped · {r.skip_reason}"))
    return sorted(events)


def trade_ref(t, mode):
    day = (t["closed_at"] or t["opened_at"]).astimezone(IST).date().isoformat()
    idx = (t["index"]["symbol"] or "").replace(" ", "").upper()
    chart = {
        "NIFTY": "NIFTY",
        "NIFTY50": "NIFTY",
        "BANKNIFTY": "BANKNIFTY",
        "NIFTYBANK": "BANKNIFTY",
    }.get(idx)
    return dict(
        id=t["id"],
        label=t["strategy_name"],
        date=day,
        url=f"/journal?date={day}&environment={mode}&trade_id={t['id']}",
        chart_url=f"/dashboard?index={chart}&interval=5m" if chart else None,
    )


def note_times(db, notes):
    # Ids come from the owner-scoped trade. Episode notes have no time of their own.
    ids = [n["note_id"] for n in notes if n.get("note_id")]
    if not ids:
        return {}
    rows = db.execute(
        text("""
        SELECT id,note_type,created_at,updated_at FROM public.journal_notes
        WHERE id = ANY(CAST(:ids AS uuid[]))
    """),
        dict(ids=ids),
    )
    return {str(r.id): r for r in rows}


def note_label(info, opened_at):
    if not info:
        return "Journal note · time not recorded", False
    # An edit after entry may carry hindsight, even if the note was created before.
    if max(info.created_at, info.updated_at) > opened_at:
        return "Journal note · added or edited after entry", False
    kind = "Thesis" if info.note_type == "thesis" else "Journal note"
    return f"{kind} · recorded before entry", True


def timeline(db, t, rows, decision_events):
    def add(label, value):
        rows.append(dict(label=label, value=value))

    params = t["entry"]["parameters"]
    times = note_times(db, t["notes"])
    notes = [
        (*note_label(times.get(n.get("note_id")), t["opened_at"]), n["text"][:500])
        for n in t["notes"]
        if n["text"]
    ]
    thesis = None
    if isinstance(params, dict):
        thesis = params.get("thesis") or params.get("rationale")
    if isinstance(thesis, str) and thesis.strip():
        add("Thesis · recorded with the decision", thesis.strip()[:500])
    elif not any(before for _, before, _ in notes):
        add("Thesis", "None timestamped before entry")
    if isinstance(params, dict):
        fields = [
            f"{k}={params[k]}"
            for k in (
                "lots",
                "quantity",
                "stop_loss",
                "target",
                "stop_loss_pct",
                "target_pct",
                "expiry",
                "strike",
                "exit_time",
            )
            if isinstance(params.get(k), (float, int, str))
        ]
        if fields:
            add("Recorded parameters", ", ".join(fields))
        planned = params.get("exit_time")
        if (
            t["closed_at"]
            and isinstance(planned, str)
            and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", planned)
        ):
            closed = t["closed_at"].astimezone(IST)
            if closed.strftime("%H:%M") > planned:
                add(
                    "Plan check",
                    f"Final fill at {closed:%H:%M} IST after recorded exit time {planned}. Check trigger and fill timing.",
                )
    ref = trade_ref(t, t["environment"])
    if ref["chart_url"]:
        rows.append(
            dict(
                label="Chart", value="Open current 5-minute chart", url=ref["chart_url"]
            )
        )
    events = list(decision_events)
    if t["entry"]["reason"]:
        add("Entry decision record", str(t["entry"]["reason"])[:300])
    for leg in t["legs"]:
        for f in leg["fills"]:
            repair = " · reassigned" if f["reassignment_id"] else ""
            events.append(
                (
                    f["at"],
                    f"{f['side']} {f['quantity']} {leg['symbol']} @ {f['price']}{repair}",
                )
            )
    for i in t["incidents"]:
        events.append((i["first_at"], f"{i['kind']} · {i['reason']}"))
    exit = t["exit"] or {}
    if exit:
        actual = f"Exit · {exit.get('reason') or 'unknown'}"
        if exit.get("level") is not None:
            actual += f" · threshold {exit['level']} · observed {exit.get('value')} {exit.get('unit') or ''}"
        events.append(
            (exit.get("triggered_at") or t["closed_at"] or t["opened_at"], actual)
        )
    context_times = [
        t["opened_at"],
        t["closed_at"],
        *(i["first_at"] for i in t["incidents"]),
    ]
    for at in list(dict.fromkeys(context_times))[:6]:
        if at:
            events.append((at, "Context · " + market_context(db, at)))
            if ref["chart_url"]:
                symbol = "NIFTY BANK" if "BANKNIFTY" in ref["chart_url"] else "NIFTY 50"
                events.append((at, prior_candle(db, symbol, at, strict=False)))
    for at, value in sorted(events, key=lambda item: item[0])[:60]:
        add(stamp(at), value)
    if len(events) > 60:
        add("Timeline", "First 60 events shown. Open Journal for all fills.")
    for label, _, value in notes:
        add(label, value)


def describe(m):
    if not m["trades"]:
        return f"No settled trades · {m['excluded']} excluded"
    return f"{m['trades']} closed · {m['wins']} winners · net ₹{m['net']:,.2f} · charges ₹{m['charges']:,.2f} · {m['excluded']} excluded"


def build(db, owner, q, now):
    # Imported here because the analyst reuses this module's helpers.
    from backend.assistant import strategy_analyst

    q, words = strategy_analyst.interpret(q, now)
    if analysis := strategy_analyst.answer(db, owner, q, words, now):
        # The analyst used this same window for the same interpreted query.
        start, end, _ = window(q, now)
        return dict(analysis, period_scope=period_scope(q.mode, start, end))
    start, end, strict = window(q, now)
    rows, warnings, refs = [], [], []
    current = previous = selected = proof = None
    priors = []
    question = q.question.lower()
    card = dict(
        title=f"{q.mode.title()} journal · {start:%d %b} – {end.astimezone(IST):%d %b}",
        as_of=end.isoformat(),
        source="Journal v3 · IST",
        rows=rows,
        warnings=warnings,
    )
    week = q.period == "week" and not q.trade_id
    divergence = bool(re.search("diverg|heavyweight|breadth", question))
    if not strict or q.trade_id:
        trades, _ = load_trades(
            db,
            environment=q.mode,
            owner=owner,
            cutoff=end,
            day_start=start
            - timedelta(days=PRIOR_DAYS if q.trade_id else 7 if week else 0),
            historical=end < now,
        )
        if q.strategy:
            trades = [
                t
                for t in trades
                if q.strategy
                in (t["strategy_id"], t["strategy_name"], t.get("idea_id"))
            ]
            if not trades and not q.trade_id:
                warnings.append(
                    f"No trade in this period matches strategy “{q.strategy}”. Check the exact name or ID."
                )
        if q.trade_id:
            selected = next(
                (
                    t
                    for t in trades
                    if t["id"] == str(q.trade_id)
                    and (not t["closed_at"] or t["closed_at"] >= start)
                ),
                None,
            )
            if not selected:
                raise ValueError("Trade unavailable in the selected journal")
            priors = prior_trades(trades, selected)
            # The longer lookback is for prior outcomes only, not for this timeline.
            if not strict:
                selected["incidents"] = [
                    i for i in selected["incidents"] if i["first_at"] >= start
                ]
            trades = [selected]
    if strict:
        warnings.append(
            "Only time-stamped decisions and prior market snapshots. Later revisions, notes, news and P&L are excluded."
        )
        if selected:
            # Link out to the current ledger, without copying mutable details into the cutoff evidence.
            ref = trade_ref(selected, q.mode)
            refs.append(
                dict(ref, label="Selected trade · current journal", chart_url=None)
            )
        summary = market_context(db, end)
        rows.append(
            dict(
                label="Prior spot", value=prior_candle(db, "NIFTY 50", end, strict=True)
            )
        )
    else:
        pool = trades
        if not selected and "straddle" in question:
            trades = [
                t for t in trades if (t["template_key"] or "").endswith("straddle")
            ]
            warnings.append("Only recorded straddle templates included.")
        if not selected and divergence:
            before = len(trades)
            trades = divergence_cohort(db, trades)
            warnings.append(
                f"Prior saved NIFTY close positive with fewer than 25/50 advancing. {before - len(trades)} nonmatches or unknown. No causal inference."
            )
        cohort = [t for t in trades if not t["closed_at"] or t["closed_at"] >= start]
        current = metrics(cohort)
        summary = describe(current)
        if (
            not selected
            and start.date() == end.astimezone(IST).date()
            and not (divergence or "straddle" in question)
        ):
            counts = daily_proposals(db, owner, q, start, end)
            rows.append(
                dict(
                    label="Saved proposals",
                    value=f"{counts.total} total · {counts.filled} with fill evidence · {counts.noop} no-op",
                )
            )
            if counts.total:
                rows.append(
                    dict(
                        label="Exceptions",
                        value=f"{counts.missing} missing fill evidence · {counts.partial} partial · {counts.refused} refused or failed",
                    )
                )
                if counts.missing or counts.partial or counts.refused:
                    summary += f" · Review proposals ({rows[-1]['value']})"
                warnings.append(
                    "Only saved proposals and recorded steps for this day. Exceptions can overlap. "
                    "Missing evidence may mean pending approval. Charges cover settled trades separately."
                )
        other = None
        if not selected and (divergence or "straddle" in question):
            matched = {t["id"] for t in cohort}
            other = (
                "Other trades in this period (condition not met or unknown)",
                [
                    t
                    for t in pool
                    if t["id"] not in matched
                    and (not t["closed_at"] or t["closed_at"] >= start)
                ],
            )
        proof = evidence(cohort, q.mode, selected=selected, priors=priors, other=other)
        if proof["excluded"]:
            rows.append(
                dict(
                    label="Excluded from returns",
                    value=" · ".join(
                        f"{n} {k}" for k, n in sorted(proof["excluded"].items())
                    ),
                )
            )
        if proof["settled"] and proof["small_sample"]:
            warnings.append(
                f"Small sample: {proof['settled']} settled. Not enough to show a pattern."
            )
        if week:
            previous = metrics(
                [t for t in trades if t["closed_at"] and t["closed_at"] < start]
            )
            rows.append(dict(label="Previous 7 days", value=describe(previous)))
        if current["trades"]:
            rows.append(
                dict(
                    label="Closed-trade drawdown",
                    value=f"₹{current['max_drawdown']:,.2f}",
                )
            )
            slip = current["slippage"]
            rows.append(
                dict(
                    label="Slippage · referenced fills",
                    value=f"₹{slip:,.2f}" if slip is not None else "No reference price",
                )
            )
        warnings.append(
            "Current ledger including corrections. Open, unresolved and unpriced trades excluded from net returns."
        )
        if selected:
            timeline(
                db,
                selected,
                rows,
                decisions(db, owner, q, start, end, strict, selected),
            )
        # Include both outcomes even when the most recent page contains only winners.
        by_id = {t["id"]: t for t in cohort}
        ordered = [
            by_id[x["trade_id"]]
            for x in (current["worst_trade"], current["best_trade"])
            if x
        ]
        ordered += sorted(cohort, key=lambda t: t["opened_at"], reverse=True)
        for t in {t["id"]: t for t in ordered}.values():
            ref = trade_ref(t, q.mode)
            refs.append(ref)
            net = t["pnl"]["net"]
            outcome = (
                f"₹{net:,.2f}"
                if t["status"] == "closed" and net is not None
                else t["status"]
            )
            rows.append(
                dict(
                    label=ref["label"],
                    value=f"{ref['date']} · {outcome}",
                    url=ref["url"],
                )
            )
            if len(refs) >= 20:
                break
    if strict or (not selected and not (divergence or "straddle" in question)):
        for at, value in decisions(db, owner, q, start, end, strict, selected):
            rows.append(dict(label=stamp(at), value=value))
            if selected and value.startswith("adjust · "):
                rows.append(
                    dict(label="Adjustment context", value=market_context(db, at))
                )
    # A question about one trade is not a question about a period.
    scope = {} if q.trade_id else dict(period_scope=period_scope(q.mode, start, end))
    return dict(
        **scope,
        summary=summary,
        card=card,
        trades=refs,
        metrics=current,
        previous=previous,
        evidence=proof,
        watch_request="Tell me if NIFTY stays green while fewer than 25 stocks advance for two consecutive five-minute checks."
        if divergence
        else f"{q.mode.title()} journal review after close",
    )


async def review(factory, owner, body, now):
    q = body if isinstance(body, JournalQuery) else JournalQuery.model_validate(body)
    if not owner or not owner.startswith("app:") or not owner[4:]:
        raise ValueError("Signed-in owner required")

    def read():
        with factory() as db:
            return build(db, owner, q, now)

    return await asyncio.to_thread(read)
