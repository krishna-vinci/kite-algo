"""The platform status read model behind ``GET /api/platform/status``.

One screen, one honest answer per component. Every state here is derived from a
specific piece of evidence, and a component whose evidence is missing reports
``unknown`` (or ``down`` where the platform itself says it is not healthy) rather
than being guessed from a neighbour:

* **broker** - presence of the ``system`` ``kite_sessions`` row. This is a
  RECORDED session, not a re-verified token; the detail string says so instead of
  implying a broker round-trip happened.
* **market_data** - the runtime's own published status
  (``market:status``, written by ``market-runtime``) and how old its last tick
  is. A live market with quiet ticks is reported ``stale``; no published status
  at all is ``down``.
* **strategy_runner** - the newest mutation on a LEASED job row. Heartbeats
  renew ``lease_until`` and touch ``updated_at``, so that timestamp is the last
  evidence of a live supervisor. No leased job means ``unknown``: the supervisor
  itself keeps no database session and cannot be observed when idle.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from sqlalchemy import select, text

from backend.platform.settings import platform_session_factory

logger = logging.getLogger(__name__)

#: The Redis key ``market-runtime`` writes its own ``RuntimeStatus`` to
#: (``market-runtime/internal/service/redis.go``).
MARKET_STATUS_KEY = "market:status"

#: How old the runtime's last published tick may be before the feed is ``stale``.
#: The marketwatch stream heartbeat is 15 s, so a runtime that is publishing has
#: ticked well inside this window.
MARKET_TICK_STALE_SECONDS = 15.0

#: Match the protection evaluator's mark age limit for held instruments.
HELD_TICK_STALE_SECONDS = 10.0

#: Job statuses that mean a supervisor lease is (or should be) live. The same set
#: ``repository.renew_lease`` requires, so "leased" means one thing platform-wide.
LIVE_JOB_STATUSES = ("starting", "running", "fencing")

#: The runtime's own healthy word (``market-runtime/internal/service/service.go``).
RUNTIME_HEALTHY = "healthy"

MarketStatusReader = Callable[[], Any]
SpotTickReader = Callable[[], Any]

#: Feed lag (receive time minus exchange time of the NIFTY spot tick), in seconds.
LAG_OK_SECONDS = 3.0
LAG_STALE_SECONDS = 10.0
LAG_WINDOW_SECONDS = 60.0
#: The underlying whose spot tick measures the feed.
LAG_SPOT_UNDERLYING = "NIFTY"


def lag_state(lag_s: Optional[float]) -> str:
    """ok below 3 s, behind from 3 to 10 s, stale above 10 s; unknown without a measurement."""
    if lag_s is None:
        return "unknown"
    if lag_s < LAG_OK_SECONDS:
        return "ok"
    if lag_s <= LAG_STALE_SECONDS:
        return "behind"
    return "stale"


class FeedLagTracker:
    """Rolling 60 s window of feed-lag samples with a nearest-rank p95."""

    def __init__(self, window_seconds: float = LAG_WINDOW_SECONDS) -> None:
        self.window = window_seconds
        self._samples: List[tuple] = []

    def record(self, lag_s: float, at: float) -> None:
        self._samples.append((at, max(0.0, float(lag_s))))
        self._trim(at)

    def _trim(self, now: float) -> None:
        self._samples = [(t, v) for t, v in self._samples if now - t <= self.window]

    def p95(self, now: float) -> Optional[float]:
        self._trim(now)
        values = sorted(v for _, v in self._samples)
        if not values:
            return None
        rank = max(1, -(-95 * len(values) // 100))  # ceil(0.95 * n)
        return values[rank - 1]


LAG_TRACKER = FeedLagTracker()


def tick_lag_seconds(tick: Optional[Mapping[str, Any]]) -> Optional[float]:
    """``received_at - exchange_timestamp`` of one tick, or None when either is missing."""
    if not isinstance(tick, Mapping):
        return None
    received = _utc(tick.get("received_at"))
    exchanged = _utc(tick.get("exchange_timestamp"))
    if received is None or exchanged is None:
        return None
    return max(0.0, (received - exchanged).total_seconds())


_spot_token_cache: Dict[str, int] = {}


async def redis_spot_tick() -> Optional[Mapping[str, Any]]:
    """The NIFTY spot tick as the runtime published it (``market:tick:{token}``)."""
    import asyncio

    from backend.broker_api.core.redis_events import get_redis

    token = _spot_token_cache.get(LAG_SPOT_UNDERLYING)
    if token is None:
        from backend.broker_api.instruments.instruments_repository import InstrumentsRepository

        found = await asyncio.to_thread(InstrumentsRepository().get_spot_token, LAG_SPOT_UNDERLYING)
        if found is None:
            return None
        token = _spot_token_cache[LAG_SPOT_UNDERLYING] = int(found)
    raw = await get_redis().get(f"market:tick:{token}")
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, Mapping) else None


async def sample_feed_lag(
    reader: Optional[SpotTickReader] = None,
    *,
    tracker: Optional[FeedLagTracker] = None,
    monotonic: Optional[float] = None,
) -> Optional[float]:
    """Read the spot tick once and record its lag; returns the sample (None if unavailable)."""
    import time as _time

    read = reader or redis_spot_tick
    try:
        tick = read()
        if inspect.isawaitable(tick):
            tick = await tick
    except Exception:  # noqa: BLE001 - a lag sample must never fail status
        logger.debug("spot tick for lag could not be read", exc_info=True)
        return None
    lag = tick_lag_seconds(tick)
    if lag is not None:
        (tracker or LAG_TRACKER).record(lag, _time.monotonic() if monotonic is None else monotonic)
    return lag


def _utc(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _age_seconds(value: Any, now: datetime) -> Optional[float]:
    moment = _utc(value)
    if moment is None:
        return None
    age = (now - moment).total_seconds()
    # A clock skew between the platform and the runtime must not report a
    # NEGATIVE age; the event is simply "just now".
    return max(0.0, round(age, 3))


def mask_account_scope(scope: str) -> str:
    """``kite:XJJ12345`` -> ``kite:XJJ***``. Never a full account identity."""
    value = str(scope or "")
    scheme, sep, identifier = value.partition(":")
    if not sep:
        return value if len(value) <= 3 else f"{value[:3]}***"
    return f"{scheme}:{identifier[:3]}***"


def _system_kite_session(
    session_factory: Optional[Callable[[], Any]],
) -> Dict[str, Any]:
    """The ``system`` broker session, or a reason it could not be read."""
    from backend.broker_api.session.kite_session import KiteSession

    try:
        with platform_session_factory(session_factory)() as session:
            row = session.execute(
                select(KiteSession).where(KiteSession.session_id == "system")
            ).scalar_one_or_none()
    except Exception:  # noqa: BLE001 - an unreadable store is "unknown"
        logger.warning("broker session store could not be read", exc_info=True)
        return {
            "state": "unknown",
            "detail": "broker session store unavailable",
            "account": None,
        }
    if row is None or not str(getattr(row, "access_token", "") or ""):
        return {
            "state": "expired",
            "detail": "no system kite session on record; a fresh broker login is required",
            "account": None,
        }
    from backend.broker_api.session.kite_session import make_account_id

    account = make_account_id(getattr(row, "broker_user_id", None))
    return {
        "state": "connected",
        "detail": (
            "system kite session recorded; token validity is not re-verified here"
        ),
        "account": account,
    }


def broker_status_view(
    session_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    session = _system_kite_session(session_factory)
    return {"state": session["state"], "detail": session["detail"]}


def broker_account_view(
    session_factory: Optional[Callable[[], Any]] = None,
    *,
    account_scopes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """The platform account: the recorded session's account, or the single
    allowlisted scope when exactly one is configured.

    ``allowed`` is the server allowlist's verdict (``HOSTED_STRATEGY_ACCOUNT_SCOPES``
    is default-deny), so the UI can show "this account is not authorised for
    hosted strategies" without inventing a scope.
    """
    scopes, candidate = _resolve_platform_account(
        session_factory, account_scopes=account_scopes
    )
    return {
        "scope": mask_account_scope(candidate),
        "allowed": bool(candidate) and candidate in scopes,
    }


def _resolve_platform_account(
    session_factory: Optional[Callable[[], Any]],
    *,
    account_scopes: Optional[Sequence[str]] = None,
) -> tuple:
    """The platform account scope and the allowlist it is judged against.

    The recorded broker session's account wins; with no session recorded, a
    single allowlisted scope is used. Anything else is the empty string - the
    platform cannot name one account, so it does not invent one.
    """
    if account_scopes is None:
        from backend.api.services.hosted_strategy_authz import authorized_account_scopes

        scopes: List[str] = list(authorized_account_scopes())
    else:
        scopes = [str(scope) for scope in account_scopes]

    recorded = _system_kite_session(session_factory)["account"]
    if recorded:
        return scopes, str(recorded)
    if len(scopes) == 1:
        return scopes, str(scopes[0])
    return scopes, ""


def platform_account_scope(
    session_factory: Optional[Callable[[], Any]] = None,
) -> str:
    """The unmasked platform account scope, or ``""`` when there is not exactly one."""
    return _resolve_platform_account(session_factory)[1]


def account_risk_view(
    session_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """Report broker P&L independently of whether the account policy acts on it."""
    from backend.strategies.daily_loss import account_day_pnl_inr, account_loss_policy

    policy = account_loss_policy(session_factory)
    account = platform_account_scope(session_factory)
    pnl = account_day_pnl_inr(account_id=account, session_factory=session_factory) if account else None
    return policy.risk_view(pnl)


async def redis_market_status() -> Optional[Mapping[str, Any]]:
    """The runtime's published ``RuntimeStatus``, or ``None`` when there is none."""
    from backend.broker_api.core.redis_events import get_redis

    raw = await get_redis().get(MARKET_STATUS_KEY)
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("%s held a non-JSON runtime status", MARKET_STATUS_KEY)
        return None
    return payload if isinstance(payload, Mapping) else None


