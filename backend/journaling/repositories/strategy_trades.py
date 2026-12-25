"""Read journal fills with their broker, plan and position evidence."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import text

from backend.journaling.fill_reassignment import option_order_ids
from backend.journaling.strategy_replay import allocate_charges
from backend.strategies.attribution import SqlAttributionStore
from backend.strategies.daily_loss import conversion_facts
from backend.strategies import corporate_actions


LIVE_FILLS = """
    SELECT f.account_id, f.trade_id, f.order_id, f.instrument_token, f.product,
           coalesce(f.exchange, f.payload_json ->> 'exchange') AS exchange,
           coalesce(f.tradingsymbol, f.payload_json ->> 'tradingsymbol') AS symbol,
           upper(f.transaction_type) AS side, f.quantity, f.price, f.fill_timestamp AS at,
           NULL AS paper_run, f.account_id || ':' || f.trade_id AS source_key,
           intent.cost_contract_json AS cost, intent.attribution_json AS attribution
    FROM public.order_trade_fills f
    LEFT JOIN LATERAL (
        SELECT cost_contract_json, attribution_json FROM public.live_order_intents
        WHERE account_id = f.account_id AND broker_order_id = f.order_id
        ORDER BY created_at DESC LIMIT 1
    ) intent ON true
    WHERE f.account_id = :account AND f.fill_timestamp <= :cutoff
"""

PAPER_FILLS = """
    SELECT f.account_scope AS account_id, f.trade_id, f.order_id, f.instrument_token, o.product,
           o.exchange, o.tradingsymbol AS symbol, upper(f.transaction_type) AS side,
           f.quantity, f.price, f.trade_timestamp AS at,
           coalesce(o.metadata_json #>> '{attribution,strategy_run_id}',
                    o.metadata_json ->> 'strategy_run_id') AS paper_run, f.trade_id AS source_key,
           coalesce(f.metadata_json -> 'cost_contract', o.metadata_json -> 'cost_contract') AS cost,
           o.metadata_json -> 'attribution' AS attribution
    FROM public.paper_trades f JOIN public.paper_orders o USING (account_scope, order_id)
    WHERE f.account_scope = :account AND f.trade_timestamp <= :cutoff
"""

FACTS = """
    SELECT ledger.*, fact.id AS fact_id, fact.episode_id,
           coalesce(fact.environment_id, env.id) AS environment_id,
           fact.fees_amount + fact.taxes_amount AS charges, fact.charges_status,
           episode.status AS legacy_status, episode.notes, episode.closed_at AS legacy_closed_at
    FROM ledger
    LEFT JOIN LATERAL (
        SELECT j.id, j.episode_id, j.environment_id, j.fees_amount, j.taxes_amount, j.charges_status
        FROM public.journal_execution_facts j
        JOIN public.journal_execution_environments e ON e.id = j.environment_id
        WHERE j.source_fact_key = ledger.source_key AND j.source_type = ANY(:source_types)
          AND e.mode = :environment AND e.account_scope = ledger.account_id
        ORDER BY j.id DESC LIMIT 1
    ) fact ON true
    LEFT JOIN public.journal_episodes episode ON episode.id = fact.episode_id
    LEFT JOIN LATERAL (
        SELECT id FROM public.journal_execution_environments
        WHERE mode = :environment AND account_scope = ledger.account_id
        ORDER BY retired_at NULLS FIRST, environment_epoch DESC, id LIMIT 1
    ) env ON fact.environment_id IS NULL
    ORDER BY at, trade_id
"""

_OPTION_RUNS = """
    SELECT b.option_run_id, b.worker_run_id, b.strategy_id, b.plan_id, {fields}
    FROM public.strategy_plan_option_runs b
    JOIN public.option_run_states r ON r.strategy_run_id = b.option_run_id
    WHERE b.account_id = :account AND b.execution_environment = :environment
      AND b.phase = 'entry' AND b.strategy_id = ANY(:strategies)
"""

OPTION_RUNS = _OPTION_RUNS.format(fields="r.*")
# Completed runs can contain thousands of refused stages. Summary reads need
# the original order and nesting of stages with IDs for attribution and exit
# reasons. Incident reports and all non-summary callers keep the full history.
_PNL_RUNS = _OPTION_RUNS.format(fields="""
    r.status, r.updated_at, r.protection, r.metadata, r.trades,
    CASE WHEN r.status = 'exited' AND jsonb_typeof(r.orders) = 'array'
         THEN jsonb_path_query_array(r.orders, '$[*] ? (exists(@.**.order_id ? (@ != null)))')
         ELSE r.orders END AS orders
