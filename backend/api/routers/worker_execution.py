from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from functools import partial
from typing import Any, Callable, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import text
from backend.app.database import SessionLocal
from backend.broker_api.orders.basket_execution import basket_execution_store
from backend.broker_api.orders.bracket_runtime import bracket_runtime_store
from backend.api.schemas.worker import WorkerBasketPreviewRequest, WorkerBracketCreateRequest, WorkerExitRequest, WorkerIntentRequest, WorkerOrderActionRequest, WorkerOrderModifyRequest, WorkerOrderPreviewRequest, WorkerProgressRequest, WorkerRunNotifyRequest
from backend.api.routers.worker_shared import *
from backend.api.services.hosted_attempt import (
    assert_hosted_discretionary_mutation_allowed,
    enforce_hosted_attempt_authority,
    hosted_job_for_run,
    record_hosted_progress,
)
from backend.shared.serialization import _json_dumps
from backend.api.routers.worker_protection import _build_worker_run_pnl_snapshot, validate_worker_run_safety_token
from backend.algo_runtime.execution_attribution import build_execution_attribution, build_paper_execution_attribution
from backend.broker_api.orders.autoslice import autoslice_order

router = APIRouter(prefix='/algo-workers', tags=['Algo Workers'])

async def _live_leg_purposes(request, run, orders):
    """Use the run's attributed quantities, consuming exit capacity across basket legs."""
    def coordinate_of(order):
        return tuple(str(order.get(key) or "").strip().upper() for key in ("exchange", "tradingsymbol", "product"))

    owned = {}
    try:
        legs = await _live_run_legs(request, run)
        if not isinstance(legs, list):
            raise ValueError("Missing worker positions")
        for leg in legs:
            coordinate = coordinate_of(leg)
            quantity = leg["net_quantity"]
            if (not all(coordinate) or coordinate in owned or type(quantity) is not int
                    or type(leg.get("instrument_token")) is not int or leg["instrument_token"] <= 0):
                raise ValueError("Ambiguous worker position")
            owned[coordinate] = quantity
    except Exception as exc:
        raise HTTPException(409, "LIVE_POSITION_EVIDENCE_UNAVAILABLE") from exc

    # An empty book permits entries. Never credit unfilled entries as exit
    # capacity, or classify a second sale beyond the original book as an entry.
    remaining = dict(owned)
    purposes = []
    for order in orders:
        coordinate = coordinate_of(order)
        quantity = int(order["quantity"])
        delta = quantity if order["transaction_type"] == "BUY" else -quantity
        is_exit = owned.get(coordinate, 0) * delta < 0
        if is_exit:
            if quantity > abs(remaining[coordinate]):
                raise HTTPException(409, "EXIT_EXCEEDS_OWNED_QUANTITY")
            remaining[coordinate] += delta
        purposes.append("other" if is_exit else "entry")
    return purposes


async def _check_worker_reduction(request, run, kite, order):
    from backend.broker_api.orders.exit_preflight import check_available_exit
    from backend.broker_api.orders.writer import OrderNotSent

    key = order.exchange.value, order.tradingsymbol, order.product.value
    side = order.transaction_type.value
    try:
        matches = [leg for leg in await _live_run_legs(request, run)
                   if (leg["exchange"], leg["tradingsymbol"], leg["product"]) == key]
        if len(matches) != 1 or matches[0]["net_quantity"] * (1 if side == "SELL" else -1) < order.quantity:
            raise OrderNotSent(409, "EXIT_BOOK_CHANGED")
        if key[0] in {"NFO", "BFO"} and key[1].endswith(("CE", "PE")):
            await asyncio.to_thread(_check_worker_option_ownership, _repo(request), run["strategy_run_id"],
                                    run["account_scope"], {key})
        await check_available_exit(_repo(request).session_factory, kite, run["account_scope"], key, side,
                                   order.quantity, matches[0]["instrument_token"], run_id=run["strategy_run_id"])
    except OrderNotSent:
        raise
    except Exception as exc:
        raise OrderNotSent(409, "EXIT_EVIDENCE_UNAVAILABLE") from exc


async def _submit_live_worker_intent(*, request: Request, token: WorkerToken, run: Dict[str, Any], payload: WorkerIntentRequest) -> Dict[str, Any]:
    from backend.broker_api.orders import BasketOrderRequest, OrdersService, PlaceOrderRequest

    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-live-{uuid.uuid4()}"
    worker_session_id = f"worker:{token.token_id}:{run['strategy_run_id']}"
    attribution = _live_attribution_for_worker_intent(token=token, run=run, request=payload)

    if payload.intent_type == "place_order":
        order_payload = payload.payload.get("order") or payload.payload
        req = PlaceOrderRequest.model_validate(_inject_live_attribution(order_payload, attribution))
        await _assert_not_frozen(
            request,
            account_id=str(run["account_scope"]),
            orders=[req.model_dump(mode="json")],
        )
        purpose, = await _live_leg_purposes(request, run, [req.model_dump(mode="json")])
        result = await orders_service.place_order(
            kite,
            req,
            corr_id,
            idempotency_key=payload.idempotency_key,
            session_id=worker_session_id,
            response=Response(), purpose=purpose,
            priority="reduction" if purpose == "other" else "normal", claim_source="worker_intent",
            **({"before_send": partial(_check_worker_reduction, request, run, kite, req)} if purpose == "other" else {}),
        )
        return {"mode": "live", "intent_type": payload.intent_type, "result": result.model_dump(mode="json")}

    if payload.intent_type == "place_basket":
        basket_payload = dict(payload.payload.get("basket") or payload.payload)
        orders = [_inject_live_attribution(order, attribution) for order in basket_payload.get("orders") or []]
        basket_payload["orders"] = orders
        req = BasketOrderRequest.model_validate(basket_payload)
        await _assert_not_frozen(
            request,
            account_id=str(run["account_scope"]),
            orders=[dict(order) for order in basket_payload.get("orders") or []],
        )
        basket_execution_id = _live_basket_execution_id(
            strategy_run_id=str(run["strategy_run_id"]),
            idempotency_key=payload.idempotency_key,
        )
        db = SessionLocal()
        basket_snapshot: Optional[Dict[str, Any]] = None
        try:
            pending_result = {
                "mode": "live",
                "intent_type": payload.intent_type,
                "basket_execution_id": basket_execution_id,
                "basket_status": "submitting",
                "action_required": False,
                "action_reason": None,
                "result": {"status": "pending", "results": [], "errors": []},
            }
            begun = await _repo(request).begin_intent(
                token_id=token.token_id,
                strategy_run_id=str(run["strategy_run_id"]),
                request=payload,
                initial_result=pending_result,
                status="pending",
                db=db,
            )
            if bool(begun.get("claimed")):
                purposes = await _live_leg_purposes(request, run, req.model_dump(mode="json")["orders"])
                basket_snapshot = basket_execution_store.create_live_basket_execution(
                    db,
                    strategy_run_id=str(run["strategy_run_id"]),
                    account_id=str(run["account_scope"]),
                    all_or_none=bool(getattr(req, "all_or_none", basket_payload.get("all_or_none", False))),
                    orders=orders,
                    basket_execution_id=basket_execution_id,
                )
            db.commit()

            if not bool(begun.get("claimed")):
                return dict(begun.get("result") or pending_result)

            try:
                async def check_leg(index, order):
                    if purposes[index] == "other":
                        await _check_worker_reduction(request, run, kite, order)

                result = await orders_service.place_basket(
                    kite,
                    req,
                    corr_id,
                    session_id=worker_session_id,
                    idempotency_key=payload.idempotency_key,
                    response=Response(),
                    basket_execution_id=basket_execution_id,
                    leg_purposes=purposes,
                    **({"before_send": check_leg} if "other" in purposes else {}),
                    claim_source="worker_intent",
                )
                read_db = SessionLocal()
                try:
                    latest = basket_execution_store.get_basket_for_run(
                        read_db,
                        strategy_run_id=str(run["strategy_run_id"]),
                        basket_execution_id=basket_execution_id,
                    )
                finally:
                    read_db.close()
                enriched_result = {
                    "mode": "live",
                    "intent_type": payload.intent_type,
                    "basket_execution_id": basket_execution_id,
                    "basket_status": str((latest or {}).get("status") or result.basket_status or "submitting"),
                    "action_required": bool((latest or {}).get("action_required") or result.action_required),
                    "action_reason": (latest or {}).get("action_reason") or result.action_reason,
                    "result": result.model_dump(mode="json"),
                }
                await _repo(request).finalize_intent_result(
                    strategy_run_id=str(run["strategy_run_id"]),
                    idempotency_key=payload.idempotency_key,
                    status=str(result.status or "accepted"),
                    result=enriched_result,
                )
                return enriched_result
            except Exception as exc:
                failed_result = {
                    "mode": "live",
                    "intent_type": payload.intent_type,
                    "basket_execution_id": basket_execution_id,
                    "basket_status": "failed",
                    "action_required": True,
                    "action_reason": "submit_failed",
                    "result": {"status": "failed", "results": [], "errors": [{"error": str(exc)}]},
                }
                await _repo(request).finalize_intent_result(
                    strategy_run_id=str(run["strategy_run_id"]),
                    idempotency_key=payload.idempotency_key,
                    status="failed",
                    result=failed_result,
                )
                raise
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    raise HTTPException(status_code=400, detail=f"Unsupported intent_type '{payload.intent_type}'")

