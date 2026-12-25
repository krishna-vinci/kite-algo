"""Journal v3 read models and durable daily review."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from uuid import UUID

from sqlalchemy import text

from backend.broker_api.core.timestamps import IST, parse_kite_timestamp
from backend.journaling.periods import day_bounds_utc
from backend.journaling.repositories.strategy_trades import _rows, load_strategy_evidence
from backend.journaling.strategy_analytics import day_summary, performance_metrics, strategy_comparison
from backend.journaling.strategy_incidents import collect_incidents
from backend.journaling.strategy_replay import fold_episodes, local_day, trade_view


ENVIRONMENTS = ("live", "paper")


def _utcnow():
    return datetime.now(timezone.utc)


def review_refresh_due(now, previous, interval):
    if previous is None or now - previous >= interval:
        return True
    close = datetime.combine(local_day(now), time(15, 30), tzinfo=IST)
    return previous < close <= now


def _evidence(db, runs, workers, cutoff, *, mark_runs, observations):
    args = {"option_runs": list(runs), "workers": list(workers), "cutoff": cutoff}
    marks = defaultdict(list)
    if mark_runs and observations:
        args["mark_runs"] = list(mark_runs)
        # P&L needs the last priced mark. Full trade views also need the path
        # for drawdown and index movement, including index-only observations.
        query = """
            SELECT o.* FROM unnest(CAST(:mark_runs AS text[])) AS r(id)
            CROSS JOIN LATERAL (
                SELECT * FROM public.journal_v3_protection_observations
                WHERE option_run_id = r.id AND observed_at <= :cutoff AND mtm IS NOT NULL
                ORDER BY observed_at DESC LIMIT 1
            ) o
        """ if observations == "latest" else """
            SELECT * FROM public.journal_v3_protection_observations
            WHERE option_run_id = ANY(:mark_runs) AND observed_at <= :cutoff
            ORDER BY observed_at
        """
        for row in _rows(db, query, args):
            marks[row["option_run_id"]].append(row)
    triggers = defaultdict(list)
    if not workers and not runs:
        return marks, triggers
    for row in _rows(db, """
        SELECT * FROM public.journal_v3_protection_triggers
        WHERE (option_run_id = ANY(:option_runs) OR worker_run_id = ANY(:workers))
          AND triggered_at <= :cutoff ORDER BY triggered_at
    """, args):
        triggers[row["option_run_id"] or row["worker_run_id"]].append(row)
    # Existing runs may have a durable current trigger from before the migration.
    for row in _rows(db, """
        SELECT strategy_run_id, runtime_state_json -> 'backend_protection_state' AS state,
               runtime_state_json -> 'backend_protection' AS configuration
        FROM public.algo_worker_runs WHERE strategy_run_id = ANY(:workers)
    """, args):
        state = row["state"] or {}
        at = parse_kite_timestamp(state.get("exit_claimed_at") or state.get("triggered_at"))
        key = (state.get("details") or {}).get("option_run_id") or row["strategy_run_id"]
        if state.get("triggered_rule") and at and at <= cutoff and not triggers[key]:
            triggers[key].append({"state": state, "configuration": row["configuration"], "triggered_at": at})
    return marks, triggers


def _identities(db, account, environment, trades, *, persist):
    stored = _rows(db, """
        SELECT trade_key, trade_id FROM public.journal_v3_trade_ids
        WHERE account_id = :account AND environment = :environment
    """, {"account": account, "environment": environment})
    by_key = {row["trade_key"]: str(row["trade_id"]) for row in stored}
    reserved = set(by_key.values())
    all_ids = [row["trade_id"] for row in stored]
    aliases = defaultdict(set)
    prior_keys = {str(row["trade_id"]): row["trade_key"] for row in stored}
    if all_ids:
        for row in _rows(db, """
            SELECT trade_id, episode_id FROM public.journal_v3_episode_links WHERE trade_id = ANY(:ids)
        """, {"ids": all_ids}):
            aliases[str(row["trade_id"])].add(str(row["episode_id"]))
    active_keys = {trade["_key"] for trade in trades}
    assigned = set()
    for trade in sorted(trades, key=lambda trade: (trade["opened_at"], trade["_key"])):
        key = trade["_key"]
        legacy_ids = trade.pop("_episode_ids")
        trade_id = by_key.get(key)
        if trade_id is None and not trade["option_run_id"]:
            trade_id = next((
                prior_id for prior_id, episode_ids in sorted(aliases.items())
                if prior_id not in assigned and prior_keys[prior_id] not in active_keys
                   and prior_keys[prior_id].startswith(f"code:{trade['strategy_id']}:")
                   and episode_ids.intersection(legacy_ids)
            ), None)
        if trade_id is None:
            trade_id = next((i for i in legacy_ids if i not in reserved and i not in assigned), trade["id"])
        trade["id"] = trade_id
        if not trade["option_run_id"]:
            trade["position_episode_id"] = trade_id
        assigned.add(trade_id)
        aliases[trade_id].update(legacy_ids)
        if persist:
            args = {"environment": environment, "account": account, "key": key, "id": UUID(trade_id)}
            if trade_id in prior_keys and prior_keys[trade_id] != key:
                db.execute(text("UPDATE public.journal_v3_trade_ids SET trade_key = :key WHERE trade_id = :id"), args)
            else:
                db.execute(text("""
                    INSERT INTO public.journal_v3_trade_ids (environment, account_id, trade_key, trade_id)
                    VALUES (:environment, :account, :key, :id)
                    ON CONFLICT (environment, account_id, trade_key) DO NOTHING
                """), args)
            for legacy_id in legacy_ids:
                db.execute(text("""
                    INSERT INTO public.journal_v3_episode_links VALUES (:id, :legacy_id) ON CONFLICT DO NOTHING
                """), {**args, "legacy_id": UUID(legacy_id)})
    return aliases


def _notes(db, aliases, trades):
    ids = sorted({UUID(i) for trade in trades for i in aliases[trade["id"]]})
    if not ids:
        return
    notes = defaultdict(list)
    for row in _rows(db, """
        SELECT e.id AS episode_id, NULL AS note_id, e.notes AS body FROM public.journal_episodes e
        WHERE id = ANY(:ids)
        UNION ALL
        SELECT n.episode_id, n.id AS note_id, n.body_markdown
        FROM public.journal_notes n WHERE n.episode_id = ANY(:ids) AND n.archived_at IS NULL
        ORDER BY episode_id, note_id NULLS FIRST
    """, {"ids": ids}):
        notes[str(row["episode_id"])].append({
            "episode_id": str(row["episode_id"]), "note_id": str(row["note_id"]) if row["note_id"] else None,
            "text": row["body"],
        })
    for trade in trades:
        trade["notes"] = [note for i in sorted(aliases[trade["id"]]) for note in notes.get(i, ())]


def _scope_lock(db):
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('journal_v3_projection'))"))


def load_trades(
    db, *, environment, cutoff, owner=None, strategy_id=None, idea_id=None,
    day_start=None, historical=False, persist=False, observations=True, open_costs=None, open_costs_by_setup=None,
    include_worker_ids=False,
):
    trades, incidents = [], []
    if persist:
        _scope_lock(db)
    for account, strategies, runs, plans, fills, positions, changes in load_strategy_evidence(
        db, environment=environment, cutoff=cutoff, owner=owner, strategy_id=strategy_id, idea_id=idea_id,
        pnl_summary=observations == "latest" and day_start is None and not persist,
    ):
        if open_costs_by_setup is not None:
            # Keep known empty books distinct from unlinked legacy strategies.
            for sid in strategies:
                open_costs_by_setup[sid] = {}
        folded = fold_episodes(fills, changes, cutoff)
        capacity = defaultdict(int)
        for episode in folded:
            for key, pos in episode.open_positions.items():
                capacity[(key, pos.quantity > 0)] += abs(pos.quantity)
                if episode.option_run_id is None:
                    if open_costs is not None:
                        open_costs[key] = round(float(pos.average), 4)
                    if open_costs_by_setup is not None:
                        open_costs_by_setup[episode.strategy_id][key] = round(float(pos.average), 4)
        workers = {fill["worker_run"] for fill in fills if fill["worker_run"]}
        workers.update(run["worker_run_id"] for run in runs.values() if run["worker_run_id"])
        mark_runs = {
            episode.option_run_id for episode in folded
            if episode.option_run_id in runs and (
                episode.closed_at is None or (
                    observations != "latest" and (day_start is None or episode.closed_at >= day_start)
                )
            )
        }
        marks, triggers = _evidence(
            db, runs, workers, cutoff, mark_runs=mark_runs, observations=observations,
        )
        account_trades = []
        for episode in folded:
            run_id = episode.option_run_id
            trigger_keys = {fill["worker_run"] for fill in episode.fills if fill["worker_run"]}
            if run_id:
                # Protection triggers carry option_run_id when it is known, but a
                # pre-migration or code-protection state is keyed by its worker run.
                trigger_keys.add(run_id)
            applicable = sorted(
                (event for key in trigger_keys for event in triggers.get(key, ())),
                key=lambda event: event["triggered_at"],
            )
            account_trades.append(trade_view(
                episode, account=account, strategy=strategies[episode.strategy_id], environment=environment,
                run=runs.get(run_id), plans=plans, positions=positions, capacity=capacity,
                observations=marks.get(run_id, ()), triggers=applicable, cutoff=cutoff, historical=historical,
            ))
        aliases = _identities(db, account, environment, account_trades, persist=persist)
        archived = {
            str(row["trade_id"]) for row in _rows(db, """
                SELECT a.trade_id FROM public.journal_v3_archives a
                JOIN public.journal_v3_trade_ids t USING (trade_id)
                WHERE t.account_id = :account AND t.environment = :environment
            """, {"account": account, "environment": environment})
        }
        account_trades = [trade for trade in account_trades if trade["id"] not in archived]
        if day_start is not None:
            account_trades = [trade for trade in account_trades if trade["closed_at"] is None or trade["closed_at"] >= day_start]
            _notes(db, aliases, account_trades)
            account_incidents = collect_incidents(
                db, account=account, environment=environment, strategies=strategies,
                runs=runs, start=day_start, end=cutoff,
            )
            incidents.extend(account_incidents)
            for trade in account_trades:
                trade["incidents"] = [
                    incident for incident in account_incidents if incident["strategy_id"] == trade["strategy_id"]
                    and incident["option_run_id"] == trade["option_run_id"]
                ]
        for trade in account_trades:
            trade.pop("_key")
            if not include_worker_ids:
                trade.pop("_worker_ids")
        trades.extend(account_trades)
    return trades, sorted(incidents, key=lambda incident: incident["first_at"])


def _narrative(summary, trades, incidents):
    outcomes = ", ".join(
        f"{reason.replace('_', ' ')} {item['trades']}" for reason, item in sorted(summary["by_exit_reason"].items())
    ) or "none"
    groups = defaultdict(int)
    for incident in incidents:
        groups[incident["kind"].replace("_", " ")] += 1
    events = ", ".join(f"{count} {kind}" for kind, count in sorted(groups.items())) or "none"
    carry = ", ".join(trade["strategy_name"] for trade in trades if trade["status"] == "open") or "none"
    unresolved = sum(trade["status"] == "unreconciled" for trade in trades)
    text_value = (
        f"Closed trades {summary['closed']} with ₹{summary['net']:,.2f} net P&L. "
        f"Exit reasons include {outcomes}. Recorded incidents include {events}. "
        f"Positions carried include {carry}."
    )
    if unresolved:
        text_value += f" Position evidence is incomplete for {unresolved} trades."
    return text_value


class StrategyJournal:
    def __init__(self, session_factory=None, *, clock=_utcnow):
        if session_factory is None:
            from backend.app.database import SessionLocal

            session_factory = SessionLocal
        self.session_factory = session_factory
        self.clock = clock

    def _day_data(self, db, owner, environment, day, now, *, persist=False):
        start, end = day_bounds_utc(day)
        cutoff = min(now, end - timedelta(microseconds=1))
        trades, incidents = load_trades(
            db, owner=owner, environment=environment, cutoff=cutoff, day_start=start,
            historical=local_day(now) > day, persist=persist,
        ) if cutoff >= start else ([], [])
        trades.sort(key=lambda trade: (trade["status"] != "closed", trade["opened_at"], trade["id"]))
        summary = day_summary(trades)
        return summary, trades, incidents, _narrative(summary, trades, incidents)

    def day(self, *, owner, environment, day):
        now = self.clock()
        with self.session_factory() as db:
            summary, trades, incidents, narrative = self._day_data(db, owner, environment, day, now)
            review = db.execute(text("""
                SELECT as_of, narrative FROM public.journal_v3_reviews
                WHERE owner_id = :owner AND environment = :environment AND trading_date = :day
            """), {"owner": owner, "environment": environment, "day": day}).mappings().one_or_none()
        return {
            "environment": environment, "date": day, "as_of": now, "summary": summary,
            "trades": trades, "incidents": incidents,
            "review": {"status": "final", "as_of": review["as_of"], "text": review["narrative"]} if review else
                      {"status": "preview", "as_of": now, "text": narrative},
        }

    def performance(self, *, owner, environment, start, end, strategy_id=None, group="strategy"):
        if start > end:
            raise ValueError("from must be on or before to")
        now = self.clock()
        _, end_at = day_bounds_utc(end)
        cutoff = min(now, end_at - timedelta(microseconds=1))
        with self.session_factory() as db:
            idea = strategy_id and db.scalar(text("""
                SELECT id FROM public.strategy_ideas WHERE id = :id AND owner_id = :owner
            """), {"id": strategy_id, "owner": owner})
            trades, _ = load_trades(
                db, owner=owner, environment=environment, strategy_id=None if idea else strategy_id,
                idea_id=idea or None,
                cutoff=cutoff, historical=end < local_day(now), observations=False,
            )
        selected = [trade for trade in trades if trade["closed_at"] and start <= local_day(trade["closed_at"]) <= end]
        result = {"environment": environment, "from": start, "to": end, "as_of": now}
        if strategy_id:
            return {**result, "strategy_id": strategy_id, "metrics": performance_metrics(selected)}
        return {**result, "group": group, **strategy_comparison(selected, group)}

    def refresh_review(self, db, *, owner, environment, day, now):
        _, _, _, narrative = self._day_data(db, owner, environment, day, now, persist=True)
        db.execute(text("""
            INSERT INTO public.journal_v3_reviews (owner_id, environment, trading_date, as_of, narrative)
            VALUES (:owner, :environment, :day, :now, :narrative)
            ON CONFLICT (owner_id, environment, trading_date) DO UPDATE
                SET as_of = EXCLUDED.as_of, narrative = EXCLUDED.narrative
                WHERE journal_v3_reviews.narrative IS DISTINCT FROM EXCLUDED.narrative
                  AND journal_v3_reviews.as_of <= EXCLUDED.as_of
        """), {"owner": owner, "environment": environment, "day": day, "now": now, "narrative": narrative})

    def maintain(self, *, now, previous):
        today = local_day(now)
        with self.session_factory() as db, db.begin():
            if db.get_bind().dialect.name != "postgresql" or not db.scalar(
                text("SELECT to_regclass('public.journal_v3_reviews')")
            ):
                return
            _scope_lock(db)
            owners = db.execute(text("SELECT DISTINCT owner_id FROM public.strategies WHERE owner_id LIKE 'app:%'")).scalars().all()
            if not owners:
                return
            last = previous or now - timedelta(days=1)
            for environment in ENVIRONMENTS:
                for owner in owners:
                    days = _review_dates(db, owner, environment, last, now)
                    if now.astimezone(IST).time() >= time(15, 30) and _trading_day(db, today):
                        days.add(today)
                    for day in sorted(days):
                        self.refresh_review(db, owner=owner, environment=environment, day=day, now=now)
                    if today not in days:
                        load_trades(db, owner=owner, environment=environment, cutoff=now, persist=True, observations=False)

    def archive(self, *, owner, environment, trade_id, reason):
        now = self.clock()
        with self.session_factory() as db, db.begin():
            trades, _ = load_trades(db, owner=owner, environment=environment, cutoff=now, persist=True)
            trade = next((trade for trade in trades if trade["id"] == trade_id), None)
            if trade is None:
                raise LookupError("Trade not found")
            if trade["status"] not in ("closed", "cancelled") or local_day(trade["closed_at"]) >= local_day(now):
                raise ValueError("Only prior-day closed or cancelled trades can be archived")
            db.execute(text("""
                INSERT INTO public.journal_v3_archives (trade_id, actor, reason)
                VALUES (:trade, :owner, :reason) ON CONFLICT DO NOTHING
            """), {"trade": UUID(trade_id), "owner": owner, "reason": reason})
        return {"trade_id": trade_id, "status": "archived"}


def _trading_day(db, day):
    sessions = _rows(db, """
        SELECT DISTINCT ON (exchange, segment) session_type
        FROM public.exchange_calendar_sessions
        WHERE exchange IN ('NSE', 'BSE', 'MCX') AND session_date = :day AND verified
        ORDER BY exchange, segment, calendar_version DESC
    """, {"day": day})
    return any(row["session_type"] in ("REGULAR", "SPECIAL") for row in sessions)


def _review_dates(db, owner, environment, previous, now):
    today = local_day(now)
    days = set()
    since = max(local_day(previous), today - timedelta(days=14))
    for offset in range((today - since).days):
        day = since + timedelta(days=offset)
        if _trading_day(db, day):
            days.add(day)
    evidence = _rows(db, """
        SELECT min(trading_date) AS earliest FROM (
            SELECT f.trading_date FROM public.journal_v3_fill_activity f
            WHERE f.environment = :environment AND f.changed_at > :previous
              AND EXISTS (SELECT 1 FROM public.strategies s WHERE s.owner_id = :owner AND s.account_scope = f.account_id)
            UNION ALL
            SELECT (f.fill_timestamp AT TIME ZONE 'Asia/Kolkata')::date FROM public.journal_fill_reassignments c
            JOIN public.order_trade_fills f USING (account_id, trade_id)
            WHERE :environment = 'live' AND c.created_at > :previous AND c.actor = :owner
            UNION ALL
            SELECT (f.fill_timestamp AT TIME ZONE 'Asia/Kolkata')::date FROM public.journal_execution_facts f
            JOIN public.journal_execution_environments e ON e.id = f.environment_id
            WHERE e.mode = :environment AND f.created_at > :previous
              AND EXISTS (SELECT 1 FROM public.strategies s WHERE s.owner_id = :owner AND s.account_scope = e.account_scope)
        ) evidence
    """, {"previous": previous - timedelta(minutes=10), "environment": environment, "owner": owner})[0]["earliest"]
    if evidence is not None and evidence < today:
        days.add(evidence)
        days.update(row["trading_date"] for row in _rows(db, """
            SELECT trading_date FROM public.journal_v3_reviews
            WHERE owner_id = :owner AND environment = :environment AND trading_date >= :early AND trading_date < :today
        """, {"owner": owner, "environment": environment, "early": evidence, "today": today}))
    return days
