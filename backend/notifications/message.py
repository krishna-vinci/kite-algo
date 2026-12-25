"""Alert message building: default explainable template + user override.

`build_message` renders the human-facing (subject, body) for one alert
occurrence. Default formatting follows spec F11/F3: a stable, explainable
summary carrying rule, symbol, evidence, event time (IST and UTC) and the
event id (E-22 dedup-by-eye). A user template may override the body with a
fixed placeholder set — ``${symbol}``, ``${level}``, ``${ltp}``, ``${time}``,
``${rule}``, ``${event_id}`` — unknown/missing values render as ``-``.

Both parts are hard-capped (E-14): subject <= 120 chars, body <= 3800 chars
with a ``…[truncated]`` marker, so provider limits are never the failure mode.

No redis/sqlalchemy/httpx needed here.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Optional, Tuple

from backend.alerts.explain import explain_evidence

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), name="IST")
SUBJECT_MAX = 120
BODY_MAX = 3800
TRUNCATION_MARKER = "…[truncated]"

_PLACEHOLDER_RE = re.compile(r"\$\{(\w+)\}")

# Placeholders resolvable from the alert context; anything else renders as "-".
_CONTEXT_KEYS = ("symbol", "rule", "event_id")


def _as_utc(moment: dt.datetime) -> dt.datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def format_event_time(moment: dt.datetime) -> Tuple[str, str]:
    """Return (IST string, UTC string) in the fixed display formats."""
    utc = _as_utc(moment)
    ist = utc.astimezone(IST)
    ist_str = ist.strftime("%Y-%m-%d %H:%M:%S IST")
    utc_str = utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    return ist_str, utc_str


def build_message(
    *,
    rule_name: str,
    instrument_key: str,
    evidence: dict,
    fired_at: dt.datetime,
    template: Optional[str] = None,
    event_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Build (subject, body) for a fired alert occurrence."""
    instrument_key = instrument_key.partition(" #")[0]
    subject = _cap_subject(f"[Alert] {rule_name}: {instrument_key}")
    ist_str, utc_str = format_event_time(fired_at)

    if template and evidence.get("message_kind") not in ("contract_expired", "position_closed"):
        body = _render_template(
            template,
            rule_name=rule_name,
            instrument_key=instrument_key,
            evidence=evidence,
            event_id=event_id,
            ist_str=ist_str,
        )
    else:
        body = _default_body(
            rule_name=rule_name,
            instrument_key=instrument_key,
            evidence=evidence,
            event_id=event_id,
            ist_str=ist_str,
            utc_str=utc_str,
        )
    if event_id is not None and str(event_id) not in body:
        body = f"{body}\nevent_id: {event_id}"
    return subject, _cap_body(body, event_id=event_id)


def _default_body(
    *,
    rule_name: str,
    instrument_key: str,
    evidence: dict,
    event_id: Optional[str],
    ist_str: str,
    utc_str: str,
) -> str:
    explained = explain_evidence(evidence)
    if explained["reasons"]:
        lines = [f"{instrument_key.partition(':')[2] or instrument_key}", *explained["reasons"]]
        lines += [explained["basis"], f"rule: {rule_name}", f"time: {ist_str}"]
        lines.append(f"event_id: {event_id if event_id is not None else '-'}")
        return "\n".join(line for line in lines if line)
    values = " ".join(f"{key}={evidence[key]}" for key in sorted(evidence))
    lines = [
        f"rule: {rule_name}",
        f"symbol: {instrument_key}",
        f"values: {values}",
    ]
    if "condition" in evidence:
        lines.append(f"condition: {evidence['condition']}")
    if "timeframe" in evidence:
        lines.append(f"timeframe: {evidence['timeframe']}")
    lines.append(f"time: {ist_str} ({utc_str})")
    lines.append(f"event_id: {event_id if event_id is not None else '-'}")
    return "\n".join(lines)


