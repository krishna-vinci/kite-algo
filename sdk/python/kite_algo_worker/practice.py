"""Offline hosted strategy practice and replay on explicit observations.

Only local fixtures and the hosted entry point are used. Run trusted strategy
source in this process. This harness is neither a sandbox nor broker evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from .hosted import ChildContext, load_strategy_main


IST = timezone(timedelta(hours=5, minutes=30))
_FAULTS = ("worker", "network", "reject")
_ACCEPTED = {"accepted", "approved", "queued", "dispatching", "executed"}
_NO_EXECUTION = {"rejected", "refused", "cancelled", "expired", "no_op"}


class CoverageError(ValueError):
    """An observation or operation needed to simulate the strategy is unsupported."""


class _Interrupted(BaseException):
    """End the scenario even if the trusted strategy catches SDK exceptions."""


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _proposal_digest(proposal, *, full=False):
    kind = proposal.get("target_kind")
    payload = proposal["payload"]
    coordinate = ("exchange", "tradingsymbol", "instrument_token", "reference_price")
    fields = {
        "single_instrument": (*coordinate, "product", "target_quantity"),
        "target_weights": ("product", "universe_revision_id", "target_weights", "reference_prices"),
        "option_structure": ("underlying", "expiry", "product", "phase", "structure_units"),
    }.get(kind)
    if fields is None:
        raise CoverageError("unsupported recorded proposal kind")
    target = payload if full else {key: payload[key] for key in fields if key in payload}
    if kind == "option_structure" and not full:
        target["legs"] = [{key: leg[key] for key in (*coordinate, "side", "ratio") if key in leg}
                          for leg in payload["legs"]]

    def normalize(value):
        if type(value) in (int, float):
            return {"number": str(Decimal(str(value)).normalize())}
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [normalize(item) for item in value]
        return value

    body = {"target_kind": kind, "target": target}
    if full:
        identity = {"strategy_id", "account_scope", "strategy_run_id", "evaluation_id", "job_id", "payload", "target_kind"}
        body["proposal_fields"] = {key: value for key, value in proposal.items() if key not in identity}
    return _digest(_json(normalize(body)))


def _time(value):
    if not isinstance(value, str):
        raise CoverageError("observation requires an ISO timestamp with offset")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise CoverageError("observation requires an ISO timestamp with offset") from None
    if parsed.utcoffset() is None:
        raise CoverageError("observation requires an ISO timestamp with offset")
    return parsed


def _number(value, *, positive=False):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise CoverageError("missing or invalid numeric observation") from None
    if not result.is_finite() or result < 0 or (positive and result == 0):
        raise CoverageError("missing or invalid numeric observation")
    return result


def _integer(value, *, minimum=0):
    if type(value) is not int or value < minimum:
        raise CoverageError("invalid integer data")
    return value


def _money(value):
    return str(value.quantize(Decimal("0.000001")))


class Recorder:
    """Append checksum-chained NDJSON until a byte budget is reached.

    A reserved footer records overflow or interruption. Incomplete tapes are
    never replayed as if they provided complete coverage.
    """

    def __init__(self, path, header, *, max_bytes):
        self.path = Path(path)
        self.header = header
        self.max_bytes = _integer(max_bytes, minimum=1)
        self.digest = ""
        self.used = 0
        self.coverage = "complete"
        self._stream = None

    def _line(self, row):
        digest = _digest(self.digest.encode() + _json(row))
        return digest, _json({"sha256": digest, "data": row}) + b"\n"

    def _write(self, digest, line):
        self._stream.write(line)
        self.digest = digest
        self.used += len(line)

    def __enter__(self):
        digest, line = self._line({"kind": "header", "format": 1, "metadata": self.header})
        if len(line) + 256 > self.max_bytes:
            raise CoverageError("recording budget cannot fit the header and footer")
        self._stream = open(self.path, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
        try:
            self._write(digest, line)
        except OSError:
            self._stream.close()
            raise
        return self

    def record(self, frame):
        return self._append({"kind": "frame", "frame": frame})

    def record_result(self, report):
        """Capture the offline evaluation and execution outcome alongside inputs."""
        return self._append({"kind": "result", "report": report})

    def _append(self, row):
        if self._stream is None or self._stream.closed:
            raise ValueError("recorder is not open")
        if self.coverage != "complete":
            return False
        digest, line = self._line(row)
        if self.used + len(line) + 256 > self.max_bytes:
            self.coverage = "overflow"
            return False
        self._write(digest, line)
        return True

    def __exit__(self, exc_type, *_):
        try:
            if exc_type is not None:
                self.coverage = "interrupted"
            self._write(*self._line({"kind": "end", "coverage": self.coverage}))
        finally:
            self._stream.close()


def read_recording(path, *, max_bytes=16 * 1024 * 1024):
    max_bytes = _integer(max_bytes, minimum=1)
    with Path(path).open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes or not data.endswith(b"\n"):
        raise CoverageError("recording exceeds read budget or is incomplete")
    previous = ""
    rows = []
    try:
        for line in data.splitlines():
            entry = json.loads(line)
            row = entry["data"]
            previous = _digest(previous.encode() + _json(row))
            if entry["sha256"] != previous:
                raise CoverageError("recording checksum mismatch")
            rows.append(row)
        header, *frames, end = rows
        if header["kind"] != "header" or header["format"] != 1:
            raise CoverageError("unsupported recording format")
        if end != {"kind": "end", "coverage": "complete"}:
            raise CoverageError("recording coverage is incomplete")
        metadata = dict(header["metadata"])
        if frames and frames[-1]["kind"] == "result":
            expected = dict(frames.pop()["report"])
            expected_sha256 = expected.pop("sha256")
            if _digest(_json(expected)) != expected_sha256:
                raise CoverageError("recorded practice result checksum mismatch")
            metadata["expected_report_sha256"] = expected_sha256
        if any(row["kind"] != "frame" for row in frames):
            raise CoverageError("unexpected row in recording")
        return metadata, [row["frame"] for row in frames]
    except CoverageError:
        raise
    except (ValueError, KeyError, TypeError):
        raise CoverageError("malformed recording") from None


@dataclass(frozen=True)
class Contract:
    contract_id: str
    exchange: str
    tradingsymbol: str
    instrument_token: int
    product: str
    lot_size: int
    catalog_at: str
    valid_from: str
    valid_through: str
    expiry: str | None = None
    strike: str | None = None
    instrument_type: str = "EQ"
    underlying: str | None = None
    sell_authorized: bool | None = None
    sell_from: str | None = None

    @property
    def coordinate(self):
        return f"{self.exchange}:{self.tradingsymbol}"

    def available(self, at):
        return _time(self.catalog_at) <= at and _time(self.valid_from) <= at <= _time(self.valid_through)


@dataclass
class _Order:
    contract: Contract
    direction: int
    remaining: int
    eligible_at: datetime
    benchmark: Decimal
    limit: Decimal | None


class _Simulation:
    def __init__(self, header, scratch, *, fault=None, at=1):
        self.header = header
        self.scratch = scratch
        self.contracts = {}
        for raw in header["contracts"]:
            contract = Contract(**raw)
            _integer(contract.instrument_token, minimum=1)
            _integer(contract.lot_size, minimum=1)
            if contract.contract_id in self.contracts or _time(contract.valid_from) > _time(contract.valid_through):
                raise CoverageError("duplicate or invalid dated contract")
            if (contract.instrument_type, contract.product) not in {
                ("EQ", "CNC"), ("EQ", "MIS"), ("CE", "NRML"), ("PE", "NRML"), ("INDEX", "DATA"),
            }:
                raise CoverageError("contract product is unsupported by this simulator")
            if contract.product == "NRML" and not (contract.expiry and contract.underlying and _number(contract.strike, positive=True)):
                raise CoverageError("option contract requires expiry, underlying and strike")
            if contract.product == "NRML":
                try:
                    expiry = date.fromisoformat(contract.expiry)
                except (TypeError, ValueError):
                    raise CoverageError("invalid option expiry") from None
                if _time(contract.valid_through).astimezone(IST).date() > expiry:
                    raise CoverageError("option contract validity extends past expiry")
            self.contracts[contract.contract_id] = contract
        self.cash = _number(header["starting_cash"])
        self.fee_bps = _number(header["fee_bps"])
        self.slippage_bps = _number(header["slippage_bps"])
        if self.fee_bps > 10000 or self.slippage_bps >= 10000:
            raise CoverageError("fee or slippage basis points outside simulator bounds")
        self.max_age = timedelta(seconds=_integer(header.get("quote_max_age_s", 60), minimum=1))
        self.rng = random.Random(_integer(header.get("seed", 0)))
        self.positions = dict.fromkeys(self.contracts, 0)
        self.quotes = {}
        self.bars = {}
        self.journal = []
        self.paper_observations = []
        self.evaluations = []
        self.evaluation_ids = set()
        self.request_keys = set()
        self.investment_periods = set()
        self.blockers = []
        self.orders = []
        self.structures = {}
        self.config = SimpleNamespace(hosted_occurrence=None)
        self.run_id = "offline-practice"
        self.now = None
        self.current = None
        self.staged = None
        self.request_id = None
        self.fault = fault
        self.fault_at = at
        self.interruption = None
        self.awaiting_outcome = False

    def interrupt(self, *faults):
        if self.fault not in faults or self.fault_at != len(self.evaluations):
            return
        outcome = {"reject": "rejected", "worker": "worker_interrupted", "network": "acceptance_unknown"}[self.fault]
        self.interruption = {"fault": self.fault, "evaluation_id": self.current["evaluation_id"],
                             "at": self.now.isoformat(), "outcome": outcome}
        self.current["outcome"] = outcome
        raise _Interrupted(f"simulated {self.fault} fault: {outcome}")

    def _contract(self, identity, at=None):
        if type(identity) not in (str, int):
            raise CoverageError("contract lookup requires an exchange symbol or integer token")
        at = at or self.now
        matches = [contract for contract in self.contracts.values() if contract.available(at)
                   and identity in (contract.coordinate, contract.instrument_token)]
        if len(matches) != 1:
            raise CoverageError(f"missing or ambiguous dated contract {identity}")
        return matches[0]

    def _quote(self, contract):
        row = self.quotes.get(contract.contract_id)
        if row is None or self.now - _time(row["observed_at"]) > self.max_age:
            raise CoverageError(f"missing or stale quote for {contract.coordinate}")
        return row

    # The hosted ChildContext calls these local adapters in place of SDK IO.
    def get_quotes(self, instruments, mode="quote"):
        if mode not in ("quote", "ltp"):
            raise CoverageError("quote mode is not recorded")
        return {"quotes": [deepcopy(self._quote(self._contract(identity))) for identity in instruments], "missing": []}

    def get_candles(self, instrument, *, interval, lookback):
        contract = self._contract(instrument)
        rows = self.bars.get((contract.contract_id, interval), [])
        lookback = _integer(lookback, minimum=1)
        if len(rows) < lookback:
            raise CoverageError(f"missing {interval} closed bars for {contract.coordinate}")
        return {"candles": [dict(row) for row in rows[-lookback:]]}

    def resolve_ticker(self, identity):
        contract = self._contract(identity)
        return {**vars(contract), "symbol": contract.coordinate}

    def attribution(self):
        return {"attributed": True, "strategy_id": "offline-practice", "account_id": "offline:practice",
                "account_scope": "offline:practice"}

    def owned_work(self):
        return {"coverage": "known", "pending": bool(self.orders), "positions": [
            {**vars(self.contracts[contract_id]), "net_quantity": quantity}
            for contract_id, quantity in self.positions.items() if quantity
        ]}

    def progress(self, note=None):
        return {"status": "offline"}

    def log_decision_event(self, **payload):
        self.current["notes"].append(json.loads(_json(payload)))
        return {"status": "recorded"}

    def _leg(self, row, product):
        contract = self._contract(f"{row['exchange']}:{row['tradingsymbol']}")
        if contract.instrument_token != _integer(row["instrument_token"], minimum=1) or contract.product != product:
            raise CoverageError("proposal does not match the recorded contract")
        return contract

    def _targets(self, proposal):
        payload = proposal["payload"]
        kind = proposal["target_kind"]
        if kind == "single_instrument":
            contract = self._leg(payload, payload["product"])
            if contract.product not in {"CNC", "MIS"}:
                raise CoverageError("single instrument targets require CNC or MIS")
            return {contract.contract_id: _integer(payload["target_quantity"])}, None
        if kind == "target_weights":
            universe = self.header.get("universe") or {}
            weights = payload["target_weights"]
            if (payload["universe_revision_id"] != universe.get("revision")
                    or _time(universe.get("published_at")) > self.now or set(weights) != set(universe.get("members", {}))):
                raise CoverageError("target weight universe must match the full observed snapshot")
            values = {symbol: _number(weight) for symbol, weight in weights.items()}
            capital = _number(universe["capital"], positive=True)
            if sum(values.values()) > 1:
                raise CoverageError("target weights exceed the recorded capital")
            targets = {}
            for symbol, weight in values.items():
                contract = self._contract(universe["members"][symbol])
                if contract.product != "CNC":
                    raise CoverageError("portfolio weights require CNC contracts")
                price = _number(self._quote(contract)["last_price"], positive=True)
                targets[contract.contract_id] = int(capital * weight / price / contract.lot_size) * contract.lot_size
            return targets, None
        if kind != "option_structure":
            raise CoverageError("target kind is unsupported in offline practice")

        units = _integer(payload["structure_units"])
        structure_id = payload["structure_id"]
        if not isinstance(structure_id, str) or not structure_id:
            raise CoverageError("option structure requires a stable identity")
        legs = {}
        for leg in payload["legs"]:
            contract = self._leg(leg, payload["product"])
            if (contract.product != "NRML" or contract.expiry != payload["expiry"]
                    or contract.underlying != payload["underlying"] or leg["side"] not in ("BUY", "SELL")
                    or contract.contract_id in legs):
                raise CoverageError("option leg identity is ambiguous or unavailable")
            direction = 1 if leg["side"] == "BUY" else -1
            legs[contract.contract_id] = direction * _integer(leg["ratio"], minimum=1) * contract.lot_size
        longs = [key for key, size in legs.items() if size > 0]
        shorts = [key for key, size in legs.items() if size < 0]
        if len(longs) != 1 or len(shorts) != 1 or legs[longs[0]] != -legs[shorts[0]]:
            raise CoverageError("option simulation requires a one-to-one hedged spread")
        long, short = self.contracts[longs[0]], self.contracts[shorts[0]]
        if long.instrument_type != short.instrument_type or long.strike == short.strike:
            raise CoverageError("option simulation requires two distinct strikes of one option type")
        frozen = self.structures.get(structure_id)
        if frozen is not None and frozen != legs:
            raise CoverageError("adjustment must preserve the frozen leg identities and ratios")
        if frozen is None and (any(self.positions.values()) or any(self.structures.values())):
            raise CoverageError("only one option structure is supported per tape")
        return {key: units * per_unit for key, per_unit in legs.items()}, (structure_id, legs)

    def submit_and_request_execution(self, proposal, *, idempotency_key):
        if self.current["proposal"] is not None or not isinstance(idempotency_key, str) or not idempotency_key:
            raise CoverageError("each evaluation supports one proposal with an idempotency key")
        if proposal.get("evaluation_id") != self.current["evaluation_id"]:
            raise CoverageError("proposal does not match the recorded evaluation")
        if idempotency_key in self.request_keys:
            raise CoverageError("execution idempotency key was already used by another evaluation")
        self.request_keys.add(idempotency_key)
        self.current["proposal"] = json.loads(_json(proposal))
        if self.evaluation_ids:
            self.interrupt("reject", "network")
        if self.header.get("signal_only") is True:
            self.current["outcome"] = "signal_only"
            return {"status": "signal_only"}
        payload = proposal["payload"]
        if payload.get("protection_policy") or payload.get("max_loss"):
            raise CoverageError("protection rules are only supported in signal replay")
        requested_types = [payload, *payload.get("legs", [])]
        if any(row.get("order_type", "MARKET") != "MARKET" or "limit_price" in row or "trigger_price" in row
               for row in requested_types):
            raise CoverageError("explicit order instructions are only supported in signal replay")
        period = payload.get("investment_period")
        if period is not None and (not isinstance(period, str) or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", period)
                                   or period > self.now.astimezone(IST).strftime("%Y-%m") or payload.get("product") != "CNC"):
            raise CoverageError("invalid recorded contribution period")
        if period in self.investment_periods:
            self.current["outcome"] = "refused"
            self.current["reason"] = "contribution_period_already_planned"
            return {"status": "refused", "refusal": "contribution_period_already_planned"}
        if self.orders:
            self.current["outcome"] = "refused_pending"
            return {"status": "refused", "refusal": "pending_simulated_execution"}

        targets, structure = self._targets(proposal)
        if period is not None:
            self.investment_periods.add(period)
        if structure is not None:
            risk_buffer = _number(self.header.get("option_margin_per_unit"), positive=True)
            intended_units = _integer(proposal["payload"]["structure_units"])
            current_units = max((abs(self.positions[key]) // abs(ratio) for key, ratio in structure[1].items()), default=0)
            if intended_units > current_units and self.cash < risk_buffer * intended_units:
                self.current["outcome"] = "rejected"
                self.current["reason"] = "insufficient_recorded_margin_buffer"
                return {"status": "rejected", "refusal": "insufficient_recorded_margin_buffer"}
        changes = {key: target - self.positions[key] for key, target in targets.items() if target != self.positions[key]}
        self.current["targets"] = targets
        outcome = self.header.get("outcomes", {}).get(self.current["evaluation_id"], {})
        if outcome.get("reject") is True:
            self.current["outcome"] = "rejected"
            self.current["reason"] = "seeded_outcome"
            return {"status": "rejected", "refusal": "seeded_outcome"}
        jitter_ms = _integer(self.header.get("latency_jitter_ms", 0))
        latency_ms = _integer(outcome.get("latency_ms", 0)) + self.rng.randint(0, jitter_ms)
        orders = []
        # Cash sales and short buybacks release first, then hedge buys, then shorts.
        def release_order(item):
            key, delta = item
            return (not (delta < 0 < self.positions[key] or delta > 0 > self.positions[key]),
                    delta < 0, key)

        for key, delta in sorted(changes.items(), key=release_order):
            contract = self.contracts[key]
            if delta % contract.lot_size:
                raise CoverageError("target conflicts with the recorded lot size")
            if delta < 0 and contract.product == "CNC":
                if contract.sell_authorized is None or contract.sell_from is None:
                    raise CoverageError("CNC reduction lacks recorded delivery authorization or availability")
                if contract.sell_authorized is not True or self.now < _time(contract.sell_from):
                    self.current["outcome"] = "rejected"
                    self.current["reason"] = "recorded_delivery_restriction"
                    return {"status": "rejected", "refusal": "recorded_delivery_restriction"}
            benchmark = _number(self._quote(contract)["last_price"], positive=True)
            limit = outcome.get("limit_prices", {}).get(key)
            orders.append(_Order(contract, 1 if delta > 0 else -1, abs(delta),
                                 self.now + timedelta(milliseconds=latency_ms), benchmark,
                                 _number(limit, positive=True) if limit is not None else None))
        self.current["outcome"] = "scheduled" if orders else "no_op"
        self.staged = (orders, structure)
        return {"status": self.current["outcome"], "execution_request": {"request_id": self.current["evaluation_id"]}}

    def _fill(self, contract, quote, observed):
        if not self.orders:
            return
        order = self.orders[0]
        if order.contract != contract or observed <= order.eligible_at:
            return
        book_price = _number(quote["ask"] if order.direction > 0 else quote["bid"], positive=True)
        liquidity = quote["ask_size"] if order.direction > 0 else quote["bid_size"]
        size = min(order.remaining, liquidity // contract.lot_size * contract.lot_size)
        price = book_price * (1 + order.direction * self.slippage_bps / 10000)
        if not size or (order.limit is not None and order.direction * (price - order.limit) > 0):
            return
        fee = price * size * self.fee_bps / 10000
        cash = self.cash - order.direction * price * size - fee
        if cash < 0:
            self.journal.append({"event": "rejected", "evaluation_id": self.request_id,
                                 "contract_id": contract.contract_id, "reason": "insufficient_simulated_cash",
                                 "at": self.now.isoformat()})
            self.orders = []
            if any(self.positions.values()):
                raise CoverageError("execution stopped with remaining simulated exposure")
            return
        self.cash = cash
        self.positions[contract.contract_id] += order.direction * size
        order.remaining -= size
        self.journal.append({"event": "partial_fill" if order.remaining else "fill", "evaluation_id": self.request_id,
                             "contract_id": contract.contract_id, "side": "BUY" if order.direction > 0 else "SELL",
                             "quantity": size, "price": _money(price), "fee": _money(fee),
                             "decision_price": _money(order.benchmark),
                             "slippage": _money(order.direction * (price - order.benchmark) * size),
                             "observed_at": observed.isoformat(), "available_at": self.now.isoformat()})
        if not order.remaining:
            self.orders.pop(0)
            if self.orders:
                self.orders[0].eligible_at = max(self.orders[0].eligible_at, self.now)

    def apply(self, frame, main):
        now = _time(frame["available_at"])
        if self.now is not None and now < self.now:
            raise CoverageError("recording is out of arrival order")
        self.now = now
        kind = frame["type"]
        if kind == "gap":
            raise CoverageError("recorded market data gap")
        if kind == "evaluate":
            self._evaluate(frame, main)
            return
        if kind == "paper_outcome":
            if (not self.awaiting_outcome or not self.current
                    or frame.get("evaluation_id") != self.current["evaluation_id"]):
                raise CoverageError("unbound paper outcome observation")
            proposal = self.current.get("proposal")
            if (proposal is None or _proposal_digest(proposal, full=self.header.get("full_proposal_fingerprint") is True)
                    != frame.get("proposal_sha256")):
                raise CoverageError("replay proposal differs from observed paper proposal")
            self.paper_observations.append({"evaluation_id": frame["evaluation_id"], "available_at": now.isoformat(),
                                            "state": frame["state"], "proposal_sha256": frame["proposal_sha256"]})
            self.awaiting_outcome = False
            if frame["state"] in _ACCEPTED:
                self._schedule()
            else:
                self.current["outcome"] = frame["state"]
                if frame["state"] not in _NO_EXECUTION:
                    raise CoverageError("paper execution acceptance unavailable")
            return
        contract = self.contracts.get(frame["contract_id"])
        if (contract is None or not contract.available(now)
                or self._contract(contract.instrument_token) != contract or self._contract(contract.coordinate) != contract):
            raise CoverageError("observation has missing or ambiguous dated contract identity")
        observed = _time(frame["observed_at"])
        if observed > now or not contract.available(observed):
            raise CoverageError("future or out-of-contract observation")
        if kind == "bar":
            interval = frame["interval"]
            minutes = {"minute": 1, "3minute": 3, "5minute": 5, "10minute": 10, "15minute": 15, "30minute": 30, "60minute": 60}
            start_at = _time(frame["ts"])
            if interval == "day":
                close_at = _time(frame["session_close"])
            elif interval in minutes:
                close_at = start_at + timedelta(minutes=minutes[interval])
            else:
                raise CoverageError("bar resolution is unsupported")
            if frame.get("is_complete") is not True or not start_at < close_at <= observed:
                raise CoverageError("unfinished or invalid bar")
            key = (contract.contract_id, interval)
            rows = self.bars.setdefault(key, [])
            if rows and _time(rows[-1]["observed_at"]) >= observed:
                raise CoverageError("bars are duplicated or out of order")
            row = dict(frame)
            for field in ("open", "high", "low", "close", "volume"):
                row[field] = float(_number(frame[field], positive=field != "volume"))
            if row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"]):
                raise CoverageError("bar has inconsistent OHLC values")
            rows.append(row)
            return
        if kind != "quote":
            raise CoverageError("unsupported observation type")
        previous = self.quotes.get(contract.contract_id)
        if previous is not None and _time(previous["observed_at"]) >= observed:
            raise CoverageError("quotes are duplicated or out of order")
        executable = all(field in frame for field in ("bid", "ask", "bid_size", "ask_size"))
        if executable:
            bid = _number(frame["bid"], positive=True)
            ask = _number(frame["ask"], positive=True)
            if bid > ask:
                raise CoverageError("crossed quotation")
        elif self.header.get("signal_only") is not True:
            raise CoverageError("missing executable depth")
        row = {**frame, "last_price": float(_number(frame["last_price"], positive=True)),
               "exchange": contract.exchange, "tradingsymbol": contract.tradingsymbol,
               "instrument_token": contract.instrument_token, "symbol": contract.coordinate}
        if executable:
            row.update(ask_size=_integer(frame["ask_size"]), bid_size=_integer(frame["bid_size"]))
        self.quotes[contract.contract_id] = row
        if executable and now - observed <= self.max_age:
            self._fill(contract, row, observed)

    def _schedule(self):
        if self.staged:
            self.orders, structure = self.staged
            self.request_id = self.current["evaluation_id"]
            if structure is not None:
                self.structures[structure[0]] = structure[1]

    def _evaluate(self, frame, main):
        key = frame["evaluation_id"]
        if not isinstance(key, str) or not key.strip() or key in self.evaluation_ids:
            raise CoverageError("duplicate or invalid evaluation identity")
        self.evaluation_ids.add(key)
        self.config.hosted_occurrence = {**frame, "at": self.now.isoformat()}
        self.current = {"evaluation_id": key, "at": self.now.isoformat(), "proposal": None, "notes": [], "outcome": "no_op"}
        self.evaluations.append(self.current)
        self.staged = None
        ctx = ChildContext(params=json.loads(_json(self.header.get("params", {}))), client=self, run=self,
                           scratch=self.scratch, template_id="offline-practice", execution_mode="paper", run_id=self.run_id)
        try:
            self.interrupt("worker")
            code = main(ctx)
            if code not in (None, 0):
                raise CoverageError("strategy returned a failure status")
            self.awaiting_outcome = self.header.get("environment") == "paper" and self.current["proposal"] is not None
            if not self.awaiting_outcome:
                self._schedule()
        except CoverageError as exc:
            self.blockers.append(f"{key}: {exc}")
            self.current["outcome"] = "blocked"

    def report(self, source_sha256):
        if self.awaiting_outcome:
            self.current["outcome"] = "blocked"
            if not self.blockers:
                self.blockers.append("missing recorded paper response")
        for evaluation in self.evaluations:
            evaluation.pop("sha256", None)
            evaluation["sha256"] = _digest(_json(evaluation))
        if not self.evaluations:
            self.blockers.append("recording contains no evaluated observations")
        if self.orders:
            self.blockers.append("recording ended with pending simulated orders")
        report = {"source_sha256": source_sha256, "coverage": "incomplete" if self.blockers else "complete",
                  "recording_source": self.header.get("source", "unspecified"), "blockers": self.blockers,
                  "evaluations": self.evaluations, "journal": self.journal,
                  "positions": self.owned_work()["positions"],
                  "pending": [{"contract_id": order.contract.contract_id, "quantity": order.remaining,
                               "side": "BUY" if order.direction > 0 else "SELL"} for order in self.orders]}
        if self.header.get("signal_only") is True:
            report["mode"] = "signal_only"
        else:
            report["mode"] = "simulated_execution"
            report["cash"] = _money(self.cash)
        if self.paper_observations:
            report["paper_observations"] = self.paper_observations
        if self.interruption:
            report["interruption"] = self.interruption
        report["sha256"] = _digest(_json(report))
        return report


def run_practice(source, header, frames):
    """Run a hosted entry point against an in-process, offline market adapter."""
    source_bytes = Path(source).read_bytes()
    source_sha256 = _digest(source_bytes)
    if not isinstance(header, dict) or source_sha256 != header.get("source_sha256"):
        raise CoverageError("strategy source does not match the recording")
    return _play(source_bytes, header, frames)


def _play(source_bytes, header, frames, *, fault=None, at=1):
    try:
        with TemporaryDirectory(prefix="kite-practice-") as directory:
            scratch = Path(directory) / "scratch"
            scratch.mkdir()
            snapshot = Path(directory) / "strategy.py"
            snapshot.write_bytes(source_bytes)
            simulation = _Simulation(header, scratch, fault=fault, at=at)
            main = load_strategy_main(str(snapshot))
            frames = iter(frames)
            for frame in frames:
                try:
                    if not isinstance(frame, dict):
                        raise CoverageError("invalid practice frame")
                    if simulation.awaiting_outcome and frame.get("type") != "paper_outcome":
                        raise CoverageError("missing recorded paper response")
                    if frame.get("type") == "restart":
                        now = _time(frame["available_at"])
                        if simulation.now is not None and now < simulation.now:
                            raise CoverageError("restart is out of arrival order")
                        main = load_strategy_main(str(snapshot))
                        simulation.now = now
                        simulation.journal.append({"event": "strategy_reloaded", "at": now.isoformat()})
                        continue
                    if frame.get("type") == "session_start":
                        from .practice_session_replay import replay_session

                        replay_session(simulation, main, frame, frames)
                        break
                    simulation.apply(frame, main)
                    if simulation.blockers:
                        break
                except (CoverageError, _Interrupted) as exc:
                    simulation.blockers.append(str(exc))
                    break
            return simulation.report(_digest(source_bytes))
    except (KeyError, TypeError) as exc:
        raise CoverageError(f"missing or invalid practice input: {exc}") from None


def run_replay(source, recording, *, max_bytes=16 * 1024 * 1024):
    """Validate an on-disk recording and replay it with the same local adapter."""
    header, frames = read_recording(recording, max_bytes=max_bytes)
    return _verified_replay(source, header, frames)


def _verified_replay(source, header, frames):
    report = run_practice(source, header, frames)
    expected = header.get("expected_report_sha256")
    if expected is not None and report["sha256"] != expected:
        raise CoverageError("replay differs from the recorded practice result")
    return report


def _first_divergence(baseline, trial):
    def timestamp(row):
        return row.get("available_at") or row["at"]

    changes = []
    interruption = trial.get("interruption", {})
    for section in ("evaluations", "journal", "paper_observations"):
        for old, new in zip_longest(baseline.get(section, []), trial.get(section, [])):
            if old == new:
                continue
            first = min((row for row in (old, new) if row), key=lambda row: _time(timestamp(row)))
            at = timestamp(first)
            # A session request may arrive after the original decision and intervening fills.
            if (section == "evaluations" and old and new and interruption.get("fault") in {"network", "reject"}
                    and old["evaluation_id"] == new["evaluation_id"] == interruption["evaluation_id"]
                    and old["proposal"] == new["proposal"] and old["notes"] == new["notes"]):
                at = interruption["at"]
            changes.append({"section": section, "at": at, "evaluation_id": first.get("evaluation_id"),
                            "baseline": old, "candidate": new})
            break
    if changes:
        # A quote can fill an earlier order at the same timestamp as the
        # next evaluation. Break ties by the order of their decisions.
        order = {row["evaluation_id"]: i for i, row in enumerate(baseline["evaluations"])}
        return min(changes, key=lambda row: (_time(row["at"]), order.get(row["evaluation_id"], len(order))))
    if trial["blockers"]:
        return {"section": "coverage", "reason": trial["blockers"][0]}
    return None


def compare_replay(source, recording, *, candidate=None, fault=None, at=1, slippage_bps=None,
                   max_bytes=16 * 1024 * 1024):
    """Check the original first, then run a trusted variant against the same virtual clock.

    A worker interruption precedes evaluation N (one-based). A network loss
    or rejection stops at its request. No acceptance, recovery or later fills
    are inferred. Synthetic tapes can price changed targets from recorded depth.
    Bound paper replies and state fingerprints cannot transfer to changed decisions.
    """
    if fault is not None and fault not in _FAULTS:
        raise CoverageError("unknown replay fault")
    _integer(at, minimum=1)
    if not fault and at != 1:
        raise CoverageError("an evaluation number requires a fault")
    header, frames = read_recording(recording, max_bytes=max_bytes)
    if header.get("full_proposal_fingerprint") is not True and any(
            isinstance(f, dict) and f.get("type") == "paper_outcome" for f in frames):
        raise CoverageError("paper comparison requires full proposal fingerprints")
    if slippage_bps is not None:
        if header.get("signal_only") or _number(slippage_bps) >= 10000:
            raise CoverageError("slippage requires execution replay and less than 10000 bps")
    baseline = _verified_replay(source, deepcopy(header), deepcopy(frames))
    if baseline["coverage"] != "complete":
        raise CoverageError("incomplete baseline: " + baseline["blockers"][0])
    source_bytes = Path(source if candidate is None else candidate).read_bytes()
    if candidate is None and _digest(source_bytes) != header["source_sha256"]:
        raise CoverageError("strategy source changed during comparison")
    settings = dict(header)
    if slippage_bps is not None:
        settings["slippage_bps"] = str(slippage_bps)
    observations_sha256 = _digest(_json([header, frames]))
    trial = _play(source_bytes, settings, frames, fault=fault, at=at)
    if fault and not trial.get("interruption") and not trial["blockers"]:
        raise CoverageError("fault target was not reached")
    result = {"coverage": trial["coverage"], "observations_sha256": observations_sha256,
              "baseline": baseline, "candidate": trial, "first_divergence": _first_divergence(baseline, trial),
              "scenario": {"slippage_bps": settings["slippage_bps"], "fault": fault, "at": at if fault else None}}
    result["sha256"] = _digest(_json(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--compare", type=Path, metavar="CANDIDATE", help="compare trusted source on the same tape")
    parser.add_argument("--fault", choices=_FAULTS, help="interrupt a comparison at the selected evaluation")
    parser.add_argument("--at", type=int, default=1, help="one-based fault evaluation (default 1)")
    parser.add_argument("--slippage-bps", help="override simulated slippage in the comparison only")
    args = parser.parse_args()
    try:
        if args.compare or args.fault or args.slippage_bps is not None or args.at != 1:
            report = compare_replay(args.source, args.recording, candidate=args.compare, fault=args.fault,
                                    at=args.at, slippage_bps=args.slippage_bps)
        else:
            report = run_replay(args.source, args.recording)
    except (CoverageError, OSError) as exc:
        parser.exit(1, f"replay blocked: {exc}\n")
    print(json.dumps(report, indent=2))
    return int(report["coverage"] != "complete")


if __name__ == "__main__":
    # Session replay imports CoverageError from the package module.
    from .practice import main as cli
    raise SystemExit(cli())
