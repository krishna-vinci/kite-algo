"""Find competing live option owners before sizing an account-netted exit."""

import asyncio
import json
import os
from collections import Counter
from time import monotonic
from types import SimpleNamespace

from sqlalchemy import inspect, select, text

from backend.broker_api.orders.admission import open_claims
from backend.options.protection.backup_stop import backup_pending
from backend.strategies.account_truth import AccountTruthStore
from backend.strategies.attribution import SqlAttributionStore
from backend.strategies.attribution_models import StrategyPositionProjection


_MAX_SNAPSHOT_AGE_S = 5.0


def active_contract_owners(db, *, account_id, coordinates, option_run_id=None):
    """Entry bindings survive worker replacement. A run may share its strategy with a peer."""
    from backend.options.protection.staged_exit import StagedStructureExit

    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        # SQLite fixtures may have only a published book, without the attached run store.
        conn = db.connection()
        if "public" not in inspect(conn).get_schema_names() or not inspect(conn).has_table(
            "option_run_states", schema="public"
        ):
            return {}
    # Scope the expensive JSON reads to the affected contracts, including
    # old roll generations. SQLite stores these documents as text.
    scope = ""
    if dialect == "postgresql":
        scope = """
          AND EXISTS (
              SELECT FROM jsonb_array_elements(
                  r.legs || coalesce(jsonb_path_query_array(
                      r.metadata, '$.structure_generation_history[*].legs[*]'
                  ), '[]'::jsonb)
              ) AS leg WHERE leg->>'tradingsymbol' = ANY(:symbols)
          )
        """
    rows = db.execute(text(f"""
        SELECT r.strategy_run_id AS option_run_id,
               coalesce(b.strategy_id, r.metadata->>'strategy_id', 'unknown') AS strategy_id,
               r.product, r.legs, r.metadata, r.trades
        FROM public.option_run_states r
        LEFT JOIN public.strategy_plan_option_runs b ON r.strategy_run_id = b.option_run_id AND b.phase = 'entry'
        WHERE r.status NOT IN ('exited', 'settled') AND (
            (b.account_id = :account AND b.execution_environment = 'live')
            OR (b.option_run_id IS NULL AND r.metadata->>'account_id' = :account
                AND r.metadata->>'execution_environment' = 'live')
        )
          {scope}
        ORDER BY r.strategy_run_id
    """), {"account": account_id, "symbols": [key[1] for key in coordinates]}).mappings()

    def decoded(value):
        return json.loads(value) if isinstance(value, str) else value

    owners = {}
    for row in rows:
        if row["option_run_id"] == option_run_id:
            continue
        peer = SimpleNamespace(legs=decoded(row["legs"]), metadata=decoded(row["metadata"]),
                               trades=decoded(row["trades"]))
        current = {leg["leg_id"] for leg in peer.legs}
        remaining = StagedStructureExit.own_open_by_leg(peer)
        for leg in StagedStructureExit.known_run_legs(peer):
            if leg["leg_id"] not in current and not remaining.get(leg["leg_id"]):
                continue  # A fully released generation no longer owns this contract.
            key = StagedStructureExit._coordinate(leg, row["product"])
            if key in coordinates:
                owners[key] = row["strategy_id"]
    return owners


def overlapping_contracts(db, *, account_id, coordinates, strategy_id=None, option_run_id=None):
    """Consult both run ledgers and published books. Neither alone covers every owner."""
    conflicts = set(active_contract_owners(
        db, account_id=account_id, coordinates=coordinates, option_run_id=option_run_id,
    ))
    if option_run_id and not strategy_id:
        strategy_id = db.execute(text("""
            SELECT strategy_id FROM public.strategy_plan_option_runs
            WHERE account_id=:account AND execution_environment='live'
              AND phase='entry' AND option_run_id=:run
        """), {"account": account_id, "run": option_run_id}).scalar_one_or_none()
        if not strategy_id:
            # Legacy runs can predate plan edges. Metadata alone cannot
            # exempt a projected book from the ownership check.
            strategy_id = db.execute(text("""
                SELECT w.strategy_id FROM public.option_run_states r
                JOIN public.strategy_run_bindings w ON w.strategy_run_id = r.metadata->>'worker_run_id'
                    AND w.strategy_id = r.metadata->>'strategy_id'
                    AND w.account_id = r.metadata->>'account_id'
                WHERE r.strategy_run_id = :run AND w.account_id = :account
                  AND w.execution_environment = 'live' AND r.metadata->>'execution_environment' = 'live'
                  AND NOT EXISTS (SELECT 1 FROM public.strategy_plan_option_runs
                                  WHERE phase='entry' AND option_run_id=:run)
            """), {"account": account_id, "run": option_run_id}).scalar_one_or_none()
    book = StrategyPositionProjection
    rows = db.execute(select(book.exchange, book.tradingsymbol, book.product).where(
        book.account_id == account_id, book.execution_environment == "live",
        book.strategy_id != strategy_id, book.net_quantity != 0,
        book.tradingsymbol.in_([key[1] for key in coordinates]),
    ))
    conflicts.update(tuple(row) for row in rows if tuple(row) in coordinates)
    return conflicts


