"""The persisted live-lane setting row and the writes that change it.

``platform_live_settings`` is the operator's per-lane answer to "which lanes may
take NEW exposure", persisted so a change takes effect without a redeploy. It
gates nothing else: reductions, exits, the MIS square-off, repair and flatten
keep working while a lane is closed, exactly as they did when
``HOSTED_LIVE_LANES`` was the only source.

The same row also carries the account-wide ``account_daily_loss_cap_inr``. It is
**stored, never enforced, here**: admission reads it and refuses an
exposure-increasing live plan once the broker's own day P&L is at or below the
cap (``backend.strategies.daily_loss``).

Two properties this module owes the live path:

* **Default deny, never a widened fail-open.** An absent row, an absent lane key,
  a non-boolean value and an unreadable database all mean "that lane is not
  open". A database that cannot be read falls back to the deployment env
  allowlist (the documented default), never to "every lane".
* **Every change is audited.** The new map and its audit row (actor, reason,
  previous map) are written in ONE transaction, so a settings change can never
  be legible without its author.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Mapping, Optional

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.platform.models import (
    LIVE_SETTINGS_SINGLETON_ID,
    PlatformLiveSetting,
    PlatformLiveSettingAudit,
)

logger = logging.getLogger(__name__)

#: The public lane names an operator chooses between. Exactly the lanes the live
#: executor maps plan kinds for (``live_service.KNOWN_LIVE_LANES``), so this map
#: cannot drift into naming a lane nothing can execute.
LIVE_LANE_KEYS = ("cnc", "mis", "futures", "options")

#: Set by tests to pin the session factory without touching the real database.
_session_factory_override: Optional[Callable[[], Any]] = None

#: Databases already reported unreadable, so a pre-migration deployment warns
#: once per process instead of on every release pass.
_WARNED_UNREADABLE: set = set()


def platform_session_factory(
    session_factory: Optional[Callable[[], Any]] = None,
) -> Callable[[], Any]:
    """The session factory to use: an explicit one, a test override, else the app's."""
    if session_factory is not None:
        return session_factory
    if _session_factory_override is not None:
        return _session_factory_override()
    from backend.app.database import SessionLocal

    return SessionLocal


