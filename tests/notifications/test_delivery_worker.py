"""Task 6 tests: DeliveryWorker — outbox claim -> send -> record -> backoff.

Every test gets a fresh in-memory SQLite engine (pattern from
tests/notifications/test_outbox.py) and a FakeAdapter registered through
``register_adapter`` (the real registry entries are restored afterwards).
Async worker calls run through ``asyncio.run`` inside sync tests, matching
tests/notifications/test_adapters.py.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.notifications.adapters import (
    DeliveryOutcome,
    register_adapter,
)
from backend.notifications.repository import (
    Delivery,
    DeliveryAttempt,
    SqlAlchemyNotificationRepository,
)
from backend.notifications.worker import DeliveryWorker, make_resolver
from backend.workflows.compiler import compile_document
from backend.workflows.models import (
    AlertSpec,
    AttachmentSpec,
    Condition,
    InstrumentRef,
    Operand,
    Stage,
    WorkflowDocument,
)
from backend.workflows.repository import (
    AlertSubscription,
    Base,
    SignalEvent,
    SqlAlchemyWorkflowRepository,
    Workflow,
    WorkflowRevision,
)
from backend.workflows.screener_repository import (
    AttachmentPlan,
    AttachmentTask,
    ScreenerAttachmentState,
    ScreenerRunMember,
    ScreenerRunRepository,
)

NOW = datetime(2026, 9, 8, 10, 0, tzinfo=timezone.utc)
# Safely in the past for the run_forever test, which uses wall-clock time.
LONG_AGO = datetime(2020, 1, 1, 9, 0, tzinfo=timezone.utc)

SUMMARY_KEYS = {"claimed", "delivered", "retrying", "failed", "expired", "fenced"}


def _utc(value):
    """SQLite round-trips datetimes without tzinfo; treat naive as UTC."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# fake adapters + registry hygiene
# ---------------------------------------------------------------------------


class FakeAdapter:
    """Records send() calls and replays a scripted result.

    ``outcomes`` may be a DeliveryOutcome, a callable(destination, subject, body)
    -> DeliveryOutcome, or a list consumed in order (the last entry repeats).
    """

    provider = "fake"

    def __init__(self, outcomes=None, exc: Exception | None = None):
        self._script = outcomes
        self.exc = exc
        self.calls: list[dict] = []

    async def send(self, destination: dict, subject: str, body: str) -> DeliveryOutcome:
        self.calls.append(
            {"destination": dict(destination or {}), "subject": subject, "body": body}
        )
        if self.exc is not None:
            raise self.exc
        if isinstance(self._script, list):
            outcome = self._script.pop(0) if len(self._script) > 1 else self._script[0]
        else:
            outcome = self._script
        if callable(outcome):
            return outcome(destination, subject, body)
        if outcome is None:
            return DeliveryOutcome(status="accepted", detail="ok")
        return outcome


_REGISTERED: dict[str, object] = {}


def _install_fake(provider: str, adapter: FakeAdapter) -> FakeAdapter:
    """Register ``adapter`` under ``provider`` (restored by the autouse fixture)."""
    _REGISTERED[provider] = register_adapter(provider, lambda a=adapter: a)
    return adapter


@pytest.fixture(autouse=True)
def _restore_adapter_registry():
    yield
    for provider, previous in _REGISTERED.items():
        register_adapter(provider, previous)
    _REGISTERED.clear()


# ---------------------------------------------------------------------------
# seeding helpers
# ---------------------------------------------------------------------------


def _document(name: str = "reliance-breakout") -> WorkflowDocument:
    return WorkflowDocument(
        version=1,
        name=name,
        instruments=(InstrumentRef(symbol="RELIANCE", exchange="NSE"),),
        stages=(
            Stage(
                id="px",
                type="signal",
                clock="ltp",
                timeframe=None,
                conditions=(
                    Condition(
                        Operand(kind="field", name="ltp"),
                        "crosses_above",
                        Operand(kind="value", value=3000.0),
                    ),
                ),
            ),
        ),
        alerts=(
            AlertSpec(id="breakout", source="px", trigger="once", channels=("primary",)),
        ),
    )


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _seed_event(
    session_factory,
    notification_repo,
    *,
    occurrence: str,
    channel_specs,
    fired_at=NOW,
    expires_at=None,
    workflow_name="reliance-breakout",
):
    """Create workflow + subscription + channels, then one signal event.

    ``channel_specs`` is a sequence of ``(provider, name)`` tuples. Returns
    ``(event, {channel_name: channel})``.
    """
    workflow_repo = SqlAlchemyWorkflowRepository(session_factory)
    compiled = compile_document(_document(workflow_name))
    _wf, rev = workflow_repo.create_workflow(
        owner_id="owner-1",
        name=compiled.document.name,
        document_dict=compiled.document.to_document_dict(),
        canonical_hash=compiled.canonical_hash,
    )
    with session_factory() as session:
        sub = AlertSubscription(
            id=str(uuid.uuid4()),
            revision_id=rev.id,
            alert_id="breakout",
            stage_id="px",
            instrument_symbol="RELIANCE",
            instrument_exchange="NSE",
            instrument_key="NSE:RELIANCE",
            trigger="once",
            config={
                "expires_at": expires_at,
                "channels": [name for _provider, name in channel_specs],
            },
        )
        session.add(sub)
        session.commit()
        sub_id = sub.id

    channels = {}
    channel_ids = []
    for provider, name in channel_specs:
        channel = notification_repo.upsert_channel(
            owner_id="owner-1",
            name=name,
            provider=provider,
            destination={"chat_id": "4242"},
        )
        channels[name] = channel
        channel_ids.append(channel.id)

    event = workflow_repo.record_signal(
        sub_id,
        occurrence,
        fired_at,
        {"ltp": 3002.5, "level": 3000.0},
        channel_ids,
        now=fired_at,
    )
    assert event is not None
    return event, channels


