"""Owner-reviewed splits and bonuses on live delivery books."""

from datetime import datetime, timezone
from fractions import Fraction
import json
import logging
import math
import re

from fastapi import HTTPException
from sqlalchemy import text

from backend.broker_api.core.timestamps import IST, parse_kite_timestamp
from backend.broker_api.orders.writer import OrderNotSent
from backend.platform.owner_alerts import alert_owner_nowait

REASON = "CORPORATE_ACTION_SUSPECTED"
CONFIRMED = "CORPORATE_ACTION_CONFIRMED"
CASH_EXCHANGES = ("NSE", "BSE")
# Two default account-ingest periods. A delayed poll cannot renew old evidence.
HOLDING_CONFIRMATION_MAX_AGE_SECONDS = 120
logger = logging.getLogger(__name__)


def lock_share(db, account, symbol):
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
               {"key": f"cnc:{account}:{symbol}"})


def open_case(db, account, strategy, symbol):
    if db.get_bind().dialect.name != "postgresql":
        return None
    return db.execute(text("""
        SELECT id FROM public.strategy_corporate_action_events
        WHERE account_id = :account AND tradingsymbol = :symbol AND product = 'CNC'
          AND status IN ('detected', 'escalated') AND evidence ->> 'strategy_id' = :strategy
    """), dict(account=account, symbol=symbol, strategy=strategy)).scalar()


def run_strategy(db, account, run_id):
    return db.execute(text("""
        SELECT strategy_id FROM public.strategy_run_bindings
        WHERE account_id = :account AND strategy_run_id = :run_id AND execution_environment = 'live'
    """), dict(account=account, run_id=run_id)).scalar_one_or_none()


def check_send(db, account, strategy, symbol):
    if strategy and open_case(db, account, strategy, symbol):
        raise OrderNotSent(409, REASON)


def _books(db, account, symbol=None):
    return db.execute(text("""
        SELECT p.strategy_id, p.tradingsymbol, p.instrument_token, p.exchange, p.net_quantity, s.name
        FROM public.strategy_position_projection p
        JOIN public.strategies s ON s.id = p.strategy_id AND s.account_scope = p.account_id
        WHERE p.account_id = :account AND p.execution_environment = 'live' AND p.product = 'CNC'
          AND p.exchange IN ('NSE', 'BSE') AND p.net_quantity > 0
          AND (CAST(:symbol AS text) IS NULL OR p.tradingsymbol = :symbol)
        ORDER BY p.strategy_id, p.identity_key
    """), dict(account=account, symbol=symbol)).mappings().all()


def watches_holdings(session_factory, account, symbol=None):
    with session_factory() as db:
        return db.get_bind().dialect.name == "postgresql" and bool(_books(db, account, symbol))


def read_holdings(kite):
    try:
        rows = kite.holdings()
        return rows if isinstance(rows, list) else None
    except Exception:
        logger.warning("Could not read delivery holdings for split and bonus checks", exc_info=True)
        return None


def _holding(row, now):
    try:
        settled, t1 = row["quantity"], row.get("t1_quantity", 0)
        if type(settled) is not int or type(t1) is not int or min(settled, t1) < 0:
            return None
        quantity = settled + t1  # Kite includes pledged units in quantity.
        average = float(row["average_price"])
        isin = str(row.get("isin") or "").strip()
        if (
            quantity <= 0 or not math.isfinite(average) or average <= 0 or not isin
            or row.get("discrepancy") or (row.get("mtf") or {}).get("quantity")
        ):
            return None
        return dict(quantity=quantity, average_price=average, isin=isin,
                    exchange=row["exchange"], observed_at=now.isoformat())
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return None


def _share_holding(holdings, symbol, now):
    matches = [row for row in holdings if isinstance(row, dict)
               and row.get("tradingsymbol") == symbol and row.get("exchange") in CASH_EXCHANGES
               and row.get("product", "CNC") == "CNC"]
    return _holding(matches[0], now) if len(matches) == 1 else None