def build_screener_message(
    *,
    screener_name: str,
    evidence: dict,
    event_id: Optional[str],
    ist_str: str,
    utc_str: str,
    instrument_key: str,
) -> Tuple[str, str]:
    """Screener attachment notification: explains the screener, the trigger
    and action, the symbol's ranks/values, the run time and data freshness."""
    subject = _cap_subject(f"[Screener] {screener_name}: {instrument_key}")
    lines = [
        f"screener: {screener_name}",
        f"trigger: {evidence.get('trigger', '-')} ({evidence.get('action', '-')})",
        f"symbol: {instrument_key}",
    ]
    rank = evidence.get("rank")
    prev_rank = evidence.get("prev_rank")
    if rank is not None:
        rank_line = f"rank: {rank}"
        if prev_rank is not None:
            rank_line += f" (prev {prev_rank}"
            if evidence.get("rank_delta") is not None:
                rank_line += f", delta {evidence['rank_delta']}"
            rank_line += ")"
        lines.append(rank_line)
    values = evidence.get("values") or {}
    if isinstance(values, dict) and values:
        rendered = ", ".join(f"{k}={v}" for k, v in sorted(values.items()))
        lines.append(f"values: {rendered}")
    scheduled_for = evidence.get("scheduled_for")
    if scheduled_for:
        lines.append(f"run_as_of: {scheduled_for}")
    lines.append(f"time: {ist_str} ({utc_str})")
    lines.append(f"event_id: {event_id if event_id is not None else '-'}")
    return subject, _cap_body("\n".join(lines), event_id=event_id)


# Members listed in a grouped screener message; the rest are counted.
SCREENER_GROUP_SHOWN = 30
_SCREENER_ACTION_LABELS = {
    "entry": "entered",
    "rank_change": "rank changed",
    "exit": "exited",
}


def build_screener_group_message(
    *,
    screener_name: str,
    evidence: dict,
    event_id: Optional[str],
    ist_str: str,
    utc_str: str,
) -> Tuple[str, str]:
    """One screener run's changes for one attachment, grouped by action.

    The total comes first and the list is bounded, so a large run stays
    readable and never hides how many instruments changed.
    """
    members = [m for m in evidence.get("members") or [] if isinstance(m, dict)]
    total = max(int(evidence.get("member_count") or 0), len(members))
    actions = list(_SCREENER_ACTION_LABELS)

    def _order(member: dict) -> tuple:
        action, rank = member.get("action"), member.get("rank")
        return (
            actions.index(action) if action in actions else len(actions),
            rank is None,
            rank or 0,
            str(member.get("instrument_key")),
        )

    shown = sorted(members, key=_order)[:SCREENER_GROUP_SHOWN]
    trigger = evidence.get("trigger", "-")
    lines = [
        f"screener: {screener_name}",
        f"trigger: {trigger}",
        f"changes: {total} instruments",
    ]
    heading = None
    for member in shown:
        action = str(member.get("action") or "-")
        if action != heading:
            lines.append(f"{_SCREENER_ACTION_LABELS.get(action, action)}:")
            heading = action
        lines.append(_screener_member_line(member))
    if total > len(shown):
        lines.append(f"... and {total - len(shown)} more")
    scheduled_for = evidence.get("scheduled_for")
    if scheduled_for:
        lines.append(f"run_as_of: {scheduled_for}")
    lines.append(f"time: {ist_str} ({utc_str})")
    lines.append(f"event_id: {event_id if event_id is not None else '-'}")
    subject = _cap_subject(
        f"[Screener] {screener_name}: {total} instruments ({trigger})"
    )
    return subject, _cap_body("\n".join(lines), event_id=event_id)


def _screener_member_line(member: dict) -> str:
    line = f"- {member.get('instrument_key') or '-'}"
    rank, prev_rank = member.get("rank"), member.get("prev_rank")
    if rank is not None:
        line += f" rank {rank}"
    if prev_rank is not None and prev_rank != rank:
        line += f" (prev {prev_rank})"
    values = member.get("values") or {}
    for key in ("close", "change_pct"):
        value = values.get(key)
        if isinstance(value, (int, float)):
            line += f" {key}={value:.2f}"
    return line