""")

ORDER_PLANS = """
    SELECT order_id, plan_id, step_no FROM (
        SELECT e.broker_order_id AS order_id, e.plan_id, e.step_no
        FROM public.strategy_plan_execution_events e
        JOIN public.strategy_plans p USING (plan_id)
        WHERE :environment = 'live' AND p.account_id = :account AND p.strategy_id = ANY(:strategies)
        UNION
        SELECT e.paper_order_id, e.plan_id, e.step_no
        FROM public.strategy_plan_execution_events e
        JOIN public.strategy_plans p USING (plan_id)
        WHERE :environment = 'paper' AND p.account_id = :account AND p.strategy_id = ANY(:strategies)
        UNION
        SELECT physical.order_id, s.plan_id, s.step_no
        FROM public.order_request_steps s
        CROSS JOIN LATERAL jsonb_array_elements_text(s.broker_order_ids) AS physical(order_id)
        WHERE :environment = 'live' AND s.account_id = :account AND s.strategy_id = ANY(:strategies)
    ) orders WHERE order_id IS NOT NULL
"""

PLANS = """
    SELECT p.plan_id, p.resolved_plan, p.payload, p.strategy_id, b.option_run_id, job.params_snapshot,
           approval.decision_kind, approval.decision_actor, approval.decision_at,
           approval.approval_id, approval.approval_actor_kind
    FROM public.strategy_plans p
    LEFT JOIN public.strategy_jobs job ON job.id = p.job_id AND job.strategy_id = p.strategy_id
    LEFT JOIN public.strategy_plan_option_runs b ON b.plan_id = p.plan_id
        AND b.execution_environment = :environment AND b.account_id = :account
    LEFT JOIN LATERAL (
        SELECT decision_kind, decision_actor, decision_at, approval_id, approval_actor_kind
        FROM public.hosted_execution_requests
        WHERE plan_id = p.plan_id AND execution_environment = :environment
        ORDER BY decision_at DESC NULLS LAST, created_at DESC, request_id DESC LIMIT 1
    ) approval ON true
    WHERE p.account_id = :account AND p.strategy_id = ANY(:strategies) AND p.plan_id IS NOT NULL
"""

POSITIONS = {
    "live": """
        SELECT instrument_token, product, net_quantity AS quantity, last_price AS mark,
               last_reconciled_at AS at FROM public.account_positions WHERE account_id = :account
    """,
    "paper": """
        SELECT instrument_token, product, net_quantity AS quantity, updated_at AS at,
               CASE WHEN net_quantity <> 0
                   THEN average_price + unrealized_pnl / net_quantity END AS mark
        FROM public.paper_positions WHERE account_scope = :account
    """,
}


# Walk the primary key once per instrument/product, then seek the latest mark
# at the cutoff. A historical cutoff must also skip all later ticks efficiently.
POSITION_OBSERVATIONS = """
    WITH RECURSIVE keys AS (
        (SELECT instrument_token, product
         FROM public.journal_v3_position_observations
         WHERE environment = :environment AND account_id = :account
         ORDER BY instrument_token, product LIMIT 1)
        UNION ALL
        SELECT nxt.* FROM keys k CROSS JOIN LATERAL (
            SELECT instrument_token, product
            FROM public.journal_v3_position_observations
            WHERE environment = :environment AND account_id = :account
              AND (instrument_token, product) > (k.instrument_token, k.product)
            ORDER BY instrument_token, product LIMIT 1
        ) nxt
    )
    SELECT k.instrument_token, k.product, latest.* FROM keys k CROSS JOIN LATERAL (
        SELECT observed_at AS at, quantity, mark
        FROM public.journal_v3_position_observations
        WHERE environment = :environment AND account_id = :account
          AND instrument_token = k.instrument_token AND product = k.product
          AND observed_at <= :cutoff
        ORDER BY observed_at DESC LIMIT 1
    ) latest
    ORDER BY k.instrument_token, k.product