def _deliveries_by_channel(session_factory, channels):
    with session_factory() as session:
        rows = list(session.execute(select(Delivery)).scalars().all())
    by_channel = {row.channel_id: row for row in rows}
    return {name: by_channel[channel.id] for name, channel in channels.items()}


def _delivery(session_factory, delivery_id):
    with session_factory() as session:
        return session.get(Delivery, delivery_id)


def _attempts(session_factory, delivery_id):
    with session_factory() as session:
        return list(
            session.execute(
                select(DeliveryAttempt)
                .where(DeliveryAttempt.delivery_id == delivery_id)
                .order_by(DeliveryAttempt.attempt_no.asc())
            ).scalars().all()
        )


def _context(**overrides):
    context = {
        "rule_name": "breakout",
        "instrument_key": "NSE:RELIANCE",
        "template": None,
        "expires_at": None,
        "evidence": {"ltp": 3002.5, "level": 3000.0},
        "fired_at": NOW,
    }
    context.update(overrides)
    return context


# ---------------------------------------------------------------------------
# delivered
# ---------------------------------------------------------------------------


def test_pending_claimed_sent_delivered_with_attempt_row(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    event, channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-delivered",
        channel_specs=[("fake-ok", "primary")],
    )
    rows = _deliveries_by_channel(session_factory, channels)
    # future expiry as a datetime proves non-string expiry parsing keeps the event alive
    contexts = {rows["primary"].id: _context(expires_at=NOW + timedelta(hours=1))}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert set(summary) == SUMMARY_KEYS
    assert summary == {"claimed": 1, "delivered": 1, "retrying": 0, "failed": 0, "expired": 0, "fenced": 0}

    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "delivered"
    assert delivery.attempts == 1
    assert _utc(delivery.delivered_at) == NOW
    assert delivery.lease_until is None
    assert _utc(delivery.next_attempt_at) is None

    attempts = _attempts(session_factory, delivery.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "accepted")]

    (call,) = adapter.calls
    assert call["destination"] == {"chat_id": "4242"}
    # the worker rendered the message from the event context
    assert call["subject"] == "[Alert] breakout: NSE:RELIANCE"
    assert "ltp=3002.5" in call["body"]
    assert event.id in call["body"]

    # terminal status: a second pass claims nothing and sends nothing
    second = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=5)))
    assert second == {"claimed": 0, "delivered": 0, "retrying": 0, "failed": 0, "expired": 0, "fenced": 0}
    assert len(adapter.calls) == 1


def test_precomputed_subject_body_passthrough(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-precomputed", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context(subject="pre subject", body="pre body")}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    asyncio.run(worker.run_once(now=NOW))

    (call,) = adapter.calls
    assert call["subject"] == "pre subject"
    assert call["body"] == "pre body"


def test_template_override_rendered_by_worker(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-template", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context(template="${symbol} crossed ${ltp}")}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    asyncio.run(worker.run_once(now=NOW))

    (call,) = adapter.calls
    assert call["subject"] == "[Alert] breakout: NSE:RELIANCE"  # default subject kept
    assert call["body"].startswith("NSE:RELIANCE crossed 3002.5")
    assert "event_id:" in call["body"]


def test_default_resolver_still_delivers(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-no-resolver", channel_specs=[("fake-ok", "primary")]
    )
    worker = DeliveryWorker(notification_repo)  # no resolver at all

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["delivered"] == 1
    (call,) = adapter.calls
    assert call["subject"] == "[Alert] alert: -"  # defaults, never crashes


# ---------------------------------------------------------------------------
# retrying / failed
# ---------------------------------------------------------------------------


def test_retryable_outcome_backs_off_with_jitter(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok",
        FakeAdapter(outcomes=DeliveryOutcome(status="retryable", retry_after_s=30, detail="provider 500")),
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-retry", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary == {"claimed": 1, "delivered": 0, "retrying": 1, "failed": 0, "expired": 0, "fenced": 0}
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "retrying"
    assert delivery.attempts == 1
    assert delivery.lease_until is None
    assert delivery.last_error == "provider 500"

    delay = _utc(delivery.next_attempt_at) - NOW
    # 30s hint + jitter in [0, 0.2 * 30]
    assert timedelta(seconds=30) <= delay <= timedelta(seconds=36)

    attempts = _attempts(session_factory, delivery.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "retryable")]

    # backoff suppresses a second claim until it elapses
    early = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=10)))
    assert early["claimed"] == 0
    due = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=37)))
    assert due["claimed"] == 1
    assert len(adapter.calls) == 2


def test_unknown_outcome_retries_with_default_backoff(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok",
        FakeAdapter(outcomes=DeliveryOutcome(status="unknown", detail="timeout")),
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-unknown", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["retrying"] == 1
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "retrying"
    assert delivery.attempts == 1
    assert delivery.last_error == "timeout"

    delay = _utc(delivery.next_attempt_at) - NOW
    # default 60s backoff + jitter in [0, 0.2 * 60]
    assert timedelta(seconds=60) <= delay <= timedelta(seconds=72)

    attempts = _attempts(session_factory, delivery.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "unknown")]


