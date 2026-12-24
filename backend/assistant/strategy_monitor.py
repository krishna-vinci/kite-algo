"""Watch one scheduled strategy version, only after the owner confirms. In-app notices only.

Reads platform records and writes only assistant_watches. The existing watch loop runs the checks.
"""

from datetime import datetime, timedelta
from hashlib import sha256
import json
import re
from statistics import median

from fastapi import HTTPException
from sqlalchemy import text

from backend.assistant import store, strategy_context, watches
from backend.market.market_hours import IST

CHECKS = {
    "failed": "failed runs",
    "refused": "refused decisions and skipped runs",
    "exceptions": "daily exceptions, including failed runs and order problems",
    "performance": "runs much slower, or refused much more often, than earlier runs (not profit)",
}
MODES = dict(paper="Practice", live="Real money", dry_run="Dry run")
HELP = (
    "I can watch for failed runs, refused or skipped decisions, daily exceptions, "
    "and runs that are unusually slow or refused unusually often. "
    "Try “Notify me about failed runs”."
)
# Re-read a little, so a record saved late is not lost. Stored notice keys stop repeats.
OVERLAP = timedelta(hours=1)
PRIOR, ENOUGH, SHOWN = 20, 8, 20

_QUESTION = r"^\W*(?:why|how|what|which|who|where|when|did|do(?! not)|does|is|are|was|were|has|have)\b"
_ASK = (
    r"\b(?:notify|alert|warn|inform|ping) (?:me|us)\b|\b(?:monitor|keep an eye on|watch (?:this|the|my|it|for|out))\b"
)
_SOFT_ASK = r"\b(?:tell me|let me know) (?:if|when|whenever|about any)\b"
_PAST = r"\b(?:did|was|were|has|had|last|yesterday|today|earlier)\b"
_STOP = (
    r"\b(?:(?:stop|cancel|end|disable|remove|turn off|switch off|don['’]?t|do not|no longer)"
    r"(?: (?:the|all|this|my|any|sending|strategy))* (?:monitor\w*|watch\w*|notif\w*|alert\w*)|unwatch)\b"
)
_TOPICS = {
    "failed": r"\b(?:fail\w*|crash\w*|hung|hangs?|errors?|time[sd]? ?out|(?:not|n['’]?t) finish\w*)\b",
    "refused": r"\b(?:refus\w*|reject\w*|skip\w*|missed|blocked)\b",
    "exceptions": r"\b(?:exceptions?|problems?|issues?|(?:anything|something) (?:goes |is )?wrong)\b",
    "performance": (
        r"\b(?:slow\w*|too long|longer than (?:usual|normal|before)|deviat\w*|unusual\w*|abnormal\w*|performance)\b"
    ),
}
_ACTIONS = r"\b(?:stop|pause|exit|close|square|buy|sell|place|cancel|e-?mail|sms|whatsapp|telegram|push|restart)\b"
_OTHER = (
    r"\b(?:profits?|loss(?:es)?|p ?& ?l|pnl|drawdown|returns?|prices?|orders?|fills?|filled|trades?|positions?|"
    r"margin|enters?|entry|entries|exits|buys|sells)\b"
)
_EVERYTHING = (
    r"(?:please |can you |could you )?(?:monitor|watch|keep an eye on) (?:this|the|my|it)(?: strategy| setup)?"
    r"(?: for me)?(?: please)?"
)


def preview(question):
    """None when this is not a monitoring request. ValueError when it cannot be monitored as asked."""
    words = " ".join(question.lower().split())
    if re.search(_QUESTION, words):
        return None
    bare = re.sub(r"\bunusual\w* (?:many )?(?:refus\w*|reject\w*)|\bmore (?:refus\w*|reject\w*) than \w+", "unusual", words)
    found = [check for check, pattern in _TOPICS.items() if re.search(pattern, bare)]
    if re.search(_STOP, words):
        if found:
            raise ValueError(
                "Monitoring stops as a whole. Say “Stop monitoring”, then ask for only the checks you want."
            )
        return dict(
            kind="monitor", label="Stop monitoring this strategy in this mode.", action="stop"
        )
    if not re.search(_ASK, words) and (
        not re.search(_SOFT_ASK, words) or re.search(_PAST, words)
    ):
        return None
    if re.search(_ACTIONS, words):
        raise ValueError("Monitoring only shows notices in this app. It cannot trade, control a run or send messages.")
    if re.search(_OTHER, words):
        raise ValueError("I can’t watch prices, profit, trades or single orders here. " + HELP)
    if re.search(r"\d", re.sub(r"\b(?:version |v)\d+\b", "", words)):
        raise ValueError("I can’t use a custom limit or time. " + HELP)
    if not found and re.fullmatch(_EVERYTHING, words.strip(" .!?")):
        found = ["exceptions", "performance"]
    if not found:
        raise ValueError(HELP)
    return dict(
        kind="monitor",
        label=f"Watch this strategy’s scheduled version for: {_names(found)}. "
        "Checked about every 5 minutes, from when you confirm. "
        "Adds to any checks already on. Notices appear only in this app, and nothing is traded.",
        action="start:" + ",".join(found),
    )


