"""Opt-in capture of supported observations from a bound hosted paper run."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .practice import Contract, CoverageError, Recorder, _integer, _json, _number, _proposal_digest, _time


logger = logging.getLogger(__name__)
MAX_BYTES = 8 * 1024 * 1024
TAPE_NAME = "practice-observations.ndjson"
_CAPTURE_PARAM = "practice_recording"
_PRIVATE = re.compile(r"token|secret|password|credential|auth|cookie|nonce|key|account|user|bearer", re.I)
_PUBLIC_TEXT = re.compile(r"[\w .:+-]{1,40}", re.ASCII)
_COORDINATE = re.compile(r"[A-Za-z0-9 .:+_&/-]{1,80}")
_RESULTS = {"accepted", "approved", "rejected", "refused", "requested", "queued", "dispatching", "executed",
            "dispatch_unresolved", "no_op", "cancelled"}


def _utcnow():
    return datetime.now(timezone.utc)


def _public_param(value):
    if type(value) in (bool, int, float) or value is None:
        _json(value)
        return value
    if isinstance(value, str) and _PUBLIC_TEXT.fullmatch(value) and not _PRIVATE.search(value):
        return value
    raise CoverageError("unsupported_public_parameter")


def _public_contract(row):
    contract = Contract(**row)
    for value in (contract.contract_id, contract.exchange, contract.tradingsymbol, contract.product):
        if not isinstance(value, str) or not _COORDINATE.fullmatch(value):
            raise CoverageError("invalid_public_contract_identity")
    _integer(contract.instrument_token, minimum=1)
    _integer(contract.lot_size, minimum=1)
    for value in (contract.catalog_at, contract.valid_from, contract.valid_through):
        _time(value)
    if contract.sell_from is not None:
        _time(contract.sell_from)
    if contract.sell_authorized is not None and type(contract.sell_authorized) is not bool:
        raise CoverageError("invalid_delivery_pin")
    if contract.instrument_type not in {"EQ", "CE", "PE", "INDEX"}:
        raise CoverageError("unsupported_contract_type")
    if contract.underlying and not _COORDINATE.fullmatch(contract.underlying):
        raise CoverageError("invalid_public_contract_identity")
    if contract.expiry is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", contract.expiry):
        raise CoverageError("invalid_contract_expiry")
    if contract.strike is not None:
        _number(contract.strike, positive=True)
    return contract


class _Capture:
    def __init__(self, ctx, source, options, clock):
        self.clock = clock
        self.ctx = ctx
        self.options = options
        self.original_run = ctx.run
        self.contracts = [_public_contract(row) for row in options["contracts"]]
        if not self.contracts or len(self.contracts) > 100:
            raise CoverageError("unsupported_catalog_size")
        config = ctx.run.config
        original = ctx.run.run
        if (config.execution_mode != "paper" or original.get("execution_mode") != "paper"
                or original.get("strategy_run_id") != ctx.run_id
                or original.get("account_scope") != config.account_scope
                or original.get("template_id") != config.template_id):
            raise CoverageError("unverified_paper_binding")
        if not Path(ctx.scratch).is_dir():
            raise CoverageError("missing_job_scratch")
        self.source = Path(source)
        self.source_hash = hashlib.sha256(self.source.read_bytes()).hexdigest()
        public_keys = options.get("public_params", [])
        if (not isinstance(public_keys, list) or len(public_keys) > 32
                or any(not isinstance(key, str) or not key.isidentifier() or _PRIVATE.search(key) for key in public_keys)):
            raise CoverageError("invalid_public_parameter_names")
        self.header = {
            "source_sha256": self.source_hash, "environment": "paper", "source": "hosted_paper_observation",
            "binding_sha256": hashlib.sha256(_json([ctx.run_id, config.account_scope, config.template_id])).hexdigest(),
            "contracts": [vars(contract) for contract in self.contracts],
            "params": {key: _public_param(ctx.params[key]) for key in public_keys},
            "starting_cash": str(_number(options["starting_cash"])), "fee_bps": str(_number(options["fee_bps"])),
            "slippage_bps": str(_number(options["slippage_bps"])), "signal_only": options.get("signal_only") is True,
            "quote_max_age_s": _integer(options.get("quote_max_age_s", 60), minimum=1),
        }
        if "option_margin_per_unit" in options:
            self.header["option_margin_per_unit"] = str(_number(options["option_margin_per_unit"], positive=True))
        if "universe" in options:
            universe = options["universe"]
            members = universe["members"]
            if not isinstance(members, dict) or not all(_COORDINATE.fullmatch(key) and _COORDINATE.fullmatch(value)
                                                         for key, value in members.items()):
                raise CoverageError("invalid_universe_members")
            self.header["universe"] = {"revision": _public_param(universe["revision"]), "members": members,
                "published_at": _time(universe["published_at"]).isoformat(), "capital": str(_number(universe["capital"], positive=True))}
        self.path = Path(ctx.scratch).resolve() / TAPE_NAME
        self.recorder = Recorder(self.path, self.header, max_bytes=_integer(options.get("max_bytes", MAX_BYTES), minimum=1024))
        if self.recorder.max_bytes > MAX_BYTES:
            raise CoverageError("recording_limit_too_large")
        self.seen = {}
        self.last_bar = {}
        self.evaluated = None
        self.observed_book = False
        self.incident = None

    def block(self, reason):
        if self.incident is None:
            self.incident = reason
            if self.recorder.coverage == "complete":
                self.recorder.coverage = "incomplete"
            # A fixed reason only. API responses and exception strings stay out of the run log.
            logger.warning("Paper practice capture incomplete: %s", reason)

    def record(self, frame):
        if self.incident:
            return
        try:
            if not self.recorder.record(frame):
                self.block("size_limit")
        except (OSError, TypeError, ValueError):
            self.block("record_write_failed")

    def observe_contract(self, row, now):
        matches = [contract for contract in self.contracts if contract.instrument_token == row["instrument_token"]
                   and contract.available(now)]
        if len(matches) != 1:
            raise CoverageError("unrecorded_or_ambiguous_contract")
        contract = matches[0]
        symbol = row.get("symbol") or f"{row.get('exchange')}:{row.get('tradingsymbol')}"
        if symbol != contract.coordinate:
            raise CoverageError("observed_contract_mapping_changed")
        if row.get("lot_size") is not None and row["lot_size"] != contract.lot_size:
            raise CoverageError("observed_lot_size_changed")
        if contract.expiry and row.get("expiry") != contract.expiry:
            raise CoverageError("observed_contract_expiry_changed")
        if contract.strike is not None and _number(row.get("strike")) != _number(contract.strike):
            raise CoverageError("observed_contract_strike_changed")
        return contract

    def distinct(self, key, frame):
        previous = self.seen.get(key)
        current = frame["observed_at"]
        values = {field: value for field, value in frame.items() if field != "available_at"}
        if previous and _time(current) <= _time(previous["observed_at"]):
            if previous == values:
                return
            raise CoverageError("observation_reordered_or_corrected")
        self.seen[key] = values
        self.record(frame)

    def quotes(self, result):
        now = self.clock()
        if result.get("missing") or not result.get("quotes"):
            raise CoverageError("requested_quote_missing")
        for row in result["quotes"]:
            contract = self.observe_contract(row, now)
            observed = _time(row["received_at"])
            if observed > now or row.get("is_stale") is True:
                raise CoverageError("stale_or_future_quote")
            frame = {"type": "quote", "contract_id": contract.contract_id, "available_at": now.isoformat(),
                     "observed_at": observed.isoformat(), "last_price": str(_number(row["last_price"], positive=True))}
            if row.get("volume") is not None:
                frame["volume"] = _integer(row["volume"])
            depth = row.get("depth") or {}
            if depth.get("buy") and depth.get("sell"):
                frame["depth"] = {}
                for side, label in (("buy", "bid"), ("sell", "ask")):
                    levels = []
                    for raw in depth[side][:5]:
                        level = {"price": float(_number(raw["price"], positive=True)), "quantity": _integer(raw["quantity"])}
                        if raw.get("orders") is not None:
                            level["orders"] = _integer(raw["orders"])
                        levels.append(level)
                    frame["depth"][side] = levels
                    frame[label] = str(_number(depth[side][0]["price"], positive=True))
                    frame[f"{label}_size"] = levels[0]["quantity"]
            elif not self.header["signal_only"]:
                raise CoverageError("observed_quote_has_no_executable_depth")
            self.distinct(("quote", contract.contract_id), frame)

    def bars(self, result):
        now = self.clock()
        contract = self.observe_contract(result, now)
        interval = result["interval"]
        minutes = {"minute": 1, "5minute": 5, "15minute": 15}
        if interval not in minutes and interval != "day":
            raise CoverageError("unsupported_bar_resolution")
        if not result.get("candles") or (result.get("current") or {}).get("is_complete") is False:
            raise CoverageError("missing_or_forming_bar")
        stream = ("bar", contract.contract_id, interval)
        for row in result["candles"]:
            start = _time(row["ts"])
            close = (start + timedelta(minutes=minutes[interval]) if interval in minutes else
                     _time(self.options.get("session_closes", {}).get(start.date().isoformat())))
            if not start < close <= now or row.get("is_complete") is not True:
                raise CoverageError("invalid_or_future_bar")
            frame = {"type": "bar", "contract_id": contract.contract_id, "interval": interval, "ts": start.isoformat(),
                     "available_at": now.isoformat(), "observed_at": close.isoformat(), "is_complete": True,
                     **{key: str(_number(row[key], positive=key != "volume")) for key in ("open", "high", "low", "close", "volume")}}
            if interval == "day":
                frame["session_close"] = close.isoformat()
            key = (*stream, start)
            previous = self.last_bar.get(stream)
            if key not in self.seen and previous is not None and close <= previous:
                raise CoverageError("unrecorded_historical_backfill")
            self.distinct(key, frame)
            self.last_bar[stream] = max(previous or close, close)

    def evaluation(self, occurrence):
        evaluation_id = occurrence.get("evaluation_id")
        kind = occurrence.get("evaluation_kind")
        if self.evaluated or not isinstance(evaluation_id, str) or not _COORDINATE.fullmatch(evaluation_id):
            self.block("missing_or_multiple_evaluations")
            return
        if kind not in {"run_now", "session_occurrence", "scheduled_occurrence"}:
            self.block("unsupported_evaluation_kind")
            return
        if not self.observed_book and not self.header["signal_only"]:
            self.block("starting_book_not_observed")
        self.evaluated = evaluation_id
        self.record({"type": "evaluate", "evaluation_id": evaluation_id, "evaluation_kind": kind,
                     "available_at": self.clock().isoformat()})

    def safely(self, consume, result):
        if self.incident:
            return
        try:
            consume(result)
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            self.block("unsupported_or_incomplete_observation")


class _MarketObserver:
    def __init__(self, real, capture):
        self._real = real
        self._capture = capture

    def get_quotes(self, *args, **kwargs):
        data = self._real.get_quotes(*args, **kwargs)
        self._capture.safely(self._capture.quotes, data)
        return data

    def get_candles(self, *args, **kwargs):
        data = self._real.get_candles(*args, **kwargs)
        self._capture.safely(self._capture.bars, data)
        return data

    def resolve_ticker(self, *args, **kwargs):
        data = self._real.resolve_ticker(*args, **kwargs)
        self._capture.safely(lambda row: self._capture.observe_contract(row.get("instrument", row), self._capture.clock()), data)
        return data

    def __getattr__(self, name):
        self._capture.block("unsupported_market_adapter")
        return getattr(self._real, name)


class _RunObserver:
    def __init__(self, real, client, capture):
        self._real = real
        self.client = client
        self._capture = capture

    def owned_work(self):
        data = self._real.owned_work()

        def observe(book):
            if not self._capture.evaluated:
                self._capture.observed_book = True
                if book.get("pending") or book.get("positions") or book.get("coverage") != "known":
                    self._capture.block("starting_book_not_verified_empty")

        self._capture.safely(observe, data)
        return data

    def submit_and_request_execution(self, proposal, *, idempotency_key):
        self._capture.safely(self._capture.evaluation, proposal)
        result = self._real.submit_and_request_execution(proposal, idempotency_key=idempotency_key)

        def observe(response):
            request = response.get("execution_request") or {}
            status = request.get("status") or response.get("status")
            self._capture.record({"type": "paper_outcome", "available_at": self._capture.clock().isoformat(),
                                  "evaluation_id": self._capture.evaluated,
                                  "proposal_sha256": _proposal_digest(proposal),
                                  "state": status if isinstance(status, str) and status in _RESULTS else "unknown"})

        self._capture.safely(observe, result)
        return result

    def __getattr__(self, name):
        if name not in {"attribution", "config", "run_id", "progress", "log_decision_event"}:
            self._capture.block("unsupported_run_adapter")
        return getattr(self._real, name)


def run_recorded_practice(main, ctx, source, *, clock=_utcnow):
    """Run the same strategy with best-effort capture when explicitly enabled."""
    options = ctx.params.get(_CAPTURE_PARAM)
    if ctx.execution_mode != "paper" or not isinstance(options, dict) or options.get("enabled") is not True:
        return main(ctx)
    try:
        capture = _Capture(ctx, source, options, clock)
        capture.recorder.__enter__()
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        logger.warning("Paper practice capture unavailable: invalid configuration or scratch file unavailable")
        return main(ctx)

    client, run = ctx.client, ctx.run
    try:
        ctx.client = _MarketObserver(client, capture)
        ctx.run = _RunObserver(run, ctx.client, capture)
        result = main(ctx)
        if not capture.evaluated:
            capture.safely(capture.evaluation, ctx.occurrence or {})
        if result not in (None, 0):
            capture.block("strategy_did_not_finish_cleanly")
        return result
    except BaseException:
        capture.block("strategy_interrupted")
        raise
    finally:
        ctx.client, ctx.run = client, run
        try:
            capture.recorder.__exit__(None)
        except OSError:
            logger.warning("Paper practice capture could not finalize its scratch recording")
