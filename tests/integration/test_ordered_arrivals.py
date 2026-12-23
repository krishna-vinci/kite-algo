"""Synthetic arrival bursts through the real SDK cadence. No database, broker or feed.

The mixed-load replay admits a tick only if the setup's previous decision has
finished, and otherwise stops that setup for good. A hosted worker instead reads
an ordered stream with a bounded backlog, one decision at a time.
OrderedArrivals models that reader without dropping or reordering an arrival.
"""

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tests.integration.setup_load_worker import _dispatch

STREAMS = 5
BURST = 3


class OrderedArrivals:
    """One decision in flight per setup, with a bounded FIFO behind it.

    Overflow or a failed dispatch stops the setup, so a gap is never skipped.
    Exiting drains accepted work, then raises the first dispatch error.
    ``record(index, result)`` calls are serialized. Pass timestamps taken at
    arrival, so time spent queued stays inside the latency and freshness budgets.
    """

    def __init__(self, dispatch, record, *, threads=2, backlog=1024):
        self.dispatch, self.record, self.backlog = dispatch, record, backlog
        self.pool = ThreadPoolExecutor(max_workers=threads)
        self.changed = threading.Condition()
        self.waiting = {}  # A setup is present only while a decision is in flight.
        self.blocked = set()
        self.errors = []
        self.peak_backlog = 0

    def offer(self, index, *args):
        with self.changed:
            if index in self.blocked:
                return False
            queue = self.waiting.get(index)
            if queue is not None:
                if len(queue) >= self.backlog:
                    self.blocked.add(index)
                    return False
                queue.append(args)
                self.peak_backlog = max(self.peak_backlog, len(queue))
                return True
            self.waiting[index] = deque()
        self.pool.submit(self._run, index, args)
        return True

    def _run(self, index, args):
        try:
            result = self.dispatch(index, *args)
            with self.changed:
                self.record(index, result)
                queue = self.waiting[index]
                if queue:
                    # Requeue behind the other setups instead of holding a thread.
                    self.pool.submit(self._run, index, queue.popleft())
                    return
                self._idle(index)
        except BaseException as exc:
            with self.changed:
                self.blocked.add(index)
                self.errors.append(exc)
                self._idle(index)

    def _idle(self, index):
        self.waiting.pop(index, None)
        self.changed.notify_all()

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        with self.changed:
            if kind is not None:
                for queue in self.waiting.values():
                    queue.clear()
            self.changed.wait_for(lambda: not self.waiting)
        self.pool.shutdown()
        if kind is None and self.errors:
            raise self.errors[0]


class _Ledger:
    """In-memory replies in the shape used by SDKProcess, held until released."""

    def __init__(self, key, release):
        self.key, self.release = key, release
        self.open, self.sequences, self.state = None, [], {}

    def begin(self, data, **_):
        assert self.open is None, "DECISION_BACKPRESSURE"
        revision = len(self.sequences)
        self.open = {
            "status": "claimed", "trigger_key": data["trigger_key"],
            "evaluation_id": f"session:{self.key}:{revision}", "lease_epoch": 1,
            "revision": revision, "state": self.state, "snapshot": data["snapshot"],
            "watermark": data["watermark"],
        }
        assert self.release.wait(5), "burst was never released"
        return dict(self.open, decision_time=datetime.now(timezone.utc).isoformat())

    def commit(self, data, **_):
        row, self.open = self.open, None
        assert (data["evaluation_id"], data["revision"]) == (row["evaluation_id"], row["revision"])
        self.sequences.append(row["watermark"]["cursors"]["1"][1])
        self.state = data["next_state"]
        return {"status": "noop"}


