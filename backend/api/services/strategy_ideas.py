"""Read models for owner strategy ideas and their configured setups."""

from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import func, select, text

from backend.algo_runtime.account_scope import parse_account_scope
from backend.journaling.strategy_analytics import performance_metrics
from backend.journaling.strategy_pnl import pnl_from_trades, strategy_pnl_by_setup, sum_pnl
from backend.strategies.attribution_models import Strategy, StrategyIdea, StrategyScheduleOccurrence
from backend.strategies.models import HostedStrategy, HostedStrategySchedule, HostedStrategyVersion, StrategyJob
from backend.strategies.scheduling import next_occurrence


def lock_owner(db, owner):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:owner, 87103))"), {"owner": owner})


def idea_view(idea):
    return {key: getattr(idea, key) for key in (
        "id", "name", "kind", "structure", "notes", "status", "created_at", "updated_at",
    )}


def builder_source(version):
    return version is not None and "[options-ready-made]" in version.source and "live_refusal" in version.source


def setup_entry(params, schedule, *, legacy_one_off=False):
    if params.get("builder_entry_style") == "one_off" or legacy_one_off:
        return {"kind": "one_off"}
    if schedule is None:
        return {"kind": "one_off"} if params.get("structure") else None
    if params.get("indicator") or params.get("rsi_period"):
        return {"kind": "indicator", "schedule_kind": schedule.schedule_kind, "at": schedule.at_time}
    return {"kind": "time", "at": str(schedule.at_time)[:5]}


def _legacy_one_off(params, schedule):
    return "builder_entry_style" not in params and bool(params.get("structure") and params.get("legs")) and (
        schedule is None or (schedule.schedule_kind == "daily" and str(schedule.at_time)[:5] == "10:00")
    )


def _setup_config(schedule, job):
    job_params = dict(job.params_snapshot or {}) if job else {}
    if schedule and not schedule.enabled and job_params.get("builder_entry_style") == "one_off":
        return job_params, None
    return (dict(schedule.params_snapshot or {}) if schedule else job_params), schedule


def setup_parameters(params):
    """Configuration carried between entries. Contract selection and the tag are per trade."""
    return {
        "structure": params.get("structure"),
        "underlying": str(params.get("underlying") or "NIFTY").upper(),
        "lots": params.get("lots", 1),
        "leg_sizes": sorted(
            (leg.get("option_type", ""), leg.get("side", ""), leg.get("lots", 1))
            for leg in params.get("legs") or [] if leg.get("lots", 1) != params.get("lots", 1)
        ),
        "exits": params.get("exits"),
        "use_family_defaults": params.get("use_family_defaults", False),
        "expiry_exit_days": params.get("exit_days_before_expiry", 1),
        "stop_inr": params.get("stop_inr"),
        "target_inr": params.get("target_inr"),
        # Sending a legacy alias explicitly can select legacy exit rules even
        # when its value is null.
        "legacy_aliases": sorted(params.keys() & {"stop_inr", "target_inr"}) if params.get("exits") is not None else [],
    }


def builder_setups(db, idea):
    schedule = HostedStrategySchedule
    version, job, hosted = HostedStrategyVersion, StrategyJob, HostedStrategy
    latest_version = select(version.id).where(version.strategy_id == hosted.id).order_by(
        version.version.desc(),
    ).limit(1).correlate(hosted).scalar_subquery()
    latest_job = select(job.id).where(job.strategy_id == hosted.id).order_by(
        job.created_at.desc(), job.id.desc(),
    ).limit(1).correlate(hosted).scalar_subquery()
    rows = db.execute(
        select(hosted, version, schedule, job)
        .join(Strategy, Strategy.id == hosted.id).join(version, version.id == latest_version)
        .outerjoin(schedule, schedule.strategy_id == hosted.id).outerjoin(job, job.id == latest_job)
        .where(
            Strategy.idea_id == idea.id, Strategy.owner_id == idea.owner_id,
            Strategy.status == "active", hosted.status == "active", hosted.archived_at.is_(None),
        )
        .order_by(job.created_at.desc().nulls_last(), hosted.created_at.desc(), hosted.id)
    )
    for setup, version, schedule, job in rows:
        if not builder_source(version):
            continue
        params, schedule = _setup_config(schedule, job)
        if not params.get("structure"):
            continue
        legacy_one_off = _legacy_one_off(params, schedule)
        yield setup, {
            **setup_parameters(params), "entry": setup_entry(params, schedule, legacy_one_off=legacy_one_off),
            "execution_mode": setup.default_execution_mode, "account_scope": setup.default_account_scope,
        }


