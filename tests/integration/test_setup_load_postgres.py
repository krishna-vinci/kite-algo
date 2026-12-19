"""Opt-in local D3 smoke load. No proposals, broker, market feed or hosted jobs.

SETUP_LOAD_SDK_PROCESSES=1 diagnoses the SDK process boundary via local pipes.
The ledger and protection probe still share the API process. This omits HTTP,
gateway, token lookup and supervisor overhead and cannot qualify a deployment.
"""

import gc
import hashlib
import heapq
import json
import os
import platform
import resource
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.integration.setup_load_worker import SDKProcess, _dispatch
from tests.integration.test_platform_telemetry_postgres import pg  # noqa: F401


pytestmark = pytest.mark.skipif(os.getenv("SETUP_LOAD_PG_TEST") != "1", reason="disposable PG opt-in")


def _setup(factory, index, start, *, case_id=None, window_s=3600):
    from backend.strategies.models import StrategyJob
    from backend.strategies.session_decisions import Begin, Commit, SessionDecisions
    from kite_algo_worker.cadence import Cadence, Trigger

    key = f"load{index}" if case_id is None else case_id
    day = start.date().isoformat()
    occurrence = f"{key}:{day}"
    nonce = uuid4().hex
    identity = dict(evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
                    schedule_id=key, session_date=day, occurrence_key=occurrence,
                    due_at=start.isoformat(), stop_at=(start + timedelta(seconds=window_s)).isoformat())
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO strategies (id,owner_id,name,account_scope) VALUES (:k,'test',:k,'kite:paper');
            INSERT INTO hosted_strategies (id,owner_id,name,template_id,default_account_scope,
                max_duration_s,progress_deadline_s,stale_exit_policy)
                VALUES (:k,'test',:k,'hosted:' || :k,'kite:paper',3600,300,'none');
            INSERT INTO hosted_strategy_versions (id,strategy_id,version,source,source_sha256,created_by)
                VALUES (:k,:k,1,'pass',repeat('a',64),'test');
            INSERT INTO algo_worker_tokens (token_id,name,token_hash,account_scope,allowed_actions)
                VALUES (:k,:k,:hash,'kite:paper','["proposals:submit"]');
            INSERT INTO algo_worker_runs (strategy_run_id,token_id,template_id,account_scope,execution_mode,worker_session_nonce)
                VALUES (:k,:k,'hosted:' || :k,'kite:paper','paper',:nonce);
            INSERT INTO strategy_run_bindings
                (strategy_run_id,strategy_id,owner_id,account_id,execution_environment,bound_by,binding_source)
                VALUES (:k,:k,'test','kite:paper','paper','supervisor','hosted_job');
            INSERT INTO strategy_jobs (id,strategy_id,version_id,owner_id,account_scope,job_kind,execution_mode,
                occurrence_key,run_id,token_id,lease_owner,lease_epoch,lease_until,status,max_duration_s,
                progress_deadline_s,identity_json)
                VALUES (:k,:k,:k,'test','kite:paper','continuous','paper',:occ,:k,:k,'supervisor',1,
                        now()+make_interval(secs => :window_s),'running',:window_s,300,CAST(:identity AS jsonb));
        """), dict(k=key, hash=uuid4().hex, nonce=nonce, occ=occurrence, window_s=window_s, identity=json.dumps(identity)))
        job = db.get(StrategyJob, key)
        db.expunge(job)
    ledger = SessionDecisions(factory, job, key, nonce)
    def begin(data, **_):
        row = ledger.begin(Begin(**data))
        return dict(row, state=row.state_before, decision_time=row.decision_time.isoformat())

    client = SimpleNamespace(
        preview_cadence=lambda *_: dict(status="ready", first_at=identity["due_at"], cutoff=identity["stop_at"],
                                         session_date=day, period_key=f"daily:{day}"),
        begin_decision=begin,
        commit_decision=lambda data, **_: ledger.commit(Commit(**data)),
    )
    ctx = SimpleNamespace(client=client, session=SimpleNamespace(market_open=lambda **_: True),
                          run=SimpleNamespace(session_nonce=nonce), run_id=key)
    kind = ("received_tick", "seconds", "event", "daily")[index // 5]
    return Cadence(ctx, Trigger(1, kind, "NSE", instruments=(100,),
                               source="latest_quote" if kind == "seconds" else "clock",
                               event_kind="price" if kind == "event" else ""), day=day)


class _Timing:
    """Count at report precision instead of retaining millions of probe objects."""

    def __init__(self):
        self.counts = Counter()
        self.count = 0

    def add(self, seconds):
        self.counts[round(seconds * 1_000_000)] += 1
        self.count += 1

    def report(self):
        assert self.count
        result, seen = {}, 0
        for micros, count in sorted(self.counts.items()):
            seen += count
            for name, pct in (("p50", 50), ("p95", 95), ("p99", 99), ("max", 100)):
                if seen * 100 >= self.count * pct:
                    result.setdefault(name, micros / 1000)
        return result


def _protection(ready, done, samples):
    from backend.api.services.protection import evaluate_backend_protection, validate_backend_protection_payload

    config = validate_backend_protection_payload({"enabled": True, "basket": {"stoploss_pct": 5}})
    legs = [dict(product="MIS", net_quantity=10, average_price=100, last_price=99, exchange="NSE", instrument_token=i)
            for i in range(5)]
    due = time.perf_counter()
    ready.set()
    while not done.is_set() or due < samples["ended"]:
        woke = time.perf_counter()
        result = evaluate_backend_protection(config, state={}, positions=legs, heartbeat_age_sec=0,
                                             now=datetime.now(timezone.utc), squareoff_schedule={})
        assert not result.get("errors")
        finished = time.perf_counter()
        samples["protection"].add(finished - due)
        samples["wake_lag"].add(woke - due)
        samples["evaluator"].add(finished - woke)
        samples["missed"] += int(finished - due > .01)
        due += .01
        done.wait(max(0, due - time.perf_counter()))


@contextmanager
def _probe():
    ready, stop = Event(), Event()
    samples = dict(protection=_Timing(), wake_lag=_Timing(), evaluator=_Timing(), missed=0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        probe = pool.submit(_protection, ready, stop, samples)
        try:
            assert ready.wait(5), "protection probe failed to start"
            yield samples
        finally:
            samples["ended"] = time.perf_counter()
            stop.set()
            probe.result()
    assert samples["protection"].count


def _trace_dispatch(engine, request, timings, dispatch):
    """Diagnostic run only. Measure caller CPU and driver time without recording SQL or inputs."""
    from sqlalchemy import event

    local = threading.local()
    lock = threading.Lock()
    timings.update({key: _Timing() for key in ("dispatch_cpu", "dispatch_wall", "driver_wall")})

    def before(*_):
        local.started = time.perf_counter()

    def after(*_):
        if hasattr(local, "driver"):
            local.driver += time.perf_counter() - local.started

    for name, hook in (("before_cursor_execute", before), ("after_cursor_execute", after)):
        event.listen(engine, name, hook)
        request.addfinalizer(lambda name=name, hook=hook: event.remove(engine, name, hook))

    def measured(*args):
        local.driver = 0.0
        start, cpu = time.perf_counter(), time.thread_time()
        result = dispatch(*args)
        wall, used = time.perf_counter() - start, time.thread_time() - cpu
        with lock:
            timings["dispatch_wall"].add(wall)
            timings["dispatch_cpu"].add(used)
            timings["driver_wall"].add(local.driver)
        return result

    return measured


def _schedule(seconds, peak):
    digest = None
    if peak:
        # Only redacted relative arrival timestamps. Two times speed compresses
        # twenty minutes into ten. No credentials, instruments or orders.
        raw = Path(peak).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        rows = json.loads(raw)
        if (not isinstance(rows, list) or not rows or len(rows) > 2_000_000
                or any(type(x) is not int or not 0 <= x < 1_200_000 for x in rows)
                or rows != sorted(rows) or rows[-1] < 1_198_000 or rows[0] >= 2000):
            raise ValueError("Need 20 minutes of ordered millisecond offsets from a recorded peak")
        stream = ((ms / 2000, 0, 5) for ms in rows)
    else:
        stream = ((second + n / rate, 0, 5) for second in range(seconds)
                  for rate in [2 if second < seconds // 2 else 4] for n in range(rate))
    clocks = ((second, 5, 15) for second in range(seconds))
    return heapq.merge(stream, clocks, [(0, 15, 20)]), digest


def test_mixed_setup_load(pg, request):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    factory, _ = pg
    pooled = os.getenv("SETUP_LOAD_UNPOOLED") != "1"
    if pooled:
        engine = create_engine(factory.kw["bind"].url, pool_size=2, max_overflow=0)
        request.addfinalizer(engine.dispose)
        factory = sessionmaker(bind=engine)
    start = datetime.now(timezone.utc)
    peak = os.getenv("SETUP_LOAD_PEAK_OFFSETS")
    seconds = 600 if peak else int(os.getenv("SETUP_LOAD_SECONDS", "6"))
    assert 6 <= seconds <= 82800
    events, peak_digest = _schedule(seconds, peak)
    setups = [_setup(factory, i, start, window_s=seconds + 120) for i in range(20)]
    trace = {}
    separate = os.getenv("SETUP_LOAD_SDK_PROCESSES") == "1"
    if separate:
        setups = [SDKProcess(setup, request) for setup in setups]
    dispatch = SDKProcess.dispatch if separate else _dispatch
    if os.getenv("SETUP_LOAD_TRACE") == "1":
        dispatch = _trace_dispatch(factory.kw["bind"], request, trace, dispatch)
    # Match bootstrap._app_lifespan before BOTH measurements. Otherwise
    # cyclic collection also scans the entire test runner and migration graph.
    if not gc.get_freeze_count():
        gc.collect()
        gc.freeze()
        request.addfinalizer(gc.unfreeze)
    with _probe() as baseline:
        time.sleep(min(30, seconds / 4))
    with _probe() as loaded:
        observed, blocked, offered, seq, pending = set(), set(), 0, 0, {}
        queue, commit, tick = _Timing(), _Timing(), _Timing()

        def record(index, future):
            wait, elapsed = future.result()
            observed.add(index)
            queue.add(wait)
            commit.add(elapsed)
            if index < 5:
                tick.add(elapsed)

        cpu = time.process_time()
        # The first slot opens after fixture setup and baseline collection.
        first = datetime.now(timezone.utc)
        for setup in setups:
            setup.preview["first_at"] = first.isoformat()
        began = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as pool:
            for offset, first_setup, end_setup in events:
                # Include replay-thread delays in the latency and freshness budgets.
                received, stamp = began + offset, first + timedelta(seconds=offset)
                time.sleep(max(0, received - time.perf_counter()))
                if first_setup == 0:
                    seq += 1
                for i in range(first_setup, end_setup):
                    offered += 1
                    if i in blocked or (i in pending and not pending[i].done()):
                        # Stop this setup at the first gap. Never skip to a later cursor.
                        blocked.add(i)
                        continue
                    if i in pending:
                        record(i, pending.pop(i))
                    # Internal events remain distinct during a quiet stream.
                    sequence = seq if first_setup == 0 else int(offset) + 1
                    pending[i] = pool.submit(dispatch, setups[i], received, stamp, sequence)
            time.sleep(max(0, began + seconds - time.perf_counter()))
            drain = time.perf_counter()
        drained = time.perf_counter()
    for i, future in pending.items():
        record(i, future)
    with factory() as db:
        # An expired claim is also a no-op, but it does not advance the
        # fixture state. It cannot count as a completed callback.
        count = db.scalar(text("""
            SELECT count(*) FROM hosted_session_decisions
            WHERE status='noop' AND next_state->>'n' = CAST(revision + 1 AS text)
        """))
    assert count == commit.count
    assert observed == set(range(20))
    metrics = {
        "platform": platform.machine(), "logical_cpus": os.cpu_count(), "setups": 20,
        "peak_offsets_sha256": peak_digest,
        "sdk_processes": len(setups) if separate else 0,
        "diagnostic": separate or bool(trace),
        **({"sdk_cpu_seconds": round(sum(s.cpu for s in setups), 3)} if separate else {}),
        "baseline_probes": baseline["protection"].count, "loaded_probes": loaded["protection"].count,
        "stream_hz": "recorded_2x" if peak else [2, 4], "stream_samples": seq, "decision_threads": 2, "pooled": pooled,
        "seconds": round(drained - began, 3), "cpu_seconds": round(time.process_time() - cpu, 3),
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "scheduled_seconds": seconds, "gaps": len(blocked), "offered": offered, "blocked": offered - count, "commits": count, "ledger_row_writes": count * 2,
        **{f"{key}_ms": samples.report() for key, samples in trace.items()},
        "drain_ms": round(1000 * (drained - drain), 3), "queue_ms": queue.report(),
        "commit_ms": commit.report(), "tick_commit_ms": tick.report(),
        **{f"{part}_{kind}_ms": sample[part].report()
           for part in ("protection", "wake_lag", "evaluator")
           for kind, sample in (("baseline", baseline), ("loaded", loaded))},
        "missed_10ms": loaded["missed"] + baseline["missed"],
    }
    print(json.dumps(metrics, sort_keys=True))
    # A functional smoke is useful even on a host that cannot pass the release
    # budget. Qualification must explicitly request (and pass) every limit.
    if os.getenv("SETUP_LOAD_REQUIRE_BUDGET") == "1":
        assert count == offered and not blocked
        assert drained - began <= seconds + 5
        assert metrics["baseline_probes"] >= min(3000, seconds * 25)
        assert metrics["loaded_probes"] >= 100 * seconds
        assert metrics["missed_10ms"] == 0
        assert metrics["tick_commit_ms"]["p95"] <= 250 and metrics["tick_commit_ms"]["p99"] <= 1000
        assert metrics["protection_loaded_ms"]["p99"] <= 1.1 * metrics["protection_baseline_ms"]["p99"]