def _traded_quantity(db, account, symbol, before, trades):
    oldest = datetime.fromisoformat(before["observed_at"]).replace(microsecond=0)
    sizes = dict(db.execute(text("""
        SELECT trade_id, quantity FROM public.broker_trade_facts
        WHERE account_id = :account AND tradingsymbol = :symbol
          AND exchange IN ('NSE', 'BSE') AND product = 'CNC'
          AND (trade_timestamp >= :oldest OR (trade_timestamp IS NULL AND ingested_at >= :oldest))
        UNION
        SELECT trade_id, quantity FROM public.order_trade_fills
        WHERE account_id = :account AND tradingsymbol = :symbol
          AND exchange IN ('NSE', 'BSE') AND product = 'CNC' AND fill_timestamp >= :oldest
    """), dict(account=account, symbol=symbol, oldest=oldest)).all())
    for trade in trades:
        if not isinstance(trade, dict):
            return None
        if (trade.get("tradingsymbol"), trade.get("product")) != (symbol, "CNC") or trade.get("exchange") not in CASH_EXCHANGES:
            continue
        at = parse_kite_timestamp(trade.get("fill_timestamp") or trade.get("exchange_timestamp")
                                  or trade.get("order_timestamp"))
        if at is None or at >= oldest:
            if not trade.get("trade_id") or type(trade.get("quantity")) is not int or trade["quantity"] <= 0:
                return None
            sizes[str(trade["trade_id"])] = trade["quantity"]
    converted = db.scalar(text("""
        SELECT COALESCE(SUM(l.quantity_delta), 0)
        FROM public.strategy_attribution_adjustment_lines l
        JOIN public.strategy_attribution_adjustments a USING (adjustment_id)
        WHERE a.reason_code = 'MIS_TO_CNC_CONVERSION' AND a.evidence ->> 'environment' = 'live'
          AND l.account_id = :account AND l.tradingsymbol = :symbol AND l.product = 'CNC'
          AND l.effective_at >= :oldest
    """), dict(account=account, symbol=symbol, oldest=oldest))
    return sum(sizes.values()) + converted


def _proposal_ratio(before, after):
    old, new = before["quantity"], after["quantity"]
    if new <= old or (before["exchange"] != after["exchange"] and before["isin"] != after["isin"]):
        return None
    ratio = Fraction(new, old).limit_denominator(10)
    if ratio <= 1 or old * ratio.numerator // ratio.denominator != new:
        return None
    if not math.isclose(old * before["average_price"], new * after["average_price"], rel_tol=0.02):
        return None
    return f"{ratio.numerator}:{ratio.denominator}"


def _log(db, event, action, detail, owner=None):
    db.execute(text("""
        INSERT INTO public.strategy_corporate_action_event_log (event_id, event, actor_id, detail)
        VALUES (:id, :action, :owner, CAST(:detail AS jsonb))
    """), dict(id=event, action=action, owner=owner, detail=json.dumps(detail)))


def _invalidate_latest(db, params):
    # Preserve the historical basis for detection but revoke the
    # current observation, including when a share disappeared.
    db.execute(text("""
        UPDATE public.strategy_holding_observations
        SET observed_at = :at, baseline = baseline - 'latest'
        WHERE account_id = :account AND tradingsymbol = :symbol AND observed_at < :at
    """), params)


