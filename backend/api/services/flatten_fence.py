"""Evidence for fencing hosted submissions and scoping live owner Flatten."""

import json

from sqlalchemy import String, bindparam, text


def write_evidence(db, account_id, step_ref, broker_ids, linked_claim):
    # The broker writer always persists its attributed intent before claiming.
    # The explicit claim ID lets new submissions retain the link independently.
    params = dict(account=account_id, step=step_ref, ids=list(broker_ids), linked=linked_claim)
    intents = db.execute(text("""
        SELECT client_order_ref, broker_order_id, status, error_json
        FROM public.live_order_intents WHERE account_id = :account AND idempotency_key = :step
    """), params).mappings().all()
    refs = [row["client_order_ref"] for row in intents]
    ids = [*broker_ids, *(row["broker_order_id"] for row in intents if row["broker_order_id"])]
    claims = db.execute(text("""
        SELECT c.exchange, c.tradingsymbol, c.product, c.state, c.filled_quantity, c.fills_accounted_quantity
        FROM public.kite_write_claims c
        WHERE c.account_id = :account AND (
            c.claim_id = :linked OR c.client_order_ref IN :refs OR c.broker_order_id IN :ids OR EXISTS (
                SELECT 1 FROM public.kite_write_claim_orders child WHERE child.claim_id = c.claim_id
                AND child.broker_order_id IN :ids
            )
        )
    """).bindparams(bindparam("refs", type_=String, expanding=True), bindparam("ids", type_=String, expanding=True)),
                       {**params, "refs": refs, "ids": ids}).mappings().all()
    return intents, claims


def settled(claim):
    return claim["state"] in {"not_sent", "rejected"} or (
        claim["state"] == "terminal" and claim["filled_quantity"] == claim["fills_accounted_quantity"]
    )


def intent_not_sent(intent):
    error = intent["error_json"]
    if isinstance(error, str):
        error = json.loads(error)
    return (intent["status"] == "failed" and not intent["broker_order_id"]
            and isinstance(error, dict) and error.get("not_sent") is True)


def coordinates(db, leg, claims, books):
    """Use the frozen identity or a canonical claim. An unknown coordinate stays unknown."""
    if claims:
        return {(row["exchange"], row["tradingsymbol"], row["product"]) for row in claims}
    leg = leg or {}
    venue = leg.get("broker_exchange") or leg.get("exchange")
    symbol = leg.get("broker_symbol") or leg.get("tradingsymbol")
    product = leg.get("product")
    if venue and symbol and product:
        return {(venue, symbol, product)}
    identity = leg.get("instrument_id")
    token = leg.get("broker_token") or leg.get("instrument_token")
    matches = {
        (book["exchange"], book["tradingsymbol"], book["product"]) for book in books
        if product == book["product"] and (
            (identity and str(identity) == str(book["instrument_id"])) or
            (token and str(token) == str(book["instrument_token"]))
        )
    }
    if matches:
        return matches
    if identity and product:
        row = db.execute(text("""
            SELECT exchange, tradingsymbol FROM public.instrument_catalog_records WHERE instrument_id = :id
        """), {"id": str(identity)}).one_or_none()
        if row:
            return {(row.exchange, row.tradingsymbol, product)}
    return {None}