"""


def _rows(db, query, params):
    return db.execute(text(query), params).mappings().all()


def _unique(mapping):
    return {key: next(iter(values)) for key, values in mapping.items() if len(values) == 1}


def _strategy_accounts(db, owner, strategy_id, idea_id):
    accounts = defaultdict(dict)
    for row in _rows(db, """
        SELECT s.id, s.account_scope, s.name, s.owner_id, s.idea_id, i.name AS idea_name
        FROM public.strategies s
        LEFT JOIN public.strategy_ideas i ON (i.id, i.owner_id) = (s.idea_id, s.owner_id)
        WHERE (CAST(:owner AS text) IS NULL OR s.owner_id = :owner)
          AND (CAST(:strategy AS text) IS NULL OR s.id = :strategy)
          AND (CAST(:idea AS text) IS NULL OR s.idea_id = :idea)
    """, {"owner": owner, "strategy": strategy_id, "idea": idea_id}):
        accounts[row["account_scope"]][row["id"]] = dict(row)
    return accounts


def load_strategy_evidence(db, *, environment, cutoff, owner=None, strategy_id=None, idea_id=None, pnl_summary=False):
    accounts = _strategy_accounts(db, owner, strategy_id, idea_id)
    if strategy_id is not None and not accounts:
        raise LookupError("Strategy not found")
    for account, strategies in accounts.items():
        args = {
            "account": account, "environment": environment, "cutoff": cutoff, "strategies": list(strategies),
            "source_types": ["live_fill", "broker_import"] if environment == "live" else ["paper_trade"],
        }
        bindings = {
            row["strategy_run_id"]: row["strategy_id"] for row in _rows(db, """
                SELECT strategy_run_id, strategy_id FROM public.strategy_run_bindings
                WHERE account_id = :account AND execution_environment = :environment
                  AND strategy_id = ANY(:strategies)
            """, args)
        }
        runs_sql = _PNL_RUNS if pnl_summary else OPTION_RUNS
        option_runs = {row["option_run_id"]: dict(row) for row in _rows(db, runs_sql, args)}
        plans = {str(row["plan_id"]): row for row in _rows(db, PLANS, args)}
        physical = defaultdict(set)
        for row in _rows(db, ORDER_PLANS, args):
            physical[row["order_id"]].add((str(row["plan_id"]), row["step_no"]))
        orders = _unique(physical)
        option_orders = defaultdict(set)
        for run_id, run in option_runs.items():
            for order_id in option_order_ids(run):
                option_orders[order_id].add(run_id)
        order_runs = _unique(option_orders)
        owned = corrections = {}
        if environment == "live":
            store = SqlAttributionStore()
            owned, _ = store.resolve_owned_orders(account_id=account, db=db)
            corrections = store.live_trade_reassignments(db, account)
        ledger = LIVE_FILLS if environment == "live" else PAPER_FILLS
        rows = [dict(row) for row in _rows(db, "WITH ledger AS (" + ledger + ")" + FACTS, args)]
        allocate_charges(rows, environment)
        fills = []
        for row in rows:
            order_id = row["order_id"]
            correction = corrections.get(row["trade_id"])
            run = correction["to_worker_run_id"] if correction else owned.get(order_id) or row["paper_run"]
            plan_id, step_no = orders.get(order_id, (None, None))
            plan_id = plan_id or (row["attribution"] or {}).get("plan_id")
            plan = plans.get(plan_id)
            option_run_id = (
                correction["to_option_run_id"] if correction else
                (plan or {}).get("option_run_id") or order_runs.get(order_id)
            )
            if option_run_id and option_run_id not in option_runs:
                continue
            strategy = option_runs[option_run_id]["strategy_id"] if option_run_id else bindings.get(run)
            if strategy is None:
                # An option order can have no worker intent, but it needs an exact run/order link.
                continue
            row.update({
                "worker_run": run, "strategy_id": strategy, "option_run_id": option_run_id,
                "correction": correction, "plan": plan, "step_no": step_no,
            })
            fills.append(row)
        del rows
        positions = {
            (row["instrument_token"], row["product"]): row for row in _rows(db, POSITIONS[environment], args)
            if row["at"] and row["at"] <= cutoff
        }
        for row in _rows(db, POSITION_OBSERVATIONS, args):
            key = (row["instrument_token"], row["product"])
            if key not in positions or positions[key]["at"] < row["at"]:
                positions[key] = row
        if environment == "live":
            for row in _rows(db, """
                SELECT tradingsymbol, observed_at, baseline FROM public.strategy_holding_observations
                WHERE account_id = :account AND observed_at <= :cutoff
            """, args):
                baseline = row["baseline"]
                quantity = baseline.get("quantity")
                tokens = {fill["instrument_token"] for fill in fills if fill["symbol"] == row["tradingsymbol"]
                          and fill["exchange"] == baseline.get("exchange") and fill["product"] == "CNC"}
                for token in tokens:
                    key = (token, "CNC")
                    if quantity is not None and (key not in positions or positions[key]["at"] < row["observed_at"]):
                        positions[key] = {"quantity": quantity, "mark": None, "at": row["observed_at"]}
        adjustments = {}
        for sid in strategies:
            adjustments[sid] = (
                conversion_facts(db, account, sid, environment),
                corporate_actions.adjustments(db, account, sid) if environment == "live" else [],
            )
        yield account, strategies, option_runs, plans, fills, positions, adjustments