def _streams(first, release):
    from kite_algo_worker.cadence import Cadence, Trigger

    day = first.date().isoformat()
    preview = dict(status="ready", first_at=first.isoformat(), session_date=day, period_key=f"daily:{day}",
                   cutoff=(first + timedelta(hours=1)).isoformat())
    cadences, ledgers = [], []
    for index in range(STREAMS):
        key = f"burst{index}"
        ledger = _Ledger(f"{key}:{day}", release)
        client = SimpleNamespace(preview_cadence=lambda *_: dict(preview),
                                 begin_decision=ledger.begin, commit_decision=ledger.commit)
        ctx = SimpleNamespace(client=client, session=SimpleNamespace(market_open=lambda **_: True),
                              run=SimpleNamespace(session_nonce="fixture"), run_id=key)
        cadences.append(Cadence(ctx, Trigger(1, "received_tick", "NSE", instruments=(100,)), day=day))
        ledgers.append(ledger)
    return cadences, ledgers


def _arrival(first, seq):
    # Distinct feed events half a millisecond apart, as after 2x compression.
    return time.perf_counter(), first + timedelta(milliseconds=seq / 2), seq


def test_single_slot_replay_latches_every_stream_after_one_burst():
    """Diagnostic copy of the admission rule in test_mixed_setup_load."""
    first, release = datetime.now(timezone.utc) - timedelta(milliseconds=100), threading.Event()
    cadences, ledgers = _streams(first, release)
    pending, blocked = {}, set()

    def offer(pool, seq):
        for i in range(STREAMS):
            if i in blocked or (i in pending and not pending[i].done()):
                blocked.add(i)
                continue
            pending[i] = pool.submit(_dispatch, cadences[i], *_arrival(first, seq))

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            for seq in range(1, BURST + 1):
                offer(pool, seq)
        finally:
            release.set()
        for future in pending.values():
            future.result(5)
        offer(pool, BURST + 1)  # Every worker is idle, yet none is admitted.
    assert blocked == set(range(STREAMS))
    assert [ledger.sequences for ledger in ledgers] == [[1]] * STREAMS


def test_ordered_arrivals_commit_the_same_burst_without_a_gap():
    first, release = datetime.now(timezone.utc) - timedelta(milliseconds=100), threading.Event()
    cadences, ledgers = _streams(first, release)
    recorded = []
    with OrderedArrivals(lambda i, *args: _dispatch(cadences[i], *args),
                         lambda i, result: recorded.append((i, result))) as arrivals:
        try:
            for seq in range(1, BURST + 2):
                assert all([arrivals.offer(i, *_arrival(first, seq)) for i in range(STREAMS)])
        finally:
            release.set()
    expected = list(range(1, BURST + 2))
    assert not arrivals.blocked and arrivals.peak_backlog == BURST
    assert len(recorded) == STREAMS * len(expected)
    assert [ledger.sequences for ledger in ledgers] == [expected] * STREAMS
    assert [ledger.state for ledger in ledgers] == [{"n": len(expected)}] * STREAMS


def test_ordered_arrivals_stop_at_overflow_instead_of_skipping():
    release, done = threading.Event(), []

    def dispatch(_, seq):
        assert release.wait(5)
        return seq

    with OrderedArrivals(dispatch, lambda _, seq: done.append(seq), backlog=2) as arrivals:
        try:
            assert [arrivals.offer(0, seq) for seq in range(1, 6)] == [True, True, True, False, False]
        finally:
            release.set()
    assert done == [1, 2, 3] and arrivals.blocked == {0}


def test_ordered_arrivals_surface_a_failed_decision_and_drop_its_successors():
    release, done = threading.Event(), []

    def dispatch(_, seq):
        assert release.wait(5)
        if seq == 2:
            raise ValueError("synthetic failure")
        return seq

    with pytest.raises(ValueError, match="synthetic failure"):
        with OrderedArrivals(dispatch, lambda _, seq: done.append(seq)) as arrivals:
            try:
                assert all([arrivals.offer(0, seq) for seq in range(1, 5)])
            finally:
                release.set()
    assert done == [1] and arrivals.blocked == {0}
