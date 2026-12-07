"""Stable identity and acknowledgement for an owner option reduction stage."""

OWNER_OPTION_REDUCTION = "owner_option_exit"


def authority_id(stage_key, index):
    return f"{stage_key}:leg:{index}"


def outcome(index, leg, operation, result):
    error = (operation.get("last_error") or {}).get("code") or result.detail
    orders = [
        {"order_id": row["id"], "quantity": row["qty"], "filled_quantity": row["accounted"]}
        for row in result.orders if row.get("id") and row.get("qty") and row.get("status") not in {
            "terminal", "working", "placed", "pending", "unknown", "rejected", "not_sent",
        }
    ]
    settled = operation["accounting_complete"] and result.status not in {"open", "working", "partial", "uncertain"}
    return {
        "index": index, "client_order_ref": leg.get("client_order_ref"),
        "tradingsymbol": leg["tradingsymbol"], "transaction_type": leg["transaction_type"],
        "quantity": leg["quantity"], "state": ("accepted" if orders else "not_sent") if settled else "unknown",
        "order_id": orders[0]["order_id"] if orders else None, "physical_orders": orders,
        "reduction_status": result.status, "error": error,
        "filled_quantity": sum(row["filled_quantity"] for row in orders),
        "quantity_left": max(0, leg["quantity"] - sum(row["filled_quantity"] for row in orders)),
    }
