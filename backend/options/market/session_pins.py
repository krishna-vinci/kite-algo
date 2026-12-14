"""Database-backed reasons that keep option-chain sessions running."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

logger = logging.getLogger(__name__)


class PinRequirements(dict[str, set[str]]):
    """Pin map carrying whether the database read itself failed."""

    def __init__(self, *args: Any, read_failed: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.read_failed = read_failed


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return []
        return decoded if isinstance(decoded, list) else []
    return []


def _underlying(value: Any) -> str:
    return str(value or "").strip().upper()


def required_underlyings(session_factory: Any) -> dict[str, set[str]]:
    """Return option-chain underlyings pinned by positions or hosted strategy work.

    Reads are fail-safe: a database error returns an empty mapping and is marked
    on the concrete mapping so the session manager can retain its last good pins.
    """
    pins: PinRequirements = PinRequirements()
    session = None
    try:
        session = session_factory()
        position_rows = (
            session.execute(
                text(
                    """
                    SELECT s.legs, p.resolved_plan
                    FROM public.option_protection_owners o
                    JOIN public.option_run_states s
                      ON s.strategy_run_id = o.option_run_id
                    LEFT JOIN public.strategy_plan_option_runs r
                      ON r.option_run_id = o.option_run_id
                     AND r.phase = 'entry'
                    LEFT JOIN public.strategy_plans p
                      ON p.plan_id = r.plan_id
                    WHERE o.state = 'active'
                    """
                )
            )
            .mappings()
            .all()
        )
        for row in position_rows:
            underlying = ""
            for leg in _json_list(row.get("legs")):
                if isinstance(leg, dict):
                    underlying = _underlying(leg.get("underlying"))
                    if underlying:
                        break
            if not underlying:
                underlying = _underlying(
                    _json_object(row.get("resolved_plan")).get("underlying")
                )
            if underlying:
                pins.setdefault(underlying, set()).add("position")

        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        strategy_rows = (
            session.execute(
                text(
                    """
                    SELECT p.resolved_plan
                    FROM public.strategy_jobs j
                    JOIN public.strategy_plans p
                      ON p.job_id = j.id
                    WHERE j.status IN ('queued', 'starting', 'running')
                      AND p.plan_id IS NOT NULL
                      AND p.plan_kind = 'option_structure'
                      AND p.created_at >= :cutoff
                    """
                ),
                {"cutoff": cutoff},
            )
            .mappings()
            .all()
        )
        for row in strategy_rows:
            underlying = _underlying(
                _json_object(row.get("resolved_plan")).get("underlying")
            )
            if underlying:
                pins.setdefault(underlying, set()).add("strategy")
        return pins
    except Exception as exc:  # noqa: BLE001 - pin reads must never stop sessions
        logger.warning("Unable to read option session pins: %s", exc, exc_info=True)
        return PinRequirements(read_failed=True)
    finally:
        if session is not None:
            session.close()


#: Run states whose legs must keep a live price: open, pending entry, adjusting or exiting.
LIVE_RUN_STATUSES = (
    "entering",
    "entered",
    "adjusting",
    "partial_entry",
    "cleanup_required",
    "exit_previewed",
    "exiting",
    "partial_exit",
)


class OpenRunLegs:
    """Legs and underlyings of every open or pending option run (live and paper)."""

    def __init__(self) -> None:
        self.tokens: set[int] = set()
        self.symbols: set[tuple[str, str]] = set()  # (exchange, tradingsymbol) without a token
        self.underlyings: set[str] = set()
        self.read_failed = False


def open_run_legs(session_factory: Any) -> OpenRunLegs:
    """Read every leg of every open or pending option run, whatever its protection rules.

    Fail-safe: a database error marks ``read_failed`` so the caller keeps its last good set.
    """
    result = OpenRunLegs()
    session = None
    try:
        session = session_factory()
        rows = (
            session.execute(
                text(
                    "SELECT legs FROM public.option_run_states WHERE status = ANY(:statuses)"
                ),
                {"statuses": list(LIVE_RUN_STATUSES)},
            )
            .mappings()
            .all()
        )
        for row in rows:
            for leg in _json_list(row.get("legs")):
                if not isinstance(leg, dict):
                    continue
                underlying = _underlying(leg.get("underlying"))
                if underlying:
                    result.underlyings.add(underlying)
                try:
                    result.tokens.add(int(leg["instrument_token"]))
                    continue
                except (KeyError, TypeError, ValueError):
                    pass
                symbol = str(leg.get("tradingsymbol") or "").strip()
                if symbol:
                    result.symbols.add((str(leg.get("exchange") or "NFO").strip().upper(), symbol))
    except Exception as exc:  # noqa: BLE001 - pin reads must never stop the positions worker
        logger.warning("Unable to read open option run legs: %s", exc, exc_info=True)
        result.read_failed = True
    finally:
        if session is not None:
            session.close()
    return result


def resolve_pinned_tokens(legs: OpenRunLegs, instrument_repo: Any) -> set[int]:
    """Tokens for the legs (by token or by symbol) plus every underlying's index token."""
    tokens = set(legs.tokens)
    for exchange, symbol in legs.symbols:
        try:
            instrument = instrument_repo.get_instrument_by_exchange_symbol(exchange, symbol)
        except Exception:  # noqa: BLE001 - one unresolvable symbol must not hide the rest
            continue
        if instrument and instrument.get("instrument_token") is not None:
            tokens.add(int(instrument["instrument_token"]))
    for underlying in legs.underlyings:
        try:
            spot = instrument_repo.get_spot_token(underlying)
        except Exception:  # noqa: BLE001
            continue
        if spot is not None:
            tokens.add(int(spot))
    return tokens
