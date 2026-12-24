"""The platform's OWN staged structure exit, derived server-side (D-6/D-8).

The worker-protection runtime has to be able to protect a hedged option structure
whose child is dead. The generic exit is a whole-book liquidation: it is the right
answer for a MIS position, and the WRONG answer for a structure, because a
structure's short carries unlimited liability and its long is what bounds it. A
whole-book basket that sells the long with (or before) the short opens exactly the
naked window the structure was built to avoid.

This module is the missing engine adapter. It derives the exit actions from
SERVER-SIDE evidence only:

* the durable option run bound to the worker run (its own legs and its own
  confirmed trades - never a caller's position list and never the strategy's
  aggregate projection, which mixes structures that share a contract);
* the existing ``build_structure_exit_orders`` rule (shorts close first; a hedge
  is released only once EVERY short the run holds is PROVEN fully closed);
* the run's own durable stage records, Kite write claims and the ordinary
  ingestion facts for what has already been sent and what has actually filled;
* fresh Kite net positions for live automatic stages, to cap each close and
  confirm that no short remains on the structure's coordinates before a hedge sells.

Four properties matter, and each is asserted by tests:

1. **No caller order list is trusted.** ``recommended_exit_orders`` from an
   evaluator is never submitted; only server-derived orders can reach a broker.
2. **A stage is durable BEFORE the send.** The stage claim - its digest, its
   deterministic client order references and the EXACT per-leg quantities - is
   written to the run's own durable record (under the run store's row lock) before
   the broker call. A crash between acceptance and recording therefore leaves a
   ``sending`` claim that is reconciled from the platform's pre-send records; the
   stage is never re-sent, and a changed evidence digest can never turn the same
   stage into a second, larger order.
3. **Only OUTSTANDING quantity is netted.** A working order counts its unfilled
   remainder. Retrying a live leg requires terminal broker evidence and the
   corresponding fills in the run's own position.
4. **Own fills come from ordinary ingestion.** Confirmed trades for the platform's
   protection orders are read from ``order_trade_fills`` and recorded against the
   run's own leg ids, idempotently per trade. No second ledger, and no test-only
   shortcut: a short is proven closed by the same rows production writes.

Nothing here needs the child's credential: the platform's own broker session and
its own attribution carry the exit, which is what keeps a risk-REDUCING action
available after the child's authority is gone. It never re-grants that authority.
"""

from __future__ import annotations

import asyncio
from backend.broker_api.instruments.instruments_repository import options_exchange_for_symbol

import hashlib
import json
import uuid
from time import monotonic
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence

from sqlalchemy import bindparam, text

from backend.app.database import SessionLocal
from backend.broker_api.orders.admission import TERMINAL_ORDER_STATUSES
from backend.broker_api.orders.projection_status import DERIVED_ORDER_STATUSES
from backend.execution.reduction.metadata import MetadataMissing
from backend.execution.reduction.models import BrokerPosition
from backend.execution.reduction.positions import PositionsUnavailable
from backend.execution.reduction.sizing import size_reduction, unreserved_quantity
from backend.options.execution.durable_store import OWNER_EXIT_ACTION, owner_exit_stage_refusal
from backend.strategies.manual_intervention import closed_legs
from backend.strategies.market_session import IST

#: Stage states. ``sending`` is the durable pre-send claim; the others are the
#: outcomes it resolves to. An unresolved ``sending`` stage NEVER re-sends.
STAGE_SENDING = "sending"
STAGE_SUBMITTED = "submitted"
STAGE_PARTIAL = "partial"
STAGE_REJECTED = "rejected"
STAGE_UNKNOWN = "unknown"
BROKER_POSITIONS_UNAVAILABLE = "BROKER_POSITIONS_UNAVAILABLE"

RESOLVED_STAGE_STATES = (STAGE_SUBMITTED, STAGE_PARTIAL, STAGE_REJECTED, STAGE_UNKNOWN)


def _resolved_within(record: Mapping[str, Any], seconds: float) -> bool:
    if seconds <= 0:
        return False
    try:
        resolved = datetime.fromisoformat(str(record.get("resolved_at") or record.get("recorded_at")))
    except (TypeError, ValueError):
        return False
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - resolved).total_seconds() < seconds

#: Owner-row resolution refusals (B2.4). The owner row is the worker-run ->
#: option-run relation that MOVES at a handover, so an unreadable owner table is
#: a refusal: falling back to the creation-time metadata binding would resolve a
#: structure to a superseded owner's run.
OWNER_UNREADABLE = "protection_owner_unreadable"
#: The creation-time binding and the structure's CURRENT owner disagree.
BINDING_CONFLICT = "option_run_binding_conflict"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()[:20]


def _stage_records(run: Any) -> List[Dict[str, Any]]:
    """Every stage record one run carries, oldest first."""
    return [
        dict(row)
        for row in (getattr(run, "orders", []) or [])
        if isinstance(row, Mapping) and row.get("stage_digest")
    ]


def _physical_legs(leg):
    if "physical_orders" not in leg:
        yield leg
        return
    for order in leg["physical_orders"]:
        yield {**leg, "order_id": order["order_id"], "quantity": order["quantity"]}


def unresolved_stage_claim(orders: Any) -> Optional[Dict[str, Any]]:
    """The newest stage claim in ``orders`` that has NOT resolved, if any.

    A ``sending`` claim means the platform committed to a stage and does not
    know whether the broker accepted it. It is reconciled from the platform's
    own pre-send records; until then NOTHING new is sent, because the retry key
    of a stage whose evidence moved is not the key of the stage that may be
    live.

    This is a MODULE-level rule on purpose: the staged-exit engine, the governed
    exit path and the owned-work snapshot all have to agree on what "an
    unresolved protective stage" means, and two implementations would eventually
    disagree.
    """
    if isinstance(orders, (str, bytes, bytearray)):
        # A raw database row may hand back the JSON text rather than a list.
        try:
            orders = json.loads(orders)
        except ValueError:
            # Unreadable stage records are NOT "no unresolved stage": the
            # platform cannot prove the stage settled, so it stays claimed.
            return {"state": STAGE_UNKNOWN, "reason": "stage_records_unreadable"}
    if orders is None:
        orders = []
    if not isinstance(orders, (list, tuple)):
        return {"state": STAGE_UNKNOWN, "reason": "stage_records_unreadable"}
    # Attempt-FENCED: a claim and its resolution are keyed by
    # ``(stage digest, attempt)``, so an old attempt's outcome can never
    # resolve a newer attempt's claim. ``unknown`` is UNRESOLVED work, not a
    # settled outcome: it keeps the claim (and every later attempt) blocked
    # until durable evidence covers every leg.
    claims: Dict[tuple, Dict[str, Any]] = {}
    order: List[tuple] = []
    for row in list(orders or []):
        if not isinstance(row, Mapping) or not row.get("stage_digest"):
            continue
        record = dict(row)
        digest = str(record.get("stage_digest") or "")
        if not digest:
            continue
        key = (digest, int(record.get("attempt") or 1))
        if str(record.get("state")) in (STAGE_SENDING, STAGE_UNKNOWN) and key not in claims:
            order.append(key)
        claims[key] = record
    for key in reversed(order):
        if str(claims[key].get("state")) in (STAGE_SENDING, STAGE_UNKNOWN):
            return claims[key]
    return None


#: The ``metadata`` key a ROLL keeps the legs it RELEASED under (B2.2 S2/S4):
#: a bounded list of ``{"generation", "structure_digest", "legs"}`` entries.
#: Both roll writers use it - paper ``_option_run_generation`` and the live
#: lane ledger - so the reader below is the one place that knows its shape.
STRUCTURE_GENERATION_HISTORY = "structure_generation_history"


class UnreadableLegHistory(RuntimeError):
    """A run's recorded earlier leg generations cannot be read."""


