import asyncio
from datetime import datetime, timezone
import threading

import pytest

from backend.broker_api.orders.writer import KiteWriteNotSent, KiteWriter
from tests.support.kite_writer import Database, until


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 7, 6, tzinfo=timezone.utc).timestamp()

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


def make_writer(db, clock):
    writer = KiteWriter(clock=clock, sleep=clock.sleep, retry_seconds=0.01)
    writer.start(db.connect)
    return writer


@pytest.mark.asyncio
async def test_basket_preflight_counts_time_spent_reading_exit_evidence(monkeypatch):
    from backend.broker_api.orders import service

    clock = Clock()
    monkeypatch.setattr(service, "monotonic", clock)

    async def slow_read(index, order):
        await clock.sleep(3.1)

    with pytest.raises(service.OrderNotSent) as refusal:
        await service._basket_preflight(slow_read, 0, object())
    assert refusal.value.detail == "EXIT_EVIDENCE_EXPIRED"


@pytest.mark.asyncio
async def test_reduction_gets_next_slot_without_exceeding_nine_per_second():
    db, clock = Database(), Clock()
    writer = make_writer(db, clock)
    sends = []
    try:
        await until(writer.owns_writer_lock)
        await writer.execute("place_order", "first", lambda: sends.append((clock(), "first")))
        normal = [
            asyncio.create_task(writer.execute("place_order", str(i), lambda: sends.append((clock(), "normal"))))
            for i in range(20)
        ]
        await asyncio.sleep(0)
        reduction = asyncio.create_task(writer.execute(
            "cancel_order", "reduction", lambda: sends.append((clock(), "reduction")), priority="reduction"
        ))
        await asyncio.gather(*normal, reduction)
        assert [kind for _, kind in sends[:2]] == ["first", "reduction"]
        assert len(sends) == 22
        assert len(db.reservations) == 22
        for start in db.reservations:
            assert sum(start <= when < start + 1 for when in db.reservations) <= 9
    finally:
        await writer.stop()