def observe_holdings(session_factory, account, holdings, trades, now, *, symbol=None):
    """Compare valid holding reads, scoped to shares with a live strategy book."""
    from backend.strategies.conversion import pending

    if not isinstance(holdings, list):
        return
    with session_factory() as db:
        if db.get_bind().dialect.name != "postgresql":
            return
        symbols = {book["tradingsymbol"] for book in _books(db, account, symbol)}
    for share in sorted(symbols):
        after = _share_holding(holdings, share, now)
        alerts = []
        with session_factory.begin() as db:
            lock_share(db, account, share)
            params = dict(account=account, symbol=share, at=now)
            if not after or not isinstance(trades, list) or pending(db, account, symbol=share):
                _invalidate_latest(db, params)
                continue
            previous = db.execute(text("""
                SELECT * FROM public.strategy_holding_observations
                WHERE account_id = :account AND tradingsymbol = :symbol
            """), params).mappings().one_or_none()
            if previous and previous["observed_at"] >= now:
                continue
            baseline = after
            if previous:
                before = {key: value for key, value in previous["baseline"].items() if key != "latest"}
                delta = after["quantity"] - before["quantity"]
                changed = delta or before["average_price"] != after["average_price"]
                traded = _traded_quantity(db, account, share, before, trades) if changed else 0
                if traded is None:
                    _invalidate_latest(db, params)
                    continue
                ratio = _proposal_ratio(before, after) if delta > traded else None
                if ratio:
                    books = _books(db, account, share)
                    attributed = sum(book["net_quantity"] for book in books)
                    for book in {book["strategy_id"]: book for book in books}.values():
                        strategy = book["strategy_id"]
                        if open_case(db, account, strategy, share):
                            # Revisit a further change after the owner has dealt with the first one.
                            baseline = before
                            continue
                        evidence = dict(strategy_id=strategy, before=before, after=after, proposed_ratio=ratio,
                                        attributed_quantity=attributed)
                        event = db.execute(text("""
                            INSERT INTO public.strategy_corporate_action_events
                                (account_id, instrument_token, exchange, tradingsymbol, product, action_kind, evidence)
                            VALUES (:account, :token, :exchange, :symbol, 'CNC', 'unclassified', CAST(:evidence AS jsonb))
                            RETURNING id
                        """), {**params, "token": book["instrument_token"], "exchange": book["exchange"],
                               "evidence": json.dumps(evidence)}).scalar_one()
                        _log(db, event, "detected", evidence)
                        alerts.append((event, book["name"], before["quantity"], after["quantity"]))
                elif not delta and (
                    (not changed and datetime.fromisoformat(before["observed_at"]).astimezone(IST).date()
                     == now.astimezone(IST).date())
                    or (not traded and after["average_price"] < before["average_price"] * 0.98)
                ):
                    # Keep the first daily reading, or the old basis while waiting for a share credit.
                    baseline = before
            db.execute(text("""
                INSERT INTO public.strategy_holding_observations (account_id, tradingsymbol, observed_at, baseline)
                VALUES (:account, :symbol, :at, CAST(:baseline AS jsonb))
                ON CONFLICT (account_id, tradingsymbol) DO UPDATE
                SET observed_at = EXCLUDED.observed_at, baseline = EXCLUDED.baseline
            """), {**params, "baseline": json.dumps({**baseline, "latest": after})})
        for event, name, old, new in alerts:
            alert_owner_nowait(key=f"corporate-action:{event}", title="Possible share split or bonus",
                               message=f"Kite now reports {new} {share} shares, up from {old}, with a lower average price. "
                                       f"{name} will pause orders for {share} until you confirm the change or dismiss it.")


def observe_for_order(session_factory, account, kite, symbol):
    if not watches_holdings(session_factory, account, symbol):
        return
    now = datetime.now(timezone.utc)
    holdings = read_holdings(kite)
    if holdings is None:
        return
    trades = None
    if _share_holding(holdings, symbol, now):
        try:
            trades = kite.trades()
        except Exception:
            logger.warning("Could not verify Kite trades for the holding check", exc_info=True)
    observe_holdings(session_factory, account, holdings, trades, now, symbol=symbol)


def _view(row):
    return {
        "id": str(row["id"]), "strategy_id": row["evidence"]["strategy_id"],
        "exchange": row["exchange"], "tradingsymbol": row["tradingsymbol"],
        "status": row["resolution"].get("outcome", "suspected"), "detected_at": row["detected_at"],
        "before": row["evidence"]["before"], "after": row["evidence"]["after"],
        "proposed_ratio": row["evidence"]["proposed_ratio"], **row["resolution"],
    }


_CASES = """
    SELECT e.*, COALESCE(l.detail, '{}'::jsonb) AS resolution FROM public.strategy_corporate_action_events e
    JOIN public.strategies s ON s.id = e.evidence ->> 'strategy_id' AND s.account_scope = e.account_id
    LEFT JOIN public.strategy_corporate_action_event_log l ON l.event_id = e.id AND l.event = 'resolved'
    WHERE s.owner_id = :owner
"""


def list_open(session_factory, owner):
    with session_factory() as db:
        rows = db.execute(text(_CASES + " AND e.status IN ('detected', 'escalated') ORDER BY e.detected_at"),
                          {"owner": owner}).mappings()
        return [_view(row) for row in rows]