def setup_label(profile, existing):
    base = min(existing, key=lambda row: sum(row[key] != value for key, value in profile.items()), default={})
    label = [profile["underlying"]]
    entry = profile["entry"]
    if entry != base.get("entry"):
        if entry.get("at"):
            label.append(entry["at"])
        elif base:
            label.append("one-off")
    exits = profile["exits"] or {}
    previous = base.get("exits") or {}
    if profile["exits"] != base.get("exits"):
        if exits.get("time_exit") != previous.get("time_exit"):
            label.append(f"time exit {exits['time_exit']}" if exits.get("time_exit") else "carry")
        else:
            formats = {
                "premium_target_pct": "target {:g}%", "premium_stop_pct": "stop {:g}%",
                "index_lower": "index below {:g}", "index_upper": "index above {:g}",
                "max_loss_inr": "loss cap ₹{:g}", "mtm_stop_inr": "stop ₹{:g}", "mtm_target_inr": "target ₹{:g}",
            }
            label.append(next((
                fmt.format(exits[key]) for key, fmt in formats.items()
                if exits.get(key) is not None and exits[key] != previous.get(key)
            ), "custom exits"))
    if profile["lots"] != base.get("lots", 1) or profile["leg_sizes"] != base.get("leg_sizes", []):
        lots = profile["lots"]
        label.append(f"{lots} {'lot' if lots == 1 else 'lots'}")
    if base and profile["execution_mode"] != base["execution_mode"]:
        label.append("real" if profile["execution_mode"] == "live" else "practice")
    elif base and profile["account_scope"] != base["account_scope"]:
        label.append(profile["account_scope"])
    return " · ".join(label)


def next_run_at(schedule, *, now):
    if not schedule or not schedule.enabled or schedule.manual_paused_at is not None:
        return None
    names = (
        "id", "strategy_id", "schedule_kind", "at_time", "window_end", "interval_minutes", "start_offset_min",
        "stop_offset_min", "exchange", "timezone", "day_of_month", "weekday", "calendar_dates",
    )
    occurrence = next_occurrence({key: getattr(schedule, key) for key in names}, now=now)
    return occurrence.due_at if occurrence else None


def _switched_on(strategy, hosted):
    return strategy.status == "active" and (hosted is None or hosted.status == "active")


def _setup_state(strategy, hosted, schedule, *, opened, waiting, busy):
    if strategy.status == "archived" or (hosted and hosted.archived_at and not opened):
        return "archived"
    if opened:
        return "open"
    if waiting:
        return "waiting"
    if busy:
        return "running"
    if not _switched_on(strategy, hosted) or (schedule and (not schedule.enabled or schedule.manual_paused_at)):
        return "paused"
    return "idle"


def _missed_run(schedule, job, occurrence, mode):
    """The latest due run of this book did not start. Market closures and interval slots are not a problem."""
    from backend.platform.reason_text import reason_text

    if not schedule or not occurrence or schedule.execution_mode != mode or schedule.schedule_kind == "interval" or (
        not schedule.enabled or schedule.manual_paused_at or occurrence.status not in {"skipped", "expired"}
    ):
        return None
    reason = occurrence.skip_reason or ""
    if reason.startswith("market_") or reason == "schedule_changed" or (job and job.created_at > occurrence.due_at):
        return None
    return reason_text(reason, fallback="A scheduled run did not start.")


def _setup_attention(*, switched_on, opened, unknown, block, job, mode, missed):
    """One cause the owner should look at, most dangerous first."""
    from backend.platform.strategy_overview import _ACTION_TEXT

    crashed = job is not None and job.execution_mode == mode and (
        job.status in {"failed", "hung"}
        or job.status == "recovery_required" and job.recovery_required_at is not None and job.reconciled_at is None
    )
    if unknown:
        code, reason = "ORDER_OUTCOME_UNKNOWN", _ACTION_TEXT["ORDER_OUTCOME_UNKNOWN"]
    elif crashed and opened:
        code, reason = "FAILED_WITH_OPEN_POSITION", _ACTION_TEXT["FAILED_WITH_OPEN_POSITION"]
    elif block and block[0]:
        code, reason = "APPROVAL_STALE", block[1]
    elif crashed and switched_on:
        code, reason = "RUN_FAILED", "The last run did not finish cleanly. Check it before the next run."
    elif missed and switched_on:
        code, reason = "RUN_MISSED", missed
    else:
        return None
    return {"code": code, "text": reason}


