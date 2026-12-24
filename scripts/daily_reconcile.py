#!/usr/bin/env python3
"""Compare today's live app records with the system account's Kite snapshot."""

import argparse
import json
import subprocess
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))
PG_READ_ONLY = "PGOPTIONS=-c default_transaction_read_only=on"
COORDINATE = ("exchange", "tradingsymbol", "product")
TERMINAL_ORDERS = {"COMPLETE", "CANCELLED", "REJECTED", "LAPSED"}
NO_ORDER_CLAIMS = {"rejected", "not_sent"}

KITE_SNAPSHOT = """
import json
import sys
from datetime import date, datetime

from backend.app.database import SessionLocal
from backend.broker_api.core.timestamps import IST, parse_kite_timestamp
from backend.broker_api.orders.autoslice import autoslice_parent_id
from backend.broker_api.session.kite_session import make_account_id
from backend.options.execution.basket_margin import system_kite_client


def daily_rows(rows, timestamps, fields, extra, day):
    if not isinstance(rows, list):
        raise ValueError("Invalid Kite collection")
    result = []
    for row in rows:
        timestamp = parse_kite_timestamp(next((row[key] for key in timestamps if row.get(key)), None))
        if timestamp is None:
            raise ValueError("Invalid Kite timestamp")
        if timestamp.astimezone(IST).date() == day:
            result.append({**{key: row[key] for key in fields.split()}, **extra(row)})
    return result


day = date.fromisoformat(sys.argv[1])
if day != datetime.now(IST).date():
    raise SystemExit(1)
kite = system_kite_client(SessionLocal)
if kite is None:
    raise SystemExit(1)
account = make_account_id(kite.profile()["user_id"])
if not account:
    raise SystemExit(1)

orders = daily_rows(
    kite.orders(), ("exchange_update_timestamp", "order_timestamp", "exchange_timestamp"),
    "order_id status exchange tradingsymbol product transaction_type quantity filled_quantity",
    lambda row: dict(autoslice_parent_id=autoslice_parent_id(row)), day,
)
fills = daily_rows(
    kite.trades(), ("fill_timestamp", "exchange_timestamp", "order_timestamp"),
    "trade_id order_id exchange tradingsymbol product transaction_type quantity",
    lambda row: dict(price=row.get("average_price") or row["price"]), day,
)
positions = kite.positions()["net"]
if not isinstance(positions, list) or day != datetime.now(IST).date():
    raise SystemExit(1)
positions = [
    {key: row[key] for key in ("exchange", "tradingsymbol", "product", "quantity")}
    for row in positions
]
# Settled and T+1 delivery shares are holdings in Kite, not positions; today's CNC trades stay in positions.
for row in kite.holdings():
    held = int(row.get("quantity") or 0) + int(row.get("t1_quantity") or 0)
    if held:
        positions.append(dict(exchange=row["exchange"], tradingsymbol=row["tradingsymbol"], product="CNC", quantity=held))
print(json.dumps(dict(account_id=account, orders=orders, fills=fills, positions=positions), allow_nan=False))
"""