def _as_flag(value: Any) -> bool:
    """Only a real boolean (or 0/1) opens a lane.

    A string such as ``"false"`` is truthy in Python, so coercing everything
    would turn a hand-edited row into an open lane. Anything that is not a
    boolean/0-1 - including a missing key - is NOT an opening answer.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return False


def normalise_lanes(raw: Optional[Mapping[str, Any]]) -> Dict[str, bool]:
    """The full lane map, with every unknown/missing lane closed."""
    source = raw or {}
    return {lane: _as_flag(source.get(lane)) for lane in LIVE_LANE_KEYS}


@dataclass(frozen=True)
class PersistedLaneSettings:
    """The stored lane map (and account day-loss cap) plus who last wrote it."""

    lanes: Dict[str, bool]
    updated_at: Optional[datetime]
    updated_by: Optional[str]
    account_daily_loss_cap_inr: Optional[float] = None
    account_daily_loss_mode: str = "disabled"


class _Unset:
    """Sentinel type: "the caller did not name this field, so preserve the stored one"."""


#: Passed as ``account_daily_loss_cap_inr`` when a caller wants the stored value
#: left untouched (a lanes-only PUT must not silently clear a configured cap).
UNSET = _Unset()


class SettingsUnavailable(RuntimeError):
    """The persisted policy could not be verified."""


class StaleLiveSettings(ValueError):
    """An intervening settings write requires a new owner review."""


class InvalidLossPolicy(ValueError):
    """A submitted mode and threshold do not describe a valid policy."""


def _validated_cap(mode: str, value: Any) -> Optional[float]:
    if mode == "disabled" and value is None:
        return None
    if mode not in ("automatic", "alert_only") or value is None:
        raise InvalidLossPolicy("Specify a threshold for automatic or alert_only, null for disabled")
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and 0 <= amount < 10**16 and amount == amount.quantize(Decimal("0.01")):
            return float(amount)
    except InvalidOperation:
        pass
    raise InvalidLossPolicy("Use a nonnegative INR amount with at most two decimal places")


def read_live_settings(
    session_factory: Optional[Callable[[], Any]] = None,
    *,
    strict: bool = False,
) -> Optional[PersistedLaneSettings]:
    """A verified absent row returns None. Risk readers require strict=True."""
    try:
        factory = platform_session_factory(session_factory)
        with factory() as session:
            row = session.execute(
                select(PlatformLiveSetting).where(
                    PlatformLiveSetting.settings_id == LIVE_SETTINGS_SINGLETON_ID
                )
            ).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001 - strict readers must distinguish a failed read
        marker = type(exc).__name__
        if marker not in _WARNED_UNREADABLE:
            _WARNED_UNREADABLE.add(marker)
            logger.warning(
                "platform live settings could not be read (%s); falling back to "
                "the deployment lane allowlist",
                marker,
            )
        if strict:
            raise SettingsUnavailable("Account loss settings unavailable") from exc
        return None
    if row is None:
        return None
    mode = row.account_daily_loss_mode
    try:
        cap = _validated_cap(mode, row.account_daily_loss_cap_inr)
    except InvalidLossPolicy:
        mode, cap = "unknown", None
    return PersistedLaneSettings(
        lanes=normalise_lanes(row.lanes),
        updated_at=row.updated_at,
        updated_by=row.updated_by,
        account_daily_loss_cap_inr=cap,
        account_daily_loss_mode=mode,
    )


def live_entry_lanes_open(session: Any, *, lane: Optional[str] = None) -> bool:
    """Read the effective lane map in the transaction admitting the entry."""
    row = session.execute(
        select(PlatformLiveSetting).where(
            PlatformLiveSetting.settings_id == LIVE_SETTINGS_SINGLETON_ID
        ).with_for_update(read=True)
    ).scalar_one_or_none()
    if row is not None:
        if not isinstance(row.lanes, Mapping):
            raise ValueError("Invalid live lane map")
        lanes = normalise_lanes(row.lanes)
        return lanes.get(lane, False) if lane else any(lanes.values())
    import os
    from backend.strategies.live_service import enabled_live_lanes

    lanes = enabled_live_lanes(os.environ)
    return lane in lanes if lane else bool(lanes)


def _write_once(
    session: Any,
    lanes: Dict[str, bool],
    *,
    account_daily_loss_cap_inr: Any,
    account_daily_loss_mode: Any,
    require_explicit_mode: bool,
    expected_updated_at: Any,
    actor_id: str,
    reason: Optional[str],
    moment: datetime,
) -> tuple:
    """Write the row and its audit row. Returns the stored mode and cap."""
    row = session.execute(
        select(PlatformLiveSetting).where(
            PlatformLiveSetting.settings_id == LIVE_SETTINGS_SINGLETON_ID
        )
    ).scalar_one_or_none()
    if expected_updated_at is not UNSET and expected_updated_at != (row.updated_at if row else None):
        raise StaleLiveSettings("Live settings changed. Refresh and review the current settings.")
    previous = normalise_lanes(row.lanes) if row is not None else {}
    previous_cap = row.account_daily_loss_cap_inr if row else None
    previous_mode = row.account_daily_loss_mode if row else "disabled"
    previous_amount = float(previous_cap) if previous_cap is not None else None
    cap = previous_cap if account_daily_loss_cap_inr is UNSET else account_daily_loss_cap_inr
    mode = account_daily_loss_mode
    if mode is UNSET:
        mode = previous_mode
        if row is None and cap is not None and not require_explicit_mode:
            # Preserve trusted initial provisioning through the Python helper.
            mode = "automatic"
        elif account_daily_loss_cap_inr is not UNSET and mode != "automatic":
            if cap != previous_amount:
                raise InvalidLossPolicy("Specify account_daily_loss_mode to change the threshold")
            cap = previous_cap
    elif account_daily_loss_cap_inr is UNSET:
        raise InvalidLossPolicy("Specify account_daily_loss_cap_inr with account_daily_loss_mode")
    stored_cap = _validated_cap(mode, cap)
    # A loss form from an older client can carry a pre-kill lane map.
    if (require_explicit_mode and row is not None and lanes != previous
            and (account_daily_loss_cap_inr is not UNSET or account_daily_loss_mode is not UNSET)):
        raise StaleLiveSettings("Update lanes and loss policy separately.")
    if row is None:
        session.add(
            PlatformLiveSetting(
                settings_id=LIVE_SETTINGS_SINGLETON_ID,
                lanes=lanes,
                account_daily_loss_cap_inr=cap,
                account_daily_loss_mode=mode,
                updated_by=actor_id,
                updated_at=moment,
            )
        )
    else:
        row.lanes = lanes
        if mode != previous_mode or stored_cap != previous_amount:
            row.loss_alert_state = row.loss_alert_claimed_at = None
        row.account_daily_loss_mode = mode
        row.account_daily_loss_cap_inr = cap
        row.updated_by = actor_id
        row.updated_at = moment
    session.add(
        PlatformLiveSettingAudit(
            actor_id=actor_id,
            reason=(str(reason).strip() or None) if reason is not None else None,
            previous_lanes=previous,
            lanes=lanes,
            previous_account_daily_loss_mode=previous_mode,
            account_daily_loss_mode=mode,
            previous_account_daily_loss_cap_inr=previous_cap,
            account_daily_loss_cap_inr=cap,
            created_at=moment,
        )
    )
    return mode, stored_cap


def update_live_settings(
    lanes: Mapping[str, Any],
    *,
    actor_id: str,
    reason: Optional[str] = None,
    account_daily_loss_cap_inr: Any = UNSET,
    account_daily_loss_mode: Any = UNSET,
    require_explicit_mode: bool = False,
    expected_updated_at: Any = UNSET,
    session_factory: Optional[Callable[[], Any]] = None,
    now: Optional[datetime] = None,
    on_write: Optional[Callable[[Any], None]] = None,
) -> PersistedLaneSettings:
    """Persist the lane map and audit, with an optional same-transaction checkpoint.

    Two owners saving at once would otherwise both see "no row" and both insert;
    the loser's write is retried as an update once, so the singleton stays a
    singleton and the last committed write wins rather than erroring at the
    operator.
    """
    settings = normalise_lanes(lanes)
    actor = str(actor_id or "").strip()
    if not actor:
        raise ValueError("actor_id is required to change live lane settings")
    moment = now or datetime.now(timezone.utc)
    factory = platform_session_factory(session_factory)

    for attempt in (1, 2):
        try:
            with factory() as session:
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(text("SELECT pg_advisory_xact_lock(hashtext('platform-live-settings'))"))
                stored_mode, stored_cap = _write_once(
                    session,
                    settings,
                    account_daily_loss_cap_inr=account_daily_loss_cap_inr,
                    account_daily_loss_mode=account_daily_loss_mode,
                    require_explicit_mode=require_explicit_mode,
                    expected_updated_at=expected_updated_at,
                    actor_id=actor,
                    reason=reason,
                    moment=moment,
                )
                if on_write is not None:
                    on_write(session)
                session.commit()
            break
        except IntegrityError:
            if attempt == 2:
                raise
            logger.info(
                "platform live settings insert lost a race; retrying as an update"
            )

    return PersistedLaneSettings(
        lanes=settings,
        updated_at=moment,
        updated_by=actor,
        account_daily_loss_cap_inr=stored_cap,
        account_daily_loss_mode=stored_mode,
    )


def owner_lane_change(session, since):
    """First authenticated lane change after a command, excluding automatic writes."""
    rows = session.execute(select(PlatformLiveSettingAudit).where(
        PlatformLiveSettingAudit.actor_id.like("app:%"),
        PlatformLiveSettingAudit.created_at >= since,
    ).order_by(PlatformLiveSettingAudit.created_at, PlatformLiveSettingAudit.audit_id)).scalars()
    for row in rows:
        if normalise_lanes(row.previous_lanes) != normalise_lanes(row.lanes):
            return {"actor_id": row.actor_id, "audit_id": row.audit_id, "created_at": row.created_at.isoformat()}
    return None


__all__ = [
    "LIVE_LANE_KEYS",
    "UNSET",
    "PersistedLaneSettings",
    "normalise_lanes",
    "platform_session_factory",
    "read_live_settings",
    "update_live_settings",
]
