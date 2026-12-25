"""Database storage for the single admin password.

``password_hash`` stays NULL until browser setup or the first password change.
``version`` is carried in session cookies, so a change ends sessions in every
process. Access checks cache it briefly; login, refresh and writes never do.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import text


logger = logging.getLogger(__name__)

CACHE_SECONDS = 5.0  # longest an old cookie survives a change made by another process
RETRY_SECONDS = 1.0
SETUP_CODE_MINUTES = 15


class CredentialUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Credential:
    password_hash: Optional[str] = None
    version: int = 0


_version: Optional[int] = None
_checked_at = float("-inf")
_failed = False


def _session():
    from backend.app.database import SessionLocal

    return SessionLocal()


def _unavailable(exc: Exception) -> CredentialUnavailable:
    # Type only: driver messages can carry statement parameters.
    logger.warning("admin credential database access failed (%s)", type(exc).__name__)
    return CredentialUnavailable("Admin credential storage is unavailable")


def read() -> Credential:
    """Only an empty credential record permits legacy sign-in. A missing table is an error."""
    try:
        with _session() as db:
            row = db.execute(
                text("SELECT password_hash, version FROM app_admin_credential WHERE id = 1")
            ).first()
    except Exception as exc:
        raise _unavailable(exc) from None
    if row is None or not row[0]:
        return Credential()
    return Credential(row[0], int(row[1]))


def remember(version: int) -> None:
    global _version, _checked_at, _failed
    _version = version
    _checked_at = time.monotonic()
    _failed = False


def fresh() -> Credential:
    credential = read()
    remember(credential.version)
    return credential


def is_fresh() -> bool:
    return time.monotonic() - _checked_at < (RETRY_SECONDS if _failed else CACHE_SECONDS)


def unavailable() -> bool:
    return _failed


def session_version() -> int:
    """Cached version for checking access cookies."""
    global _checked_at, _failed
    if not is_fresh():
        try:
            fresh()
        except CredentialUnavailable:
            _failed = True
            _checked_at = time.monotonic()
    if _version is None or unavailable():
        raise CredentialUnavailable("Admin credential storage is unavailable")
    return _version


def reset_cache() -> None:
    global _version, _checked_at, _failed
    _version, _failed = None, False
    _checked_at = float("-inf")


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8", "surrogatepass")).hexdigest()


def _one(statement: str, **params):
    try:
        with _session() as db:
            row = db.execute(text(statement), params).first()
            db.commit()
            return row
    except Exception as exc:
        raise _unavailable(exc) from None


def issue_setup_code() -> Optional[str]:
    """Replace any earlier code. None when a password already exists."""
    code = secrets.token_urlsafe(32)
    row = _one(
        """
        INSERT INTO app_admin_credential (id, setup_digest, setup_expires_at)
        VALUES (1, :digest, now() + make_interval(mins => :minutes))
        ON CONFLICT (id) DO UPDATE SET setup_digest = excluded.setup_digest,
            setup_expires_at = excluded.setup_expires_at, updated_at = now()
        WHERE app_admin_credential.password_hash IS NULL
        RETURNING id
        """,
        digest=_digest(code),
        minutes=SETUP_CODE_MINUTES,
    )
    return code if row else None


_LIVE_CODE = """id = 1 AND password_hash IS NULL AND setup_digest = :digest
    AND setup_expires_at > now()"""


def setup_code_is_valid(code: str) -> bool:
    return _one(f"SELECT 1 FROM app_admin_credential WHERE {_LIVE_CODE}", digest=_digest(code)) is not None


def consume_setup_code(code: str, password_hash: str) -> Optional[int]:
    """Atomically spend the code and set the first password."""
    row = _one(
        f"""
        UPDATE app_admin_credential SET password_hash = :password_hash, version = version + 1,
            setup_digest = NULL, setup_expires_at = NULL, updated_at = now()
        WHERE {_LIVE_CODE}
        RETURNING version
        """,
        digest=_digest(code),
        password_hash=password_hash,
    )
    return int(row[0]) if row else None


def replace_password(password_hash: str, expected_version: int) -> Optional[int]:
    """Compare-and-swap on version. None when another change got there first."""
    row = _one(
        """
        INSERT INTO app_admin_credential AS stored (id, password_hash, version)
        SELECT 1, :password_hash, 1
        WHERE :expected = 0 OR EXISTS (SELECT 1 FROM app_admin_credential WHERE id = 1)
        ON CONFLICT (id) DO UPDATE SET password_hash = excluded.password_hash,
            version = stored.version + 1, setup_digest = NULL, setup_expires_at = NULL,
            updated_at = now()
        WHERE CASE WHEN stored.password_hash IS NULL THEN 0 ELSE stored.version END = :expected
        RETURNING version
        """,
        password_hash=password_hash,
        expected=expected_version,
    )
    return int(row[0]) if row else None