def resolve(session_factory, owner, case_id, ratio=None):
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService

    if ratio is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,9}:[1-9][0-9]{0,9}", ratio):
            raise HTTPException(422, "Enter the ratio as new:old, such as 10:1 or 2:1.")
        ratio = Fraction(*map(int, ratio.split(":")))
        if ratio <= 1:
            raise HTTPException(422, "The new share count must be larger than the old count.")
    ratio_text = f"{ratio.numerator}:{ratio.denominator}" if ratio else None
    action = "confirmed" if ratio else "dismissed"
    store = SqlAttributionStore(session_factory)
    service = StrategyAttributionService(store)
    with session_factory() as db:
        query = text(_CASES + " AND e.id = :id")
        params = dict(owner=owner, id=case_id)
        row = db.execute(query, params).mappings().one_or_none()
        if row is None:
            raise HTTPException(404, "Share split or bonus case not found.")
        account, symbol, evidence = row["account_id"], row["tradingsymbol"], row["evidence"]
        strategy = evidence["strategy_id"]
        lock_share(db, account, symbol)
        row = db.execute(query, params).mappings().one()
        if row["status"] == "resolved":
            if (row["resolution"].get("outcome"), row["resolution"].get("ratio")) == (action, ratio_text):
                return _view(row)
            raise HTTPException(409, "This case was already resolved.")
        detail = {"outcome": action}
        if ratio:
            detail.update(_confirm(db, store, service, row, ratio, ratio_text, owner))
        _log(db, case_id, "resolved", detail, owner)
        db.execute(text("""
            UPDATE public.strategy_corporate_action_events
            SET status = 'resolved', resolved_at = clock_timestamp(),
                resolved_adjustment_id = CASE WHEN :adjusted THEN id END
            WHERE id = :id
        """), dict(id=case_id, adjusted=bool(detail.get("quantity_delta"))))
        if ratio:
            fold, _ = service._snapshot_pipeline(account, strategy, "live")
            store.recompute_publish(account_id=account, strategy_id=strategy, execution_environment="live",
                                    resolve_and_fold=fold, db=db)
        else:
            db.commit()
        return _view({**row, "resolution": detail})