def _setup_mode(strategy, hosted):
    if hosted:
        return hosted.default_execution_mode
    try:
        return parse_account_scope(strategy.account_scope).mode
    except ValueError:
        return None


def _activity(idea, setups):
    states = {item[0]["state"] for item in setups}
    open_count = sum(item[3] for item in setups)
    state = "idle"
    if idea.status == "archived":
        state = "archived"
    elif open_count:
        state = "open"
    elif "waiting" in states:
        state = "waiting"
    elif "running" in states:
        state = "running"
    elif states and states <= {"paused", "archived"}:
        state = "paused"
    return {
        "setup_count": len(setups), "open_run_count": open_count, "state": state,
        "approvals_waiting": sum(item[0]["needs_approval"] for item in setups),
        "needs_attention": sum(item[0]["attention"] is not None for item in setups),
    }


def _book_summary(idea, setups):
    active = [pnl["as_of"] for _, pnl, trades, *_ in setups
              if any(trade["status"] in {"open", "unreconciled"} for trade in trades)]
    # An open book is only as current as its oldest contributing mark.
    as_of = max((item[1]["as_of"] for item in setups if item[1]["as_of"]), default=None)
    if active:
        as_of = min(active) if None not in active else None
    today = sum_pnl(item[1]["today"] for item in setups)
    total = sum_pnl(item[1]["total"] for item in setups)
    authority = {item[0]["authorization_mode"] for item in setups}
    return {
        **_activity(idea, setups), "as_of": as_of,
        "sole_setup_id": setups[0][0]["id"] if len(setups) == 1 else None,
        # Setups that differ have no single answer. Each setup reports its own.
        "authorization_mode": next(iter(authority)) if len(authority) == 1 else None,
        "pnl_today": today, "pnl_total": total,
        "pnl_at_start": total - today if total is not None and today is not None else None,
    }