def _names(checks):
    return "; ".join(CHECKS[check] for check in checks)


def _id(strategy_id, version_id, mode):
    return sha256(json.dumps(["strategy", strategy_id, version_id, mode]).encode()).hexdigest()[:32]


def _schedule(db, owner, strategy_id, account, mode, version_id=None):
    """The version now on an active schedule in this account and mode, if it is the one asked for."""
    return db.execute(
        text("""
        SELECT s.version_id, v.version FROM hosted_strategy_schedules s
        JOIN hosted_strategies h ON h.id=s.strategy_id AND h.owner_id=s.owner_id
        JOIN hosted_strategy_versions v ON v.id=s.version_id AND v.strategy_id=s.strategy_id
        WHERE s.owner_id=:owner AND s.strategy_id=:sid AND s.account_scope=:account
          AND s.execution_mode=:mode AND s.enabled AND s.manual_paused_at IS NULL
          AND h.status='active' AND (CAST(:version AS text) IS NULL OR s.version_id=:version)
    """),
        dict(owner=owner, sid=strategy_id, account=account, mode=mode, version=version_id),
    ).first()


def current(factory, owner, ctx):
    """What is being watched for this exact strategy, version and mode, or None."""
    if not watches.enabled():
        return None
    scope = ctx["scope"]
    sid, mode, version = scope["strategy_id"], scope["mode"], scope.get("version_id")
    with factory() as db:
        if not version:
            strategy = strategy_context.setup(db, owner, sid)
            row = _schedule(db, owner, sid, strategy.account, mode)
            if row is None:
                return None
            version = row.version_id
        row = db.execute(
            text("SELECT rule, paused, status FROM assistant_watches WHERE owner=:owner AND id=:id"),
            dict(owner=owner, id=_id(sid, version, mode)),
        ).first()
    if row is None:
        return None
    return f"{row.rule['label']}. {'Paused' if row.paused else row.status}."


def confirm(factory, owner, ctx, action):
    with factory.begin() as db:
        return apply_confirmed(db, owner, ctx, action)


