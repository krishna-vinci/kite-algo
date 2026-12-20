import asyncio
import logging

import psycopg2.extras
from fastapi import APIRouter, HTTPException, WebSocket

from backend.broker_api.instruments.index_ingestion import (
    ensure_fresh_live_metrics,
    get_index_refresh_state,
    mask_unavailable_weights,
    normalize_source_list,
)
from backend.app.database import get_db_connection


router = APIRouter(tags=["Marketwatch"])


def _validated_source_list(source_list: str) -> str:
    try:
        return normalize_source_list(source_list)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def _get_index_data(source_list: str):
    conn = None
    try:
        if source_list in {"Nifty50", "NiftyBank"}:
            try:
                await asyncio.to_thread(ensure_fresh_live_metrics, source_list)
            except Exception:
                logging.warning("Failed to auto-refresh live metrics for %s", source_list, exc_info=True)
        conn = get_db_connection()
        with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
            cur.execute(
                "SELECT * FROM kite_ticker_tickers WHERE source_list = %s ORDER BY sector, index_weight DESC NULLS LAST, tradingsymbol",
                (source_list,),
            )
            sectors = {}
            rows = [dict(row) for row in cur.fetchall()]
            for row in mask_unavailable_weights(rows, source_list):
                sectors.setdefault(row["sector"], []).append(row)
            return sectors
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if conn:
            conn.close()


@router.get("/indices/{source_list}")
async def get_index_data(source_list: str):
    return await _get_index_data(_validated_source_list(source_list))


@router.get("/indices/{source_list}/status")
async def get_index_status(source_list: str):
    return get_index_refresh_state(_validated_source_list(source_list))


@router.websocket("/ws/marketwatch")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    await websocket.send_json(
        {
            "type": "error",
            "message": "Legacy Python marketwatch websocket has been removed. Connect directly to the Go market-runtime /ws/marketwatch endpoint.",
        }
    )
    await websocket.close(code=1013, reason="Use Go market-runtime websocket")