def test_permanent_outcome_fails_terminal(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok",
        FakeAdapter(outcomes=DeliveryOutcome(status="permanent", detail="chat not found")),
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-permanent", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary == {"claimed": 1, "delivered": 0, "retrying": 0, "failed": 1, "expired": 0, "fenced": 0}
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "failed"
    assert delivery.attempts == 1
    assert delivery.lease_until is None
    assert delivery.last_error == "chat not found"

    # terminal: never re-claimed, adapter never hit again
    second = asyncio.run(worker.run_once(now=NOW + timedelta(minutes=10)))
    assert second["claimed"] == 0
    assert len(adapter.calls) == 1


def test_max_attempts_exhaustion_marks_failed(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok",
        FakeAdapter(outcomes=DeliveryOutcome(status="retryable", retry_after_s=5, detail="still down")),
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-exhaust", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(
        notification_repo,
        resolver=lambda delivery_id: contexts.get(delivery_id),
        max_attempts=2,
    )

    first = asyncio.run(worker.run_once(now=NOW))
    assert first["retrying"] == 1
    assert _delivery(session_factory, rows["primary"].id).attempts == 1

    second = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=10)))
    assert second == {"claimed": 1, "delivered": 0, "retrying": 0, "failed": 1, "expired": 0, "fenced": 0}
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "failed"
    assert delivery.attempts == 2
    assert delivery.last_error == "max attempts exceeded"
    assert delivery.next_attempt_at is None

    attempts = _attempts(session_factory, delivery.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "retryable"), (2, "retryable")]

    third = asyncio.run(worker.run_once(now=NOW + timedelta(hours=1)))
    assert third["claimed"] == 0
    assert len(adapter.calls) == 2


# ---------------------------------------------------------------------------
# expiry
# ---------------------------------------------------------------------------


def test_expired_event_expires_without_calling_adapter(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    expired_at = NOW - timedelta(seconds=1)
    _event, channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-expired",
        channel_specs=[("fake-ok", "primary")],
        expires_at=expired_at.isoformat(),
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context(expires_at=expired_at.isoformat())}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary == {"claimed": 1, "delivered": 0, "retrying": 0, "failed": 0, "expired": 1, "fenced": 0}
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "expired"
    assert delivery.attempts == 1
    assert delivery.lease_until is None
    assert adapter.calls == []  # never contacted the provider

    attempts = _attempts(session_factory, delivery.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "expired")]

    # terminal: no further claims
    second = asyncio.run(worker.run_once(now=NOW + timedelta(minutes=5)))
    assert second["claimed"] == 0


# ---------------------------------------------------------------------------
# sibling independence
# ---------------------------------------------------------------------------


def test_failing_adapter_does_not_block_sibling_delivery(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    bad = _install_fake("fake-bad", FakeAdapter(exc=RuntimeError("boom")))
    ok = _install_fake("fake-good", FakeAdapter())
    _event, channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-siblings",
        channel_specs=[("fake-bad", "bad"), ("fake-good", "good")],
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {row.id: _context() for row in rows.values()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["claimed"] == 2
    assert summary["delivered"] == 1
    assert summary["retrying"] == 1

    good = _delivery(session_factory, rows["good"].id)
    assert good.status == "delivered"
    assert good.attempts == 1
    assert len(ok.calls) == 1

    bad_row = _delivery(session_factory, rows["bad"].id)
    assert bad_row.status == "retrying"
    assert bad_row.attempts == 1
    attempts = _attempts(session_factory, bad_row.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "unknown")]
    assert "boom" in attempts[0].detail
    assert len(bad.calls) == 1  # attempted exactly once, exception contained


def test_resolver_failure_does_not_block_sibling_delivery(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    ok = _install_fake("fake-good", FakeAdapter())
    _event, channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-resolver",
        channel_specs=[("fake-good", "good"), ("fake-good", "good2")],
    )
    rows = _deliveries_by_channel(session_factory, channels)
    broken_id = rows["good"].id
    contexts = {rows["good2"].id: _context()}

    def flaky_resolver(delivery_id):
        if delivery_id == broken_id:
            raise KeyError("context unavailable")
        return contexts.get(delivery_id)

    worker = DeliveryWorker(notification_repo, resolver=flaky_resolver)

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["claimed"] == 2
    assert summary["delivered"] == 1
    assert summary["retrying"] == 1

    good2 = _delivery(session_factory, rows["good2"].id)
    assert good2.status == "delivered"
    assert len(ok.calls) == 1

    broken = _delivery(session_factory, broken_id)
    assert broken.status == "retrying"
    attempts = _attempts(session_factory, broken.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "unknown")]
    assert "context unavailable" in attempts[0].detail


# ---------------------------------------------------------------------------
# lease / crash recovery
# ---------------------------------------------------------------------------


def test_crashed_worker_stale_lease_is_reclaimed_and_completed(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-crash", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    # simulate a worker that claimed, then crashed before sending
    claimed = notification_repo.claim_deliveries(NOW, limit=1)
    assert [row.id for row in claimed] == [rows["primary"].id]
    with session_factory() as session:
        row = session.get(Delivery, rows["primary"].id)
        row.lease_until = NOW - timedelta(seconds=1)
        session.commit()

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary == {"claimed": 1, "delivered": 1, "retrying": 0, "failed": 0, "expired": 0, "fenced": 0}
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "delivered"
    assert delivery.attempts == 1  # reclaim does not double-count attempts
    assert len(adapter.calls) == 1


def test_unexpired_lease_is_not_claimed(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-lease", channel_specs=[("fake-ok", "primary")]
    )
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: None)

    claimed = notification_repo.claim_deliveries(NOW, limit=1)
    assert len(claimed) == 1  # another (live) worker holds the lease

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["claimed"] == 0
    assert adapter.calls == []