def read_ideas(db, owner, ideas, *, detail=False, now=None):
    from backend.platform.owner_views import _latest_per_strategy
    from backend.platform.strategy_overview import open_requests, paused_text

    if not ideas:
        return []
    now = now or datetime.now(timezone.utc)
    ids = [idea.id for idea in ideas]
    rows = db.execute(
        select(Strategy, HostedStrategy, HostedStrategySchedule)
        .outerjoin(HostedStrategy, HostedStrategy.id == Strategy.id)
        .outerjoin(HostedStrategySchedule, HostedStrategySchedule.strategy_id == Strategy.id)
        .where(Strategy.owner_id == owner, Strategy.idea_id.in_(ids))
        .order_by(Strategy.name, Strategy.id)
    ).all()
    setup_ids = [row[0].id for row in rows]
    rank = func.row_number().over(
        partition_by=StrategyJob.strategy_id, order_by=(StrategyJob.created_at.desc(), StrategyJob.id.desc()),
    )
    jobs = select(
        StrategyJob.id, StrategyJob.strategy_id, StrategyJob.params_snapshot, StrategyJob.created_at, StrategyJob.status,
        StrategyJob.execution_mode, StrategyJob.recovery_required_at, StrategyJob.reconciled_at,
        rank.label("rank"),
    ).where(StrategyJob.strategy_id.in_(setup_ids)).subquery()
    latest = {job.strategy_id: job for job in db.execute(select(jobs).where(jobs.c.rank == 1))}
    approvals, blocked, unknown = open_requests(db, owner, setup_ids, {sid: job.id for sid, job in latest.items()}, now)
    occurrences = _latest_per_strategy(
        db, StrategyScheduleOccurrence, StrategyScheduleOccurrence.due_at, [row[0].id for row in rows if row[2]],
    )
    modes = {_setup_mode(strategy, hosted) for strategy, hosted, _ in rows}
    by_mode = {mode: strategy_pnl_by_setup(
        db, owner=owner, environment=mode, now=now, idea_id=ids[0] if len(ids) == 1 else None,
        summary_only=True,
    ) for mode in modes if mode in {"paper", "live"}}
    empty_pnl = pnl_from_trades([], [])
    grouped = defaultdict(list)
    for strategy, hosted, schedule in rows:
        sid = strategy.id
        mode = _setup_mode(strategy, hosted)
        job = latest.get(sid)
        params, schedule = _setup_config(schedule, job)
        open_runs = []
        pnl, trades = by_mode.get(mode, {}).get(sid, (empty_pnl, []))
        for trade in trades:
            if trade["status"] == "open":
                open_runs.append({
                    "id": trade["id"], "option_run_id": trade["option_run_id"],
                    "opened_at": trade["opened_at"], "net": trade["pnl"]["net"],
                })
        request = approvals.get((sid, mode))
        block = blocked[sid].get(request.request_id) if request else None
        waiting = request is not None and not (block and block[0])
        state = _setup_state(
            strategy, hosted, schedule, opened=open_runs, waiting=waiting,
            busy=job is not None and job.execution_mode == mode
            and job.status in {"queued", "starting", "running", "fencing"},
        )
        archived = state == "archived"
        one_off = _legacy_one_off(params, schedule)
        switched_on = _switched_on(strategy, hosted)
        setup = {
            "id": sid, "state": state, "mode": mode,
            "needs_approval": waiting and not archived,
            "attention": None if archived else _setup_attention(
                switched_on=switched_on, opened=open_runs, unknown=(sid, mode) in unknown, block=block, job=job, mode=mode,
                missed=None if one_off else _missed_run(schedule, job, occurrences.get(sid), mode),
            ),
            "state_reason": paused_text(switched_on) if state == "paused" else None,
            "authorization_mode": hosted.authorization_mode if hosted else None,
        }
        metrics = None
        if detail:
            underlying = params.get("underlying") or next((
                trade["index"]["symbol"] for trade in reversed(trades) if trade["index"]["symbol"]
            ), None)
            entry = setup_entry(params, schedule, legacy_one_off=one_off)
            metrics = performance_metrics(trades)
            setup.update(
                label=strategy.name, underlying=underlying, entry=entry, exits=params.get("exits"),
                lots=params.get("lots"), trades=metrics["trades"],
                pnl_today=pnl["today"], pnl_total=pnl["total"], as_of=pnl["as_of"],
                win_rate=metrics["win_rate"], net=metrics["net"],
                open_run=max(open_runs, key=lambda run: run["opened_at"], default=None),
                next_run_at=next_run_at(schedule, now=now)
                if not open_runs and (entry or {}).get("kind") != "one_off" else None,
            )
        grouped[strategy.idea_id].append((setup, pnl, trades, len(open_runs), job.created_at if job else None, metrics))
    results = []
    for idea in ideas:
        setups = grouped[idea.id]
        trades = [trade for row in setups for trade in row[2]]
        books = []
        for mode in ("live", "paper"):
            members = [item for item in setups if item[0]["mode"] == mode]
            if members:
                books.append({"mode": mode, **_book_summary(idea, members)})
        # Old clients must never show a combined amount for two different books.
        scoped = len(books) == 1 and books[0]["setup_count"] == len(setups)
        performance = performance_metrics(trades) if scoped or not setups else None
        row = {
            **idea_view(idea), **_activity(idea, setups), "books": books,
            "sole_setup_id": setups[0][0]["id"] if scoped and len(setups) == 1 else None,
            "pnl_today": books[0]["pnl_today"] if scoped else None,
            "pnl_total": books[0]["pnl_total"] if scoped else None,
            "win_rate": performance["win_rate"] if scoped else None,
        }
        if detail:
            row = {
                "idea": row, "setups": [setup[0] for setup in setups], "performance": performance,
                "compare": [{
                    "setup_id": setup[0]["id"],
                    **{key: setup[5][key] for key in (
                        "trades", "wins", "win_rate", "net", "expectancy", "max_drawdown", "equity_curve",
                    )},
                } for setup in setups],
            }
        last_launch = max((setup[4] for setup in setups if setup[4]), default=None)
        results.append((row, last_launch))
    if detail:
        return [row for row, _ in results]
    return [row for row, _ in sorted(
        results, key=lambda pair: (-(pair[1].timestamp() if pair[1] else 0), pair[0]["name"].casefold()),
    )]
