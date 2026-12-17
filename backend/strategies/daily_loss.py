"""Today's realized loss for one strategy, and the account-wide day-loss cap.

Two controls read one number each, and both are handed to admission as
*evidence* (admission stays pure - it never reaches for the network or the
database itself):

* the strategy's ``daily_loss_budget_inr`` - the strategy's OWN realized P&L for
  today's IST session, computed from its attributed confirmed fills;
* the account-wide ``account_daily_loss_cap_inr`` (platform live settings) - the
  BROKER's own day P&L for the whole account, summed from the reconciled
  ``account_positions`` book (the same ``realized_pnl + unrealised`` figure the
  realtime positions service publishes as ``pnl``).

Method (strategy realized P&L): **average cost (moving average)**. Every
attributed fill is replayed in ``(fill_timestamp, trade_id)`` order, keeping a
signed position and an average price per ``(instrument_token, product)`` book.
A fill that ADDS in the direction of the open position re-weights the average; a
fill that REDUCES realizes ``(price - average) * closed_quantity`` signed by the
position side, and a fill that crosses flat re-opens the remainder at its own
price. Only the realized part of fills whose own timestamp is inside TODAY'S IST
calendar day is summed - the cost basis still comes from the full history, so a
position carried in from an earlier day realizes correctly when it closes.

Charges: subtracted *when the fill source records them*. Neither
``order_trade_fills`` nor ``paper_trades`` carries a per-fill charge, so the
reader takes the strategy's own ORDER-level estimate for orders that filled
today - ``live_order_intents.cost_contract_json`` for live,
``paper_orders.metadata_json`` for paper - deduplicated per order. A charge
lookup that cannot be read degrades to zero (charges are an enhancement, not the
control) and never turns readable P&L into unreadable evidence.

Fail-closed: an evidence source that cannot be read returns ``None`` so admission
refuses an exposure-increasing plan instead of silently treating the limit as
satisfied. Only the ACCOUNT-wide P&L is fail-closed this way when a cap is
configured in automatic mode. An unreadable policy also blocks live increases.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, DecimalException
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import bindparam, select, text

from backend.platform.settings import SettingsUnavailable, read_live_settings
from backend.shared.serialization import _row_mapping
from backend.strategies.attribution import SqlAttributionStore
from backend.strategies.attribution_models import StrategyRunBinding

logger = logging.getLogger(__name__)

#: The exchange's trading day is the IST calendar day. India has never observed
#: DST, so a fixed +05:30 offset is exact and needs no tz database.
IST = timezone(timedelta(hours=5, minutes=30))

# The broker book is normally reconciled every few seconds. Four missed periods
# is fresh enough for a control-plane read, while an overnight or outage-era row
# can never masquerade as today's broker evidence.
POSITIONS_FRESHNESS = timedelta(seconds=120)
SESSION_OPEN = time(9, 15)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_datetime(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class FillFact:
    """One attributed confirmed fill, with the price the average-cost fold needs."""

    order_id: str
    instrument_token: int
    product: str
    signed_quantity: int
    price: float
    effective_at: datetime
    quantity_adjustment: bool = False
    conversion: bool = False


def conversion_cost(quantity: int, average: float, fact: FillFact) -> tuple[int, float]:
    remaining = quantity + fact.signed_quantity
    if fact.signed_quantity < 0:
        return remaining, average if remaining else 0.0
    return remaining, (quantity * average + fact.signed_quantity * fact.price) / remaining


def conversion_facts(db, account, strategy, environment):
    from backend.strategies.conversion import conversions

    return [
        FillFact(
            row["adjustment_id"], row["instrument_token"], row["product"], row["quantity_delta"],
            row["average_cost"], row["effective_at"], conversion=True,
        )
        for row in conversions(db, account=account, strategy=strategy, environment=environment)
    ]


def adjusted_average(quantity: int, average: float, delta: int) -> float:
    return quantity * average / (quantity + delta)


@dataclass(frozen=True)
class RealizedPnl:
    """The session's realized P&L for one strategy, gross and net of charges."""

    gross_pnl_inr: float
    charges_inr: float
    net_pnl_inr: float
    fill_count: int

    @property
    def loss_inr(self) -> float:
        """The day's realized LOSS as a non-negative magnitude (0 when flat/profit)."""
        return max(0.0, -self.net_pnl_inr)