# ---------------------------------------------------------------------------
# run_forever
# ---------------------------------------------------------------------------


def test_run_forever_processes_and_stops_on_cancel(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-forever",
        channel_specs=[("fake-ok", "primary")],
        fired_at=LONG_AGO,
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context(fired_at=LONG_AGO)}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    async def scenario():
        task = asyncio.create_task(worker.run_forever(poll_interval_s=0.01))
        await asyncio.sleep(0.1)
        task.cancel()
        return await asyncio.gather(task)

    results = asyncio.run(scenario())

    assert results == [None]  # loop returned cleanly on cancellation
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "delivered"
    assert len(adapter.calls) >= 1


def test_live_clock_rechecks_expiry_between_batch_items(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    clock_now = [NOW]

    def send_first_then_advance(_destination, _subject, _body):
        clock_now[0] = NOW + timedelta(seconds=20)
        return DeliveryOutcome(status="accepted", detail="ok")

    adapter = _install_fake("fake-ok", FakeAdapter(outcomes=send_first_then_advance))
    first_event, first_channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-clock-first",
        channel_specs=[("fake-ok", "first")],
    )
    second_event, second_channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-clock-second",
        channel_specs=[("fake-ok", "second")],
        workflow_name="reliance-breakout-second",
    )
    rows = _deliveries_by_channel(session_factory, {**first_channels, **second_channels})
    # Make the batch order deterministic; both helper events use the same
    # synthetic fired_at timestamp and UUID ordering is intentionally random.
    with session_factory() as session:
        session.get(Delivery, rows["first"].id).created_at = NOW - timedelta(seconds=2)
        session.get(Delivery, rows["second"].id).created_at = NOW - timedelta(seconds=1)
        session.commit()
    contexts = {
        rows["first"].id: _context(fired_at=first_event.fired_at),
        rows["second"].id: _context(
            expires_at=NOW + timedelta(seconds=10), fired_at=second_event.fired_at
        ),
    }
    worker = DeliveryWorker(
        notification_repo,
        resolver=lambda delivery_id: contexts.get(delivery_id),
        clock=lambda: clock_now[0],
    )

    summary = asyncio.run(worker.run_once())

    assert summary["delivered"] == 1
    assert summary["expired"] == 1
    assert len(adapter.calls) == 1


# ---------------------------------------------------------------------------
# lease-fenced completion (fault 2): worker catches LeaseConflict, counts fenced
# ---------------------------------------------------------------------------


def test_lost_lease_discards_stale_attempt_and_counts_fenced(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory,
        notification_repo,
        occurrence="occ-fence",
        channel_specs=[("fake-ok", "bad"), ("fake-ok", "good")],
    )
    rows = _deliveries_by_channel(session_factory, channels)
    bad_id, good_id = rows["bad"].id, rows["good"].id
    contexts = {rid: _context() for rid in (bad_id, good_id)}

    def poaching_resolver(delivery_id):
        context = contexts[delivery_id]
        if delivery_id == bad_id and "_fenced" not in context:
            context["_fenced"] = True
            # this worker's lease expires and another worker reclaims the row
            # (one second later, so the reclaimed lease value differs)
            with session_factory() as session:
                row = session.get(Delivery, bad_id)
                row.lease_until = NOW - timedelta(seconds=1)
                session.commit()
            reclaimed = notification_repo.claim_deliveries(NOW + timedelta(seconds=1), limit=1)
            assert [row.id for row in reclaimed] == [bad_id]
        return {key: value for key, value in context.items() if not key.startswith("_")}

    worker = DeliveryWorker(notification_repo, resolver=poaching_resolver)

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary == {
        "claimed": 2, "delivered": 1, "retrying": 0, "failed": 0, "expired": 0, "fenced": 1,
    }
    # the pre-send lease check prevented the stale provider call; completion
    # remains fenced as a second line of defense.
    assert len(adapter.calls) == 1
    bad_row = _delivery(session_factory, bad_id)
    assert bad_row.status == "delivering"  # still owned by the reclaiming worker
    assert bad_row.attempts == 0  # the fenced attempt did not count
    assert _utc(bad_row.lease_until) == NOW + timedelta(seconds=121)
    assert _attempts(session_factory, bad_id) == []
    # the sibling was never blocked
    good_row = _delivery(session_factory, good_id)
    assert good_row.status == "delivered"
    assert good_row.attempts == 1

    # the reclaiming worker finishes the delivery on its next pass
    later = NOW + timedelta(seconds=130)
    second = asyncio.run(worker.run_once(now=later))
    assert second == {
        "claimed": 1, "delivered": 1, "retrying": 0, "failed": 0, "expired": 0, "fenced": 0,
    }
    finished = _delivery(session_factory, bad_id)
    assert finished.status == "delivered"
    assert finished.attempts == 1


# ---------------------------------------------------------------------------
# secret_env -> real send (fault 1)
# ---------------------------------------------------------------------------


def _reupsert_channel(notification_repo, channel, *, destination, secret_env):
    return notification_repo.upsert_channel(
        owner_id=channel.owner_id,
        name=channel.name,
        provider=channel.provider,
        destination=destination,
        secret_env=secret_env,
        enabled=True,
    )


