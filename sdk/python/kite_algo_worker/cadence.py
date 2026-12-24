"""Versioned strategy triggers. The backend owns sessions, claims and proposals."""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from types import MappingProxyType
from typing import Any, Mapping

from .exceptions import KiteAlgoWorkerError

IST = timezone(timedelta(hours=5, minutes=30))
PERIODIC = {"daily", "weekly", "monthly"}
EVENTS = {"price", "indicator", "screener", "fill", "position"}
KINDS = PERIODIC | {"received_tick", "sampled_tick", "seconds", "minutes", "session", "event"}


def instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(timezone.utc)


def _bounded(value, low, high):
    return type(value) is int and low <= value <= high


@dataclass(frozen=True)
class Trigger:
    schema_version: int
    kind: str
    exchange: str
    instruments: tuple = ()
    timezone: str = "Asia/Kolkata"
    every: int = 1
    source: str = "clock"
    event_kind: str = ""
    open_offset_seconds: int = 0
    close_buffer_seconds: int = 0
    freshness_ms: int = 5000
    backlog: int = 1024
    missed: str = "skip"
    holiday: str = "skip"
    catch_up_seconds: int = 0

    def __post_init__(self):
        if not _bounded(self.schema_version, 1, 1) or self.kind not in KINDS:
            raise ValueError("unsupported cadence")
        if self.timezone != "Asia/Kolkata" or self.exchange not in {"NSE", "BSE", "NFO", "BFO", "MCX"}:
            raise ValueError("unsupported exchange clock")
        if not _bounded(self.every, 1, 86400) or not _bounded(self.freshness_ms, 1, 60000) or not _bounded(self.backlog, 1, 4096):
            raise ValueError("invalid interval, freshness or backlog")
        if not all(_bounded(v, 0, 86399) for v in (self.open_offset_seconds, self.close_buffer_seconds)):
            raise ValueError("invalid session offsets")
        if self.missed not in {"skip", "latest"} or self.holiday not in {"skip", "previous", "next"}:
            raise ValueError("invalid missed-slot or holiday policy")
        if self.kind not in PERIODIC and self.holiday != "skip":
            raise ValueError("only a calendar trigger can shift holidays")
        if not _bounded(self.catch_up_seconds, 0, 86399) or (
            self.catch_up_seconds and self.kind not in {"weekly", "monthly"}
        ):
            raise ValueError("an investment catch-up window requires a weekly or monthly trigger")
        if (self.kind == "event" and self.event_kind not in EVENTS) or (self.kind != "event" and self.event_kind):
            raise ValueError("one event kind required for event triggers only")
        if self.source not in {"clock", "latest_quote", "closed_bar"}:
            raise ValueError("invalid data source")
        if self.catch_up_seconds and self.source == "closed_bar":
            raise ValueError("investment catch-up requires a clock or a fresh quote")
        if self.kind in {"seconds", "minutes"} and self.source == "clock":
            raise ValueError("choose closed_bar or latest_quote for intervals")
        if not isinstance(self.instruments, (list, tuple)) or len(self.instruments) > 500:
            raise ValueError("invalid instruments")
        for item in self.instruments:
            if not (_bounded(item, 1, 4294967295) or isinstance(item, str) and ":" in item and item.strip() == item):
                raise ValueError("use instrument tokens or exchange-qualified symbols")
        object.__setattr__(self, "instruments", tuple(self.instruments))
        if (self.kind.endswith("_tick") or self.source != "clock") and not self.instruments:
            raise ValueError("instrument subscription required")

    @property
    def step_seconds(self):
        if self.kind in {"seconds", "sampled_tick", "session"}:
            return self.every
        if self.kind == "minutes":
            return self.every * 60
        return None


