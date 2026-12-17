"""Account-wide fill truth, the manual book, reconciliation and the freeze.

Why this module exists
----------------------

The broker exposes ONE net position per ``(instrument, product)`` and knows
nothing about which strategy opened it. G1 gave each strategy its own
attributable book; this module supplies the two things that book cannot answer
alone:

1. **Account-wide ingested truth.** Every fill on the account — from a platform
   strategy, a webhook, or a human tapping "sell" in the broker app — is
   persisted as an insert-only fact keyed by durable broker identity
   ``(account_id, trade_id)``. Nothing is ever rewritten or deleted, so a bad
   ingest generation is corrected by ingesting the missing truth.

2. **The manual book as a derived residual.** The manual quantity for a
   coordinate is

       Σ signed unlinked ingested facts − Σ adjustment-line deltas

   and deliberately **not** ``broker − attributed``: subtracting from the broker
   net would silently absorb missing ingestion, which is exactly the condition
   ``pending_ingest`` exists to expose (R3 §17, D-1). Before any adjustment
   exists this reduces to the unlinked-facts sum.

The accounting identity this module serves is, per coordinate,

    broker_quantity == Σ attributed (strategy books) + manual_quantity

Worker order checks and hosted continuation can still use stored reconciliation
classifications. Risk-reducing exits are permitted within the broker net.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Sequence, Set, Tuple

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from backend.broker_api.core.timestamps import parse_kite_timestamp
from backend.strategies.attribution_models import (
    AccountIngestState,
    BrokerTradeFact,
    StrategyAttributionAdjustmentLine,
    StrategyReconciliationState,
)

#: A quantity coordinate: the broker's own position key minus the account.
Coordinate = Tuple[int, str, str, str]

#: Ingest states (mirrors ``ck_ais_status``).
INGEST_IDLE = "idle"
INGEST_REFRESHING = "refreshing"
INGEST_STALE = "stale"

#: Divergence classes (mirrors ``ck_srs_divergence_class``).
ALIGNED = "aligned"
PENDING_INGEST = "pending_ingest"
UNEXPLAINED = "unexplained"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _coord(row: Any) -> Coordinate:
    return (int(row[0]), str(row[1]), str(row[2]), str(row[3]))


def _signed(transaction_type: Any, quantity: Any) -> int:
    qty = int(quantity or 0)
    return qty if str(transaction_type or "").upper() == "BUY" else -qty


class AccountTruthStore:
    """Persisted account truth: ingested facts, ingest state, manual residual.

    New tables are written and read through the ORM on the shared ``Base``
    (portable to the SQLite test database); pre-existing platform tables are read
    through the codebase's ``public.``-qualified Core SQL.
    """

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        if session_factory is None:
            from backend.app.database import SessionLocal

            session_factory = SessionLocal
        self.session_factory = session_factory

    # ------------------------------------------------------------ ingest state

    def ingest_state(self, *, account_id: str, db: Optional[Any] = None) -> Dict[str, Any]:
        """The account's ingest cursor. A missing row reads as the initial idle state."""
        owns_db = db is None
        session = db or self.session_factory()
        try:
            row = session.execute(
                select(AccountIngestState).where(AccountIngestState.account_id == account_id)
            ).scalar_one_or_none()
            if row is None:
                return {
                    "account_id": account_id,
                    "ingest_generation": 0,
                    "status": INGEST_IDLE,
                    "last_orders_fetch_at": None,
                    "last_complete_ingest_at": None,
                }
            return {
                "account_id": str(row.account_id),
                "ingest_generation": int(row.ingest_generation or 0),
                "status": str(row.status or INGEST_IDLE),
                "last_orders_fetch_at": row.last_orders_fetch_at,
                "last_complete_ingest_at": row.last_complete_ingest_at,
            }
        finally:
            if owns_db:
                session.close()

    def begin_ingest(self, *, account_id: str, db: Optional[Any] = None) -> int:
        """Open a new ingest generation and mark the account ``refreshing``."""
        owns_db = db is None
        session = db or self.session_factory()
        try:
            # A read followed by an ORM increment lets overlapping refreshes
            # obtain the same generation, including the first ever refresh.
            if session.get_bind().dialect.name == "sqlite":
                from sqlalchemy.dialects.sqlite import insert
            else:
                from sqlalchemy.dialects.postgresql import insert

            now = _utcnow()
            values = dict(status=INGEST_REFRESHING, last_orders_fetch_at=now, updated_at=now)
            start = insert(AccountIngestState).values(account_id=account_id, ingest_generation=1, **values)
            started = session.scalar(
                start.on_conflict_do_update(
                    index_elements=[AccountIngestState.account_id],
                    set_={**values, "ingest_generation": AccountIngestState.ingest_generation + 1},
                ).returning(AccountIngestState),
                execution_options={"populate_existing": True},
            )
            generation = int(started.ingest_generation)
            if owns_db:
                session.commit()
            return generation
        except Exception:
            if owns_db:
                session.rollback()
            raise
        finally:
            if owns_db:
                session.close()

    def complete_ingest(self, *, account_id: str, generation: int, db: Optional[Any] = None) -> bool:
        """Publish the cycle only when this generation is still current."""
        return self._set_ingest_status(
            account_id=account_id,
            status=INGEST_IDLE,
            generation=generation,
            complete=True,
            db=db,
        )

    def fail_ingest(self, *, account_id: str, generation: int, db: Optional[Any] = None) -> None:
        """A failed cycle leaves the state ``stale`` — never silently complete."""
        self._set_ingest_status(
            account_id=account_id,
            status=INGEST_STALE,
            generation=generation,
            complete=False,
            db=db,
        )

    def _set_ingest_status(
        self,
        *,
        account_id: str,
        status: str,
        generation: int,
        complete: bool,
        db: Optional[Any],
    ) -> bool:
        owns_db = db is None
        session = db or self.session_factory()
        try:
            # A late callback must neither clear a newer outage nor refresh
            # freshness evidence by repeating completion of a retired cycle.
            now = _utcnow()
            values = dict(status=status, updated_at=now)
            if complete:
                values["last_complete_ingest_at"] = now
            result = session.execute(
                update(AccountIngestState).where(
                    AccountIngestState.account_id == account_id,
                    AccountIngestState.ingest_generation == generation,
                    AccountIngestState.status == INGEST_REFRESHING,
                ).values(**values)
            )
            if owns_db:
                session.commit()
            return result.rowcount == 1
        except Exception:
            if owns_db:
                session.rollback()
            raise
        finally:
            if owns_db:
                session.close()

    # ---------------------------------------------------------------- facts

    def ingest_trades(
        self,
        *,
        account_id: str,
        trades: Sequence[Dict[str, Any]],
        generation: Optional[int] = None,
        db: Optional[Any] = None,
    ) -> Dict[str, int]:
        """Persist broker trades as account truth. Insert-only; dedupe by identity.

        Returns ``{"inserted", "skipped"}``. Skipping an already-known
        ``(account_id, trade_id)`` is the normal steady state of a periodic
        cycle, not an error.
        """
        owns_db = db is None
        session = db or self.session_factory()
        try:
            effective_generation = (
                int(generation)
                if generation is not None
                else int(self.ingest_state(account_id=account_id, db=session)["ingest_generation"])
            )
            existing: Set[str] = {
                str(value)
                for value in session.execute(
                    select(BrokerTradeFact.trade_id).where(BrokerTradeFact.account_id == account_id)
                ).scalars()
            }
            inserted = 0
            skipped = 0
            for trade in trades:
                trade_id = str(trade.get("trade_id") or "").strip()
                if not trade_id:
                    continue
                if trade_id in existing:
                    skipped += 1
                    continue
                quantity = int(trade.get("quantity") or 0)
                if quantity <= 0:
                    skipped += 1
                    continue
                order_id = str(trade.get("order_id") or "").strip()
                if not order_id:
                    skipped += 1
                    continue
                session.add(
                    BrokerTradeFact(
                        fact_id=str(uuid.uuid4()),
                        account_id=account_id,
                        trade_id=trade_id,
                        broker_order_id=order_id,
                        instrument_token=int(trade.get("instrument_token") or 0),
                        exchange=str(trade.get("exchange") or ""),
                        tradingsymbol=str(trade.get("tradingsymbol") or ""),
                        product=str(trade.get("product") or ""),
                        transaction_type=str(trade.get("transaction_type") or "BUY").upper(),
                        quantity=quantity,
                        fill_price=_optional_float(
                            trade.get("average_price") or trade.get("price")
                        ),
                        trade_timestamp=parse_kite_timestamp(
                            trade.get("fill_timestamp")
                            or trade.get("exchange_timestamp")
                            or trade.get("order_timestamp")
                        ),
                        ingest_generation=effective_generation,
                    )
                )
                existing.add(trade_id)
                inserted += 1
            session.flush()
            if owns_db:
                session.commit()
            return {"inserted": inserted, "skipped": skipped}
        except Exception:
            if owns_db:
                session.rollback()
            raise
        finally:
            if owns_db:
                session.close()

    def fact_count(self, *, account_id: str, db: Optional[Any] = None) -> int:
        owns_db = db is None
        session = db or self.session_factory()
        try:
            return int(
                session.execute(
                    select(func.count())
                    .select_from(BrokerTradeFact)
                    .where(BrokerTradeFact.account_id == account_id)
                ).scalar()
                or 0
            )
        finally:
            if owns_db:
                session.close()

    # ------------------------------------------------------- manual residual

    def manual_residual_by_coordinate(
        self, *, account_id: str, db: Optional[Any] = None
    ) -> Dict[Coordinate, int]:
        """The manual book: signed unlinked facts minus adjustment-line deltas.

        Never ``broker − attributed``. A coordinate whose fills are all linked
        and has no adjustments reports ``0`` (present, so callers can see it is
        clean rather than merely unknown).
        """
        from backend.strategies.conversion import REASON as CONVERSION
        from backend.strategies.corporate_actions import CONFIRMED
        from backend.strategies.attribution_models import StrategyAttributionAdjustment

        owns_db = db is None
        session = db or self.session_factory()
        try:
            facts = session.execute(
                select(
                    BrokerTradeFact.instrument_token,
                    BrokerTradeFact.exchange,
                    BrokerTradeFact.tradingsymbol,
                    BrokerTradeFact.product,
                    BrokerTradeFact.broker_order_id,
                    BrokerTradeFact.transaction_type,
                    BrokerTradeFact.quantity,
                ).where(BrokerTradeFact.account_id == account_id)
            ).all()
            linked_orders = self._linked_order_ids(session, account_id=account_id)
            adjustments = session.execute(
                select(
                    StrategyAttributionAdjustmentLine.instrument_token,
                    StrategyAttributionAdjustmentLine.exchange,
                    StrategyAttributionAdjustmentLine.tradingsymbol,
                    StrategyAttributionAdjustmentLine.product,
                    StrategyAttributionAdjustmentLine.quantity_delta,
                ).join(
                    StrategyAttributionAdjustment,
                    StrategyAttributionAdjustment.adjustment_id == StrategyAttributionAdjustmentLine.adjustment_id,
                ).where(
                    StrategyAttributionAdjustmentLine.account_id == account_id,
                    StrategyAttributionAdjustment.reason_code.notin_((CONFIRMED, CONVERSION)),
                )
            ).all()
        finally:
            if owns_db:
                session.close()

        residual: Dict[Coordinate, int] = {}
        for row in facts:
            values = list(row)
            coord = _coord(values)
            residual.setdefault(coord, 0)
            if str(values[4] or "") in linked_orders:
                continue
            residual[coord] += _signed(values[5], values[6])
        for row in adjustments:
            values = list(row)
            coord = _coord(values)
            residual.setdefault(coord, 0)
            # A line's delta is the quantity credited to the strategy, so the
            # manual residual moves the opposite way by construction.
            residual[coord] -= int(values[4] or 0)
        return residual

    @staticmethod
    def _linked_order_ids(session: Any, *, account_id: str) -> Set[str]:
        """Order ids a platform execution link claims for this account.

        Order-level attribution is what makes a fact *tracked*; a missing link
        table means nothing is claimed, so every fact is manual — which is the
        honest reading, not a silent zero.
        """
        try:
            rows = session.execute(
                text(
                    """
                    SELECT DISTINCT broker_order_id
                    FROM public.worker_live_execution_links
                    WHERE account_id = :account_id
                      AND COALESCE(NULLIF(broker_order_id, ''), '') <> ''
                    """
                ),
                {"account_id": account_id},
            ).fetchall()
        except SQLAlchemyError:
            return set()
        return {str(row[0]) for row in rows}


    def recent_external_fill(self, db, policy, symbols):
        """Do not poll Kite for every healthy armed run. Start with the ingest journal."""
        from sqlalchemy import bindparam

        return db.execute(text("""
            SELECT 1 FROM broker_trade_facts f
            WHERE f.account_id=:account AND f.trade_timestamp >= :armed AND f.tradingsymbol IN :symbols
              AND NOT EXISTS (SELECT 1 FROM public.worker_live_execution_links l
                              WHERE l.account_id=f.account_id AND l.broker_order_id=f.broker_order_id)
            LIMIT 1
        """).bindparams(bindparam("symbols", expanding=True)), {
            "account": policy["account_id"], "armed": datetime.fromisoformat(policy["armed_at"]),
            "symbols": sorted(symbols),
        }).first() is not None

    def verify_option_residual(self, db, *, policy, legs, orders, trades):
        """Only a uniquely attributed reduction with matched, unlinked trade facts qualifies."""
        from backend.strategies.attribution_models import StrategyPositionProjection as Projection

        account = policy["account_id"]
        armed = datetime.fromisoformat(policy["armed_at"])
        manual = self.manual_residual_by_coordinate(account_id=account, db=db)
        broker_trades = {(str(t["order_id"]), str(t["trade_id"])): t for t in trades}
        for leg in legs:
            key = coordinate_of(leg)
            expected, remaining = leg["expected"], leg["remaining"]
            delta = remaining - expected
            if abs(remaining) > abs(expected) or expected * remaining < 0:
                return "excess_or_reversed_position"
            if self.option_write_pending(db, account, leg):
                return "unresolved_broker_write"
            rows = db.execute(select(Projection).where(
                Projection.account_id == account, Projection.execution_environment == "live",
                Projection.exchange == key[1], Projection.tradingsymbol == key[2],
                Projection.product == key[3], Projection.net_quantity != 0,
            )).scalars().all()
            if (len(rows) != int(bool(expected)) or any(
                row.strategy_id != policy["strategy_id"] or row.net_quantity != expected
                or row.instrument_token != key[0] or row.unresolved_reason for row in rows
            )):
                return "shared_or_unattributed_position"
            if manual.get(key, 0) != delta:
                return "account_truth_mismatch"
            if not delta:
                continue
            facts = db.execute(select(BrokerTradeFact).where(
                BrokerTradeFact.account_id == account, BrokerTradeFact.instrument_token == key[0],
                BrokerTradeFact.exchange == key[1], BrokerTradeFact.tradingsymbol == key[2],
                BrokerTradeFact.product == key[3], BrokerTradeFact.trade_timestamp >= armed,
            )).scalars()
            signed = 0
            matched = {}
            for fact in facts:
                oid = fact.broker_order_id
                # Unlike display-only residuals, absent linkage evidence cannot authorize a close.
                if db.execute(text("""
                    SELECT 1 FROM public.worker_live_execution_links WHERE account_id=:account AND broker_order_id=:oid
                    UNION ALL SELECT 1 FROM public.kite_write_claim_orders WHERE account_id=:account AND broker_order_id=:oid
                    UNION ALL SELECT 1 FROM public.kite_write_claims WHERE account_id=:account AND broker_order_id=:oid
                """), {"account": account, "oid": oid}).first():
                    continue
                order = orders.get(oid, {})
                trade = broker_trades.get((oid, fact.trade_id), {})
                if (order.get("status") != "COMPLETE" or order.get("variety") != "regular"
                        or order.get("placed_by") != account.removeprefix("kite:")
                        or order.get("tag") or order.get("tags") or order.get("meta") or order.get("parent_order_id")
                        or coordinate_of(order) != key or coordinate_of(trade) != key
                        or trade.get("quantity") != fact.quantity or trade.get("transaction_type") != fact.transaction_type
                        or order.get("transaction_type") != fact.transaction_type
                        or order.get("pending_quantity") != 0 or order.get("cancelled_quantity") != 0
                        or _signed(fact.transaction_type, fact.quantity) * delta <= 0):
                    return "manual_fill_unverified"
                signed += _signed(fact.transaction_type, fact.quantity)
                matched[oid] = matched.get(oid, 0) + fact.quantity
            if signed != delta or any(orders[oid].get("quantity") != qty or orders[oid].get("filled_quantity") != qty
                                      for oid, qty in matched.items()):
                return "manual_fill_unverified"
        return None

    @staticmethod
    def option_write_pending(db, account, leg):
        return db.execute(text("""
            SELECT 1 FROM public.kite_write_claims
            WHERE account_id=:account AND exchange=:exchange AND tradingsymbol=:tradingsymbol AND product=:product
              AND (state IN ('pending','placed','working','unknown')
                   OR (state='terminal' AND fills_accounted_quantity < filled_quantity))
            LIMIT 1
        """), {**leg, "account": account}).first() is not None

    # --------------------------------------------------------- adjustments

    def create_reclassification(self, **kwargs: Any) -> Dict[str, Any]:
        """Append-only owner reclassification, implemented with the attribution store.

        The adjustment tables are attribution state (they move quantity between
        the manual residual and a strategy book), so the single implementation
        lives beside the fold that consumes them; this delegates so callers have
        one account-truth surface.
        """
        from backend.strategies.attribution import SqlAttributionStore

        return SqlAttributionStore(session_factory=self.session_factory).create_reclassification(**kwargs)

    # --------------------------------------------------------- reconciliation

    def broker_quantities(self, *, account_id: str, db: Optional[Any] = None) -> Dict[Coordinate, int]:
        """The broker's own net per coordinate (the account's live book)."""
        owns_db = db is None
        session = db or self.session_factory()
        try:
            rows = session.execute(
                text(
                    """
                    SELECT instrument_token, exchange, tradingsymbol, product, net_quantity
                    FROM public.account_positions
                    WHERE account_id = :account_id
                    """
                ),
                {"account_id": account_id},
            ).fetchall()
        except SQLAlchemyError:
            return {}
        finally:
            if owns_db:
                session.close()
        return {_coord(row): int(row[4] or 0) for row in rows}

    def reconciliation_state(
        self, *, account_id: str, db: Optional[Any] = None
    ) -> Dict[Coordinate, Dict[str, Any]]:
        owns_db = db is None
        session = db or self.session_factory()
        try:
            rows = session.execute(
                select(StrategyReconciliationState).where(
                    StrategyReconciliationState.account_id == account_id
                )
            ).scalars().all()
        finally:
            if owns_db:
                session.close()
        return {
            (
                int(row.instrument_token),
                str(row.exchange),
                str(row.tradingsymbol),
                str(row.product),
            ): {
                "divergence_class": str(row.divergence_class),
                "broker_quantity": int(row.broker_quantity),
                "attributed_quantity": int(row.attributed_quantity),
                "manual_quantity": int(row.manual_quantity),
                "residual_quantity": int(row.residual_quantity),
                "refresh_attempts": int(row.refresh_attempts or 0),
                "owner_notified_at": row.owner_notified_at,
                "last_checked_at": row.last_checked_at,
            }
            for row in rows
        }

