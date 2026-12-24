from typing import Any, List

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from kiteconnect import KiteConnect
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.broker_api.orders.models import GTTTrigger, Order, Trade
from backend.broker_api.orders.order_runtime import realtime_positions_service
from backend.broker_api.orders.service import OrdersService, get_correlation_id, gtt_service
from backend.broker_api.session.kite_session import get_kite, get_kite_session_id, get_session_account_id

router = APIRouter(tags=["Orders"])
service = OrdersService()


@router.get("/orders", response_model=List[Order], description="Retrieve the list of all orders for the day.")
def get_orders(kite: KiteConnect = Depends(get_kite), corr_id: str = Depends(get_correlation_id)):
    return service.orders(kite, corr_id)

@router.get("/trades", response_model=List[Trade], description="Retrieve all trades for the day.")
def get_trades(kite: KiteConnect = Depends(get_kite), corr_id: str = Depends(get_correlation_id)):
    return service.trades(kite, corr_id)

@router.get("/positions", response_model=Any, description="Retrieve the current holdings and positions.")
def get_positions(kite: KiteConnect = Depends(get_kite), corr_id: str = Depends(get_correlation_id)):
    return service.positions(kite, corr_id)

@router.post("/positions/initialize", description="Initialize real-time position tracking from Kite API")
async def initialize_realtime_positions(
    request: Request,
    kite: KiteConnect = Depends(get_kite),
    db: Session = Depends(get_db),
    corr_id: str = Depends(get_correlation_id)
):
    """
    Initialize real-time position tracking.
    Fetches current positions from Kite API and sets up tracking state.
    """
    sid = get_kite_session_id(request)
    if not sid:
        raise HTTPException(401, "Session ID required")
    
    try:
        positions = await realtime_positions_service.initialize_positions(kite, sid, corr_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    
    return {
        "status": "initialized",
        "account_id": get_session_account_id(db, sid),
        "position_count": len(positions),
        "positions": {k: v.model_dump() for k, v in positions.items()}
    }

@router.get("/positions/realtime", description="Get current real-time positions")
async def get_realtime_positions(
    request: Request,
    db: Session = Depends(get_db),
    corr_id: str = Depends(get_correlation_id)
):
    """
    Get current real-time positions with calculated PnL.
    """
    sid = get_kite_session_id(request)
    if not sid:
        raise HTTPException(401, "Session ID required")
    
    account_id = get_session_account_id(db, sid)
    if not account_id:
        raise HTTPException(409, "Broker account not initialized for this session. Call /positions/initialize first.")

    positions = await realtime_positions_service.get_positions(account_id, corr_id)
    
    # Calculate summary
    total_pnl = sum(pos.pnl for pos in positions.values())
    realized_pnl = sum(pos.realized_pnl for pos in positions.values())
    unrealized_pnl = sum(pos.unrealized_pnl for pos in positions.values())
    
    return {
        "position_count": len(positions),
        "total_pnl": total_pnl,
        "realized_pnl": realized_pnl,
        "unrealized_pnl": unrealized_pnl,
        "positions": {k: v.model_dump() for k, v in positions.items()}
    }

@router.get("/positions/stream", description="SSE stream for real-time position updates")
async def stream_realtime_positions(
    request: Request,
    db: Session = Depends(get_db),
    corr_id: str = Depends(get_correlation_id)
):
    """
    Server-Sent Events (SSE) endpoint for real-time position streaming.
    Updates are sent whenever:
    - LTP changes (from WebSocket)
    - Orders are filled
    - Positions are exited
    """
    sid = get_kite_session_id(request)
    if not sid:
        raise HTTPException(401, "Session ID required")
    
    account_id = get_session_account_id(db, sid)
    if not account_id:
        raise HTTPException(409, "Broker account not initialized for this session. Call /positions/initialize first.")

    return StreamingResponse(
        realtime_positions_service.subscribe_to_positions(account_id, corr_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

@router.post("/positions/reconcile", description="Reconcile real-time positions against broker truth")
async def reconcile_realtime_positions(
    request: Request,
    kite: KiteConnect = Depends(get_kite),
    db: Session = Depends(get_db),
    corr_id: str = Depends(get_correlation_id),
):
    sid = get_kite_session_id(request)
    if not sid:
        raise HTTPException(401, "Session ID required")

    account_id = get_session_account_id(db, sid)
    if not account_id:
        try:
            positions = await realtime_positions_service.initialize_positions(kite, sid, corr_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        total_pnl = sum(pos.pnl for pos in positions.values())
        return {
            "status": "ok",
            "account_id": next(iter(positions.values())).account_id if positions else None,
            "position_count": len(positions),
            "total_pnl": total_pnl,
            "mode": "initialized",
        }

    count = await realtime_positions_service.reconcile_account_positions(kite, account_id, corr_id)
    positions = await realtime_positions_service.get_positions(account_id, corr_id)
    total_pnl = sum(pos.pnl for pos in positions.values())
    return {
        "status": "ok",
        "account_id": account_id,
        "position_count": count,
        "cached_positions": len(positions),
        "total_pnl": total_pnl,
        "mode": "reconciled",
    }

@router.get("/order-runtime/status", description="Get canonical order runtime status")
async def get_order_runtime_status(
    request: Request,
    db: Session = Depends(get_db),
):
    sid = get_kite_session_id(request)
    account_id = get_session_account_id(db, sid) if sid else None

    counts = db.execute(
        text(
            """
            SELECT
                COUNT(*) FILTER (WHERE processing_state = 'pending') AS pending_events,
                COUNT(*) FILTER (WHERE processing_state = 'processing') AS processing_events,
                COUNT(*) FILTER (WHERE processing_state = 'failed') AS failed_events
            FROM canonical_order_events
            """
        )
    ).fetchone()

    dirty_counts = db.execute(
        text(
            """
            SELECT
                COUNT(*) FILTER (WHERE dirty_for_trade_sync = TRUE) AS dirty_orders,
                COUNT(*) FILTER (WHERE needs_reconcile = TRUE) AS reconcile_orders
            FROM order_state_projection
            WHERE (:account_id IS NULL OR account_id = :account_id)
            """
        ),
        {"account_id": account_id},
    ).fetchone()

    position_counts = db.execute(
        text(
            """
            SELECT COUNT(*)
            FROM account_positions
            WHERE (:account_id IS NULL OR account_id = :account_id)
              AND net_quantity <> 0
            """
        ),
        {"account_id": account_id},
    ).fetchone()

    return {
        "account_id": account_id,
        "canonical_events": {
            "pending": int(counts[0] or 0),
            "processing": int(counts[1] or 0),
            "failed": int(counts[2] or 0),
        },
        "orders": {
            "dirty_for_trade_sync": int(dirty_counts[0] or 0),
            "needs_reconcile": int(dirty_counts[1] or 0),
        },
        "positions": {
            "open_rows": int(position_counts[0] or 0),
        },
    }

@router.get("/gtt/triggers", response_model=List[GTTTrigger], description="Retrieve all GTT triggers")
def get_gtt_triggers(
    kite: KiteConnect = Depends(get_kite),
    corr_id: str = Depends(get_correlation_id)
):
    """
    Retrieve all GTT triggers (active and from last 7 days).
    
    Statuses:
    - active: Trigger is active and monitoring
    - triggered: Trigger was activated
    - disabled: Trigger is disabled, user action needed
    - expired: Trigger expired based on expiry date
    - cancelled: Trigger cancelled by system
    - rejected: Trigger rejected by system
    - deleted: Trigger deleted by user
    """
    return gtt_service.get_gtts(kite, corr_id)

@router.get("/gtt/triggers/{trigger_id}", response_model=GTTTrigger, description="Retrieve a specific GTT trigger")
def get_gtt_trigger(
    trigger_id: int,
    kite: KiteConnect = Depends(get_kite),
    corr_id: str = Depends(get_correlation_id)
):
    """Retrieve details of a specific GTT trigger by ID."""
    return gtt_service.get_gtt(kite, trigger_id, corr_id)