def run_conflicts(factory, run, account_id, coordinates):
    with factory() as db:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET LOCAL statement_timeout = '1s'"))
        return overlapping_contracts(db, account_id=account_id, coordinates=coordinates,
                                     option_run_id=run.strategy_run_id)


def enabled():
    return os.getenv("OPTION_SHARED_HEDGE_RELEASE_ENABLED") == "1"


def fresh(observed_at):
    return enabled() and monotonic() - observed_at <= _MAX_SNAPSHOT_AGE_S


async def peer_inventory(exit_path, run, account, broker, observed_at):
    """Fetch fresh orders outside the transaction. Discard a late response."""
    remaining = _MAX_SNAPSHOT_AGE_S - (monotonic() - observed_at)
    if not enabled() or not exit_path._load_broker_orders or remaining <= 0:
        return None

    def verify(rows):
        if exit_path._terminal_pending(run):
            return False
        with exit_path.session_factory() as db:
            return verified_peer_inventory(exit_path, db, run, account, broker, rows, observed_at)

    try:
        rows = await asyncio.wait_for(exit_path._load_broker_orders(), timeout=remaining)
        remaining = _MAX_SNAPSHOT_AGE_S - (monotonic() - observed_at)
        if remaining > 0 and await asyncio.wait_for(asyncio.to_thread(verify, rows), timeout=remaining):
            return broker, rows, observed_at
    except Exception:
        pass  # Caller retains the hedge and reports the refusal.
    return None


def _contract(leg):
    return (leg["instrument_token"], leg["transaction_type"], leg["expiry_key"], leg["option_type"],
            leg["lot_size"], leg["metadata"]["instrument_id"])


def _confirmed_orders(rows, contracts):
    """Require today's broker inventory to independently confirm every scoped fill."""
    if not isinstance(rows, list):
        return None
    symbols = {k[1] for k in contracts}
    confirmed = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("tradingsymbol"):
            return None
        if row["tradingsymbol"] not in symbols:
            continue
        key = (row.get("exchange"), row["tradingsymbol"], row.get("product"))
        oid = row.get("order_id")
        quantity = row.get("filled_quantity")
        if (not oid or oid in confirmed or key not in contracts or row.get("status") != "COMPLETE"
                or row.get("instrument_token") != contracts[key][0] or row.get("pending_quantity") != 0
                or type(quantity) is not int or quantity <= 0 or quantity != row.get("quantity")
                or row.get("transaction_type") not in ("BUY", "SELL")):
            return None
        confirmed[oid] = (key, quantity if row["transaction_type"] == "BUY" else -quantity)
    return confirmed


