"""Phase 3 F9: scheduler claim/fence idempotency + attachment semantics.

- concurrent claim attempts resolve to ONE logical run (unique occurrence);
- a stale owner cannot finalize (compare-and-swap fencing);
- first complete run is a silent baseline unless initial_match;
- entry/exit use exit_after consecutive absences; top_n uses rank-band
  hysteresis; rank_delta compares against the previous complete rank;
- partial runs never evaluate attachments (no exits, no baseline advance).

Attachment transitions are DERIVED INSIDE ``finalize_run`` (after the
per-attachment lock, from the baseline read under it) and published in the
run's single fenced transaction — the ``_evaluate`` helper below drives that
path exactly as the scheduler does.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.notifications.repository import Delivery  # noqa: F401
from backend.workflows.repository import SignalEvent  # noqa: F401
from backend.screeners.scheduler import ScreenerScheduler, _build_attachment_plan
from backend.workflows.compiler import compile_document
from backend.workflows.models import AttachmentSpec, ScreenerSpec, ScheduleSpec
from backend.workflows.parser import parse_workflow_dict
from backend.workflows.repository import Base, SqlAlchemyWorkflowRepository
from backend.workflows.screener_repository import (
    ScreenerRunMember,
    ScreenerRunRepository,
)

T0 = datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _attach_public_schema(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("ATTACH DATABASE ':memory:' AS public")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


class _History:
    def __init__(self, closes):
        self.closes = closes

    def recent_bars(self, key, timeframe, limit):
        return []


def _doc(attachments):
    return {
        "version": 1,
        "name": "scr",
        "session": "nse_equity",
        "universe": {"union": [{"universe": "u"}]},
        "stages": [
            {
                "id": "scan",
                "type": "filter",
                "clock": "candle_close",
                "timeframe": "1d",
                "conditions": {"all": [{"left": {"field": "close"}, "op": "gt", "right": {"value": 1}}]},
            }
        ],
        "alerts": [],
        "screener": {
            "schedule": {"every": "1d", "at": "session_close"},
            "rank": {"by": {"field": "change_pct"}, "direction": "desc"},
            "attachments": attachments,
        },
    }


def _activate(session_factory, doc_dict, name="scr"):
    repo = SqlAlchemyWorkflowRepository(session_factory)
    compiled = compile_document(parse_workflow_dict(doc_dict))
    workflow, revision = repo.create_workflow(
        "owner-1", name, compiled.document.to_document_dict(), compiled.canonical_hash,
    )
    repo.activate_revision(workflow.id, revision.id)
    return repo.get_workflow(workflow.id), repo.get_active_revision(workflow.id)


def _member(key, *, passed=True, rank=None, score=5.0):
    from backend.screeners.runner import MemberResult

    return MemberResult(
        instrument_key=key,
        matched=True if passed else False,
        exclusion_reason=None if passed else "condition_filter",
        values={"close": 100.0, "score": score},
        score=score if passed else None,
        rank=rank,
        passed=passed,
    )


def _run_row(session_factory, workflow, revision, bucket=T0, status="running"):
    repo = ScreenerRunRepository(session_factory)
    return repo.claim_run(
        owner_id="owner-1",
        workflow_id=workflow.id,
        revision_id=revision.id,
        occurrence_key=f"{workflow.id}:{int(bucket.timestamp())}",
        scheduled_for=bucket,
        lease_owner="worker-a",
        lease_ttl_s=300,
        now=bucket,
    )


def _channels(owner_id, names):
    return {name: f"chan-{name}" for name in names}


# ---------------------------------------------------------------------------
# claim + fence
# ---------------------------------------------------------------------------


def test_concurrent_claims_resolve_to_one_run(session_factory):
    workflow, revision = _activate(session_factory, _doc([]))
    repo = ScreenerRunRepository(session_factory)
    key = f"{workflow.id}:{int(T0.timestamp())}"
    first = repo.claim_run(
        owner_id="owner-1", workflow_id=workflow.id, revision_id=revision.id,
        occurrence_key=key, scheduled_for=T0, lease_owner="worker-a",
        lease_ttl_s=300, now=T0,
    )
    second = repo.claim_run(
        owner_id="owner-1", workflow_id=workflow.id, revision_id=revision.id,
        occurrence_key=key, scheduled_for=T0, lease_owner="worker-b",
        lease_ttl_s=300, now=T0,
    )
    assert first is not None and second is None
    assert repo.get_run(first.id).lease_owner == "worker-a"


def test_stale_lease_takeover_then_old_owner_cannot_finalize(session_factory):
    workflow, revision = _activate(session_factory, _doc([]))
    repo = ScreenerRunRepository(session_factory)
    key = f"{workflow.id}:{int(T0.timestamp())}"
    run = repo.claim_run(
        owner_id="owner-1", workflow_id=workflow.id, revision_id=revision.id,
        occurrence_key=key, scheduled_for=T0, lease_owner="worker-a",
        lease_ttl_s=10, now=T0,
    )
    later = T0 + timedelta(seconds=60)
    taken = repo.claim_run(
        owner_id="owner-1", workflow_id=workflow.id, revision_id=revision.id,
        occurrence_key=key, scheduled_for=T0, lease_owner="worker-b",
        lease_ttl_s=300, now=later,
    )
    assert taken is not None and taken.id == run.id
    assert taken.lease_owner == "worker-b"
    # stale owner's finalize must be rejected wholesale
    published = repo.finalize_run(
        run.id, "worker-a",
        status="complete", as_of=T0,
        coverage={"expected": 1}, data_freshness={},
        members=[{"instrument_key": "NSE:A", "passed": True, "rank": 1}],
        now=later,
    )
    assert published is False
    assert repo.run_members(run.id) == []
    # the new owner CAN finalize
    published = repo.finalize_run(
        run.id, "worker-b",
        status="complete", as_of=T0,
        coverage={"expected": 1}, data_freshness={},
        members=[{"instrument_key": "NSE:A", "passed": True, "rank": 1}],
        now=later,
    )
    assert published is True
    members = repo.run_members(run.id)
    assert [m.instrument_key for m in members] == ["NSE:A"]


# ---------------------------------------------------------------------------
# attachments
# ---------------------------------------------------------------------------


def _workflow_objects(workflow, revision):
    return workflow, revision


def _evaluate(session_factory, workflow, revision, doc, run, results, now=T0, max_events=100):
    """Build the attachment plan, then publish the run through ``finalize_run``.

    Returns the published counters; transitions are derived inside the
    publication transaction, from the baseline read under the attachment lock."""
    repo = ScreenerRunRepository(session_factory)
    document = parse_workflow_dict(doc)
    plan = _build_attachment_plan(
        workflow=workflow,
        revision=revision,
        document=document,
        run=run,
        results=results,
        channel_resolver=_channels,
        owner_id="owner-1",
        max_events=max_events,
    )
    published = repo.finalize_run(
        run.id,
        run.lease_owner,
        status="complete",
        as_of=run.scheduled_for,
        coverage={"expected": len(results)},
        data_freshness={},
        members=[
            {
                "instrument_key": m.instrument_key,
                "passed": m.passed,
                "exclusion_reason": m.exclusion_reason,
                "values": m.values,
                "rank": m.rank,
                "score": m.score,
            }
            for m in results
        ],
        attachment_plan=plan,
        now=now,
    )
    assert published is True
    finished = repo.get_run(run.id)
    coverage = finished.coverage or {}
    return {
        "events": int(coverage.get("attachment_events_published", 0)),
        "suppressed_events": int(coverage.get("attachment_events_suppressed", 0)),
    }


def _events(session_factory):
    with session_factory() as session:
        return list(session.execute(select(SignalEvent)).scalars().all())


def _states(session_factory, workflow, revision, attachment_id):
    repo = ScreenerRunRepository(session_factory)
    return repo.attachment_states("owner-1", workflow.id, revision.id, attachment_id)


def test_first_complete_run_is_silent_baseline(session_factory):
    doc = _doc([{"id": "en", "trigger": "entry", "channels": ["telegram_primary"]}])
    workflow, revision = _activate(session_factory, doc)
    run = _run_row(session_factory, workflow, revision)
    results = [_member("NSE:A", rank=1), _member("NSE:B", rank=2)]
    summary = _evaluate(session_factory, workflow, revision, doc, run, results)
    assert summary["events"] == 0
    assert _events(session_factory) == []
    states = _states(session_factory, workflow, revision, "en")
    assert states["NSE:A"].present is True  # baseline recorded silently


def test_initial_match_opt_in_fires_on_baseline(session_factory):
    doc = _doc([{"id": "en", "trigger": "entry", "channels": ["t"], "initial_match": True}])
    workflow, revision = _activate(session_factory, doc)
    run = _run_row(session_factory, workflow, revision)
    results = [_member("NSE:A", rank=1)]
    summary = _evaluate(session_factory, workflow, revision, doc, run, results)
    assert summary["events"] == 1
    events = _events(session_factory)
    assert len(events) == 1
    evidence = events[0].evidence
    assert evidence["message_kind"] == "screener_attachment"
    assert evidence["instrument_key"] == "NSE:A"
    assert evidence["action"] == "entry"
    assert evidence["screener"] == "scr"
    assert evidence["scheduled_for"] is not None  # freshness disclosure
    # deliveries fan out through the existing outbox
    with session_factory() as session:
        deliveries = list(session.execute(select(Delivery)).scalars().all())
    assert len(deliveries) == 1 and deliveries[0].status == "pending"


def test_entry_then_exit_with_consecutive_absence_hysteresis(session_factory):
    doc = _doc([{"id": "en", "trigger": "exit", "channels": ["t"], "exit_after": 2}])
    workflow, revision = _activate(session_factory, doc)
    run1 = _run_row(session_factory, workflow, revision)
    _evaluate(session_factory, workflow, revision, doc, run1, [_member("NSE:A", rank=1)])
    # run 2: A absent once -> no exit yet (threshold 2)
    run2 = _run_row(session_factory, workflow, revision, bucket=T0 + timedelta(days=1))
    _evaluate(session_factory, workflow, revision, doc, run2, [_member("NSE:B", rank=1)],
              now=T0 + timedelta(days=1))
    states = _states(session_factory, workflow, revision, "en")
    assert states["NSE:A"].present is False
    assert states["NSE:A"].consecutive_absent == 1
    assert all(e.evidence["action"] != "exit" for e in _events(session_factory))
    # run 3: absent again -> exit fires
    run3 = _run_row(session_factory, workflow, revision, bucket=T0 + timedelta(days=2))
    _evaluate(session_factory, workflow, revision, doc, run3, [_member("NSE:B", rank=1)],
              now=T0 + timedelta(days=2))
    actions = [e.evidence["action"] for e in _events(session_factory)]
    assert actions.count("exit") == 1


def test_exit_needs_a_real_match_then_consecutive_failures(session_factory):
    doc = _doc([{"id": "ex", "trigger": "exit", "channels": ["t"], "exit_after": 2}])
    workflow, revision = _activate(session_factory, doc)
    for i in range(4):
        now = T0 + timedelta(days=i)
        run = _run_row(session_factory, workflow, revision, bucket=now)
        members = [_member("NSE:A", passed=i == 0)]
        if not i:
            members.append(_member("NSE:B", passed=False))
        _evaluate(session_factory, workflow, revision, doc, run, members, now=now)
        expected = ["NSE:A"] if i >= 2 else []
        assert [e.evidence["instrument_key"] for e in _events(session_factory)] == expected


def test_top_n_hysteresis_buffers_boundary_oscillation(session_factory):
    doc = _doc([{"id": "tn", "trigger": "top_n", "top_n": 10, "entry_rank": 10, "exit_rank": 15, "channels": ["t"]}])
    workflow, revision = _activate(session_factory, doc)
    run1 = _run_row(session_factory, workflow, revision)
    _evaluate(session_factory, workflow, revision, doc, run1,
              [_member("NSE:A", rank=8, score=20.0), _member("NSE:B", rank=9, score=19.0)])
    # run 2: A drifts to rank 12 — inside the exit band (<= 15): NO exit
    run2 = _run_row(session_factory, workflow, revision, bucket=T0 + timedelta(days=1))
    _evaluate(session_factory, workflow, revision, doc, run2,
              [_member("NSE:A", rank=12, score=12.0), _member("NSE:B", rank=9, score=19.0)],
              now=T0 + timedelta(days=1))
    assert all(e.evidence["action"] != "exit" for e in _events(session_factory))
    states = _states(session_factory, workflow, revision, "tn")
    assert states["NSE:A"].present is True
    # run 3: A falls to rank 20 — beyond exit band: exit fires
    run3 = _run_row(session_factory, workflow, revision, bucket=T0 + timedelta(days=2))
    _evaluate(session_factory, workflow, revision, doc, run3,
              [_member("NSE:A", rank=20, score=2.0), _member("NSE:B", rank=9, score=19.0)],
              now=T0 + timedelta(days=2))
    exits = [e for e in _events(session_factory) if e.evidence["action"] == "exit"]
    assert len(exits) == 1 and exits[0].evidence["instrument_key"] == "NSE:A"


def test_rank_delta_fires_on_threshold_cross(session_factory):
    doc = _doc([{"id": "rd", "trigger": "rank_delta", "rank_delta": 3, "channels": ["t"], "initial_match": False}])
    workflow, revision = _activate(session_factory, doc)
    run1 = _run_row(session_factory, workflow, revision)
    _evaluate(session_factory, workflow, revision, doc, run1,
              [_member("NSE:A", rank=1, score=30.0), _member("NSE:B", rank=5, score=10.0)])
    # run 2: B improves 5 -> 2 (delta 3): fires; A 1 -> 2 (delta 1): silent
    run2 = _run_row(session_factory, workflow, revision, bucket=T0 + timedelta(days=1))
    summary = _evaluate(
        session_factory, workflow, revision, doc, run2,
        [_member("NSE:A", rank=2, score=20.0), _member("NSE:B", rank=2, score=20.0)],
        now=T0 + timedelta(days=1),
    )
    # B: delta |2-5| = 3 >= 3 fires
    deltas = [e for e in _events(session_factory) if e.evidence["trigger"] == "rank_delta"]
    assert len(deltas) == 1
    assert deltas[0].evidence["instrument_key"] == "NSE:B"
    assert deltas[0].evidence["rank_delta"] == 3
    assert deltas[0].evidence["direction"] == "up"


def test_attachment_occurrence_key_is_idempotent_on_replay(session_factory):
    doc = _doc([{"id": "en", "trigger": "entry", "channels": ["t"], "initial_match": True}])
    workflow, revision = _activate(session_factory, doc)
    run = _run_row(session_factory, workflow, revision)
    results = [_member("NSE:A", rank=1)]
    _evaluate(session_factory, workflow, revision, doc, run, results)
    # a full replay of the SAME run (stale recovery attempt) publishes
    # nothing: the fenced CAS rejects the already-finalized run outright, and
    # the same occurrence keys could not duplicate an event anyway
    repo = ScreenerRunRepository(session_factory)
    assert repo.finalize_run(
        run.id, run.lease_owner,
        status="complete", as_of=run.scheduled_for,
        coverage={}, data_freshness={}, members=[],
        attachment_plan=_build_attachment_plan(
            workflow=workflow,
            revision=revision,
            document=parse_workflow_dict(doc),
            run=run,
            results=results,
            channel_resolver=_channels,
            owner_id="owner-1",
        ),
    ) is False
    assert len(_events(session_factory)) == 1
    assert _states(session_factory, workflow, revision, "en")["NSE:A"].last_complete_run_id == run.id


def test_attachment_event_cap_bounds_storms(session_factory):
    doc = _doc([{"id": "en", "trigger": "entry", "channels": ["t"], "initial_match": True}])
    workflow, revision = _activate(session_factory, doc, name="scr-cap")
    run = _run_row(session_factory, workflow, revision)
    results = [_member(f"NSE:{i:03d}", rank=i, score=100.0 - i) for i in range(1, 151)]
    summary = _evaluate(
        session_factory, workflow, revision, doc, run, results,
        now=T0,  # 150 entrants on the first (initial_match) run
    )
    assert summary["events"] == 100  # hard cap
    assert summary["suppressed_events"] == 50


# ---------------------------------------------------------------------------
# scheduler wiring
# ---------------------------------------------------------------------------


def test_scheduler_executes_due_occurrence_and_finalizes(session_factory):
    doc = _doc([])
    workflow, revision = _activate(session_factory, doc)
    repo = SqlAlchemyWorkflowRepository(session_factory)

    class _Gate:
        # active every day at session close
        def __call__(self, at):
            return True, "session"

    class _UniverseService:
        def latest_revision(self, owner_id, name):
            return {"revision": 4, "members": ["NSE:A", "NSE:B"]}

        def preview_membership(self, owner_id, kind, config):
            raise AssertionError("not used")

        def resolve_membership(self, owner_id, name):
            return {}

    scheduler = ScreenerScheduler(
        session_factory=session_factory,
        workflow_repo=repo,
        run_repo=ScreenerRunRepository(session_factory),
        pipeline=_StubPipeline(),
        universe_service=_UniverseService(),
        session_gate=_Gate(),
        owner_id="worker-a",
        poll_interval_s=30,
        lease_ttl_s=300,
    )
    now = T0 + timedelta(minutes=20)
    executed = scheduler.poll_once(now=now)
    assert executed == 1
    runs = ScreenerRunRepository(session_factory).list_runs("owner-1", workflow.id)
    assert len(runs) == 1
    assert runs[0].status == "complete"
    assert runs[0].coverage["expected"] == 2
    assert runs[0].universe_revision == 4
    # second pass: same occurrence -> no duplicate run
    assert scheduler.poll_once(now=now + timedelta(seconds=60)) == 0
    assert len(ScreenerRunRepository(session_factory).list_runs("owner-1", workflow.id)) == 1


class _OneMemberUniverse:
    def latest_revision(self, owner_id, name):
        return {"revision": 1, "members": ["NSE:A"]}

    def resolve_membership(self, owner_id, name):
        return {}


def _open_scheduler(session_factory):
    return ScreenerScheduler(
        session_factory=session_factory,
        workflow_repo=SqlAlchemyWorkflowRepository(session_factory),
        pipeline=_StubPipeline(),
        universe_service=_OneMemberUniverse(),
        session_gate=lambda at: (True, "session"),
        owner_id="worker-a",
    )


def _set_paused(session_factory, workflow_id, paused):
    with session_factory() as session:
        SqlAlchemyWorkflowRepository(session_factory).set_workflow_paused(
            workflow_id, paused, db=session
        )
        session.commit()


def test_paused_screener_is_not_executed_until_resumed(session_factory):
    workflow, _revision = _activate(session_factory, _doc([]))
    scheduler = _open_scheduler(session_factory)
    now = T0 + timedelta(minutes=20)

    _set_paused(session_factory, workflow.id, True)
    assert scheduler.poll_once(now=now) == 0
    assert scheduler.run_repo.list_runs("owner-1", workflow.id) == []

    _set_paused(session_factory, workflow.id, False)
    assert scheduler.poll_once(now=now) == 1


def test_pause_after_listing_prevents_the_claim(session_factory, monkeypatch):
    """A pause landing mid-pass must win over the already-loaded revision."""
    workflow, _revision = _activate(session_factory, _doc([]))
    scheduler = _open_scheduler(session_factory)
    listed = scheduler._active_screener_revisions()
    assert len(listed) == 1
    monkeypatch.setattr(scheduler, "_active_screener_revisions", lambda: listed)

    _set_paused(session_factory, workflow.id, True)
    assert scheduler.poll_once(now=T0 + timedelta(minutes=20)) == 0
    assert scheduler.run_repo.list_runs("owner-1", workflow.id) == []


def test_only_expired_manual_runs_are_recovered_as_failed(session_factory):
    workflow, revision = _activate(session_factory, _doc([]))
    repo = ScreenerRunRepository(session_factory)
    scheduled = _run_row(session_factory, workflow, revision)  # lease 300s

    def manual(key, ttl):
        return repo.claim_run(
            owner_id="owner-1", workflow_id=workflow.id, revision_id=revision.id,
            occurrence_key=f"{workflow.id}:manual:{key}", scheduled_for=T0,
            lease_owner="api", lease_ttl_s=ttl, triggered_by="manual", now=T0,
        )

    stale, live = manual("stale", 300), manual("live", 3600)
    # Paused so the pass itself claims nothing.
    _set_paused(session_factory, workflow.id, True)
    _open_scheduler(session_factory).poll_once(now=T0 + timedelta(seconds=600))

    recovered = repo.get_run(stale.id)
    assert (recovered.status, recovered.failure_reason) == ("failed", "lease_expired")
    assert recovered.completed_at is not None
    assert repo.get_run(live.id).status == "running"
    untouched = repo.get_run(scheduled.id)
    assert untouched.status == "running" and untouched.lease_owner == "worker-a"


def test_manual_run_survives_session_close_with_expiring_sessions(session_factory):
    """A manual run must work when the session expires attributes on commit.

    Regression (live only): the app's SessionLocal uses the default
    ``expire_on_commit=True`` while every test factory passes
    ``expire_on_commit=False``. Claiming the run committed, which expired the
    instance; ``_run_pipeline`` then read ``run.scheduled_for`` after the
    session closed and raised DetachedInstanceError — every manual screener run
    returned 500 in the deployed stack.
    """
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _attach_public_schema(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("ATTACH DATABASE ':memory:' AS public")
        cursor.close()

    Base.metadata.create_all(engine)
    expiring = sessionmaker(bind=engine, expire_on_commit=True)  # production shape

    doc = _doc([])
    workflow, revision = _activate(expiring, doc)

    class _UniverseService:
        def latest_revision(self, owner_id, name):
            return {"revision": 1, "members": ["NSE:A"]}

        def preview_membership(self, owner_id, kind, config):
            raise AssertionError("not used")

        def resolve_membership(self, owner_id, name):
            return {}

    scheduler = ScreenerScheduler(
        session_factory=expiring,
        workflow_repo=SqlAlchemyWorkflowRepository(expiring),
        run_repo=ScreenerRunRepository(expiring),
        pipeline=_StubPipeline(),
        universe_service=_UniverseService(),
        session_gate=lambda at: (True, "session"),
        owner_id="worker-a",
        poll_interval_s=30,
        lease_ttl_s=300,
    )
    run = scheduler.execute_manual(workflow, revision, now=T0)
    assert run is not None
    # The attribute read that raised DetachedInstanceError before the fix.
    assert run.scheduled_for.replace(tzinfo=timezone.utc) == T0
    assert run.status == "complete"
    engine.dispose()


def test_cancelled_scheduler_drains_its_inflight_poll(session_factory, monkeypatch):
    scheduler = ScreenerScheduler(
        session_factory=session_factory,
        workflow_repo=SqlAlchemyWorkflowRepository(session_factory),
        pipeline=_StubPipeline(),
    )
    finish_poll = threading.Event()

    async def scenario():
        poll_started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def poll():
            loop.call_soon_threadsafe(poll_started.set)
            assert finish_poll.wait(timeout=2)

        monkeypatch.setattr(scheduler, "_tracked_poll_once", poll)
        task = asyncio.create_task(scheduler.run())
        try:
            await asyncio.wait_for(poll_started.wait(), timeout=2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            finish_poll.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


class _StubPipeline:
    def evaluate(self, document, members, *, as_of, context_loader=None, member_limit=None):
        from backend.screeners.runner import MemberResult

        results = [
            MemberResult(
                instrument_key=key, matched=True, exclusion_reason=None,
                values={"close": 100.0, "score": 5.0}, score=5.0,
                rank=index, passed=True,
            )
            for index, key in enumerate(members, start=1)
        ]
        return {
            "members": results,
            "coverage": {"expected": len(members), "evaluated": len(members),
                         "unavailable": 0, "unknown_conditions": 0,
                         "rank_value_missing": 0, "qualifying": len(members),
                         "complete": True},
            "data_freshness": {"as_of": as_of.isoformat()},
            "status": "complete",
        }


def test_list_changes_compare_trading_days_not_runs(session_factory):
    """New, still there and dropped, even when a scan ran twice on one day."""
    repo = ScreenerRunRepository(session_factory)
    workflow, revision = _activate(session_factory, _doc([]))

    def complete(day, hour, names, status="complete", other=()):
        moment = datetime(2026, 9, day, hour, tzinfo=timezone.utc)
        run = repo.claim_run(owner_id=workflow.owner_id, workflow_id=workflow.id, revision_id=revision.id,
                             occurrence_key=f"{day}-{hour}", scheduled_for=moment, lease_owner="t", lease_ttl_s=60, now=moment)
        members = [{"instrument_key": n, "passed": True, "exclusion_reason": None, "values": {}, "rank": None, "score": None} for n in names]
        members += [{"instrument_key": n, "passed": False, "exclusion_reason": why, "values": {}, "rank": None, "score": None} for n, why in other]
        repo.finalize_run(run.id, "t", status=status, as_of=moment, coverage={}, members=members, now=moment,
                          data_freshness={"candle_dates": [f"2026-09-{day:02d}"]})
        return repo.get_run(run.id)

    first = complete(7, 11, ["NSE:A", "NSE:B", "NSE:C"])
    assert repo.list_changes(first) is None  # nothing earlier to compare with
    complete(8, 11, ["NSE:A", "NSE:B"])
    complete(9, 5, ["NSE:Z"], status="partial")  # a partial list is never the comparison
    complete(9, 6, ["NSE:A", "NSE:D"])
    again = complete(9, 11, ["NSE:A", "NSE:D"], other=[("NSE:B", "condition_filter")])
    changes = repo.list_changes(again)
    assert changes["compared_with"] == "2026-09-08"
    assert changes["members"] == {
        "NSE:A": {"change": "continuing", "days_listed": 3, "listed_since": "2026-09-07"},
        "NSE:D": {"change": "new", "days_listed": 1, "listed_since": "2026-09-09"},
    }
    assert changes["dropped"] == [{"instrument_key": "NSE:B", "reason": "condition_filter"}]


def test_a_scan_without_a_schedule_never_starts_by_itself(session_factory):
    doc = _doc([])
    doc["screener"].pop("schedule")
    workflow, _revision = _activate(session_factory, doc)
    after_close = T0.replace(hour=12)
    assert _open_scheduler(session_factory).poll_once(now=after_close) == 0
    assert ScreenerRunRepository(session_factory).list_runs("owner-1", workflow.id) == []