def _live_attribution_for_worker_intent(*, token: WorkerToken, run: Dict[str, Any], request: WorkerIntentRequest) -> Dict[str, Any]:
    metadata = dict(run.get("metadata") or {})
    account_scope = str(run.get("account_scope") or token.account_scope or "")
    _validate_live_run_contract(account_scope=account_scope, metadata=metadata)
    return {
        "strategy_run_id": str(run["strategy_run_id"]),
        "strategy_family": str(metadata["strategy_family"]),
        "strategy_name": str(metadata["strategy_name"]),
        "execution_mode": "live",
        "account_ref": account_scope,
        "entry_surface": str(metadata.get("entry_surface") or "algo_worker"),
        "journal_run_id": metadata.get("journal_run_id") or None,
        "source": "algo_worker",
        "idempotency_key": request.idempotency_key,
        "metadata": {
            "token_id": token.token_id,
            "template_id": run.get("template_id"),
            "worker_run_metadata": metadata,
            "intent_metadata": request.metadata,
        },
    }

def _paper_attribution_for_worker_intent(*, token: WorkerToken, run: Dict[str, Any], request: WorkerIntentRequest) -> Dict[str, Any]:
    metadata = dict(run.get("metadata") or {})
    account_scope = str(run.get("account_scope") or token.account_scope or "")
    strategy_family = str(metadata.get("strategy_family") or "indicator_strategy").strip()
    if strategy_family not in VALID_WORKER_STRATEGY_FAMILIES:
        strategy_family = "indicator_strategy"
    strategy_name = str(metadata.get("strategy_name") or run.get("template_id") or run.get("strategy_run_id") or "paper-run").strip()
    return build_paper_execution_attribution(
        strategy_run_id=str(run["strategy_run_id"]),
        strategy_family=strategy_family,
        strategy_name=strategy_name,
        account_ref=account_scope,
        entry_surface=str(metadata.get("entry_surface") or "algo_worker"),
        source="algo_worker",
        idempotency_key=request.idempotency_key,
        metadata=request.metadata,
        extras={
            "token_id": token.token_id,
            "template_id": run.get("template_id"),
            "strategy_id": str(run["strategy_run_id"]),
            "option_strategy_id": str(run["strategy_run_id"]),
            "strategy_tag": metadata.get("strategy_tag") or run.get("template_id"),
            "algo_instance_id": metadata.get("algo_instance_id"),
            "journal_run_id": metadata.get("journal_run_id") or None,
            "journal_ref": metadata.get("journal_ref") or None,
            "worker_run_metadata": metadata,
            "intent_metadata": request.metadata,
        },
    )

def _inject_live_attribution(order_payload: Dict[str, Any], attribution: Dict[str, Any]) -> Dict[str, Any]:
    order = dict(order_payload)
    order["attribution"] = dict(attribution)
    return order

def _validate_live_exit_legs(
    legs: List[Dict[str, Any]],
    *,
    reconciliation_detail: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
) -> None:
    """One-sided broker-net guard on an exit sized from the strategy book.

    The arithmetic is deliberately unchanged: an exit sized to attributed
    quantity can exceed the broker net when a manual residual has already
    reduced it. What is new is that the refusal names the reconciliation state,
    so walkthrough-7 case 2 is explicit instead of looking like a broker
    inconsistency.
    """
    for leg in legs:
        net_quantity = int(leg.get("net_quantity") or 0)
        broker_net_quantity = leg.get("broker_net_quantity")
        if not leg.get("exchange") or not leg.get("tradingsymbol") or not leg.get("product") or not leg.get("instrument_token"):
            raise HTTPException(status_code=409, detail="Live exit cannot proceed because one or more attributed legs is missing broker instrument metadata")
        if broker_net_quantity is None:
            raise HTTPException(
                status_code=409,
                detail=f"Live exit cannot proceed because broker position is missing for {leg.get('exchange')}:{leg.get('tradingsymbol')} {leg.get('product')}",
            )
        broker_net = int(broker_net_quantity or 0)
        if net_quantity > 0 and broker_net < net_quantity:
            detail: Any = f"Live exit cannot proceed because broker net quantity for {leg.get('tradingsymbol')} is lower than the attributed long quantity"
            if reconciliation_detail is not None:
                detail = reconciliation_detail(leg) or detail
            raise HTTPException(status_code=409, detail=detail)
        if net_quantity < 0 and broker_net > net_quantity:
            detail = f"Live exit cannot proceed because broker net quantity for {leg.get('tradingsymbol')} is lower than the attributed short quantity"
            if reconciliation_detail is not None:
                detail = reconciliation_detail(leg) or detail
            raise HTTPException(status_code=409, detail=detail)


def _check_worker_option_ownership(repo, strategy_run_id, account_id, coordinates):
    from backend.options.protection.shared_exit import overlapping_contracts
    from backend.strategies.attribution import SqlAttributionStore

    try:
        with repo.session_factory() as db:
            binding = SqlAttributionStore(session_factory=repo.session_factory).run_binding(
                strategy_run_id=strategy_run_id, db=db, strict=True,
            )
            if binding and (binding["account_id"] != account_id or binding["execution_environment"] != "live"):
                raise ValueError("Worker account binding mismatch")
            # An unbound worker has no right to any strategy's attributed lot.
            shared = overlapping_contracts(
                db, account_id=account_id, coordinates=coordinates,
                strategy_id=binding["strategy_id"] if binding else None,
            )
    except Exception as exc:
        raise HTTPException(409, "Option contract ownership could not be verified") from exc
    if shared:
        raise HTTPException(409, "OPTION_CONTRACT_OWNERSHIP_CONFLICT")