def verified_peer_inventory(exit_path, db, run, account, broker, rows, observed_at, *, sending_leg=None):
    """For identical paired spreads only, reconcile both legs independently.

    Called again under the stage claim transaction. No broker I/O under row locks.
    Unknown history, mixed directions, naked peers and ambiguous ownership veto.
    """
    if not fresh(observed_at):
        return False
    contracts = {
        exit_path._coordinate(leg, run.product): _contract(leg)
        for leg in run.legs
    }
    if len(contracts) != 2 or {v[1] for v in contracts.values()} != {"BUY", "SELL"}:
        return False
    if (not all(all(c) for c in contracts.values())
            or len({c[2:5] for c in contracts.values()}) != 1
            or any(c[3] not in ("CE", "PE") for c in contracts.values())):
        return False
    confirmed = _confirmed_orders(rows, contracts)
    if not confirmed:
        return False
    symbols = [key[1] for key in contracts]
    params = dict(account=account, symbols=symbols)
    db.execute(text("SET LOCAL statement_timeout = '1s'"))
    owners = db.execute(text("""
        SELECT b.option_run_id, b.strategy_id, b.worker_run_id,
               o.owner_run_id, o.state, o.action_state, w.strategy_id AS bound_strategy
        FROM public.strategy_plan_option_runs b
        JOIN public.option_run_states r ON r.strategy_run_id=b.option_run_id
        LEFT JOIN public.strategy_run_bindings w
          ON w.strategy_run_id=b.worker_run_id AND w.account_id=b.account_id
         AND w.execution_environment='live'
        LEFT JOIN public.option_protection_owners o
          ON o.option_run_id=b.option_run_id AND o.account_id=b.account_id
         AND o.strategy_id=b.strategy_id AND o.execution_environment='live'
        WHERE b.account_id=:account AND b.phase='entry' AND b.execution_environment='live'
          AND r.status NOT IN ('exited', 'settled')
          AND EXISTS (SELECT FROM jsonb_array_elements(r.legs) leg
                      WHERE leg->>'tradingsymbol'=ANY(:symbols))
        ORDER BY b.option_run_id FOR UPDATE OF r NOWAIT
    """), params).mappings().all()
    if len(owners) < 2 or run.strategy_run_id not in {o.option_run_id for o in owners}:
        return False
    if len({o.strategy_id for o in owners}) != len(owners):
        return False
    if db.scalar(text("""
        SELECT EXISTS (SELECT FROM public.order_state_projection
            WHERE account_id=:account AND tradingsymbol=ANY(:symbols)
            AND (terminal IS NOT TRUE OR dirty_for_trade_sync IS NOT FALSE OR needs_reconcile IS NOT FALSE))
    """), params):
        return False

    factory = exit_path.session_factory
    manual = AccountTruthStore(factory).manual_residual_by_coordinate(account_id=account, db=db)
    for key, (token, *_) in contracts.items():
        claims = open_claims(db, account_id=account, exchange=key[0], tradingsymbol=key[1], product=key[2])
        if sending_leg and key == exit_path._coordinate(sending_leg):
            if (len(claims) != 1 or claims[0]["state"] != "pending"
                    or claims[0]["client_order_ref"] != sending_leg["client_order_ref"]):
                return False
        elif claims:
            return False
        if not token or manual.get((token, *key)):
            return False

    expected, total = {}, Counter()
    for owner in owners:
        worker = owner.worker_run_id
        if (not worker or worker in expected or owner.owner_run_id != worker
                or owner.state != "active" or owner.bound_strategy != owner.strategy_id):
            return False
        held = exit_path._runs().get_run_in_session(db, owner.option_run_id)
        if (held.status != "entered" or held.pending_legs or held.failed_legs
                or held.metadata.get("structure_generation_history") or backup_pending(held)
                or held.metadata.get("owner_exit_action") or held.metadata.get("manual_intervention", {}).get("incident")
                or len(held.legs) != 2 or any(exit_path.outstanding_by_symbol(held))):
            return False
        opened = exit_path.own_open_by_leg(held)
        if len(opened) != 2 or set(opened) != {leg["leg_id"] for leg in held.legs}:
            return False
        net = {}
        for leg in held.legs:
            key = exit_path._coordinate(leg, held.product)
            if key in net or contracts.get(key) != _contract(leg):
                return False
            net[key] = opened[leg["leg_id"]]
        if owner.option_run_id == run.strategy_run_id:
            short = next(k for k in net if contracts[k][1] == "SELL")
            if held != run or net[short] > 0:
                return False
            if net[short] < 0:
                # Legacy first close. Prove the entire spread, before any stage,
                # independently of whether the account net could cover this BUY.
                records = exit_path.stage_records(held)
                if sending_leg:
                    records = [record for record in records if record != exit_path.unresolved_stage(held)]
                if records or sum(net.values()) != 0:
                    return False
            elif any(qty < 0 for qty in net.values()):
                return False
        else:
            if owner.action_state != "none" or exit_path.stage_records(held):
                return False
            for key, quantity in net.items():
                if not quantity or (contracts[key][1] == "SELL") != (quantity < 0):
                    return False
            if sum(net.values()) != 0:
                return False
        expected[worker] = net
        total.update(net)
    if dict(total) != broker:
        return False

    # Run metadata alone cannot allocate shared inventory. Cross-check every
    # worker against the canonical order links and corrected live trade facts.
    store = SqlAttributionStore(session_factory=factory)
    orders, conflicts = store.resolve_owned_orders(account_id=account, db=db)
    if conflicts:
        return False
    actual = {worker: Counter() for worker in expected}
    fills = Counter()
    for fact in store.iter_live_trade_facts(
        account_id=account, owned_orders=orders, bound_run_ids=set(expected), db=db,
    ):
        key = (fact.exchange, fact.tradingsymbol, fact.product)
        if key in contracts:
            if (fact.instrument_token != contracts[key][0] or fact.order_id not in confirmed
                    or confirmed[fact.order_id][0] != key or confirmed[fact.order_id][1] * fact.signed_quantity <= 0):
                return False
            fills[fact.order_id] += fact.signed_quantity
            actual[fact.strategy_run_id][key] += fact.signed_quantity
    return (
        dict(fills) == {oid: qty for oid, (_, qty) in confirmed.items()}
        and all(dict(actual[worker]) == net for worker, net in expected.items())
        and fresh(observed_at)
    )