def _confirm(db, store, service, row, ratio, ratio_text, owner):
    from backend.broker_api.orders.admission import lock_fill_evidence, strategy_cnc_order_open
    from backend.strategies.conversion import pending
    from backend.strategies.attribution import PositionKey, TradeFact
    from backend.strategies.attribution_models import StrategyAttributionAdjustment, StrategyAttributionAdjustmentLine

    evidence = row["evidence"]
    account, strategy, symbol = row["account_id"], evidence["strategy_id"], row["tradingsymbol"]
    if evidence["before"]["quantity"] * ratio.numerator // ratio.denominator != evidence["after"]["quantity"]:
        raise HTTPException(409, "The ratio does not account for the shares observed in Kite.")
    if pending(db, account, symbol=symbol):
        raise HTTPException(409, "Wait for the MIS to CNC conversion to settle.")
    store._lock_projection(db, account, strategy, "live")
    lock_fill_evidence(db, account)
    if strategy_cnc_order_open(db, dict(account_id=account, tradingsymbol=symbol), strategy):
        raise HTTPException(409, "Wait for the strategy's open order for this share to settle.")

    # Detection can deliberately retain an older cost basis while another
    # share credit is pending. Confirmation must use the latest observation.
    observation = db.execute(text("""
        SELECT baseline, observed_at FROM public.strategy_holding_observations
        WHERE account_id = :account AND tradingsymbol = :symbol
    """), dict(account=account, symbol=symbol)).mappings().one_or_none()
    latest = observation and observation["baseline"].get("latest")
    if not latest or any(latest[key] != evidence["after"][key] for key in ("quantity", "isin", "average_price")):
        raise HTTPException(409, "The latest holding does not confirm this change. Review the current shares in Kite.")

    observed_at = observation["observed_at"]
    age = (datetime.now(timezone.utc) - observed_at).total_seconds()
    if not 0 <= age <= HOLDING_CONFIRMATION_MAX_AGE_SECONDS:
        raise HTTPException(409, "Wait for a fresh holding observation before confirming this change.")

    runs = store.bound_run_ids(account_id=account, strategy_id=strategy, execution_environment="live", db=db)
    orders, _ = store.resolve_owned_orders(account_id=account, db=db)
    bound_orders = [order for order, run in orders.items() if run in runs]
    if db.execute(text("""
        SELECT 1 FROM public.order_state_projection
        WHERE account_id = :account AND order_id = ANY(:orders) AND tradingsymbol = :symbol
          AND product = 'CNC' AND exchange IN ('NSE', 'BSE') AND NOT terminal LIMIT 1
    """), dict(account=account, orders=bound_orders, symbol=symbol)).first():
        raise HTTPException(409, "Wait for the strategy's open order for this share to settle.")

    fold, _ = service._snapshot_pipeline(account, strategy, "live")
    book, _ = fold(db, runs)
    matching = [p for p in book if p["tradingsymbol"] == symbol and p["product"] == "CNC"
                and p["exchange"] in CASH_EXCHANGES]
    if len(matching) != 1 or matching[0]["identity_kind"] != "canonical" or matching[0]["net_quantity"] <= 0:
        raise HTTPException(409, "The strategy's share holding could not be identified safely.")
    position = matching[0]
    token = position["instrument_token"]
    before = datetime.fromisoformat(evidence["before"]["observed_at"]).replace(microsecond=0)
    fills = store.iter_live_trade_facts(account_id=account, owned_orders=orders, bound_run_ids=runs, db=db)
    fills = [f for f in fills if f.tradingsymbol == symbol and f.product == "CNC" and f.exchange in CASH_EXCHANGES]
    if any(f.effective_at >= before or f.instrument_token != token for f in fills):
        raise HTTPException(409, "The strategy traded this share during the change or used more than one listing.")
    if db.execute(text("""
        SELECT 1 FROM public.strategy_attribution_adjustment_lines al
        JOIN public.strategy_attribution_adjustments a USING (adjustment_id)
        WHERE al.account_id = :account AND al.strategy_id = :strategy AND al.tradingsymbol = :symbol
          AND al.product = 'CNC' AND a.reason_code NOT IN (:confirmed, 'MIS_TO_CNC_CONVERSION') LIMIT 1
    """), dict(account=account, strategy=strategy, symbol=symbol, confirmed=CONFIRMED)).first():
        raise HTTPException(409, "This holding has earlier ownership corrections and needs review.")

    old = position["net_quantity"]
    if max(old, evidence["attributed_quantity"]) > evidence["before"]["quantity"]:
        raise HTTPException(409, "The strategy books exceed the shares Kite reported before the change.")
    new, remainder = divmod(old * ratio.numerator, ratio.denominator)
    if new > 2147483647:
        raise HTTPException(409, "The adjusted quantity exceeds the book's supported range.")
    # No strategy trades can fall between the readings and confirmation. Use the
    # observed change for replay, including orders filled in the confirmation second.
    at = datetime.fromisoformat(evidence["after"]["observed_at"]).replace(microsecond=0)
    delta = new - old
    if delta:
        # Use the existing adjustment ledger so the book and settlement replay it after a downgrade too.
        adjustment_id = str(row["id"])
        exchange = position["exchange"]
        fact = TradeFact(adjustment_id, adjustment_id, "live", token, exchange, symbol, "CNC", delta, at)
        if store.resolve_fact_identity(fact, db=db) != PositionKey("live", "canonical", position["identity_key"], "CNC"):
            raise HTTPException(409, "The share's instrument mapping changed. The adjustment needs review.")
        db.add(StrategyAttributionAdjustment(
            adjustment_id=adjustment_id, account_id=account, adjustment_kind="owner_reclassification",
            reason_code=CONFIRMED, created_by=owner, evidence={"corporate_action_id": adjustment_id},
        ))
        db.flush()
        db.add(StrategyAttributionAdjustmentLine(
            adjustment_id=adjustment_id, line_no=1, strategy_id=strategy, owner_id=owner, account_id=account,
            instrument_token=token, exchange=exchange, tradingsymbol=symbol, product="CNC",
            quantity_delta=delta, effective_at=at,
        ))
        db.flush()
    return dict(ratio=ratio_text, old_quantity=old, new_quantity=new, quantity_delta=new - old,
                discarded_fraction=f"{remainder}/{ratio.denominator}" if remainder else None,
                effective_at=at.isoformat(), instrument_token=token)


def adjustments(db, account=None, strategy=None):
    """Read confirmed changes from the immutable decision log, in replay order."""
    if db.get_bind().dialect.name != "postgresql":
        return []
    return db.execute(text("""
        SELECT e.account_id, e.evidence ->> 'strategy_id' AS strategy_id, e.tradingsymbol, l.detail, l.id
        FROM public.strategy_corporate_action_event_log l
        JOIN public.strategy_corporate_action_events e ON e.id = l.event_id
        WHERE l.event = 'resolved' AND l.detail ->> 'outcome' = 'confirmed'
          AND (CAST(:account AS text) IS NULL OR e.account_id = :account)
          AND (CAST(:strategy AS text) IS NULL OR e.evidence ->> 'strategy_id' = :strategy)
        ORDER BY l.created_at, l.id
    """), dict(account=account, strategy=strategy)).mappings().all()
