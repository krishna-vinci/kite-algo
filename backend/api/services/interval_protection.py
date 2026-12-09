"""Use the attributed MIS book for an interval's protection and exit."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from sqlalchemy import bindparam, text

from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService


def _book(factory, run_id, *, refresh=False):
    store = SqlAttributionStore(factory)
    scope = _scope(store, run_id)
    if refresh:
        published = StrategyAttributionService(store).publish_now(**scope)
        if published["unresolved"] or published["anomalies"]:
            raise ValueError("MIS protection cannot verify the attributed book")
    legs = [leg for leg in store.open_positions_for_run(strategy_run_id=run_id)["legs"] if leg["product"] == "MIS"]
    if not legs:
        return scope, []
    if any(leg["identity_kind"] != "canonical" for leg in legs):
        raise ValueError("MIS protection cannot size an unresolved instrument")
    with factory() as db:
        types = dict(db.execute(text("""
            SELECT CAST(instrument_id AS text), instrument_type
            FROM public.instrument_catalog_records WHERE instrument_id IN :ids
        """).bindparams(bindparam("ids", expanding=True)), {"ids": [leg["identity_key"] for leg in legs]}).all())
    if any(not types.get(leg["identity_key"]) for leg in legs):
        raise ValueError("MIS protection instrument type is unknown")
    return scope, [leg for leg in legs if types[leg["identity_key"]] not in ("CE", "PE")]


def _scope(store, run_id):
    scope = store.run_binding(strategy_run_id=run_id, strict=True)
    if scope is None:
        raise ValueError("MIS protection run is unbound")
    scope.pop("owner_id")
    return scope


def _priced_book(factory, run_id, environment):
    from backend.platform.owner_views import strategy_fills, trade_results

    scope, legs = _book(factory, run_id)
    strategy = SimpleNamespace(
        id=scope["strategy_id"], default_account_scope=scope["account_id"], default_execution_mode=environment,
    )
    average = trade_results(strategy_fills(factory, strategy))["open"]
    if environment == "paper" and {
        leg["instrument_token"]: leg["net_quantity"] for leg in legs
    } != {token: qty for (token, product), (qty, _) in average.items() if product == "MIS"}:
        _, legs = _book(factory, run_id, refresh=True)
    for leg in legs:
        qty, price = average.get((leg["instrument_token"], "MIS"), (0, 0))
        if qty == leg["net_quantity"]:
            leg["average_price"] = price
    return legs


async def load_interval_pnl(request, run):
    app = request.app.state
    environment = run["execution_mode"]
    factory = app.algo_worker_repository.session_factory
    legs = await asyncio.to_thread(_priced_book, factory, run["strategy_run_id"], environment)
    if legs and environment == "live":
        from backend.broker_api.orders.order_runtime import realtime_positions_service

        reader = getattr(app, "algo_worker_realtime_positions_service", realtime_positions_service)
        try:
            positions = await reader.get_positions(run["account_scope"], "interval-protection")
        except Exception:
            positions = {}  # The square-off clock does not require a quote.
        marks = {(int(position.instrument_token), position.product): position.last_price for position in positions.values()}
        for leg in legs:
            leg["last_price"] = marks.get((leg["instrument_token"], "MIS"))
    elif legs and environment == "paper":
        paper = app.paper_runtime_service
        for leg in legs:
            try:
                quote = await paper._market_snapshot(
                    leg["instrument_token"], exchange=leg["exchange"], tradingsymbol=leg["tradingsymbol"],
                )
            except Exception:
                quote = {}
            leg["last_price"] = quote.get("last_price")
    return {"legs": legs}


def _orders_pending(factory, scope, *, check_live_work=True):
    from backend.strategies.continuation import interval_paper_work_pending
    from backend.strategies.conversion import pending
    from backend.strategies.settlement import ExecutionBarrier, enumerate_inflight_work

    with factory() as db:
        ExecutionBarrier(factory).lock_book(db, **scope)
        if scope["execution_environment"] == "live" and pending(db, scope["account_id"], strategy=scope["strategy_id"]):
            return True
        if db.execute(text("""
            SELECT 1 FROM public.hosted_execution_requests
            WHERE strategy_id = :strategy_id AND account_id = :account_id
              AND execution_environment = :execution_environment
              AND status IN ('dispatching', 'dispatch_unresolved') LIMIT 1
        """), scope).first():
            return True
        if scope["execution_environment"] == "paper":
            return interval_paper_work_pending(db, account_id=scope["account_id"], strategy_id=scope["strategy_id"])
        return check_live_work and bool(enumerate_inflight_work(db=db, **scope))


async def _exit_paper(factory, paper, run_id, scope, claim_id, legs):
    from backend.api.services.owner_actions import target_zero_reduction_payload
    from backend.strategies.execution import ExecutionRefusal, PaperPlanExecutor
    from backend.strategies.proposals import ProposalStore, ProposalSubmission

    store = ProposalStore(session_factory=factory)
    executor = PaperPlanExecutor(session_factory=factory, paper_service=paper)
    account = scope["account_id"]
    positions = await paper.list_positions(account, only_open=True)
    account_net = {(row.instrument_token, row.product): row.net_quantity for row in positions}
    for leg in legs:
        net = leg["net_quantity"]
        broker_net = account_net.get((leg["instrument_token"], "MIS"), 0)
        if not broker_net or (broker_net > 0) != (net > 0) or abs(broker_net) < abs(net):
            continue
        result = await asyncio.to_thread(store.submit, ProposalSubmission(
            strategy_id=scope["strategy_id"], account_id=account, strategy_run_id=run_id,
            evaluation_id=f"interval-protection:{claim_id}:{leg['identity_key']}:{net}",
            evaluation_kind="run_now", target_kind="single_instrument",
            payload=target_zero_reduction_payload(leg),
        ))
        if result.get("plan") is not None:
            try:
                await executor.execute(result["plan"], actor="host:protection")
            except ExecutionRefusal as exc:
                if exc.reason_code != "PLAN_ALREADY_EXECUTED":
                    raise


async def submit_interval_exit(request, run, state):
    from backend.execution.reduction.models import ReductionAuthority, ReductionTarget

    app = request.app.state
    factory = app.algo_worker_repository.session_factory
    run_id = run["strategy_run_id"]
    claim_id = state["exit_claim_id"]
    scope = await asyncio.to_thread(_scope, SqlAttributionStore(factory), run_id)
    live = scope["execution_environment"] == "live"
    if live:
        executor = app.reduction_executor
        existing = await asyncio.to_thread(executor.store.owner_attempts, claim_id, "interval_protection")
    if await asyncio.to_thread(_orders_pending, factory, scope, check_live_work=not live or not existing):
        return {"status": "deferred"}
    scope, legs = await asyncio.to_thread(_book, factory, run_id, refresh=True)
    if live:
        # Operation identity belongs to the durable stop claim, including after restart.
        authority = ReductionAuthority("interval_protection", claim_id, claim_id, "host:protection", state["triggered_rule"])
        for leg in legs:
            await executor.reduce(ReductionTarget(
                scope["account_id"], leg["exchange"], leg["tradingsymbol"], leg["instrument_token"],
                "MIS", None, scope["strategy_id"], run_id,
                "SELL" if leg["net_quantity"] > 0 else "BUY",
            ), authority)
        live_coordinates = {(leg["exchange"], leg["tradingsymbol"]) for leg in legs}
        for op in existing:
            if (op["exchange"], op["tradingsymbol"]) not in live_coordinates and not op["accounting_complete"]:
                await executor.resume(op["op_id"], settle_only=True)
        operations = await asyncio.to_thread(executor.store.owner_attempts, claim_id, "interval_protection")
        if any(not op["accounting_complete"] or op["state"] in ("open", "working", "partial", "uncertain") for op in operations):
            return {"status": "deferred"}
    elif scope["execution_environment"] == "paper":
        await _exit_paper(factory, app.paper_runtime_service, run_id, scope, claim_id, legs)
    _, remaining = await asyncio.to_thread(_book, factory, run_id, refresh=True)
    return {"status": "deferred" if remaining else "closed", "remaining_legs": remaining}
