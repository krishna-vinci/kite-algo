from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.api.routers.journal import JournalEnvironment, strategy_journal
from backend.api.routers.strategies import _strategies_db, require_strategy_owner
from backend.journaling.strategy_journal import StrategyJournal
from backend.platform.decision_journal import decision_journal


router = APIRouter(tags=["Strategy Performance"])


@router.get("/strategies/{strategy_id}/decisions")
def get_strategy_decisions(
    strategy_id: str,
    environment: JournalEnvironment,
    owner: str = Depends(require_strategy_owner),
    session_factory: Any = Depends(_strategies_db),
):
    return decision_journal(session_factory, owner=owner, strategy_id=strategy_id, environment=environment)


@router.get("/strategies/{strategy_id}/performance")
def get_strategy_performance(
    strategy_id: str,
    environment: JournalEnvironment,
    start: date = Query(..., alias="from"),
    end: date = Query(..., alias="to"),
    owner: str = Depends(require_strategy_owner),
    service: StrategyJournal = Depends(strategy_journal),
):
    try:
        return service.performance(owner=owner, strategy_id=strategy_id, environment=environment, start=start, end=end)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