def session_date(moment: datetime, *, tz: timezone = IST) -> date:
    """The IST calendar day a moment belongs to (the session's own date)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).date()


def realized_pnl_for_session(
    fills: Iterable[FillFact],
    *,
    session_day: date,
    charges_by_order: Optional[Mapping[str, float]] = None,
    tz: timezone = IST,
) -> RealizedPnl:
    """Average-cost realized P&L for ``session_day`` over one strategy's fills.

    Every fill is replayed, but only fills dated inside ``session_day`` contribute
    realized P&L; charges are the sum for orders that had a fill inside the day.
    """
    charges = charges_by_order or {}
    ordered = sorted(
        fills, key=lambda fact: (fact.effective_at, not (fact.quantity_adjustment or fact.conversion), fact.order_id, fact.instrument_token)
    )

    quantities: Dict[Tuple[int, str], int] = {}
    averages: Dict[Tuple[int, str], float] = {}
    gross = 0.0
    fill_count = 0
    charged_orders: Dict[str, float] = {}

    for fact in ordered:
        key = (int(fact.instrument_token), str(fact.product or ""))
        quantity = quantities.get(key, 0)
        average = averages.get(key, 0.0)
        delta = int(fact.signed_quantity)
        price = float(fact.price)
        in_session = session_date(fact.effective_at, tz=tz) == session_day

        if delta == 0:
            continue
        if fact.conversion:
            quantities[key], averages[key] = conversion_cost(quantity, average, fact)
            continue
        if fact.quantity_adjustment:
            if quantity > 0:
                averages[key] = adjusted_average(quantity, average, delta)
                quantities[key] = quantity + delta
            continue
        if in_session:
            fill_count += 1
            charged_orders[fact.order_id] = float(charges.get(fact.order_id) or 0.0)

        opening_or_adding = quantity == 0 or (quantity > 0) == (delta > 0)
        if opening_or_adding:
            new_quantity = quantity + delta
            total_cost = abs(quantity) * average + abs(delta) * price
            averages[key] = total_cost / abs(new_quantity)
            quantities[key] = new_quantity
            continue

        # Reducing, closing, or crossing flat: realize the closed slice at the
        # running average, then carry any remainder at the fill price.
        closed = min(abs(delta), abs(quantity))
        realized = (price - average) * closed * (1.0 if quantity > 0 else -1.0)
        if in_session:
            gross += realized
        new_quantity = quantity + delta
        quantities[key] = new_quantity
        if new_quantity == 0:
            averages[key] = 0.0
        elif (new_quantity > 0) != (quantity > 0):
            # Crossed flat: the remainder is a NEW position at the fill price.
            averages[key] = price

    total_charges = sum(charged_orders.values())
    return RealizedPnl(
        gross_pnl_inr=gross,
        charges_inr=total_charges,
        net_pnl_inr=gross - total_charges,
        fill_count=fill_count,
    )


def _charges_from_json(payload: Any, *, keys: Sequence[str]) -> float:
    """The first parseable charge figure in a stored order payload, else 0."""
    document = payload
    if isinstance(document, (str, bytes, bytearray)):
        try:
            document = json.loads(document)
        except (TypeError, ValueError):
            return 0.0
    if not isinstance(document, Mapping):
        return 0.0
    for key in keys:
        found = _as_float(document.get(key))
        if found is not None:
            return float(found)
    cost_contract = document.get("cost_contract")
    if isinstance(cost_contract, Mapping):
        found = _as_float(cost_contract.get("total_charges"))
        if found is not None:
            return float(found)
    return 0.0


def _live_charge_map(
    session: Any, *, account_id: str, order_ids: Sequence[str]
) -> Dict[str, float]:
    """Order-level live charge estimates for ``order_ids`` (deduplicated per order)."""
    if not order_ids:
        return {}
    rows = session.execute(
        text(
            "SELECT broker_order_id, cost_contract_json "
            "FROM public.live_order_intents "
            "WHERE account_id = :account_id AND broker_order_id IS NOT NULL"
        ),
        {"account_id": account_id},
    ).fetchall()
    wanted = set(order_ids)
    charges: Dict[str, float] = {}
    for row in rows:
        values = _row_mapping(row)
        order_id = str(values.get("broker_order_id") or "").strip()
        if order_id not in wanted:
            continue
        charges[order_id] = max(
            charges.get(order_id, 0.0),
            _charges_from_json(values.get("cost_contract_json"), keys=("total_charges",)),
        )
    return charges


def _paper_charge_map(
    session: Any, *, account_scope: str, order_ids: Sequence[str]
) -> Dict[str, float]:
    """Order-level paper charge estimates for ``order_ids`` (deduplicated per order)."""
    if not order_ids:
        return {}
    rows = session.execute(
        text(
            "SELECT order_id, metadata_json "
            "FROM public.paper_orders "
            "WHERE account_scope = :account_scope"
        ),
        {"account_scope": account_scope},
    ).fetchall()
    wanted = set(order_ids)
    charges: Dict[str, float] = {}
    for row in rows:
        values = _row_mapping(row)
        order_id = str(values.get("order_id") or "").strip()
        if order_id not in wanted:
            continue
        charges[order_id] = max(
            charges.get(order_id, 0.0),
            _charges_from_json(
                values.get("metadata_json"),
                keys=("estimated_charges", "total_charges"),
            ),
        )
    return charges


def _bound_run_ids(
    session: Any, *, account_id: str, strategy_id: str, execution_environment: str
) -> set:
    rows = session.execute(
        select(StrategyRunBinding.strategy_run_id).where(
            StrategyRunBinding.account_id == account_id,
            StrategyRunBinding.strategy_id == strategy_id,
            StrategyRunBinding.execution_environment == execution_environment,
        )
    ).scalars().all()
    return {str(row) for row in rows}


def _live_fills(
    session: Any,
    *,
    account_id: str,
    bound_run_ids: set,
    owned_orders: Mapping[str, str],
    strategy_id: Optional[str] = None,
) -> List[FillFact]:
    own_ids = [order_id for order_id, run_id in owned_orders.items() if run_id in bound_run_ids]
    if not own_ids:
        return conversion_facts(session, account_id, strategy_id, "live") if strategy_id else []
    if session.bind.dialect.name == "postgresql":
        predicate = "otf.order_id = ANY(:owned_order_ids)"
        params: Dict[str, Any] = {"account_id": account_id, "owned_order_ids": list(own_ids)}
        statement = text(
            f"""
            SELECT otf.order_id, otf.trade_id, otf.instrument_token, otf.product,
                   CASE WHEN UPPER(otf.transaction_type) = 'BUY'
                        THEN otf.quantity ELSE -otf.quantity END AS signed_quantity,
                   otf.price, otf.fill_timestamp
            FROM public.order_trade_fills otf
            WHERE otf.account_id = :account_id
              AND {predicate}
            ORDER BY otf.fill_timestamp ASC, otf.trade_id ASC
            """
        )
    else:
        predicate = "otf.order_id IN :owned_order_ids"
        params = {"account_id": account_id}
        statement = text(
            f"""
            SELECT otf.order_id, otf.trade_id, otf.instrument_token, otf.product,
                   CASE WHEN UPPER(otf.transaction_type) = 'BUY'
                        THEN otf.quantity ELSE -otf.quantity END AS signed_quantity,
                   otf.price, otf.fill_timestamp
            FROM public.order_trade_fills otf
            WHERE otf.account_id = :account_id
              AND {predicate}
            ORDER BY otf.fill_timestamp ASC, otf.trade_id ASC
            """
        ).bindparams(bindparam("owned_order_ids", value=list(own_ids), expanding=True))
    rows = session.execute(statement, params).fetchall()
    facts = _fill_facts(rows)
    if strategy_id is not None:
        from backend.strategies.corporate_actions import adjustments

        facts.extend(conversion_facts(session, account_id, strategy_id, "live"))

        for row in adjustments(session, account_id, strategy_id):
            change = row["detail"]
            facts.append(FillFact(str(row["id"]), change["instrument_token"], "CNC", change["quantity_delta"],
                                  0.0, datetime.fromisoformat(change["effective_at"]), quantity_adjustment=True))
    return facts


def _paper_fills(
    session: Any,
    *,
    account_scope: str,
    bound_run_ids: set,
    strategy_id: Optional[str] = None,
) -> List[FillFact]:
    rows = session.execute(
        text(
            """
            SELECT pt.order_id, pt.trade_id, po.instrument_token, po.product,
                   CASE WHEN UPPER(pt.transaction_type) = 'BUY'
                        THEN pt.quantity ELSE -pt.quantity END AS signed_quantity,
                   pt.price, pt.trade_timestamp,
                   COALESCE(po.metadata_json -> 'attribution' ->> 'strategy_run_id',
                            po.metadata_json ->> 'strategy_run_id') AS strategy_run_id
            FROM public.paper_trades pt
            INNER JOIN public.paper_orders po
              ON po.account_scope = pt.account_scope AND po.order_id = pt.order_id
            WHERE pt.account_scope = :account_scope
            ORDER BY pt.trade_timestamp ASC, pt.trade_id ASC
            """
        ),
        {"account_scope": account_scope},
    ).fetchall()

    facts: List[FillFact] = []
    seen: set = set()
    for row in rows:
        values = _row_mapping(row)
        trade_id = str(values.get("trade_id") or "").strip()
        if not trade_id or trade_id in seen:
            continue
        seen.add(trade_id)
        if str(values.get("strategy_run_id") or "").strip() not in bound_run_ids:
            continue
        fact = _fill_fact(values)
        if fact is not None:
            facts.append(fact)
    if strategy_id is not None:
        facts.extend(conversion_facts(session, account_scope, strategy_id, "paper"))
    return facts


def _fill_fact(values: Mapping[str, Any]) -> Optional[FillFact]:
    moment = _as_datetime(values.get("fill_timestamp") or values.get("trade_timestamp"))
    price = _as_float(values.get("price"))
    if moment is None or price is None:
        return None
    return FillFact(
        order_id=str(values.get("order_id") or "").strip(),
        instrument_token=int(values.get("instrument_token") or 0),
        product=str(values.get("product") or ""),
        signed_quantity=int(values.get("signed_quantity") or 0),
        price=float(price),
        effective_at=moment,
    )


def _fill_facts(rows: Sequence[Any]) -> List[FillFact]:
    facts: List[FillFact] = []
    for row in rows:
        fact = _fill_fact(_row_mapping(row))
        if fact is not None:
            facts.append(fact)
    return facts


def strategy_daily_realized_loss_inr(
    *,
    account_id: str,
    strategy_id: str,
    execution_environment: str,
    session_factory: Optional[Callable[[], Any]] = None,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """Today's realized LOSS in INR for one strategy, or ``None`` when unreadable.

    ``None`` is the fail-closed answer: admission refuses an exposure-increasing
    plan rather than treating an unreadable source as a satisfied limit. A strategy
    with no attributed fills answers ``0.0`` (a real, readable "no loss").
    """
    moment = now or _utcnow()
    environment = str(execution_environment or "live").lower()
    store = SqlAttributionStore(session_factory=session_factory)
    session = None
    try:
        session = store.session_factory()
        bound_run_ids = _bound_run_ids(
            session,
            account_id=str(account_id),
            strategy_id=str(strategy_id),
            execution_environment=environment,
        )
        if environment == "live":
            owned_orders, _anomalies = store.resolve_owned_orders(
                account_id=str(account_id), db=session
            )
            facts = _live_fills(
                session,
                account_id=str(account_id),
                bound_run_ids=bound_run_ids,
                owned_orders=owned_orders,
                strategy_id=str(strategy_id),
            )
            charges = _live_charge_map(
                session,
                account_id=str(account_id),
                order_ids=[fact.order_id for fact in facts if not fact.quantity_adjustment and not fact.conversion],
            )
        else:
            facts = _paper_fills(
                session,
                account_scope=str(account_id),
                bound_run_ids=bound_run_ids,
                strategy_id=str(strategy_id),
            )
            charges = _paper_charge_map(
                session,
                account_scope=str(account_id),
                order_ids=[fact.order_id for fact in facts if not fact.conversion],
            )
    except Exception:  # noqa: BLE001 - an unreadable source is unreadable evidence
        logger.warning(
            "strategy daily realized loss could not be read for %s/%s",
            strategy_id,
            environment,
            exc_info=True,
        )
        return None
    finally:
        if session is not None:
            session.close()

    result = realized_pnl_for_session(
        facts, session_day=session_date(moment), charges_by_order=charges
    )
    return result.loss_inr


def account_day_pnl_inr(
    *,
    account_id: str,
    session_factory: Optional[Callable[[], Any]] = None,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """The broker's own day P&L for the account, or ``None`` when unreadable.

    The figure is the sum of the broker's per-position ``m2m`` (Kite's day
    mark-to-market from the last close, realised and unrealised) over the
    reconciled ``account_positions`` book - one row per position. P&L since
    entry (``realised + (last - average) * qty``) is NOT a day figure: a carried
    position's earlier gains would hide today's loss. A book is readable only
    when reconciliation is current for the active IST session, and a row
    without ``m2m`` is not readable evidence.
    """
    from backend.platform.settings import platform_session_factory

    moment = now or _utcnow()
    session = None
    try:
        factory = platform_session_factory(session_factory)
        session = factory()
        rows = session.execute(
            text(
                """
                SELECT instrument_token, product, m2m, last_reconciled_at
                FROM public.account_positions WHERE account_id = :account_id
                """
            ),
            {"account_id": str(account_id)},
        ).fetchall()
    except Exception:  # noqa: BLE001 - an unreadable book is unreadable evidence
        logger.warning("account day P&L could not be read", exc_info=True)
        return None
    finally:
        if session is not None:
            session.close()

    session_start = datetime.combine(session_date(moment), SESSION_OPEN, IST)
    # Sum in decimal before conversion so a multi-position loss at the
    # threshold cannot become a smaller loss through binary rounding.
    total_pnl = Decimal(0)
    for row in rows:
        data = _row_mapping(row)
        stamp = _as_datetime(data.get("last_reconciled_at"))
        if stamp is None or stamp < session_start or stamp > moment or moment - stamp > POSITIONS_FRESHNESS:
            return None
        try:
            day_mtm = Decimal(str(data.get("m2m")))
            if not day_mtm.is_finite():
                return None
            total_pnl += day_mtm
        except DecimalException:
            return None
    return float(total_pnl) if rows and math.isfinite(total_pnl) else None


@dataclass(frozen=True)
class AccountLossPolicy:
    mode: str
    cap: Optional[float]

    def blocking_cap(self) -> Optional[float]:
        if self.mode == "unknown":
            raise SettingsUnavailable("Account loss settings unavailable")
        return self.cap if self.mode == "automatic" else None

    def risk_view(self, pnl: Optional[float]) -> Dict[str, Any]:
        if self.mode == "unknown":
            state = "settings_unavailable"
        elif self.mode == "disabled":
            state = "disabled"
        elif pnl is None:
            state = "pnl_unavailable"
        else:
            state = "breached" if pnl <= -self.cap else "ok"
        effect = "none"
        if state not in ("disabled", "ok"):
            effect = "notify" if self.mode == "alert_only" else "block_increases"
        return {
            "mode": self.mode, "state": state, "effect": effect,
            "pnl_fresh": pnl is not None, "day_pnl_inr": pnl,
            "cap_inr": self.cap, "cap_reached": effect == "block_increases",
        }


def account_loss_policy(session_factory=None) -> AccountLossPolicy:
    try:
        persisted = read_live_settings(session_factory, strict=True)
    except SettingsUnavailable:
        return AccountLossPolicy("unknown", None)
    if persisted is None:
        return AccountLossPolicy("disabled", None)
    return AccountLossPolicy(persisted.account_daily_loss_mode, persisted.account_daily_loss_cap_inr)


def account_daily_loss_cap_inr(
    *, session_factory: Optional[Callable[[], Any]] = None
) -> Optional[float]:
    """Only automatic mode contributes a threshold to the blocking gate."""
    return account_loss_policy(session_factory).blocking_cap()


def admission_daily_loss_evidence(
    *,
    plan: Mapping[str, Any],
    environment: str,
    session_factory: Optional[Callable[[], Any]] = None,
    now: Optional[datetime] = None,
    cap_reader: Optional[Callable[..., Optional[float]]] = None,
    day_pnl_reader: Optional[Callable[..., Optional[float]]] = None,
) -> Dict[str, Any]:
    """The two daily-loss evidence axes for one plan, ready for ``evaluate``.

    The account-wide axes are read only for a LIVE plan and only when a cap is
    actually configured, so an unconfigured cap costs one settings read and no
    positions read at all.
    """
    account_id = str(plan.get("account_id") or "")
    strategy_id = str(plan.get("strategy_id") or "")
    live = str(environment or "live").lower() == "live"
    evidence: Dict[str, Any] = {
        "realized_loss_inr": strategy_daily_realized_loss_inr(
            account_id=account_id,
            strategy_id=strategy_id,
            execution_environment=str(environment),
            session_factory=session_factory,
            now=now,
        ),
        "account_day_pnl_inr": None,
        "account_daily_loss_cap_inr": None,
    }
    if not live:
        return evidence
    try:
        cap = (cap_reader or account_daily_loss_cap_inr)(session_factory=session_factory)
    except SettingsUnavailable:
        evidence["account_loss_settings_unavailable"] = True
        return evidence
    evidence["account_daily_loss_cap_inr"] = cap
    if cap is not None and account_id:
        kwargs = dict(account_id=account_id, session_factory=session_factory)
        evidence["account_day_pnl_inr"] = (
            day_pnl_reader(**kwargs) if day_pnl_reader else account_day_pnl_inr(**kwargs, now=now)
        )
    return evidence


__all__ = [
    "FillFact",
    "IST",
    "RealizedPnl",
    "account_daily_loss_cap_inr",
    "account_day_pnl_inr",
    "admission_daily_loss_evidence",
    "realized_pnl_for_session",
    "session_date",
    "strategy_daily_realized_loss_inr",
]
