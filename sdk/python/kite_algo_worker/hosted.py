"""Hosted child bootstrap: build the ``ctx`` a hosted strategy's ``main(ctx)`` needs.

A hosted strategy is a single Python file with ``def main(ctx)``. The supervisor
runs ``python -m kite_algo_worker.hosted <source_file>`` with a minimal,
explicitly allowlisted environment (no supervisor/DB/broker credentials). This
module reads that environment, attaches to the existing run with the attach-only
SDK method, and calls the strategy's ``main``.

The uploaded source is imported **here, in the child process only** — never in
the API or the supervisor.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from pathlib import Path
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from typing import Any, Dict, Iterable, Mapping, Optional, TypedDict, Union

__all__ = ["ChildContext", "cnc_target", "build_context", "load_strategy_main", "run_child"]

_IST = timezone(timedelta(hours=5, minutes=30))
_ReportFields = Dict[str, Optional[Union[str, int, float, bool]]]


@dataclass
class SessionContext:
    """The one market session a scheduled child may propose within."""

    schedule_id: str
    date: str
    opens_at: str
    closes_at: str
    _next_seq: int = 0

    def next_evaluation_id(self) -> str:
        evaluation_id = f"session:{self.schedule_id}:{self.date}:{self._next_seq}"
        self._next_seq += 1
        return evaluation_id

    def market_open(self, *, now: Optional[datetime] = None) -> bool:
        moment = (now or datetime.now(_IST)).astimezone(_IST)
        if moment.date().isoformat() != self.date:
            return False
        opens = datetime.fromisoformat(self.opens_at).astimezone(_IST).time()
        closes = datetime.fromisoformat(self.closes_at).astimezone(_IST).time()
        return opens <= moment.time() < closes

ENV_BASE_URL = "KITE_ALGO_BASE_URL"
ENV_WORKER_TOKEN = "KITE_ALGO_WORKER_TOKEN"
ENV_RUN_ID = "KITE_ALGO_RUN_ID"
ENV_SESSION_NONCE = "KITE_ALGO_SESSION_NONCE"
ENV_TEMPLATE_ID = "KITE_ALGO_TEMPLATE_ID"
ENV_ACCOUNT_SCOPE = "KITE_ALGO_ACCOUNT_SCOPE"
ENV_MODE = "KITE_ALGO_MODE"
ENV_PARAMS = "KITE_ALGO_PARAMS"
ENV_SCRATCH = "KITE_ALGO_SCRATCH"


class OwnedQuote(TypedDict):
    exchange: str
    tradingsymbol: str
    instrument_token: int
    last_price: float
    received_at: str
    owned_units: int


def cnc_target(quote: Mapping[str, Any], quantity: int) -> Dict[str, Any]:
    """Build an absolute delivery target from a frozen quote. Sends nothing."""
    return {"target_kind": "single_instrument", "payload": {
        "instrument_token": quote["instrument_token"], "exchange": quote["exchange"],
        "tradingsymbol": quote["tradingsymbol"], "product": "CNC",
        "target_quantity": quantity, "reference_price": quote["last_price"],
    }}


@dataclass
class ChildContext:
    """What a hosted strategy's ``main(ctx)`` receives."""

    params: Dict[str, Any]
    client: Any
    run: Any  # ManagedRun (attach-only)
    scratch: Path
    template_id: str
    execution_mode: str
    run_id: str
    _session_cache: Optional[SessionContext] = field(default=None, init=False, repr=False, compare=False)
    _session_cache_built: bool = field(default=False, init=False, repr=False, compare=False)

    @property
    def occurrence(self) -> Optional[Dict[str, Any]]:
        """The occurrence this child was launched for, or ``None`` for run-now.

        Read from the platform binding the attach fetched (never chosen here).
        """
        config = getattr(self.run, "config", None)
        return config.hosted_occurrence if config is not None else None

    @property
    def session(self) -> Optional[SessionContext]:
        """The bound market session, or ``None`` for every other job kind.

        Built once and cached: ``next_evaluation_id()`` mints a fresh id each
        call, so re-reading this property must return the same instance
        rather than resetting the sequence to zero.
        """
        if self._session_cache_built:
            return self._session_cache
        self._session_cache_built = True
        occurrence = self.occurrence
        if not occurrence or occurrence.get("evaluation_kind") != "session_occurrence":
            self._session_cache = None
            return None
        schedule_id = occurrence.get("schedule_id")
        if not occurrence.get("session_date") or not occurrence.get("opens_at") or not occurrence.get("closes_at"):
            self._session_cache = None
            return None
        self._session_cache = SessionContext(
            schedule_id=str(schedule_id or ""),
            date=str(occurrence["session_date"]),
            opens_at=str(occurrence["opens_at"]),
            closes_at=str(occurrence["closes_at"]),
        )
        return self._session_cache

    def positive_int(self, name: str, *, default: Optional[int] = None) -> int:
        value = self.params[name] if default is None else self.params.get(name, default)
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive whole number")
        return value

    def positive_number(self, name: str) -> float:
        value = self.params[name]
        if type(value) not in (int, float) or not isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a positive finite number")
        return value

    def entry_deadline(self, exchange: str, *, exit_by: str, close_buffer_seconds: int) -> Optional[datetime]:
        """Return today's earlier verified cutoff or chosen IST exit, only during entry hours."""
        from .cadence import Trigger, instant

        now = datetime.now(_IST)
        chosen = datetime.strptime(exit_by, "%H:%M").time()
        trigger = Trigger(1, "daily", exchange, close_buffer_seconds=close_buffer_seconds)
        window = self.cadence(trigger, day=now.date().isoformat()).preview
        if window["status"] != "ready":
            print("No entry: verified trading window unavailable.")
            return None
        cutoff = instant(window["cutoff"]).astimezone(_IST)
        deadline = min(cutoff, datetime.combine(now.date(), chosen, _IST)).replace(second=0, microsecond=0)
        if not instant(window["first_at"]) <= now < deadline:
            print("No entry: outside the entry window.")
            return None
        return deadline

    def cadence(self, trigger=None, *, day: Optional[str] = None, lookbacks=()):
        """Bind a trigger from setup parameters or strategy code to a verified session."""
        from .cadence import Cadence

        trigger = self.params["trigger"] if trigger is None else trigger
        if self.session:
            if day is not None and day != self.session.date:
                raise ValueError("cadence must use the bound session date")
            day = self.session.date
        if day is None:
            raise ValueError("finite cadence requires its intended trading date")
        return Cadence(self, trigger, day=day, lookbacks=lookbacks)

    def progress(self, note: Optional[str] = None) -> Dict[str, Any]:
        """Report progress to the hosted attempt (the child's own liveness)."""
        return self.run.progress(note)

    def request_execution(self, plan_id: str, *, idempotency_key: str) -> Dict[str, Any]:
        """Ask the platform to execute a frozen plan of this run (governed)."""
        return self.run.request_execution(plan_id, idempotency_key=idempotency_key)

    def owned_work(self) -> Dict[str, Any]:
        """The strategy's own positions plus its pending execution work."""
        return self.run.owned_work()

    def ready_book(self, *, require_fresh: bool = False) -> Optional[Dict[str, Any]]:
        """Return known work with no pending requests. Fresh also excludes prior option runs."""
        work = self.owned_work()
        if work["coverage"] != "known":
            print("No entry: strategy ownership unknown.")
        elif work["pending"]:
            print("No entry: strategy has pending work.")
        elif require_fresh and (work["option_runs"] or any(
            row["net_quantity"] or row.get("unresolved_reason") for row in work["positions"]
        )):
            print("No entry: use a fresh setup with a verified flat book.")
        else:
            return work
        return None

    def owned_cnc_quote(self, symbol: str) -> Optional[OwnedQuote]:
        """Read a single EQ quote with verified owned units. Cadence checks freshness."""
        work = self.ready_book()
        if work is None:
            return None
        batch = self.quotes([symbol])
        if batch["missing"] or len(batch["quotes"]) != 1:
            print(f"No entry: quote unavailable for {symbol}.")
            return None
        quote, = batch["quotes"]
        if (quote["symbol"] != symbol or quote["instrument_type"] != "EQ"
                or f"{quote['exchange']}:{quote['tradingsymbol']}" != symbol):
            print(f"No entry: quote did not resolve to {symbol}.")
            return None
        units = 0
        for row in work["positions"]:
            if (row["exchange"], row["tradingsymbol"], row["product"]) != (
                quote["exchange"], quote["tradingsymbol"], "CNC"
            ):
                continue
            if (row["instrument_token"] != quote["instrument_token"] or row.get("unresolved_reason")
                    or type(row["net_quantity"]) is not int or row["net_quantity"] < 0):
                print(f"No entry: unverified CNC quantity for {symbol}.")
                return None
            units += row["net_quantity"]
        return {**quote, "owned_units": units}

    # -- the hosted surface ------------------------------------------------
    #
    # A hosted strategy DECIDES; the platform executes. Everything below is
    # read-only data or a governed proposal. Raw order placement is not part
    # of this surface (the server refuses it for hosted children).

    def propose(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Submit a proposal for this run; returns the frozen plan (places nothing)."""
        return self.run.submit_proposal(payload)

    def propose_and_execute(
        self, payload: Mapping[str, Any], *, idempotency_key: str
    ) -> Dict[str, Any]:
        """Propose, then request execution of the resulting plan (governed)."""
        return self.run.submit_and_request_execution(payload, idempotency_key=idempotency_key)

    def propose_and_execute_once(
        self, target_kind: str, payload: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Use one proposal and execution request per hosted run or scheduled occurrence.

        Retry with the same target. The platform still checks admission and
        execution authority. Use cadence decisions for a bound market session.
        """
        binding = self.run.attribution()
        strategy_id, account_id = binding.get("strategy_id"), binding.get("account_id")
        config = self.run.config
        if (
            not binding.get("attributed") or binding.get("binding_source") != "hosted_job"
            or not strategy_id or not account_id
            or f"hosted:{strategy_id}" != self.template_id
            or account_id != config.account_scope
            or binding.get("execution_environment") != self.execution_mode
            or self.run.run_id != self.run_id or not self.run.session_nonce
        ):
            raise ValueError("A claimed hosted run with matching strategy attribution is required")

        hosted = config.runtime_state.get("hosted")
        if not isinstance(hosted, Mapping):
            raise ValueError("The hosted job identity is missing")
        evaluation_kind = hosted.get("evaluation_kind")
        evaluation_id = hosted.get("evaluation_id")
        occurrence_key = hosted.get("occurrence_key")
        if evaluation_kind == "session_occurrence":
            raise ValueError("Use cadence decisions for a bound market session")
        if evaluation_kind == "scheduled_occurrence":
            if not occurrence_key or evaluation_id != f"sched:{occurrence_key}":
                raise ValueError("The scheduled occurrence evaluation identity is incomplete")
        elif (
            evaluation_kind in (None, "run_now") and evaluation_id is None
            and (occurrence_key is None or str(occurrence_key).startswith("manual:"))
        ):
            evaluation_kind = "run_now"
            evaluation_id = f"run:{self.run_id}"
        else:
            raise ValueError("The hosted job evaluation identity is unsupported")

        key = evaluation_id
        if not 8 <= len(key) <= 160:
            key = "hosted-once:" + sha256(evaluation_id.encode()).hexdigest()
        return self.propose_and_execute(
            {
                "strategy_run_id": self.run_id,
                "strategy_id": strategy_id,
                "account_scope": account_id,
                "evaluation_kind": evaluation_kind,
                "evaluation_id": evaluation_id,
                "target_kind": target_kind,
                "payload": dict(payload),
            },
            idempotency_key=key,
        )

    def request_decision_execution(self, decision: Dict[str, Any]) -> Dict[str, Any]:
        """Request the validated plan returned by a durable session decision."""
        from .decisions import request_decision_execution

        return request_decision_execution(self, decision)

    def execution_requests(self, *, limit: int = 50) -> Dict[str, Any]:
        """This run's execution requests, newest first."""
        return self.run.execution_requests(limit=limit)

    def wait_for_execution(self, request_id: str, *, timeout: float = 90) -> Dict[str, Any]:
        """Wait for a terminal request receipt and report progress while it is pending.

        The receipt describes dispatch, including refusal or unresolved outcomes.
        Check its outcome and the owned book for fill evidence. Waiting never
        resubmits or cancels a request, including when the poll deadline expires.
        Individual HTTP calls retain the client's transport timeout.
        """
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("Execution wait timeout must be finite and positive")
        deadline = monotonic() + timeout
        status = "unread"
        while monotonic() < deadline:
            result = self.run.execution_request(request_id)
            status = result.get("status")
            if result.get("terminal") is True:
                return result
            if status not in ("awaiting_approval", "queued", "dispatching"):
                raise RuntimeError(f"Unknown execution request status: {status!r}")
            if monotonic() >= deadline:
                break
            progress = self.progress(result.get("next_action") or f"Execution request {request_id}: {status}")
            if progress.get("recorded") is not True:
                raise RuntimeError(f"Hosted progress was not recorded while waiting for {request_id}")
            sleep(max(0, min(2, deadline - monotonic())))
        raise TimeoutError(f"Execution request {request_id} is still {status} after {timeout:g}s")

    def report_execution(self, request: Mapping[str, Any], *, exit_at: Optional[datetime] = None) -> int:
        """Wait for dispatch and return a child exit code. A timeout still raises TimeoutError."""
        request_id = request["request_id"]
        timeout = 90
        if exit_at is not None:
            timeout = min(timeout, (exit_at - datetime.now(_IST)).total_seconds())
            if timeout <= 0:
                print(f"Time exit reached. Check request {request_id} and reject any late approval.")
                return 1
        print(f"Request {request_id}: {request.get('status', 'pending')}. Waiting up to {timeout:g}s.", flush=True)
        receipt = self.wait_for_execution(request_id, timeout=timeout)
        detail = receipt.get("refusal_code") or receipt.get("outcome_state")
        print(f"Request {request_id}: {receipt['status']}" + (f" ({detail})" if detail else "")
              + ". Check the strategy book or option run for fills.")
        return 0 if receipt["status"] == "executed" else 1

    def quotes(self, instruments: Iterable[Union[str, int]], mode: str = "quote") -> Dict[str, Any]:
        """Live quotes for ``EXCHANGE:SYMBOL`` strings or instrument tokens."""
        return self.client.get_quotes(instruments, mode=mode)

    def candles(
        self, instrument: Union[str, int], interval: str = "5minute", lookback: int = 50
    ) -> Dict[str, Any]:
        """Recent candles for one instrument."""
        return self.client.get_candles(instrument, interval=interval, lookback=lookback)

    def option_chain(self, underlying: str, *, expiry: Optional[str] = None) -> Dict[str, Any]:
        """The live option chain (Greeks included) for an index underlying."""
        return self.client.options.get_chain(underlying, expiry=expiry)

    def report(
        self, title: str, *, summary: str = "", metrics: Optional[_ReportFields] = None,
        rows: Optional[list[_ReportFields]] = None, series: Optional[Dict[str, list[float]]] = None,
        decision_id: Optional[str] = None,
    ) -> bool:
        """Log a display-only snapshot after deciding. Failure never retries a decision.

        Use a stable decision_id per evaluation. Only include owner-visible data.
        """
        try:
            from .reports import validate_report

            report = dict(title=title, summary=summary, decision_id=decision_id,
                          metrics={} if metrics is None else metrics,
                          rows=[] if rows is None else rows,
                          series={} if series is None else series)
            validate_report(report)
            self.log_decision(decision_type="note", action="observe", summary=summary.strip() or title,
                              metadata={"strategy_report": report})
            return True
        except Exception:
            return False

    def log_decision(self, **payload: Any) -> Dict[str, Any]:
        """Record why the strategy did what it did (lands in the journal)."""
        return self.run.log_decision_event(**payload)


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"missing required hosted child environment variable {name}")
    return value


