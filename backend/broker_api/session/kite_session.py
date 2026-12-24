from collections import OrderedDict
import hashlib
import logging
import os
from datetime import datetime
from threading import Lock
from time import monotonic
from typing import Callable, Optional

from fastapi import Depends, HTTPException, Request
from kiteconnect import KiteConnect
from sqlalchemy import Column, DateTime, String, or_
from sqlalchemy.orm import Session

from backend.app.database import Base, SessionLocal, get_db
from .kite_auth import API_KEY


logger = logging.getLogger(__name__)

KITE_HTTP_TIMEOUT_SECONDS = max(3, int(os.getenv("KITE_HTTP_TIMEOUT_SECONDS", "7")))
_expiry_log_lock = Lock()
_last_expiry_log = float("-inf")
_system_expiry_handler: Callable[[str], None] | None = None


class KiteSession(Base):
    __tablename__ = "kite_sessions"

    session_id = Column(String(36), primary_key=True, index=True)
    access_token = Column(String, nullable=False)
    broker_user_id = Column(String(64), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


def get_kite_session_id(request: Request) -> Optional[str]:
    return request.headers.get("x-session-id") or request.cookies.get("kite_session_id")


def set_system_expiry_handler(handler: Callable[[str], None] | None) -> None:
    global _system_expiry_handler
    _system_expiry_handler = handler


def _handle_session_expiry(session_id: Optional[str], access_token: str) -> None:
    global _last_expiry_log
    handler = _system_expiry_handler
    if session_id == "system" and handler is not None:
        handler(access_token)

    with _expiry_log_lock:
        now = monotonic()
        if now - _last_expiry_log < 30.0:
            return
        _last_expiry_log = now
    logger.warning(
        "Kite session expiry hook triggered",
        extra={"system_session": session_id == "system"},
    )


def build_kite_client(access_token: str, *, session_id: Optional[str] = None) -> KiteConnect:
    if not API_KEY:
        raise HTTPException(status_code=500, detail="KITE_API_KEY is not configured")
    if not access_token:
        raise HTTPException(status_code=401, detail="Missing Kite access token")

    kite = KiteConnect(api_key=API_KEY, timeout=KITE_HTTP_TIMEOUT_SECONDS)
    kite.set_access_token(access_token)

    try:
        kite.set_session_expiry_hook(lambda: _handle_session_expiry(session_id, access_token))
    except Exception:
        logger.debug("Unable to register Kite session expiry hook", exc_info=True)

    return kite


def get_kite(request: Request, db: Session = Depends(get_db)) -> KiteConnect:
    session_id = get_kite_session_id(request)
    if not session_id:
        raise HTTPException(status_code=401, detail="Not authenticated; login first")

    session = db.query(KiteSession).filter_by(session_id=session_id).first()
    if not session:
        raise HTTPException(status_code=401, detail="Invalid session")

    system_session = db.query(KiteSession).filter_by(session_id="system").first()
    if system_session and getattr(system_session, "access_token", None):
        session_broker_user_id = str(getattr(session, "broker_user_id", "") or "").strip() or None
        system_broker_user_id = str(getattr(system_session, "broker_user_id", "") or "").strip() or None
        if system_broker_user_id and (not session_broker_user_id or session_broker_user_id == system_broker_user_id):
            if session.access_token != system_session.access_token or session_broker_user_id != system_broker_user_id:
                try:
                    session.access_token = system_session.access_token
                    if system_broker_user_id:
                        session.broker_user_id = system_broker_user_id
                    session.created_at = datetime.utcnow()
                    db.commit()
                except Exception as exc:
                    db.rollback()
                    logger.warning("Failed to sync session token from system token (%s)", type(exc).__name__)
            return build_kite_client(system_session.access_token, session_id="system")

    return build_kite_client(session.access_token, session_id=session_id)


def get_system_access_token(db: Session) -> Optional[str]:
    session = db.query(KiteSession).filter_by(session_id="system").first()
    return session.access_token if session else None


def make_account_id(broker_user_id: Optional[str]) -> Optional[str]:
    if not broker_user_id:
        return None
    value = str(broker_user_id).strip()
    if not value:
        return None
    return f"kite:{value}"


_VERIFIED_ACCOUNT_CAPACITY = 128
_verified_accounts: OrderedDict[bytes, Optional[str]] = OrderedDict()
_verified_accounts_lock = Lock()


def _system_token_account(token: str, session_factory) -> Optional[str]:
    try:
        with (session_factory or SessionLocal)() as db:
            system = db.query(KiteSession).filter_by(session_id="system").first()
            if system is not None and token == system.access_token:
                return make_account_id(system.broker_user_id)
    except Exception:
        logger.warning("Unable to read the system Kite account")
    return None


def get_client_account_id(kite: KiteConnect, *, session_factory=None) -> Optional[str]:
    """Resolve the account of the token actually installed on the client."""
    token = getattr(kite, "access_token", None)
    if not isinstance(token, str) or not token:
        return None
    token_hash = hashlib.sha256(token.encode()).digest()
    with _verified_accounts_lock:
        has_cache = token_hash in _verified_accounts
        cached = _verified_accounts.get(token_hash)
        if has_cache:
            _verified_accounts.move_to_end(token_hash)
    if has_cache:
        # System-derived identities remain valid only for the current system token.
        return cached if cached is not None else _system_token_account(token, session_factory)
    system_fallback = False
    try:
        profile = kite.profile()
        user_id = profile.get("user_id")
        account = make_account_id(user_id) if isinstance(user_id, str) else None
    except Exception:
        logger.warning("Unable to verify Kite client account through profile")
        account = _system_token_account(token, session_factory)
        system_fallback = True
    if account is not None:
        with _verified_accounts_lock:
            if not system_fallback or token_hash not in _verified_accounts:
                _verified_accounts[token_hash] = None if system_fallback else account
            _verified_accounts.move_to_end(token_hash)
            if len(_verified_accounts) > _VERIFIED_ACCOUNT_CAPACITY:
                _verified_accounts.popitem(last=False)
    return account


def get_session_account_id(db: Session, session_id: str) -> Optional[str]:
    session = db.query(KiteSession).filter_by(session_id=session_id).first()
    if not session:
        return None
    return make_account_id(getattr(session, "broker_user_id", None))


def upsert_kite_session(
    db: Session,
    session_id: str,
    access_token: str,
    broker_user_id: Optional[str] = None,
) -> KiteSession:
    session = db.query(KiteSession).filter_by(session_id=session_id).first()
    now_dt = datetime.utcnow()
    if session:
        session.access_token = access_token
        if broker_user_id:
            session.broker_user_id = broker_user_id
        session.created_at = now_dt
        return session

    session = KiteSession(
        session_id=session_id,
        access_token=access_token,
        broker_user_id=broker_user_id,
        created_at=now_dt,
    )
    db.add(session)
    return session


def rotate_broker_access_token(
    db: Session,
    access_token: str,
    broker_user_id: Optional[str] = None,
) -> int:
    """
    Keep the system token and all active sessions for the same broker account in sync.
    Returns the number of updated non-system sessions.
    """
    upsert_kite_session(db, "system", access_token, broker_user_id=broker_user_id)

    if not broker_user_id:
        return 0

    now_dt = datetime.utcnow()
    updated = 0
    rows = db.query(KiteSession).filter(
        KiteSession.session_id != "system",
        or_(
            KiteSession.broker_user_id == broker_user_id,
            KiteSession.broker_user_id.is_(None),
        ),
    ).all()
    for session in rows:
        session.access_token = access_token
        session.broker_user_id = broker_user_id
        session.created_at = now_dt
        updated += 1
    return updated