def apply_confirmed(db, owner, ctx, action):
    """Apply an action from preview(). Call only after the owner clicks confirm."""
    scope = ctx["scope"]
    sid, mode = scope["strategy_id"], scope["mode"]
    if action == "stop":
        removed = db.execute(
            text("""
            DELETE FROM assistant_watches WHERE owner=:owner AND rule->>'skill'='strategy'
              AND rule->>'strategy_id'=:sid AND rule->>'mode'=:mode
        """),
            dict(owner=owner, sid=sid, mode=mode),
        ).rowcount
        return (
            f"Stopped monitoring this strategy in {MODES[mode]} mode."
            if removed
            else f"This strategy was not being monitored in {MODES[mode]} mode."
        )
    verb, _, names = action.partition(":")
    asked = names.split(",")
    if verb != "start" or not set(asked) <= CHECKS.keys():
        raise ValueError("That monitoring request is not valid. Ask again.")
    if not watches.enabled():
        raise ValueError("Monitoring is turned off in this app. Nothing was saved.")
    strategy = strategy_context.setup(db, owner, sid)
    row = _schedule(db, owner, sid, strategy.account, mode, scope.get("version_id"))
    if row is None:
        raise ValueError(
            f"This version has no active {MODES[mode]} schedule, so there is nothing to monitor. Nothing was saved."
        )
    stamp = store.now()
    key = dict(owner=owner, id=_id(sid, row.version_id, mode))
    old = db.execute(
        text("SELECT rule, paused FROM assistant_watches WHERE owner=:owner AND id=:id FOR UPDATE"),
        key,
    ).first()
    rule = old.rule if old and old.rule["account"] == strategy.account else {}
    checks = [c for c in CHECKS if c in asked or c in rule.get("checks", [])]
    # A check already running keeps its start, so nothing between two checks is lost.
    since = {} if not rule or old.paused else rule["since"]
    since = {c: since.get(c, stamp.isoformat()) for c in checks}
    label = f"{strategy.name} · {MODES[mode]} · v{row.version}: {_names(checks)}"
    saved = dict(
        skill="strategy", strategy_id=sid, version_id=row.version_id, mode=mode,
        account=strategy.account, checks=checks, since=since, label=label,
    )
    if rule.get("resumed") and not old.paused:
        saved["resumed"] = rule["resumed"]
    db.execute(
        text("""
        INSERT INTO assistant_watches (owner,id,rule,next_check,status)
        VALUES (:owner,:id,CAST(:rule AS jsonb),:stamp,'Waiting for first check')
        ON CONFLICT (owner,id) DO UPDATE SET rule=excluded.rule, paused=false,
            next_check=excluded.next_check, status=excluded.status
    """),
        dict(key, rule=json.dumps(saved), stamp=stamp),
    )
    return (
        f"Monitoring {label}. Checked about every 5 minutes while this version stays scheduled. "
        "Notices appear only in this app. Say “Stop monitoring” to end it."
    )


def _failures(db, scope, start):
    return db.execute(
        text(f"""
        SELECT * FROM (
            SELECT j.id, j.attempt, j.status, j.completion_state,
                   coalesce(greatest(j.completion_at, j.recovery_required_at), j.updated_at) AS ended
            FROM strategy_jobs j
            WHERE {strategy_context._JOB_SCOPE}
              AND (j.status IN ('failed','hung','recovery_required') OR j.completion_state='timeout'
                   OR (j.completion_state='exited' AND j.exit_code<>0))
        ) f WHERE ended>=:start ORDER BY ended DESC LIMIT :limit
    """),
        dict(scope, start=start, limit=SHOWN + 1),
    ).all()


def _finished(db, scope):
    """The newest finished runs. Run time is known only for finite runs that ended cleanly."""
    return db.execute(
        text(f"""
        SELECT j.id, j.attempt, j.completion_at AS ended,
               CASE WHEN j.job_kind='finite' AND j.completion_state='exited' AND j.exit_code=0
                         AND j.completion_at>j.handoff_at
                    THEN CAST(extract(epoch FROM j.completion_at-j.handoff_at) AS double precision)
               END AS seconds,
               (SELECT count(*) FROM strategy_plans p
                WHERE p.strategy_id=:sid AND p.account_id=:account
                  AND p.strategy_run_id=b.strategy_run_id AND (p.job_id IS NULL OR p.job_id=j.id)
                  AND (p.proposal_status='refused' OR EXISTS (
                      SELECT 1 FROM hosted_execution_requests r
                      WHERE r.plan_id=p.plan_id AND r.owner_id=:owner AND r.strategy_id=:sid
                        AND r.account_id=:account AND r.execution_environment=:mode
                        AND r.status='refused'))) AS refusals
        FROM strategy_jobs j {strategy_context._BOUND}
        WHERE {strategy_context._JOB_SCOPE} AND b.strategy_run_id IS NOT NULL
          AND j.status='stopped' AND j.completion_at IS NOT NULL
          AND j.completion_state IN ('exited','stop_requested')
        ORDER BY j.completion_at DESC, j.id DESC LIMIT 60
    """),
        scope,
    ).all()


def _unusual(runs, start):
    """(kind, run, message) for runs since start that beat every one of the runs before them."""
    out = []
    for i, run in enumerate(runs):
        if run.ended < start:
            break
        times = [r.seconds for r in runs[i + 1 :] if r.seconds is not None][:PRIOR]
        if run.seconds is not None and len(times) >= ENOUGH:
            usual = median(times)
            if run.seconds > max(times) and run.seconds >= max(2 * usual, usual + 60):
                out.append((
                    "slow", run,
                    f"A run took {run.seconds / 60:.1f} minutes. The {len(times)} timed runs before it "
                    f"took {usual / 60:.1f} at the median and {max(times) / 60:.1f} at most.",
                ))
        counts = [r.refusals for r in runs[i + 1 :]][:PRIOR]
        if len(counts) >= ENOUGH and run.refusals >= max(3, 2 * median(counts)) and run.refusals > max(counts):
            out.append((
                "refusals", run,
                f"A run had {run.refusals} refused proposals. The {len(counts)} runs before it "
                f"had {max(counts)} at most.",
            ))
    return out