@pytest.mark.asyncio
async def test_first_failed_connect_is_info_and_the_retry_takes_the_lock(caplog):
    db, clock = Database(), Clock()
    calls = []

    async def connect():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("database is starting")
        return await db.connect()

    writer = KiteWriter(clock=clock, sleep=clock.sleep, retry_seconds=0.01)
    with caplog.at_level("INFO", logger="backend.broker_api.orders.writer"):
        writer.start(connect)
        try:
            await until(writer.owns_writer_lock)
        finally:
            await writer.stop()
    assert not [record for record in caplog.records if record.levelname == "ERROR"]
    assert any("could not reach the database yet" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_non_owner_refuses_then_takes_over_and_lost_connection_fences_send():
    db, clock = Database(), Clock()
    first = make_writer(db, clock)
    second = make_writer(db, clock)
    sends = []
    started, release = threading.Event(), threading.Event()

    def handed_off():
        started.set()
        assert release.wait(2)
        sends.append("owned")
        return "broker-id"

    try:
        await until(first.owns_writer_lock)
        assert second.health_snapshot()["ready"] is False
        assert second.health_snapshot()["owns_writer_lock"] is False
        with pytest.raises(KiteWriteNotSent) as exc:
            await second.execute("place_order", "missing", lambda: sends.append("unauthorized"))
        assert (exc.value.status_code, exc.value.detail) == (503, "KITE_WRITER_NOT_OWNED")
        await first.stop()
        await until(second.owns_writer_lock)
        in_flight = asyncio.create_task(second.execute("place_order", "owned", handed_off))
        await until(started.is_set)
        db.owner.reachable = False
        with pytest.raises(KiteWriteNotSent) as exc:
            await second.execute("place_order", "lost", lambda: sends.append("disconnected"))
        assert (exc.value.status_code, exc.value.detail) == (503, "KITE_WRITER_NOT_OWNED")
        release.set()
        assert await in_flight == "broker-id"
        assert sends == ["owned"]
    finally:
        release.set()
        await first.stop()
        await second.stop()


@pytest.mark.asyncio
async def test_health_snapshot_separates_queued_and_in_flight_without_exposing_requests():
    db, clock = Database(), Clock()
    writer = make_writer(db, clock)
    release = asyncio.Event()
    db.probe = release.wait
    requests = []
    try:
        await until(writer.owns_writer_lock)
        # Hold the first request at its final ownership check before handoff.
        requests.append(asyncio.create_task(writer.execute("place_order", "first", clock)))
        await until(lambda: bool(db.reservations))
        for priority in ("normal", "normal", "reduction"):
            requests.append(asyncio.create_task(writer.execute(
                "place_order", "private-id", clock, priority=priority, meta={"symbol": "private"},
            )))
        await asyncio.sleep(0)
        assert writer.health_snapshot() == {
            "scope": "process",
            "owns_writer_lock": True,
            "ready": True,
            "queued": {"reduction": 1, "normal": 2},
            "in_flight": 1,
        }
        release.set()
        await asyncio.gather(*requests)
        await writer.quiesce()
        assert writer.health_snapshot() == {
            "scope": "process",
            "owns_writer_lock": True,
            "ready": False,
            "queued": {"reduction": 0, "normal": 0},
            "in_flight": 0,
        }
    finally:
        release.set()
        await writer.stop()
        await asyncio.gather(*requests, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("priority, count, recent", [("normal", 2900, 180), ("reduction", 3000, 200)])
async def test_budget_reloads_and_reserves_headroom(priority, count, recent):
    db, clock = Database(), Clock()
    day = datetime.fromtimestamp(clock(), timezone.utc).date()
    db.budget = (day, count, [clock()] * recent)
    writer = make_writer(db, clock)
    try:
        await until(writer.owns_writer_lock)
        with pytest.raises(KiteWriteNotSent) as exc:
            await writer.execute("place_order", "budget", pytest.fail, priority=priority)
        assert (exc.value.status_code, exc.value.detail) == (429, "KITE_WRITE_DAILY_LIMIT")
        assert db.budget[:2] == (day, count)
        if priority == "normal":
            sent = await writer.execute("cancel_order", "exit", clock, priority="reduction")
            assert db.budget[1] == 2901
            assert db.budget[2][-1] == sent
            assert len(db.budget[2]) == recent + 1
    finally:
        await writer.stop()


@pytest.mark.asyncio
async def test_normal_minute_cap_waits_until_slot_without_using_exit_headroom():
    db, clock = Database(), Clock()
    start = clock.now
    db.budget = (datetime.fromtimestamp(start, timezone.utc).date(), 180, [start - 55] * 180)
    writer = make_writer(db, clock)
    try:
        await until(writer.owns_writer_lock)
        assert await writer.execute("place_order", "minute", clock) == start + 5
        assert db.budget[1:] == (181, [start + 5])
    finally:
        await writer.stop()


@pytest.mark.asyncio
async def test_three_blocked_normal_sends_leave_room_for_a_reduction():
    db, clock = Database(), Clock()
    writer = make_writer(db, clock)
    started = [threading.Event() for _ in range(4)]
    release = threading.Event()

    def send(index):
        started[index].set()
        assert release.wait(2)
        return index

    try:
        await until(writer.owns_writer_lock)
        normal = [
            asyncio.create_task(writer.execute("place_order", str(i), lambda i=i: send(i)))
            for i in range(4)
        ]
        await until(lambda: all(event.is_set() for event in started[:3]))
        assert await writer.execute("cancel_order", "exit", lambda: "exit-id", priority="reduction") == "exit-id"
        assert not started[3].is_set()
        release.set()
        assert await asyncio.gather(*normal) == [0, 1, 2, 3]
        assert db.budget[1] == 5
        assert all(isinstance(stamp, float) for stamp in db.budget[2])
    finally:
        release.set()
        await writer.stop()


@pytest.mark.asyncio
async def test_queue_expires_even_if_minute_quota_stays_full():
    db, clock = Database(), Clock()
    start = clock.now
    db.budget = (datetime.fromtimestamp(start, timezone.utc).date(), 180, [start] * 180)
    writer = KiteWriter(clock=clock, deadline_clock=clock, sleep=clock.sleep)
    writer.start(db.connect)
    try:
        await until(writer.owns_writer_lock)
        with pytest.raises(KiteWriteNotSent) as exc:
            await writer.execute("place_order", "expired", pytest.fail)
        assert (exc.value.status_code, exc.value.detail) == (503, "KITE_WRITE_QUEUE_TIMEOUT")
        assert clock.now == start + 20
        assert db.budget[1] == 180
    finally:
        await writer.stop()


@pytest.mark.asyncio
async def test_expiry_between_quota_reservation_and_handoff_is_not_sent():
    db, clock = Database(), Clock()
    writer = KiteWriter(clock=clock, deadline_clock=clock, sleep=clock.sleep)
    writer.start(db.connect)

    async def elapse_during_probe():
        clock.now += 20

    try:
        await until(writer.owns_writer_lock)
        db.probe = elapse_during_probe
        with pytest.raises(KiteWriteNotSent) as exc:
            await writer.execute("place_order", "expired-preflight", pytest.fail)
        assert exc.value.detail == "KITE_WRITE_QUEUE_TIMEOUT"
        assert db.budget[1] == 1
    finally:
        await writer.stop()


def test_queue_deadlines_fit_the_timeout_used_by_build_kite_client(monkeypatch, caplog):
    from backend.broker_api.orders.writer import IDEMPOTENCY_PROCESSING_TTL_SECONDS, kite_writer
    from backend.broker_api.session import kite_session

    monkeypatch.setattr(kite_session, "API_KEY", "fake-key")
    # The live SDK has no set_timeout method. Check what its HTTP client uses.
    from kiteconnect.connect import KiteConnect

    monkeypatch.setattr(kite_session, "KiteConnect", KiteConnect)
    client = kite_session.build_kite_client("fake-token")
    assert client.timeout == kite_session.KITE_HTTP_TIMEOUT_SECONDS
    for priority in ("normal", "reduction"):
        assert kite_writer.queue_timeout(priority) + client.timeout < IDEMPOTENCY_PROCESSING_TTL_SECONDS

    monkeypatch.setattr(kite_session, "KITE_HTTP_TIMEOUT_SECONDS", client.timeout + 1)
    assert kite_session.build_kite_client("fake-token").timeout == client.timeout + 1

    clamped = KiteWriter(claim_ttl=30, kite_timeout=client.timeout)
    assert clamped.queue_timeout("reduction") + client.timeout < 30
    assert clamped.queue_timeout("reduction") < 45
    assert "clamp" in caplog.text.lower()


@pytest.mark.asyncio
async def test_cancelled_queued_request_never_sends_and_handoff_returns_outcome():
    db, clock = Database(), Clock()
    started, release = threading.Event(), threading.Event()
    writer = make_writer(db, clock)
    sends = []

    def send():
        started.set()
        assert release.wait(2)
        sends.append("first")
        return "broker-id"

    try:
        await until(writer.owns_writer_lock)
        first = asyncio.create_task(writer.execute("place_order", "first", send))
        await until(started.is_set)
        queued = asyncio.create_task(writer.execute("place_order", "queued", lambda: sends.append("queued")))
        await asyncio.sleep(0)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        first.cancel()
        release.set()
        assert await first == "broker-id"
        await writer.execute("place_order", "last", lambda: sends.append("last"))
        assert sends == ["first", "last"]
    finally:
        release.set()
        await writer.stop()


@pytest.mark.asyncio
async def test_cancellation_during_final_ownership_check_prevents_send():
    db, clock = Database(), Clock()
    entered, release = asyncio.Event(), asyncio.Event()
    writer = make_writer(db, clock)
    sends = []

    async def probe():
        entered.set()
        await release.wait()

    try:
        await until(writer.owns_writer_lock)
        db.probe = probe
        request = asyncio.create_task(writer.execute("place_order", "preflight", lambda: sends.append("cancelled")))
        await entered.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        release.set()
        await writer.execute("place_order", "next", lambda: sends.append("next"))
        assert sends == ["next"]
    finally:
        release.set()
        await writer.stop()


@pytest.mark.asyncio
async def test_slow_preflights_leave_the_fourth_slot_for_stoploss_and_cancel():
    db, clock = Database(), Clock()
    writer = make_writer(db, clock)
    release = asyncio.Event()
    entered = 0
    sent = []

    async def preflight():
        nonlocal entered
        entered += 1
        await release.wait()

    tasks = []
    try:
        await until(writer.owns_writer_lock)
        tasks = [asyncio.create_task(writer.execute(
            "reduce", str(i), lambda i=i: sent.append(i), priority="reduction", before_send=preflight,
        )) for i in range(4)]
        await until(lambda: entered == 3)
        start = clock()
        stop = writer.execute("place_stoploss", "stop", lambda: sent.append("stop"), priority="reduction")
        cancel = writer.execute("cancel_order", "cancel", lambda: sent.append("cancel"), priority="reduction")
        await asyncio.wait_for(asyncio.gather(stop, cancel), 1)
        assert sent == ["stop", "cancel"]
        assert clock() - start < 1
        assert entered == 3
        clock.now += 5
        release.set()
        await asyncio.gather(*tasks)
        assert sorted(sent[2:]) == list(range(4))
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await writer.stop()


@pytest.mark.asyncio
async def test_reduction_with_preflight_can_send_while_normal_preflights_stall():
    db, clock = Database(), Clock()
    writer = make_writer(db, clock)
    normal_release = asyncio.Event()
    normal_started = 0
    sends = []

    async def slow_normal_check():
        nonlocal normal_started
        normal_started += 1
        await normal_release.wait()

    async def check_exit():
        return None

    tasks = []
    try:
        await until(writer.owns_writer_lock)
        tasks = [asyncio.create_task(writer.execute(
            "entry", str(i), lambda i=i: sends.append(i), before_send=slow_normal_check,
        )) for i in range(3)]
        await until(lambda: normal_started >= 2)
        # Let the dispatcher attempt the third normal preflight before the
        # protected exit queues. None of the normal checks can finish yet.
        await asyncio.sleep(0.02)
        start = clock()
        await asyncio.wait_for(writer.execute(
            "exit", "protected", lambda: sends.append("exit"),
            priority="reduction", before_send=check_exit,
        ), timeout=0.5)
        assert sends == ["exit"] and normal_started == 2
        assert clock() - start < 1
        normal_release.set()
        await asyncio.gather(*tasks)
        assert sorted(sends[1:]) == [0, 1, 2]
        assert len(db.reservations) == 4
    finally:
        normal_release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await writer.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("rate, preflight_count", [(9, 1), (1, 2)])
async def test_ready_preflight_waits_for_pacing_and_refreshes_once(rate, preflight_count):
    db, clock = Database(), Clock()
    writer = KiteWriter(clock=clock, deadline_clock=clock, sleep=clock.sleep, rate_per_second=rate)
    writer.start(db.connect)
    started, release = asyncio.Event(), asyncio.Event()
    checked = []

    async def preflight():
        checked.append(clock())
        started.set()
        await release.wait()

    try:
        await until(writer.owns_writer_lock)
        task = asyncio.create_task(writer.execute(
            "reduce", "preflight", clock, priority="reduction", before_send=preflight,
        ))
        await started.wait()
        # Inject reservations from competing writes after this request has
        # reached the head, so the minute limit briefly delays its handoff.
        if rate == 1:
            writer._recent.extend([clock() - 56] * 200)
        else:
            writer._recent.append(clock())
        release.set()
        await task
        assert len(checked) == preflight_count
        assert len(db.reservations) == 1
    finally:
        release.set()
        await writer.stop()
