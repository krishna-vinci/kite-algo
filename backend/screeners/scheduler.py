"""Screener scheduler (Phase 3 F9): due-occurrence execution + attachments.

Duties (one poll pass):

1. list active screener workflow revisions (active revision, un-archived
   workflow, document with a screener block);
2. compute each schedule's latest DUE bucket (IST-anchored, NSE-calendar
   gated, coalesced — E-19: only the latest due occurrence is ever run);
3. claim the occurrence (unique occurrence_key + lease; concurrent workers
   produce exactly one logical run, stale owners are fenced);
4. resolve universe membership, run the stored-data pipeline, then publish
   everything — run status/results, attachment baselines, signal events,
   outbox deliveries — in ONE fenced transaction via
   ``ScreenerRunRepository.finalize_run``.

Publication semantics: the expensive ranked evaluation runs outside the
transaction; what crosses into it is an ``AttachmentPlan`` (the ranked
results plus the attachment specs, carrying NO baseline state). Attachment
transitions are derived inside ``finalize_run`` after the per-attachment lock
is taken and the baseline is read under it, so an occurrence that published
in between cannot leave this run reasoning about a stale baseline. A crash
mid-publication or a stale-owner rejection rolls back the entire batch, and a
lease takeover re-runs the occurrence to produce exactly one logical
publication.

Failure semantics: any pipeline error finalizes the run as ``failed`` with
the reason (visible, never silent); the claim's unique key prevents the same
occurrence from running twice within a lease, and a crashed execution is
recovered by lease takeover after expiry.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from uuid import uuid4

from sqlalchemy import select, update

from backend.workflows.repository import Workflow, WorkflowRevision
from backend.workflows.screener_repository import (
    AttachmentPlan,
    AttachmentTask,
    ScreenerRun,
    ScreenerRunRepository,
)

logger = logging.getLogger(__name__)

__all__ = ["ScreenerScheduler"]

_IST = timezone(timedelta(hours=5, minutes=30))


def _no_channels(owner_id: str, names):
    """Defensive default resolver: no channels resolve (events still record,
    deliveries are skipped). Production wiring passes the real resolver."""
    logger.warning("no channel resolver wired; screener attachment %s sends nothing", names)
    return {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ScreenerScheduler:
    """Async loop executing due screener occurrences in the alerts worker."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        workflow_repo,
        run_repo: Optional[ScreenerRunRepository] = None,
        pipeline,
        universe_service=None,
        fundamentals_loader=None,
        session_gate: Optional[Callable[[datetime], Tuple[bool, str]]] = None,
        session_hours=None,
        owner_id: str = "screener-scheduler",
        channel_resolver: Optional[Callable[[str, Sequence[str]], Dict[str, str]]] = None,
        poll_interval_s: float = 30.0,
        lease_ttl_s: float = 300.0,
        window_bars: int = 120,
        max_events_per_attachment: int = 100,
        health: Optional[dict] = None,
        activity_tracker: Any = None,
    ) -> None:
        self._sessions = session_factory
        self.workflow_repo = workflow_repo
        self.run_repo = run_repo or ScreenerRunRepository(session_factory)
        from backend.screeners.runner import ScreenerPipeline

        self.pipeline = pipeline or ScreenerPipeline(candle_history=None)
        self.universe_service = universe_service
        self.fundamentals_loader = fundamentals_loader
        self.session_gate = session_gate
        self.session_hours = session_hours
        self.owner_id = owner_id
        self._channel_resolver = channel_resolver
        self.poll_interval_s = max(5.0, float(poll_interval_s))
        self.lease_ttl_s = max(30.0, float(lease_ttl_s))
        self.max_events_per_attachment = int(max_events_per_attachment)
        self.activity_tracker = activity_tracker
        self.health = health if health is not None else {
            "runs_executed": 0,
            "runs_failed": 0,
            "attachment_events": 0,
            "claim_conflicts": 0,
            "last_pass_at": None,
            "last_error": None,
        }
        self._running = False
        self._paused_until = 0.0

    # ------------------------------------------------------------------
    async def run(self) -> None:
        self._running = True
        try:
            while self._running:
                try:
                    if time.monotonic() >= self._paused_until:
                        poll = asyncio.create_task(asyncio.to_thread(self._tracked_poll_once))
                        try:
                            await asyncio.shield(poll)
                        except asyncio.CancelledError:
                            # The owner lock must outlive the synchronous poll.
                            await asyncio.gather(poll, return_exceptions=True)
                            raise
                except Exception:
                    self.health["last_error"] = "poll_failed"
                    logger.exception("screener scheduler pass failed")
                await asyncio.sleep(self.poll_interval_s)
        finally:
            self._running = False

    def stop(self) -> None:
        self._running = False

    def pause_for(self, seconds: float) -> None:
        self._paused_until = max(
            self._paused_until, time.monotonic() + max(0.0, float(seconds))
        )
        self.health["paused_until_monotonic"] = self._paused_until

    def _tracked_poll_once(self) -> int:
        if self.activity_tracker is None:
            return self.poll_once()
        with self.activity_tracker.track("alerts-screener"):
            return self.poll_once()

    # ------------------------------------------------------------------
    def poll_once(self, *, now: Optional[datetime] = None) -> int:
        """One scheduler pass; returns the number of runs executed."""
        timestamp = now or _utcnow()
        executed = 0
        try:
            self._recover_stale_manual_runs(timestamp)
        except Exception:
            self.health["last_error"] = "stale_run_recovery_failed"
            logger.exception("stale manual screener run recovery failed")
        for workflow, revision in self._active_screener_revisions():
            try:
                if self._execute_workflow(workflow, revision, timestamp):
                    executed += 1
            except Exception:
                self.health["last_error"] = "run_failed"
                logger.exception(
                    "screener run failed for workflow %s", workflow.id
                )
        self.health["last_pass_at"] = timestamp.isoformat()
        return executed

    # ------------------------------------------------------------------
    def _recover_stale_manual_runs(self, now: datetime) -> int:
        """Fail manual runs whose lease expired (the process running them died).

        Nothing re-claims a manual occurrence, so without this it stays
        ``running`` forever. Scheduled runs are left to lease takeover.
        """
        session = self._sessions()
        try:
            result = session.execute(
                update(ScreenerRun)
                .where(
                    ScreenerRun.triggered_by == "manual",
                    ScreenerRun.status == "running",
                    ScreenerRun.lease_expires_at <= now,
                )
                .values(
                    status="failed",
                    failure_reason="lease_expired",
                    completed_at=now,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            session.commit()
            recovered = int(result.rowcount or 0)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        if recovered:
            logger.warning("marked %d stale manual screener run(s) as failed", recovered)
        return recovered

    def _still_active(self, workflow_id: str, revision_id: str) -> bool:
        """Re-check just before claiming: earlier runs in this pass can be slow
        enough for the operator to pause, replace or archive in between."""
        session = self._sessions()
        try:
            return session.execute(
                select(WorkflowRevision.id)
                .join(Workflow, WorkflowRevision.workflow_id == Workflow.id)
                .where(
                    Workflow.id == workflow_id,
                    Workflow.archived_at.is_(None),
                    WorkflowRevision.id == revision_id,
                    WorkflowRevision.status == "active",
                )
            ).first() is not None
        finally:
            session.close()

    def _active_screener_revisions(self) -> List[Tuple[Workflow, WorkflowRevision]]:
        session = self._sessions()
        try:
            rows = session.execute(
                select(Workflow, WorkflowRevision)
                .join(
                    WorkflowRevision,
                    WorkflowRevision.workflow_id == Workflow.id,
                )
                .where(
                    WorkflowRevision.status == "active",
                    Workflow.archived_at.is_(None),
                )
            ).all()
            out = []
            for workflow, revision in rows:
                document = revision.document or {}
                if isinstance(document, dict) and document.get("screener"):
                    out.append((workflow, revision))
            return out
        finally:
            session.close()

    # ------------------------------------------------------------------
    def _execute_workflow(
        self, workflow: Workflow, revision: WorkflowRevision, now: datetime
    ) -> bool:
        from backend.workflows.parser import parse_workflow_dict

        try:
            document = parse_workflow_dict(revision.document)
        except Exception:
            logger.warning(
                "screener workflow %s revision %s no longer parses; skipping",
                workflow.id, revision.id,
            )
            return False
        screener = document.screener
        if screener is None or screener.schedule is None:
            return False  # without a schedule it runs only when asked
        bucket = self._latest_bucket(screener.schedule, now, revision.activated_at)
        if bucket is None or not self._still_active(workflow.id, revision.id):
            return False
        occurrence_key = f"{workflow.id}:{int(bucket.timestamp())}"
        run = self.run_repo.claim_run(
            owner_id=workflow.owner_id,
            workflow_id=workflow.id,
            revision_id=revision.id,
            occurrence_key=occurrence_key,
            scheduled_for=bucket,
            lease_owner=self.owner_id,
            lease_ttl_s=self.lease_ttl_s,
            triggered_by="schedule",
            now=now,
        )
        if run is None:
            self.health["claim_conflicts"] += 1
            return False
        self._run_pipeline(workflow, revision, document, run, now)
        return True

    def _latest_bucket(self, schedule, now: datetime, activated_at=None) -> Optional[datetime]:
        from backend.screeners.runner import compute_screener_bucket

        every_s = parse_duration_seconds(schedule.every)
        return compute_screener_bucket(
            every_s, schedule.at, now, session_gate=self.session_gate,
            session_hours=self.session_hours, activated_at=activated_at,
        )

    # ------------------------------------------------------------------
    def execute_manual(
        self,
        workflow: Workflow,
        revision: WorkflowRevision,
        *,
        idempotency_key: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Optional[ScreenerRun]:
        from backend.workflows.parser import parse_workflow_dict

        timestamp = now or _utcnow()
        document = parse_workflow_dict(revision.document)
        nonce = idempotency_key or uuid4().hex
        occurrence_key = f"{workflow.id}:manual:{nonce}"
        run = self.run_repo.claim_run(
            owner_id=workflow.owner_id,
            workflow_id=workflow.id,
            revision_id=revision.id,
            occurrence_key=occurrence_key,
            scheduled_for=timestamp,
            lease_owner=self.owner_id,
            lease_ttl_s=self.lease_ttl_s,
            triggered_by="manual",
            now=timestamp,
        )
        if run is None:
            # already finalized for this idempotency key
            return None
        self._run_pipeline(workflow, revision, document, run, timestamp)
        return self.run_repo.get_run(run.id)

    # ------------------------------------------------------------------
    def _run_pipeline(
        self,
        workflow: Workflow,
        revision: WorkflowRevision,
        document,
        run,
        now: datetime,
    ) -> None:
        members_by_key = self._resolve_universe(workflow.owner_id, document)
        universe_revision = members_by_key.get("__universe_revision__")
        member_keys = members_by_key.get("__members__", [])
        if document.universe is not None and not members_by_key.get("__resolution_ok__", True):
            self.health["runs_failed"] += 1
            published = self.run_repo.finalize_run(
                run.id,
                self.owner_id,
                status="failed",
                as_of=run.scheduled_for,
                coverage={"expected": len(member_keys), "universe_resolution": "failed"},
                data_freshness={},
                members=[],
                failure_reason="universe_resolution_failed",
                now=now,
            )
            if published:
                self.health["runs_executed"] += 1
            return
        try:
            context_loader = (
                self.fundamentals_loader.for_scan(document, run.scheduled_for)
                if self.fundamentals_loader else None
            )
            outcome = self.pipeline.evaluate(
                document,
                member_keys,
                as_of=run.scheduled_for,
                context_loader=context_loader,
            )
        except Exception as exc:
            self.health["runs_failed"] += 1
            published = self.run_repo.finalize_run(
                run.id,
                self.owner_id,
                status="failed",
                as_of=run.scheduled_for,
                coverage={"expected": 0, "error": "pipeline_exception"},
                data_freshness={},
                members=[],
                failure_reason=str(exc)[:500],
                universe_revision=universe_revision,
                now=now,
            )
            if published:
                self.health["runs_executed"] += 1
            return

        results = outcome["members"]
        coverage = outcome["coverage"]
        attachment_plan = None
        if outcome["status"] == "complete":
            attachment_plan = _build_attachment_plan(
                workflow=workflow,
                revision=revision,
                document=document,
                run=run,
                results=results,
                channel_resolver=self._channel_resolver or _no_channels,
                owner_id=workflow.owner_id,
                max_events=self.max_events_per_attachment,
            )
        member_payloads = [
            {
                "instrument_key": m.instrument_key,
                "passed": m.passed,
                "exclusion_reason": m.exclusion_reason,
                "values": m.values,
                "rank": m.rank,
                "score": m.score,
            }
            for m in results
        ]
        # Single fenced publication: run status/results, attachment baselines,
        # signal events and outbox entries commit together or not at all. The
        # attachment transitions are derived inside this call, from the
        # baseline read under the attachment lock.
        published = self.run_repo.finalize_run(
            run.id,
            self.owner_id,
            status=outcome["status"],
            as_of=run.scheduled_for,
            coverage=coverage,
            data_freshness=outcome["data_freshness"],
            members=member_payloads,
            universe_revision=universe_revision if isinstance(universe_revision, int) else None,
            attachment_plan=attachment_plan,
            now=now,
        )
        if published:
            self.health["runs_executed"] += 1
            published_run = self.run_repo.get_run(run.id)
            published_events = int((published_run.coverage or {}).get("attachment_events_published", 0)) if published_run else 0
            self.health["attachment_events"] += published_events
            if outcome["status"] == "complete":
                self._refresh_dependent_universes(workflow, now)

    def _refresh_dependent_universes(self, workflow: Workflow, now: datetime) -> None:
        """Re-materialize screener-sourced universes fed by this workflow.

        The evaluation worker consumes the latest persisted universe revision;
        without this refresh a new complete run would never reach downstream
        alerts. Best-effort: failures are logged and surfaced in health, and
        partial runs never refresh (E-18 — never replace a complete
        downstream universe with partial data)."""
        if self.universe_service is None:
            return
        try:
            session = self._sessions()
            try:
                from backend.workflows.universes import Universe

                dependents = session.execute(
                    select(Universe).where(
                        Universe.owner_id == workflow.owner_id,
                        Universe.kind == "screener",
                    )
                ).scalars().all()
            finally:
                session.close()
            for universe in dependents:
                source_ref = str((universe.source_config or {}).get("workflow") or "").strip()
                if source_ref not in (workflow.name, str(workflow.id)):
                    continue
                try:
                    self.universe_service.resolve_membership(
                        workflow.owner_id, universe.name
                    )
                except Exception:
                    logger.warning(
                        "dependent universe %s refresh failed after run of %s",
                        universe.name, workflow.name, exc_info=True,
                    )
        except Exception:
            logger.warning(
                "dependent universe refresh pass failed for %s", workflow.name,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    def resolve_members(self, owner_id: str, document) -> Dict[str, Any]:
        """Public wrapper: resolve a screener document's member keys.

        Used by the operator warm/status endpoints so they act on exactly the
        members a run would scan.
        """
        return self._resolve_universe(owner_id, document)

    def _resolve_universe(self, owner_id: str, document) -> Dict[str, Any]:
        """Resolve the document universe expression to member keys.

        Returns {"__members__": [...], "__universe_revision__": int|None,
        "__resolution_ok__": bool}. A failed reference resolution marks the
        run failed with an explicit reason — recorded in history, never
        silently skipped and never presented as a successful empty scan.
        """
        members: Set[str] = {str(inst.key()) for inst in document.instruments}
        universe_revision = None
        resolution_ok = True
        if document.universe is not None:
            if self.universe_service is None:
                resolution_ok = False
            else:
                for ref in document.universe.refs:
                    resolved = self._resolve_ref(owner_id, ref)
                    if resolved is None:
                        resolution_ok = False
                        continue
                    revision, keys = resolved
                    if isinstance(revision, int):
                        universe_revision = max(universe_revision or 0, revision)
                    members |= keys
                for ref in document.universe.intersect:
                    resolved = self._resolve_ref(owner_id, ref)
                    if resolved is None:
                        resolution_ok = False
                        continue
                    revision, keys = resolved
                    if isinstance(revision, int):
                        universe_revision = max(universe_revision or 0, revision)
                    members &= keys
                for ref in document.universe.exclude:
                    resolved = self._resolve_ref(owner_id, ref)
                    if resolved is None:
                        resolution_ok = False
                        continue
                    _revision, keys = resolved
                    members -= keys
        return {
            "__members__": sorted(members),
            "__universe_revision__": universe_revision,
            "__resolution_ok__": resolution_ok,
        }

    def _resolve_ref(self, owner_id: str, ref) -> Optional[Tuple[Optional[int], set]]:
        try:
            if ref.kind in ("universe", "watchlist"):
                latest = self.universe_service.latest_revision(owner_id, ref.name)
                if latest is None:
                    return None
                return int(latest.get("revision") or 0) or None, set(latest.get("members") or ())
            preview = self.universe_service.preview_membership(
                owner_id, "index", {"source_list": ref.name}
            )
            return None, set(preview.get("members") or ())
        except Exception:
            logger.warning("screener universe ref %s failed", ref.name, exc_info=True)
            return None


# ---------------------------------------------------------------------------
# attachments (Phase 3B)
# ---------------------------------------------------------------------------


def _build_attachment_plan(
    *,
    workflow: Workflow,
    revision: WorkflowRevision,
    document,
    run,
    results: Sequence,
    channel_resolver: Callable[[str, Sequence[str]], Dict[str, str]],
    owner_id: str,
    max_events: int = 100,
) -> Optional[AttachmentPlan]:
    """Describe the attachment work a COMPLETE run must publish.

    Deliberately carries NO baseline state: the ranked ``results`` come from
    the pipeline run outside the transaction, while every baseline-dependent
    decision (entry/exit/rank-delta, hysteresis counters) is derived inside
    ``finalize_run`` after the attachment lock is held. Deriving them here
    would reintroduce exactly the race this plan exists to remove — an
    occurrence publishing between this call and finalization would leave the
    transitions describing a superseded baseline.

    Returns ``None`` for documents without a screener block or without
    attachments. Partial runs never build a plan (E-18).
    """
    if document.screener is None or not document.screener.attachments:
        return None
    return AttachmentPlan(
        owner_id=owner_id,
        workflow_id=workflow.id,
        revision_id=revision.id,
        run_id=run.id,
        scheduled_for=run.scheduled_for,
        screener_name=document.name,
        tasks=tuple(
            AttachmentTask(
                attachment_id=attachment.id,
                spec=attachment,
                results=tuple(results),
            )
            for attachment in document.screener.attachments
        ),
        channel_resolver=channel_resolver,
        max_events=max_events,
    )


def parse_duration_seconds(value: str) -> int:
    """Schedule durations were parsed/validated by the workflow parser and are
    stored normalized as ``<seconds>s``."""
    text = str(value).strip()
    if text.endswith("s") and text[:-1].isdigit():
        return int(text[:-1])
    if text.isdigit():
        return int(text)
    raise ValueError(f"unsupported schedule duration {value!r}")
