from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime
import json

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

    def repair_fill_episodes(self, *, db=None) -> None:
        """Fold projected fills by the same book ownership used by the owner view."""
        # Imported here: the order package loads the journal while it starts.
        from backend.strategies import conversion, corporate_actions

        with (self.unit_of_work() if db is None else nullcontext(db)) as db:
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
                       f.run_id, e.execution_context_id AS episode_context_id,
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
            corrections = {account: store.live_trade_reassignments(db, account) for account in owners}
            contexts = {
                (row.environment_id, row.external_run_id): row.id
                for row in db.execute(text("""
                    SELECT DISTINCT ON (environment_id, external_run_id) id, environment_id, external_run_id
                    FROM public.journal_execution_contexts
                    ORDER BY environment_id, external_run_id, created_at, id
                """))
            }
            journal_runs = dict(db.execute(text("""
                SELECT DISTINCT ON (source_key) source_key, run_id FROM public.journal_source_links
                WHERE source_type = 'live_order' ORDER BY source_key, linked_at DESC, id DESC
            """)).tuples().all())
            bindings = {
                (row.account_id, row.execution_environment, row.strategy_run_id): row.strategy_id
                for row in db.execute(text("""
                    SELECT account_id, execution_environment, strategy_run_id, strategy_id
                    FROM public.strategy_run_bindings
                """))
            }
            transfers = defaultdict(list)
            transferred_days = defaultdict(set)
            for change in conversion.conversions(db):
                key = (change["environment"], change["account_id"], change["strategy_id"], change["instrument_token"])
                at = change["effective_at"]
                transferred_days[key].add(at.astimezone(IST).date())
                transfers[key].append((at, change["product"], change["quantity_delta"], True))
            books = defaultdict(list)
            for row in rows:
                account, mode = row["account"], row["mode"]
                run = owners[account].get(row["order_id"]) if mode == "live" else row["paper_run"]
                correction = corrections.get(account, {}).get(row["trade_id"]) if mode == "live" else None
                if correction:
                    run = correction["to_worker_run_id"]
                    target_context = contexts.get((row["environment_id"], run), row["context_id"])
                    row = {
                        **row, "context_id": target_context,
                        "reassigned": target_context != row["episode_context_id"],
                        "target_run_id": journal_runs.get(run, row["run_id"]),
                    }
                strategy = bindings.get((account, mode, run))
                if mode == "paper" and not strategy:
                    continue
                book = ("strategy", strategy) if strategy else ("run", row["context_id"])
                # Intraday positions never carry over, so each day is its own trade.
                day = row["fill_timestamp"].astimezone(IST).date() if row["product"] == "MIS" else None
                share = (mode, account, strategy, row["instrument_token"])
                product = row["product"]
                if share in transfers and (product == "CNC" or day in transferred_days[share]):
                    product, day = "conversion", None
                key = (row["environment_id"], book, row["instrument_token"], product, day)
                books[key].append(row)

            changes = defaultdict(list)
            for action in corporate_actions.adjustments(db):
                change = action["detail"]
                key = (action["account_id"], action["strategy_id"], change["instrument_token"], "CNC")
                changes[key].append((datetime.fromisoformat(change["effective_at"]), "CNC", change["quantity_delta"], False))
            used_episodes = set()
            moved_episodes = {}
            for (_, book, token, product, _), fills in books.items():
                account, mode = fills[0]["account"], fills[0]["mode"]
                key = (account, book[1], token, "CNC")
                book_changes = []
                if book[0] == "strategy":
                    if mode == "live" and product in ("CNC", "conversion"):
                        book_changes.extend(changes.get(key, ()))
                    if product == "conversion":
                        book_changes.extend(transfers[(mode, account, book[1], token)])
                pending = iter(sorted(book_changes))
                change = next(pending, None)
                quantities = defaultdict(int)
                episode = []
                for fill in fills:
                    while change and change[0] <= fill["fill_timestamp"]:
                        _, changed_product, delta, transfer = change
                        if transfer or quantities[changed_product] > 0:
                            quantities[changed_product] += delta
                        change = next(pending, None)
                    fill_product = fill["product"]
                    quantity = quantities[fill_product]
                    effect = classify_position_effect(previous_qty=quantity, side=fill["side"], quantity=fill["quantity"])
                    quantity += fill["quantity"] if fill["side"] == "BUY" else -fill["quantity"]
                    quantities[fill_product] = quantity
                    episode.append((fill, effect, quantity))
                    if not any(quantities.values()):
                        self._repair_episode(db, episode, used_episodes, moved_episodes)
                        quantities.clear()
                        episode = []
                if episode and book[0] == "strategy":
                    while change:
                        _, changed_product, delta, transfer = change
                        if transfer or quantities[changed_product] > 0:
                            quantities[changed_product] += delta
                        change = next(pending, None)
                    positions = {f"{token}:{p}": qty for p, qty in quantities.items() if qty}
                    self._repair_episode(db, episode, used_episodes, moved_episodes, positions=positions)

            for old_id, new_id in moved_episodes.items():
                db.execute(text("""
                    UPDATE public.journal_episodes e
                    SET status = 'cancelled', closed_at = COALESCE(closed_at, opened_at),
                        metadata_json = metadata_json ||
                        jsonb_build_object('superseded_by', CAST(:new_id AS uuid), 'close_reason', 'superseded'),
                        updated_at = NOW()
                    WHERE e.id = :old_id AND NOT EXISTS (
                        SELECT 1 FROM public.journal_execution_facts WHERE episode_id = e.id
                    )
                """), {"old_id": old_id, "new_id": new_id})

    @staticmethod
    def _repair_episode(db, fills, used_episodes, moved_episodes, *, positions=None) -> None:
        opening = fills[0][0]
        last_fill, _, quantity = fills[-1]
        instrument = f"{opening['instrument_token']}:{opening['product']}"
        position_map = positions or {instrument: quantity}
        opened_at = opening["fill_timestamp"]
        closed_at = last_fill["fill_timestamp"] if not any(position_map.values()) else None
        status = "closed" if closed_at else "open"
        if status == "open" and all(key.endswith(":MIS") for key in position_map) and opened_at.astimezone(IST).date() < datetime.now(IST).date():
            status = "cancelled"  # squared off outside the app; its exit is unknown
        candidates = {fill["episode_id"] for fill, _, _ in fills} - used_episodes - {None}
        eligible = set(db.execute(text("""
            SELECT episode_id FROM public.journal_execution_facts
            WHERE episode_id = ANY(CAST(:episodes AS uuid[])) GROUP BY episode_id
            HAVING bool_and(id = ANY(:fills))
        """), {"episodes": [str(item) for item in candidates],
               "fills": [fill["id"] for fill, _, _ in fills]}).scalars()) if candidates else set()
        existing = next(
            (fill for fill, _, _ in fills if fill["episode_id"] in eligible and not fill.get("reassigned")),
            None,
        )
        params = {
            "environment": opening["environment_id"], "context": opening["context_id"],
            "opened": opened_at, "closed": closed_at, "status": status, "positions": json.dumps(position_map),
            "reason": "stale_intraday" if status == "cancelled" else None,
        }
        if existing is None:
            episode_id = db.execute(text("""
                INSERT INTO public.journal_episodes
                    (environment_id, execution_context_id, episode_seq, status, opened_at, closed_at, metadata_json)
                SELECT :environment, :context, COALESCE(MAX(episode_seq), 0) + 1,
                       :status, :opened, :closed,
                       jsonb_strip_nulls(jsonb_build_object('net_quantity_by_instrument', CAST(:positions AS jsonb),
                           'close_reason', CAST(:reason AS text)))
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
                            jsonb_strip_nulls(jsonb_build_object('net_quantity_by_instrument', CAST(:positions AS jsonb),
                                'close_reason', CAST(:reason AS text))),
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
                and fill.get("target_run_id", fill["run_id"]) == fill["run_id"]
            )
            if fill["episode_id"] and fill["episode_id"] != episode_id:
                moved_episodes[fill["episode_id"]] = episode_id
            params = {
                "id": fill["id"], "intent": fill["intent_id"], "episode": episode_id,
                "at": fill["fill_timestamp"], "effect": effect,
                "previous_qty": net_qty - delta, "next_qty": net_qty,
                "source_key": fill["source_key"], "environment": fill["environment_id"],
                "context": fill["context_id"],
                "run_id": fill.get("target_run_id", fill["run_id"]),
                "side": fill["side"], "quantity": fill["quantity"], "price": fill["price"], "cash_flow": cash_flow,
            }
            if not fact_matches:
                db.execute(text("""
                    UPDATE public.journal_execution_facts
                    SET episode_id = :episode, run_id = :run_id, fill_timestamp = :at, position_effect = :effect,
                        side = :side, quantity = :quantity, price = :price, gross_cash_flow = :cash_flow,
                        payload_json = payload_json || jsonb_build_object('episode_id', CAST(:episode AS uuid))
                    WHERE id = :id
                """), params)
                db.execute(text("""
                    UPDATE public.journal_execution_intents
                    SET episode_id = :episode, execution_context_id = :context, requested_at = :at, resolved_at = :at,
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