# One SELECT gives the app side a consistent snapshot. The manual book follows
# AccountTruthStore.manual_residual_by_coordinate in backend/strategies/account_truth.py.
APP_SNAPSHOT = """
WITH scope AS (
    SELECT 'kite:' || NULLIF(btrim(broker_user_id), '') AS account_id,
           TIMESTAMP '{day}' AT TIME ZONE 'Asia/Kolkata' AS day_start,
           (TIMESTAMP '{day}' + INTERVAL '1 day') AT TIME ZONE 'Asia/Kolkata' AS day_end
    FROM public.kite_sessions WHERE session_id = 'system'
), orders AS (
    SELECT o.order_id, o.latest_status AS status, o.exchange, o.tradingsymbol, o.product,
           o.transaction_type, o.last_seen_filled_quantity AS filled_quantity
    FROM public.order_state_projection o JOIN scope s USING (account_id)
    WHERE o.latest_event_timestamp >= s.day_start AND o.latest_event_timestamp < s.day_end
    ORDER BY o.order_id
), fills AS (
    SELECT f.trade_id, f.order_id, f.exchange, f.tradingsymbol, f.product,
           f.transaction_type, f.quantity, f.price
    FROM public.order_trade_fills f JOIN scope s USING (account_id)
    WHERE f.fill_timestamp >= s.day_start AND f.fill_timestamp < s.day_end
    ORDER BY f.trade_id
), claims AS (
    SELECT c.claim_id, c.broker_order_id, c.exchange, c.tradingsymbol, c.product,
           c.side AS transaction_type, c.state, c.broker_status, c.quantity, c.filled_quantity,
           c.fills_accounted_quantity, c.autoslice, c.created_at, c.reconcile_reason,
           c.created_at >= s.day_start AND c.created_at < s.day_end AS in_day,
           ARRAY(SELECT o.broker_order_id FROM public.kite_write_claim_orders o
                 WHERE o.claim_id = c.claim_id ORDER BY o.broker_order_id) AS order_ids
    FROM public.kite_write_claims c JOIN scope s USING (account_id)
    WHERE (c.created_at >= s.day_start AND c.created_at < s.day_end)
       OR c.state IN ('pending', 'placed', 'working', 'unknown')
       OR (c.state = 'terminal' AND c.fills_accounted_quantity < c.filled_quantity)
    ORDER BY c.created_at, c.claim_id
), strategy_books AS (
    SELECT p.strategy_id, p.exchange, p.tradingsymbol, p.product, p.net_quantity AS quantity
    FROM public.strategy_position_projection p JOIN scope s USING (account_id)
    WHERE p.execution_environment = 'live' AND p.net_quantity <> 0
    ORDER BY p.strategy_id, p.exchange, p.tradingsymbol, p.product, p.identity_key
), manual_deltas AS (
    SELECT f.exchange, f.tradingsymbol, f.product,
           CASE f.transaction_type WHEN 'BUY' THEN f.quantity ELSE -f.quantity END AS quantity
    FROM public.broker_trade_facts f JOIN scope s USING (account_id)
    WHERE NOT EXISTS (
        SELECT 1 FROM public.worker_live_execution_links l
        WHERE l.account_id = f.account_id AND l.broker_order_id = f.broker_order_id
    )
    UNION ALL
    SELECT l.exchange, l.tradingsymbol, l.product, -l.quantity_delta
    FROM public.strategy_attribution_adjustment_lines l JOIN scope s USING (account_id)
    JOIN public.strategy_attribution_adjustments a USING (adjustment_id)
    WHERE a.reason_code NOT IN ('CORPORATE_ACTION_CONFIRMED', 'MIS_TO_CNC_CONVERSION')
), manual_book AS (
    SELECT exchange, tradingsymbol, product, sum(quantity) AS quantity
    FROM manual_deltas GROUP BY exchange, tradingsymbol, product HAVING sum(quantity) <> 0
    ORDER BY exchange, tradingsymbol, product
), unfinished_option_runs AS (
    SELECT strategy_run_id, metadata->>'strategy_id' AS strategy_id,
           metadata->>'execution_environment' AS execution_environment, status, updated_at
    FROM public.option_run_states WHERE status NOT IN ('exited', 'settled')
      AND metadata->>'execution_environment' = 'live'
    ORDER BY updated_at, strategy_run_id
), expired_leases AS (
    SELECT id, strategy_id, execution_mode, status, lease_until, stop_requested_at
    FROM public.strategy_jobs
    WHERE status IN ('starting', 'running', 'fencing') AND lease_until <= now()
    ORDER BY lease_until, id
)
SELECT json_build_object(
    'account_id', (SELECT account_id FROM scope),
    {collections}
)
"""


def index_rows(rows, id_field):
    indexed = {}
    for row in rows:
        row_id = row[id_field]
        if not isinstance(row_id, str) or not row_id or row_id in indexed:
            raise ValueError("Missing or duplicate reconciliation ID")
        indexed[row_id] = row
    return indexed


