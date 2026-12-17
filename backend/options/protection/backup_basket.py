"""Reconcile one short-only basket without inventing a Kite history schema."""

from __future__ import annotations

import json
from math import isfinite

from sqlalchemy import text

from backend.execution.reduction.positions import _parse_payload
from backend.options.protection.ownership import OptionProtectionOwnerStore
from backend.options.protection.runtime import normalize_protection_config, option_run_generation
from backend.options.protection.staged_exit import StagedStructureExit


def _require(ok):
    if not ok:
        raise ValueError("Unverified option backup evidence")


def _contract(row):
    return (row["exchange"], row["tradingsymbol"], row["product"], row["instrument_token"])


def _orders_and_positions(kite, run, ids):
    """Reject unexpected activity on any owned coordinate, including the hedges."""
    symbols = {leg["tradingsymbol"]: leg for leg in run.legs}
    orders, trades = kite.orders(), kite.trades()
    _require(isinstance(orders, list) and isinstance(trades, list))
    found, fills = {}, {}
    for row in orders:
        leg = symbols.get(row["tradingsymbol"])
        if not leg:
            continue
        oid = row["order_id"]
        _require(_contract(row) == _contract(leg))
        if oid in ids:
            _require(oid not in found and row["transaction_type"] == "BUY"
                     and row["quantity"] == leg["quantity"] and ids[oid] == leg["leg_id"])
            found[oid] = row
        else:
            _require(row["status"] in {"COMPLETE", "CANCELLED", "REJECTED"}
                     and row["pending_quantity"] == 0 and row["transaction_type"] == leg["transaction_type"])
    for row in trades:
        leg = symbols.get(row["tradingsymbol"])
        if not leg:
            continue
        _require(_contract(row) == _contract(leg))
        oid = row["order_id"]
        if oid in ids:
            key = (oid, row["trade_id"])
            _require(key not in fills and key[1] and row["transaction_type"] == "BUY"
                     and ids[oid] == leg["leg_id"] and type(row["quantity"]) is int and row["quantity"] > 0)
            fills[key] = row["quantity"]
        else:
            _require(row["transaction_type"] == leg["transaction_type"])
    _require(set(found) == set(ids))
    positions = _parse_payload(kite.positions())
    for leg in run.legs:
        row = positions[_contract(leg)[:3]]
        expected = leg["quantity"] if leg["transaction_type"] == "BUY" else -leg["quantity"]
        bought = sum(qty for (oid, _), qty in fills.items() if ids[oid] == leg["leg_id"])
        _require(row.instrument_token == leg["instrument_token"] and row.quantity == expected + bought)
        if expected < 0:
            _require(row.day_buy_quantity == bought)
    return found, fills


def preflight(db, run, client, now):
    """Require agreement with the current owner, the attributed book and the venue."""
    from backend.strategies.account_truth import AccountTruthStore

    account, strategy = run.metadata["account_id"], run.metadata["strategy_id"]
    owner = OptionProtectionOwnerStore().read(run.strategy_run_id, db=db)
    _require(owner and owner["state"] == "active" and owner["action_state"] == "none"
             and owner["account_id"] == account and owner["strategy_id"] == strategy
             and owner["execution_environment"] == "live" and owner["owner_run_id"])
    policy = owner["policy"]
    _require(policy["structure_digest"] == run.protection["structure_digest"]
             and policy["underlying"] == run.protection["underlying"]
             and normalize_protection_config(policy)["rules"] == normalize_protection_config(run.protection)["rules"])
    # An opaque existing order-capable alert could also cover these shorts.
    alerts = client.kite._request("backup_stop.alerts", "GET")
    gtts = client.kite.get_gtts()
    _require(isinstance(alerts, list) and isinstance(gtts, list)
             and all(a.get("type") == "simple" or a.get("status") == "deleted" for a in alerts)
             and all(g["status"] in {"cancelled", "deleted", "expired", "disabled"} for g in gtts))
    _orders_and_positions(client.kite, run, {})
    own = StagedStructureExit.own_open_by_leg(run)
    legs = [dict(leg, expected=own[leg["leg_id"]], remaining=own[leg["leg_id"]]) for leg in run.legs]
    reason = AccountTruthStore().verify_option_residual(
        db, policy=dict(account_id=account, strategy_id=strategy, armed_at=now), legs=legs, orders={}, trades=[],
    )
    _require(not reason)
    return owner["owner_run_id"]