async def market_data_view(
    *,
    reader: Optional[MarketStatusReader] = None,
    now: Optional[datetime] = None,
    spot_reader: Optional[SpotTickReader] = None,
    tracker: Optional[FeedLagTracker] = None,
) -> Dict[str, Any]:
    """Runtime state plus feed lag (``exchange_lag_s``, ``lag_p95_s``, ``lag_state``).

    The lag block is only measured when ``spot_reader`` is given (production passes the
    Redis reader); without it the three keys are absent so unit views stay exact.
    """
    view = await _market_data_base(reader=reader, now=now)
    if spot_reader is None:
        return view
    import time as _time

    active = tracker or LAG_TRACKER
    lag = await sample_feed_lag(spot_reader, tracker=active)
    view.update(
        exchange_lag_s=lag,
        lag_p95_s=active.p95(_time.monotonic()),
        lag_state=lag_state(lag),
    )
    return view


async def _market_data_base(
    *,
    reader: Optional[MarketStatusReader] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    moment = now or datetime.now(timezone.utc)
    read = reader or redis_market_status
    try:
        status = read()
        if inspect.isawaitable(status):
            status = await status
    except Exception:  # noqa: BLE001 - an unreachable feed is "down", never a 500
        logger.warning("market runtime status could not be read", exc_info=True)
        return {"state": "down", "last_tick_age_s": None}
    if not isinstance(status, Mapping):
        return {"state": "down", "last_tick_age_s": None}

    age = _age_seconds(status.get("last_tick_at"), moment)
    runtime_state = str(status.get("status") or "").strip().lower()
    if runtime_state and runtime_state != RUNTIME_HEALTHY:
        # The runtime publishes its own unhealthy word (degraded, exhausted,
        # waiting_for_token). Report the component down rather than translating
        # one of its words into an "ok" of our own.
        return {"state": "down", "last_tick_age_s": age}
    if age is None:
        # Up, but no tick has ever been published: not fresh evidence.
        return {"state": "stale", "last_tick_age_s": None}
    return {
        "state": "ok" if age <= MARKET_TICK_STALE_SECONDS else "stale",
        "last_tick_age_s": age,
    }


def strategy_runner_view(
    session_factory: Optional[Callable[[], Any]] = None,
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    from backend.strategies.models import StrategyJob

    moment = now or datetime.now(timezone.utc)
    try:
        with platform_session_factory(session_factory)() as session:
            rows = session.execute(
                select(StrategyJob.updated_at, StrategyJob.lease_until).where(
                    StrategyJob.status.in_(LIVE_JOB_STATUSES),
                    StrategyJob.lease_until.is_not(None),
                )
            ).all()
    except Exception:  # noqa: BLE001 - an unreadable runner view is "unknown"
        logger.warning("hosted runner status could not be read", exc_info=True)
        return {"state": "unknown", "last_seen_age_s": None}

    if not rows:
        # Idle and healthy, or never started: with no lease on record the
        # platform has no evidence either way, so it says unknown.
        return {"state": "unknown", "last_seen_age_s": None}

    latest = max((moment_ for moment_, _ in rows if moment_ is not None), default=None)
    age = _age_seconds(latest, moment)
    lease_live = any(
        (lease := _utc(lease_until)) is not None and lease > moment
        for _, lease_until in rows
    )
    return {
        "state": "ok" if lease_live else "stale",
        "last_seen_age_s": None if age is None else int(age),
    }


def protection_health(component: Mapping[str, Any], now: datetime) -> dict:
    """Only a completed, error-free sweep proves loop health. Never infer exit success."""
    meta = component.get("meta") or {}
    stamp = _utc(component.get("last_heartbeat"))
    interval = meta.get("interval_seconds")
    state = "unknown"
    if component.get("status") in {"disabled", "degraded", "stopped"}:
        state = component["status"]
    elif stamp and interval and component.get("status") == "healthy":
        age = (now - stamp).total_seconds()
        if not 0 <= age <= 3 * interval:
            state = "stale"
        elif meta.get("evaluated") is not None and meta.get("errors") == 0:
            state = "ok"
        elif meta.get("errors"):
            state = "degraded"
    return {
        "state": state,
        "last_heartbeat": stamp,
        "evaluated": meta.get("evaluated"),
        "errors": meta.get("errors"),
        "next_action": None if state == "ok" else "Check live positions and open orders in Kite.",
    }


def _watch_scope(session_factory, now: datetime) -> tuple[dict, str, list, bool | None]:
    from backend.strategies.market_session import GATED_EXCHANGES, IST, verified_session_window

    local = now.astimezone(IST)
    sessions = {}
    for exchange in GATED_EXCHANGES:
        try:
            window = verified_session_window(exchange, local.date())
            opened = window and window[0] <= local.time() < window[1]
            sessions[exchange] = "open" if opened else "closed"
        except Exception:
            sessions[exchange] = "unverified"

    # Any source can extend monitoring. No rows cannot prove broker flatness.
    account = platform_account_scope(session_factory)
    if not account:
        return sessions, "unknown", [], None
    try:
        with session_factory() as db:
            if db.get_bind().dialect.name == "postgresql":
                from backend.broker_api.orders.admission import OPEN_CLAIMS

                unsettled = OPEN_CLAIMS
            else:
                unsettled = """(state IN ('pending', 'unknown', 'working', 'placed')
                                OR (state = 'terminal' AND fills_accounted_quantity < filled_quantity))"""
            evidence = db.execute(text(f"""
                SELECT exchange, instrument_token, FALSE AS work_pending FROM public.account_positions
                WHERE account_id = :account AND net_quantity <> 0
                UNION
                SELECT exchange, instrument_token, FALSE FROM strategy_position_projection
                WHERE account_id = :account AND execution_environment = 'live' AND net_quantity <> 0
                UNION
                SELECT NULL, NULL, FALSE FROM option_protection_owners
                WHERE account_id = :account AND execution_environment = 'live' AND state = 'active'
                UNION
                SELECT NULL, NULL, TRUE FROM public.setup_loss_breaches
                WHERE account_id = :account AND resolved_at IS NULL
                UNION
                SELECT NULL, NULL, TRUE FROM public.kite_write_claims
                WHERE account_id = :account AND {unsettled}
                UNION
                SELECT NULL, NULL, TRUE FROM public.reduction_operations
                WHERE account_id = :account AND state = 'uncertain' AND NOT accounting_complete
            """), {"account": account}).all()
        held = [(exchange, token) for exchange, token, pending in evidence if not pending]
        return sessions, "outstanding" if evidence else "none_recorded", held, any(row.work_pending for row in evidence)
    except Exception:
        logger.warning("Watchdog exposure unavailable")
        return sessions, "unknown", [], None


async def _held_feeds(sessions, held, now):
    """No global tick, including a fresh NIFTY quote, proves a held MCX contract is updating."""
    from backend.broker_api.core.redis_events import get_redis

    states = {key: "no_held_sample" for key, state in sessions.items() if state == "open"}
    targets = [(exchange, token) for exchange, token in held if exchange in states]
    if not targets:
        return states
    try:
        values = await asyncio.wait_for(
            get_redis().mget([f"market:tick:{token}" for _, token in targets]), timeout=2,
        )
        if len(values) != len(targets):
            raise ValueError("Incomplete market input sample")
    except Exception:
        states.update({exchange: "unavailable" for exchange, _ in targets})
        return states
    for (exchange, token), raw in zip(targets, values):
        try:
            tick = json.loads(raw)
            received = _utc(tick.get("received_at")) if token and tick.get("instrument_token") == token else None
            exchanged = _utc(tick["exchange_timestamp"]) if "exchange_timestamp" in tick else received
        except (TypeError, ValueError, AttributeError):
            received = exchanged = None
        if not received or not exchanged:
            states[exchange] = "missing"
        elif any(not 0 <= (now - stamp).total_seconds() <= HELD_TICK_STALE_SECONDS
                 for stamp in (received, exchanged)):
            states[exchange] = "stale"
        elif states[exchange] == "no_held_sample":
            states[exchange] = "ok"
    return states


async def watchdog_view(session_factory, *, now: Optional[datetime] = None) -> dict:
    from backend.app.monitor import get_components

    moment = now or datetime.now(timezone.utc)
    sessions, exposure, held, work_pending = await asyncio.to_thread(_watch_scope, session_factory, moment)
    try:
        market = await asyncio.wait_for(redis_market_status(), timeout=2)
        tick = _utc((market or {}).get("last_tick_at"))
    except Exception:
        tick = None
    feeds = await _held_feeds(sessions, held, now or datetime.now(timezone.utc))
    sampled_at = now or datetime.now(timezone.utc)
    return {
        "checked_at": moment,
        "sessions": sessions,
        "exposure": exposure,
        "work_pending": work_pending,
        "last_market_input_at": tick,
        "held_feeds": feeds,
        "protection": protection_health(get_components().get("worker_protection", {}), sampled_at),
    }


async def platform_status_view(
    *,
    session_factory: Optional[Callable[[], Any]] = None,
    environ: Optional[Mapping[str, str]] = None,
    market_reader: Optional[MarketStatusReader] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Assemble the whole status document. ``mode`` is derived, never stored."""
    from backend.strategies.live_service import enabled_live_lanes
    from backend.strategies.live_settings import hosted_live_enabled

    moment = now or datetime.now(timezone.utc)
    source = os.environ if environ is None else environ
    live_enabled = hosted_live_enabled(source)
    lanes_open = enabled_live_lanes(environ)
    return {
        "mode": "live" if live_enabled and lanes_open else "paper",
        "broker": broker_status_view(session_factory),
        "market_data": await market_data_view(
            reader=market_reader,
            now=moment,
            spot_reader=redis_spot_tick if market_reader is None else None,
        ),
        "strategy_runner": strategy_runner_view(session_factory, now=moment),
        "live": {"enabled": live_enabled, "lanes_open": list(lanes_open)},
        "risk": account_risk_view(session_factory),
    }


__all__ = [
    "FeedLagTracker",
    "LAG_TRACKER",
    "lag_state",
    "redis_spot_tick",
    "sample_feed_lag",
    "tick_lag_seconds",
    "MARKET_STATUS_KEY",
    "MARKET_TICK_STALE_SECONDS",
    "account_risk_view",
    "broker_account_view",
    "broker_status_view",
    "market_data_view",
    "mask_account_scope",
    "platform_account_scope",
    "platform_status_view",
    "redis_market_status",
    "strategy_runner_view",
    "watchdog_view",
]
