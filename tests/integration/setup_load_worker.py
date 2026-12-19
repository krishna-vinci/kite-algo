"""Local SDK side of the optional mixed-load diagnostic. No database access."""

import multiprocessing
import time
from datetime import datetime, timezone
from functools import partial
from types import SimpleNamespace


def _dispatch(cadence, received, stamp, seq):
    started = time.perf_counter()
    data = dict(instrument_token=100, received_at=stamp.isoformat(), last_price=100 + seq / 100,
                shard_id=1, feed_epoch="fixture", sequence=seq, cursors={"1": ["fixture", seq]},
                producer="local", event_id=str(seq), kind="price", occurred_at=stamp.isoformat())
    result = cadence.dispatch(lambda x: {"proposal": None, "next_state": {"n": x["revision"] + 1}},
                              data=data, now=datetime.now(timezone.utc))
    assert result["status"] == "noop"
    return started - received, time.perf_counter() - received


def _worker(pipe, key, trigger, preview):
    from kite_algo_worker.cadence import Cadence

    def call(method, data, **_):
        pipe.send((method, data))
        return pipe.recv()

    client = SimpleNamespace(
        preview_cadence=lambda *_: preview,
        begin_decision=partial(call, "begin"),
        commit_decision=partial(call, "commit"),
    )
    ctx = SimpleNamespace(client=client, session=SimpleNamespace(market_open=lambda **_: True),
                          run=SimpleNamespace(session_nonce="fixture"), run_id=key)
    cadence = Cadence(ctx, trigger, day=preview["session_date"])
    started = time.process_time()
    pipe.send("ready")
    while True:
        msg = pipe.recv()
        if msg is None:
            return
        cadence.preview["first_at"], received, stamp, seq = msg
        wait, _ = _dispatch(cadence, received, stamp, seq)
        pipe.send(("done", (wait, time.process_time() - started)))


class SDKProcess:
    """One stateful cadence per child. Only one outstanding dispatch per setup."""

    def __init__(self, cadence, request):
        # Spawn avoids inheriting the parent's pooled Postgres connections.
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.preview = cadence.preview
        self.client = cadence.ctx.client
        self.cpu = 0.0
        self.process = ctx.Process(target=_worker, args=(child, cadence.ctx.run_id, cadence.trigger, self.preview))
        self.process.start()
        child.close()
        request.addfinalizer(self.close)
        ready = self._receive()
        assert ready == "ready"

    def _receive(self):
        if not self.pipe.poll(30):
            raise TimeoutError("SDK process did not respond")
        return self.pipe.recv()

    def dispatch(self, received, stamp, seq):
        self.pipe.send((self.preview["first_at"], received, stamp, seq))
        for method, handler in (("begin", self.client.begin_decision), ("commit", self.client.commit_decision)):
            action, data = self._receive()
            assert action == method
            row = handler(data)
            # Keep internal ledger fields out of the synthetic worker reply.
            fields = ("status", "trigger_key", "evaluation_id", "decision_time", "lease_epoch",
                      "revision", "state", "snapshot", "watermark") if method == "begin" else ("status",)
            self.pipe.send({key: row[key] for key in fields})
        action, (wait, self.cpu) = self._receive()
        assert action == "done"
        return wait, time.perf_counter() - received

    def close(self):
        try:
            if self.process.is_alive():
                self.pipe.send(None)
                self.process.join(3)
        finally:
            self.pipe.close()
            if self.process.is_alive():
                self.process.kill()
            self.process.join()
            self.process.close()