def _exit_reconciliation_detail(request: Request, account_id: str):
    """Name the reconciliation state when a full exit is blocked by a manual residual.

    Returns ``None`` when the account has no persisted classification, so the
    guard's message is unchanged wherever reconciliation has nothing to say.
    """
    store = getattr(request.app.state, "account_truth_store", None)
    if store is None:
        return None
    try:
        state = store.reconciliation_state(account_id=account_id)
    except Exception:  # noqa: BLE001 - a display detail must never mask the guard
        return None
    if not state:
        return None
    from backend.strategies.account_truth import coordinate_of, unresolved_exit_detail

    def _detail(leg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        entry = state.get(coordinate_of(leg))
        if not entry:
            return None
        manual = int(entry.get("manual_quantity") or 0)
        if manual >= 0:
            return None
        return unresolved_exit_detail(
            divergence_class=str(entry.get("divergence_class")),
            manual_quantity=manual,
            broker_net=int(entry.get("broker_quantity") or 0),
        )

    return _detail


def _live_exit_orders_from_legs(legs: List[Dict[str, Any]], attribution: Dict[str, Any]) -> List[Dict[str, Any]]:
    orders: List[Dict[str, Any]] = []
    for leg in legs:
        net_quantity = int(leg.get("net_quantity") or 0)
        if net_quantity == 0:
            continue
        orders.append(
            {
                "exchange": str(leg["exchange"]),
                "tradingsymbol": str(leg["tradingsymbol"]),
                "transaction_type": "SELL" if net_quantity > 0 else "BUY",
                "variety": "regular",
                "product": str(leg["product"]),
                "order_type": "MARKET",
                "quantity": abs(net_quantity),
                "validity": "DAY",
                "market_protection": -1,
                "autoslice": autoslice_order(str(leg["exchange"]), leg.get("tradingsymbol"), net_quantity),
                "attribution": dict(attribution),
            }
        )
    return orders

def _live_exit_idempotency_key(*, strategy_run_id: str, legs: List[Dict[str, Any]], supplied_key: Optional[str]) -> str:
    if supplied_key:
        return supplied_key
    normalized = [
        {
            "instrument_token": int(leg.get("instrument_token") or 0),
            "product": str(leg.get("product") or ""),
            "net_quantity": int(leg.get("net_quantity") or 0),
        }
        for leg in legs
    ]
    digest = hashlib.sha1(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:12]
    run_digest = hashlib.sha1(strategy_run_id.encode("utf-8")).hexdigest()[:8]
    return f"live-exit:{run_digest}:{digest}"

def _live_basket_execution_id(*, strategy_run_id: str, idempotency_key: str) -> str:
    digest = hashlib.sha1(f"{strategy_run_id}:{idempotency_key}".encode("utf-8")).hexdigest()[:20]
    return f"bex_{digest}"

async def _require_worker_order_ownership(
    request: Request, run: Dict[str, Any], order_id: str, parent_order_id: Optional[str]
) -> None:
    """Prove the target order belongs to the run before a live mutation.

    Strict precedence (caller input is NEVER evidence):
      1. ownership conflict               -> 409, observable, no mutation
      2. target owned by requesting run   -> authorized directly
      3. target owned by ANOTHER run      -> non-disclosing 404, STOP — the
         parent path is never attempted for a durably-owned-elsewhere target
      4. target unowned                   -> broker-parent path, which must
         verify EVERY element: parent durably owned by the run; lookup
         performed for the requested target; returned order_id equals the
         requested target; returned parent_order_id equals the supplied
         parent; malformed/missing/inconsistent/failed reads refuse.
    Reads (order_snapshot) are permitted during proof; the mutation itself
    must never run when proof fails.
    """
    from backend.broker_api.orders import OrdersService

    strategy_run_id = str(run["strategy_run_id"])
    account_id = str(run["account_scope"])
    target = str(order_id or "").strip()

    def _conflict() -> HTTPException:
        return HTTPException(
            status_code=409,
            detail={
                "rejection_reason": "ORDER_OWNERSHIP_CONFLICT",
                "strategy_run_id": strategy_run_id,
                "order_id": target,
            },
        )

    def _not_found() -> HTTPException:
        return HTTPException(status_code=404, detail="Order not found for strategy run")

    ownership = await _repo(request).get_live_order_ownership(account_id=account_id, broker_order_id=target)
    if ownership["status"] == "conflict":
        raise _conflict()                                                    # precedence 1
    if ownership["status"] == "owned":
        if ownership["strategy_run_id"] == strategy_run_id:
            return                                                            # precedence 2
        raise _not_found()                                                    # precedence 3 — STOP

    # precedence 4: target unowned — authoritative broker-parent proof only.
    if parent_order_id:
        parent = str(parent_order_id).strip()
        parent_ownership = await _repo(request).get_live_order_ownership(account_id=account_id, broker_order_id=parent)
        if parent_ownership["status"] == "conflict":
            raise _conflict()
        if parent_ownership["status"] == "owned" and parent_ownership["strategy_run_id"] == strategy_run_id:
            kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
            corr_id = f"worker-order-ownership-{uuid.uuid4()}"
            orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
            try:
                snapshot = await asyncio.to_thread(orders_service.order_snapshot, kite, target, corr_id)
                payload = _serialize_model(snapshot) if not isinstance(snapshot, dict) else dict(snapshot)
            except Exception:
                raise _not_found()                                            # failed read refuses
            if not isinstance(payload, dict):
                raise _not_found()                                            # malformed read refuses
            returned_order_id = str(payload.get("order_id") or "").strip()
            returned_parent = str(payload.get("parent_order_id") or "").strip()
            if returned_order_id == target and returned_parent == parent:
                return                                                        # authoritative child relationship proven
            # malformed, inconsistent, or missing fields: refuse safely.
            raise _not_found()

    raise _not_found()

def _finished_live_exit(repo, run, exit_state):
    """Classify a previous basket from account-scoped durable evidence."""
    refs = exit_state.get("order_refs") or {}
    results = {row["index"]: row for row in (exit_state.get("order_result") or {}).get("results", [])}
    orders = exit_state.get("orders") or []
    if not orders:
        return None
    statuses = set()
    cancelled_remainders = {}
    try:
        with repo.session_factory() as db:
            for index, order in enumerate(orders):
                result = results.get(index, {})
                ref = refs.get(str(index)) or (order.get("attribution") or {}).get("client_order_ref")
                oid = result.get("order_id")
                key = exit_state.get("idempotency_key")
                rows = db.execute(text("""
                    SELECT DISTINCT c.claim_id, c.state, c.broker_status, c.filled_quantity,
                           c.fills_accounted_quantity,
                           ARRAY(
                               SELECT p.latest_status FROM kite_write_claim_orders o
                               JOIN order_state_projection p
                                 ON p.account_id = o.account_id AND p.order_id = o.broker_order_id
                               WHERE o.claim_id = c.claim_id
                           ) AS physical_statuses
                    FROM kite_write_claims c
                    WHERE c.account_id = :account AND (
                        c.client_order_ref = COALESCE(:ref, (
                            SELECT i.client_order_ref FROM live_order_intents i
                            WHERE i.account_id = :account AND i.strategy_run_id = :run
                              AND i.idempotency_key = :leg_key
                        ))
                        OR c.broker_order_id = :oid
                        OR EXISTS (SELECT 1 FROM kite_write_claim_orders o WHERE o.claim_id = c.claim_id
                                   AND o.broker_order_id = :oid)
                    )
                """), {"account": run["account_scope"], "run": run["strategy_run_id"],
                        "ref": ref, "leg_key": f"{key}:{index}" if key else None, "oid": oid}).mappings().all()
                if not rows and result.get("not_sent") is True and not oid:
                    intent = db.execute(text("""
                        SELECT 1 FROM live_order_intents WHERE account_id = :account AND strategy_run_id = :run
                        AND (client_order_ref = :ref OR idempotency_key = :leg_key) LIMIT 1
                    """), {"account": run["account_scope"], "run": run["strategy_run_id"],
                            "ref": ref, "leg_key": f"{key}:{index}" if key else None}).first()
                    if not intent:
                        continue
                if len(rows) != 1:
                    return None
                row = rows[0]
                if row["state"] in {"rejected", "not_sent"}:
                    statuses.add(row["state"].upper())
                elif row["state"] == "terminal" and row["filled_quantity"] == row["fills_accounted_quantity"]:
                    leg_statuses = set(row["physical_statuses"] or [row["broker_status"]])
                    statuses.update(leg_statuses)
                    if leg_statuses.intersection({"CANCELLED", "CANCELED", "LAPSED"}):
                        coordinate = tuple(order[key] for key in ("exchange", "tradingsymbol", "product"))
                        amount = max(0, int(order["quantity"]) - row["filled_quantity"])
                        cancelled_remainders[coordinate] = amount if order["transaction_type"] == "SELL" else -amount
                else:
                    return None
        return statuses, cancelled_remainders
    except Exception:
        return None


async def _exit_live_worker_run(*, request: Request, token: WorkerToken, run: Dict[str, Any], payload: WorkerExitRequest, automatic: bool = False) -> Dict[str, Any]:
    from backend.broker_api.orders import BasketOrderRequest, OrdersService

    strategy_run_id = str(run["strategy_run_id"])
    if str(run.get("status") or "") == "closed":
        return {"mode": "live", "status": "closed", "message": "Live worker run is already closed", "run": run}

    account_id = str(run["account_scope"])
    repo = _repo(request)
    live_exit_state = dict((run.get("runtime_state") or {}).get("live_exit") or {})
    previous_orders = live_exit_state.get("orders") or []
    retry_indexes = list(live_exit_state.get("retryable_order_indexes") or [])
    replay = {
        "mode": "live", "status": str(run.get("status") or "exiting"),
        "message": "Live exit has no further legs proven safe to submit for this pass",
        "run": run, "exit": live_exit_state,
    }
    restart = bool(live_exit_state and not retry_indexes and not payload.dry_run)
    cancelled_remainders = {}
    if restart:
        finished = await asyncio.to_thread(_finished_live_exit, repo, run, live_exit_state)
        if finished is None:
            return replay
        statuses, cancelled_remainders = finished
        if automatic and "REJECTED" in statuses:
            return replay
    kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-live-exit-{uuid.uuid4()}"
    refresh_result = await _refresh_live_account_state(kite=kite, account_id=account_id, corr_id=corr_id)
    legs = await _live_run_legs(request, run)
    # Retry sizing may cap a leg below its book quantity. Preserve the full
    # book snapshot for comparison at the writer, before applying those caps.
    planned_legs = [dict(leg) for leg in legs]

    if restart and automatic and legs:
        if not cancelled_remainders:
            return replay
        retry_legs = []
        for leg in legs:
            coordinate = tuple(leg[key] for key in ("exchange", "tradingsymbol", "product"))
            remainder = cancelled_remainders.get(coordinate, 0)
            quantity = int(leg["net_quantity"])
            if quantity * remainder > 0:
                retry_legs.append({**leg, "net_quantity": max(quantity, remainder) if quantity < 0
                                   else min(quantity, remainder)})
        if not retry_legs:
            return replay
        legs = retry_legs
        if int(live_exit_state.get("round") or 1) >= 3:
            if not live_exit_state.get("remainder_alerted"):
                updated = await repo.update_live_exit_attempt(
                    strategy_run_id, "exiting", expected=live_exit_state,
                    state_patch={"live_exit": {**live_exit_state, "remainder_alerted": True}},
                )
                if updated:
                    from backend.platform.owner_alerts import alert_owner_nowait

                    remainder = ", ".join(f"{leg['tradingsymbol']} {abs(leg['net_quantity'])}" for leg in legs)
                    alert_owner_nowait(
                        key=f"worker-exit-remainder:{strategy_run_id}",
                        title="Worker exit still has an open position",
                        message=f"Run {strategy_run_id} still has {remainder} after three exit attempts. Check and close the remainder in Kite.",
                    )
            return replay

    if not legs:
        attribution_refs = await _worker_run_live_attribution_refs(request, run)
        broker_positions = await _repo(request).list_live_strategy_broker_positions(
            strategy_run_id=strategy_run_id,
            account_id=account_id,
        )
        if not broker_positions:
            broker_positions = await _live_broker_positions_for_attribution(
                request,
                kite=kite,
                corr_id=corr_id,
                refs=attribution_refs,
            )
        if broker_positions:
            return {
                "mode": "live",
                "status": "deferred",
                "deferred": True,
                "message": "Live exit attribution is still synchronizing; broker exposure exists so the run cannot be marked flat yet",
                "broker_positions": broker_positions,
                "refresh": refresh_result,
                "run": run,
            }
        updated = await _repo(request).update_run_status(
            strategy_run_id,
            "closed",
            state_patch={
                "exit_reason": payload.reason or "live_worker_flat",
                "live_exit_finalized_at": _utcnow().isoformat(),
                "live_exit_flat_confirmation": {"source": "live_order_attribution", "refresh": refresh_result},
            },
        )
        return {"mode": "live", "status": "closed", "message": "Live worker run is already flat", "run": updated}

    retrying = bool(live_exit_state and retry_indexes and not payload.dry_run)
    if retrying:
        current_legs = {
            (leg["exchange"], leg["tradingsymbol"], leg["product"]): leg for leg in legs
        }
        retry_legs = []
        selected_indexes = []
        for index in retry_indexes:
            previous = previous_orders[index]
            leg = current_legs.get((previous["exchange"], previous["tradingsymbol"], previous["product"]))
            if not leg:
                continue
            quantity = int(leg["net_quantity"])
            if quantity == 0 or (quantity > 0) != (previous["transaction_type"] == "SELL"):
                continue
            cap = int(previous["quantity"])
            retry_legs.append({**leg, "net_quantity": max(quantity, -cap) if quantity < 0 else min(quantity, cap)})
            selected_indexes.append(index)
        if not retry_legs:
            return replay
        legs = retry_legs
        attempt = int(live_exit_state.get("attempt") or 1) + 1
        exit_idempotency_key = f"live-exit-retry:{live_exit_state['attempt_id']}:{attempt}"
    else:
        attempt = 1
        selected_indexes = list(range(len(legs)))
        exit_idempotency_key = _live_exit_idempotency_key(
            strategy_run_id=strategy_run_id, legs=legs, supplied_key=payload.idempotency_key,
        )
    attempt_id = live_exit_state["attempt_id"] if retrying else uuid.uuid4().hex
    if restart:
        exit_idempotency_key = f"live-exit:{attempt_id}"
    _validate_live_exit_legs(legs, reconciliation_detail=_exit_reconciliation_detail(request, account_id))
    # Legacy run legs carry the broker symbol, without instrument type.
    options = {
        (leg["exchange"], leg["tradingsymbol"], leg["product"]) for leg in legs
        if leg["exchange"] in {"NFO", "BFO"} and leg["tradingsymbol"].endswith(("CE", "PE"))
    }
    if options:
        await asyncio.to_thread(_check_worker_option_ownership, repo, strategy_run_id, account_id, options)

    attribution = _live_attribution_for_worker_intent(
        token=token,
        run=run,
        request=WorkerIntentRequest(
            intent_type="place_basket",
            idempotency_key=exit_idempotency_key,
            payload={},
            metadata={"exit_reason": payload.reason or "live_worker_exit"},
        ),
    )
    orders = _live_exit_orders_from_legs(legs, attribution)
    planned_exit = {
        "idempotency_key": exit_idempotency_key,
        "reason": payload.reason or "live_worker_exit",
        "dry_run": payload.dry_run,
        "planned_at": _utcnow().isoformat(),
        "legs": legs,
        "orders": orders,
        "refresh": refresh_result,
    }

    if payload.dry_run:
        return {"mode": "live", "status": "dry_run", "message": "Live exit dry run built without placing broker orders", "exit": planned_exit}

    order_refs = dict(live_exit_state.get("order_refs") or {}) if retrying else {}
    for index, order in zip(selected_indexes, orders):
        ref = "KW" + hashlib.sha256(f"{attempt_id}:{attempt}:{index}".encode()).hexdigest()[:18].upper()
        order["attribution"]["client_order_ref"] = ref
        order_refs[str(index)] = ref
    previous_result = (live_exit_state.get("order_result") or {}) if retrying else {}
    if retrying:
        planned_exit = {**live_exit_state, "refresh": refresh_result}
    planned_exit = {
        **planned_exit,
        "attempt_id": attempt_id,
        "attempt": attempt,
        "round": int(live_exit_state.get("round") or 1) + 1 if restart else int(live_exit_state.get("round") or 1),
        "attempted_at": _utcnow().isoformat(),
        "retryable_order_indexes": [],
        "order_refs": order_refs,
        "remainder_alerted": bool(live_exit_state.get("remainder_alerted")),
        "order_result": {**previous_result, "results": [
            row for row in previous_result.get("results", []) if row["index"] not in selected_indexes
        ]},
    }
    # Commit the in-flight decision before handing any leg to the writer.
    req = BasketOrderRequest.model_validate({"orders": orders, "all_or_none": False, "dry_run": False})
    claimed = await repo.update_live_exit_attempt(
        strategy_run_id, "exiting", expected=live_exit_state,
        state_patch={"live_exit": planned_exit, "exit_reason": planned_exit["reason"]},
    )
    if claimed is None:
        current = await repo.get_run(strategy_run_id)
        return {**replay, "status": str((current or run).get("status")), "run": current or run,
                "exit": ((current or run).get("runtime_state") or {}).get("live_exit") or {}}

    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    worker_session_id = f"worker:{token.token_id}:{strategy_run_id}:exit"

    async def before_send(index, order):
        from backend.broker_api.orders.exit_preflight import check_exit_at_handoff
        from backend.broker_api.orders.writer import OrderNotSent

        key = order.exchange.value, order.tradingsymbol, order.product.value

        def matching(rows):
            matches = [leg for leg in rows if (leg["exchange"], leg["tradingsymbol"], leg["product"]) == key]
            if len(matches) != 1:
                raise OrderNotSent(409, "EXIT_BOOK_CHANGED")
            return matches[0]

        try:
            current = await repo.get_run(strategy_run_id)
            state = (current.get("runtime_state") or {}).get("live_exit") or {}
            if (current.get("status") != "exiting" or current.get("account_scope") != account_id
                    or (state.get("order_refs") or {}).get(str(selected_indexes[index]))
                    != (order.attribution or {}).get("client_order_ref")):
                raise OrderNotSent(409, "EXIT_ATTEMPT_CHANGED")
            frozen = matching(planned_legs)
            live = matching(await _live_run_legs(request, current))
            if any(live[field] != frozen[field] for field in ("instrument_token", "net_quantity")):
                raise OrderNotSent(409, "EXIT_BOOK_CHANGED")
            if key in options:
                await asyncio.to_thread(_check_worker_option_ownership, repo, strategy_run_id, account_id, {key})
            positions, _ = await check_exit_at_handoff(
                repo.session_factory, kite, account_id, order, instrument_token=frozen["instrument_token"],
            )
            if positions[key].quantity != frozen["broker_net_quantity"]:
                raise OrderNotSent(409, "EXIT_POSITION_CHANGED")
            if key not in options:
                from backend.execution.reduction.positions import peer_quantity

                peers = await asyncio.to_thread(peer_quantity, repo.session_factory, account_id, key,
                                                order.transaction_type.value, run_id=strategy_run_id)
                if abs(positions[key].quantity) < order.quantity + peers:
                    raise OrderNotSent(409, "PEER_INVENTORY_RESERVED")
        except OrderNotSent:
            raise
        except HTTPException as exc:
            raise OrderNotSent(409, exc.detail) from exc
        except Exception as exc:
            raise OrderNotSent(409, "EXIT_EVIDENCE_UNAVAILABLE") from exc

    result = await orders_service.place_basket(
        kite,
        req,
        corr_id,
        session_id=worker_session_id,
        idempotency_key=exit_idempotency_key,
        response=Response(), purpose="other", priority="reduction", claim_source="worker_exit",
        before_send=before_send,
    )
    result_payload = result.model_dump(mode="json")
    prior_results = previous_result.get("results", [])
    results = {row["index"]: dict(row) for row in prior_results}
    for index in selected_indexes:
        results.pop(index, None)
    retryable = [index for index in retry_indexes if index not in selected_indexes]
    for row in result_payload.get("results", []):
        index = row.get("index")
        if type(index) is not int or not 0 <= index < len(selected_indexes):
            continue
        original_index = selected_indexes[index]
        results[original_index] = {**row, "index": original_index}
    for index in selected_indexes:
        row = results.get(index, {})
        if row.get("status") == "failed" and not row.get("order_id") and row.get("not_sent") is True:
            retryable.append(index)
    if retrying:
        accepted = sum(bool(row.get("order_id")) for row in results.values())
        result_payload = {
            **result_payload,
            "status": "success" if accepted == len(previous_orders) else "partial" if accepted else "failed",
            "results": [results[index] for index in sorted(results)],
            "errors": [
                {"index": index, "tradingsymbol": row.get("tradingsymbol"), "error": row.get("error")}
                for index, row in sorted(results.items()) if row.get("error")
            ],
        }
    submitted_exit = {
        **planned_exit, "submitted_at": _utcnow().isoformat(), "order_result": result_payload,
        "retryable_order_indexes": sorted(retryable),
    }
    updated = await repo.update_live_exit_attempt(
        strategy_run_id, "exiting", expected=planned_exit, state_patch={"live_exit": submitted_exit},
    )
    if updated is None:
        current = await repo.get_run(strategy_run_id)
        return {**replay, "run": current or run, "result": result_payload}

    post_refresh = await _refresh_live_account_state(kite=kite, account_id=account_id, corr_id=corr_id)
    remaining_legs = await _live_run_legs(request, run)
    exit_patch = {"live_exit": {**submitted_exit, "post_submit_refresh": post_refresh, "remaining_legs": remaining_legs}}
    if not remaining_legs:
        exit_patch.update(
            live_exit_finalized_at=_utcnow().isoformat(),
            live_exit_flat_confirmation={"source": "live_order_attribution", "refresh": post_refresh},
        )
    updated = await repo.update_live_exit_attempt(
        strategy_run_id, "exiting" if remaining_legs else "closed", expected=submitted_exit, state_patch=exit_patch,
    ) or await repo.get_run(strategy_run_id)
    return {
        "mode": "live",
        "status": str((updated or run).get("status") or "exiting"),
        "result": result_payload,
        "remaining_legs": remaining_legs,
        "run": updated,
    }


async def _place_bracket_entry(
    *,
    request: Request,
    token: WorkerToken,
    run: Dict[str, Any],
    bracket_intent_id: str,
    entry_order: Dict[str, Any],
    idempotency_key: str,
) -> Dict[str, Any]:
    from backend.broker_api.orders import OrdersService, PlaceOrderRequest

    metadata = dict(run.get("metadata") or {})
    attribution = build_execution_attribution(
        execution_mode="live",
        strategy_run_id=str(run["strategy_run_id"]),
        strategy_family=str(metadata.get("strategy_family") or "indicator_strategy"),
        strategy_name=str(metadata.get("strategy_name") or run.get("template_id") or run["strategy_run_id"]),
        account_ref=str(run["account_scope"]),
        entry_surface="worker_bracket",
        source="algo_worker_bracket",
        idempotency_key=idempotency_key,
        metadata={
            "token_id": token.token_id,
            "template_id": run.get("template_id"),
            "bracket_intent_id": bracket_intent_id,
        },
        extras={"bracket_intent_id": bracket_intent_id},
    )
    attribution["bracket_intent_id"] = bracket_intent_id
    order_payload = _inject_live_attribution(dict(entry_order or {}), attribution)
    req = PlaceOrderRequest.model_validate(order_payload)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-bracket-entry-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    purpose, = await _live_leg_purposes(request, run, [req.model_dump(mode="json")])
    result = await orders_service.place_order(
        kite,
        req,
        corr_id,
        idempotency_key=idempotency_key,
        session_id=f"backend:bracket:{bracket_intent_id}",
        response=Response(), purpose=purpose,
        priority="reduction" if purpose == "other" else "normal", claim_source="worker_bracket_entry",
        **({"before_send": partial(_check_worker_reduction, request, run, kite, req)} if purpose == "other" else {}),
    )
    return {
        "order_id": str(result.order_id),
        "idempotency_key": idempotency_key,
    }

async def list_worker_orders(request: Request, strategy_run_id: str):
    from backend.broker_api.orders import OrdersService

    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    _require_live_run(run, feature="Order inspection")
    attribution_refs = await _worker_run_live_attribution_refs(request, run)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-orders-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    orders = await asyncio.to_thread(orders_service.orders, kite, corr_id)
    serialized = [_serialize_model(order) for order in orders]
    filtered = [order for order in serialized if _payload_matches_worker_run(order, strategy_run_id, attribution_refs)]
    return {"strategy_run_id": strategy_run_id, "orders": filtered}

async def list_worker_trades(request: Request, strategy_run_id: str):
    from backend.broker_api.orders import OrdersService

    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    _require_live_run(run, feature="Trade inspection")
    attribution_refs = await _worker_run_live_attribution_refs(request, run)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-trades-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    trades = await asyncio.to_thread(orders_service.trades, kite, corr_id)
    serialized = [_serialize_model(trade) for trade in trades]
    filtered = [trade for trade in serialized if _payload_matches_worker_run(trade, strategy_run_id, attribution_refs)]
    return {"strategy_run_id": strategy_run_id, "trades": filtered}

async def get_worker_order(request: Request, order_id: str, strategy_run_id: str):
    from backend.broker_api.orders import OrdersService

    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    _require_live_run(run, feature="Order inspection")
    attribution_refs = await _worker_run_live_attribution_refs(request, run)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-order-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    order = await asyncio.to_thread(orders_service.order_snapshot, kite, order_id, corr_id)
    payload = _serialize_model(order)
    if not _payload_matches_worker_run(payload, strategy_run_id, attribution_refs):
        raise HTTPException(status_code=404, detail="Order not found for strategy run")
    return {"strategy_run_id": strategy_run_id, "order": payload}

async def get_worker_order_history(request: Request, order_id: str, strategy_run_id: str):
    from backend.broker_api.orders import OrdersService

    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    _require_live_run(run, feature="Order inspection")
    attribution_refs = await _worker_run_live_attribution_refs(request, run)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-order-history-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    history = await asyncio.to_thread(orders_service.order_history, kite, order_id, corr_id)
    entries = [_serialize_model(item) for item in history]
    if not entries or not any(_payload_matches_worker_run(item, strategy_run_id, attribution_refs) for item in entries):
        raise HTTPException(status_code=404, detail="Order not found for strategy run")
    return {"strategy_run_id": strategy_run_id, "order_id": order_id, "history": entries}

async def cancel_worker_order(request: Request, order_id: str, payload: WorkerOrderActionRequest):
    from backend.broker_api.orders import OrdersService

    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(payload.strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await enforce_hosted_attempt_authority(request, token, run)
    assert_hosted_discretionary_mutation_allowed(run, operation="order:cancel")
    _require_live_run(run, feature="Order cancellation")
    await _require_worker_order_ownership(request, run, order_id, payload.parent_order_id)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-cancel-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    result = await orders_service.cancel_order(
        kite,
        payload.variety or "regular",
        order_id,
        corr_id,
        parent_order_id=payload.parent_order_id,
    )
    return {"strategy_run_id": payload.strategy_run_id, "order_id": order_id, "result": _serialize_model(result)}

async def modify_worker_order(request: Request, order_id: str, payload: WorkerOrderModifyRequest):
    from backend.broker_api.orders import OrdersService

    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(payload.strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await enforce_hosted_attempt_authority(request, token, run)
    assert_hosted_discretionary_mutation_allowed(run, operation="order:modify")
    _require_live_run(run, feature="Order modification")
    await _require_worker_order_ownership(request, run, order_id, payload.parent_order_id)
    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("x-correlation-id") or f"algo-worker-modify-{uuid.uuid4()}"
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    result = await orders_service.modify_order(
        kite,
        payload.variety or "regular",
        order_id,
        payload.to_modify_request(),
        corr_id,
        parent_order_id=payload.parent_order_id,
    )
    return {"strategy_run_id": payload.strategy_run_id, "order_id": order_id, "result": _serialize_model(result)}

async def preview_worker_order(request: Request, strategy_run_id: str, payload: WorkerOrderPreviewRequest):
    from backend.broker_api.orders import OrdersService, PlaceOrderRequest
    from backend.execution_accounting.kite_costs import build_live_order_cost_contract

    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    if str(run.get("execution_mode") or "").lower() != "live":
        raise HTTPException(status_code=409, detail="Order preview is only required for live runs")

    kite = await asyncio.to_thread(_load_live_kite_for_account, str(run["account_scope"]))
    order_payload = dict(payload.order or {})
    attribution = _live_attribution_for_worker_intent(
        token=token,
        run=run,
        request=WorkerIntentRequest(
            intent_type="place_order",
            idempotency_key=payload.idempotency_key or f"preview:{strategy_run_id}",
            payload={},
            metadata=payload.metadata or {},
        ),
    )
    req = PlaceOrderRequest.model_validate(_inject_live_attribution(order_payload, attribution))
    orders_service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()
    cost_contract = build_live_order_cost_contract(
        kite=kite,
        orders_service=orders_service,
        order=req.model_dump(exclude_none=True),
        corr_id=f"preview-{strategy_run_id}",
    )
    return {
        "strategy_run_id": strategy_run_id,
        "mode": "live",
        "preview": {
            "intent_type": "place_order",
            "order": req.model_dump(mode="json", exclude_none=True),
            "cost_contract": cost_contract.journal_payload(),
        },
    }

async def preview_worker_basket(request: Request, strategy_run_id: str, payload: WorkerBasketPreviewRequest):
    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    if str(run.get("execution_mode") or "").lower() != "live":
        raise HTTPException(status_code=409, detail="Basket preview is only required for live runs")
    preview = await _submit_live_worker_intent(
        request=request,
        token=token,
        run=run,
        payload=WorkerIntentRequest(
            intent_type="place_basket",
            idempotency_key=payload.idempotency_key or f"preview:{strategy_run_id}:basket",
            payload={"basket": {"orders": payload.orders, "all_or_none": payload.all_or_none, "dry_run": True}},
            metadata=payload.metadata or {},
        ),
    )
    return {"strategy_run_id": strategy_run_id, "mode": "live", "preview": preview}

async def create_worker_bracket(request: Request, strategy_run_id: str, payload: WorkerBracketCreateRequest):
    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await enforce_hosted_attempt_authority(request, token, run)
    assert_hosted_discretionary_mutation_allowed(run, operation="brackets:create")
    _require_live_run(run, feature="Bracket intents")
    await require_active_worker_run_session(request, run)

    bracket_intent_id = f"brk_{uuid.uuid4().hex}"
    idempotency_key = str(payload.idempotency_key or f"bracket:{bracket_intent_id}:entry:1")
    if not idempotency_key.startswith("bracket:"):
        idempotency_key = f"bracket:{bracket_intent_id}:entry:1"

    db = SessionLocal()
    try:
        intent = bracket_runtime_store.create_bracket_intent(
            db,
            strategy_run_id=strategy_run_id,
            account_id=str(run.get("account_scope") or ""),
            config={
                "entry": dict(payload.entry_order or {}),
                "stoploss": dict(payload.stoploss or {}),
                "target": dict(payload.target or {}),
            },
            metadata={"created_by": "worker", **dict(payload.metadata or {})},
            bracket_intent_id=bracket_intent_id,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    try:
        entry_result = await _place_bracket_entry(
            request=request,
            token=token,
            run=run,
            bracket_intent_id=bracket_intent_id,
            entry_order=dict(payload.entry_order or {}),
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        db = SessionLocal()
        try:
            bracket_runtime_store.update_bracket_status(
                db,
                bracket_intent_id=bracket_intent_id,
                status="failed",
                action_required=False,
                action_reason="entry_submit_failed",
                metadata_patch={"entry_error": str(exc)},
            )
            db.commit()
        finally:
            db.close()
        raise

    db = SessionLocal()
    try:
        bracket_runtime_store.update_bracket_status(
            db,
            bracket_intent_id=bracket_intent_id,
            status="entry_working",
            action_required=False,
            action_reason=None,
            metadata_patch={"entry_result": dict(entry_result)},
        )
        latest = bracket_runtime_store.get_bracket_intent(db, strategy_run_id=strategy_run_id, bracket_intent_id=bracket_intent_id)
        if latest:
            cfg = dict(latest.get("config") or {})
            cfg.setdefault("entry", {})["broker_order_id"] = entry_result.get("order_id")
            db.execute(
                text(
                    """
                    UPDATE public.bracket_intents
                    SET config_json = :config_json,
                        updated_at = NOW()
                    WHERE bracket_intent_id = :bracket_intent_id
                    """
                ),
                {"bracket_intent_id": bracket_intent_id, "config_json": _json_dumps(cfg)},
            )
        db.commit()
    finally:
        db.close()

    db = SessionLocal()
    try:
        current = bracket_runtime_store.get_bracket_intent(db, strategy_run_id=strategy_run_id, bracket_intent_id=bracket_intent_id)
    finally:
        db.close()
    return {
        "strategy_run_id": strategy_run_id,
        "bracket_intent_id": bracket_intent_id,
        "status": str((current or {}).get("status") or "entry_working"),
        "action_required": bool((current or {}).get("action_required")),
        "action_reason": (current or {}).get("action_reason"),
        "entry_result": entry_result,
    }

async def list_worker_brackets(request: Request, strategy_run_id: str, limit: int = Query(50, ge=1, le=200)):
    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    _require_live_run(run, feature="Bracket intents")
    db = SessionLocal()
    try:
        rows = bracket_runtime_store.list_bracket_intents_for_run(db, strategy_run_id=strategy_run_id, limit=limit)
    finally:
        db.close()
    return {"strategy_run_id": strategy_run_id, "brackets": rows}

async def get_worker_bracket(request: Request, strategy_run_id: str, bracket_intent_id: str):
    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    _require_live_run(run, feature="Bracket intents")
    db = SessionLocal()
    try:
        row = bracket_runtime_store.get_bracket_intent(db, strategy_run_id=strategy_run_id, bracket_intent_id=bracket_intent_id)
        if not row:
            raise HTTPException(status_code=404, detail="Bracket intent not found")
    finally:
        db.close()
    return row

async def cancel_worker_bracket(request: Request, strategy_run_id: str, bracket_intent_id: str):
    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await enforce_hosted_attempt_authority(request, token, run)
    assert_hosted_discretionary_mutation_allowed(run, operation="brackets:cancel")
    _require_live_run(run, feature="Bracket intents")
    await require_active_worker_run_session(request, run)

    db = SessionLocal()
    try:
        updated = bracket_runtime_store.request_cancel_bracket(
            db,
            strategy_run_id=strategy_run_id,
            bracket_intent_id=bracket_intent_id,
        )
        db.commit()
    except KeyError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Bracket intent not found")
    finally:
        db.close()
    return {
        "strategy_run_id": strategy_run_id,
        "bracket_intent_id": bracket_intent_id,
        "status": str(updated.get("status") or "cancelling"),
        "action_required": bool(updated.get("action_required")),
        "action_reason": updated.get("action_reason"),
    }

async def submit_worker_intent(request: Request, strategy_run_id: str, payload: WorkerIntentRequest):
    token = await require_worker_token(request)
    _require_action(token, "intents:submit")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await enforce_hosted_attempt_authority(request, token, run)
    await require_active_worker_run_session(request, run)
    if str(run.get("status") or "open") != "open":
        raise HTTPException(status_code=409, detail="Worker intents can only be submitted for open strategy runs")
    mode = str(run.get("execution_mode") or "").lower()
    _require_v1_mode(mode)
    # Discretionary exposure changes on a HOSTED run belong to the governed
    # execution-request contract, never to the raw order surface. A dry-run
    # intent mutates nothing, so it stays permitted; external runs return from
    # this guard unchanged.
    if mode != "dry_run":
        assert_hosted_discretionary_mutation_allowed(run, operation=f"intent:{payload.intent_type}")
    if mode not in token.allowed_modes:
        raise HTTPException(status_code=403, detail="Worker token cannot submit intents for this execution mode")

    existing = await _repo(request).get_intent_result(strategy_run_id, payload.idempotency_key)
    if existing is not None:
        return {"status": "deduped", "result": existing}

    if payload.safety_token:
        await validate_worker_run_safety_token(
            request,
            strategy_run_id,
            payload.safety_token,
            run=run,
        )

    result: Dict[str, Any]
    if mode == "dry_run":
        attribution = build_execution_attribution(
            execution_mode="dry_run",
            strategy_run_id=str(run["strategy_run_id"]),
            strategy_family=str((run.get("metadata") or {}).get("strategy_family") or "indicator_strategy"),
            strategy_name=str((run.get("metadata") or {}).get("strategy_name") or run.get("template_id") or run["strategy_run_id"]),
            account_ref=str(run.get("account_scope") or ""),
            entry_surface=str((run.get("metadata") or {}).get("entry_surface") or "algo_worker"),
            source="algo_worker",
            idempotency_key=payload.idempotency_key,
            metadata=payload.metadata,
            extras={
                "token_id": token.token_id,
                "template_id": run.get("template_id"),
                "strategy_id": str(run["strategy_run_id"]),
                "option_strategy_id": str(run["strategy_run_id"]),
            },
        )
        result = {
            "mode": "dry_run",
            "status": "validated",
            "intent_type": payload.intent_type,
            "mutated_state": False,
            "payload": payload.payload,
            "attribution": attribution,
        }
    elif mode == "live":
        result = await _submit_live_worker_intent(request=request, token=token, run=run, payload=payload)
    else:
        paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
        if paper_runtime_service is None:
            raise HTTPException(status_code=503, detail="Paper runtime is not available")
        attribution = _paper_attribution_for_worker_intent(token=token, run=run, request=payload)
        if payload.intent_type == "place_order":
            result = await paper_runtime_service.place_order(
                account_scope=str(run["account_scope"]),
                order_payload=payload.payload.get("order") or payload.payload,
                attribution=attribution,
            )
        elif payload.intent_type == "place_basket":
            result = await paper_runtime_service.place_basket(
                account_scope=str(run["account_scope"]),
                basket_payload=payload.payload.get("basket") or payload.payload,
                attribution=attribution,
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported intent_type '{payload.intent_type}'")

    if mode == "live" and payload.intent_type == "place_basket":
        return {"status": "accepted", "result": result}

    stored = await _repo(request).save_intent_result(
        token_id=token.token_id,
        strategy_run_id=strategy_run_id,
        request=payload,
        status=str(result.get("status") or "accepted"),
        result=result,
    )
    return {"status": "accepted", "result": stored}

async def list_worker_baskets(
    request: Request,
    strategy_run_id: str,
    limit: int = Query(100, ge=1, le=500),
):
    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)

    def _load() -> List[Dict[str, Any]]:
        db = SessionLocal()
        try:
            return basket_execution_store.list_baskets_for_run(db, strategy_run_id=strategy_run_id, limit=limit)
        finally:
            db.close()

    baskets = await asyncio.to_thread(_load)
    return {"strategy_run_id": strategy_run_id, "baskets": baskets}

async def get_worker_basket(request: Request, strategy_run_id: str, basket_execution_id: str):
    token = await require_worker_token(request)
    _require_action(token, "runs:read")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)

    def _load() -> Optional[Dict[str, Any]]:
        db = SessionLocal()
        try:
            return basket_execution_store.get_basket_for_run(
                db,
                strategy_run_id=strategy_run_id,
                basket_execution_id=basket_execution_id,
            )
        finally:
            db.close()

    basket = await asyncio.to_thread(_load)
    if basket is None:
        raise HTTPException(status_code=404, detail="Basket execution not found")
    return basket

async def exit_worker_run(request: Request, strategy_run_id: str, payload: WorkerExitRequest):
    token = await require_worker_token(request)
    _require_action(token, "runs:exit")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await enforce_hosted_attempt_authority(request, token, run)
    await require_active_worker_run_session(request, run)
    mode = str(run.get("execution_mode") or "").lower()
    _require_v1_mode(mode)
    if mode == "dry_run":
        updated = await _repo(request).update_run_status(strategy_run_id, "closed", state_patch={"exit_reason": payload.reason or "dry_run_exit"})
        return {"mode": "dry_run", "status": "closed", "run": updated}
    # A hosted flatten places real closing orders, so it is a governed action:
    # the child asks for it through the execution-request contract (the plan
    # lanes already express square-off/exit plans), and the platform's own
    # stale-exit policy keeps running outside the child token.
    assert_hosted_discretionary_mutation_allowed(run, operation="runs:exit")
    if mode == "live":
        return await _exit_live_worker_run(request=request, token=token, run=run, payload=payload)

    paper_runtime_service = getattr(request.app.state, "paper_runtime_service", None)
    if paper_runtime_service is None:
        raise HTTPException(status_code=503, detail="Paper runtime is not available")
    result = await paper_runtime_service.exit_strategy(account_scope=str(run["account_scope"]), strategy_id=strategy_run_id)
    result_status = str(result.get("status") or "success").lower()
    if result_status in {"success", "closed", "noop"}:
        updated = await _repo(request).update_run_status(strategy_run_id, "closed", state_patch={"exit_result": result, "exit_reason": payload.reason})
        return {"mode": "paper", "status": "closed", "result": result, "run": updated}
    updated = await _repo(request).update_run_status(strategy_run_id, str(run.get("status") or "open"), state_patch={"exit_result": result, "exit_reason": payload.reason})
    return {"mode": "paper", "status": result_status, "result": result, "run": updated}


async def report_worker_run_progress(request: Request, strategy_run_id: str, payload: WorkerProgressRequest):
    """Accept a child-authenticated progress marker for a hosted attempt.

    The note is length-bounded but not persisted; only the arrival time is
    recorded. Progress requires a live attempt, a matching session nonce and the
    child token's ``runs:progress`` action. It is the *only* writer of
    ``last_progress_at`` — the supervisor heartbeat never writes it.
    """
    token = await require_worker_token(request)
    _require_action(token, "runs:progress")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    await require_active_worker_run_session(request, run)
    result = await record_hosted_progress(request, token, run)
    return {"status": "ok", "strategy_run_id": strategy_run_id, "recorded": result["updated"]}


async def notify_worker_run(request: Request, strategy_run_id: str, payload: WorkerRunNotifyRequest):
    """Enqueue a run-scoped notification from a hosted child.

    Authorization is the hosted strategy's **app owner** (derived from the
    persisted job, never the account scope or the worker token). Requires the
    ``notifications:publish`` action, a live hosted attempt and the session
    nonce. Unknown/unauthorized/disabled channels are explicit errors and no
    partial write occurs; provider acceptance is not confirmed receipt, and a
    notification outcome never authorizes trading.
    """
    from backend.notifications.repository import RunNotificationError, SqlAlchemyNotificationRepository

    token = await require_worker_token(request)
    _require_action(token, "notifications:publish")
    run = await _repo(request).get_run(strategy_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)
    job = await hosted_job_for_run(request, run)
    if job is None:
        raise HTTPException(
            status_code=403,
            detail={"rejection_reason": "HOSTED_NOTIFY_UNSUPPORTED", "strategy_run_id": strategy_run_id},
        )
    await enforce_hosted_attempt_authority(request, token, run)
    await require_active_worker_run_session(request, run)

    repository = getattr(request.app.state, "notification_repository", None)
    if repository is None:
        factory = getattr(request.app.state, "alerts_session_factory", None)
        if factory is None:
            factory = SessionLocal
        repository = SqlAlchemyNotificationRepository(factory)

    try:
        result = await asyncio.to_thread(
            repository.enqueue_run_notification,
            owner_id=str(job.owner_id),
            run_id=strategy_run_id,
            channel_names=list(payload.channels),
            text=payload.text,
            subject=payload.subject,
            idempotency_key=payload.idempotency_key,
        )
    except RunNotificationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"rejection_reason": exc.code, "message": exc.detail, "strategy_run_id": strategy_run_id},
        ) from exc
    return {
        "strategy_run_id": strategy_run_id,
        "status": result["status"],
        "event_id": result["event_id"],
        "delivery_count": result["delivery_count"],
    }


router.add_api_route("/worker/orders", list_worker_orders, methods=["GET"])
router.add_api_route("/worker/trades", list_worker_trades, methods=["GET"])
router.add_api_route("/worker/runs/{strategy_run_id}/progress", report_worker_run_progress, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/notify", notify_worker_run, methods=["POST"])
router.add_api_route("/worker/orders/{order_id}", get_worker_order, methods=["GET"])
router.add_api_route("/worker/orders/{order_id}/history", get_worker_order_history, methods=["GET"])
router.add_api_route("/worker/orders/{order_id}/cancel", cancel_worker_order, methods=["POST"])
router.add_api_route("/worker/orders/{order_id}/modify", modify_worker_order, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/preview/order", preview_worker_order, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/preview/basket", preview_worker_basket, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/brackets", create_worker_bracket, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/brackets", list_worker_brackets, methods=["GET"])
router.add_api_route("/worker/runs/{strategy_run_id}/brackets/{bracket_intent_id}", get_worker_bracket, methods=["GET"])
router.add_api_route("/worker/runs/{strategy_run_id}/brackets/{bracket_intent_id}/cancel", cancel_worker_bracket, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/intents", submit_worker_intent, methods=["POST"])
router.add_api_route("/worker/runs/{strategy_run_id}/baskets", list_worker_baskets, methods=["GET"])
router.add_api_route("/worker/runs/{strategy_run_id}/baskets/{basket_execution_id}", get_worker_basket, methods=["GET"])
router.add_api_route("/worker/runs/{strategy_run_id}/exit", exit_worker_run, methods=["POST"])
