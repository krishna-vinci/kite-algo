from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import text

from backend.broker_api.core.timestamps import IST
from backend.journaling.repositories.shared import JournalBaseRepository
from backend.journaling.v2.episodes import classify_position_effect
from backend.strategies.attribution import SqlAttributionStore


class JournalEpisodeRepository(JournalBaseRepository):
    def has_strategy_binding(self, mode: str, account: str, run_id: str) -> bool:
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT EXISTS (
                    SELECT 1 FROM public.strategy_run_bindings
                    WHERE strategy_run_id = :run AND account_id = :account
                      AND execution_environment = :mode
                )
            """), {"run": run_id, "account": account, "mode": mode}).scalar_one()

    def repair_fill_episodes(self) -> None:
        """Fold projected fills by the same book ownership used by the owner view."""
        # Imported here: the order package loads the journal while it starts.
        from backend.strategies import corporate_actions

        with self.unit_of_work() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext('journal_fill_episodes'))"))
            rows = db.execute(text("""
                WITH ledger AS (
                    SELECT 'live' AS mode, account_id AS account, account_id || ':' || trade_id AS source_key,
                           trade_id, order_id, instrument_token, product, fill_timestamp,
                           UPPER(transaction_type) AS side, quantity, price, NULL AS paper_run
                    FROM public.order_trade_fills
                    UNION ALL
                    SELECT 'paper', t.account_scope, t.trade_id, t.trade_id, t.order_id,
                           o.instrument_token, o.product, t.trade_timestamp, UPPER(t.transaction_type),
                           t.quantity, t.price, COALESCE(o.metadata_json -> 'attribution' ->> 'strategy_run_id',
                                                o.metadata_json ->> 'strategy_run_id')
                    FROM public.paper_trades t
                    JOIN public.paper_orders o USING (account_scope, order_id)
                )
                SELECT f.id, f.intent_id, f.episode_id, f.environment_id,
                       COALESCE(i.execution_context_id, e.execution_context_id) AS context_id,
                       f.position_effect, f.fill_timestamp AS projected_at,
                       f.quantity AS projected_quantity, f.price AS projected_price,
                       f.side AS projected_side, f.gross_cash_flow AS projected_cash_flow,
                       l.*, e.status, e.opened_at, e.closed_at, e.metadata_json
                FROM ledger l
                JOIN public.journal_execution_facts f ON f.source_fact_key = l.source_key
                    AND ((l.mode = 'live' AND f.source_type IN ('live_fill', 'broker_import'))
                        OR (l.mode = 'paper' AND f.source_type = 'paper_trade'))
                JOIN public.journal_execution_environments env ON env.id = f.environment_id
                    AND env.account_scope = l.account AND env.mode = l.mode
                LEFT JOIN public.journal_execution_intents i ON i.id = f.intent_id
                LEFT JOIN public.journal_episodes e ON e.id = f.episode_id
                WHERE COALESCE(i.execution_context_id, e.execution_context_id) IS NOT NULL
                ORDER BY l.fill_timestamp, l.trade_id, f.id
            """)).mappings().all()
            if not rows:
                return

            store = SqlAttributionStore(self.session_factory)
            owners = {
                account: store.resolve_owned_orders(account_id=account, db=db)[0]
                for account in {row["account"] for row in rows if row["mode"] == "live"}
            }
            bindings = {
                (row.account_id, row.execution_environment, row.strategy_run_id): row.strategy_id
                for row in db.execute(text("""
                    SELECT account_id, execution_environment, strategy_run_id, strategy_id
                    FROM public.strategy_run_bindings
                """))
            }
            books = defaultdict(list)
            for row in rows:
                account, mode = row["account"], row["mode"]
                run = owners[account].get(row["order_id"]) if mode == "live" else row["paper_run"]
                strategy = bindings.get((account, mode, run))
                if mode == "paper" and not strategy:
                    continue
                book = ("strategy", strategy) if strategy else ("run", row["context_id"])
                # Intraday positions never carry over, so each day is its own trade.
                day = row["fill_timestamp"].astimezone(IST).date() if row["product"] == "MIS" else None
                key = (row["environment_id"], book, row["instrument_token"], row["product"], day)
                books[key].append(row)

            changes = defaultdict(list)
            for action in corporate_actions.adjustments(db):
                change = action["detail"]
                key = (action["account_id"], action["strategy_id"], change["instrument_token"], "CNC")
                changes[key].append((datetime.fromisoformat(change["effective_at"]), change["quantity_delta"]))
            used_episodes = set()
            moved_episodes = {}
            for (_, book, token, product, _), fills in books.items():
                key = (fills[0]["account"], book[1], token, product)
                book_changes = changes.get(key, ()) if fills[0]["mode"] == "live" and book[0] == "strategy" else ()
                pending = iter(sorted(book_changes))
                change = next(pending, None)
                quantity = 0
                episode = []
                for fill in fills:
                    while change and change[0] <= fill["fill_timestamp"]:
                        if quantity > 0:
                            quantity += change[1]
                        change = next(pending, None)
                    effect = classify_position_effect(
                        previous_qty=quantity, side=fill["side"], quantity=fill["quantity"]
                    )
                    quantity += fill["quantity"] if fill["side"] == "BUY" else -fill["quantity"]
                    episode.append((fill, effect, quantity))
                    if quantity == 0:
                        self._repair_episode(db, episode, used_episodes, moved_episodes)
                        episode = []
                # The owner's own open holdings stay where they are: Kite shows those.
                if episode and book[0] == "strategy":
                    if quantity > 0 and change:
                        quantity += change[1] + sum(delta for _, delta in pending)
                    self._repair_episode(db, episode, used_episodes, moved_episodes, final_quantity=quantity)

            for old_id, new_id in moved_episodes.items():
                db.execute(text("""
                    UPDATE public.journal_episodes e
                    SET status = 'cancelled', metadata_json = metadata_json ||
                        jsonb_build_object('superseded_by', CAST(:new_id AS uuid)), updated_at = NOW()
                    WHERE e.id = :old_id AND NOT EXISTS (
                        SELECT 1 FROM public.journal_execution_facts WHERE episode_id = e.id
                    )
                """), {"old_id": old_id, "new_id": new_id})

    @staticmethod
    def _repair_episode(db, fills, used_episodes, moved_episodes, *, final_quantity=None) -> None:
        opening = fills[0][0]
        last_fill, _, quantity = fills[-1]
        if final_quantity is not None:
            quantity = final_quantity
        opened_at = opening["fill_timestamp"]
        closed_at = last_fill["fill_timestamp"] if quantity == 0 else None
        status = "closed" if closed_at else "open"
        if status == "open" and opening["product"] == "MIS" and opened_at.astimezone(IST).date() < datetime.now(IST).date():
            status = "cancelled"  # squared off outside the app; its exit is unknown
        instrument = f"{opening['instrument_token']}:{opening['product']}"
        position_map = {instrument: quantity}
        candidates = {fill["episode_id"] for fill, _, _ in fills} - used_episodes - {None}
        eligible = set(db.execute(text("""
            SELECT episode_id FROM public.journal_execution_facts
            WHERE episode_id = ANY(CAST(:episodes AS uuid[])) GROUP BY episode_id
            HAVING bool_and(id = ANY(:fills))
        """), {"episodes": [str(item) for item in candidates],
               "fills": [fill["id"] for fill, _, _ in fills]}).scalars()) if candidates else set()
        existing = next(
            (fill for fill, _, _ in fills if fill["episode_id"] in eligible),
            None,
        )
        params = {
            "environment": opening["environment_id"], "context": opening["context_id"],
            "opened": opened_at, "closed": closed_at, "status": status, "instrument": instrument,
            "quantity": quantity,
        }
        if existing is None:
            episode_id = db.execute(text("""
                INSERT INTO public.journal_episodes
                    (environment_id, execution_context_id, episode_seq, status, opened_at, closed_at, metadata_json)
                SELECT :environment, :context, COALESCE(MAX(episode_seq), 0) + 1,
                       :status, :opened, :closed,
                       jsonb_build_object('net_quantity_by_instrument', jsonb_build_object(
                           CAST(:instrument AS text), CAST(:quantity AS integer)))
                FROM public.journal_episodes WHERE execution_context_id = :context
                RETURNING id
            """), params).scalar_one()
        else:
            episode_id = existing["episode_id"]
            if (existing["status"], existing["opened_at"], existing["closed_at"],
                existing["metadata_json"].get("net_quantity_by_instrument")) != (
                    status, opened_at, closed_at, position_map):
                db.execute(text("""
                    UPDATE public.journal_episodes
                    SET status = :status, opened_at = :opened, closed_at = :closed,
                        metadata_json = (metadata_json - 'close_reason') ||
                            jsonb_build_object('net_quantity_by_instrument', jsonb_build_object(
                                CAST(:instrument AS text), CAST(:quantity AS integer))),
                        updated_at = NOW()
                    WHERE id = :episode
                """), {**params, "episode": episode_id})
        used_episodes.add(episode_id)

        for fill, effect, net_qty in fills:
            delta = fill["quantity"] if fill["side"] == "BUY" else -fill["quantity"]
            cash_flow = -delta * fill["price"]
            fact_matches = (
                fill["episode_id"] == episode_id
                and fill["projected_at"] == fill["fill_timestamp"]
                and fill["position_effect"] == effect
                and fill["projected_side"] == fill["side"]
                and fill["projected_quantity"] == fill["quantity"]
                and fill["projected_price"] == fill["price"]
                and fill["projected_cash_flow"] == cash_flow
            )
            if fill["episode_id"] and fill["episode_id"] != episode_id:
                moved_episodes[fill["episode_id"]] = episode_id
            params = {
                "id": fill["id"], "intent": fill["intent_id"], "episode": episode_id,
                "at": fill["fill_timestamp"], "effect": effect,
                "previous_qty": net_qty - delta, "next_qty": net_qty,
                "source_key": fill["source_key"], "environment": fill["environment_id"],
                "side": fill["side"], "quantity": fill["quantity"], "price": fill["price"], "cash_flow": cash_flow,
            }
            if not fact_matches:
                db.execute(text("""
                    UPDATE public.journal_execution_facts
                    SET episode_id = :episode, fill_timestamp = :at, position_effect = :effect,
                        side = :side, quantity = :quantity, price = :price, gross_cash_flow = :cash_flow,
                        payload_json = payload_json || jsonb_build_object('episode_id', CAST(:episode AS uuid))
                    WHERE id = :id
                """), params)
                db.execute(text("""
                    UPDATE public.journal_execution_intents
                    SET episode_id = :episode, requested_at = :at, resolved_at = :at,
                        result_json = result_json || jsonb_build_object(
                            'position_effect', CAST(:effect AS text), 'previous_qty', CAST(:previous_qty AS integer),
                            'next_qty', CAST(:next_qty AS integer))
                    WHERE id = :intent AND channel = 'fills'
                """), params)
            db.execute(text("""
                UPDATE public.journal_timeline_events
                SET episode_id = :episode, occurred_at = :at,
                    payload_json = payload_json || jsonb_build_object('position_effect', CAST(:effect AS text))
                WHERE environment_id = :environment AND channel = 'fills' AND event_type = 'fill_recorded'
                  AND payload_json ->> 'source_fact_key' = :source_key
                  AND (episode_id IS DISTINCT FROM :episode OR occurred_at IS DISTINCT FROM :at
                       OR payload_json ->> 'position_effect' IS DISTINCT FROM :effect)
            """), params)