def readback(alert, stop):
    """Verify the actual alert, including every exact order parameter we requested."""
    expected = stop["intent"]
    _require(alert and alert["uuid"] == stop["uuid"] and alert["name"] == expected["name"]
             and alert["type"] == "ato" and alert["rhs_type"] == "constant"
             and alert["user_id"] == stop["account_id"].removeprefix("kite:"))
    for key in ("lhs_exchange", "lhs_tradingsymbol", "lhs_attribute", "operator", "rhs_constant"):
        _require(alert[key] == expected[key])
    basket = alert["basket"]
    if isinstance(basket, str):
        basket = json.loads(basket)
    _require(basket == expected["basket"])


def _confirmed_child(db, account, order, leg, fills):
    oid = order["order_id"]
    status = order["status"]
    filled = order["filled_quantity"]
    _require(type(filled) is int and 0 <= filled <= leg["quantity"] and order["pending_quantity"] == 0
             and ((status == "COMPLETE" and filled == leg["quantity"])
                  or (status == "REJECTED" and filled == 0)
                  or (status == "CANCELLED" and order["cancelled_quantity"] + filled == leg["quantity"])))
    params = {"account": account, "oid": oid}
    projection = db.execute(text("""
        SELECT * FROM public.order_state_projection WHERE account_id=:account AND order_id=:oid
    """), params).mappings().one()
    _require(projection["terminal"] and projection["latest_status"] == status
             and not projection["needs_reconcile"] and not projection["dirty_for_trade_sync"]
             and projection["last_seen_filled_quantity"] == filled
             and projection["transaction_type"] == "BUY" and _contract(projection) == _contract(leg))
    rows = db.execute(text("""
        SELECT * FROM public.order_trade_fills WHERE account_id=:account AND order_id=:oid
        ORDER BY fill_timestamp, trade_id
    """), params).mappings().all()
    expected = {tid: qty for (order_id, tid), qty in fills.items() if order_id == oid}
    _require(sum(expected.values()) == filled and {r["trade_id"]: r["quantity"] for r in rows} == expected)
    result = []
    for row in rows:
        price = float(row["price"])
        _require(_contract(row) == _contract(leg) and row["transaction_type"] == "BUY"
                 and isfinite(price) and price > 0)
        result.append(dict(leg_id=leg["leg_id"], tradingsymbol=leg["tradingsymbol"],
                           transaction_type="BUY", quantity=row["quantity"], price=price,
                           order_id=oid, trade_id=row["trade_id"], stage_fill_id=f"{oid}:{row['trade_id']}",
                           source="option_backup_alert", phase="exit"))
    return result


def reconcile(db, run, client, stop, history):
    """A terminal alert is separate from terminal children and attributed fills."""
    intent = stop["intent"]
    account = run.metadata["account_id"]
    _require(intent["generation"] == option_run_generation(run) and account == stop["account_id"]
             and stop["structure_digest"] == run.protection["structure_digest"]
             and stop["legs"] == run.legs)
    ids = {}
    if stop.get("triggered"):
        # Only a qualified broker adapter may supply a complete mapping of
        # physical order ID to leg ID. Never guess from symbol or timing.
        _require(history and client.verified_child_ids is not None)
        ids = client.verified_child_ids(stop["uuid"], history, intent)
        shorts = {leg["leg_id"] for leg in run.legs if leg["transaction_type"] == "SELL"}
        _require(isinstance(ids, dict) and set(ids.values()) == shorts and len(ids) == len(shorts)
                 and all(isinstance(k, str) and k for k in ids) and stop.setdefault("children", ids) == ids)
    orders, fills = _orders_and_positions(client.kite, run, ids)
    stop["working"] = [oid for oid, row in orders.items() if row["status"] not in {"COMPLETE", "CANCELLED", "REJECTED"}]
    stop["filled"] = {oid: row["filled_quantity"] for oid, row in orders.items()}
    if stop["working"]:
        return False
    by_leg = {leg["leg_id"]: leg for leg in run.legs}
    confirmed = []
    for oid, leg_id in ids.items():
        confirmed.extend(_confirmed_child(db, account, orders[oid], by_leg[leg_id], fills))
    _require(not any(t.get("order_id") in ids for t in run.trades))
    # Bind only these verified children, never rewrite another run's link.
    for oid in ids:
        params = {"account": account, "oid": oid, "worker": stop["owner_run_id"], "uuid": stop["uuid"]}
        db.execute(text("""
            INSERT INTO public.worker_live_execution_links
                (account_id, broker_order_id, strategy_run_id, basket_execution_id)
            VALUES (:account, :oid, :worker, :uuid) ON CONFLICT DO NOTHING
        """), params)
        link = db.execute(text("""
            SELECT strategy_run_id, basket_execution_id FROM public.worker_live_execution_links
            WHERE account_id=:account AND broker_order_id=:oid AND trade_id IS NULL
        """), params).one()
        _require(tuple(link) == (params["worker"], params["uuid"]))
    run.trades.extend(confirmed)
    return True
