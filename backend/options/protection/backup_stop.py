"""Durable index-stop lifecycle and reconciliation of legacy Kite alerts."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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
    # Kite does not document an exhaustive alert-to-order mapping. Raw Kite
    # stays server-only, even with the feature flag set. Qualification must
    # provide a tested mapping and support complete basket read-back.
    verified_child_ids = None

    def create(self, intent):
        if self.verified_child_ids is None:
            raise ValueError("Broker backup is unqualified")
        params = {k: v for k, v in intent.items() if k not in ("generation", "basket")}
        params.update(type="ato", rhs_type="constant", basket=json.dumps(intent["basket"]))
        return self.kite._request("backup_stop.alerts", "POST", params=params)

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
    """Preview a fixed directional stop against the complete entered generation."""
    from backend.broker_api.instruments.instruments_repository import _UNDERLYING_CONFIG
    from backend.options.protection.runtime import normalize_protection_config, option_run_generation
    from backend.options.protection.staged_exit import StagedStructureExit

    if (run.metadata.get("execution_environment") != "live" or run.status != "entered"
            or run.metadata.get("backup_stop_exit_started") or run.metadata.get("backup_stops")
            or run.metadata.get("owner_exit_action") or run.metadata.get("structure_generation_history")
            or (run.metadata.get("manual_intervention") or {}).get("incident")
            or StagedStructureExit.stage_records(run)
            or not run.metadata.get("account_id") or not (run.protection or {}).get("structure_digest")
            or not run.legs or len(run.legs) == 2 or run.pending_legs or run.failed_legs
            or any(t.get("phase", "entry") != "entry" for t in run.trades)):
        return None
    underlying = run.protection.get("underlying")
    config = _UNDERLYING_CONFIG.get(underlying)
    if not config:
        return None
    exchange, _, index = config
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
                or not symbol[len(underlying):len(underlying) + 1].isdigit()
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
    return {"name": name, "generation": generation, "lhs_exchange": "INDICES",
            "lhs_tradingsymbol": index, "lhs_attribute": "LastTradedPrice",
            "operator": "<=" if rule["operator"] == "lte" else ">=", "rhs_constant": rule["threshold"],
            "basket": {"name": name, "type": "alert", "items": items}}


def _still_authorized(run, stop):
    unarmed = replace(run, metadata={**run.metadata, "backup_stops": {}})
    return run.legs == stop["legs"] and index_backup_intent(unarmed) == stop["intent"]


def place_backup_stops(run, kite=None, *, session_factory=SessionLocal):
    """Commit the intent before a single create. Recovery can only discover it."""
    from backend.options.protection import backup_basket

    if not backup_stop_enabled():
        return
    store = DurableOptionRunStore(session_factory=session_factory)
    run_id = run.strategy_run_id
    try:
        with session_factory() as db:
            current = store.get_run_in_session(db, run_id, for_update=True)
            intent = index_backup_intent(current)
            if not intent:
                return
            if KiteAlerts.verified_child_ids is None:
                _alert("create", run_id)
                return
            client = KiteAlerts(kite if kite is not None else _kite_for_account(current.metadata["account_id"]))
            stop = dict(intent=intent, name=intent["name"], legs=current.legs, state="creating",
                        account_id=current.metadata["account_id"], requested_at=_now(),
                        structure_digest=current.protection["structure_digest"])
            stop["owner_run_id"] = backup_basket.preflight(db, current, client, _now())
            current.metadata["backup_stops"] = {"structure": stop}
            _save(db, store, current)
            current = store.get_run_in_session(db, run_id, for_update=True)
            if current.metadata.get("backup_stops") != {"structure": stop}:
                return
            # Revalidate after releasing the intent transaction. An exit that
            # raced the commit can no longer authorize an overlapping create.
            stop = current.metadata["backup_stops"]["structure"]
            try:
                with db.begin_nested():
                    if (not backup_stop_enabled() or not _still_authorized(current, stop)
                            or backup_basket.preflight(db, current, client, _now()) != stop["owner_run_id"]):
                        raise ValueError("Option structure changed before create")
            except Exception:
                # The run lock is still held and the POST has not begun.
                stop.update(state="not_sent", verified_retired_at=_now())
                _save(db, store, current)
                raise
            stop["uuid"] = client.create(intent)["uuid"]
            stop["state"] = "checking"
            _save(db, store, current)
        cancel_backup_stops(run_id, kite, session_factory=session_factory, monitor_only=True)
    except Exception:
        logger.warning("Option backup unconfirmed for %s", run_id)
        _alert("create", run_id)


def backup_pending(run):
    stops = run.metadata.get("backup_stops", {})
    return not isinstance(stops, dict) or any(
        not isinstance(stop, dict) or not stop.get("verified_retired_at") or stop.get("triggered")
        for stop in stops.values()
    )


def _triggered(alert):
    return bool(alert and (alert.get("triggered_at") or alert.get("last_triggered_at")
                           or alert.get("alert_count") or alert["status"] == "triggered"))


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
            raise ValueError("Cannot uniquely resolve backup alert")
        stop.update(uuid=matches[0]["uuid"], created_at=matches[0].get("created_at") or _now())
    uuid = stop["uuid"]
    alert = client.get(uuid)
    if alert and (alert.get("uuid") != uuid or (stop.get("name") and alert.get("name") != stop["name"])):
        raise ValueError("Unexpected Kite alert identity")
    if _triggered(alert) or client.history(uuid):
        stop["triggered"] = True
    return alert


def _same_session(stamp):
    ist = ZoneInfo("Asia/Kolkata")
    value = datetime.fromisoformat(stamp)
    return bool(value.tzinfo and value.astimezone(ist).date() == datetime.fromisoformat(_now()).astimezone(ist).date())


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
        before_delete = _now()
        client.delete(stop["uuid"])
        after = _inspect(client, stop)
        if stop.get("triggered") or (after and after["status"] != "deleted"):
            return False
        stop.update(cancelled=True, deletion_checked_at=before_delete)
    if not _same_session(stop["deletion_checked_at"]) or not _broker_clear(client.kite, stop):
        stop.setdefault("ambiguous_activity_at", _now())
        return False
    # A later empty daily order book cannot account for an earlier possible BUY.
    if stop.get("ambiguous_activity_at") or not _same_session(stop["deletion_checked_at"]):
        return False
    stop["verified_retired_at"] = _now()
    return True


def _basket_check(db, store, run, client, disarm):
    """Retirement and fill attribution commit together under the run lock."""
    from backend.options.protection import backup_basket

    stop = run.metadata["backup_stops"]["structure"]
    alert = _inspect(client, stop)
    if alert and alert["status"] != "deleted":
        backup_basket.readback(alert, stop)
        if not disarm and not stop.get("triggered") and alert["status"] == "enabled":
            if not _still_authorized(run, stop):
                raise ValueError("Backup no longer matches the structure")
            if len(client.find(stop["name"])) != 1:
                raise ValueError("Duplicate option alert")
            stop.update(state="armed", verified_at=_now())
            _save(db, store, run)
            return True
        if not stop.get("triggered"):
            if alert["status"] not in {"enabled", "disabled"}:
                return False
            if len(client.find(stop["name"])) != 1:
                raise ValueError("Duplicate option alert")
            before_delete = _now()
            client.delete(stop["uuid"])
            stop["deletion_checked_at"] = before_delete
            alert = _inspect(client, stop)
    if stop.get("triggered") and not stop.get("triggered_at"):
        run.metadata["backup_stop_exit_started"] = True
        stop.update(triggered_at=_now(), state="triggered")
        _save(db, store, run)
        run = store.get_run_in_session(db, run.strategy_run_id, for_update=True)
        stop = run.metadata["backup_stops"]["structure"]
        if stop.get("verified_retired_at"):
            return True
        alert = _inspect(client, stop)
    if stop.get("triggered") and alert and alert["status"] == "enabled":
        # A trigger need not disable the alert. Disarm the exact owned
        # basket before waiting on its children, even on monitor passes.
        backup_basket.readback(alert, stop)
        if [item["uuid"] for item in client.find(stop["name"])] != [stop["uuid"]]:
            return False
        client.delete(stop["uuid"])
        alert = _inspect(client, stop)
    if alert and alert["status"] not in {"deleted", "disabled"}:
        return False
    expected = [stop["uuid"]] if alert and alert["status"] == "disabled" else []
    if [item["uuid"] for item in client.find(stop["name"])] != expected:
        return False
    if not stop.get("triggered") and not (stop.get("deletion_checked_at")
                                          and _same_session(stop["deletion_checked_at"])):
        return False
    history = client.history(stop["uuid"])
    if history and not stop.get("triggered"):
        stop["triggered"] = True
        run.metadata["backup_stop_exit_started"] = True
        _save(db, store, run)
        return False
    if not backup_basket.reconcile(db, run, client, stop, history):
        stop.update(state="working", verified_at=_now())
        _save(db, store, run)
        return False
    if not stop.get("triggered") and not _same_session(stop["deletion_checked_at"]):
        raise ValueError("Broker snapshots crossed a session boundary")
    if stop.get("triggered"):
        if alert and alert["status"] == "disabled":
            client.delete(stop["uuid"])
            after = client.get(stop["uuid"])
            if (after and after["status"] != "deleted") or client.history(stop["uuid"]) != history:
                raise ValueError("Triggered backup retirement unconfirmed")
        store._update_run_in_session(db, run)
    stop.update(state="retired", verified_retired_at=_now(), triggered=False)
    _save(db, store, run)
    return True


def backup_triggered(run):
    stops = (getattr(run, "metadata", None) or {}).get("backup_stops")
    return isinstance(stops, dict) and any(
        isinstance(s, dict) and (s.get("triggered") or s.get("triggered_at")) for s in stops.values()
    )


def backup_symbols(stop):
    return [leg["tradingsymbol"] for leg in stop["legs"]] if "intent" in stop else [stop["tradingsymbol"]]


def cancel_backup_stops(run_id, kite=None, *, session_factory=SessionLocal, monitor_only=False):
    """Reconcile outstanding inventory irrespective of permission to arm new backups."""
    from backend.strategies.execution_snapshot import FINISHED_OPTION_RUN_STATES

    store = DurableOptionRunStore(session_factory=session_factory)
    affected = set()
    triggered = set()
    try:
        with session_factory() as db:
            run = store.get_run_in_session(db, run_id, for_update=True)
            if run.metadata.get("execution_environment") != "live":
                return True
            if not backup_pending(run):
                if not monitor_only and backup_stop_enabled() and not run.metadata.get("backup_stop_exit_started"):
                    run.metadata["backup_stop_exit_started"] = True
                    _save(db, store, run)
                return True
            if not isinstance(run.metadata["backup_stops"], dict):
                raise ValueError("Invalid backup inventory")
            disarm = (not monitor_only or run.metadata.get("backup_stop_exit_started")
                      or run.status in FINISHED_OPTION_RUN_STATES | {"exiting", "partial_exit"})
            basket = run.metadata["backup_stops"].get("structure", {}).get("intent")
            if basket:
                disarm = disarm or not backup_stop_enabled() or not _still_authorized(
                    run, run.metadata["backup_stops"]["structure"])
            if disarm and not run.metadata.get("backup_stop_exit_started"):
                run.metadata["backup_stop_exit_started"] = True
                _save(db, store, run)
                run = store.get_run_in_session(db, run_id, for_update=True)
                if not backup_pending(run):
                    return True
            client = KiteAlerts(kite if kite is not None else _kite_for_account(run.metadata["account_id"]))
            if basket:
                if len(run.metadata["backup_stops"]) != 1:
                    raise ValueError("Mixed alert inventory")
                stop = run.metadata["backup_stops"]["structure"]
                affected.update(f"{leg['tradingsymbol']} x{leg['quantity']}" for leg in stop["legs"])
                try:
                    ok = _basket_check(db, store, run, client, disarm)
                except Exception:
                    db.rollback()
                    run = store.get_run_in_session(db, run_id, for_update=True)
                    current = run.metadata["backup_stops"]["structure"]
                    if not current.get("verified_retired_at"):
                        current.update(state="unknown")
                        if stop.get("deletion_checked_at"):
                            current["deletion_checked_at"] = stop["deletion_checked_at"]
                        if stop.get("children"):
                            current.setdefault("children", stop["children"])
                        if stop.get("triggered"):
                            current.update(triggered=True, triggered_at=stop.get("triggered_at") or _now())
                            run.metadata["backup_stop_exit_started"] = True
                            triggered.update(affected)
                        _save(db, store, run)
                    raise
                if stop.get("triggered_at") or stop.get("triggered"):
                    triggered.update(affected)
                    for oid in stop.get("working", []):
                        triggered.add(f"working order {oid}")
                if ok:
                    affected.clear()
                return ok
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
    """Fence changes while coverage is outstanding or a triggered run still has residuals."""
    if DurableOptionRunStore._dialect_name(session) == "sqlite":
        inspector = inspect(session.connection())
        if "public" not in inspector.get_schema_names() or not inspector.has_table("option_run_states", schema="public"):
            return None
    run_id = session.execute(text(f"""
        SELECT strategy_run_id FROM public.option_run_states
        WHERE metadata ->> 'execution_environment' = 'live' AND (({_pending_sql(session)})
          OR (status NOT IN ('exited', 'settled')
              AND metadata -> 'backup_stops' -> 'structure' ->> 'triggered_at' IS NOT NULL))
          AND metadata ->> 'account_id' = :account AND metadata ->> 'strategy_id' = :strategy
        LIMIT 1
    """), {"account": account_id, "strategy": strategy_id}).scalar_one_or_none()
    if run_id:
        return {"reason": "OPTION_BACKUP_STOP_UNRESOLVED", "option_run_id": run_id}
    return None