class AccountTruthService:
    """Bounded, per-account-isolated ingestion.

    One account's broker error must never stall the others: each account is
    ingesting independently and a failure leaves that account's ingest state
    ``stale`` (so divergence classification can see the truth is not fresh)
    rather than pretending the cycle completed.
    """

    def __init__(
        self,
        store: Optional[AccountTruthStore] = None,
        *,
        trades_provider: Optional[Callable[[str], Any]] = None,
        run_async: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.store = store or AccountTruthStore()
        self._trades_provider = trades_provider
        if run_async is None:
            run_async = asyncio.to_thread
        self._run_async = run_async

    async def ingest_account(self, account_id: str) -> Dict[str, Any]:
        """Run one ingest cycle for one account, never raising to the caller."""
        generation = await self._run_async(self.store.begin_ingest, account_id=account_id)
        holding_observation = None
        try:
            if self._trades_provider is None:
                trades, holding_observation = await self._run_async(
                    _default_account_observation, account_id, self.store.session_factory
                )
            else:
                trades = await self._trades(account_id)
        except Exception as exc:  # noqa: BLE001 - isolation is the point
            await self._run_async(
                self.store.fail_ingest, account_id=account_id, generation=generation
            )
            return {
                "account_id": account_id,
                "error": type(exc).__name__,
                "detail": str(exc),
                "generation": generation,
            }
        try:
            counts = await self._run_async(
                self.store.ingest_trades,
                account_id=account_id,
                trades=trades,
                generation=generation,
            )
            published = await self._run_async(
                self.store.complete_ingest, account_id=account_id, generation=generation
            )
            if published is False:
                return {"account_id": account_id, "generation": generation, "error": "ingest_superseded"}
            if holding_observation is not None:
                from backend.strategies.corporate_actions import observe_holdings

                holdings, observed_at = holding_observation
                try:
                    await self._run_async(
                        observe_holdings, self.store.session_factory, account_id, holdings, trades, observed_at
                    )
                except Exception:
                    logging.exception("Could not check delivery holdings for splits or bonuses")
            return {
                "account_id": account_id,
                "generation": generation,
                "inserted": counts["inserted"],
                "skipped": counts["skipped"],
            }
        except Exception as exc:  # noqa: BLE001
            await self._run_async(
                self.store.fail_ingest, account_id=account_id, generation=generation
            )
            return {
                "account_id": account_id,
                "error": type(exc).__name__,
                "detail": str(exc),
                "generation": generation,
            }

    async def ingest_accounts(self, account_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Ingest several accounts, isolating each failure from the others."""
        results: Dict[str, Dict[str, Any]] = {}
        for account_id in account_ids:
            results[str(account_id)] = await self.ingest_account(str(account_id))
        return results

    async def _trades(self, account_id: str) -> Sequence[Dict[str, Any]]:
        provided = self._trades_provider(account_id)
        if asyncio.iscoroutine(provided):
            provided = await provided
        return list(provided or [])


def reconciliation_refusal(
    *,
    account_id: str,
    coordinate: Coordinate,
    divergence_class: Optional[str],
    side: str,
    net_quantity: int,
) -> Optional[Dict[str, Any]]:
    """``None`` when the order may proceed; a named refusal otherwise.

    A frozen coordinate admits only risk-**reducing** orders: a SELL against a
    long net, or a BUY against a short net. Everything else would increase
    exposure while the book is not trustworthy. The refusal names the
    reconciliation state so a negative manual residual is explicit rather than
    mysterious (walkthrough 7 case 2).
    """
    if divergence_class is None or divergence_class == ALIGNED:
        return None
    normalized = str(side or "").upper()
    reducing = (net_quantity > 0 and normalized == "SELL") or (
        net_quantity < 0 and normalized == "BUY"
    )
    if reducing:
        return None
    return {
        "rejection_reason": "RECONCILIATION_FREEZE",
        "account_id": account_id,
        "coordinate": {
            "instrument_token": coordinate[0],
            "exchange": coordinate[1],
            "tradingsymbol": coordinate[2],
            "product": coordinate[3],
        },
        "divergence_class": divergence_class,
        "broker_net_quantity": net_quantity,
        "message": (
            "New exposure on this instrument is frozen while account truth is "
            f"reconciling ({divergence_class}); risk-reducing orders remain permitted."
        ),
    }


def coordinate_of(order: Dict[str, Any]) -> Coordinate:
    """The reconciliation coordinate an order acts on."""
    return (
        int(order.get("instrument_token") or 0),
        str(order.get("exchange") or ""),
        str(order.get("tradingsymbol") or ""),
        str(order.get("product") or ""),
    )


def unresolved_exit_detail(*, divergence_class: str, manual_quantity: int, broker_net: int) -> Dict[str, Any]:
    """Detail for the one-sided broker-net exit guard, naming reconciliation.

    The guard's arithmetic is unchanged — an exit sized to the strategy book can
    exceed the broker net when a manual residual has already reduced it. What
    changes is that the refusal now says *why*, instead of looking like a broker
    inconsistency.
    """
    return {
        "rejection_reason": "MANUAL_RESIDUAL_BLOCKS_FULL_EXIT",
        "divergence_class": divergence_class,
        "manual_quantity": manual_quantity,
        "broker_net_quantity": broker_net,
        "message": (
            "The account holds less than this strategy's attributed quantity because "
            f"{abs(manual_quantity)} is unattributed manual exposure "
            f"(reconciliation: {divergence_class}). Reduce the strategy's exit size, "
            "or reclassify the manual fill with an audited adjustment."
        ),
    }


def _owner_channels(repository: Any, owner_id: str) -> list:
    try:
        channels = repository.list_channels(owner_id) if hasattr(repository, "list_channels") else []
    except Exception:
        channels = []
    names = []
    for channel in channels or []:
        if isinstance(channel, Mapping):
            name = channel.get("name") or channel.get("channel_name")
            active = str(channel.get("status") or "active") == "active" and channel.get("enabled", True) is not False
        else:
            name = getattr(channel, "name", None)
            active = bool(getattr(channel, "enabled", True))
        if name and active:
            names.append(str(name))
    return names


def _default_account_observation(account_id: str, session_factory):
    """Read the account's broker-wide trade book.

    ``kite.trades()`` is the account-wide trade book, which is exactly the truth
    being ingested: it covers platform-tracked and untracked fills alike, so the
    cycle does not need to walk orders and risk missing a fill whose order it
    never tracked.
    """
    from backend.api.routers.worker_shared import _load_live_kite_for_account
    from backend.broker_api.orders import OrdersService
    from backend.strategies.corporate_actions import read_holdings, watches_holdings

    kite = _load_live_kite_for_account(account_id)
    holdings = None
    if watches_holdings(session_factory, account_id):
        observed_at = _utcnow()
        holdings = (read_holdings(kite), observed_at)
    service = OrdersService()
    trades = service.trades(kite, f"account-truth-ingest-{account_id}")
    return [trade.model_dump(mode="json") for trade in trades], holdings


def _optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