def test_worker_merges_channel_secret_env_into_destination(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("telegram", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-secret", channel_specs=[("telegram", "primary")]
    )
    _reupsert_channel(
        notification_repo, channels["primary"],
        destination={"chat_id": "4242"}, secret_env="ALERTS_CHANNEL_TOKEN_ENV",
    )
    worker = DeliveryWorker(notification_repo)  # no resolver: channel row drives the send

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["delivered"] == 1
    (call,) = adapter.calls
    assert call["destination"] == {"chat_id": "4242", "token_env": "ALERTS_CHANNEL_TOKEN_ENV"}


def test_channel_secret_env_overrides_destination_env_name(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("telegram", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-secret-win", channel_specs=[("telegram", "primary")]
    )
    _reupsert_channel(
        notification_repo, channels["primary"],
        destination={"chat_id": "4242", "token_env": "DESTINATION_TOKEN_ENV"},
        secret_env="CHANNEL_TOKEN_ENV",
    )
    worker = DeliveryWorker(notification_repo)

    asyncio.run(worker.run_once(now=NOW))

    (call,) = adapter.calls
    # channel secret_env is the authoritative pointer for the real send
    assert call["destination"]["token_env"] == "CHANNEL_TOKEN_ENV"


def test_destination_env_name_used_when_secret_env_absent(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("telegram", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-dest-env", channel_specs=[("telegram", "primary")]
    )
    _reupsert_channel(
        notification_repo, channels["primary"],
        destination={"chat_id": "4242", "token_env": "DESTINATION_TOKEN_ENV"},
        secret_env=None,
    )
    worker = DeliveryWorker(notification_repo)

    asyncio.run(worker.run_once(now=NOW))

    (call,) = adapter.calls
    # destination override -> provider default, per the pinned resolution order
    assert call["destination"]["token_env"] == "DESTINATION_TOKEN_ENV"


def test_worker_merges_url_env_for_ntfy_channels(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("ntfy", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-ntfy-secret", channel_specs=[("ntfy", "ntfy-primary")]
    )
    _reupsert_channel(
        notification_repo, channels["ntfy-primary"],
        destination={"topic": "alerts"}, secret_env="ALERTS_NTFY_URL_ENV",
    )
    worker = DeliveryWorker(notification_repo)

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["delivered"] == 1
    (call,) = adapter.calls
    assert call["destination"] == {"topic": "alerts", "url_env": "ALERTS_NTFY_URL_ENV"}


def test_resolver_provider_and_destination_win_over_channel_row(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    channel_adapter = _install_fake("fake-ok", FakeAdapter())
    other = _install_fake("fake-other", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-override", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {
        rows["primary"].id: {
            "provider": "fake-other",
            "destination": {"chat_id": "999"},
            "subject": "pre subject",
            "body": "pre body",
            "expires_at": None,
        }
    }
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["delivered"] == 1
    assert channel_adapter.calls == []
    (call,) = other.calls
    assert call["destination"] == {"chat_id": "999"}
    assert call["subject"] == "pre subject"


# ---------------------------------------------------------------------------
# production message resolver (fault 3)
# ---------------------------------------------------------------------------


def test_make_resolver_builds_send_context_and_merges_secret_env(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("telegram", FakeAdapter())
    event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-resolver", channel_specs=[("telegram", "primary")]
    )
    _reupsert_channel(
        notification_repo, channels["primary"],
        destination={"chat_id": "4242"}, secret_env="ALERTS_RESOLVER_TOKEN_ENV",
    )
    rows = _deliveries_by_channel(session_factory, channels)
    expires_at = NOW + timedelta(hours=1)
    loaded = []

    def subscription_loader(subscription_id):
        loaded.append(subscription_id)
        return {
            "instrument_key": "NSE:RELIANCE",
            "alert_id": "breakout",
            "message": "${symbol} crossed ${level}",
            "expires_at": expires_at.isoformat(),
            "workflow_name": "reliance-breakout",
        }

    resolver = make_resolver(notification_repo, subscription_loader)
    context = resolver(rows["primary"].id)

    assert loaded == [event.subscription_id]
    assert set(context) == {
        "provider", "destination", "subject", "body", "expires_at", "urgent", "preferences", "fired_at"}
    assert context["provider"] == "telegram"
    assert context["destination"] == {"chat_id": "4242", "token_env": "ALERTS_RESOLVER_TOKEN_ENV"}
    assert context["subject"] == "[Alert] reliance-breakout:breakout: NSE:RELIANCE"
    assert context["body"].startswith("NSE:RELIANCE crossed 3000.0")
    assert f"event_id: {event.id}" in context["body"]
    assert context["expires_at"] == expires_at.isoformat()

    worker = DeliveryWorker(notification_repo, resolver=resolver)
    summary = asyncio.run(worker.run_once(now=NOW))
    assert summary == {
        "claimed": 1, "delivered": 1, "retrying": 0, "failed": 0, "expired": 0, "fenced": 0,
    }
    assert set(loaded) == {event.subscription_id}  # re-resolved per send attempt
    (call,) = adapter.calls
    assert call["destination"] == {"chat_id": "4242", "token_env": "ALERTS_RESOLVER_TOKEN_ENV"}
    assert call["subject"] == "[Alert] reliance-breakout:breakout: NSE:RELIANCE"


def test_make_resolver_rule_name_falls_back_to_alert_id(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    _install_fake("fake-ok", FakeAdapter())
    event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-rule-name", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)

    def subscription_loader(subscription_id):
        return {
            "instrument_key": "NSE:RELIANCE",
            "alert_id": "breakout",
            "message": None,
            "expires_at": None,
            "workflow_name": None,  # absent workflow -> rule_name is the alert id
        }

    resolver = make_resolver(notification_repo, subscription_loader)
    context = resolver(rows["primary"].id)

    assert context["subject"] == "[Alert] breakout: NSE:RELIANCE"
    assert f"event_id: {event.id}" in context["body"]


def test_make_resolver_unresolvable_fails_delivery_without_adapter(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-unresolvable", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    loaded = []

    def subscription_loader(subscription_id):
        loaded.append(subscription_id)
        return None  # subscription gone

    resolver = make_resolver(notification_repo, subscription_loader)
    assert resolver(rows["primary"].id) is None

    worker = DeliveryWorker(notification_repo, resolver=resolver)
    summary = asyncio.run(worker.run_once(now=NOW))

    assert set(loaded) == {_event.subscription_id}
    assert summary == {
        "claimed": 1, "delivered": 0, "retrying": 0, "failed": 1, "expired": 0, "fenced": 0,
    }
    assert adapter.calls == []  # adapter never called
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "failed"
    assert delivery.attempts == 1
    assert delivery.last_error == "unresolvable_context"
    attempts = _attempts(session_factory, delivery.id)
    assert [(a.attempt_no, a.outcome) for a in attempts] == [(1, "permanent")]
    assert attempts[0].detail == "unresolvable_context"

    # terminal: never re-claimed
    second = asyncio.run(worker.run_once(now=NOW + timedelta(minutes=10)))
    assert second["claimed"] == 0


def test_resolver_none_result_fails_delivery_without_adapter(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-none-resolver", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: None)

    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["failed"] == 1
    assert adapter.calls == []
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "failed"
    assert delivery.last_error == "unresolvable_context"


def test_resolver_exception_retries_as_unknown(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-loader-raise", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)

    def subscription_loader(subscription_id):
        raise RuntimeError("subscription store unavailable")

    resolver = make_resolver(notification_repo, subscription_loader)
    worker = DeliveryWorker(notification_repo, resolver=resolver)

    summary = asyncio.run(worker.run_once(now=NOW))

    # transient loader problems retry; they do not terminally fail the delivery
    assert summary["retrying"] == 1
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "retrying"
    assert delivery.attempts == 1
    assert "subscription store unavailable" in delivery.last_error
    assert [(a.attempt_no, a.outcome) for a in _attempts(session_factory, delivery.id)] == [(1, "unknown")]


# ---------------------------------------------------------------------------
# exponential backoff with provider hints (fault 4)
# ---------------------------------------------------------------------------


def test_backoff_is_exponential_with_jitter_bounds(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok", FakeAdapter(outcomes=DeliveryOutcome(status="retryable", detail="down"))
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-expo", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    expected_bounds = [
        (timedelta(seconds=60), timedelta(seconds=72)),    # 60 * 2^0
        (timedelta(seconds=120), timedelta(seconds=144)),  # 60 * 2^1
        (timedelta(seconds=240), timedelta(seconds=288)),  # 60 * 2^2
    ]
    moments = [NOW, NOW + timedelta(seconds=100), NOW + timedelta(seconds=300)]
    for attempt_no, (start, (low, high)) in enumerate(zip(moments, expected_bounds), start=1):
        summary = asyncio.run(worker.run_once(now=start))
        assert summary["retrying"] == 1, f"attempt {attempt_no}"
        delivery = _delivery(session_factory, rows["primary"].id)
        assert delivery.attempts == attempt_no
        delay = _utc(delivery.next_attempt_at) - start
        assert low <= delay <= high, f"attempt {attempt_no}: {delay}"


def test_backoff_caps_at_900_seconds(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok", FakeAdapter(outcomes=DeliveryOutcome(status="retryable", detail="down"))
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-cap", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(
        notification_repo,
        resolver=lambda delivery_id: contexts.get(delivery_id),
        default_backoff_s=600.0,
    )

    first = asyncio.run(worker.run_once(now=NOW))
    assert first["retrying"] == 1
    delivery = _delivery(session_factory, rows["primary"].id)
    delay = _utc(delivery.next_attempt_at) - NOW
    assert timedelta(seconds=600) <= delay <= timedelta(seconds=720)  # 600 * 2^0

    second = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=1000)))
    assert second["retrying"] == 1
    delivery = _delivery(session_factory, rows["primary"].id)
    delay = _utc(delivery.next_attempt_at) - (NOW + timedelta(seconds=1000))
    # 600 * 2^1 = 1200 -> capped at 900, jitter in [0, 180]
    assert timedelta(seconds=900) <= delay <= timedelta(seconds=1080)


def test_provider_retry_after_hint_overrides_exponential_backoff(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok",
        FakeAdapter(outcomes=DeliveryOutcome(status="retryable", retry_after_s=30, detail="429")),
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-hint", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    for attempt_no, start in enumerate([NOW, NOW + timedelta(seconds=40)], start=1):
        summary = asyncio.run(worker.run_once(now=start))
        assert summary["retrying"] == 1
        delivery = _delivery(session_factory, rows["primary"].id)
        assert delivery.attempts == attempt_no
        delay = _utc(delivery.next_attempt_at) - start
        # hint wins on every attempt (exponential would be 120-144 on attempt 2)
        assert timedelta(seconds=30) <= delay <= timedelta(seconds=36)


# ---------------------------------------------------------------------------
# unknown-outcome retry budget (fault 5, spec E-22)
# ---------------------------------------------------------------------------


def test_unknown_retries_stop_after_max_unknown_retries(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok", FakeAdapter(outcomes=DeliveryOutcome(status="unknown", detail="timeout"))
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-unknown-limit", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(
        notification_repo,
        resolver=lambda delivery_id: contexts.get(delivery_id),
        max_unknown_retries=3,
    )

    # three ambiguous attempts retry with backoff
    for start in (NOW, NOW + timedelta(seconds=100), NOW + timedelta(seconds=300)):
        summary = asyncio.run(worker.run_once(now=start))
        assert summary["retrying"] == 1
    assert _delivery(session_factory, rows["primary"].id).status == "retrying"

    # the fourth observation of `unknown` is terminal
    fourth = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=600)))
    assert fourth == {
        "claimed": 1, "delivered": 0, "retrying": 0, "failed": 1, "expired": 0, "fenced": 0,
    }
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "failed"
    assert delivery.attempts == 4
    assert delivery.last_error == "unknown retry limit reached"
    assert delivery.next_attempt_at is None
    assert delivery.lease_until is None
    assert [(a.attempt_no, a.outcome) for a in _attempts(session_factory, delivery.id)] == [
        (1, "unknown"), (2, "unknown"), (3, "unknown"), (4, "unknown"),
    ]

    # terminal: never re-claimed
    fifth = asyncio.run(worker.run_once(now=NOW + timedelta(hours=1)))
    assert fifth["claimed"] == 0
    assert len(adapter.calls) == 4


def test_retryable_outcomes_ignore_unknown_retry_counter(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake(
        "fake-ok",
        FakeAdapter(
            outcomes=[
                DeliveryOutcome(status="unknown", detail="timeout"),
                DeliveryOutcome(status="retryable", retry_after_s=5, detail="503"),
            ]
        ),
    )
    _event, channels = _seed_event(
        session_factory, notification_repo, occurrence="occ-unknown-mixed", channel_specs=[("fake-ok", "primary")]
    )
    rows = _deliveries_by_channel(session_factory, channels)
    contexts = {rows["primary"].id: _context()}
    worker = DeliveryWorker(notification_repo, resolver=lambda delivery_id: contexts.get(delivery_id))

    # three unknown attempts exhaust the default budget...
    for start in (NOW, NOW + timedelta(seconds=100), NOW + timedelta(seconds=300)):
        summary = asyncio.run(worker.run_once(now=start))
        assert summary["retrying"] == 1

    # ...but a retryable outcome is classified on its own merits and retries
    fourth = asyncio.run(worker.run_once(now=NOW + timedelta(seconds=600)))
    assert fourth["retrying"] == 1
    delivery = _delivery(session_factory, rows["primary"].id)
    assert delivery.status == "retrying"
    assert delivery.attempts == 4
    assert delivery.last_error == "503"
    delay = _utc(delivery.next_attempt_at) - (NOW + timedelta(seconds=600))
    assert timedelta(seconds=5) <= delay <= timedelta(seconds=6)


# ---------------------------------------------------------------------------
# screener attachments: direction, grouping, withdrawn revisions
# ---------------------------------------------------------------------------


def _active_workflow(session_factory):
    repo = SqlAlchemyWorkflowRepository(session_factory)
    compiled = compile_document(_document("scr"))
    workflow, revision = repo.create_workflow(
        owner_id="owner-1",
        name="scr",
        document_dict=compiled.document.to_document_dict(),
        canonical_hash=compiled.canonical_hash,
    )
    repo.activate_revision(workflow.id, revision.id)
    return workflow, revision


def _claim(session_factory, workflow, revision, *, at=NOW, triggered_by="schedule", owner="w"):
    run = ScreenerRunRepository(session_factory).claim_run(
        owner_id="owner-1", workflow_id=workflow.id, revision_id=revision.id,
        occurrence_key=f"{workflow.id}:{int(at.timestamp())}", scheduled_for=at,
        lease_owner=owner, lease_ttl_s=60, triggered_by=triggered_by, now=at,
    )
    assert run is not None
    return run


def _finalize(
    session_factory, run, spec, members, *, channel_ids=("c1",), owner="w", max_events=100
):
    """Publish ``members`` ({instrument_key: passed}), ranked in dict order."""
    results = tuple(
        SimpleNamespace(
            instrument_key=key, passed=passed, rank=index if passed else None,
            values={"close": 100.0},
        )
        for index, (key, passed) in enumerate(members.items(), start=1)
    )
    return ScreenerRunRepository(session_factory).finalize_run(
        run.id, owner, status="complete", as_of=run.scheduled_for,
        coverage={}, data_freshness={},
        members=[
            {"instrument_key": r.instrument_key, "passed": r.passed, "rank": r.rank}
            for r in results
        ],
        attachment_plan=AttachmentPlan(
            owner_id="owner-1", workflow_id=run.workflow_id,
            revision_id=run.workflow_revision_id, run_id=run.id,
            scheduled_for=run.scheduled_for, screener_name="scr",
            tasks=(AttachmentTask(attachment_id=spec.id, spec=spec, results=results),),
            channel_resolver=lambda _owner, _names: {cid: cid for cid in channel_ids},
            max_events=max_events,
        ),
        now=run.scheduled_for,
    )


def _rows(session_factory, model):
    with session_factory() as session:
        return list(session.execute(select(model)).scalars().all())


def _entry_spec():
    return AttachmentSpec(id="att", trigger="entry", channels=("c",), initial_match=True)


def test_screener_run_sends_one_grouped_message_per_channel(session_factory):
    notification_repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-ok", FakeAdapter())
    channel_ids = [
        notification_repo.upsert_channel(
            owner_id="owner-1", name=name, provider="fake-ok", destination={"chat_id": name}
        ).id
        for name in ("one", "two")
    ]
    workflow, revision = _active_workflow(session_factory)
    run = _claim(session_factory, workflow, revision)
    members = {f"NSE:S{i:02d}": True for i in range(1, 41)}

    def finalize():
        return _finalize(
            session_factory, run, _entry_spec(), members,
            channel_ids=channel_ids, max_events=35,
        )

    assert finalize() is True
    assert finalize() is False  # replay publishes nothing more

    events = _rows(session_factory, SignalEvent)
    (group,) = [e for e in events if "members" in e.evidence]
    assert len(events) == 36  # 35 recorded members (max_events) + the group
    assert len(group.evidence["members"]) == 35
    deliveries = _rows(session_factory, Delivery)
    assert {d.channel_id for d in deliveries} == set(channel_ids)
    assert [d.event_id for d in deliveries] == [group.id, group.id]

    worker = DeliveryWorker(
        notification_repo, resolver=make_resolver(notification_repo, lambda _id: None)
    )
    summary = asyncio.run(worker.run_once(now=NOW))

    assert summary["delivered"] == 2
    assert sorted(call["destination"]["chat_id"] for call in adapter.calls) == ["one", "two"]
    call = adapter.calls[0]
    assert call["subject"] == "[Scan] scr: 40 changes"
    assert "scr: 40 changes" in call["body"]
    assert "Joined the list:\n- S01 100.00, place 1\n" in call["body"]
    assert "- S30 " in call["body"] and "- S31 " not in call["body"]
    assert "... and 10 more" in call["body"]
    assert f"event_id: {group.id}" in call["body"]
    assert len(call["body"]) <= 3800


@pytest.mark.parametrize("departed", [True, False])
@pytest.mark.parametrize(
    "spec, expected",
    [
        (AttachmentSpec(id="att", trigger="entry"), {("NSE:B", "entry")}),
        (AttachmentSpec(id="att", trigger="exit"), {("NSE:A", "exit")}),
        (
            AttachmentSpec(id="att", trigger="top_n", top_n=5, entry_rank=5, exit_rank=7),
            {("NSE:A", "exit"), ("NSE:B", "entry")},
        ),
    ],
    ids=["entry", "exit", "top_n"],
)
def test_attachment_notifies_only_its_direction(session_factory, spec, expected, departed):
    workflow, revision = _active_workflow(session_factory)
    first = _claim(session_factory, workflow, revision)
    assert _finalize(session_factory, first, spec, {"NSE:A": True}) is True
    assert _rows(session_factory, SignalEvent) == []  # silent baseline

    second = _claim(session_factory, workflow, revision, at=NOW + timedelta(days=1))
    members = {"NSE:B": True} if departed else {"NSE:B": True, "NSE:A": False}
    assert _finalize(session_factory, second, spec, members) is True

    pairs = [
        (e.evidence["instrument_key"], e.evidence["action"])
        for e in _rows(session_factory, SignalEvent)
        if "members" not in e.evidence
    ]
    assert len(pairs) == len(expected) and set(pairs) == expected
    assert len(_rows(session_factory, Delivery)) == 1
    # presence is tracked whichever direction notifies
    states = {s.instrument_key: s.present for s in _rows(session_factory, ScreenerAttachmentState)}
    assert states == {"NSE:A": False, "NSE:B": True}


def _withdraw(session_factory, workflow, revision, how):
    with session_factory() as session:
        if how == "workflow_archived":
            session.get(Workflow, workflow.id).archived_at = NOW
        else:
            session.get(WorkflowRevision, revision.id).status = how
        session.commit()


@pytest.mark.parametrize("how", ["paused", "archived", "workflow_archived"])
def test_scheduled_run_of_withdrawn_revision_publishes_nothing(session_factory, how):
    workflow, revision = _active_workflow(session_factory)
    run = _claim(session_factory, workflow, revision)
    _withdraw(session_factory, workflow, revision, how)
    repo = ScreenerRunRepository(session_factory)
    members = {"NSE:A": True, "NSE:B": True}

    # a non-owner cannot even close the run
    assert _finalize(session_factory, run, _entry_spec(), members, owner="stale") is False
    assert repo.get_run(run.id).status == "running"

    assert _finalize(session_factory, run, _entry_spec(), members) is False
    closed = repo.get_run(run.id)
    assert (closed.status, closed.failure_reason) == ("failed", "revision_not_active")
    for model in (ScreenerRunMember, SignalEvent, Delivery, ScreenerAttachmentState):
        assert _rows(session_factory, model) == []


def test_manual_run_of_paused_revision_still_publishes(session_factory):
    workflow, revision = _active_workflow(session_factory)
    run = _claim(session_factory, workflow, revision, triggered_by="manual")
    _withdraw(session_factory, workflow, revision, "paused")

    assert _finalize(session_factory, run, _entry_spec(), {"NSE:A": True}) is True
    assert ScreenerRunRepository(session_factory).get_run(run.id).status == "complete"
    assert len(_rows(session_factory, Delivery)) == 1


def test_takeover_by_new_revision_is_not_blocked_by_the_replaced_one(session_factory):
    workflow, old = _active_workflow(session_factory)
    crashed = _claim(session_factory, workflow, old, owner="dead")
    workflow_repo = SqlAlchemyWorkflowRepository(session_factory)
    new = workflow_repo.add_draft_revision(workflow.id, {}, "other-hash")
    workflow_repo.activate_revision(workflow.id, new.id)  # archives the old one

    run = ScreenerRunRepository(session_factory).claim_run(
        owner_id="owner-1", workflow_id=workflow.id, revision_id=new.id,
        occurrence_key=crashed.occurrence_key, scheduled_for=NOW,
        lease_owner="w", lease_ttl_s=60, now=NOW + timedelta(minutes=5),
    )
    assert run.id == crashed.id
    assert str(run.workflow_revision_id) == new.id
    assert _finalize(session_factory, run, _entry_spec(), {"NSE:A": True}) is True