def check(factory, job, now):
    """(status, notices) for one claimed watch. Errors propagate, so the loop retries the same period."""
    rule, owner = job["rule"], job["owner"]
    with factory() as db:
        strategy_context.read_only(db)
        try:
            strategy = strategy_context.setup(db, owner, rule["strategy_id"])
        except HTTPException as exc:
            if exc.status_code >= 500:
                raise
            return "Not monitoring: strategy or account access is unavailable", []
        mode, version = rule["mode"], rule["version_id"]
        if strategy.account != rule["account"]:
            return "Not monitoring: the strategy’s account changed", []
        active = _schedule(db, owner, strategy.id, strategy.account, mode, version)
        if active is None:
            return "Not monitoring: this version has no active schedule", []
        scope = dict(owner=owner, sid=strategy.id, account=strategy.account, mode=mode, version=version)
        checks = rule["checks"]
        resumed = rule.get("resumed")
        since = {
            c: max(datetime.fromisoformat(s) for s in (rule["since"][c], resumed) if s) for c in checks
        }
        last = job["last_check"]
        reread = last - OVERLAP if last else min(since.values())
        found, more, status = [], False, "Checked"

        def first(*names):
            return min((since[c] for c in names if c in since), default=None)

        if start := first("failed", "exceptions"):
            rows = _failures(db, scope, max(start, reread))
            more = len(rows) > SHOWN
            for row in rows[:SHOWN]:
                message = (
                    "A run reached its time limit."
                    if row.completion_state == "timeout"
                    else "A run stopped and needs recovery."
                    if row.status == "recovery_required"
                    else "A run did not finish normally."
                )
                found.append((f"failed:{row.id}:{row.attempt}", message, row.ended))
        if start := first("refused", "exceptions"):
            today = now.astimezone(IST).date()
            day = max(start, reread).astimezone(IST).date()
            if (today - day).days > 6:
                day, more = today - timedelta(days=6), True
            latest = strategy_context._job(db, scope)
            while day <= today:
                daily = strategy_context._daily(db, scope, latest, False, day, now)
                more = more or daily["truncated"]
                for item in daily["exceptions"]:
                    code, at = item["code"], item["at"]
                    wanted = first("refused", "exceptions") if code in ("refused", "run_missed") else first("exceptions")
                    if code == "job_problem" or wanted is None or at < wanted:
                        continue
                    # Orders are often open for a short while. That alone is not a problem.
                    if code in ("fill_pending", "fill_unknown") and at > now - strategy_context.GRACE:
                        continue
                    ref = item["evaluation_id"] or at.isoformat()
                    if code == "no_decision":
                        ref = day.isoformat()  # One daily count, which can grow.
                    kind = "slot" if code in ("run_missed", "run_overdue") else code
                    found.append((f"{kind}:{ref}", item["message"], at))
                day += timedelta(days=1)
        if start := first("performance"):
            runs = _finished(db, scope)
            for kind, run, message in _unusual(runs, max(start, reread)):
                found.append((f"{kind}:{run.id}:{run.attempt}", message, run.ended))
            if len(runs) <= ENOUGH:
                status = f"Checked. Comparing runs needs {ENOUGH} earlier finished runs; {len(runs)} recorded"
    if more:
        found.append((
            f"more:{now.astimezone(IST).date()}",
            "There are more problems than can be listed here. Open the strategy to see them.",
            now,
        ))
    name = f"{strategy.name} · {MODES[mode]} · v{active.version}"
    return status, [
        watches.notice(
            sha256(key.encode()).hexdigest()[:32],
            f"{name}: {message}",
            "Saved strategy records",
            now,
            [dict(label="Recorded", value=f"{at.astimezone(IST):%d %b %Y, %H:%M} IST")],
        )
        for key, message, at in found
    ]
