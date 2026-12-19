"""Paper NSE market session, with data, trading and an existing CNC allocation.

Resolve a small fixed NSE equity universe named rotation-pool. Save and enable
monthly_rotation.scan.json, then create the screener universe rotation-ranked
with source_config={"workflow": "quality-momentum"} (no top_n). Supply the
saved workflow_revision_id. The first NSE session each month targets the two
strongest weekly returns among stocks with ROCE above 15%. Fewer than two
qualifiers means hold. A zero weight exits only this setup's own CNC units.
"""

from hashlib import sha256
import json
from math import isfinite

from kite_algo_worker.cadence import Trigger, instant
from kite_algo_worker.screening import read_scan


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _snapshot(ctx):
    work = ctx.ready_book()
    if work is None:
        return
    scan = read_scan(ctx, "rotation-ranked")
    if scan.ranked is None or len(scan.ranked) < 2:
        print("Hold", scan.reasons or "fewer than two eligible stocks")
        return
    pool = ctx.client.get_universe("rotation-pool")
    revisions = ctx.client.universe_revisions("rotation-pool", limit=1)
    if not pool["enabled"] or not revisions["revisions"]:
        print("Hold: no enabled pool revision")
        return
    revision = revisions["revisions"][0]
    members = revision["members"]
    source = scan.freshness
    coverage = source["coverage"]
    if (source.get("workflow_revision_id") != ctx.params["workflow_revision_id"]
            or not source.get("weekly_close_dates")
            or revisions["universe_id"] != pool["universe_id"]
            or revision["revision"] != scan.universe_revision or not revision.get("revision_id")
            or revision["member_count"] != len(set(members)) or len(members) != revision["member_count"]
            or pool["latest_members"] != members or revision["coverage"].get("rejected") != 0
            or source.get("input_members_sha256") != _digest(sorted(members))
            or coverage.get("expected") != len(members) or coverage.get("evaluated") != len(members)
            or coverage.get("qualifying") != len(scan.ranked)
            or len(set(scan.ranked)) != len(scan.ranked) or not set(scan.ranked) <= set(members)):
        print("Hold: scan, workflow or full pool revision changed")
        return

    batch = ctx.quotes(members)
    quotes = {q["symbol"]: q for q in batch["quotes"]}
    if batch["missing"] or set(quotes) != set(members) or len(quotes) != len(batch["quotes"]):
        print("Hold: incomplete or ambiguous quote batch")
        return
    if len({q["instrument_token"] for q in quotes.values()}) != len(members):
        print("Hold: multiple members resolve to one instrument")
        return
    prices, timestamps, owned = {}, [], {}
    for key, q in quotes.items():
        price = q["last_price"]
        if (q["exchange"] != "NSE" or key != f"NSE:{q['tradingsymbol']}" or q["instrument_type"] != "EQ"
                or q.get("is_stale") is not False or not q.get("received_at") or not q.get("exchange_timestamp")
                or type(q["instrument_token"]) is not int or q["instrument_token"] <= 0
                or type(price) not in (int, float) or not isfinite(price) or price <= 0):
            print("Hold: missing fresh NSE equity price for", key)
            return
        prices[key] = price
        timestamps.extend((q["received_at"], q["exchange_timestamp"]))
    for row in work["positions"]:
        key = f"{row['exchange']}:{row['tradingsymbol']}"
        units = row["net_quantity"]
        if (row["product"] != "CNC" or row.get("unresolved_reason") or key not in quotes or key in owned
                or quotes[key]["instrument_token"] != row["instrument_token"] or type(units) is not int or units < 0):
            print("Hold: unverified or out-of-pool holding", key)
            return
        owned[key] = units
    exits = {k: n for k, n in owned.items() if n and k not in scan.ranked[:2]}
    print("Selected", scan.ranked[:2], "owned exit candidates", exits)
    return {"revision_id": revision["revision_id"], "prices": prices, "timestamps": timestamps,
            "owned": owned, "scan": source, "source_sha256": _digest(source)}


def _decide(inputs):
    data = inputs["snapshot"]["input"]
    now = instant(inputs["decision_time"])
    if any(not 0 <= (now - instant(ts)).total_seconds() <= 5 for ts in data["timestamps"]):
        return {"next_state": {}, "proposal": None}
    scan = data["scan"]
    selected = list(scan["ranked"][:2])
    weights = {key: 0.5 if key in selected else 0 for key in data["prices"]}
    excluded = {key: "Below top two by weekly return" if key in scan["ranked"] else "ROCE at or below 15%"
                for key in weights if not weights[key]}
    payload = {
        "product": "CNC", "universe_revision_id": data["revision_id"], "members": list(weights),
        "target_weights": weights, "reference_prices": dict(data["prices"]),
        "screen_snapshot": {"as_of": scan["candle_dates"][0], "source_sha256": data["source_sha256"],
                            "ranked": selected, "exclusions": excluded},
    }
    return {"next_state": {}, "proposal": {"target_kind": "target_weights", "payload": payload}}


def main(ctx):
    if ctx.execution_mode != "paper" or ctx.session is None:
        raise ValueError("Run this example in a paper NSE market session")
    cadence = ctx.cadence(Trigger(1, "monthly", "NSE", holiday="next", open_offset_seconds=300, catch_up_seconds=900))
    for decision in cadence.run_clock(_decide, data_reader=lambda _: _snapshot(ctx)):
        result = decision.get("proposal_result") or {}
        if decision["status"] == "delivered" and result.get("status") == "validated":
            return ctx.report_execution(ctx.request_decision_execution(decision))
        print("No rotation:", result.get("refusal") or decision.get("reason") or decision["status"])
