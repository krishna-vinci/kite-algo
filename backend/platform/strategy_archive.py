"""Archive lifecycle, serialized with hosted launch and schedule changes."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select

from backend.options.protection.staged_exit import StagedStructureExit, unresolved_stage_claim
from backend.platform.strategy_overview import broker_flat_coordinates, covered_option_coordinates, linked_runs
from backend.strategies.attribution_models import OrderRequestStep, StrategyPositionProjection
from backend.strategies.models import HostedExecutionRequest, HostedStrategy, HostedStrategySchedule, StrategyJob

ACTIVE_JOBS = ("queued", "starting", "running", "fencing")
OPEN_STEPS = ("pending", "withheld", "releasing", "partial", "finalizing", "rejecting", "repair_required", "uncertain")
OPEN_REQUESTS = ("requested", "awaiting_approval", "queued", "dispatching", "dispatch_unresolved")


def _conflict(code, message):
    return HTTPException(409, detail={"code": code, "message": message})


def archive_strategy(factory, owner, strategy_id, *, archive):
    with factory() as db:
        strategy = db.scalar(select(HostedStrategy).where(
            HostedStrategy.id == strategy_id, HostedStrategy.owner_id == owner,
        ).with_for_update())
        if strategy is None:
            raise HTTPException(404, detail={"code": "STRATEGY_NOT_FOUND", "message": "Strategy not found."})
        schedule = db.scalar(select(HostedStrategySchedule).where(
            HostedStrategySchedule.strategy_id == strategy_id,
        ))
        runs = linked_runs(db, factory, [strategy_id], lock=True).get(strategy_id, [])
        now = datetime.now(timezone.utc)
        broker_flat = broker_flat_coordinates(db, {strategy.default_account_scope}, now).get(
            strategy.default_account_scope, set(),
        ) if runs else set()
        covered = {
            mode: covered_option_coordinates(
                [(link, run) for link, run in runs if link.execution_environment == mode], broker_flat,
            )
            for mode in {link.execution_environment for link, _ in runs}
        }
        held = db.execute(select(
            StrategyPositionProjection.execution_environment, StrategyPositionProjection.exchange,
            StrategyPositionProjection.tradingsymbol, StrategyPositionProjection.product,
        ).where(StrategyPositionProjection.strategy_id == strategy_id,
                StrategyPositionProjection.net_quantity != 0))
        if any(any(StagedStructureExit.own_open_by_leg(run).values()) for _, run in runs) or any(
            (exchange, symbol, product) not in covered.get(mode, set()) for mode, exchange, symbol, product in held
        ):
            raise _conflict("STRATEGY_HOLDS_POSITIONS", "The strategy still holds positions.")
        if (
            any(unresolved_stage_claim(run.orders) or run.status in {
                "entering", "partial_entry", "adjusting", "exiting", "partial_exit",
            } for _, run in runs)
            or db.scalar(select(StrategyJob.id).where(
                StrategyJob.strategy_id == strategy_id, StrategyJob.status.in_(ACTIVE_JOBS),
            ).limit(1))
            or db.scalar(select(HostedExecutionRequest.request_id).where(
                HostedExecutionRequest.strategy_id == strategy_id, HostedExecutionRequest.status.in_(OPEN_REQUESTS),
            ).limit(1))
            or db.scalar(select(OrderRequestStep.submission_id).where(
                OrderRequestStep.strategy_id == strategy_id, OrderRequestStep.state.in_(OPEN_STEPS),
            ).limit(1))
        ):
            raise _conflict("STRATEGY_JOB_ACTIVE", "The strategy still has active work.")
        if archive and strategy.archived_at is None:
            strategy.archived_at, strategy.status, strategy.updated_at = now, "disabled", now
            if schedule is not None:
                schedule.enabled, schedule.updated_at = False, now
        elif not archive and strategy.archived_at is not None:
            strategy.archived_at, strategy.status, strategy.updated_at = None, "active", now
        result = {
            "strategy_id": strategy_id, "archived_at": strategy.archived_at,
            "schedule_enabled": bool(schedule.enabled and schedule.manual_paused_at is None) if schedule is not None else None,
        }
        db.commit()
        return result