def field_differences(app, kite, fields):
    return {
        field: {"app": app[field], "kite": kite[field]}
        for field in fields if app[field] != kite[field]
    }


def compare_rows(app_rows, kite_rows, id_field, fields):
    app = index_rows(app_rows, id_field)
    kite = index_rows(kite_rows, id_field)
    return {
        "app_only": [app[key] for key in sorted(app.keys() - kite.keys())],
        "kite_only": [kite[key] for key in sorted(kite.keys() - app.keys())],
        "different": [
            {id_field: key, "fields": differences}
            for key in sorted(app.keys() & kite.keys())
            if (differences := field_differences(app[key], kite[key], fields))
        ],
    }


def compare_orders(app, kite):
    return compare_rows(app, kite, "order_id", (*COORDINATE, "transaction_type", "status", "filled_quantity"))


def compare_fills(app, kite):
    return compare_rows(app, kite, "trade_id", (*COORDINATE, "transaction_type", "order_id", "quantity", "price"))


def compare_claims(claims, kite_rows):
    kite = index_rows(kite_rows, "order_id")
    children = {}
    for order_id, order in kite.items():
        if parent_id := order.get("autoslice_parent_id"):
            children.setdefault(parent_id, set()).add(order_id)

    differences = []
    for claim in claims:
        if not claim["in_day"] or claim["state"] in NO_ORDER_CLAIMS:
            continue
        parent_id = claim["broker_order_id"]
        expected = set(claim["order_ids"])
        if parent_id and not claim["autoslice"]:
            expected.add(parent_id)
        observed = children.get(parent_id, set()) if claim["autoslice"] else set()
        missing = expected - kite.keys()
        unlinked = observed - expected
        matched = expected & kite.keys()
        fields = {}
        for order_id in sorted(matched):
            diff = field_differences(claim, kite[order_id], (*COORDINATE, "transaction_type"))
            if not claim["autoslice"] and order_id == parent_id and claim["broker_status"]:
                diff.update(field_differences({"status": claim["broker_status"]}, kite[order_id], ("status",)))
            if diff:
                fields[order_id] = diff
        totals = {}
        if matched and not missing:
            total = {field: sum(kite[key][field] for key in matched) for field in ("quantity", "filled_quantity")}
            totals = field_differences(claim, total, total)
        working = sorted(
            key for key in matched if claim["state"] == "terminal" and kite[key]["status"] not in TERMINAL_ORDERS
        )
        if missing or unlinked or fields or totals or working or (claim["state"] == "terminal" and not matched):
            differences.append({
                "claim_id": claim["claim_id"], "state": claim["state"], "missing_orders": sorted(missing),
                "unlinked_slices": sorted(unlinked), "order_fields": fields,
                "totals": totals, "working_orders": working, "physical_order_ids": sorted(expected),
            })
    return differences


def position_quantities(rows):
    totals = Counter()
    for row in rows:
        key = tuple(row[field] for field in COORDINATE)
        quantity = row["quantity"]
        if not all(isinstance(value, str) and value for value in key) or type(quantity) is not int:
            raise ValueError("Invalid position")
        totals[key] += quantity
    return totals


def compare_positions(strategy_books, manual_book, kite_net):
    strategy = position_quantities(strategy_books)
    manual = position_quantities(manual_book)
    kite = position_quantities(kite_net)
    positions = []
    for key in sorted(strategy.keys() | manual.keys() | kite.keys()):
        expected = strategy[key] + manual[key]
        if key[COORDINATE.index("product")] == "CNC" and not (strategy[key] or manual[key]):
            continue  # The owner's own long-term holdings are not app books.
        if key[COORDINATE.index("product")] == "CNC" and kite[key] >= expected >= 0:
            continue  # Extra delivery shares at Kite are the owner's own; only a shortfall is a mismatch.
        if strategy[key] or manual[key] or kite[key]:
            positions.append({
                **dict(zip(COORDINATE, key)), "strategy_quantity": strategy[key], "manual_quantity": manual[key],
                "app_quantity": expected, "kite_quantity": kite[key], "delta": expected - kite[key],
            })
    return positions


