"""Kite-side backup alerts for fully filled live option shorts."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import bindparam, text

from backend.app.database import SessionLocal
from backend.options.execution.durable_store import DurableOptionRunStore
from backend.platform.owner_alerts import alert_owner_nowait

logger = logging.getLogger(__name__)
_TICK = Decimal("0.05")
_ROUTES = {
    "backup_stop.alerts": "/alerts",
    "backup_stop.alert": "/alerts/{uuid}",
    "backup_stop.history": "/alerts/{uuid}/history",
}


def backup_stop_enabled() -> bool:
    return os.getenv("OPTION_BACKUP_STOP_ENABLED", "false").strip().lower() in {"1", "true", "yes"}


def _multiple() -> Decimal:
    value = Decimal(os.getenv("OPTION_BACKUP_STOP_MULTIPLE", "3.0"))
    if not value.is_finite() or value <= 1:
        raise ValueError("OPTION_BACKUP_STOP_MULTIPLE must be finite and greater than one")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _kite_for_account(account_id):
    from backend.api.routers.worker_shared import _load_live_kite_for_account

    return _load_live_kite_for_account(account_id)


def _alert(action, run_id, *, symbols=()):
    titles = {
        "create": "Option backup stop could not be placed",
        "cancel": "Option backup stop cancellation could not be confirmed",
        "triggered": "Option backup stop triggered",
    }
    suffix = f" Contracts {', '.join(symbols)}." if symbols else ""
    alert_owner_nowait(key=f"option-backup-stop:{action}:{run_id}", title=titles[action],
                       message=f"Option run {run_id}.{suffix}")


def _not_found(exc):
    return getattr(exc, "code", None) == 404 or getattr(exc, "status_code", None) == 404


class KiteAlerts:
    def __init__(self, kite):
        self.kite = kite
        kite._routes.update(_ROUTES)

    def create(self, stop):
        basket = {
            "name": stop["name"], "type": "alert", "tags": ["kite-algo"],
            "items": [{
                "type": "insert", "tradingsymbol": stop["tradingsymbol"], "exchange": stop["exchange"],
                "weight": 1, "params": {
                    "transaction_type": "BUY", "product": stop["product"], "order_type": "MARKET",
                    "validity": "DAY", "quantity": stop["quantity"], "price": 0,
                    "market_protection": -1, "variety": "regular",
                },
            }],
        }
        return self.kite._request("backup_stop.alerts", "POST", params={
            "name": stop["name"], "type": "ato", "lhs_exchange": stop["exchange"],
            "lhs_tradingsymbol": stop["tradingsymbol"], "lhs_attribute": "LastTradedPrice",
            "operator": ">=", "rhs_type": "constant", "rhs_constant": stop["trigger"],
            "basket": json.dumps(basket),
        })

    def get(self, uuid):
        try:
            alert = self.kite._request("backup_stop.alert", "GET", url_args={"uuid": uuid})
        except Exception as exc:
            if _not_found(exc):
                return None
            raise
        if not isinstance(alert, dict) or not isinstance(alert.get("status"), str):
            raise ValueError("Invalid Kite alert response")
        return alert

    def history(self, uuid):
        try:
            history = self.kite._request("backup_stop.history", "GET", url_args={"uuid": uuid})
        except Exception as exc:
            if _not_found(exc):
                return []
            raise
        if isinstance(history, dict):
            history = history.get("history")
        if not isinstance(history, list):
            raise ValueError("Invalid Kite alert history")
        return history

    def delete(self, uuid):
        # kiteconnect overwrites query_params with params on DELETE.
        try:
            self.kite._request("backup_stop.alerts", "DELETE", params={"uuid": uuid})
        except Exception as exc:
            if not _not_found(exc):
                raise

    def find(self, name):
        rows = self.kite._request("backup_stop.alerts", "GET")
        if not isinstance(rows, list):
            raise ValueError("Invalid Kite alert list")
        return [row for row in rows if row.get("name") == name and row.get("status") != "deleted"]


def _save(db, store, run):
    db.execute(text(f"""
        UPDATE public.option_run_states
        SET metadata = {store._json_value(db, 'metadata')}
        WHERE strategy_run_id = :run_id
    """), {"run_id": run.strategy_run_id, "metadata": json.dumps(run.metadata)})
    db.commit()


def _entry_vwap(run, leg, trades, session_factory):
    """Use exact entry execution prices for cumulative hosted ledger trades."""
    from backend.broker_api.orders.autoslice import autoslice_child_order_ids
    from backend.options.protection.staged_exit import StagedStructureExit

    account_id = run.metadata["account_id"]
    worker_run_id = run.metadata.get("worker_run_id")
    staged = StagedStructureExit(session_factory=session_factory)
    prices = []
    unpriced = {}
    for trade in trades:
        price = trade.get("price") or trade.get("average_price") or trade.get("fill_price")
        if price is not None:
            prices.append((int(trade["quantity"]), Decimal(str(price))))
        else:
            step = (trade["plan_id"], int(trade["step_no"]))
            unpriced[step] = unpriced.get(step, 0) + int(trade["quantity"])

    for (plan_id, step_no), quantity in unpriced.items():
        with session_factory() as db:
            ids = DurableOptionRunStore._normalize_list(db.execute(text("""
                SELECT broker_order_ids FROM public.order_request_steps
                WHERE plan_id = :plan_id AND step_no = :step_no AND account_id = :account_id
            """), {"plan_id": plan_id, "step_no": step_no, "account_id": account_id}).scalar_one_or_none())
        if not ids:
            raise ValueError("Entry submission is missing for the option leg")
        children = autoslice_child_order_ids(
            session_factory, account_id=account_id, run_id=worker_run_id, parent_order_ids=ids,
        )
        fills = staged.order_fills(account_id=account_id, order_ids=list(set(ids) | set(children)))
        leg_fills = [
            (int(fill["quantity"]), Decimal(str(fill["price"])))
            for rows in fills.values() for fill in rows
            if fill["tradingsymbol"] == leg["tradingsymbol"] and fill["transaction_type"] == "SELL"
            and fill["product"] == leg["product"] and fill["instrument_token"] == leg["instrument_token"]
        ]
        if sum(size for size, _price in leg_fills) != quantity:
            raise ValueError("Entry fill quantities do not match the option leg")
        prices.extend(leg_fills)
    if any(size <= 0 or not price.is_finite() or price <= 0 for size, price in prices):
        raise ValueError("Invalid entry fill evidence for the option leg")
    return sum(size * price for size, price in prices) / sum(size for size, _price in prices)


def _prepare_stop(run, leg, quantity, session_factory):
    lot_size = int(leg["lot_size"])
    if lot_size <= 0 or quantity % lot_size or leg["exchange"] not in {"NFO", "BFO"}:
        raise ValueError("Invalid short lot size or exchange")
    entry = [
        trade for trade in run.trades if trade["leg_id"] == leg["leg_id"]
        and trade["transaction_type"] == "SELL" and trade.get("phase", "entry") == "entry"
    ]
    price = _entry_vwap(run, leg, entry, session_factory)
    trigger = (price * _multiple() / _TICK).quantize(Decimal(1), rounding=ROUND_HALF_UP) * _TICK
    name_key = hashlib.sha256(f"{run.strategy_run_id}:{leg['leg_id']}".encode()).hexdigest()[:24]
    return {
        "name": f"KA backup {name_key}", "tradingsymbol": leg["tradingsymbol"],
        "exchange": leg["exchange"], "product": leg["product"], "quantity": quantity,
        "trigger": float(trigger),
    }


def _can_arm(run):
    return (run.metadata.get("execution_environment") == "live" and run.status == "entered"
            and not run.metadata.get("backup_stop_exit_started"))


def place_backup_stops(run, kite=None, *, session_factory=SessionLocal):
    """Arm once after entry. Persist each intended alert before calling Kite."""
    from backend.options.protection.staged_exit import StagedStructureExit

    if not backup_stop_enabled() or not _can_arm(run):
        return
    run_id = run.strategy_run_id
    store = DurableOptionRunStore(session_factory=session_factory)
    failed = False
    try:
        with session_factory() as db:
            current = store.get_run_in_session(db, run_id, for_update=True)
            if not _can_arm(current):
                return
            net = StagedStructureExit.own_open_by_leg(current)
            if not current.legs or any(
                net.get(leg["leg_id"]) != int(leg["quantity"]) * (1 if leg["transaction_type"] == "BUY" else -1)
                for leg in current.legs
            ):
                return
            stops = current.metadata.setdefault("backup_stops", {})
            changed = False
            for leg in current.legs:
                leg_id = leg["leg_id"]
                if leg["transaction_type"] != "SELL" or net[leg_id] >= 0 or leg_id in stops:
                    continue
                try:
                    stops[leg_id] = _prepare_stop(current, leg, -net[leg_id], session_factory)
                    changed = True
                except Exception:
                    logger.exception("Could not prepare option backup stop for %s", run_id)
                    failed = True
            if changed:
                _save(db, store, current)

        for leg_id in stops:
            with session_factory() as db:
                current = store.get_run_in_session(db, run_id, for_update=True)
                if not _can_arm(current):
                    break
                stop = current.metadata["backup_stops"][leg_id]
                if stop.get("uuid") or stop.get("cancelled"):
                    continue
                try:
                    if kite is None:
                        kite = _kite_for_account(current.metadata["account_id"])
                    client = KiteAlerts(kite)
                    existing = client.find(stop["name"])
                    if len(existing) > 1:
                        raise ValueError("Kite returned multiple alerts for this option leg")
                    alert = existing[0] if existing else client.create(stop)
                    if not isinstance(alert, dict) or not isinstance(alert.get("uuid"), str) or not alert["uuid"]:
                        raise ValueError("Kite did not return an alert UUID")
                    stop.update(uuid=alert["uuid"], created_at=_now())
                    _save(db, store, current)
                except Exception:
                    logger.exception("Could not place option backup stop for %s", run_id)
                    failed = True
    except Exception:
        logger.exception("Could not arm option backup stops for %s", run_id)
        failed = True
    if failed:
        _alert("create", run_id)


def _cancel_alert(client, uuid):
    """Inspect trigger evidence while the alert still exists, then verify deletion."""
    triggered = False
    try:
        alert = client.get(uuid)
        if alert is None:
            return True, False
        triggered = bool(alert.get("triggered_at") or alert.get("last_triggered_at")
                         or alert["status"] == "triggered" or client.history(uuid))
    except Exception:
        logger.warning("Could not read option backup-stop trigger evidence", exc_info=True)

    try:
        client.delete(uuid)
    except Exception:
        logger.warning("Could not delete option backup stop", exc_info=True)
    try:
        alert = client.get(uuid)
        if alert is None:
            return True, triggered
        triggered = triggered or bool(alert.get("triggered_at") or alert.get("last_triggered_at")
                                      or alert["status"] == "triggered")
        return alert["status"] == "deleted", triggered
    except Exception:
        logger.warning("Could not confirm option backup stop deletion", exc_info=True)
        return False, triggered


def cancel_backup_stops(run_id, kite=None, *, session_factory=SessionLocal):
    """Best-effort cancellation. A durable exit marker also fences late arming."""
    if not backup_stop_enabled():
        return True
    store = DurableOptionRunStore(session_factory=session_factory)
    gone = True
    triggered = set()
    try:
        with session_factory() as db:
            run = store.get_run_in_session(db, run_id, for_update=True)
            if run.metadata.get("execution_environment") != "live":
                return True
            changed = not run.metadata.get("backup_stop_exit_started")
            run.metadata["backup_stop_exit_started"] = True
            for stop in run.metadata.get("backup_stops", {}).values():
                if stop.get("cancelled"):
                    continue
                try:
                    if kite is None:
                        kite = _kite_for_account(run.metadata["account_id"])
                    client = KiteAlerts(kite)
                    if stop.get("uuid"):
                        uuids = [stop["uuid"]]
                    else:
                        matches = client.find(stop["name"])
                        uuids = [row["uuid"] for row in matches]
                        if len(matches) == 1:
                            stop.update(uuid=uuids[0], created_at=matches[0].get("created_at") or _now())
                            changed = True
                    cancelled = True
                    for uuid in uuids:
                        deleted, fired = _cancel_alert(client, uuid)
                        cancelled &= deleted
                        if fired and not stop.get("triggered"):
                            stop["triggered"] = True
                            triggered.add(stop["tradingsymbol"])
                            changed = True
                    if cancelled:
                        stop["cancelled"] = True
                        changed = True
                    gone &= cancelled
                except Exception:
                    logger.exception("Could not cancel option backup stop for %s", run_id)
                    gone = False
            if changed:
                _save(db, store, run)
    except Exception:
        logger.exception("Could not cancel option backup stops for %s", run_id)
        gone = False
    if triggered:
        _alert("triggered", run_id, symbols=sorted(triggered))
    if not gone:
        _alert("cancel", run_id)
    return gone


def backup_stop_exit_candidates(session_factory, *, account_id=None):
    """Only load IDs matching the pending cleanup predicate or a closing account."""
    from backend.strategies.execution_snapshot import FINISHED_OPTION_RUN_STATES

    with session_factory() as db:
        sqlite = DurableOptionRunStore._dialect_name(db) == "sqlite"
        if sqlite:
            pending = """EXISTS (
                SELECT 1 FROM json_each(metadata -> 'backup_stops') AS stop
                WHERE COALESCE(json_extract(stop.value, '$.cancelled'), 0) = 0
            )"""
        else:
            pending = """EXISTS (
                SELECT 1 FROM jsonb_each(CASE WHEN jsonb_typeof(metadata -> 'backup_stops') = 'object'
                                             THEN metadata -> 'backup_stops' END) AS stop
                WHERE (stop.value ->> 'cancelled') IS DISTINCT FROM 'true'
            )"""
        if account_id is None:
            condition = f"""({pending}) AND (
                status IN :statuses OR CAST(metadata ->> 'backup_stop_exit_started' AS TEXT) IN ('true', '1')
            )"""
            statement = text(f"""
                SELECT strategy_run_id FROM public.option_run_states
                WHERE metadata ->> 'execution_environment' = 'live' AND {condition}
                ORDER BY strategy_run_id
            """).bindparams(bindparam("statuses", expanding=True))
            params = {"statuses": sorted(FINISHED_OPTION_RUN_STATES | {"exiting", "partial_exit"})}
        else:
            statement = text(f"""
                SELECT strategy_run_id FROM public.option_run_states
                WHERE metadata ->> 'execution_environment' = 'live' AND metadata ->> 'account_id' = :account
                  AND (({pending}) OR status IN ('entering', 'entered'))
                ORDER BY strategy_run_id
            """)
            params = {"account": account_id}
        return list(db.execute(statement, params).scalars())