def build_context() -> ChildContext:
    from .client import AlgoWorkerConfig, KiteAlgoWorkerClient
    from .run_config import RunConfig

    base_url = _require(ENV_BASE_URL)
    token = _require(ENV_WORKER_TOKEN)
    run_id = _require(ENV_RUN_ID)
    nonce = _require(ENV_SESSION_NONCE)
    template_id = _require(ENV_TEMPLATE_ID)
    account_scope = _require(ENV_ACCOUNT_SCOPE)
    mode = os.environ.get(ENV_MODE) or "paper"
    params = json.loads(os.environ.get(ENV_PARAMS) or "{}")
    scratch = Path(os.environ.get(ENV_SCRATCH) or os.getcwd())

    client = KiteAlgoWorkerClient(AlgoWorkerConfig(base_url=base_url, token=token))
    config = RunConfig(template_id=template_id, account_scope=account_scope, execution_mode=mode)
    managed = client.attach_run(run_id, session_nonce=nonce, config=config)
    return ChildContext(
        params=dict(params),
        client=client,
        run=managed,
        scratch=scratch,
        template_id=template_id,
        execution_mode=mode,
        run_id=run_id,
    )


def load_strategy_main(source_path: str):
    """Import the uploaded file in this (child) process and return its ``main``.

    The module is registered in ``sys.modules`` for the duration of the import,
    under the name the loader gives it. That registration is a correctness
    requirement, not bookkeeping: a source that uses
    ``from __future__ import annotations`` (or any quoted annotation) makes
    ``@dataclass`` resolve its string annotations through
    ``sys.modules[cls.__module__]``, and an unregistered module makes that lookup
    return ``None`` -- the import then dies with ``AttributeError: 'NoneType'
    object has no attribute '__dict__'`` before a single line of strategy code
    runs. On the failure path the previous entry is restored (or the name removed
    if there was none), so a half-built module is never left behind.
    """
    path = Path(source_path)
    if not path.is_file():
        raise RuntimeError(f"hosted strategy source not found: {source_path}")
    spec = importlib.util.spec_from_file_location("hosted_strategy", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load hosted strategy source: {source_path}")
    module = importlib.util.module_from_spec(spec)
    module_name = spec.name or "hosted_strategy"
    previous = sys.modules.get(module_name)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if previous is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous
        raise
    main = getattr(module, "main", None)
    if not callable(main):
        raise RuntimeError("hosted strategy must define a callable main(ctx)")
    return main


def run_child(source_path: Optional[str] = None) -> int:
    if source_path is None:
        if len(sys.argv) < 2:
            raise RuntimeError("usage: python -m kite_algo_worker.hosted <source_file>")
        source_path = sys.argv[1]
    main = load_strategy_main(source_path)
    ctx = build_context()
    if ctx.execution_mode == "paper" and "practice_recording" in ctx.params:
        from .practice_capture import run_recorded_practice

        result = run_recorded_practice(main, ctx, source_path)
    else:
        result = main(ctx)
    if isinstance(result, int):
        return result
    return 0


def _cli() -> int:
    try:
        return run_child()
    except Exception as exc:  # surfaced to the supervisor's captured log
        print(f"hosted child failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess tests
    raise SystemExit(_cli())
