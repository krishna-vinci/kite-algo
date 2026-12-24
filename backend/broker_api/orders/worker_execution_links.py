from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal
from backend.shared.serialization import _row_mapping


class WorkerExecutionLinksStore:
    def __init__(self, session_factory=SessionLocal) -> None:
        self.session_factory = session_factory

    def upsert_order_link(
        self,
        *,
        strategy_run_id: str,
        account_id: str,
        broker_order_id: str,
        client_order_ref: Optional[str] = None,
        basket_execution_id: Optional[str] = None,
        basket_leg_index: Optional[int] = None,
        db: Optional[Session] = None,
    ) -> None:
        owns_db = db is None
        session = db or self.session_factory()
        try:
            updated = session.execute(
                text(
                    """
                    UPDATE public.worker_live_execution_links
                    SET strategy_run_id = :strategy_run_id,
                        client_order_ref = COALESCE(:client_order_ref, client_order_ref),
                        basket_execution_id = COALESCE(:basket_execution_id, basket_execution_id),
                        basket_leg_index = COALESCE(:basket_leg_index, basket_leg_index),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE account_id = :account_id
                      AND broker_order_id = :broker_order_id
                      AND trade_id IS NULL
                    """
                ),
                {
                    "strategy_run_id": strategy_run_id,
                    "account_id": account_id,
                    "broker_order_id": broker_order_id,
                    "client_order_ref": client_order_ref,
                    "basket_execution_id": basket_execution_id,
                    "basket_leg_index": basket_leg_index,
                },
            )
            if int(getattr(updated, "rowcount", 0) or 0) <= 0:
                session.execute(
                    text(
                        """
                        INSERT INTO public.worker_live_execution_links (
                            strategy_run_id,
                            account_id,
                            broker_order_id,
                            trade_id,
                            client_order_ref,
                            basket_execution_id,
                            basket_leg_index,
                            created_at,
                            updated_at
                        ) VALUES (
                            :strategy_run_id,
                            :account_id,
                            :broker_order_id,
                            NULL,
                            :client_order_ref,
                            :basket_execution_id,
                            :basket_leg_index,
                            CURRENT_TIMESTAMP,
                            CURRENT_TIMESTAMP
                        )
                        """
                    ),
                    {
                        "strategy_run_id": strategy_run_id,
                        "account_id": account_id,
                        "broker_order_id": broker_order_id,
                        "client_order_ref": client_order_ref,
                        "basket_execution_id": basket_execution_id,
                        "basket_leg_index": basket_leg_index,
                    },
                )
            if owns_db:
                session.commit()
        except Exception:
            if owns_db:
                session.rollback()
            raise
        finally:
            if owns_db:
                session.close()

    def upsert_trade_links_for_order(
        self,
        *,
        account_id: str,
        broker_order_id: str,
        trades: Iterable[Dict[str, Any]],
        db: Optional[Session] = None,
    ) -> int:
        owns_db = db is None
        session = db or self.session_factory()
        inserted = 0
        try:
            order_link = session.execute(
                text(
                    """
                    SELECT strategy_run_id, client_order_ref, basket_execution_id, basket_leg_index
                    FROM public.worker_live_execution_links
                    WHERE account_id = :account_id
                      AND broker_order_id = :broker_order_id
                      AND trade_id IS NULL
                    LIMIT 1
                    """
                ),
                {"account_id": account_id, "broker_order_id": broker_order_id},
            ).fetchone()
            if not order_link:
                return 0

            link = _row_mapping(order_link)
            for trade in trades:
                trade_id = str((trade or {}).get("trade_id") or "").strip()
                if not trade_id:
                    continue
                updated = session.execute(
                    text(
                        """
                        UPDATE public.worker_live_execution_links
                        SET strategy_run_id = :strategy_run_id,
                            broker_order_id = :broker_order_id,
                            client_order_ref = COALESCE(:client_order_ref, client_order_ref),
                            basket_execution_id = COALESCE(:basket_execution_id, basket_execution_id),
                            basket_leg_index = COALESCE(:basket_leg_index, basket_leg_index),
                            updated_at = CURRENT_TIMESTAMP
                        WHERE account_id = :account_id
                          AND trade_id = :trade_id
                        """
                    ),
                    {
                        "strategy_run_id": link.get("strategy_run_id"),
                        "account_id": account_id,
                        "broker_order_id": broker_order_id,
                        "trade_id": trade_id,
                        "client_order_ref": link.get("client_order_ref"),
                        "basket_execution_id": link.get("basket_execution_id"),
                        "basket_leg_index": link.get("basket_leg_index"),
                    },
                )
                if int(getattr(updated, "rowcount", 0) or 0) <= 0:
                    session.execute(
                        text(
                            """
                            INSERT INTO public.worker_live_execution_links (
                                strategy_run_id,
                                account_id,
                                broker_order_id,
                                trade_id,
                                client_order_ref,
                                basket_execution_id,
                                basket_leg_index,
                                created_at,
                                updated_at
                            ) VALUES (
                                :strategy_run_id,
                                :account_id,
                                :broker_order_id,
                                :trade_id,
                                :client_order_ref,
                                :basket_execution_id,
                                :basket_leg_index,
                                CURRENT_TIMESTAMP,
                                CURRENT_TIMESTAMP
                            )
                            """
                        ),
                        {
                            "strategy_run_id": link.get("strategy_run_id"),
                            "account_id": account_id,
                            "broker_order_id": broker_order_id,
                            "trade_id": trade_id,
                            "client_order_ref": link.get("client_order_ref"),
                            "basket_execution_id": link.get("basket_execution_id"),
                            "basket_leg_index": link.get("basket_leg_index"),
                        },
                    )
                    inserted += 1
            if owns_db:
                session.commit()
            return inserted
        except Exception:
            if owns_db:
                session.rollback()
            raise
        finally:
            if owns_db:
                session.close()

    def list_links_for_run(self, strategy_run_id: str, account_id: str) -> List[Dict[str, Any]]:
        db = self.session_factory()
        try:
            rows = db.execute(
                text(
                    """
                    SELECT *
                    FROM public.worker_live_execution_links
                    WHERE strategy_run_id = :strategy_run_id
                      AND account_id = :account_id
                    ORDER BY created_at ASC, link_id ASC
                    """
                ),
                {"strategy_run_id": strategy_run_id, "account_id": account_id},
            ).fetchall()
            return [_row_mapping(row) for row in rows]
        finally:
            db.close()

    def list_trade_links_for_run(self, strategy_run_id: str, account_id: str) -> List[Dict[str, Any]]:
        db = self.session_factory()
        try:
            rows = db.execute(
                text(
                    """
                    SELECT *
                    FROM public.worker_live_execution_links
                    WHERE strategy_run_id = :strategy_run_id
                      AND account_id = :account_id
                      AND trade_id IS NOT NULL
                    ORDER BY created_at ASC, link_id ASC
                    """
                ),
                {"strategy_run_id": strategy_run_id, "account_id": account_id},
            ).fetchall()
            return [_row_mapping(row) for row in rows]
        finally:
            db.close()





worker_execution_links_store = WorkerExecutionLinksStore()
