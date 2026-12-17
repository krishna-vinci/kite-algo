"""Offline index-stop previews and reconciliation of legacy Kite option alerts."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone

from sqlalchemy import inspect, text

from backend.app.database import SessionLocal
from backend.options.execution.durable_store import DurableOptionRunStore
from backend.platform.owner_alerts import alert_owner_nowait

logger = logging.getLogger(__name__)
_ROUTES = {
    "backup_stop.alerts": "/alerts",
    "backup_stop.alert": "/alerts/{uuid}",
    "backup_stop.history": "/alerts/{uuid}/history",
}


def backup_stop_enabled() -> bool:
    return os.getenv("OPTION_BACKUP_STOP_ENABLED", "false").strip().lower() in {"1", "true", "yes"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _kite_for_account(account_id):
    from backend.api.routers.worker_shared import _load_live_kite_for_account

    return _load_live_kite_for_account(account_id)


def _alert(action, run_id, *, symbols=()):
    titles = {
        "create": "Server-only option protection, Kite backup unavailable",
        "cancel": "Option backup stop cancellation could not be confirmed",
        "triggered": "Option backup stop triggered",
    }
    suffix = f" Contracts {', '.join(symbols)}." if symbols else ""
    alert_owner_nowait(key=f"option-backup-stop:{action}:{run_id}", title=titles[action],
                       message=f"Option run {run_id}.{suffix} Check Kite alerts, orders, fills and positions.")


def _not_found(exc):
    return getattr(exc, "code", None) == 404 or getattr(exc, "status_code", None) == 404


class KiteAlerts:
    def __init__(self, kite):
        self.kite = kite
        kite._routes.update(_ROUTES)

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
        history = self.kite._request("backup_stop.history", "GET", url_args={"uuid": uuid})
        if isinstance(history, dict):
            history = history.get("history")
        if not isinstance(history, list):
            raise ValueError("Invalid Kite alert history")
        return history

    def delete(self, uuid):
        # kiteconnect overwrites query_params with params on DELETE.
        self.kite._request("backup_stop.alerts", "DELETE", params={"uuid": uuid})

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


def index_backup_intent(run):
    """Offline preview only. No broker create path until trigger attribution is proven."""
    from backend.broker_api.instruments.instruments_repository import _UNDERLYING_CONFIG
    from backend.options.protection.runtime import normalize_protection_config, option_run_generation
    from backend.options.protection.staged_exit import StagedStructureExit

    if (run.metadata.get("execution_environment") != "live" or run.status != "entered"
            or run.metadata.get("backup_stop_exit_started") or run.metadata.get("backup_stops")
            or not run.metadata.get("account_id") or not (run.protection or {}).get("structure_digest")
            or not run.legs or len(run.legs) == 2 or run.pending_legs or run.failed_legs
            or any(t.get("phase", "entry") != "entry" for t in run.trades)):
        return None
    underlying = run.protection.get("underlying")
    config = _UNDERLYING_CONFIG.get(underlying)
    if not config:
        return None
    exchange, index_exchange, index = config
    rules = normalize_protection_config(run.protection)["rules"]
    if len(rules) != 1:
        return None
    rule = rules[0]
    if rule["metric"] != "index_ltp" or rule["role"] != "hard_stop" or rule["threshold"] <= 0:
        return None
    net = StagedStructureExit.own_open_by_leg(run)
    if (len(net) != len(run.legs) or set(run.completed_legs) != set(net)
            or len(run.completed_legs) != len(run.legs)):
        return None
    seen = set()
    tokens = set()
    items = []
    for leg in run.legs:
        side, kind, symbol = leg["transaction_type"], leg.get("option_type"), leg["tradingsymbol"]
        qty = leg["quantity"]
        if (kind not in {"CE", "PE"} or side not in {"BUY", "SELL"}
                or leg["exchange"] != exchange or not symbol.startswith(underlying) or not symbol.endswith(kind)
                or leg["product"] not in {"NRML", "MIS"} or type(leg.get("instrument_token")) is not int
                or leg["instrument_token"] <= 0 or leg["instrument_token"] in tokens
                or type(qty) is not int or type(leg.get("lot_size")) is not int
                or symbol in seen or qty <= 0 or leg["lot_size"] <= 0 or qty % leg["lot_size"]
                or net.get(leg["leg_id"]) != (qty if side == "BUY" else -qty)):
            return None
        seen.add(symbol)
        tokens.add(leg["instrument_token"])
        bullish = (side == "SELL") == (kind == "PE")
        if rule["operator"] != ("lte" if bullish else "gte"):
            return None
        if side == "SELL":
            items.append({"exchange": exchange, "tradingsymbol": symbol, "type": "insert", "weight": 1,
                          "params": {"transaction_type": "BUY", "product": leg["product"], "quantity": qty,
                                     "order_type": "MARKET", "market_protection": -1, "validity": "DAY",
                                     "price": 0, "variety": "regular"}})
    if not items or len(items) > 20:
        return None
    generation = option_run_generation(run)
    identity = [run.strategy_run_id, generation, run.protection["structure_digest"], rule, items]
    name = "KA backup " + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    return {"name": name, "generation": generation, "lhs_exchange": index_exchange,
            "lhs_tradingsymbol": index, "lhs_attribute": "LastTradedPrice",
            "operator": "<=" if rule["operator"] == "lte" else ">=", "rhs_constant": rule["threshold"],
            "basket": {"name": name, "type": "alert", "items": items}}


def place_backup_stops(run, kite=None, *, session_factory=SessionLocal):
    """The feature flag permits notification only, never an order-capable alert."""
    if not backup_stop_enabled():
        return
    try:
        current = DurableOptionRunStore(session_factory=session_factory).get_run(run.strategy_run_id)
        if index_backup_intent(current):
            _alert("create", run.strategy_run_id)
    except Exception:
        logger.warning("Could not preview option backup for %s", run.strategy_run_id)
        _alert("create", run.strategy_run_id)


def backup_pending(run):
    stops = run.metadata.get("backup_stops", {})
    return not isinstance(stops, dict) or any(
        not isinstance(stop, dict) or not stop.get("verified_retired_at") or stop.get("triggered")
        for stop in stops.values()
    )


def _triggered(alert):
    return bool(alert and (alert.get("triggered_at") or alert.get("last_triggered_at")
                           or alert["status"] == "triggered"))


def _broker_clear(kite, stop):
    """Cannot attribute a trigger by symbol. Any possible matching BUY is a veto."""
    from backend.execution.reduction.positions import _parse_payload

    orders, trades = kite.orders(), kite.trades()
    positions = _parse_payload(kite.positions())
    symbol = stop["tradingsymbol"]
    for rows in (orders, trades):
        if not isinstance(rows, list):
            raise ValueError("Invalid Kite activity")
        for row in rows:
            if row["tradingsymbol"] == symbol and row.get("transaction_type") != "SELL":
                return False
    return all(row.quantity <= 0 and not row.day_buy_quantity for row in positions.values()
               if row.tradingsymbol == symbol)


def _inspect(client, stop):
    if not stop.get("uuid"):
        matches = client.find(stop["name"])
        if len(matches) != 1 or not matches[0].get("uuid"):
            raise ValueError("Cannot uniquely resolve legacy backup alert")
        stop.update(uuid=matches[0]["uuid"], created_at=matches[0].get("created_at") or _now())
    uuid = stop["uuid"]
    alert = client.get(uuid)
    if alert and (alert.get("uuid") != uuid or (stop.get("name") and alert.get("name") != stop["name"])):
        raise ValueError("Unexpected Kite alert identity")
    if _triggered(alert) or client.history(uuid):
        stop["triggered"] = True
    return alert


def _check_stop(client, stop, disarm):
    """True means either verified retirement, or healthy inventory on a monitor pass."""
    if stop.get("triggered"):
        return False
    alert = _inspect(client, stop)
    if stop.get("triggered"):
        return False
    if not (stop.get("deletion_checked_at") and (not alert or alert["status"] == "deleted")):
        if not alert or alert["status"] not in {"enabled", "disabled"}:
            return False
        if not disarm:
            return alert["status"] == "enabled"
        client.delete(stop["uuid"])
        after = _inspect(client, stop)
        if stop.get("triggered") or (after and after["status"] != "deleted"):
            return False
        stop.update(cancelled=True, deletion_checked_at=_now())
    if not _broker_clear(client.kite, stop):
        stop.setdefault("ambiguous_activity_at", _now())
        return False
    # A later empty daily order book cannot account for an earlier possible BUY.
    if stop.get("ambiguous_activity_at"):
        return False
    stop["verified_retired_at"] = _now()
    return True


def cancel_backup_stops(run_id, kite=None, *, session_factory=SessionLocal, monitor_only=False):
    """Reconcile legacy inventory irrespective of permission to arm new backups."""
    from backend.strategies.execution_snapshot import FINISHED_OPTION_RUN_STATES

    store = DurableOptionRunStore(session_factory=session_factory)
    affected = set()
    triggered = set()
    try:
        with session_factory() as db:
            run = store.get_run_in_session(db, run_id, for_update=True)
            if run.metadata.get("execution_environment") != "live" or not backup_pending(run):
                return True
            if not isinstance(run.metadata["backup_stops"], dict):
                raise ValueError("Invalid backup inventory")
            disarm = (not monitor_only or run.metadata.get("backup_stop_exit_started")
                      or run.status in FINISHED_OPTION_RUN_STATES | {"exiting", "partial_exit"})
            if disarm and not run.metadata.get("backup_stop_exit_started"):
                run.metadata["backup_stop_exit_started"] = True
                _save(db, store, run)
                run = store.get_run_in_session(db, run_id, for_update=True)
            client = KiteAlerts(kite if kite is not None else _kite_for_account(run.metadata["account_id"]))
            original = json.dumps(run.metadata)
            for leg_id in run.metadata["backup_stops"]:
                stop = run.metadata["backup_stops"][leg_id]
                if stop.get("verified_retired_at") and not stop.get("triggered"):
                    continue
                symbol = stop["tradingsymbol"]
                label = f"{symbol} x{stop.get('quantity', '?')} ({leg_id})"
                affected.add(label)
                try:
                    if _check_stop(client, stop, disarm):
                        affected.remove(label)
                    if stop.get("triggered"):
                        triggered.add(label)
                        disarm = True
                        run.metadata["backup_stop_exit_started"] = True
                        # Persist the exit obligation before any further broker operation.
                        if json.dumps(run.metadata) != original:
                            _save(db, store, run)
                            run = store.get_run_in_session(db, run_id, for_update=True)
                            original = json.dumps(run.metadata)
                        _broker_clear(client.kite, stop)
                except Exception:
                    logger.warning("Unresolved option backup for %s", run_id)
            if json.dumps(run.metadata) != original:
                _save(db, store, run)
            return not affected
    except Exception:
        logger.warning("Could not inspect option backup stops for %s", run_id)
        affected.add("inventory unavailable")
        return False
    finally:
        if triggered:
            _alert("triggered", run_id, symbols=sorted(triggered))
        elif affected:
            _alert("cancel", run_id, symbols=sorted(affected))


def backup_stop_exit_candidates(session_factory, *, account_id=None):
    """Scan only runs with outstanding inventory, including pre-migration flags."""
    with session_factory() as db:
        pending = _pending_sql(db)
        account = "AND metadata ->> 'account_id' = :account" if account_id is not None else ""
        return list(db.execute(text(f"""
            SELECT strategy_run_id FROM public.option_run_states
            WHERE metadata ->> 'execution_environment' = 'live' AND ({pending}) {account}
            ORDER BY strategy_run_id
        """), {"account": account_id}).scalars())


def _pending_sql(db):
    if DurableOptionRunStore._dialect_name(db) == "sqlite":
        return """json_type(metadata, '$.backup_stops') <> 'object' OR EXISTS (
            SELECT 1 FROM json_each(metadata -> 'backup_stops') AS stop
            WHERE COALESCE(json_extract(stop.value, '$.verified_retired_at'), '') = ''
               OR json_extract(stop.value, '$.triggered') = 1
        )"""
    else:
        return """jsonb_typeof(metadata -> 'backup_stops') <> 'object' OR EXISTS (
            SELECT 1 FROM jsonb_each(CASE WHEN jsonb_typeof(metadata -> 'backup_stops') = 'object'
                                         THEN metadata -> 'backup_stops' END) AS stop
            WHERE COALESCE(stop.value ->> 'verified_retired_at', '') = ''
               OR stop.value ->> 'triggered' = 'true'
        )"""


def backup_increase_blocker(session, *, strategy_id, account_id):
    """Legacy protection cannot be resized while its liability is outstanding."""
    if DurableOptionRunStore._dialect_name(session) == "sqlite":
        inspector = inspect(session.connection())
        if "public" not in inspector.get_schema_names() or not inspector.has_table("option_run_states", schema="public"):
            return None
    run_id = session.execute(text(f"""
        SELECT strategy_run_id FROM public.option_run_states
        WHERE metadata ->> 'execution_environment' = 'live' AND ({_pending_sql(session)})
          AND metadata ->> 'account_id' = :account AND metadata ->> 'strategy_id' = :strategy
        LIMIT 1
    """), {"account": account_id, "strategy": strategy_id}).scalar_one_or_none()
    if run_id:
        return {"reason": "OPTION_BACKUP_STOP_UNRESOLVED", "option_run_id": run_id}
    return None