def build_report(day, app, kite):
    if not app["account_id"] or app["account_id"] != kite["account_id"]:
        raise ValueError("System account mismatch")
    orders = compare_orders(app["orders"], kite["orders"])
    fills = compare_fills(app["fills"], kite["fills"])
    claims = compare_claims(app["claims"], kite["orders"])
    positions = compare_positions(app["strategy_books"], app["manual_book"], kite["positions"])
    open_claims = [
        claim for claim in app["claims"]
        if claim["state"] not in NO_ORDER_CLAIMS and (
            claim["state"] != "terminal" or claim["fills_accounted_quantity"] < claim["filled_quantity"]
        )
    ]
    counts = {
        "orders": sum(map(len, orders.values())),
        "fills": sum(map(len, fills.values())),
        "claim_orders": len(claims),
        "positions": sum(row["delta"] != 0 for row in positions),
        "unfinished_option_runs": len(app["unfinished_option_runs"]),
        "open_claims": len(open_claims),
        "expired_leases": len(app["expired_leases"]),
    }
    return {
        "date": day.isoformat(), "status": "MISMATCH" if any(counts.values()) else "PASS", "counts": counts,
        "orders": orders, "fills": fills, "claim_orders": claims, "positions": positions,
        "strategy_books": app["strategy_books"], "unfinished_option_runs": app["unfinished_option_runs"],
        "open_claims": open_claims, "expired_leases": app["expired_leases"],
    }


def read_json(command, *, source, timeout, stdin=None):
    try:
        out = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=timeout, check=True)
        result = json.loads(out.stdout.strip().splitlines()[-1])
        if isinstance(result, dict):
            return result
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass  # Child output and exceptions may contain credentials.
    raise RuntimeError(f"{source} snapshot unavailable")


def read_kite(day):
    return read_json(
        ["docker", "exec", "-i", "-e", PG_READ_ONLY, "kite-app", "python", "-", day.isoformat()],
        source="Kite", timeout=60, stdin=KITE_SNAPSHOT,
    )


def read_app(day):
    names = ("orders", "fills", "claims", "strategy_books", "manual_book", "unfinished_option_runs", "expired_leases")
    collections = ",\n    ".join(
        f"'{name}', COALESCE((SELECT json_agg({name}) FROM {name}), '[]'::json)" for name in names
    )
    sql = APP_SNAPSHOT.format(day=day.isoformat(), collections=collections)
    return read_json(
        ["docker", "exec", "-e", PG_READ_ONLY, "kite-postgres",
         "psql", "-X", "-U", "postgres", "-d", "postgres", "-Atc", sql],
        source="App database", timeout=30,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    today = datetime.now(IST).date()
    parser.add_argument(
        "--date", type=date.fromisoformat, default=today, help="IST date (YYYY-MM-DD, defaults to today)",
    )
    day = parser.parse_args().date
    if day != today:
        parser.error("Kite and app snapshots are only available for today's IST date")

    output = ROOT / "documents" / "research" / f"reconcile-{day.isoformat()}.json"
    try:
        kite = read_kite(day)
        app = read_app(day)
        if datetime.now(IST).date() != day:
            raise RuntimeError("IST date changed during capture")
        report = build_report(day, app, kite)
    except RuntimeError as exc:
        report = {"date": day.isoformat(), "status": "MISMATCH", "error": str(exc)}
    except (KeyError, TypeError, ValueError):
        report = {"date": day.isoformat(), "status": "MISMATCH", "error": "Snapshots are incompatible or invalid"}

    report["captured_at"] = datetime.now(IST).isoformat()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    detail = report.get("error") or " ".join(f"{key}={count}" for key, count in report["counts"].items())
    print(f"{report['status']} {day} IST {detail}")
    print(output.relative_to(ROOT))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