def _recorded_history_legs(run: Any) -> List[Dict[str, Any]]:
    """The legs of every earlier generation ``run`` recorded, in written order.

    Raises :class:`UnreadableLegHistory` when the record exists but cannot be
    read. A run whose released legs cannot be read is treated as AMBIGUOUS,
    never as a run holding FEWER legs than it does: a trade on an unread leg id
    would otherwise look like a foreign fill.
    """
    metadata = getattr(run, "metadata", None)
    if metadata is None:
        return []
    if not isinstance(metadata, Mapping):
        raise UnreadableLegHistory("option run metadata is not a mapping")
    raw = metadata.get(STRUCTURE_GENERATION_HISTORY)
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise UnreadableLegHistory("structure_generation_history is not a list")
    legs: List[Dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            raise UnreadableLegHistory("generation entry is not a mapping")
        entry_legs = entry.get("legs")
        if entry_legs is None:
            continue
        if isinstance(entry_legs, (str, bytes)) or not isinstance(
            entry_legs, (list, tuple)
        ):
            raise UnreadableLegHistory("generation legs are not a list")
        for leg in entry_legs:
            if not isinstance(leg, Mapping):
                raise UnreadableLegHistory("generation leg is not a mapping")
            legs.append(dict(leg))
    return legs


def known_run_legs(run: Any) -> List[Dict[str, Any]]:
    """Every leg the run still accounts for: the held ones, then the released.

    A run's OWN trades outlive a roll: the roll re-keys ``run.legs`` to the new
    generation, but the old generation's confirmed fills keep their old leg
    ids. Those legs are still the run's own book - a released one nets to ZERO,
    and a released one that nets NON-ZERO is residual exposure the exit must
    close - so one helper answers for the repair path, the owner exit and this
    protection exit alike (:meth:`StagedStructureExit.known_run_legs`).

    A leg is returned ONCE. An adjust that KEEPS a leg records the generation it
    kept it from, so that leg is in the held set AND in the history - and it is
    still one leg. Returning it twice would plan its close twice and read its
    proof as double, which is exactly the oversize the bounded exit prevents.
    """
    current = [dict(leg or {}) for leg in (getattr(run, "legs", []) or [])]
    known: List[Dict[str, Any]] = []
    seen: set = set()
    for leg in current + _recorded_history_legs(run):
        leg_id = str(leg.get("leg_id") or "")
        if leg_id:
            if leg_id in seen:
                continue
            seen.add(leg_id)
        known.append(leg)
    return known


class StagedStructureExit:
    """Derive and submit ONE stage of a bounded structure exit."""

    def __init__(
        self,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
        run_store: Any = None,
        place_orders: Optional[Callable[..., Any]] = None,
        load_broker_positions: Optional[Callable[[str], Awaitable[dict[tuple[str, str, str], BrokerPosition]]]] = None,
        load_broker_orders: Optional[Callable[[], Awaitable[list]]] = None,
        notify_broker_cap: Optional[Callable[[str], None]] = None,
        before_exit: Optional[Callable[[str], Awaitable[bool]]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        lease_seconds: float = 300.0,
    ) -> None:
        self.session_factory = session_factory or SessionLocal
        self._run_store = run_store
        #: The broker boundary, called as
        #: ``place_orders(account_id=..., worker_run_id=..., option_run_id=...,
        #: structure_digest=..., legs=[{index,tradingsymbol,transaction_type,
        #: quantity,client_order_ref}], idempotency_key=...)`` and answering
        #: ``{"legs": [{"index": int, "order_id": str|None, "error": str|None}]}``.
        #: ``None`` means the platform cannot place anything, so the stage is
        #: refused (never simulated).
        self._place_orders = place_orders
        self._load_broker_positions = load_broker_positions
        self._load_broker_orders = load_broker_orders
        self._notify_broker_cap = notify_broker_cap
        self._before_exit = before_exit
        self._clock = clock or _utcnow
        #: This sender's identity and how long its stage claim is stamped as
        #: exclusive. The claim is taken under the run's row lock, so two senders can
        #: never both own one stage; the lease is an OBSERVATION a later pass may
        #: report, NOT proof that the owner is gone. There is no fence at the broker
        #: write, so an owner paused past its lease can still send: missing pre-send
        #: records are never read as absence on the strength of elapsed time alone.
        self.owner = f"staged-exit-{uuid.uuid4().hex[:12]}"
        self.lease_seconds = float(lease_seconds)

    # -- collaborators ------------------------------------------------------

    def _runs(self) -> Any:
        if self._run_store is None:
            from backend.options.execution.durable_store import DurableOptionRunStore

            self._run_store = DurableOptionRunStore(session_factory=self.session_factory)
        return self._run_store

    # -- run resolution -----------------------------------------------------

    def resolve_run_for_worker_run(
        self, *, worker_run_id: str, account_id: str = ""
    ) -> tuple[Optional[Any], Dict[str, Any]]:
        """The ONE durable option run bound to a hosted worker run.

        Resolution is OWNER ROW FIRST (B2.4): the ACTIVE protection owner row whose
        ``owner_run_id`` is this worker run IS the relation between a hosted run
        and the structure it protects. The row MOVES when a handover transfers the
        structure to a successor, while the creation-time
        ``metadata.worker_run_id`` binding does not - so resolving from metadata
        after a handover would find nothing and leave the structure unprotected.

        The creation-time binding remains the FALLBACK, for the direct options API
        (where the caller chooses the worker run id as the option run id) and for
        runs that predate B2.4. It may only be used when NO active owner row names
        this worker run AND the run it resolves has no active owner of its own: a
        stale binding whose structure has moved is refused by name.

        More than one binding is AMBIGUOUS, not "pick the newest": a worker run
        whose structures cannot be told apart must not be declared complete on the
        strength of whichever row happened to be updated last. An owner row that
        CONTRADICTS the creation binding is a data error, not a preference; both
        refuse by name. An unreadable owner row refuses too (fail closed), never
        falling back silently to the stale metadata. The run's recorded account
        must also match the worker run's account in either shape - a run belonging
        to another account is never this run's.
        """
        run_id = str(worker_run_id or "")
        if not run_id:
            return None, {"reason": "no_bound_option_run", "worker_run_id": run_id}
        owner_candidates, owner_refusal = self._owner_bound_runs(
            run_id, account_id=account_id
        )
        if owner_refusal is not None:
            return None, owner_refusal
        if owner_candidates:
            return self._resolve_from_owner_row(
                run_id, owner_candidates, account_id=account_id
            )
        return self._resolve_from_metadata_binding(run_id, account_id=account_id)

    def _resolve_from_owner_row(
        self,
        run_id: str,
        owner_candidates: List[Dict[str, Any]],
        *,
        account_id: str,
    ) -> tuple[Optional[Any], Dict[str, Any]]:
        """Resolve through the ACTIVE owner row(s) naming this worker run."""

        if len(owner_candidates) > 1:
            return None, {
                "reason": "option_run_ambiguous",
                "source": "protection_owner",
                "worker_run_id": run_id,
                "candidates": sorted(
                    str(row["option_run_id"]) for row in owner_candidates
                ),
            }
        chosen = str(owner_candidates[0]["option_run_id"])
        metadata_candidates, metadata_refusal, metadata_mismatch = (
            self._metadata_bound_runs(run_id, account_id=account_id)
        )
        if metadata_refusal is not None or metadata_mismatch:
            # The creation-time binding does not agree with the row that owns the
            # structure NOW: refuse rather than pick, exactly as ambiguity does.
            return None, {
                "reason": BINDING_CONFLICT,
                "worker_run_id": run_id,
                "owner_run_candidates": [chosen],
                "metadata_candidates": list(metadata_candidates),
                "metadata_reason": (
                    None if metadata_refusal is None else metadata_refusal["reason"]
                ),
            }
        if metadata_candidates and metadata_candidates != [chosen]:
            return None, {
                "reason": BINDING_CONFLICT,
                "worker_run_id": run_id,
                "owner_run_candidates": [chosen],
                "metadata_candidates": list(metadata_candidates),
            }
        return self._runs().get_run(chosen), {
            "reason": "ok",
            "option_run_id": chosen,
            "candidates": 1,
            "source": "protection_owner",
        }

    def _resolve_from_metadata_binding(
        self, run_id: str, *, account_id: str
    ) -> tuple[Optional[Any], Dict[str, Any]]:
        """The pre-B2.4 / direct-options-API fallback."""

        candidates, refusal, _mismatch = self._metadata_bound_runs(
            run_id, account_id=account_id
        )
        if refusal is not None:
            return None, refusal
        if not candidates:
            return None, {"reason": "no_bound_option_run", "worker_run_id": run_id}
        if len(candidates) > 1:
            return None, {
                "reason": "option_run_ambiguous",
                "source": "metadata_binding",
                "worker_run_id": run_id,
                "candidates": list(candidates),
            }
        # The binding must not resolve a structure that now has a DIFFERENT active
        # owner: that run is superseded, and a superseded run must not act.
        stale, stale_refusal = self._active_owners_for_option_runs(candidates)
        if stale_refusal is not None:
            return None, stale_refusal
        if stale:
            return None, {
                "reason": BINDING_CONFLICT,
                "worker_run_id": run_id,
                "metadata_candidates": list(candidates),
                "current_owner_run_id": str(
                    (stale[0] or {}).get("owner_run_id") or ""
                ),
            }
        chosen = str(candidates[0])
        return self._runs().get_run(chosen), {
            "reason": "ok",
            "option_run_id": chosen,
            "candidates": 1,
            "source": "metadata_binding",
        }

    def _owner_bound_runs(
        self, run_id: str, *, account_id: str
    ) -> tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """The ACTIVE owner rows naming this worker run, or a named refusal.

        The creation-time binding is a SNAPSHOT; the owner row is the live record.
        An unreadable owner read therefore refuses by name - it never falls back to
        the snapshot, which after a handover names the predecessor.

        The row's account is checked the same way the creation binding's is: a row
        whose account is missing or different is a mismatch, and a mismatch refuses
        rather than being skipped.
        """

        rows, refusal = self._owner_rows(
            "owner_run_id = :run_id",
            {"run_id": run_id},
            refusal_extra={"worker_run_id": run_id},
        )
        if refusal is not None:
            return [], refusal
        candidates: List[Dict[str, Any]] = []
        mismatched: List[Dict[str, Any]] = []
        for row in rows:
            bound_account = str(row.get("account_id") or "")
            if not bound_account or (account_id and bound_account != str(account_id)):
                mismatched.append(
                    {
                        "option_run_id": str(row.get("option_run_id") or ""),
                        "bound_account_id": bound_account or None,
                    }
                )
                continue
            candidates.append(row)
        if mismatched:
            return [], {
                "reason": "option_run_account_mismatch",
                "source": "protection_owner",
                "worker_run_id": run_id,
                "account_id": str(account_id),
                "mismatched": mismatched,
            }
        return candidates, None

    def _active_owners_for_option_runs(
        self, option_run_ids: Sequence[str]
    ) -> tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """The ACTIVE owner rows of these option runs, or a named refusal."""

        ids = [str(value) for value in option_run_ids if str(value)]
        if not ids:
            return [], None
        placeholders = ", ".join(f":id{index}" for index in range(len(ids)))
        params = {f"id{index}": value for index, value in enumerate(ids)}
        return self._owner_rows(
            f"option_run_id IN ({placeholders})",
            params,
            refusal_extra={"option_run_ids": ids},
        )

    def _owner_rows(
        self,
        predicate: str,
        params: Dict[str, Any],
        *,
        refusal_extra: Dict[str, Any],
    ) -> tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """ACTIVE owner rows matching one predicate; unreadable refuses by name."""

        try:
            with self.session_factory() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT option_run_id, owner_run_id, account_id "
                            "FROM public.option_protection_owners "
                            f"WHERE state = 'active' AND {predicate} "
                            "ORDER BY option_run_id"
                        ),
                        params,
                    )
                    .mappings()
                    .all()
                )
        except Exception as exc:  # noqa: BLE001 - fail closed, never fall back
            return [], {
                "reason": OWNER_UNREADABLE,
                "error": f"{type(exc).__name__}: {exc}",
                **refusal_extra,
            }
        return [dict(row) for row in rows], None

    def _metadata_bound_runs(
        self, run_id: str, *, account_id: str
    ) -> tuple[List[str], Optional[Dict[str, Any]], bool]:
        """The option runs whose CREATION binding names this worker run.

        Returns ``(candidates, refusal, account_mismatch)``: the same rule this
        method has always applied (a row whose recorded account is missing or
        different is a mismatch, and any mismatch refuses rather than being
        skipped).
        """

        with self.session_factory() as session:
            rows = (
                session.execute(
                    text(
                        "SELECT strategy_run_id, metadata FROM public.option_run_states "
                        "WHERE metadata ->> 'worker_run_id' = :run_id "
                        "ORDER BY updated_at DESC"
                    ),
                    {"run_id": run_id},
                )
                .mappings()
                .all()
            )
        if not rows:
            return [], None, False
        candidates: List[str] = []
        mismatched: List[Dict[str, Any]] = []
        for row in rows:
            metadata = row["metadata"]
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata or "{}")
                except ValueError:
                    metadata = {}
            metadata = dict(metadata or {})
            bound_account = str(metadata.get("account_id") or "")
            if not bound_account or (account_id and bound_account != str(account_id)):
                mismatched.append(
                    {
                        "option_run_id": str(row["strategy_run_id"]),
                        "bound_account_id": bound_account or None,
                    }
                )
                continue
            candidates.append(str(row["strategy_run_id"]))
        if mismatched:
            return [], {
                "reason": "option_run_account_mismatch",
                "worker_run_id": run_id,
                "account_id": str(account_id),
                "mismatched": mismatched,
            }, True
        return candidates, None, False

    # -- ordinary ingestion reads -------------------------------------------

    def order_fills(
        self, order_ids: Sequence[str], *, account_id: str
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Confirmed fills per broker order, for ONE bound account.

        Broker order ids are account-scoped: the same id can exist on another
        account, so a read that ignored the bound account could attribute a
        stranger's fill to this run and falsely prove a short closed.
        """
        ids = [str(value) for value in order_ids if str(value)]
        if not ids or not str(account_id or ""):
            return {}
        with self.session_factory() as session:
            rows = (
                session.execute(
                    text(
                        "SELECT trade_id, order_id, quantity, price, transaction_type, "
                        " tradingsymbol, instrument_token, product "
                        "FROM public.order_trade_fills "
                        "WHERE account_id = :account AND order_id IN :ids "
                        "ORDER BY fill_timestamp, trade_id"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": ids, "account": str(account_id)},
                )
                .mappings()
                .all()
            )
        out: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            out.setdefault(str(row["order_id"]), []).append(dict(row))
        return out

    def order_terminal_status(
        self, order_ids: Sequence[str], *, account_id: str
    ) -> Dict[str, str]:
        """The broker's terminal status per order, for ONE bound account."""
        ids = [str(value) for value in order_ids if str(value)]
        if not ids or not str(account_id or ""):
            return {}
        with self.session_factory() as session:
            rows = (
                session.execute(
                    text(
                        "SELECT order_id, latest_status, terminal "
                        "FROM public.order_state_projection "
                        "WHERE account_id = :account AND order_id IN :ids"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": ids, "account": str(account_id)},
                )
                .mappings()
                .all()
            )
        result = {}
        for row in rows:
            status = str(row["latest_status"] or "").upper()
            terminal = row["terminal"] and status not in DERIVED_ORDER_STATUSES
            result[str(row["order_id"])] = status + ("|TERMINAL" if terminal else "")
        return result

    # -- durable stage records ----------------------------------------------

    @staticmethod
    def stage_records(run: Any) -> List[Dict[str, Any]]:
        """Every stage record this run carries, oldest first."""
        return _stage_records(run)

    def unresolved_stage(self, run: Any) -> Optional[Dict[str, Any]]:
        """The newest stage claim that has not resolved, if any."""
        return unresolved_stage_claim(getattr(run, "orders", []) or [])

    def owner_terminal_pending(self, run: Any, *, side: str | None = None) -> bool:
        """Require terminal receipts and own fills before advancing a live owner exit."""
        if run.metadata.get("execution_environment") != "live":
            return False
        return self._terminal_pending(run, side=side)

    def _terminal_pending(self, run, *, side=None, allow_reassigned=False):
        attempts = {
            (row["stage_digest"], row.get("attempt", 1)): row for row in self.stage_records(run)
        }
        for row in attempts.values():
            legs = row.get("legs") or []
            if side is not None and legs and all(leg.get("transaction_type") != side for leg in legs):
                continue
            if row.get("state") in (STAGE_SENDING, STAGE_UNKNOWN):
                return True
            if row.get("state") in (STAGE_SUBMITTED, STAGE_PARTIAL) and not self._stage_fills_accounted(
                run, row, allow_reassigned=allow_reassigned,
            ):
                return True
        return False

    def _record_stage(self, run_id: str, record: Mapping[str, Any]) -> None:
        self._runs().record_orders(str(run_id), [dict(record)])

    # -- reconciliation -----------------------------------------------------

    def translate_own_fills(self, run: Any) -> Dict[str, Any]:
        """The confirmed fills of OUR OWN protection orders, as run trade rows.

        The fills themselves are written by the ORDINARY ingestion path
        (``order_trade_fills``); this only translates the ones whose attribution is
        the platform's structure protection into the run's own trade records, keyed
        by ``(order_id, trade_id)`` so a replay records nothing twice. That is what
        makes a short's closure provable in a real deployment rather than only in a
        test that seeded the trades by hand.

        This is the READ-ONLY half of :meth:`reconcile_own_fills`: a caller that
        must not move the run (the owner-exit assessment behind a GET) needs the
        SAME evidence a submission would derive from, or its close plan would
        describe a structure the submission never trades. One rule, two callers.
        """
        recorded: List[Dict[str, Any]] = []
        mismatched: List[Dict[str, Any]] = []
        legs: Dict[str, Dict[str, Any]] = {}
        order_ids: List[str] = []
        for record in self.stage_records(run):
            account_id = str(record.get("account_id") or "")
            for leg in (physical for item in record.get("legs") or [] for physical in _physical_legs(dict(item or {}))):
                order_id = str(leg.get("order_id") or "")
                if not order_id:
                    continue
                order_ids.append(order_id)
                legs[order_id] = {**leg, "account_id": account_id}
        # Account-scoped: another account's order with the same id is NOT ours.
        fills: Dict[str, List[Dict[str, Any]]] = {}
        order_ids_by_account: Dict[str, List[str]] = {}
        for order_id, leg in legs.items():
            account_id = str(leg.get("account_id") or "")
            order_ids_by_account.setdefault(account_id, []).append(order_id)
        for account_id, account_order_ids in order_ids_by_account.items():
            for order_id, rows in self.order_fills(
                account_order_ids, account_id=account_id
            ).items():
                fills.setdefault(order_id, []).extend(rows)
        for order_id, rows in fills.items():
            leg = legs.get(order_id)
            if leg is None:
                continue
            for row in rows:
                # The fill must describe the LEG this run actually sent: a symbol,
                # side, instrument or product that disagrees is not evidence, and
                # recording it could falsely close a short.
                if not self._fill_matches_leg(row, leg):
                    mismatched.append(
                        {
                            "order_id": order_id,
                            "trade_id": str(row.get("trade_id") or ""),
                            "expected": {
                                "tradingsymbol": str(leg.get("tradingsymbol") or ""),
                                "transaction_type": str(leg.get("transaction_type") or ""),
                                "instrument_token": leg.get("instrument_token"),
                                "product": str(leg.get("product") or ""),
                            },
                            "actual": {
                                "tradingsymbol": str(row.get("tradingsymbol") or ""),
                                "transaction_type": str(row.get("transaction_type") or ""),
                                "instrument_token": row.get("instrument_token"),
                                "product": str(row.get("product") or ""),
                            },
                        }
                    )
                    continue
                marker = f"{order_id}:{row.get('trade_id')}"
                raw_price = row.get("price")
                try:
                    price = None if raw_price is None else float(raw_price)
                except (TypeError, ValueError):
                    price = None
                recorded.append(
                    {
                        "leg_id": str(leg.get("leg_id") or ""),
                        "tradingsymbol": str(leg.get("tradingsymbol") or ""),
                        "transaction_type": str(leg.get("transaction_type") or "").upper(),
                        "quantity": abs(int(row.get("quantity") or 0)),
                        "price": price,
                        "order_id": order_id,
                        "trade_id": str(row.get("trade_id") or ""),
                        "stage_fill_id": marker,
                        "source": "hosted_option_protection_ingestion",
                        "recorded_at": self._clock().isoformat(),
                    }
                )
        return {
            "recorded": recorded,
            "mismatched_fills": mismatched,
            "option_run_id": str(run.strategy_run_id),
        }

    def reconcile_own_fills(self, run: Any) -> Dict[str, Any]:
        """Record confirmed fills of OUR OWN protection orders on the run.

        The translation (and the fill/leg match that can refuse a row) lives in
        :meth:`translate_own_fills`; this only writes what that read found, keyed
        so a replay records nothing twice.
        """
        translated = self.translate_own_fills(run)
        recorded = list(translated.get("recorded") or [])
        mismatched = list(translated.get("mismatched_fills") or [])
        if recorded:
            # The dedup happens INSIDE the run's row-locked transaction, so two
            # reconcilers that both observed the marker as absent cannot both write
            # the same fill (which would double the book and could falsely prove a
            # short closed).
            appended, skipped = self._runs().record_trades_once(
                str(run.strategy_run_id), recorded, dedupe_key="stage_fill_id"
            )
            return {
                "recorded": len(appended),
                "skipped": len(skipped),
                "trades": appended,
                "mismatched_fills": mismatched,
                "option_run_id": str(run.strategy_run_id),
            }
        return {
            "recorded": 0,
            "skipped": 0,
            "mismatched_fills": mismatched,
            "option_run_id": str(run.strategy_run_id),
        }

    @staticmethod
    def _fill_matches_leg(row: Mapping[str, Any], leg: Mapping[str, Any]) -> bool:
        """Whether an ingestion fill really describes the leg this run sent."""
        symbol = str(row.get("tradingsymbol") or "")
        expected_symbol = str(leg.get("tradingsymbol") or "")
        if symbol and expected_symbol and symbol != expected_symbol:
            return False
        side = str(row.get("transaction_type") or "").upper()
        expected_side = str(leg.get("transaction_type") or "").upper()
        if side and expected_side and side != expected_side:
            return False
        product = str(row.get("product") or "").upper()
        expected_product = str(leg.get("product") or "").upper()
        if product and expected_product and product != expected_product:
            return False
        expected_token = leg.get("instrument_token")
        token = row.get("instrument_token")
        if expected_token is not None and token is not None and int(expected_token) != int(token):
            return False
        return True

    @staticmethod
    def _reduction_stage_verdict(claim, outcomes):
        uncertain = any(answer["state"] == "unknown" for answer in outcomes)
        accepted = sum(answer["state"] == "accepted" for answer in outcomes)
        state = STAGE_UNKNOWN if uncertain else (
            STAGE_SUBMITTED if accepted == len(outcomes) else STAGE_PARTIAL if accepted else STAGE_REJECTED
        )
        return {
            "state": state, "reason": "STAGE_OUTCOME_UNKNOWN" if uncertain else "RECONCILED_FROM_REDUCTION_LEDGER",
            "leg_outcomes": outcomes,
            "legs": [
                {**leg, "order_id": outcome.get("order_id"), "physical_orders": outcome.get("physical_orders", [])}
                for leg, outcome in zip(claim["legs"], outcomes)
            ],
        }

    def _resolve_reduction_stage(self, run, claim):
        from backend.execution.reduction.option_stage import OWNER_OPTION_REDUCTION, authority_id, outcome
        from backend.execution.reduction.store import ReductionStore

        try:
            store = ReductionStore(self.session_factory)
            operations = {row["operation_id"]: row for row in store.owner_attempts(run.strategy_run_id, OWNER_OPTION_REDUCTION)}
            outcomes = []
            for index, leg in enumerate(claim["legs"]):
                identity = authority_id(claim["idempotency_key"], index)
                op = operations.get(identity)
                if op is None or op["account_id"] != claim["account_id"]:
                    outcomes.append({**leg, "index": index, "state": "unknown"})
                else:
                    outcomes.append(outcome(index, leg, op, store.result(op["op_id"])))
            return self._reduction_stage_verdict(claim, outcomes)
        except Exception:
            return {"state": STAGE_UNKNOWN, "reason": "REDUCTION_EVIDENCE_UNAVAILABLE"}

    def owner_reduction_evidence_run(self, run):
        from dataclasses import replace

        claim = self.unresolved_stage(run)
        if not claim or claim.get("source") != "owner_reduction_executor":
            return run
        verdict = self._resolve_reduction_stage(run, claim)
        if verdict["state"] == STAGE_UNKNOWN:
            return run
        return replace(run, orders=[*run.orders, {**claim, **verdict}])

    def _resolve_sending_stage(self, run: Any, claim: Mapping[str, Any]) -> Dict[str, Any]:
        """Resolve each leg using its order ID or durable pre-send refusal proof.

        A lease is evidence about age only. A paused sender may still resume,
        so missing intent rows and idless failures without typed proof stay unknown.
        """
        if claim.get("source") == "owner_reduction_executor":
            return self._resolve_reduction_stage(run, claim)
        lease_until = claim.get("lease_until")
        if not lease_until:
            return {
                "state": STAGE_UNKNOWN,
                "reason": "SENDER_RELINQUISH_NOT_PROVEN",
                "message": (
                    "the claim carries no lease, so the platform cannot prove the "
                    "sender is gone and must not treat missing pre-send records as "
                    "non-submission"
                ),
            }
        lease_expired = False
        try:
            parsed = datetime.fromisoformat(str(lease_until).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            lease_expired = bool(parsed <= self._clock())
        except ValueError:
            parsed = None
        observation = {
            "lease_until": None if parsed is None else parsed.isoformat(),
            "lease_expired": lease_expired,
        }
        legs = [dict(leg or {}) for leg in (claim.get("legs") or [])]
        refs = [str(leg.get("client_order_ref") or "") for leg in legs]
        if not refs or any(not ref for ref in refs):
            return {
                "state": STAGE_UNKNOWN,
                "reason": "CLIENT_ORDER_REF_MISSING",
                **observation,
            }
        try:
            with self.session_factory() as session:
                rows = (
                    session.execute(
                        text(
                            """
                            SELECT i.client_order_ref, i.broker_order_id, i.status, i.error_json,
                                   c.state AS claim_state
                            FROM public.live_order_intents i
                            LEFT JOIN public.kite_write_claims c
                              ON c.account_id = i.account_id AND c.client_order_ref = i.client_order_ref
                            WHERE i.account_id = :account AND i.client_order_ref = ANY(:refs)
                            """
                        ),
                        {"account": str(claim.get("account_id") or ""), "refs": refs},
                    )
                    .mappings()
                    .all()
                )
        except Exception as exc:  # noqa: BLE001 - an unreadable source is UNKNOWN
            return {
                "state": STAGE_UNKNOWN,
                "reason": "FENCE_READ_FAILED",
                "error": str(exc),
                **observation,
            }
        by_ref = {str(row["client_order_ref"]): dict(row) for row in rows}
        outcomes: List[Dict[str, Any]] = []
        for index, leg in enumerate(legs):
            ref = refs[index]
            row = by_ref.get(ref, {})
            order_id = leg.get("order_id") or row.get("broker_order_id")
            error = row.get("error_json")
            not_sent = (
                row.get("status") == "failed" and isinstance(error, Mapping)
                and error.get("not_sent") is True and row.get("claim_state") in (None, "not_sent")
            )
            outcomes.append({
                "index": index, "client_order_ref": ref, "order_id": order_id,
                "state": "accepted" if order_id else "not_sent" if not_sent else "unknown",
            })
        if any(row["state"] == "unknown" for row in outcomes):
            state = STAGE_UNKNOWN
        else:
            accepted = sum(row["state"] == "accepted" for row in outcomes)
            state = STAGE_SUBMITTED if accepted == len(legs) else STAGE_PARTIAL if accepted else STAGE_REJECTED
        return {
            "state": state,
            "reason": "STAGE_OUTCOME_UNKNOWN" if state == STAGE_UNKNOWN else "RECONCILED_FROM_PRE_SEND_RECORDS",
            "leg_outcomes": outcomes,
            "legs": [{**leg, "order_id": outcome["order_id"]} for leg, outcome in zip(legs, outcomes)],
            **observation,
        }

    def _stage_fills_accounted(self, run: Any, stage: Mapping[str, Any], *, allow_reassigned=False) -> bool:
        """Prove terminality and fill accounting against the same run snapshot as sizing."""
        try:
            legs = stage["legs"]
            refs = [leg["client_order_ref"] for leg in legs]
            if not refs or not all(refs) or len(refs) != len(set(refs)) or not stage.get("account_id"):
                return False
            not_sent = {
                row["client_order_ref"] for row in stage.get("leg_outcomes", []) if row.get("state") == "not_sent"
            }
            if stage.get("source") == "owner_reduction_executor":
                # These physical receipts are only acknowledged once the executor settles its claims.
                return all(
                    (leg["client_order_ref"] in not_sent and not leg.get("order_id"))
                    or (bool(leg["physical_orders"]) and all(
                        self._run_has_stage_fills(run, leg, [order["order_id"]], order["filled_quantity"])
                        for order in leg["physical_orders"]
                    ))
                    for leg in legs
                )
            with self.session_factory() as session:
                evidence = session.execute(text("""
                    SELECT ref, c.state, c.broker_status, c.broker_order_id, c.filled_quantity, c.autoslice,
                           ARRAY(SELECT o.broker_order_id FROM public.kite_write_claim_orders o
                                 WHERE o.claim_id = c.claim_id AND o.account_id = c.account_id) AS child_ids,
                           i.broker_order_id AS intent_order_id, p.latest_status, p.terminal,
                           p.last_seen_filled_quantity
                      FROM unnest(CAST(:refs AS text[])) AS submitted(ref)
                      LEFT JOIN public.kite_write_claims c ON c.account_id = :account AND c.client_order_ref = ref
                      LEFT JOIN public.live_order_intents i ON i.account_id = :account AND i.client_order_ref = ref
                      LEFT JOIN public.order_state_projection p
                        ON p.account_id = i.account_id AND p.order_id = i.broker_order_id
                """), {"account": stage["account_id"], "refs": refs}).mappings().all()
            by_ref = {row["ref"]: row for row in evidence}
            for leg in legs:
                ref, order_id = leg["client_order_ref"], leg.get("order_id")
                if not order_id:
                    if ref in not_sent:
                        continue
                    return False
                row = by_ref[ref]
                if row["state"] is not None:
                    if row["state"] != "terminal" or row["broker_order_id"] != order_id:
                        return False
                    # An autoslice claim reaches terminal only once its physical children do.
                    order_ids = row["child_ids"] if row["autoslice"] else [order_id]
                    if not row["autoslice"] and row["broker_status"] not in TERMINAL_ORDER_STATUSES:
                        return False
                    filled = row["filled_quantity"]
                else:
                    # Older intents can have broker evidence without an admission claim.
                    if (row["intent_order_id"] != order_id or not row["terminal"]
                            or row["latest_status"] not in TERMINAL_ORDER_STATUSES):
                        return False
                    order_ids, filled = [order_id], row["last_seen_filled_quantity"]
                if self._run_has_stage_fills(run, leg, order_ids, filled):
                    continue
                if not allow_reassigned or not self._run_has_stage_fills(
                    run, leg, order_ids, filled, account_id=stage["account_id"],
                ):
                    return False
            return True
        except Exception:  # missing or unreadable proof keeps the stage fenced
            return False

    def _run_has_stage_fills(self, run, leg, order_ids, filled, *, account_id=None) -> bool:
        if not order_ids or not all(order_ids) or type(filled) is not int or filled < 0:
            return False
        trades = [
            trade for trade in run.trades
            if trade.get("order_id") in order_ids and trade.get("leg_id") == leg.get("leg_id")
            and str(trade.get("transaction_type") or "").upper() == leg.get("transaction_type")
            and self._fill_matches_leg(trade, leg)
        ]
        accounted = sum(int(trade["quantity"]) for trade in trades)
        if account_id and accounted < filled:
            # A flat-run finalisation can account for the rest via durable ownership
            # corrections. Hedge release and retries still require the run's own fills.
            with self.session_factory() as db:
                moved = db.execute(text("""
                    SELECT f.order_id, f.trade_id, f.quantity, f.transaction_type,
                           f.tradingsymbol, f.instrument_token, f.product
                    FROM public.journal_fill_reassignments r
                    JOIN public.order_trade_fills f USING (account_id, trade_id, order_id)
                    WHERE r.account_id = :account AND r.from_option_run_id = :run_id
                      AND r.order_id IN :ids
                """).bindparams(bindparam("ids", expanding=True)), {
                    "account": account_id, "run_id": str(run.strategy_run_id), "ids": order_ids,
                }).mappings().all()
            booked = {(trade.get("order_id"), trade.get("trade_id")) for trade in trades}
            accounted += sum(
                int(row["quantity"]) for row in moved
                if (row["order_id"], row["trade_id"]) not in booked and self._fill_matches_leg(row, leg)
            )
        return accounted == filled

    # -- evidence -----------------------------------------------------------

    @staticmethod
    def known_run_legs(run: Any) -> List[Dict[str, Any]]:
        """The run's held legs PLUS the generations its own metadata recorded.

        One definition (:func:`known_run_legs`), so the repair/owner-exit
        assessment and this exit engine can never disagree about the book a
        rolled run still owns.
        """
        return known_run_legs(run)

    @staticmethod
    def own_open_by_leg(run: Any) -> Dict[str, int]:
        """The run's OWN open quantity per leg, from its recorded trades.

        Keyed by every leg id the run's own fills carry, so a released
        generation's legs appear too: a released leg reads ZERO, and a non-zero
        one is real residual exposure the close plan acts on. This is a
        PER-LEG net, not an attribution verdict - what belongs to the run is
        ``known_run_legs``, and a leg in neither set is the repair path's to
        refuse.
        """
        open_by_leg: Dict[str, int] = {}
        for trade in getattr(run, "trades", []) or []:
            leg_id = str((trade or {}).get("leg_id") or "")
            if not leg_id:
                continue
            quantity = int((trade or {}).get("quantity") or 0)
            side = str((trade or {}).get("transaction_type") or "").upper()
            open_by_leg[leg_id] = open_by_leg.get(leg_id, 0) + (
                quantity if side == "BUY" else -quantity
            )
        return open_by_leg

    @staticmethod
    def own_peak_by_leg(run: Any) -> Dict[str, int]:
        """The LARGEST quantity the run ever held per leg, from its own trades."""
        peak: Dict[str, int] = {}
        running: Dict[str, int] = {}
        for trade in getattr(run, "trades", []) or []:
            leg_id = str((trade or {}).get("leg_id") or "")
            if not leg_id:
                continue
            quantity = int((trade or {}).get("quantity") or 0)
            side = str((trade or {}).get("transaction_type") or "").upper()
            running[leg_id] = running.get(leg_id, 0) + (
                quantity if side == "BUY" else -quantity
            )
            peak[leg_id] = max(peak.get(leg_id, 0), abs(running[leg_id]))
        return peak

    def outstanding_by_symbol(self, run: Any) -> tuple[Dict[str, int], Dict[str, int]]:
        """``(buy, sell)`` quantities that are still WORKING per symbol.

        Only the OUTSTANDING part of an order counts: the run's own position
        already reflects what filled, so subtracting a filled quantity again would
        double-count it and could hide a genuine remainder. A rejected or cancelled
        order with nothing filled is outstanding for nothing, which is what lets a
        later stage pick the exit back up instead of treating it as submitted.
        """
        buy: Dict[str, int] = {}
        sell: Dict[str, int] = {}
        order_ids: List[str] = []
        legs: List[Dict[str, Any]] = []
        accounts: Dict[str, str] = {}
        seen_orders: set = set()
        for record in self.stage_records(run):
            if str(record.get("state")) == STAGE_SENDING:
                # A claim that has not resolved names no order yet: nothing is
                # KNOWN to be working, and the unresolved-stage guard (not this
                # netting) is what stops a second send.
                continue
            for leg in (physical for item in record.get("legs") or [] for physical in _physical_legs(dict(item or {}))):
                order_id = str(leg.get("order_id") or "")
                if not order_id or order_id in seen_orders:
                    # A leg the broker never acknowledged is outstanding for
                    # NOTHING: treating it as submitted would silently suppress a
                    # necessary exit. A leg already counted once is not counted
                    # again by a later record of the same stage.
                    continue
                seen_orders.add(order_id)
                order_ids.append(order_id)
                accounts[order_id] = str(record.get("account_id") or "")
                legs.append(leg)
        # Account-scoped reads: an order id that belongs to another account is not
        # a working order of this run.
        fills: Dict[str, List[Dict[str, Any]]] = {}
        terminal_statuses: Dict[str, str] = {}
        order_ids_by_account: Dict[str, List[str]] = {}
        for order_id in order_ids:
            order_ids_by_account.setdefault(accounts.get(order_id, ""), []).append(
                order_id
            )
        for account_id, account_order_ids in order_ids_by_account.items():
            fills.update(
                self.order_fills(account_order_ids, account_id=account_id)
            )
            terminal_statuses.update(
                self.order_terminal_status(
                    account_order_ids, account_id=account_id
                )
            )
        for leg in legs:
            symbol = str(leg.get("tradingsymbol") or "")
            side = str(leg.get("transaction_type") or "").upper()
            requested = abs(int(leg.get("quantity") or 0))
            if not symbol or side not in ("BUY", "SELL") or requested <= 0:
                continue
            order_id = str(leg.get("order_id") or "")
            filled = sum(
                abs(int(row.get("quantity") or 0))
                for row in fills.get(order_id, [])
                if str(row.get("transaction_type") or "").upper() in ("", side)
            )
            # A terminal order has no working remainder. Before submitting another
            # close, verify separately that its fills have reached the run's trades.
            # Missing projection evidence stays conservatively working.
            if terminal_statuses.get(order_id, "").endswith("|TERMINAL"):
                continue
            outstanding = max(0, requested - filled)
            if outstanding <= 0:
                continue
            target = buy if side == "BUY" else sell
            target[symbol] = target.get(symbol, 0) + outstanding
        return buy, sell

    def short_closure_state(self, run: Any) -> tuple[bool, Dict[str, int]]:
        """``(every_short_fully_closed, proven_closure_per_symbol)``.

        The SELECTED release contract is conservative: a hedge is released only
        once every short the run holds is proven fully closed by the run's own
        confirmed fills. One place decides that, so the position rows and the proof
        can never disagree.
        """
        peak_by_leg = self.own_peak_by_leg(run)
        open_by_leg = self.own_open_by_leg(run)
        all_closed = True
        proven: Dict[str, int] = {}
        for leg in self.known_run_legs(run):
            leg = dict(leg or {})
            if str(leg.get("transaction_type") or "").upper() != "SELL":
                continue
            leg_id = str(leg.get("leg_id") or "")
            peak = int(peak_by_leg.get(leg_id, 0))
            if peak == 0:
                continue
            remaining = max(0, -int(open_by_leg.get(leg_id, 0)))
            if remaining > 0:
                all_closed = False
                continue
            proven[str(leg.get("tradingsymbol") or "")] = peak
        return all_closed, proven

    def own_positions(self, run: Any, *, broker_shorts_closed: bool | None = None) -> List[Dict[str, Any]]:
        """The run's own positions as the exit builder's row shape (SIGNED).

        Built from ``known_run_legs`` - the held legs and every generation a roll
        released - so a released short that still nets non-zero becomes a real
        close row (short-first) instead of vanishing with the old generation.
        """
        peak_by_leg = self.own_peak_by_leg(run)
        open_by_leg = self.own_open_by_leg(run)
        outstanding_buy, outstanding_sell = self.outstanding_by_symbol(run)
        shorts_closed, proven_by_symbol = self.short_closure_state(run)
        if broker_shorts_closed is not None:
            shorts_closed = broker_shorts_closed
        rows: List[Dict[str, Any]] = []
        for leg in self.known_run_legs(run):
            leg = dict(leg or {})
            leg_id = str(leg.get("leg_id") or "")
            peak = int(peak_by_leg.get(leg_id, 0))
            if peak == 0:
                continue
            side = str(leg.get("transaction_type") or "").upper()
            symbol = str(leg.get("tradingsymbol") or "")
            net = int(open_by_leg.get(leg_id, 0))
            if side == "SELL":
                open_short = max(0, -net)
                proven = int(proven_by_symbol.get(symbol, 0))
                to_close = max(0, open_short - outstanding_buy.get(symbol, 0))
                liability = -(to_close + proven)
            else:
                if not shorts_closed:
                    # Every short the hedge can answer for must be proven closed.
                    continue
                open_long = max(0, net)
                liability = max(0, open_long - outstanding_sell.get(symbol, 0))
            if liability == 0:
                continue
            metadata = dict(leg.get("metadata") or {})
            rows.append(
                {
                    "tradingsymbol": symbol,
                    # NOT ``structure_leg_id``/``hedge_for``: those are the builder's
                    # "this long answers for that short" mapping, and a run that
                    # declares none must not point a hedge at its own id.
                    "run_leg_id": leg_id,
                    "side": "SELL" if liability < 0 else "BUY",
                    "quantity": int(liability),
                    "exchange": str(leg.get("exchange") or options_exchange_for_symbol(symbol)),
                    "product": str(run.product or leg.get("product") or ""),
                    "underlying": str(metadata.get("underlying") or ""),
                    "expiry": str(leg.get("expiry_key") or metadata.get("expiry") or ""),
                    "exit_order_type": leg.get("exit_order_type"),
                    "exit_price": leg.get("exit_price"),
                    "limit_price": leg.get("limit_price"),
                    "market_protection": leg.get("market_protection"),
                }
            )
        return rows

    def plan_exit(self, run: Any, *, broker_shorts_closed: bool | None = None) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """The bounded exit actions for this run's CURRENT state, or none."""
        from backend.options.protection.exit_builder import build_structure_exit_orders

        positions = self.own_positions(run, broker_shorts_closed=broker_shorts_closed)
        if not positions:
            return [], {"positions": 0, "reason": "run_flat"}
        closed, proven = self.short_closure_state(run)
        # ``own_positions`` lists a long only once every short is proven closed
        # from the run's own fills, so a long-only list means no short is open.
        # A short sell still working at the broker could fill after the hedge is
        # sold, so any outstanding SELL on a short leg keeps the hedges held.
        no_open_shorts = broker_shorts_closed
        if no_open_shorts is None:
            _buys, outstanding_sell = self.outstanding_by_symbol(run)
            short_symbols = {
                str(dict(leg or {}).get("tradingsymbol") or "")
                for leg in self.known_run_legs(run)
                if str(dict(leg or {}).get("transaction_type") or "").upper() == "SELL"
            }
            no_open_shorts = (
                bool(closed)
                and all(str(row.get("side")) == "BUY" for row in positions)
                and not any(outstanding_sell.get(symbol, 0) for symbol in short_symbols)
            )
        orders, detail = build_structure_exit_orders(
            positions, closed_short_quantities=proven, no_open_shorts=no_open_shorts
        )
        return list(orders), {"positions": len(positions), **dict(detail or {})}

    @staticmethod
    def _coordinate(row, product=""):
        symbol = str(row.get("tradingsymbol") or "")
        return (
            str(row.get("exchange") or options_exchange_for_symbol(symbol)), symbol,
            str(product or row.get("product") or "NRML"),
        )

    def _unclosed_legs(self, run, positions, account_id):
        """A snapshot caps a close. It cannot erase a liability in the run's ledger."""
        open_legs = {key: qty for key, qty in self.own_open_by_leg(run).items() if qty}
        policy = run.metadata.get("manual_intervention") or {}
        incident = policy.get("incident") or {}
        if not open_legs or not incident or run.metadata.get(OWNER_EXIT_ACTION):
            return open_legs

        # Only the intervention monitor matches external fills against broker
        # orders, trades and account truth. Reconfirm each such zero at handoff.
        from backend.strategies.manual_intervention import binding

        if (not policy.get("armed_at") or not policy.get("structure_digest")
                or policy.get("account_id") != account_id
                or policy.get("option_run_id") != run.strategy_run_id
                or any(policy.get(k) != v for k, v in binding(run).items())
                or not incident.get("incident_id") or not incident.get("detected_at") or incident.get("needs_action")
                or incident.get("state") not in ("waiting", "takeover", "claimed", "flat")):
            return open_legs
        observed = {self._coordinate(row): row for row in incident.get("legs") or []}
        for leg in self.known_run_legs(run):
            key = self._coordinate(leg, run.product)
            row = positions.get(key)
            proof = observed.get(key)
            leg_id = leg.get("leg_id")
            if (row and row.quantity == 0 and proof and proof.get("remaining") == 0
                    and proof.get("instrument_token") == row.instrument_token == leg.get("instrument_token")
                    and leg_id in open_legs and proof.get("expected") == open_legs[leg_id]):
                del open_legs[leg_id]
        return open_legs

    async def _plan_broker_exit(self, run, positions, *, account_id, observed_at):
        """Size planned closes against one Kite snapshot, consuming each coordinate once."""
        run_legs = {}
        for leg in self.known_run_legs(run):
            run_legs.setdefault(self._coordinate(leg, run.product), leg)
        broker_net = {}
        for key, leg in run_legs.items():
            row = positions.get(key)
            if row and leg.get("instrument_token") and row.instrument_token != leg["instrument_token"]:
                raise PositionsUnavailable(f"broker instrument token does not match {key}")
            broker_net[key] = row.quantity if row else 0

        buy_working, sell_working = self.outstanding_by_symbol(run)
        no_working_orders = not (buy_working or sell_working)
        no_broker_shorts = all(quantity >= 0 for quantity in broker_net.values())
        shared_inventory = None
        review = (not no_broker_shorts and no_working_orders and self.stage_records(run)
                  and self.short_closure_state(run)[0])
        if review:
            from backend.options.protection.shared_exit import peer_inventory

            shared_inventory = await peer_inventory(self, run, account_id, broker_net, observed_at)
            no_broker_shorts = shared_inventory is not None
        unclosed = self._unclosed_legs(run, positions, account_id)
        shorts_closed = no_broker_shorts and not any(qty < 0 for qty in unclosed.values())
        orders, detail = self.plan_exit(run, broker_shorts_closed=shorts_closed and no_working_orders)
        if review and not shared_inventory:
            detail["reason"] = "shared_hedge_review_required"
        sendable, caps = [], []
        remaining = dict(broker_net)
        # A manual close and reopen can replace the lot at any size.
        # Fence just the affected coordinates.
        incident = (run.metadata.get("manual_intervention") or {}).get("incident") or {}
        reopened = {key for key in closed_legs(incident) if broker_net.get(key)}
        # A proven no-send releases the attempt, not ownership of a possible
        # replacement lot. Replanning must not adopt the changed counters.
        today = self._clock().astimezone(IST).date().isoformat()
        for stage in self.stage_records(run):
            refused = {item.get("client_order_ref") for item in stage.get("leg_outcomes") or []
                       if item.get("state") == "not_sent"}
            for leg in stage.get("legs") or []:
                if leg.get("client_order_ref") not in refused or leg.get("broker_day") != today:
                    continue
                key = self._coordinate(leg)
                row = positions.get(key)
                if (row and row.quantity
                        and unclosed.get(leg["leg_id"]) == leg["own_net_quantity"]
                        and (run.metadata.get("structure_generation") or 1) == leg["structure_generation"]
                        and row.day_buy_quantity > leg["broker_day_buy_quantity"]
                        and row.day_sell_quantity > leg["broker_day_sell_quantity"]):
                    reopened.add(key)
        if reopened:
            detail["reason"] = "option_ownership_unverified"
            for key in reopened:
                remaining[key] = 0
        for order in orders:
            key = self._coordinate(order)
            side = order["transaction_type"]
            quantity = int(order["quantity"])
            net = remaining[key]
            send_quantity = 0
            if (side == "BUY" and net < 0) or (side == "SELL" and net > 0):
                lot_size = run_legs[key].get("lot_size")
                if type(lot_size) is not int or lot_size <= 0:
                    raise MetadataMissing(f"missing lot size for {key}")
                working = (buy_working if side == "BUY" else sell_working).get(key[1], 0)
                own = -quantity if side == "BUY" else quantity
                send_quantity = size_reduction(
                    remaining_target=quantity, own=own, broker=unreserved_quantity(net, working), original_side=side,
                    lot_size=lot_size, attributed=True,
                ).quantity
                remaining[key] += send_quantity if side == "BUY" else -send_quantity
            if send_quantity < quantity:
                caps.append({"exchange": key[0], "tradingsymbol": key[1], "product": key[2],
                             "side": side, "requested_quantity": quantity, "quantity": send_quantity})
            if send_quantity:
                sendable.append({**order, "product": key[2], "quantity": send_quantity})
        if sendable and not shared_inventory:
            from backend.options.protection.shared_exit import peer_inventory, run_conflicts

            keys = {self._coordinate(order) for order in sendable}
            try:
                shared = await asyncio.to_thread(run_conflicts, self.session_factory, run, account_id, keys)
            except Exception:
                # Unavailable ownership evidence cannot be interpreted as an empty peer book.
                return [], {"reason": "option_ownership_unverified"}, [], False, None
            if shared:
                if no_working_orders and all(order["transaction_type"] == "BUY" for order in sendable):
                    shared_inventory = await peer_inventory(self, run, account_id, broker_net, observed_at)
                if not shared_inventory:
                    detail["reason"] = "option_ownership_unverified"
                    detail["shared_contracts"] = sorted(key[1] for key in shared)
                    sendable = [order for order in sendable if self._coordinate(order) not in shared]
        if unclosed and not sendable and no_working_orders and caps:
            detail["reason"] = "option_ownership_unverified"
        flat = not reopened and not unclosed and no_working_orders and (
            not any(broker_net.values()) or (self.run_is_flat(run) and no_broker_shorts)
        )
        return sendable, detail, caps, flat, shared_inventory

    def check_leg_at_handoff(self, *, account_id, worker_run_id, option_run_id, idempotency_key,
                             leg, order, positions, orders, observed_at):
        """Verify one queued leg against the current owner, durable claim and fresh venue evidence."""
        from dataclasses import replace

        from backend.broker_api.orders.admission import open_claims
        from backend.broker_api.orders.writer import OrderNotSent
        from backend.options.protection.backup_stop import backup_pending
        from backend.options.protection.shared_exit import run_conflicts, verified_peer_inventory

        run, _ = self.resolve_run_for_worker_run(worker_run_id=worker_run_id, account_id=account_id)
        if (not run or run.strategy_run_id != option_run_id or run.status in ("exited", "settled")
                or owner_exit_stage_refusal(run, None) or backup_pending(run)):
            raise OrderNotSent(409, "OPTION_EXIT_OWNER_CHANGED")
        claim = self.unresolved_stage(run) or {}
        payload = order.model_dump(mode="json")
        if (claim.get("state") != STAGE_SENDING or claim.get("owner") != self.owner
                or claim.get("idempotency_key") != idempotency_key
                or claim.get("account_id") != account_id or claim.get("worker_run_id") != worker_run_id
                or claim["legs"][leg["index"]] != leg or claim.get("claim_digest") != _digest(claim["legs"])
                or (payload.get("attribution") or {}).get("client_order_ref") != leg["client_order_ref"]
                or any(payload[field] != leg[field] for field in (
                    "exchange", "tradingsymbol", "product", "transaction_type", "quantity",
                ))):
            raise OrderNotSent(409, "OPTION_EXIT_STAGE_CHANGED")

        key = self._coordinate(leg)
        incident = (run.metadata.get("manual_intervention") or {}).get("incident") or {}
        if key in closed_legs(incident):
            raise OrderNotSent(409, "OPTION_EXIT_OWNERSHIP_UNVERIFIED")
        position = positions.get(key)
        if (not position or position.quantity != leg.get("broker_net_quantity")
                or position.day_buy_quantity != leg.get("broker_day_buy_quantity")
                or position.day_sell_quantity != leg.get("broker_day_sell_quantity")):
            raise OrderNotSent(409, "EXIT_POSITION_CHANGED")
        known = self.known_run_legs(run)
        target = next((item for item in known if item["leg_id"] == leg["leg_id"]), None)
        buy = leg["transaction_type"] == "BUY"
        own = self.own_open_by_leg(run).get(leg["leg_id"], 0)
        if (not target or self._coordinate(target, run.product) != key
                or target.get("instrument_token") != leg["instrument_token"]
                or own != leg.get("own_net_quantity") or (-own if buy else own) < leg["quantity"]):
            raise OrderNotSent(409, "OPTION_EXIT_QUANTITY_CHANGED")

        # Ignore only our still-sending attempt. Previous fills must have
        # settled before the hedge can be released or a shared book reused.
        previous = replace(run, orders=[row for row in run.orders if row != claim])
        shared = claim.get("peer_inventory_verified")
        if (shared or not buy) and self._terminal_pending(previous):
            raise OrderNotSent(409, "OPTION_EXIT_FILLS_PENDING")
        coordinates = {self._coordinate(item, run.product) for item in known}
        if shared:
            net = {k: positions[k].quantity if k in positions else 0 for k in coordinates}
            with self.session_factory() as db:
                if not verified_peer_inventory(
                    self, db, run, account_id, net, orders, observed_at, sending_leg=leg,
                ):
                    raise OrderNotSent(409, "OPTION_EXIT_OWNERSHIP_UNVERIFIED")
        elif run_conflicts(self.session_factory, run, account_id, {key}):
            raise OrderNotSent(409, "OPTION_EXIT_OWNERSHIP_UNVERIFIED")
        elif not buy:
            shorts = {self._coordinate(item, run.product) for item in known if item["transaction_type"] == "SELL"}
            if (any(qty < 0 for qty in self._unclosed_legs(run, positions, account_id).values())
                    or any(k in positions and positions[k].quantity < 0 for k in coordinates)
                    or any(self._coordinate(row) in shorts and row.get("status") not in TERMINAL_ORDER_STATUSES
                           for row in orders)):
                raise OrderNotSent(409, "OPTION_EXIT_SHORT_NOT_CLOSED")
            with self.session_factory() as db:
                if any(open_claims(db, account_id=account_id, exchange=ex, tradingsymbol=sym, product=product)
                       for ex, sym, product in shorts):
                    raise OrderNotSent(409, "OPTION_EXIT_SHORT_NOT_CLOSED")

        if (run.metadata.get("structure_generation") or 1) != leg.get("structure_generation"):
            raise OrderNotSent(409, "OPTION_EXIT_OWNER_CHANGED")

    def _broker_and_ledger_flat(self, run, positions):
        legs = self.known_run_legs(run)
        if not legs or any(self.outstanding_by_symbol(run)):
            return False
        for leg in legs:
            row = positions.get(self._coordinate(leg, run.product))
            if row is not None and (
                row.quantity != 0
                or leg.get("instrument_token") and row.instrument_token != leg["instrument_token"]
            ):
                return False
        return True

    def _record_exit_observation(self, run, *, caps, flat_evidence, exit_reason=None):
        """Persist the close or sizing evidence under the run lock."""
        from backend.options.execution.lifecycle import mark_closed, mark_exiting, mark_exit_previewed

        run_id = str(run.strategy_run_id)
        with self.session_factory() as db:
            current = self._runs().get_run_in_session(db, run_id, for_update=True)
            if current != run:
                return False
            if caps:
                current.orders.append({
                    "stage_digest": _digest({"option_run_id": run_id, "broker_position_caps": caps}),
                    "state": "observed", "broker_position_caps": caps,
                    "source": "hosted_option_protection", "recorded_at": self._clock().isoformat(),
                })
            status = current.status
            if flat_evidence:
                if status == "exiting" and current.metadata.get(OWNER_EXIT_ACTION):
                    current = mark_closed(current)
                elif status in ("entered", "cleanup_required"):
                    current = mark_closed(mark_exiting(mark_exit_previewed(current)))
                else:
                    return False
                current.completed_legs = []
                current.metadata["protection_exit_evidence"] = flat_evidence
                if exit_reason:
                    current.metadata["exit_reason"] = exit_reason
            if not self._runs().save_run_if_status(current, allowed_from=(status,), db=db):
                return False
            db.commit()
        if caps and self._notify_broker_cap is not None:
            self._notify_broker_cap(run_id)
        return True

    def run_is_flat(self, run: Any) -> bool:
        """Whether the run's OWN confirmed fills say it holds nothing.

        Every KNOWN leg counts, the released generations included: a rolled run
        whose old generation still nets non-zero is NOT flat, and calling it flat
        is what would let that residual be ignored.
        """
        open_by_leg = self.own_open_by_leg(run)
        for leg in self.known_run_legs(run):
            leg_id = str((leg or {}).get("leg_id") or "")
            if int(open_by_leg.get(leg_id, 0)) != 0:
                return False
        return True

    # -- submission ---------------------------------------------------------

    def _stage_legs(
        self,
        *,
        orders: Sequence[Mapping[str, Any]],
        digest: str,
        attempt: int = 1,
        leg_ids_by_symbol: Optional[Mapping[str, str]] = None,
        legs_by_symbol: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """The claim's exact per-leg intent, with deterministic client references.

        The reference is ``(evidence digest, attempt, leg index)``: stable for one
        attempt - so a crash can never turn it into a second order, and the pre-send
        fence can find it - and DIFFERENT for a deliberate retry after evidence
        proves nothing was placed. The platform's client reference is unique, so a
        retry that reused it would be refused outright.
        """
        stage = f"{digest[:6].upper()}{int(attempt)}"
        by_symbol = dict(leg_ids_by_symbol or {})
        run_legs = dict(legs_by_symbol or {})
        legs: List[Dict[str, Any]] = []
        for index, order in enumerate(orders):
            order = dict(order or {})
            symbol = str(order.get("tradingsymbol") or "")
            run_leg = dict(run_legs.get(symbol) or {})
            token = run_leg.get("instrument_token")
            legs.append(
                {
                    "index": index,
                    "client_order_ref": f"KA{stage}{index + 1:02d}",
                    "tradingsymbol": symbol,
                    "transaction_type": str(order.get("transaction_type") or "").upper(),
                    "quantity": abs(int(order.get("quantity") or 0)),
                    # The exit builder's order rows carry the CONTRACT, not the run's
                    # leg id, so the claim resolves it by symbol: the reconciled
                    # fills then land on the run's OWN leg, which is what the proof
                    # is read from.
                    "leg_id": str(
                        order.get("run_leg_id") or by_symbol.get(symbol) or run_leg.get("leg_id") or ""
                    ),
                    # The expectations a later ingestion read is checked against:
                    # a fill that disagrees with these is NOT this run's evidence.
                    "instrument_token": token if type(token) is int and token > 0 else None,
                    "exchange": str(order.get("exchange") or options_exchange_for_symbol(symbol)),
                    "product": str(order.get("product") or ""),
                    "variety": str(order.get("variety") or "regular"),
                    "order_type": str(order.get("order_type") or "MARKET"),
                    "market_protection": order.get("market_protection"),
                }
            )
        return legs

    async def submit(
        self, *, worker_run: Mapping[str, Any], trigger: Mapping[str, Any], retry_backoff_s: float = 0.0,
        action_id: str | None = None,
    ) -> Dict[str, Any]:
        """Submit ONE stage of the structure exit, or refuse by name.

        ``retry_backoff_s`` spaces automatic retries of a rejected stage whose evidence has not changed.
        """
        if str((trigger or {}).get("status") or "") != "triggered":
            return {"submitted": False, "complete": False, "reason": "not_triggered", "orders": []}
        exit_reason = "expiry" if trigger.get("triggered_rule") == "expiry" else None
        worker_run_id = str((worker_run or {}).get("strategy_run_id") or "")
        account_id = str((worker_run or {}).get("account_scope") or "")
        config = dict(
            (((worker_run or {}).get("runtime_state") or {}).get("backend_protection")) or {}
        )
        structure_digest = str((config.get("structure") or {}).get("structure_digest") or "")
        try:
            run, resolution = self.resolve_run_for_worker_run(
                worker_run_id=worker_run_id, account_id=account_id
            )
        except Exception as exc:  # noqa: BLE001 - unreadable attribution is a refusal
            return {
                "submitted": False,
                "complete": False,
                "reason": "attribution_unavailable",
                "error": str(exc),
                "orders": [],
            }
        if run is None:
            # Unknown or AMBIGUOUS attribution: the platform will NOT fall back to
            # a whole-book exit, and will not declare a worker complete on the
            # strength of one arbitrarily chosen run.
            return {
                "submitted": False,
                "complete": False,
                "reason": str(resolution.get("reason") or "no_bound_option_run"),
                "resolution": dict(resolution),
                "worker_run_id": worker_run_id,
                "orders": [],
            }
        expected_run_id = worker_run.get("owner_exit_option_run_id")
        if expected_run_id and str(run.strategy_run_id) != expected_run_id:
            return {"submitted": False, "complete": False, "reason": "option_run_binding_changed", "orders": []}
        refusal = owner_exit_stage_refusal(run, action_id)
        if refusal:
            return {"submitted": False, "complete": False, "reason": refusal, "orders": []}
        if self._before_exit is not None:
            if await self._before_exit(str(run.strategy_run_id)) is not True:
                return {"submitted": False, "complete": False, "reason": "OPTION_BACKUP_STOP_UNRESOLVED",
                        "option_run_id": str(run.strategy_run_id), "orders": []}
            run = self._runs().get_run(str(run.strategy_run_id))
        if self._load_broker_positions is not None and run.status in ("exited", "settled"):
            return {"submitted": True, "complete": True, "reason": "run_flat", "orders": []}
        # A repaired stage can retain its receipts after an audited fill moves
        # to another run. Prove the close before ingestion can replay that fill.
        if (
            self._load_broker_positions is not None
            and run.status == "entered"
            and run.trades
            and not any(self.own_open_by_leg(run).values())
            and self.unresolved_stage(run) is None
        ):
            try:
                positions = await self._load_broker_positions(account_id)
                if self._broker_and_ledger_flat(run, positions):
                    if self._terminal_pending(run, allow_reassigned=not run.metadata.get(OWNER_EXIT_ACTION)):
                        return {"submitted": False, "complete": False, "reason": "stage_fills_pending", "orders": []}
                    closed = self._record_exit_observation(
                        run, caps=[], flat_evidence="broker_and_ledger_flat", exit_reason=exit_reason,
                    )
                    return {
                        "submitted": closed, "complete": closed, "orders": [],
                        "option_run_id": str(run.strategy_run_id),
                        "reason": "run_flat" if closed else "option_run_state_changed",
                    }
            except PositionsUnavailable:
                pass
        # 1. Translate the fills ordinary ingestion already confirmed for OUR
        #    protection orders onto this run, so the proof below is real evidence.
        try:
            ingested = self.reconcile_own_fills(run)
        except Exception as exc:  # noqa: BLE001 - unreadable ingestion is a refusal
            return {
                "submitted": False,
                "complete": False,
                "reason": "own_fill_reconcile_failed",
                "error": str(exc),
                "option_run_id": str(run.strategy_run_id),
                "orders": [],
            }
        run = self._runs().get_run(str(run.strategy_run_id))
        if (run.metadata or {}).get("execution_environment") == "live":
            from backend.options.execution.entry_abort import (
                ENTRY_STATUSES, EXIT_MARKER, KILL_SWITCH_EXIT, PROTECTION_EXIT,
                request_entry_exit,
            )

            marker = run.metadata.get(EXIT_MARKER) or {}
            if run.status in ENTRY_STATUSES or marker:
                run_id = str(run.strategy_run_id)
                fenced = await asyncio.to_thread(
                    request_entry_exit, self.session_factory, self._runs(), run_id,
                    reason=marker.get("reason") or PROTECTION_EXIT,
                )
                if fenced is None or marker.get("reason") == KILL_SWITCH_EXIT:
                    return {"submitted": False, "complete": False, "orders": [],
                            "option_run_id": run_id, "reason": "option_entry_exit_waiting"}
                run = fenced
                if run.status == "exited":
                    return {"submitted": True, "complete": True, "orders": [],
                            "option_run_id": run_id, "reason": "run_flat"}
        # 2. A stage the platform already committed to and has not resolved is
        #    NEVER re-sent: reconcile it from the platform's own pre-send records.
        unresolved = self.unresolved_stage(run)
        if unresolved is not None:
            verdict = self._resolve_sending_stage(run, unresolved)
            if verdict.get("state") == STAGE_UNKNOWN:
                return {
                    "submitted": False,
                    "complete": False,
                    "reason": "stage_send_unknown",
                    "stage_digest": str(unresolved.get("stage_digest") or ""),
                    "option_run_id": str(run.strategy_run_id),
                    "leg_outcomes": list(verdict.get("leg_outcomes") or []),
                    "orders": [],
                }
            resolution_record = {
                **dict(unresolved),
                "state": str(verdict.get("state")),
                "reason": str(verdict.get("reason") or ""),
                "leg_outcomes": list(verdict.get("leg_outcomes") or []),
                "legs": list(verdict.get("legs") or unresolved.get("legs") or []),
                "resolved_at": self._clock().isoformat(),
            }
            self._record_stage(str(run.strategy_run_id), resolution_record)
            run = self._runs().get_run(str(run.strategy_run_id))
            # Recovered receipts can already have fills. Fold them before
            # sizing another stage against the run's remaining position.
            self.reconcile_own_fills(run)
            run = self._runs().get_run(str(run.strategy_run_id))
        # 3. Derive the bounded actions for the current evidence.
        records = self.stage_records(run)
        caps = []
        shared_inventory = None
        if self._load_broker_positions is None:
            orders, detail = self.plan_exit(run)
            flat = self.run_is_flat(run)
        else:
            try:
                observed_at = monotonic()
                positions = await self._load_broker_positions(account_id)
                orders, detail, caps, flat, shared_inventory = await self._plan_broker_exit(
                    run, positions, account_id=account_id, observed_at=observed_at,
                )
            except (PositionsUnavailable, MetadataMissing) as exc:
                return {
                    "submitted": False, "complete": False, "orders": [],
                    "reason": BROKER_POSITIONS_UNAVAILABLE if isinstance(exc, PositionsUnavailable)
                              else "INSTRUMENT_METADATA_MISSING",
                    "option_run_id": str(run.strategy_run_id), "error": str(exc),
                }
        first_cap = bool(caps) and not any(
            isinstance(row, Mapping) and row.get("broker_position_caps") for row in run.orders
        )
        if records and records[-1].get("state") in (STAGE_PARTIAL, STAGE_REJECTED):
            previous = records[-1]
            refused_refs = {
                row["client_order_ref"] for row in previous.get("leg_outcomes", [])
                if row.get("state") == "not_sent"
            }

            def coordinate(row):
                return tuple(str(row.get(key) or "").upper()
                             for key in ("exchange", "tradingsymbol", "product", "transaction_type"))

            refused = {
                coordinate(leg): int(leg["quantity"]) for leg in previous.get("legs", [])
                if leg.get("client_order_ref") in refused_refs
            }
            retry = [
                {**row, "quantity": min(int(row["quantity"]), refused[key])}
                for row in orders if (key := coordinate(row)) in refused
            ]
            if retry:
                orders = retry

        digest = _digest({
            "option_run_id": str(run.strategy_run_id), "orders": orders, "detail": detail,
        }) if orders else ""
        recorded: Dict[str, Dict[str, Any]] = {}
        for row in records:
            stage_digest = str(row["stage_digest"])
            prior = recorded.get(stage_digest, {})
            # A delayed receipt for an older attempt cannot supersede a newer attempt.
            if int(row.get("attempt") or 1) >= int(prior.get("attempt") or 1):
                recorded[stage_digest] = row
        previous = recorded.get(digest)
        owner_reduction = getattr(self._place_orders, "owner_reduction", False) is True
        live_exit = (
            self._load_broker_positions is not None or owner_reduction
            or (run.metadata or {}).get("execution_environment") == "live"
        )
        if live_exit and (orders or not flat):
            # A changed size or basket can change the digest while still retrying
            # a leg. Check those attempts as well as an exact digest match.
            coordinates = {self._coordinate(order) for order in orders}
            for stage in reversed(list(recorded.values())):
                if stage.get("state") not in (STAGE_SUBMITTED, STAGE_PARTIAL):
                    continue
                if orders and stage["stage_digest"] != digest and not any(
                    self._coordinate(leg) in coordinates for leg in stage.get("legs", [])
                ):
                    continue
                if not self._stage_fills_accounted(run, stage):
                    return {
                        "submitted": False,
                        "complete": False,
                        "reason": "stage_fills_pending",
                        "stage_digest": stage["stage_digest"],
                        "option_run_id": str(run.strategy_run_id),
                        "orders": orders,
                        "detail": detail,
                    }

        owner_action = run.metadata.get(OWNER_EXIT_ACTION)
        if owner_action:
            # Require terminal receipts across coordinates, including after
            # protection takes over an owner exit.
            if (flat or any(order["transaction_type"] == "SELL" for order in orders)) and self.owner_terminal_pending(run):
                return {"submitted": False, "complete": False, "reason": "stage_fills_pending", "orders": []}
        if action_id:
            if orders:
                side = orders[0]["transaction_type"]
                same_stage = next((row for row in reversed(records)
                                   if row.get("action_id") == action_id
                                   and any(leg.get("transaction_type") == side for leg in row.get("legs", []))), None)
                if same_stage is not None:
                    # The reduction executor owns recovery and any safe remainder
                    # within a stage. A refused stage cannot mint another operation.
                    reason = next((row["error"] for row in same_stage.get("leg_outcomes", []) if row.get("error")),
                                  "short_close_incomplete" if side == "BUY" else "hedge_close_incomplete")
                    return {"submitted": False, "complete": False, "reason": reason, "orders": []}
        if not orders:
            flat_evidence = None
            if self._load_broker_positions is not None and flat:
                if not self.run_is_flat(run):
                    flat_evidence = "broker_positions_flat"
                elif run.status == "exiting" and owner_action:
                    flat_evidence = "confirmed_exit_fills"
                elif run.status in ("entered", "cleanup_required") and any(
                    trade.get("stage_fill_id") for trade in run.trades
                ):
                    flat_evidence = "confirmed_exit_fills"
            if flat_evidence or first_cap:
                if not self._record_exit_observation(
                    run, caps=caps if first_cap else [], flat_evidence=flat_evidence, exit_reason=exit_reason,
                ):
                    return {
                        "submitted": False, "complete": False, "reason": "option_run_state_changed",
                        "option_run_id": str(run.strategy_run_id), "orders": [],
                    }
            review = detail.get("reason") in ("shared_hedge_review_required", "option_ownership_unverified")
            return {
                "submitted": not review,
                "complete": flat,
                "reason": str(detail.get("reason") or "structure_flat") if flat or review else "no_permitted_action",
                "option_run_id": str(run.strategy_run_id),
                "orders": [],
                "detail": {**detail, "broker_position_caps": caps} if caps else detail,
                "ingested_fills": int(ingested.get("recorded") or 0),
            }
        if caps:
            detail = {**detail, "broker_position_caps": caps}
        # The ATTEMPT number is derived from the run's own durable records for this
        # evidence. A settled attempt can leave a remainder; a fresh reference
        # lets the next attempt close it without colliding with the prior order.
        attempt = 1 + int(previous.get("attempt") or 1) if previous else 1
        # The exit builder's rows carry the CONTRACT, so the claim resolves the
        # run's own leg id BY SYMBOL. Resolve against ``known_run_legs`` - the
        # held legs and the generations a roll released - because a released leg
        # that still nets non-zero is a real close row, and a claim that cannot
        # name its leg would record the confirmation against nothing. Current
        # legs win a shared symbol: the HELD leg is the one being traded.
        run_legs: Dict[str, Dict[str, Any]] = {}
        for leg in self.known_run_legs(run):
            leg = dict(leg or {})
            symbol = str(leg.get("tradingsymbol") or "")
            if not symbol or symbol in run_legs:
                continue
            run_legs[symbol] = {
                "leg_id": str(leg.get("leg_id") or ""),
                "instrument_token": leg.get("instrument_token"),
                "product": str(leg.get("product") or ""),
            }
        legs = self._stage_legs(
            orders=orders,
            digest=digest,
            attempt=attempt,
            legs_by_symbol=run_legs,
            leg_ids_by_symbol={
                symbol: str(meta.get("leg_id") or "") for symbol, meta in run_legs.items()
            },
        )
        if self._load_broker_positions is not None:
            # A manual close and reopen can restore the same net while the leg
            # waits for a writer slot. Bind both turnover counters into the claim.
            own = self.own_open_by_leg(run)
            broker_day = self._clock().astimezone(IST).date().isoformat()
            for leg in legs:
                position = positions[self._coordinate(leg)]
                leg.update(
                    broker_net_quantity=position.quantity,
                    broker_day=broker_day,
                    broker_day_buy_quantity=position.day_buy_quantity,
                    broker_day_sell_quantity=position.day_sell_quantity,
                    own_net_quantity=own.get(leg["leg_id"], 0),
                    structure_generation=run.metadata.get("structure_generation") or 1,
                )
        if previous is not None:
            previous_state = str(previous.get("state") or "")
            if previous_state == STAGE_UNKNOWN:
                # An attempted send whose outcome is unknown is NEVER re-sent.
                return {
                    "submitted": False,
                    "complete": False,
                    "reason": "stage_send_unknown",
                    "stage_digest": digest,
                    "option_run_id": str(run.strategy_run_id),
                    "orders": orders,
                    "leg_outcomes": list(previous.get("leg_outcomes") or []),
                    "detail": detail,
                }
            if previous_state == STAGE_REJECTED and _resolved_within(previous, retry_backoff_s):
                # Same evidence, rejected moments ago: retrying on every pass only grows the run's record.
                return {
                    "submitted": False,
                    "complete": False,
                    "reason": "stage_retry_backoff",
                    "stage_digest": digest,
                    "option_run_id": str(run.strategy_run_id),
                    "orders": orders,
                    "detail": detail,
                }
            detail = {**detail, "retry_after": previous_state}
        if self._place_orders is None:
            return {
                "submitted": False,
                "complete": False,
                "reason": "no_order_boundary",
                "stage_digest": digest,
                "orders": orders,
                "detail": detail,
            }
        idempotency_key = f"staged-structure-exit:{run.strategy_run_id}:{digest}:a{attempt}"
        # 4. DURABLE PRE-SEND CLAIM: the digest, the deterministic client order
        #    references and the EXACT per-leg quantities are written under the run
        #    store's row lock BEFORE the broker call, so a crash can never turn the
        #    same stage into a second (or larger) order.
        claim = {
            "stage_digest": digest,
            "attempt": int(attempt),
            "state": STAGE_SENDING,
            "idempotency_key": idempotency_key,
            "legs": legs,
            "worker_run_id": worker_run_id,
            "account_id": account_id,
            "structure_digest": structure_digest,
            "owner": self.owner,
            "lease_until": (
                self._clock() + timedelta(seconds=self.lease_seconds)
            ).isoformat(),
            "claim_digest": _digest(legs),
            "recorded_at": self._clock().isoformat(),
            "source": "owner_reduction_executor" if owner_reduction else "hosted_option_protection",
        }
        if action_id:
            claim["action_id"] = action_id
        if caps:
            claim["broker_position_caps"] = caps
        shared_refusal = ("option_ownership_unverified" if any(leg["transaction_type"] == "BUY" for leg in legs)
                          else "shared_hedge_review_required")
        try:
            # ATOMIC: one sender owns the stage. The run's row lock makes the
            # "is another claim live?" check and the insert one decision, so two
            # submitters that derived the same stage cannot both reach the broker.
            run_id = str(run.strategy_run_id)
            if shared_inventory:
                from backend.options.protection.shared_exit import fresh, verified_peer_inventory

                claim["peer_inventory_verified"] = True
                won, holder = await asyncio.to_thread(
                    self._runs().claim_stage, run_id, claim, now=self._clock(), expected_stage_records=len(records),
                    preclaim_check=lambda db: verified_peer_inventory(self, db, run, account_id, *shared_inventory),
                )
            else:
                won, holder = self._runs().claim_stage(
                    run_id, claim, now=self._clock(), expected_stage_records=len(records)
                )
            if not won:
                return {
                    "submitted": False,
                    "complete": False,
                    "option_run_id": run_id,
                    "reason": shared_refusal if shared_inventory and not holder else "stage_claimed_by_other",
                    "stage_digest": str((holder or {}).get("stage_digest") or digest),
                    "holder": {
                        "owner": str((holder or {}).get("owner") or ""),
                        "lease_until": str((holder or {}).get("lease_until") or ""),
                        "attempt": int((holder or {}).get("attempt") or 1),
                    },
                    "orders": orders,
                    "detail": detail,
                }
        except Exception as exc:  # noqa: BLE001 - no claim, no send
            return {
                "submitted": False,
                "complete": False,
                "option_run_id": run_id,
                "reason": shared_refusal if shared_inventory else "stage_claim_failed",
                "error": type(exc).__name__ if shared_inventory else str(exc),
                "stage_digest": digest,
                "orders": orders,
                "detail": detail,
            }
        if first_cap and self._notify_broker_cap is not None:
            self._notify_broker_cap(str(run.strategy_run_id))
        if shared_inventory and not fresh(observed_at):
            # Commit itself may have consumed the remaining freshness budget.
            # The boundary has not been called, so this is a proven no-send.
            self._record_stage(run_id, {
                **claim, "state": STAGE_REJECTED, "reason": "peer_inventory_expired",
                "leg_outcomes": [{"state": "not_sent", "client_order_ref": leg["client_order_ref"]}
                                 for leg in legs],
                "resolved_at": self._clock().isoformat(),
            })
            return {"submitted": False, "complete": False, "option_run_id": run_id,
                    "reason": shared_refusal, "orders": []}
        try:
            result = self._place_orders(
                account_id=account_id,
                worker_run_id=worker_run_id,
                option_run_id=str(run.strategy_run_id),
                structure_digest=structure_digest,
                legs=[dict(leg) for leg in legs],
                idempotency_key=idempotency_key,
            )
            if hasattr(result, "__await__"):
                result = await result
        except Exception as exc:  # noqa: BLE001 - an unknown send stays unresolved
            self._record_stage(
                str(run.strategy_run_id),
                {
                    **claim,
                    "state": STAGE_UNKNOWN,
                    "reason": "ORDER_BOUNDARY_FAILED",
                    "error": str(exc),
                    "resolved_at": self._clock().isoformat(),
                },
            )
            return {
                "submitted": False,
                "complete": False,
                "reason": "stage_send_unknown",
                "error": str(exc),
                "stage_digest": digest,
                "orders": orders,
                "detail": detail,
            }
        payload = dict(result or {}) if isinstance(result, Mapping) else {}
        outcomes = self._leg_outcomes(legs=legs, payload=payload)
        record_legs = [
            {**leg, "order_id": outcome.get("order_id"), "error": outcome.get("error")}
            for leg, outcome in zip(legs, outcomes)
        ]
        if claim["source"] == "owner_reduction_executor":
            answers = {row["index"]: row for row in payload.get("legs", [])}
            outcomes = [{**row, **answers.get(index, {"state": "unknown"})} for index, row in enumerate(outcomes)]
            verdict = self._reduction_stage_verdict(claim, outcomes)
            state, reason, record_legs = verdict["state"], verdict["reason"], verdict["legs"]
        elif all(row.get("order_id") for row in outcomes):
            state = STAGE_SUBMITTED
            reason = "submitted"
        else:
            verdict = self._resolve_sending_stage(run, {**claim, "legs": record_legs})
            state = str(verdict["state"])
            reason = str(verdict["reason"])
            for outcome, resolved in zip(outcomes, verdict.get("leg_outcomes", [])):
                outcome.update(resolved)
            record_legs = verdict.get("legs", record_legs)
        blockers = [
            {
                "tradingsymbol": row.get("tradingsymbol"),
                "quantity": row.get("quantity"),
                "blocker": "ORDER_NOT_ACCEPTED",
                "error": row.get("error"),
            }
            for row in outcomes
            if not row.get("order_id")
        ]
        record = {
            **claim,
            "state": state,
            "legs": record_legs,
            "leg_outcomes": outcomes,
            "reason": reason,
            "blockers": blockers,
            "ingested_fills": int(ingested.get("recorded") or 0),
            "resolved_at": self._clock().isoformat(),
        }
        try:
            self._record_stage(str(run.strategy_run_id), record)
        except Exception as exc:  # noqa: BLE001 - the order exists; the record must say so
            return {
                "submitted": True,
                "complete": False,
                "reason": "stage_record_failed",
                "error": str(exc),
                "stage_digest": digest,
                "orders": orders,
                "detail": detail,
            }
        if state in (STAGE_UNKNOWN, STAGE_REJECTED):
            return {
                "submitted": False,
                "complete": False,
                "reason": "stage_send_unknown" if state == STAGE_UNKNOWN else "stage_not_sent",
                "stage_digest": digest,
                "option_run_id": str(run.strategy_run_id),
                "orders": orders,
                "leg_outcomes": outcomes,
                "blockers": blockers,
                "detail": detail,
            }
        return {
            "submitted": True,
            "complete": flat,
            "reason": "submitted",
            "stage_digest": digest,
            "option_run_id": str(run.strategy_run_id),
            "orders": orders,
            "order_ids": [str(physical["order_id"]) for row in outcomes
                          for physical in _physical_legs(row) if physical.get("order_id")],
            "leg_outcomes": outcomes,
            "blockers": blockers,
            "detail": detail,
            "withheld_hedges": list(detail.get("withheld_hedges") or []),
        }

    @staticmethod
    def _leg_outcomes(
        *, legs: Sequence[Mapping[str, Any]], payload: Mapping[str, Any]
    ) -> List[Dict[str, Any]]:
        """Align broker IDs and typed refusal observations to the claimed legs."""
        answers = list(payload.get("legs") or [])
        by_index: Dict[int, Dict[str, Any]] = {}
        for position, answer in enumerate(answers):
            answer = dict(answer or {}) if isinstance(answer, Mapping) else {}
            index = int(answer.get("index", position))
            by_index[index] = answer
        ids = [str(value) for value in (payload.get("order_ids") or []) if value]
        outcomes: List[Dict[str, Any]] = []
        for index, leg in enumerate(legs):
            answer = by_index.get(index, {})
            order_id = str(answer.get("order_id") or "")
            if not answers and len(ids) == len(legs):
                order_id = ids[index]
            outcomes.append(
                {
                    "index": index,
                    "client_order_ref": str(leg.get("client_order_ref") or ""),
                    "tradingsymbol": str(leg.get("tradingsymbol") or ""),
                    "transaction_type": str(leg.get("transaction_type") or ""),
                    "quantity": int(leg.get("quantity") or 0),
                    "order_id": order_id or None,
                    "not_sent": answer.get("not_sent") is True,
                    "error": (
                        None
                        if order_id
                        else str(answer.get("error") or "no order reference returned")
                    ),
                }
            )
        return outcomes