def build_breadth_message(
    *,
    workflow_name: str,
    stage_id: str,
    evidence: dict,
    event_id: Optional[str],
    ist_str: str,
    utc_str: str,
) -> Tuple[str, str]:
    """Workflow-level breadth notification (Phase 4 F10).

    Deliberately has NO instrument line: a breadth crossing is an aggregate
    fact about the workflow, and presenting it as a per-symbol alert would
    misdescribe what happened. The contributing instruments are listed so the
    operator can see which names produced it.
    """
    threshold = evidence.get("threshold")
    count = evidence.get("count")
    subject = _cap_subject(
        f"[Breadth] {workflow_name}: {count}/{threshold} instruments"
    )
    contributors = evidence.get("instruments") or []
    lines = [
        f"workflow: {workflow_name}",
        f"stage: {stage_id}",
        f"mode: {evidence.get('mode', '-')}",
        f"trigger: {evidence.get('trigger', '-')} ({evidence.get('action', '-')})",
        f"count: {count} of {threshold} distinct instruments",
    ]
    if contributors:
        lines.append("instruments: " + ", ".join(str(name) for name in contributors))
    window_start = evidence.get("window_start")
    if window_start:
        lines.append(f"window_start: {window_start}")
    members = evidence.get("members")
    if members is not None:
        lines.append(f"members_evaluated: {members}")
    universe_revision = evidence.get("universe_revision")
    if universe_revision is not None:
        lines.append(f"universe_revision: {universe_revision}")
    lines.append(f"time: {ist_str} ({utc_str})")
    lines.append(f"event_id: {event_id if event_id is not None else '-'}")
    return subject, _cap_body("\n".join(lines), event_id=event_id)


def build_run_message(
    *,
    run_id: str,
    text: str,
    fired_at: dt.datetime,
    subject: Optional[str] = None,
    event_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Run-scoped (hosted strategy) notification.

    Renders the caller-supplied text with the run id and event time; it does not
    impose any workflow/alert shape on the message.
    """
    ist_str, utc_str = format_event_time(fired_at)
    resolved_subject = _cap_subject(subject or f"[Strategy] {run_id}")
    lines = [
        f"run: {run_id}",
        f"message: {str(text or '').strip()}",
        f"time: {ist_str} ({utc_str})",
        f"event_id: {event_id if event_id is not None else '-'}",
    ]
    return resolved_subject, _cap_body("\n".join(lines), event_id=event_id)


def _render_template(
    template: str,
    *,
    rule_name: str,
    instrument_key: str,
    evidence: dict,
    event_id: Optional[str],
    ist_str: str,
) -> str:
    flattened = _flatten_condition_evidence(evidence)
    values: dict[str, str] = {
        "symbol": instrument_key,
        "rule": rule_name,
        "time": ist_str,
        "event_id": event_id if event_id is not None else "-",
        "level": flattened.get("level", "-"),
        "ltp": flattened.get("ltp", "-"),
    }

    def _replace(match: re.Match[str]) -> str:
        return values.get(match.group(1), "-")

    return _PLACEHOLDER_RE.sub(_replace, template)




def _flatten_condition_evidence(evidence: dict) -> dict[str, str]:
    """Expose unambiguous aliases while retaining nested evidence in output.

    Predicate evidence is keyed by condition identity. A single condition can
    safely provide ``${ltp}``/``${level}``; with multiple conflicting
    conditions the placeholder becomes ``-`` instead of silently selecting a
    condition. Equal values remain usable (for example two conditions sharing
    one threshold).
    """
    values: dict[str, list[str]] = {}
    for key, value in evidence.items():
        if not isinstance(value, dict):
            if key in {"ltp", "level"} and value is not None:
                values.setdefault(key, []).append(str(value))
            continue
        for nested_key in ("ltp", "level"):
            nested_value = value.get(nested_key)
            if nested_value is not None:
                values.setdefault(nested_key, []).append(str(nested_value))
    flattened: dict[str, str] = {}
    for key, candidates in values.items():
        unique = list(dict.fromkeys(candidates))
        if len(unique) == 1:
            flattened[key] = unique[0]
    return flattened


def _cap_subject(subject: str) -> str:
    return subject[:SUBJECT_MAX]


def _cap_body(body: str, *, event_id: Optional[str] = None) -> str:
    if len(body) <= BODY_MAX:
        return body
    suffix = ""
    if event_id is not None:
        suffix = f"\nevent_id: {event_id}"
    keep = BODY_MAX - len(TRUNCATION_MARKER) - len(suffix)
    if keep < 0:
        suffix = suffix[-(BODY_MAX - len(TRUNCATION_MARKER)):]
        keep = 0
    return body[:keep] + TRUNCATION_MARKER + suffix
