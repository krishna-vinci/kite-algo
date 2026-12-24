"""Recover the app's system Kite session after an authenticated call expires."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from typing import Callable

try:
    from kiteconnect.exceptions import TokenException
except ImportError:  # Some unit tests install a minimal kiteconnect stub.
    class TokenException(Exception):
        pass

from backend.app.database import SessionLocal
from backend.app.monitor import get_meta, set_component_status, set_meta
from backend.platform import trading_readiness

from .kite_auth import login_headless
from .restart_probe import invalidate, prepare_session_restart, session_restart_ready  # noqa: F401
from .kite_session import (
    KiteSession,
    build_kite_client,
    rotate_broker_access_token,
    set_system_expiry_handler,
)


logger = logging.getLogger(__name__)
RETRY_INTERVAL_S = 120.0
MAX_FAILURES = 3


class BrokerProfileMismatch(Exception):
    pass


def _verify_profile(kite, broker_user_id: str) -> None:
    profile = kite.profile()
    if str((profile or {}).get("user_id") or "").strip() != broker_user_id:
        raise BrokerProfileMismatch


class TokenRecovery:
    def __init__(self, *, daily_login_ready: Callable[[], bool], on_rotation: Callable[[], None]):
        self._loop = asyncio.get_running_loop()
        self._daily_login_ready = daily_login_ready
        self._on_rotation = on_rotation
        self._lock = Lock()
        self._active = False
        self._pending = False
        self._task: asyncio.Task | None = None
        self._last_attempt = float("-inf")
        self._failures = 0
        self._daily_login_at = None
        self._current_token = None
        self._previous_token = None
        self._expiry_during_attempt: dict[str, datetime] = {}

        self._broker_user_id = None
        self._last_observed = None
        self._probe_failures = 0
        self._retry_observed_at = float("inf")

    def start(self, token: str, *, broker_user_id: str | None = None) -> None:
        self._broker_user_id = broker_user_id
        self._current_token = token
        invalidate()
        self._active = True
        set_system_expiry_handler(self.notify_expiry)

    async def stop(self) -> None:
        invalidate()
        set_system_expiry_handler(None)
        with self._lock:
            self._active = False
        if self._task is not None:
            await asyncio.shield(self._task)

    def _observe_token(self, token: str) -> None:
        if token != self._current_token:
            self._previous_token, self._current_token = self._current_token, token

    def observe_system_token(self, token: str | None) -> None:
        login = get_meta().get("daily_broker_login") or {}
        with self._lock:
            if login.get("mode") == "daily_scheduler" and login.get("status") == "healthy":
                at = login.get("last_success_at")
                if at and at != self._daily_login_at:
                    self._daily_login_at = at
                    self._failures = 0
                    self._last_observed = None
            # A new persisted credential can restore service even while automatic
            # login is paused. Probe it once without initiating another login.
            if (
                self._active and token and token != self._current_token
                and (token != self._last_observed or monotonic() >= self._retry_observed_at)
                and not self._pending and self._daily_login_ready()
            ):
                self._pending = True
                invalidate()
                if token != self._last_observed:
                    self._probe_failures = 0
                self._retry_observed_at = float("inf")
                self._last_observed = token
                self._task = self._loop.create_task(self._attempt(observed=token), name="kite-token-probe")

    def notify_expiry(self, token: str) -> None:
        # Runs inside the synchronous Kite SDK hook. Database and broker work
        # are handed off without filling the event-loop queue with duplicates.
        with self._lock:
            if not self._active or token == self._previous_token:
                return
            if self._pending:
                self._expiry_during_attempt[token] = datetime.now(timezone.utc)
            invalidate()
            trading_readiness.record_broker_token_expired()
            if (
                self._pending or self._failures >= MAX_FAILURES
                or monotonic() - self._last_attempt < RETRY_INTERVAL_S
            ):
                return
            self._pending = True
            self._loop.call_soon_threadsafe(self._start_attempt)

    def _start_attempt(self) -> None:
        with self._lock:
            if not self._active or not self._daily_login_ready():
                self._pending = False
                self._expiry_during_attempt.clear()
                return
            self._last_attempt = monotonic()
            self._task = self._loop.create_task(self._attempt(), name="kite-token-recovery")

    async def _attempt(self, *, observed: str | None = None) -> None:
        daily_login_at = self._daily_login_at
        try:
            result = await asyncio.to_thread(self._recover, observed)
            if result is None:
                return
            token, user_id, rotated, verified_at = result
            with self._lock:
                if not self._active or not self._daily_login_ready():
                    return
                self._observe_token(token)
                self._last_observed = None
                self._failures = 0
                if rotated:
                    set_meta("daily_broker_login", {
                        "mode": "token_recovery",
                        "status": "healthy",
                        "last_success_at": verified_at.isoformat(),
                        "token_suffix": token[-6:],
                    })
                # An old client's failure during commit must not hide a verified
                # replacement. An expiry from the replacement itself still wins.
                expired_at = self._expiry_during_attempt.get(token)
                if expired_at is None or expired_at <= verified_at:
                    invalidate()
                    self._on_rotation()
                    trading_readiness.record_broker_probe(
                        ok=True, user_id=user_id, detail="Broker profile verified", at=datetime.now(timezone.utc),
                    )
                    set_component_status("broker_bootstrap", "healthy", detail="System broker profile verified")
        except Exception as exc:
            with self._lock:
                if daily_login_at != self._daily_login_at:
                    return
                error = type(exc).__name__
                if observed:
                    # A disconnected probe is not an invalid login. Retry the same
                    # persisted credential without attempting another headless login.
                    self._probe_failures += 1
                    if not isinstance(exc, (BrokerProfileMismatch, TokenException)) and self._probe_failures < MAX_FAILURES:
                        self._retry_observed_at = monotonic() + 2 ** self._probe_failures
                    detail = f"Changed system token verification failed ({error})"
                    trading_readiness.record_broker_probe(
                        ok=False, user_id=None, detail=detail, at=datetime.now(timezone.utc),
                    )
                else:
                    self._failures += 1
                    detail = f"Kite token recovery failed ({error}), attempt {self._failures} of {MAX_FAILURES}"
                    if self._failures >= MAX_FAILURES:
                        detail += ". Automatic recovery paused until the next daily login"
                set_component_status("broker_bootstrap", "degraded", detail=detail)
            logger.warning("%s", detail)
        finally:
            with self._lock:
                self._pending = False
                self._expiry_during_attempt.clear()

    def _recover(self, observed: str | None = None) -> tuple[str, str, bool, datetime] | None:
        with SessionLocal() as db:
            system = db.query(KiteSession).filter_by(session_id="system").first()
            if not system or not system.access_token or not system.broker_user_id:
                raise BrokerProfileMismatch
            token, user_id = system.access_token, system.broker_user_id
            if observed and observed != token:
                return None
            if self._broker_user_id and self._broker_user_id != user_id:
                raise BrokerProfileMismatch

        try:
            _verify_profile(build_kite_client(token), user_id)
        except TokenException:
            if observed:
                raise
            if not self._daily_login_ready():
                return None
        else:
            verified_at = datetime.now(timezone.utc)
            with SessionLocal() as db:
                system = db.query(KiteSession).filter_by(session_id="system").first()
                if not system or system.access_token != token or system.broker_user_id != user_id:
                    return None
            return token, user_id, False, verified_at

        kite, replacement = login_headless()
        _verify_profile(kite, user_id)
        verified_at = datetime.now(timezone.utc)
        with SessionLocal() as db:
            system = db.query(KiteSession).filter_by(session_id="system").with_for_update().first()
            # A daily or operator login may have rotated while we were at Kite.
            if (
                not self._daily_login_ready() or not system
                or system.access_token != token or system.broker_user_id != user_id
            ):
                return None
            rotate_broker_access_token(db, replacement, broker_user_id=user_id)
            db.commit()
        return replacement, user_id, True, verified_at
