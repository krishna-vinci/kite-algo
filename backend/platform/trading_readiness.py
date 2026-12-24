"""Live entry readiness derived from platform evidence."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any

from sqlalchemy import func, select

from backend.app.monitor import get_components
from backend.platform.owner_alerts import alert_owner_nowait
from backend.platform.settings import platform_session_factory
from backend.platform.status import (
    MARKET_TICK_STALE_SECONDS,
    _age_seconds,
    redis_market_status,
)
from backend.strategies.market_session import IST, session_state


logger = logging.getLogger(__name__)
BROKER_PROBE_INTERVAL_S = 60.0
BROKER_TOKEN_EXPIRED = "System Kite access token expired (TokenException)"
REFRESH_INTERVAL_S = 10.0
MAX_GATE_AGE_S = 120.0
BACKUP_MARKER = Path("/backup-status/LAST_SUCCESS")
CALENDAR_WARN_DAYS = 20


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    age_s: float | None
    detail: str
    gates_entries: bool


@dataclass(frozen=True)
class Readiness:
    checked_at: datetime
    checks: dict[str, Check]
    entry_open: bool
    failing: list[str]


@dataclass(frozen=True)
class _BrokerProbe:
    ok: bool
    user_id: str | None
    detail: str
    at: datetime


_broker_probe: _BrokerProbe | None = None
_broker_probe_lock = Lock()
_cache: tuple[Readiness, float] | None = None
_cache_lock = asyncio.Lock()
_last_entry_open: bool | None = None


async def _redis_ping() -> bool:
    from backend.broker_api.core.redis_events import get_redis

    return await get_redis().ping()


def _system_user_id(db: Any) -> str | None:
    from backend.broker_api.session.kite_session import KiteSession

    return db.execute(
        select(KiteSession.broker_user_id).where(
            KiteSession.session_id == "system", KiteSession.access_token != ""
        )
    ).scalar_one_or_none()


def _read_system_user_id() -> str | None:
    with platform_session_factory()() as db:
        return _system_user_id(db)


def _read_ingest_states() -> list[Mapping[str, Any]]:
    from backend.broker_api.session.kite_session import make_account_id
    from backend.strategies.attribution_models import AccountIngestState

    configured = os.getenv("ACCOUNT_INGEST_ACCOUNT_SCOPES", "").split(",")
    # The hosted allowlist also names paper-only accounts, which are never ingested.
    accounts = {scope for scope in map(str.strip, configured) if scope.startswith("kite:")}
    with platform_session_factory()() as db:
        system_account = make_account_id(_system_user_id(db))
        if system_account:
            accounts.add(system_account)
        states = db.execute(
            select(
                AccountIngestState.account_id,
                AccountIngestState.status,
                AccountIngestState.last_complete_ingest_at,
            ).where(AccountIngestState.account_id.in_(accounts))
        ).mappings()
        by_account = {row["account_id"]: row for row in states}
    return [by_account.get(account, {"account_id": account}) for account in sorted(accounts)]


def _read_unknown_outcomes() -> dict[str, list[str]]:
    from backend.strategies.attribution_models import OrderRequestStep
    from backend.strategies.models import HostedExecutionRequest

    submissions = select(OrderRequestStep.account_id, OrderRequestStep.submission_id).where(
        OrderRequestStep.execution_environment == "live", OrderRequestStep.state == "uncertain"
    )
    requests = select(HostedExecutionRequest.account_id, HostedExecutionRequest.request_id).where(
        HostedExecutionRequest.execution_environment == "live",
        HostedExecutionRequest.status == "dispatch_unresolved",
    )
    outcomes: dict[str, list[str]] = {}
    with platform_session_factory()() as db:
        for account, outcome_id in db.execute(submissions.union_all(requests)):
            outcomes.setdefault(account, []).append(str(outcome_id))
    return outcomes


def _read_backup_last_success() -> datetime | None:
    try:
        marker = BACKUP_MARKER.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    timestamp, *_ = marker.split(maxsplit=1)
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def read_nse_calendar_end() -> date | None:
    """Last session date of the imported NSE calendar, or None when nothing is imported."""
    from backend.app.database import get_db_connection
    from backend.broker_api.market.exchange_calendar import get_calendar_status

    conn = get_db_connection()
    try:
        end = get_calendar_status(conn, "NSE", "CM")["coverage_end"]
    finally:
        conn.close()
    return date.fromisoformat(end) if end else None


def calendar_days_left(end: date | None, today: date) -> int | None:
    return None if end is None else (end - today).days


def _read_oldest_unresolved() -> datetime | None:
    from backend.api.services.owner_actions import LIVE_UNRESOLVED_STATES
    from backend.broker_api.orders.admission import OPEN_CLAIMS
    from backend.strategies.attribution_models import OrderRequestStep
    from sqlalchemy import text

    with platform_session_factory()() as db:
        oldest_step = db.scalar(select(func.min(OrderRequestStep.created_at)).where(
            OrderRequestStep.execution_environment == "live",
            OrderRequestStep.state.in_(sorted(LIVE_UNRESOLVED_STATES)),
        ))
        oldest_claim = db.scalar(text(f"SELECT MIN(created_at) FROM public.kite_write_claims WHERE {OPEN_CLAIMS}"))
        return min((value for value in (oldest_step, oldest_claim) if value is not None), default=None)


async def _components() -> Mapping[str, Any]:
    return get_components()


@dataclass(frozen=True)
class Readers:
    redis_ping: Callable[[], Awaitable[bool]] = _redis_ping
    market_status: Callable[[], Awaitable[Mapping[str, Any] | None]] = redis_market_status
    ingest_states: Callable[[], Awaitable[Sequence[Mapping[str, Any]]]] = (
        lambda: asyncio.to_thread(_read_ingest_states)
    )
    unknown_outcomes: Callable[[], Awaitable[Mapping[str, Sequence[str]]]] = (
        lambda: asyncio.to_thread(_read_unknown_outcomes)
    )
    backup_last_success: Callable[[], Awaitable[datetime | None]] = (
        lambda: asyncio.to_thread(_read_backup_last_success)
    )
    components: Callable[[], Awaitable[Mapping[str, Any]]] = _components
    oldest_unresolved: Callable[[], Awaitable[datetime | None]] = (
        lambda: asyncio.to_thread(_read_oldest_unresolved)
    )
    system_user_id: Callable[[], Awaitable[str | None]] = (
        lambda: asyncio.to_thread(_read_system_user_id)
    )
    calendar_end: Callable[[], Awaitable[date | None]] = (
        lambda: asyncio.to_thread(read_nse_calendar_end)
    )
    nse_session: Callable[[datetime], Awaitable[Mapping[str, Any]]] = (
        lambda now: asyncio.to_thread(session_state, "NSE", now)
    )


async def _redis(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    started = monotonic()
    pong = await asyncio.wait_for(readers.redis_ping(), timeout=0.5)
    latency = monotonic() - started
    if not pong or latency > 0.5:
        return "down", None, "Redis PING failed or exceeded 500 ms"
    return "ok", None, "Redis PING succeeded"


async def _broker(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    probe = _broker_probe
    if probe is None:
        return "down", None, "Broker profile probe has not run"
    age = _age_seconds(probe.at, now)
    if not probe.ok:
        return "down", age, probe.detail
    if age is None or age > 600:
        return "down", age, "Broker profile probe is older than 10 minutes"
    if age > 180 and (await readers.nse_session(now))["open"]:
        return "down", age, "Broker profile probe is older than 3 minutes during the NSE session"
    if not probe.user_id or probe.user_id != await readers.system_user_id():
        return "down", age, "Broker profile does not match the system session"
    return "ok", age, probe.detail


async def _ingest(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    rows = await readers.ingest_states()
    if not rows:
        return "down", None, "No live account ingest state is available"
    ages = [_age_seconds(row.get("last_complete_ingest_at"), now) for row in rows]
    failed = [
        str(row["account_id"]) for row, age in zip(rows, ages)
        if age is None or age > 180 or row.get("status") not in ("idle", "refreshing")
    ]
    oldest = max(age for age in ages if age is not None) if None not in ages else None
    if failed:
        return "down", oldest, "Account ingest missing, stale or failed for " + ", ".join(failed)
    return "ok", oldest, "Every live account completed ingest within 3 minutes"


async def _ticks(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    session = await readers.nse_session(now)
    if session.get("reason") == "calendar_unavailable":
        return "down", None, "NSE market calendar unavailable"
    if not session["open"]:
        return "skipped", None, f"NSE session closed ({session['reason']})"
    status = await readers.market_status()
    age = _age_seconds((status or {}).get("last_tick_at"), now)
    if age is None or age > MARKET_TICK_STALE_SECONDS:
        return "down", age, "Market runtime tick is missing or older than 15 seconds"
    return "ok", age, "Market runtime tick is fresh during the NSE session"


async def _unknown_outcomes(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    outcomes = await readers.unknown_outcomes()
    accounts = [
        f"{account}: {', '.join(sorted(ids))}" for account, ids in sorted(outcomes.items()) if ids
    ]
    if accounts:
        return "down", None, "Unknown live outcomes for " + "; ".join(accounts)
    return "ok", None, "No unknown live outcomes"


async def _backups(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    age = _age_seconds(await readers.backup_last_success(), now)
    if age is None or age > 26 * 3600:
        return "degraded", age, "Backup success marker is missing or older than 26 hours"
    return "ok", age, "Backup completed within 26 hours"


async def _heartbeats(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    ages = []
    late = []
    issues = []
    for name, component in sorted((await readers.components()).items()):
        meta = component.get("meta") or {}
        interval = meta.get("interval_seconds") or meta.get("poll_seconds")
        if interval is None or component.get("status") == "disabled":
            continue
        age = _age_seconds(component.get("last_heartbeat"), now)
        if age is not None:
            ages.append(age)
        if age is None or age > 3 * float(interval):
            late.append(name)
        elif name == "kite_writer" and component.get("status") == "degraded":
            issues.append("kite_writer does not own the write lock")
    oldest = max(ages, default=None)
    if late:
        issues.append("Late or missing heartbeats for " + ", ".join(late))
    if issues:
        return "degraded", oldest, ". ".join(issues)
    if not ages:
        return "degraded", None, "No monitored heartbeat intervals are available"
    return "ok", oldest, "Monitored component heartbeats are current"


async def _stuck_work(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    age = _age_seconds(await readers.oldest_unresolved(), now)
    if age is not None and age > 600:
        return "degraded", age, "Live work or a Kite write claim has been open for more than 10 minutes"
    return "ok", age, "No live work or Kite write claim has been open for more than 10 minutes"


async def _calendar(now: datetime, readers: Readers) -> tuple[str, float | None, str]:
    end = await readers.calendar_end()
    left = calendar_days_left(end, now.astimezone(IST).date())
    if left is None:
        return "down", None, "No NSE trading calendar is imported"
    if left < 0:
        return "down", None, f"NSE trading calendar ended on {end.isoformat()}"
    if left <= CALENDAR_WARN_DAYS:
        return "warn", None, f"NSE trading calendar ends on {end.isoformat()}"
    return "ok", None, f"NSE trading calendar runs to {end.isoformat()}"


async def evaluate(*, now: datetime | None = None, readers: Readers | None = None) -> Readiness:
    checked_at = now or datetime.now(timezone.utc)
    inputs = readers or Readers()

    async def run_check(reader, gates_entries):
        name = reader.__name__.lstrip("_")
        try:
            status, age, detail = await asyncio.wait_for(reader(checked_at, inputs), timeout=2.0)
        except Exception as exc:
            status, age, detail = "down", None, f"Readiness evidence unreadable ({type(exc).__name__})"
        return Check(name, status, age, detail, gates_entries)

    results = await asyncio.gather(
        run_check(_redis, True),
        run_check(_broker, True),
        run_check(_ingest, True),
        run_check(_ticks, True),
        run_check(_unknown_outcomes, True),
        run_check(_backups, False),
        run_check(_heartbeats, False),
        run_check(_stuck_work, False),
        run_check(_calendar, False),
    )
    failing = [
        check.name for check in results if check.gates_entries and check.status not in ("ok", "skipped")
    ]
    return Readiness(checked_at, {check.name: check for check in results}, not failing, failing)


def record_broker_probe(*, ok: bool, user_id: str | None, detail: str, at: datetime) -> None:
    global _broker_probe, _cache
    with _broker_probe_lock:
        previous = _broker_probe
        if previous is not None and (
            at < previous.at or detail == previous.detail == BROKER_TOKEN_EXPIRED
        ):
            return
        _broker_probe = _BrokerProbe(ok, user_id, detail, at)
        _cache = None
    if previous is not None and previous.ok and not ok:
        alert_owner_nowait(
            key=f"readiness:broker:{at.astimezone(IST):%Y-%m-%d}",
            title="Broker profile probe failed",
            message=detail,
        )


def record_broker_token_expired() -> None:
    record_broker_probe(
        ok=False, user_id=None, detail=BROKER_TOKEN_EXPIRED, at=datetime.now(timezone.utc)
    )


def _record_gate_state(opened: bool, failing: list[str], at: datetime) -> None:
    global _last_entry_open
    previous = _last_entry_open
    _last_entry_open = opened
    if previous and not opened:
        names = ",".join(failing)
        alert_owner_nowait(
            key=f"readiness:gate:{names}:{at.astimezone(IST):%Y-%m-%d-%H}",
            title="Live entry readiness closed",
            message="Failed checks: " + names,
        )


def _cached(max_age_s: float) -> Readiness | None:
    cache = _cache
    if cache is not None and monotonic() - cache[1] <= max_age_s:
        return cache[0]
    return None


async def current(*, max_age_s: float = REFRESH_INTERVAL_S) -> Readiness:
    global _cache
    async with _cache_lock:
        snapshot = _cached(max_age_s)
        if snapshot is not None:
            return snapshot
        try:
            while True:
                probe = _broker_probe
                started = monotonic()
                snapshot = await evaluate()
                with _broker_probe_lock:
                    if probe is _broker_probe:
                        _cache = (snapshot, started)
                        break
        except Exception:
            _cache = None
            _record_gate_state(False, ["readiness"], datetime.now(timezone.utc))
            raise
        _record_gate_state(snapshot.entry_open, snapshot.failing, snapshot.checked_at)
        return snapshot


def checks_view(checks: Mapping[str, Check]) -> dict:
    return {
        name: {
            "status": check.status,
            "age_s": check.age_s,
            "detail": check.detail,
            "gates_entries": check.gates_entries,
        }
        for name, check in checks.items()
    }


def _gate_result(snapshot: Readiness | None, unavailable: str = "No fresh readiness evaluation") -> tuple[bool, dict]:
    if snapshot is None:
        check = Check("readiness", "down", None, unavailable, True)
        return False, {"failing": [check.name], "checks": checks_view({check.name: check})}
    return snapshot.entry_open, {"failing": list(snapshot.failing), "checks": checks_view(snapshot.checks)}


async def entry_gate() -> tuple[bool, dict]:
    try:
        return _gate_result(await current())
    except Exception as exc:
        logger.warning("Live entry readiness evaluation failed (%s)", type(exc).__name__)
        return _gate_result(None, f"Readiness evaluation failed ({type(exc).__name__})")


def entry_gate_cached() -> tuple[bool, dict]:
    return _gate_result(_cached(MAX_GATE_AGE_S))