@dataclass(frozen=True)
class Lookback:
    symbol: str
    interval: str
    count: int
    completed_only: bool = True
    indicator: Mapping[str, Any] | None = None

    def __post_init__(self):
        if ":" not in self.symbol or not _bounded(self.count, 1, 500) or type(self.completed_only) is not bool:
            raise ValueError("invalid lookback")
        if self.interval not in {"minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute", "day"}:
            raise ValueError("unsupported candle interval")
        if self.indicator is not None and not self.indicator.get("name"):
            raise ValueError("indicator name required")

    def _slots(self, client, now, cache):
        """Expected starts, including the shortened last interval of a session."""
        from .exceptions import CalendarRangeUncoveredError

        today = now.astimezone(IST).date()
        daily = self.interval == "day"
        minutes = 1440 if daily else int(self.interval[:-6] or 1)
        source = ("MCX", "COM") if self.symbol.startswith("MCX:") else ("NSE", "CM")
        slots = {}

        def session(day, opened, closed):
            if closed <= opened:
                raise ValueError("invalid session")
            if daily:
                final = closed + timedelta(minutes=15) <= now
                if final:
                    slots[datetime.combine(day, datetime.min.time(), IST)] = final
                return
            step = timedelta(minutes=minutes)
            if now < opened:
                return
            count = math.ceil((closed - opened) / step)
            if now < closed:
                count = (now - opened) // step + int(not self.completed_only)
            for i in range(count - 1, max(-1, count - self.count - 1), -1):
                start = opened + i * step
                final = min(start + step, closed) <= now
                if final or not self.completed_only:
                    slots[start] = final

        def days(start, end):
            key = (source, start, end)
            if key not in cache:
                try:
                    calendar = client.get_market_calendar(start.isoformat(), end.isoformat(),
                                                          exchange=source[0], segment=source[1])
                except CalendarRangeUncoveredError:
                    # A requested lookback may fit even if an older part of
                    # this calendar page was never imported. Search recent
                    # dates first and never skip an uncovered needed date.
                    if start == end:
                        raise
                    middle = start + timedelta(days=(end - start).days // 2)
                    days(middle + timedelta(days=1), end)
                    if len(slots) < self.count:
                        days(start, middle)
                    return
                rows = calendar["sessions"]
                if (calendar["exchange"], calendar["segment"]) != source or len(rows) != (end - start).days + 1:
                    raise ValueError("calendar coverage")
                windows = []
                for offset, row in enumerate(rows):
                    day = start + timedelta(days=offset)
                    if row["verified"] is not True or row["session_date"] != day.isoformat():
                        raise ValueError("unverified date")
                    if row["session_type"] == "HOLIDAY":
                        continue
                    if row["session_type"] not in {"REGULAR", "SPECIAL"}:
                        raise ValueError("unknown session type")
                    windows.append((day, *(datetime.fromisoformat(f"{day}T{row[field]}").replace(tzinfo=IST)
                                           for field in ("opens_at", "closes_at"))))
                cache[key] = windows
            for window in reversed(cache[key]):
                session(*window)
                if len(slots) >= self.count:
                    break

        days(today, today)
        if len(slots) < self.count:
            sessions = self.count if daily else math.ceil(self.count * minutes / 375)
            earliest = today - timedelta(days=sessions * 2 + 7)
            end = today - timedelta(days=1)
            while end >= earliest and len(slots) < self.count:
                # Page toward the past. Small pages cover typical warmups
                # without pulling dates outside the imported calendar.
                start = max(earliest, end - timedelta(days=min(29, sessions - 1)))
                days(start, end)
                end = start - timedelta(days=1)
        return dict(sorted(slots.items())[-self.count:])

    def read(self, ctx, now, *, cache=None):
        """Check contiguous exchange slots and repair short reads only from stored candles."""
        from .exceptions import WorkerDataUnavailableError

        cache = {} if cache is None else cache
        result = {"symbol": self.symbol, "interval": self.interval, "required": self.count,
                  "available": 0, "ready": False, "reason": "missing_history"}
        if self.interval == "day":
            # The recent day endpoint can fall back to a broker quote. The
            # stored daily history endpoint verifies NSE/CM finality only.
            if not self.completed_only:
                return {**result, "reason": "forming_day_not_cached"}
            if self.symbol.startswith("MCX:"):
                return {**result, "reason": "daily_calendar_unsupported"}
        try:
            slots = self._slots(ctx.client, now, cache)
        except (WorkerDataUnavailableError, KeyError, TypeError, ValueError):
            return {**result, "reason": "calendar_unavailable"}
        if len(slots) != self.count:
            return {**result, "reason": "calendar_unavailable"}
        daily = self.interval == "day"
        points = {}

        def merge(history):
            if history.get("symbol") != self.symbol or history.get("interval") != self.interval:
                return "history_mismatch"
            if history.get("is_stale"):
                return
            for row in [*history["candles"], history.get("current")]:
                if not row:
                    continue
                stamp = instant(row["ts"])
                if daily:
                    stamp = datetime.combine(stamp.astimezone(IST).date(), datetime.min.time(), IST)
                if stamp not in slots or row.get("is_complete") is not slots[stamp]:
                    continue
                if not math.isfinite(float(row["close"])):
                    return "invalid_candle"
                bar = {key: row.get(key) for key in ("open", "high", "low", "close", "volume", "is_complete")}
                bar["timestamp"] = instant(stamp).isoformat()
                if stamp in points and points[stamp] != bar:
                    return "conflicting_candles"
                points[stamp] = bar

        try:
            recent = {}
            if not daily:
                recent = ctx.candles(self.symbol, interval=self.interval, lookback=self.count)
                error = merge(recent)
                if error:
                    return {**result, "reason": error}
            missing = [start for start, final in slots.items() if final and start not in points]
            if missing:
                start, end = missing[0], missing[-1] + timedelta(seconds=1)
                if daily:
                    end = missing[-1] + timedelta(hours=23)
                key = (self.symbol, self.interval)
                cached = cache.get(key)
                if not cached or cached[:2] != (start, end) or time.monotonic() >= cached[2]:
                    history = ctx.client.get_historical_candles(
                        self.symbol, timeframe=self.interval, from_date=start, to_date=end,
                        ingest=False, passthrough=False,
                    )
                    cache[key] = (start, end, time.monotonic() + 5, history)
                else:
                    history = cached[3]
                if (history.get("source") != "historical_db" or history.get("timeframe") != self.interval
                        or (recent and recent.get("instrument_token") != history.get("instrument_token"))):
                    return {**result, "reason": "history_mismatch"}
                if daily and history.get("complete") is not True:
                    return {**result, "reason": "daily_not_final"}
                error = merge(history)
                if error:
                    return {**result, "reason": error}
        except WorkerDataUnavailableError:
            return {**result, "reason": "history_unavailable"}
        except (KeyError, TypeError, ValueError):
            return {**result, "reason": "invalid_candle"}
        result["available"] = len(points)
        if len(points) < self.count:
            return {**result, "missing": [instant(stamp).isoformat() for stamp in slots if stamp not in points]}
        bars = [points[key] for key in slots]
        result["latest"] = bars[-1]["timestamp"]
        if self.indicator:
            try:
                values = ctx.client.calculate_indicator({
                    **self.indicator, "bars": bars, "include_forming": not self.completed_only,
                })
            except WorkerDataUnavailableError:
                return {**result, "reason": "indicator_unavailable"}
            if (values.get("ready") is not True or not _finite_tail(values.get("values"), self.count)
                    or values.get("timestamps") != [bar["timestamp"] for bar in bars]
                    or values.get("name") != self.indicator["name"]):
                return {**result, "reason": "indicator_warming"}
            result["indicator"] = values
        else:
            result["bars"] = bars
        return {**result, "ready": True, "reason": None}


def _finite_tail(values, count):
    if isinstance(values, dict):
        return bool(values) and all(_finite_tail(series, count) for series in values.values())
    if isinstance(values, (list, tuple)):
        values = values[-1] if len(values) == count else None
    return isinstance(values, (int, float)) and math.isfinite(values)


def _readonly(data):
    if isinstance(data, dict):
        return MappingProxyType({key: _readonly(value) for key, value in data.items()})
    if isinstance(data, (tuple, list)):
        return tuple(_readonly(value) for value in data)
    return data


def _plain(data):
    if isinstance(data, Mapping):
        return {key: _plain(value) for key, value in data.items()}
    if isinstance(data, tuple):
        return [_plain(value) for value in data]
    return data


def _investment_proposal(proposal):
    if proposal is None:
        return True
    return (isinstance(proposal, dict) and proposal.get("target_kind") in ("single_instrument", "target_weights")
            and isinstance(proposal.get("payload"), dict) and proposal["payload"].get("product") == "CNC")


class Cadence:
    """One primary trigger for a hosted occurrence. Inputs are never order authority."""

    def __init__(self, ctx, trigger, *, day, lookbacks=()):
        self.ctx = ctx
        self.trigger = trigger if isinstance(trigger, Trigger) else Trigger(**trigger)
        if self.trigger.catch_up_seconds and not ctx.session:
            raise ValueError("investment catch-up requires a bound market session")
        self.preview = self._preview(day)
        self.lookbacks = tuple(item if isinstance(item, Lookback) else Lookback(**item) for item in lookbacks)
        self.progress = []
        self._warm_cache = {}
        self._sample = {}
        self._seen = {}
        self._blocked = False
        self._event_times = {}

    def _preview(self, day):
        trigger = asdict(self.trigger)
        if not self.trigger.catch_up_seconds:
            # Older servers can still preview ordinary version-one triggers.
            trigger.pop("catch_up_seconds")
        return self.ctx.client.preview_cadence(trigger, day)

    def readiness(self, *, now=None):
        now = instant(now or datetime.now(timezone.utc))
        capture = getattr(self.ctx, "_practice_capture", None)
        if capture is not None:
            capture.warming = capture.driver is self
        try:
            self.progress = [item.read(self.ctx, now, cache=self._warm_cache) for item in self.lookbacks]
        finally:
            if capture is not None:
                capture.warming = False
        return all(item["ready"] for item in self.progress)

    def _fresh(self, stamp, now):
        return 0 <= (now - instant(stamp)).total_seconds() * 1000 <= self.trigger.freshness_ms

    def _slot_fresh(self, boundary, now):
        if self.trigger.catch_up_seconds:
            return now < instant(self.preview["catch_up_until"])
        return self.trigger.missed == "latest" or self._fresh(boundary, now)

    def _occurrence(self, data, now):
        spec, window = self.trigger, self.preview
        if self._blocked or window.get("status") != "ready" or data.get("replayed"):
            return None
        first, cutoff = instant(window["first_at"]), instant(window["cutoff"])
        if not first <= now < cutoff:
            return None
        if self.ctx.session and not self.ctx.session.market_open(now=now):
            return None
        day = window["session_date"]
        slot = int((now - first).total_seconds() // (spec.step_seconds or 86400))
        boundary = first + timedelta(seconds=slot * (spec.step_seconds or 0))
        watermark = {"observed_at": now.isoformat()}
        if spec.kind == "event":
            if data.get("kind") != spec.event_kind or not self._fresh(data["occurred_at"], now):
                return None
            producer, event_id = data["producer"], data["event_id"]
            if not all(isinstance(v, str) and v.strip() for v in (producer, event_id)):
                raise ValueError("durable event identity required")
            occurred = instant(data["occurred_at"])
            if occurred < first or occurred < self._event_times.get(producer, first):
                return None
            key = hashlib.sha256(json.dumps([producer, event_id]).encode()).hexdigest()
            watermark.update(producer=producer, event_id=event_id, observed_at=occurred.isoformat())
            return f"event:{key}", data, watermark
        if spec.kind.endswith("_tick") or spec.source == "latest_quote":
            token = data.get("instrument_token")
            if not _bounded(token, 1, 4294967295):
                return None
            if token not in spec.instruments and data.get("symbol") not in spec.instruments:
                return None
            received = instant(data["received_at"])
            if (not self._fresh(received, now) or received < first or data.get("is_stale")
                    or data.get("exchange_timestamp") and not self._fresh(data["exchange_timestamp"], now)):
                return None
            if spec.kind.endswith("_tick"):
                shard, epoch, sequence = data["shard_id"], data["feed_epoch"], data["sequence"]
                if list(data["cursors"][str(shard)]) != [epoch, sequence]:
                    raise ValueError("tick and verified cursor disagree")
                watermark.update(cursors=data["cursors"], observed_at=received.isoformat())
                if spec.kind == "received_tick":
                    return f"tick:{epoch}:{shard}:{sequence}:{token}", data, watermark
                # A sample closes at the next absolute boundary. Do not use
                # the first observation of the following slot as its value.
                bucket = int((received - first).total_seconds() // spec.every)
                previous = self._sample.get(token)
                skipped = previous[2] + 1 if previous and previous[0] == bucket else 0
                self._sample[token] = (bucket, data, skipped)
                if not previous or previous[0] != bucket - 1:
                    return None
                sample = previous[1]
                if not self._fresh(sample["received_at"], now) or (
                    sample.get("exchange_timestamp") and not self._fresh(sample["exchange_timestamp"], now)
                ):
                    return None
                age = (now - instant(sample["received_at"])).total_seconds() * 1000
                # Advance through the observed boundary tick. Sample cursors
                # themselves can regress across interleaved instruments.
                watermark["slot"] = bucket
                return f"sampled:{day}:{bucket}:{token}", {**sample, "skipped": previous[2], "age_ms": age}, watermark
        elif spec.source == "closed_bar":
            if (data.get("is_complete") is not True or instant(data["closed_at"]) != boundary
                    or not self._fresh(boundary, now)
                    or data.get("symbol") not in spec.instruments and data.get("instrument_token") not in spec.instruments):
                return None
        if not self._slot_fresh(boundary, now):
            return None
        watermark["slot"] = slot
        if spec.catch_up_seconds and not self._fresh(boundary, now):
            watermark["catch_up"] = True
        key = window["period_key"] if spec.kind in PERIODIC else f"{spec.kind}:{day}:{slot}"
        return key, data, watermark

    def _decision_fresh(self, payload, watermark, now, *, claimed_feedback=False):
        """Recheck the selected observation without advancing a sampled stream."""
        spec, window = self.trigger, self.preview
        first, cutoff = instant(window["first_at"]), instant(window["cutoff"])
        if not first <= now < cutoff:
            return False
        if self.ctx.session:
            if not self.ctx.session.market_open(now=now):
                return False
            binding = getattr(self.ctx, "occurrence", None) or {}
            if ((binding.get("due_at") and now < instant(binding["due_at"]))
                    or (binding.get("stop_at") and now >= instant(binding["stop_at"]))):
                return False
        if spec.kind == "event":
            # A claimed state-only fill or position cannot create an order.
            # Preserve its cursor even if processing took longer than freshness.
            return claimed_feedback or self._fresh(payload["occurred_at"], now)
        if spec.kind.endswith("_tick") or spec.source == "latest_quote":
            if not self._fresh(payload["received_at"], now) or (
                payload.get("exchange_timestamp") and not self._fresh(payload["exchange_timestamp"], now)
            ):
                return False
            if spec.kind.endswith("_tick"):
                return True
        elif spec.source == "closed_bar" and not self._fresh(payload["closed_at"], now):
            return False
        boundary = first + timedelta(seconds=watermark["slot"] * (spec.step_seconds or 0))
        if spec.step_seconds and now >= boundary + timedelta(seconds=spec.step_seconds):
            return False
        return self._slot_fresh(boundary, now)

    def dispatch(self, callback, *, data=None, now=None):
        """Evaluate one input. Return a ledger outcome or a skipped/warming reason."""
        started = time.monotonic()
        now = instant(now or datetime.now(timezone.utc))
        candidate = self._occurrence(dict(data or {}), now)
        if candidate is None:
            return {"status": "skipped"}
        key, payload, watermark = candidate
        feedback = self.trigger.event_kind in {"fill", "position"}
        if key in self._seen:
            return {"status": "duplicate", "trigger_key": key}
        if not self.readiness(now=now):
            # History becoming ready later cannot resurrect a missed crossover.
            if not feedback:
                self._remember(key, watermark)
            return {"status": "warming", "series": self.progress}
        capture = getattr(self.ctx, "_practice_capture", None)

        def fresh(claim=None):
            current = time.monotonic()
            checked_at = now + timedelta(seconds=current - started)
            if claim is not None:
                claimed_at, received_at = claim
                checked_at = max(checked_at, claimed_at + timedelta(seconds=current - received_at))
            return self._decision_fresh(payload, watermark, checked_at,
                                        claimed_feedback=feedback and claim is not None)

        if not fresh():
            if not feedback:
                self._remember(key, watermark)
            if capture is not None:
                capture.block("stale_decision_input")
            return {"status": "skipped", "reason": "stale_input"}
        snapshot = {"input": payload, "series": self.progress, "session": self.preview}
        observed = None
        catch_up_refused = False

        def compute(inputs):
            nonlocal observed, catch_up_refused
            claim = instant(inputs["decision_time"]), time.monotonic()
            expired = not fresh(claim)
            if not expired:
                result = callback(_readonly(inputs))
                expired = not fresh(claim)
            if expired:
                if feedback:
                    raise RuntimeError("session closed during owned feedback")
                if capture is not None:
                    capture.block("stale_decision_input")
                if self.ctx.session:
                    # Commit the already claimed occurrence as a no-op. A
                    # delayed callback must neither submit nor carry state to
                    # the next occurrence.
                    return {"proposal": None, "next_state": _plain(inputs["state"])}
                return {"status": "skipped", "reason": "stale_input"}
            if self.trigger.event_kind in {"fill", "position"} and result.get("proposal") is not None:
                raise ValueError("execution feedback cannot propose recursively")
            if watermark.get("catch_up") and isinstance(result, dict) and "proposal" in result:
                catch_up_refused = not _investment_proposal(result["proposal"])
                if catch_up_refused:
                    result = {"proposal": None, "next_state": _plain(inputs["state"])}
            if capture is not None:
                observed = (inputs, result)
            return result

        if self.ctx.session:
            from .decisions import decide
            try:
                result = decide(self.ctx, trigger_key=key, snapshot=snapshot, watermark=watermark, callback=compute)
            except KiteAlgoWorkerError as exc:
                completed = exc.rejection_reason == "DECISION_PREDECESSOR_COMPLETED" or (
                    self.trigger.kind in {"weekly", "monthly"}
                    and exc.rejection_reason == "DECISION_PERIOD_ALREADY_COMPLETED"
                )
                if exc.status_code != 409 or not completed:
                    raise
                self._remember(key, watermark)
                return {"status": "skipped", "reason": "decision_already_completed"}
            if capture is not None:
                capture.safely(capture.session_decision, (self, observed, result))
        else:
            occurrence = self.ctx.occurrence or {}
            if self.trigger.kind not in PERIODIC | {"seconds", "minutes"} or not occurrence.get("evaluation_id"):
                raise ValueError("a bound scheduled occurrence is required")
            # Existing finite strategies still own their governed proposal path.
            result = compute({"snapshot": snapshot, "watermark": watermark, "trigger_key": key,
                              "evaluation_id": occurrence["evaluation_id"], "decision_time": now.isoformat()})
        self._remember(key, watermark)
        if watermark.get("catch_up") and isinstance(result, dict):
            return {**result, "catch_up": True, **(
                {"reason": "catch_up_requires_investment"} if catch_up_refused else {}
            )}
        return result

    def _remember(self, key, watermark):
        self._seen[key] = None
        if len(self._seen) > self.trigger.backlog:
            self._seen.pop(next(iter(self._seen)))
        if "producer" in watermark:
            self._event_times[watermark["producer"]] = instant(watermark["observed_at"])

    def _period_preview(self, session_day, intended_day):
        spec = self.trigger
        if intended_day is not None:
            return self._preview(date.fromisoformat(intended_day).isoformat())
        day = session_day
        if spec.kind == "weekly":
            day -= timedelta(days=day.weekday())
        elif spec.kind == "monthly":
            day = day.replace(day=1)
        window = self._preview(day.isoformat())
        if (spec.kind == "daily" or spec.holiday == "skip"
                or window.get("session_date") == session_day.isoformat()
                or window.get("status") not in {"ready", "no_session_in_window"}):
            return window

        # A shifted opening can land on the other side of a week or month.
        # The preview for the original anchor supplies the durable period key.
        direction = -1 if spec.holiday == "next" else 1
        if spec.kind == "weekly":
            adjacent = day + timedelta(weeks=direction)
        else:
            adjacent = (day + timedelta(days=32 if direction > 0 else -1)).replace(day=1)
        if abs((session_day - adjacent).days) > window.get("holiday_shift_limit_days", 0):
            return window
        shifted = self._preview(adjacent.isoformat())
        if (shifted.get("session_date") == session_day.isoformat()
                or shifted.get("status") == "calendar_unavailable"):
            return shifted
        return window

    def run_clock(self, callback, *, data_reader=None, stop=None, clock=None, sleep=time.sleep, intended_day=None):
        """Yield decisions at absolute boundaries of a verified hosted session.

        A custom reader receives the intended UTC boundary. Weekly and monthly
        clocks default to Monday and day one respectively. Pass intended_day
        for a specific ISO date before a holiday shift. An opted-in investment
        catch-up evaluates current inputs within the shifted session.
        """
        from .decisions import checkpoint

        capture = getattr(self.ctx, "_practice_capture", None)
        if capture is not None:
            capture.safely(capture.session_driver, (self, "clock", data_reader is None, None))
        spec, session = self.trigger, self.ctx.session
        if not session or spec.kind not in PERIODIC | {"seconds", "minutes", "session"}:
            raise ValueError("a bound session and a clock trigger are required")
        if spec.kind in PERIODIC:
            self.preview = self._period_preview(date.fromisoformat(session.date), intended_day)
        window = self.preview
        if window.get("status") == "holiday":
            return
        if window.get("status") != "ready":
            raise RuntimeError("verified trading window unavailable")
        if window["session_date"] != session.date:
            return
        binding = self.ctx.occurrence or {}
        if not binding.get("due_at") or not binding.get("stop_at"):
            raise RuntimeError("verified hosted clock boundaries required")
        first = instant(window["first_at"])
        opens = max(instant(session.opens_at), instant(binding["due_at"]))
        cutoff = min(instant(window["cutoff"]), instant(session.closes_at), instant(binding["stop_at"]))
        clock = clock or (lambda: datetime.now(timezone.utc))
        stopped = stop or (lambda: False)
        if stopped() or instant(clock()) >= cutoff:
            return
        saved = checkpoint(self.ctx)
        if saved.get("pending_trigger"):
            raise RuntimeError("resolve the pending decision before resuming the clock")
        previous = (saved.get("watermark") or {}).get("slot", -1)
        step = spec.step_seconds or 86400
        progress_due = None
        while not stopped():
            now = instant(clock())
            if now >= cutoff or (previous >= 0 and spec.kind in PERIODIC):
                return
            if progress_due is None or now >= progress_due:
                # Hosted children report progress. The supervisor owns heartbeats.
                result = self.ctx.progress("cadence clock")
                if result.get("recorded") is not True:
                    raise RuntimeError("hosted progress was not recorded")
                progress_due = now + timedelta(seconds=5)
                continue
            boundary = first + timedelta(seconds=(previous + 1) * step)
            wait = (min(cutoff, max(opens, boundary)) - now).total_seconds()
            if wait > 0:
                sleep(min(wait, 1.0))
                continue
            slot = int((now - first).total_seconds() // step)
            missed = slot - previous - 1
            previous = slot
            boundary = first + timedelta(seconds=slot * step)
            if not self._slot_fresh(boundary, now):
                if capture is not None:
                    capture.block("clock_coverage_gap")
                reason = {"reason": "catch_up_window_expired"} if spec.catch_up_seconds else {}
                yield {"status": "skipped", "missed_slots": missed + 1, **reason}
                continue
            if data_reader:
                data = data_reader(boundary)
            elif spec.source == "clock":
                data = {}
            elif spec.source == "latest_quote" and len(spec.instruments) == 1:
                quotes = self.ctx.quotes(spec.instruments)
                data = quotes["quotes"][0] if not quotes["missing"] and len(quotes["quotes"]) == 1 else None
            else:
                raise ValueError("provide data_reader for a closed bar or instrument basket")
            now = instant(clock())
            if stopped() or now >= cutoff:
                return
            if not boundary <= now < boundary + timedelta(seconds=step) or data is None:
                if capture is not None:
                    capture.block("clock_coverage_gap")
                yield {"status": "skipped", "missed_slots": missed + 1}
                continue
            if spec.source == "latest_quote":
                value = data.get("last_price")
                if (not data.get("received_at") or type(value) not in (float, int)
                        or not math.isfinite(value) or value <= 0):
                    if capture is not None:
                        capture.block("clock_coverage_gap")
                    yield {"status": "skipped", "missed_slots": missed + 1}
                    continue

            expired = False

            def valid():
                observed = instant(clock())
                return (not stopped() and observed < cutoff and boundary <= observed < boundary + timedelta(seconds=step)
                        and self._occurrence(data, observed) is not None)

            def guarded(inputs):
                # A slow claim or callback must not deliver a stale proposal.
                nonlocal expired
                if valid():
                    result = callback(inputs)
                    if valid():
                        return result
                expired = True
                return {"next_state": _plain(inputs["state"]), "proposal": None}

            outcome = self.dispatch(guarded, data=data, now=now)
            completed = outcome.get("reason") == "decision_already_completed"
            if capture is not None and (missed or expired or outcome["status"] not in {"noop", "delivered"} and not completed):
                capture.block("clock_coverage_gap")
            yield {**outcome, "missed_slots": missed + int(expired or outcome["status"] == "skipped" and not completed)}

    def _reconstruct(self, tick, rebuild, now):
        from .decisions import decide

        if not callable(rebuild):
            raise RuntimeError("ordered feed gap requires a state rebuild callback")
        token = tick["instrument_token"]
        shard, epoch, seq = tick["shard_id"], tick["feed_epoch"], tick["sequence"]
        received = instant(tick["received_at"])
        if (tick.get("replayed") is not True or not _bounded(token, 1, 4294967295)
                or (token not in self.trigger.instruments and tick.get("symbol") not in self.trigger.instruments)
                or list(tick["cursors"][str(shard)]) != [epoch, seq]
                or not instant(self.preview["first_at"]) <= received <= now):
            raise RuntimeError("invalid reconstruction input")
        self._sample.clear()
        self._warm_cache.clear()
        self.progress = []

        def compute(inputs):
            state = rebuild(_readonly(inputs["state"]), _readonly(inputs["snapshot"]["input"]))
            if not isinstance(state, Mapping):
                raise ValueError("rebuild must return the next state")
            return {"proposal": None, "next_state": _plain(state)}

        result = decide(
            self.ctx, trigger_key=f"rebuild:{epoch}:{shard}:{seq}:{token}", snapshot={"input": tick},
            watermark={"cursors": tick["cursors"], "observed_at": received.isoformat()}, callback=compute,
        )
        if result.get("status") != "noop":
            raise RuntimeError("state reconstruction was not confirmed")
        return result

    def stream(self, callback, *, mode="quote", rebuild=None):
        """Resume a tick session. Optional pure rebuild(state, tick) returns state only.

        A verified gap is replayed separately from the live callback. A missing
        reducer or incomplete history stops the stream before any new decision.
        Live inputs report worker progress at most once every five seconds.
        """
        from .decisions import checkpoint
        capture = getattr(self.ctx, "_practice_capture", None)
        if capture is not None:
            capture.safely(capture.session_driver, (self, "stream", True, mode))
        if not self.ctx.session or not self.trigger.kind.endswith("_tick") or self._blocked:
            raise ValueError("a fresh tick cadence in a bound session is required")
        if mode not in {"ltp", "quote", "full"}:
            raise ValueError("invalid market tick mode")
        if self.preview.get("status") != "ready":
            raise RuntimeError("verified trading window unavailable")
        saved = checkpoint(self.ctx)
        if saved.get("pending_trigger"):
            raise RuntimeError("resolve the pending decision before resuming the feed")
        cursors = (saved.get("watermark") or {}).get("cursors")
        stream = self.ctx.client.stream_ticks(
            self.trigger.instruments, ordered=True, freshness_ms=self.trigger.freshness_ms,
            backlog=self.trigger.backlog, cursors=cursors, **({"mode": mode} if mode != "quote" else {}),
        )
        rebuilding = 0
        progress_due = None
        try:
            for event in stream:
                now = instant(datetime.now(timezone.utc))
                if now >= instant(self.preview["cutoff"]):
                    return
                if "reconstruction" in event:
                    rebuilding += 1
                    if rebuilding > self.trigger.backlog:
                        raise RuntimeError("ordered feed reconstruction exceeded backlog")
                    if capture is not None:
                        capture.block("ordered_feed_reconstruction")
                    yield self._reconstruct(event["reconstruction"], rebuild, now)
                    continue
                if not event.get("ticks"):
                    raise RuntimeError("ordered feed stopped")
                for tick in event["ticks"]:
                    if rebuilding:
                        if (tick.get("replayed") or tick.get("is_stale") or not self._fresh(tick["received_at"], now)
                                or tick.get("exchange_timestamp") and not self._fresh(tick["exchange_timestamp"], now)):
                            raise RuntimeError("ordered feed expired during reconstruction")
                        rebuilding = 0
                    if progress_due is None or time.monotonic() >= progress_due:
                        if self.ctx.progress("cadence stream").get("recorded") is not True:
                            raise RuntimeError("hosted progress was not recorded")
                        progress_due = time.monotonic() + 5
                    if capture is not None:
                        capture.safely(capture.quotes, {"quotes": [tick]})
                    result = self.dispatch(callback, data=tick)
                    if capture is not None:
                        capture.safely(capture.stream_result, result)
                    yield result
            raise RuntimeError("ordered feed disconnected")
        except Exception:
            if capture is not None:
                capture.block("ordered_feed_coverage_gap")
            raise
        finally:
            self._blocked = True
            self._sample.clear()
            self.progress = []
            self._warm_cache.clear()
            stream.close()
