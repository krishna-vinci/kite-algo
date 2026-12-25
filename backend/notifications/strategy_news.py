"""Tells a destination that asked for it when a strategy run starts, stops or fails.

It only reads the job ledger. Starting, stopping and recovering strategies never
wait for it, and one job state can produce one message at most. The message
sender calls it between polls, so there is no loop of its own.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import and_, or_, select

from backend.notifications.preferences import KEY
from backend.notifications.repository import (
    ChannelReference,
    RunNotificationError,
    SqlAlchemyNotificationRepository,
)

__all__ = ["StrategyNews"]

logger = logging.getLogger(__name__)

#: How far back one pass looks. A restart shorter than this misses nothing.
LOOK_BACK = timedelta(minutes=15)
CHECK_EVERY = timedelta(seconds=20)
FAILED = ("failed", "hung", "recovery_required")


def _news(job: Any) -> Optional[tuple[str, str]]:
    """``(what happened, sentence)`` for a job's current state."""
    if job.status in FAILED:
        return "failed", "The run failed and may need your attention."
    if job.completion_state == "timeout":
        return "failed", "It ran past its time limit and was stopped."
    if job.completion_state == "stop_requested":
        return "stopped", "It was stopped on request."
    if job.completion_state == "exited":
        if job.exit_code in (0, None):
            return "stopped", "The run finished normally."
        return "failed", "The strategy's program ended with an error."
    if job.status == "running":
        return "started", "The run started."
    return None


class StrategyNews:
    def __init__(
        self,
        session_factory: Callable[[], Any],
        *,
        repository: Any = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.session_factory = session_factory
        self.repository = repository or SqlAlchemyNotificationRepository(session_factory)
        self.clock = clock
        self._next_check: Optional[datetime] = None

    async def poll(self) -> None:
        """Look for news when it is due. A failure never reaches the sender."""
        now = self.clock()
        if self._next_check is not None and now < self._next_check:
            return
        self._next_check = now + CHECK_EVERY
        try:
            await asyncio.to_thread(self.run_once)
        except Exception:
            logger.warning("strategy news pass failed; retrying", exc_info=True)

    def _wanted(self, session: Any) -> Dict[str, Dict[str, str]]:
        """``{owner: {destination: "problems" | "all"}}``."""
        wanted: Dict[str, Dict[str, str]] = {}
        for channel in session.execute(
            select(ChannelReference).where(ChannelReference.enabled.is_(True))
        ).scalars():
            choice = ((channel.destination or {}).get(KEY) or {}).get("strategy")
            if choice:
                wanted.setdefault(str(channel.owner_id), {})[str(channel.name)] = choice
        return wanted

    def run_once(self) -> int:
        from backend.strategies.models import HostedStrategy, StrategyJob

        now = self.clock()
        with self.session_factory() as session:
            wanted = self._wanted(session)
            if not wanted:
                return 0
            since = now - LOOK_BACK
            rows: List[Any] = session.execute(
                select(StrategyJob, HostedStrategy.name)
                .join(HostedStrategy, HostedStrategy.id == StrategyJob.strategy_id)
                .where(
                    StrategyJob.owner_id.in_(wanted),
                    # Clearing up an old run touches it again; when it ended is what counts.
                    or_(and_(StrategyJob.completion_at.is_(None), StrategyJob.updated_at >= since),
                        StrategyJob.completion_at >= since),
                )
                .order_by(StrategyJob.updated_at).limit(200)
            ).all()
        sent = 0
        for job, name in rows:
            news = _news(job)
            if news is None:
                continue
            what, sentence = news
            channels = [channel for channel, choice in wanted[str(job.owner_id)].items()
                        if choice == "all" or what == "failed"]
            if not channels:
                continue
            book = "Real money" if job.execution_mode == "live" else "Paper"
            for channel in channels:
                try:
                    result = self.repository.enqueue_run_notification(
                        owner_id=str(job.owner_id), run_id=str(job.run_id or job.id), channel_names=[channel],
                        text=f"{sentence} {book}.", subject=f"[Strategy] {name} {what}",
                        idempotency_key=f"news:{job.id}:{job.attempt}:{what}:{channel}",
                        occurred_at=now,
                    )
                    sent += result["status"] == "accepted"
                except RunNotificationError as exc:
                    logger.info("strategy news for %s not queued: %s", job.id, exc.code)
        return sent
