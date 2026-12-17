"""Owner view of the execution evidence recorded for a hosted job."""

from fastapi import APIRouter, Depends

from backend.api.routers.strategies import (
    _authorized_job,
    _repository,
    _strategies_db,
    require_strategy_owner,
)
from backend.api.services.execution_diagnostics import execution_diagnostics


router = APIRouter(prefix="/strategies", tags=["Hosted strategies (operator)"])


@router.get("/{strategy_id}/jobs/{job_id}/execution-diagnostics")
def read_execution_diagnostics(
    strategy_id: str,
    job_id: str,
    owner: str = Depends(require_strategy_owner),
    repo=Depends(_repository),
    session_factory=Depends(_strategies_db),
):
    job = _authorized_job(repo, owner, strategy_id, job_id)
    with session_factory() as db:
        return execution_diagnostics(db, job)
