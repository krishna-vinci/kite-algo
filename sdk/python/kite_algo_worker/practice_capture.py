"""Opt-in capture of supported observations from a bound hosted paper run."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .exceptions import KiteAlgoWorkerError
from .practice import Contract, CoverageError, Recorder, _integer, _json, _number, _proposal_digest, _time


logger = logging.getLogger(__name__)
MAX_BYTES = 8 * 1024 * 1024
TAPE_NAME = "practice-observations.ndjson"
_CAPTURE_PARAM = "practice_recording"
_PRIVATE = re.compile(r"token|secret|password|credential|auth|cookie|nonce|key|account|user|bearer", re.I)
_PUBLIC_TEXT = re.compile(r"[\w .:+-]{1,40}", re.ASCII)
_COORDINATE = re.compile(r"[A-Za-z0-9 .:+_&/-]{1,80}")
_RESULTS = {"accepted", "approved", "rejected", "refused", "requested", "queued", "dispatching", "executed",
            "dispatch_unresolved", "no_op", "cancelled", "awaiting_approval", "expired"}
_PLAN_RESULTS = {"validated", "refused", "rejected", "invalid"}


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


def _snapshot_fields(row, names):
    return {key: row[key] for key in names if key in row}


def _public_tick(row, contract, now):
    tick = _snapshot_fields(row, ("mode", "is_stale", "depth_available"))
    if tick.get("mode") not in {None, "ltp", "quote", "full"}:
        raise CoverageError("unsupported_tick_mode")
    for name in ("is_stale", "depth_available"):
        if name in tick and type(tick[name]) is not bool:
            raise CoverageError("invalid_tick_flag")
    tick.update(symbol=contract.coordinate, instrument_token=contract.instrument_token,
                tradingsymbol=contract.tradingsymbol, exchange=contract.exchange, lot_size=contract.lot_size)
    for key in ("received_at", "exchange_timestamp", "last_trade_time"):
        if row.get(key) is not None:
            if _time(row[key]) > now:
                raise CoverageError("future_tick")
            tick[key] = row[key]
    for key in ("last_price", "change", "age_ms", "volume", "last_quantity", "average_price", "buy_quantity",
                "sell_quantity", "shard_id", "sequence", "skipped", "strike"):
        if row.get(key) is not None:
            value = row[key]
            if type(value) not in (float, int):
                raise CoverageError("unsupported_tick_number")
            tick[key] = value
    if "feed_epoch" in row:
        tick["feed_epoch"] = _feed_epoch(row["feed_epoch"])
        tick["cursors"] = _public_cursors(row["cursors"])
    if contract.expiry is not None:
        tick["expiry"] = contract.expiry
    if isinstance(row.get("ohlc"), dict):
        tick["ohlc"] = {key: float(_number(row["ohlc"][key])) for key in ("open", "high", "low", "close")}
    if isinstance(row.get("depth"), dict):
        tick["depth"] = {side: [{
            "price": float(_number(level["price"])), "quantity": _integer(level["quantity"]),
            **({"orders": _integer(level["orders"])} if "orders" in level else {}),
        } for level in row["depth"][side][:5]] for side in ("buy", "sell")}
    return tick


def _feed_epoch(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise CoverageError("invalid_feed_epoch")
    return value


def _public_cursors(cursors):
    if set(cursors) - {"1", "2", "3"}:
        raise CoverageError("invalid_feed_shard")
    return {shard: [_feed_epoch(epoch), _integer(sequence, minimum=1)] for shard, (epoch, sequence) in cursors.items()}


def _public_series(series, now):
    output = []
    for row in series:
        if not _COORDINATE.fullmatch(row["symbol"]) or row["ready"] is not True:
            raise CoverageError("unverified_lookback")
        if _time(row["latest"]) > now:
            raise CoverageError("future_lookback")
        item = _snapshot_fields(row, ("symbol", "interval", "required", "available", "ready", "reason", "latest"))
        if "bars" in row:
            bars = row["bars"]
            for bar in bars:
                if bar["is_complete"] is not True or _time(bar["timestamp"]) >= now:
                    raise CoverageError("forming_or_future_lookback_bar")
                if any(bar.get(key) is not None and type(bar[key]) not in (int, float)
                       for key in ("open", "high", "low", "close", "volume")):
                    raise CoverageError("invalid_lookback_number")
            item["bars"] = [_snapshot_fields(bar, ("open", "high", "low", "close", "volume", "is_complete", "timestamp"))
                            for bar in bars]
        else:
            values = row["indicator"]
            plots = values["values"]
            if (not _PUBLIC_TEXT.fullmatch(values["name"]) or any(_time(stamp) >= now for stamp in values["timestamps"])
                    or type(plots) not in (dict, list)):
                raise CoverageError("invalid_lookback_indicator")
            segments = plots if isinstance(plots, dict) else {"values": plots}
            for name, points in segments.items():
                if (not _PUBLIC_TEXT.fullmatch(name) or _PRIVATE.search(name) or type(points) is not list
                        or any(point is not None and type(point) not in (float, int) for point in points)):
                    raise CoverageError("invalid_lookback_indicator_values")
            item["indicator"] = _snapshot_fields(values, ("name", "timestamps", "values", "ready"))
        output.append(item)
    return output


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
            "full_proposal_fingerprint": True,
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
        self.driver = None
        self.session_revision = None
        self.session_plan = None
        self.session_requested = False
        self.warming = False

    def session_driver(self, payload):
        cadence, driver, supported, quote_mode = payload
        session = self.ctx.session
        if self.driver or self.evaluated or not session or not supported:
            raise CoverageError("unsupported_session_driver")
        self.driver = cadence
        self.session_mode = driver
        self.observe_book(self.original_run.owned_work())
        occurrence = self.ctx.occurrence
        self.record({"type": "session_start", "available_at": self.clock().isoformat(), "driver": driver,
                     "quote_mode": quote_mode,
                     "trigger": asdict(cadence.trigger), "session_date": session.date,
                     "lookbacks_sha256": hashlib.sha256(_json([asdict(item) for item in cadence.lookbacks])).hexdigest(),
                     "bounds": {name: _time(occurrence[name]).isoformat()
                                for name in ("opens_at", "closes_at", "due_at", "stop_at")}})

    def session_decision(self, payload):
        cadence, observed, outcome = payload
        if self.driver is not cadence or observed is None:
            raise CoverageError("uncaptured_or_replayed_session_input")
        inputs, result = observed
        decision_at = _time(inputs["decision_time"])
        now = self.clock()
        snapshot = inputs["snapshot"]
        clock = snapshot["session"]
        if decision_at > now or not _time(clock["first_at"]) <= decision_at < _time(clock["cutoff"]):
            raise CoverageError("invalid_decision_clock")
        revision = _integer(inputs["revision"])
        if self.session_revision is None:
            if inputs["state"] != {}:
                raise CoverageError("initial_session_state_not_empty")
        elif revision != self.session_revision + 1:
            raise CoverageError("session_revision_gap")
        raw = snapshot["input"]
        tick = _public_tick(raw, self.observe_contract(raw, decision_at), decision_at) if raw else {}
        watermark = {"observed_at": _time(inputs["watermark"]["observed_at"]).isoformat()}
        if _time(watermark["observed_at"]) > decision_at:
            raise CoverageError("future_watermark")
        if "cursors" in inputs["watermark"]:
            watermark["cursors"] = _public_cursors(inputs["watermark"]["cursors"])
        if "slot" in inputs["watermark"]:
            watermark["slot"] = _integer(inputs["watermark"]["slot"])
        if inputs["watermark"].get("catch_up") is True:
            watermark["catch_up"] = True
        key = inputs["trigger_key"]
        if not isinstance(key, str) or not re.fullmatch(r"(?:tick|sampled|seconds|minutes|session|daily|weekly|monthly):[0-9W:-]{1,90}", key):
            raise CoverageError("unsupported_trigger_identity")
        proposal = result["proposal"]
        status = outcome["status"]
        plan_result = outcome.get("proposal_result") or {}
        if (proposal is None and status != "noop" or proposal is not None and
                (status != "delivered" or plan_result.get("status") not in _PLAN_RESULTS)):
            raise CoverageError("unresolved_session_decision")
        self.session_revision = revision
        self.session_plan = (plan_result.get("plan") or {}).get("plan_id")
        self.session_requested = False
        public_clock = _snapshot_fields(clock, ("schema_version", "kind", "exchange", "timezone", "intended_date",
                                                "status", "session_date", "period_key", "first_at", "cutoff",
                                                "step_seconds", "slot_count", "catch_up_until",
                                                "holiday_shift_limit_days"))
        self.record({"type": "session_decision", "available_at": now.isoformat(), "decision_time": decision_at.isoformat(),
                     "revision": revision, "trigger_key": key,
                     "snapshot": {"input": tick, "series": _public_series(snapshot["series"], decision_at),
                                  "session": public_clock},
                     "watermark": watermark, "state_before_sha256": hashlib.sha256(_json(inputs["state"])).hexdigest(),
                     "state_after_sha256": hashlib.sha256(_json(result["next_state"])).hexdigest(),
                     "proposal_sha256": _proposal_digest(proposal, full=True) if proposal is not None else None,
                     "plan_status": plan_result.get("status"), "status": status})

    def stream_result(self, outcome):
        status = outcome["status"]
        if status not in {"noop", "delivered"}:
            if status != "skipped":
                raise CoverageError("incomplete_stream_decision")
            self.record({"type": "session_skip", "available_at": self.clock().isoformat()})

    def observe_book(self, book):
        if self.session_revision is None and not self.evaluated:
            self.observed_book = True
            if book.get("pending") or book.get("positions") or book.get("coverage") != "known":
                self.block("starting_book_not_verified_empty")
        else:
            self.block("unrecorded_owned_book")

    def session_execution(self, payload):
        plan_id, response = payload
        if not self.session_plan or self.session_plan != plan_id or self.session_requested:
            raise CoverageError("unbound_or_repeated_session_request")
        status = (response.get("execution_request") or {}).get("status") or response.get("status")
        if status not in _RESULTS:
            raise CoverageError("unsupported_session_request_state")
        self.session_requested = True
        self.record({"type": "session_execution", "available_at": self.clock().isoformat(),
                     "revision": self.session_revision, "status": status})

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
        minutes = {"minute": 1, "3minute": 3, "5minute": 5, "10minute": 10, "15minute": 15, "30minute": 30, "60minute": 60}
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
        except (KeyError, ValueError, TypeError, AttributeError, IndexError, OverflowError, KiteAlgoWorkerError, OSError):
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
        if not self._capture.warming:
            self._capture.safely(self._capture.bars, data)
        return data

    def resolve_ticker(self, *args, **kwargs):
        data = self._real.resolve_ticker(*args, **kwargs)
        self._capture.safely(lambda row: self._capture.observe_contract(row.get("instrument", row), self._capture.clock()), data)
        return data

    def decision_checkpoint(self, *args, **kwargs):
        data = self._real.decision_checkpoint(*args, **kwargs)
        if self._capture.session_revision is None and (data.get("pending_trigger") or data.get("watermark")):
            self._capture.block("session_started_with_existing_cursor")
        return data

    def __getattr__(self, name):
        if self._capture.warming and name in {"get_market_calendar", "get_historical_candles", "calculate_indicator"}:
            return getattr(self._real, name)
        if name not in {"preview_cadence", "decision_checkpoint", "begin_decision", "commit_decision", "stream_ticks"}:
            self._capture.block("unsupported_market_adapter")
        return getattr(self._real, name)


class _RunObserver:
    def __init__(self, real, client, capture):
        self._real = real
        self.client = client
        self._capture = capture

    def owned_work(self):
        data = self._real.owned_work()
        self._capture.safely(self._capture.observe_book, data)
        return data

    def request_execution(self, plan_id, *, idempotency_key):
        result = self._real.request_execution(plan_id, idempotency_key=idempotency_key)
        self._capture.safely(self._capture.session_execution, (plan_id, result))
        return result

    def submit_and_request_execution(self, proposal, *, idempotency_key):
        if self._capture.driver is not None:
            self._capture.block("unexpected_direct_session_proposal")
        self._capture.safely(self._capture.evaluation, proposal)
        result = self._real.submit_and_request_execution(proposal, idempotency_key=idempotency_key)

        def observe(response):
            request = response.get("execution_request") or {}
            status = request.get("status") or response.get("status")
            self._capture.record({"type": "paper_outcome", "available_at": self._capture.clock().isoformat(),
                                  "evaluation_id": self._capture.evaluated,
                                  "proposal_sha256": _proposal_digest(proposal, full=True),
                                  "state": status if isinstance(status, str) and status in _RESULTS else "unknown"})

        self._capture.safely(observe, result)
        return result

    def __getattr__(self, name):
        if name not in {"attribution", "config", "run_id", "session_nonce", "progress", "log_decision_event"}:
            self._capture.block("unsupported_run_adapter")
        return getattr(self._real, name)


def run_recorded_practice(main, ctx, source, *, clock=_utcnow):
    """Run the same strategy with best-effort capture when explicitly enabled."""
    options = ctx.params.get(_CAPTURE_PARAM)
    if ctx.execution_mode != "paper" or not isinstance(options, dict) or options.get("enabled") is not True:
        return main(ctx)
    try:
        capture = _Capture(ctx, source, options, clock)
        reserved = os.getenv("KITE_ALGO_PRACTICE_TAPE_LIMIT")
        if reserved is not None and capture.recorder.max_bytes > int(reserved):
            raise CoverageError("host_recording_quota")
        capture.recorder.__enter__()
    except CoverageError as exc:
        if str(exc) == "host_recording_quota":
            logger.warning("Paper practice capture unavailable: host recording quota")
        else:
            logger.warning("Paper practice capture unavailable: invalid coverage configuration")
        return main(ctx)
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        logger.warning("Paper practice capture unavailable: invalid configuration or scratch file unavailable")
        return main(ctx)

    client, run = ctx.client, ctx.run
    try:
        ctx.client = _MarketObserver(client, capture)
        ctx.run = _RunObserver(run, ctx.client, capture)
        ctx._practice_capture = capture
        result = main(ctx)
        if capture.driver is not None:
            if capture.session_revision is None:
                capture.block("missing_session_decision")
        elif not capture.evaluated:
            capture.safely(capture.evaluation, ctx.occurrence or {})
        if result not in (None, 0):
            capture.block("strategy_did_not_finish_cleanly")
        return result
    except BaseException:
        capture.block("strategy_interrupted")
        raise
    finally:
        ctx.client, ctx.run = client, run
        ctx._practice_capture = None
        try:
            capture.recorder.__exit__(None)
        except OSError:
            logger.warning("Paper practice capture could not finalize its scratch recording")
